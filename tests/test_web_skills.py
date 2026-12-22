"""技能区的网页接口：列表、详情、文件、差异、上传与审核（任务 4）。"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from canon.core.db import connect
from canon.identity.auth import issue_api_token
from canon.skills import package
from canon.skills.scan import TEXT_MAX_BYTES
from canon.skills.store import READ_ONLY
from canon.web.app import create_app

BASE = "/api/skills"
MIB = 1024 * 1024


def _zip(files: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, data in files.items():
            zf.writestr(path, data.encode() if isinstance(data, str) else data)
    return buf.getvalue()


def _skill_md(name="my-tester", desc="打 beta 接口", body="# 正文\n") -> str:
    return f"---\nname: {name}\ndescription: {desc}\n---\n{body}"


def _files(name="my-tester", version="1.0.0", **extra) -> dict[str, str | bytes]:
    base: dict[str, str | bytes] = {
        "SKILL.md": _skill_md(name),
        "scripts/run.py": "print('hi')\n",
        "canon-skill.toml": f'version = "{version}"\n',
    }
    base.update(extra)
    return base


def _upload(client, files, **form):
    return client.post(
        f"{BASE}/uploads", files={"file": ("pkg.zip", _zip(files), "application/zip")}, data=form
    )


def _publish(client, files, *, changes="这一版的改动", ack=False) -> dict:
    """上传 → 填表 → 提交，返回提交结果。"""
    draft = _upload(client, files)
    assert draft.status_code == 201, draft.text[:400]
    vid = draft.json()["id"]
    body: dict = {"card": {"changes": changes}}
    if ack:
        body["findings_ack"] = True
    saved = client.put(f"{BASE}/uploads/{vid}", json=body)
    assert saved.status_code == 200, saved.text[:400]
    done = client.post(f"{BASE}/uploads/{vid}/submit")
    assert done.status_code == 200, done.text[:400]
    return done.json()


@pytest.fixture
def people(make_account):
    for name, roles in (("boss", ["admin"]), ("alice", ["dev"]), ("bob", ["dev"]), ("carol", ["ops"])):
        make_account(name, roles)


def _token_client(live_app, username, *, can_write):
    c = connect(live_app.db)
    try:
        token = issue_api_token(c, username, "t", can_write=can_write)
    finally:
        c.close()
    client = live_app()
    client.headers["Authorization"] = f"Bearer {token}"
    return client


def _own_app(live_app, username, **overrides):
    """换了配置的另一个应用实例，登录好返回（连着 live_app 的库）。"""
    client = TestClient(create_app(dataclasses.replace(live_app.settings, **overrides)), follow_redirects=False)
    client.__enter__()
    r = client.post("/api/session", json={"username": username, "password": "pw-123456"})
    assert r.status_code == 200, r.text[:300]
    return client


class _WriteLock:
    def __init__(self, db_path):
        self.conn = connect(db_path)

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, *exc):
        self.conn.rollback()
        self.conn.close()


# ── 总开关 ─────────────────────────────────────────────────────────────


def test_everything_is_404_when_skills_are_off(live_app, people):
    client = _own_app(live_app, "boss", skills_enabled=False)
    try:
        assert client.get(BASE).status_code == 404
        assert _upload(client, _files()).status_code == 404
        assert client.get(f"{BASE}/my-tester").status_code == 404
    finally:
        client.__exit__(None, None, None)


# ── 上传 ───────────────────────────────────────────────────────────────


def test_upload_zip_returns_a_draft(live_app, people, login):
    alice = login("alice")
    files = _files(version="1.2.0", **{".env": "X=1\n", "bin/x.py": 'password = "Abcd1234xyz"\n'})
    r = _upload(alice, files)

    assert r.status_code == 201, r.text[:400]
    d = r.json()
    assert d["skill"] == "my-tester" and d["status"] == "draft" and d["is_new_skill"] is True
    assert sorted(f["path"] for f in d["files"]) == ["SKILL.md", "bin/x.py", "canon-skill.toml", "scripts/run.py"]
    assert all(set(f) == {"path", "size", "sha256"} for f in d["files"])
    assert [s["path"] for s in d["stripped"]] == [".env"]
    assert [(f["path"], f["line"]) for f in d["findings"]] == [("bin/x.py", 1)]
    assert d["findings_ack"] is False
    assert d["card"]["version"] == "1.2.0"  # 取自包里的 canon-skill.toml
    assert d["suggested_version"] == "1.0.0"
    assert d["total_bytes"] == sum(f["size"] for f in d["files"])
    assert d["expires_at"] and d["roles"] == []


def test_upload_folder_with_paths(live_app, people, login):
    alice = login("alice")
    files = _files()
    from_zip = _upload(alice, files).json()

    paths = list(files)
    r = alice.post(
        f"{BASE}/uploads",
        files=[("files", (p.rsplit("/", 1)[-1], files[p].encode() if isinstance(files[p], str) else files[p])) for p in paths],
        data={"paths": json.dumps(paths)},
    )

    assert r.status_code == 201, r.text[:400]
    d = r.json()
    assert d["files"] == from_zip["files"]
    assert d["card"] == from_zip["card"]
    # 两样都给、都不给、paths 对不上，一律 422
    both = alice.post(
        f"{BASE}/uploads",
        files=[("file", ("p.zip", _zip(files))), ("files", ("a.md", b"x"))],
        data={"paths": json.dumps(["a.md"])},
    )
    assert both.status_code == 422
    assert alice.post(f"{BASE}/uploads").status_code == 422
    short = alice.post(
        f"{BASE}/uploads", files=[("files", ("a.md", b"x"))], data={"paths": json.dumps(["a.md", "b.md"])}
    )
    assert short.status_code == 422


def test_precheck_failure_is_422_with_problems(live_app, people, login):
    alice = login("alice")

    no_skill_md = _upload(alice, {"README.md": "hi\n"})
    assert no_skill_md.status_code == 422
    detail = no_skill_md.json()["detail"]
    assert "SKILL.md" in detail["reason"] and detail["problems"]

    reserved = _upload(alice, {"SKILL.md": _skill_md("uploads")})
    assert reserved.status_code == 422
    assert "uploads" in json.dumps(reserved.json()["detail"], ensure_ascii=False)

    not_zip = alice.post(f"{BASE}/uploads", files={"file": ("p.zip", b"not a zip")})
    assert not_zip.status_code == 422


def test_raw_upload_cap_is_413(live_app, people):
    client = _own_app(live_app, "alice", skills_max_mb=1)
    try:
        r = client.post(f"{BASE}/uploads", files={"file": ("big.zip", b"\0" * (5 * MIB))})
        assert r.status_code == 413
        # 文件夹形态也一样：累计超限就拒
        r = client.post(
            f"{BASE}/uploads",
            files=[("files", (f"f{i}.bin", b"\0" * MIB)) for i in range(5)],
            data={"paths": json.dumps([f"f{i}.bin" for i in range(5)])},
        )
        assert r.status_code == 413
    finally:
        client.__exit__(None, None, None)


def _folder(count: int) -> tuple[list, dict]:
    paths = ["SKILL.md", *[f"docs/f{i}.md" for i in range(count - 1)]]
    parts = [("files", (p.rsplit("/", 1)[-1], _skill_md() if p == "SKILL.md" else f"n{p}\n")) for p in paths]
    return parts, {"paths": json.dumps(paths)}


def test_folder_upload_of_1500_files_is_accepted(live_app, people, login):
    """Starlette 默认一个请求最多 1000 个文件；上传端点自己解析表单，上限跟 ``package.MAX_FILES``（2000）。"""
    alice = login("alice")
    parts, data = _folder(1500)
    r = alice.post(f"{BASE}/uploads", files=parts, data=data)
    assert r.status_code == 201, r.text[:300]
    assert len(r.json()["files"]) == 1500


def test_more_than_max_files_is_422_not_400(live_app, people, login):
    alice = login("alice")
    parts, data = _folder(package.MAX_FILES + 1)
    r = alice.post(f"{BASE}/uploads", files=parts, data=data)
    assert r.status_code == 422, r.text[:300]
    detail = r.json()["detail"]
    assert str(package.MAX_FILES) in detail["reason"] and detail["problems"]


def test_oversized_content_length_is_413_before_the_body_is_parsed(live_app, people, monkeypatch):
    from starlette.requests import Request

    def boom(*a, **k):
        raise AssertionError("超限的请求不该去解析表单")

    client = _own_app(live_app, "alice", skills_max_mb=1)
    try:
        monkeypatch.setattr(Request, "form", boom)
        r = client.post(f"{BASE}/uploads", files={"file": ("big.zip", b"\0" * (5 * MIB))})
        assert r.status_code == 413
    finally:
        client.__exit__(None, None, None)


def test_raw_cap_without_content_length_is_413_while_reading(live_app, people):
    """分块传输、没有 Content-Length：靠读的时候累计字节拦下。"""
    client = _own_app(live_app, "alice", skills_max_mb=1)
    try:
        boundary = "canonboundary"
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="big.zip"\r\n\r\n'.encode()
        tail = f"\r\n--{boundary}--\r\n".encode()

        def body():
            yield head
            for _ in range(5):
                yield b"\0" * MIB
            yield tail

        r = client.post(
            f"{BASE}/uploads",
            content=body(),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        assert "content-length" not in r.request.headers
        assert r.status_code == 413
    finally:
        client.__exit__(None, None, None)


def test_read_only_token_cannot_upload_but_writable_can(live_app, people):
    ro = _token_client(live_app, "alice", can_write=False)
    r = _upload(ro, _files())
    assert r.status_code == 403 and r.json()["detail"] == READ_ONLY

    rw = _token_client(live_app, "alice", can_write=True)
    assert _upload(rw, _files()).status_code == 201


def test_drafts_are_private(live_app, people, login):
    alice, bob, boss = login("alice"), login("bob"), login("boss")
    vid = _upload(alice, _files()).json()["id"]

    assert alice.get(f"{BASE}/uploads/{vid}").status_code == 200
    assert bob.get(f"{BASE}/uploads/{vid}").status_code == 404
    assert bob.put(f"{BASE}/uploads/{vid}", json={"card": {"changes": "x"}}).status_code == 404
    assert bob.post(f"{BASE}/uploads/{vid}/submit").status_code == 404
    assert bob.delete(f"{BASE}/uploads/{vid}").status_code == 404
    assert boss.get(f"{BASE}/uploads/{vid}").status_code == 200  # admin 看得见

    assert alice.delete(f"{BASE}/uploads/{vid}").status_code == 204
    assert alice.get(f"{BASE}/uploads/{vid}").status_code == 404  # 不再是草稿


def test_put_draft_updates_the_form_and_only_admin_sets_roles(live_app, people, login):
    alice, boss = login("alice"), login("boss")
    vid = _upload(alice, _files()).json()["id"]

    r = alice.put(f"{BASE}/uploads/{vid}", json={"version": "1.3.0", "card": {"changes": "改了"}})
    assert r.status_code == 200
    assert r.json()["card"]["version"] == "1.3.0" and r.json()["card"]["changes"] == "改了"

    assert alice.put(f"{BASE}/uploads/{vid}", json={"roles": ["ops"]}).status_code == 403
    bad = alice.put(f"{BASE}/uploads/{vid}", json={"version": "banana"})
    assert bad.status_code == 422

    admin_vid = _upload(boss, _files(name="other-skill")).json()["id"]
    r = boss.put(f"{BASE}/uploads/{admin_vid}", json={"roles": ["ops"]})
    assert r.status_code == 200 and r.json()["roles"] == ["ops"]


# ── 提交与审核 ─────────────────────────────────────────────────────────


def test_submit_then_review_flow(live_app, people, login):
    alice, bob, boss = login("alice"), login("bob"), login("boss")
    files = _files(**{".env": "X=1\n", "bin/x.py": 'password = "Abcd1234xyz"\n'})

    done = _publish(alice, files, ack=True)
    assert done["status"] == "pending" and done["skill"] == "my-tester" and done["version"] == "1.0.0"
    assert isinstance(done["id"], int)

    # 别人：列表里没有、详情 404、版本详情 404
    assert bob.get(BASE).json()["items"] == []
    assert bob.get(f"{BASE}/my-tester").status_code == 404
    assert bob.get(f"{BASE}/my-tester/1.0.0").status_code == 404
    # alice 自己的「我的」里有；admin 的待审里有，且没有「待审」之外的人看到
    mine = alice.get(BASE).json()["mine"]
    assert [(m["skill"], m["version"], m["status"]) for m in mine] == [("my-tester", "1.0.0", "pending")]
    assert bob.get(BASE).json()["pending"] == []
    pending = boss.get(BASE).json()["pending"]
    assert [(p["skill"], p["version"], p["uploaded_by"], p["findings"]) for p in pending] == [
        ("my-tester", "1.0.0", "alice", 1)
    ]
    assert boss.get(BASE).json()["counts"]["pending_review"] == 1

    # admin 的版本详情带 findings / stripped；负责人也有
    v = boss.get(f"{BASE}/my-tester/1.0.0").json()
    assert v["status"] == "pending" and v["uploaded_by"] == "alice"
    assert [f["path"] for f in v["findings"]] == ["bin/x.py"]
    assert [s["path"] for s in v["stripped"]] == [".env"]
    assert len(v["package_sha256"]) == 64 and v["package_size"] > 0
    assert v["against"] is None and sorted(v["changed"]["added"]) == sorted(f["path"] for f in v["files"])
    assert alice.get(f"{BASE}/my-tester/1.0.0").json()["findings"] is not None

    approved = boss.post(f"{BASE}/my-tester/1.0.0/review", json={"decision": "approve", "note": "可以"})
    assert approved.status_code == 200, approved.text[:300]
    assert approved.json()["status"] == "listed" and approved.json()["review_note"] == "可以"

    items = bob.get(BASE).json()["items"]
    assert [(i["name"], i["latest"], i["action"], i["target"]) for i in items] == [
        ("my-tester", "1.0.0", "install", "1.0.0")
    ]
    detail = bob.get(f"{BASE}/my-tester").json()
    assert detail["latest"] == "1.0.0" and detail["shown_version"] == "1.0.0"
    assert detail["can_manage"] is False and detail["roles"] == []
    assert [v["version"] for v in detail["versions"]] == ["1.0.0"]
    assert "installs" not in detail["versions"][0]
    assert detail["install"]["action"] == "install"
    # 普通人看版本详情：没有 findings / stripped
    bob_v = bob.get(f"{BASE}/my-tester/1.0.0").json()
    assert bob_v["findings"] is None and bob_v["stripped"] is None and bob_v["status"] == "listed"
    # 负责人的详情：能管、versions 带安装数
    mine_detail = alice.get(f"{BASE}/my-tester").json()
    assert mine_detail["can_manage"] is True and mine_detail["versions"][0]["installs"] == 0


def test_review_reject_and_withdraw_in_mine(live_app, people, login):
    alice, boss = login("alice"), login("boss")
    _publish(alice, _files())
    no_note = boss.post(f"{BASE}/my-tester/1.0.0/review", json={"decision": "reject", "note": ""})
    assert no_note.status_code == 422
    r = boss.post(f"{BASE}/my-tester/1.0.0/review", json={"decision": "reject", "note": "缺自检"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    mine = alice.get(BASE).json()["mine"]
    assert mine[0]["status"] == "rejected" and mine[0]["review_note"] == "缺自检"


def test_review_and_yank_guards(live_app, people, login):
    alice, boss = login("alice"), login("boss")
    _publish(alice, _files())

    assert alice.post(f"{BASE}/my-tester/1.0.0/review", json={"decision": "approve"}).status_code == 404
    ro_admin = _token_client(live_app, "boss", can_write=False)
    assert ro_admin.post(f"{BASE}/my-tester/1.0.0/review", json={"decision": "approve"}).status_code == 403
    assert ro_admin.put(f"{BASE}/my-tester", json={"status": "archived"}).status_code == 403
    assert alice.put(f"{BASE}/my-tester", json={"status": "archived"}).status_code == 404
    assert boss.post(f"{BASE}/my-tester/1.0.0/review", json={"decision": "maybe"}).status_code == 422

    assert boss.post(f"{BASE}/my-tester/1.0.0/review", json={"decision": "approve"}).status_code == 200
    assert alice.post(f"{BASE}/my-tester/1.0.0/yank", json={"note": "x"}).status_code == 404
    assert ro_admin.post(f"{BASE}/my-tester/1.0.0/yank", json={"note": "x"}).status_code == 403
    assert boss.post(f"{BASE}/my-tester/1.0.0/yank", json={}).status_code == 422
    assert boss.post(f"{BASE}/my-tester/1.0.0/yank", json={"note": "  "}).status_code == 422
    # 已上架的再审：状态不对
    assert boss.post(f"{BASE}/my-tester/1.0.0/review", json={"decision": "approve"}).status_code == 409

    yanked = boss.post(f"{BASE}/my-tester/1.0.0/yank", json={"note": "有凭据"})
    assert yanked.status_code == 200 and yanked.json()["status"] == "yanked"
    assert yanked.json()["yank_note"] == "有凭据"


def test_admin_settings_put(live_app, people, login):
    alice, boss = login("alice"), login("boss")
    _publish(boss, _files())

    r = boss.put(f"{BASE}/my-tester", json={"owner": "alice", "roles": ["dev"]})
    assert r.status_code == 200, r.text[:300]
    d = r.json()
    assert d["owner"] == "alice" and d["roles"] == ["dev"] and d["can_manage"] is True
    assert alice.get(f"{BASE}/my-tester").json()["can_manage"] is True
    assert boss.put(f"{BASE}/my-tester", json={"owner": "nobody"}).status_code == 422
    assert boss.put(f"{BASE}/nope", json={"status": "archived"}).status_code == 404


def test_roles_hide_everything(live_app, people, login):
    alice, bob, boss = login("alice"), login("bob"), login("boss")
    _publish(alice, _files())
    assert boss.post(f"{BASE}/my-tester/1.0.0/review", json={"decision": "approve"}).status_code == 200
    assert bob.get(f"{BASE}/my-tester").status_code == 200

    assert boss.put(f"{BASE}/my-tester", json={"roles": ["ops"]}).status_code == 200

    for path in (
        f"{BASE}/my-tester",
        f"{BASE}/my-tester/1.0.0",
        f"{BASE}/my-tester/1.0.0/file?path=SKILL.md",
        f"{BASE}/my-tester/1.0.0/diff",
    ):
        assert bob.get(path).status_code == 404, path
        assert alice.get(path).status_code == 200, path  # 负责人照常
    assert bob.get(BASE).json()["items"] == []
    assert login("carol").get(f"{BASE}/my-tester").status_code == 200  # ops 放行


# ── 文件与差异 ─────────────────────────────────────────────────────────


def test_file_endpoint(live_app, people, login):
    boss = login("boss")
    big = os.urandom(TEXT_MAX_BYTES + 1)
    _publish(boss, _files(**{"data/blob.bin": b"\xff\xfe\x00\x01", "data/big.dat": big, "docs/说明.md": "你好\n"}))
    base = f"{BASE}/my-tester/1.0.0/file"

    text = boss.get(base, params={"path": "docs/说明.md"})
    assert text.status_code == 200
    d = text.json()
    assert d["path"] == "docs/说明.md" and d["text"] == "你好\n" and d["binary"] is False and d["too_large"] is False
    assert d["size"] == len("你好\n".encode()) and len(d["sha256"]) == 64

    binary = boss.get(base, params={"path": "data/blob.bin"}).json()
    assert binary["binary"] is True and binary["text"] is None and binary["too_large"] is False

    large = boss.get(base, params={"path": "data/big.dat"}).json()
    assert large["too_large"] is True and large["text"] is None and large["binary"] is False
    assert large["size"] == TEXT_MAX_BYTES + 1

    assert boss.get(base, params={"path": "nope.md"}).status_code == 404
    assert boss.get(base, params={"path": "../x"}).status_code == 404
    assert boss.get(base, params={"path": ".canon-skill.json"}).status_code == 404  # 清单不在 files 里
    assert boss.get(base).status_code == 422  # path 必填
    assert boss.get(f"{BASE}/my-tester/9.9.9/file", params={"path": "SKILL.md"}).status_code == 404


def test_diff_against_previous_listed(live_app, people, login):
    boss = login("boss")
    _publish(boss, _files(version="1.0.0"))
    _publish(
        boss,
        _files(version="1.0.1", **{"extra.md": "新文件\n", "SKILL.md": _skill_md(body="# 改过的正文\n")}),
        changes="加了 extra.md",
    )

    diff = boss.get(f"{BASE}/my-tester/1.0.1/diff").json()
    assert diff["against"] == "1.0.0"
    assert "--- a/SKILL.md" in diff["diff"]
    assert "--- /dev/null" in diff["diff"] and "+++ b/extra.md" in diff["diff"]

    detail = boss.get(f"{BASE}/my-tester/1.0.1").json()
    assert detail["against"] == "1.0.0"
    assert detail["changed"]["added"] == ["extra.md"] and "SKILL.md" in detail["changed"]["modified"]
    assert "canon-skill.toml" in detail["changed"]["modified"]

    # 指定 against；第一个版本没有可比的：against 为 null、全算新增
    explicit = boss.get(f"{BASE}/my-tester/1.0.1/diff", params={"against": "1.0.0"}).json()
    assert explicit == diff
    first = boss.get(f"{BASE}/my-tester/1.0.0/diff").json()
    assert first["against"] is None and "--- /dev/null" in first["diff"]
    assert boss.get(f"{BASE}/my-tester/1.0.1/diff", params={"against": "7.7.7"}).status_code == 404


def test_diff_against_must_be_visible(live_app, people, login):
    alice, bob, boss = login("alice"), login("bob"), login("boss")
    _publish(boss, _files(version="1.0.0"))
    boss.put(f"{BASE}/my-tester", json={"owner": "alice"})
    _publish(alice, _files(version="1.0.1"))  # 待审：bob 看不见
    assert bob.get(f"{BASE}/my-tester/1.0.1/diff").status_code == 404
    assert bob.get(f"{BASE}/my-tester/1.0.0/diff", params={"against": "1.0.1"}).status_code == 404
    assert alice.get(f"{BASE}/my-tester/1.0.0/diff", params={"against": "1.0.1"}).status_code == 200


def test_detail_renders_skill_md_without_resolving_wikilinks(live_app, people, login):
    boss, bob = login("boss"), login("bob")
    _publish(boss, _files(**{"SKILL.md": _skill_md(body="见 [[foo]] 与 [[#节]]\n\n```\n[[code]]\n```\n")}))

    for who in (boss, bob):
        html = who.get(f"{BASE}/my-tester").json()["skill_md_html"]
        assert "foo" in html and "href" not in html and "[[" not in html.replace("[[code]]", "")
        assert who.get(f"{BASE}/my-tester/1.0.0").json()["skill_md_html"] == html


def test_detail_shown_version_falls_back_for_managers(live_app, people, login):
    alice, boss = login("alice"), login("boss")
    _publish(alice, _files())  # 只有待审
    d = alice.get(f"{BASE}/my-tester").json()
    assert d["latest"] is None and d["shown_version"] == "1.0.0" and d["card"]["version"] == "1.0.0"
    assert d["files"] and d["install"]["action"] == "none"
    assert boss.get(f"{BASE}/my-tester").json()["shown_version"] == "1.0.0"


def test_version_detail_hides_drafts_and_unlisted_from_others(live_app, people, login):
    alice, bob, boss = login("alice"), login("bob"), login("boss")
    _publish(boss, _files(version="1.0.0"))
    boss.put(f"{BASE}/my-tester", json={"owner": "alice"})
    draft = _upload(alice, _files(version="1.0.1")).json()
    assert alice.get(f"{BASE}/my-tester/1.0.1").status_code == 404  # 草稿没有版本号，查不到
    assert draft["card"]["version"] == "1.0.1"
    # .zip 后缀是 Bearer 下载（任务 5；终审后会话 cookie 不再行）：上架的版本能下，草稿的没有版本号、下不到
    bearer = _token_client(live_app, "bob", can_write=False)
    assert bearer.get(f"{BASE}/my-tester/1.0.0.zip").status_code == 200
    assert bearer.get(f"{BASE}/my-tester/1.0.1.zip").status_code == 404
    assert bob.get(f"{BASE}/my-tester/1.0.0").status_code == 200


# ── 读路径不写库 ───────────────────────────────────────────────────────


def test_list_and_detail_answer_while_the_write_lock_is_held(live_app, people, login):
    boss = login("boss")
    _publish(boss, _files())

    with _WriteLock(live_app.db):
        for path in (
            BASE,
            f"{BASE}/my-tester",
            f"{BASE}/my-tester/1.0.0",
            f"{BASE}/my-tester/1.0.0/file?path=SKILL.md",
            f"{BASE}/my-tester/1.0.0/diff",
        ):
            start = time.perf_counter()
            r = boss.get(path)
            elapsed = time.perf_counter() - start
            assert r.status_code == 200, (path, r.text[:200])
            assert elapsed < 1, f"{path} 等了 {elapsed:.1f} 秒写锁"


def test_site_in_manifest_comes_from_config_not_request_headers(live_app, people, login, tmp_path):
    """提交写进 ``.canon-skill.json`` 的 site 只用配置里的对外地址，请求头不算。"""
    client = _own_app(live_app, "boss", public_url="https://kb.example.com")
    try:
        draft = _upload(client, _files()).json()
        client.put(f"{BASE}/uploads/{draft['id']}", json={"card": {"changes": "x"}})
        r = client.post(f"{BASE}/uploads/{draft['id']}/submit", headers={"Host": "evil.example.net"})
        assert r.status_code == 200, r.text[:300]
        raw = package.read_member(package.package_path(live_app.settings.skills_root, "my-tester", "1.0.0"), ".canon-skill.json")
        manifest = json.loads(raw)
        assert manifest["site"] == "https://kb.example.com"
        assert "evil" not in raw.decode()
    finally:
        client.__exit__(None, None, None)


# ── 终审修复：SKILL.md 图片不出 <img>；.zip 只认 Bearer ─────────────────────


def test_skill_md_images_render_as_text_never_img(live_app, people, login):
    body = "![外链](http://evil.example/a.png)\n\n![同源](/api/skills/my-tester/1.0.0.zip)\n\n![[a.png]]\n\n[正常链接](https://x.example)\n"
    boss, bob = login("boss"), login("bob")
    _publish(boss, _files(**{"SKILL.md": _skill_md(body=body)}))
    for who in (boss, bob):
        html = who.get(f"{BASE}/my-tester").json()["skill_md_html"]
        assert "<img" not in html and "evil.example/a.png" not in html and "1.0.0.zip" not in html
        assert "外链" in html and "同源" in html  # 只留 alt 文字
        assert 'href="https://x.example"' in html  # 普通链接不受影响


def test_page_view_cannot_record_an_install_through_a_zip_reference(live_app, people, login):
    boss, bob = login("boss"), login("bob")
    _publish(boss, _files())
    # 会话访问 .zip（比如页面里嵌进去的同源地址）：和看不见同口径 404，不写安装记录与审计
    assert bob.get(f"{BASE}/my-tester/1.0.0.zip").status_code == 404
    c = connect(live_app.db)
    try:
        assert c.execute("SELECT COUNT(*) FROM skill_install").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM audit WHERE action = 'skill_download'").fetchone()[0] == 0
    finally:
        c.close()
    # Bearer 照旧
    client = _token_client(live_app, "bob", can_write=False)
    assert client.get(f"{BASE}/my-tester/1.0.0.zip").status_code == 200
