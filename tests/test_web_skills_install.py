"""技能区：安装提示词、下载票与下载、会话计数、接入球的 my-kb 段（任务 5）。"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import re
import zipfile

import pytest
from fastapi.testclient import TestClient

from canon.core import usage_stats
from canon.core.db import connect
from canon.identity.auth import issue_api_token
from canon.identity.users import set_status
from canon.skills import package
from canon.skills.store import NOT_FOUND_TEXT
from canon.web.app import create_app

BASE = "/api/skills"
TICKET_URL = re.compile(r"/api/skills/dl/([^/\s]+)/([^/\s]+)/([^/\s]+\.zip)")


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, data in files.items():
            zf.writestr(path, data)
    return buf.getvalue()


def _files(name="my-tester", version="1.0.0", *, needs_canon=False) -> dict[str, str]:
    toml = f'version = "{version}"\n' + ("needs_canon = true\n" if needs_canon else "")
    return {
        "SKILL.md": f"---\nname: {name}\ndescription: 打 beta 接口\n---\n# 正文\n",
        "scripts/run.py": "print('hi')\n",
        "canon-skill.toml": toml,
    }


def _publish(client, files, *, changes="这一版的改动") -> dict:
    draft = client.post(f"{BASE}/uploads", files={"file": ("pkg.zip", _zip(files), "application/zip")})
    assert draft.status_code == 201, draft.text[:400]
    vid = draft.json()["id"]
    saved = client.put(f"{BASE}/uploads/{vid}", json={"card": {"changes": changes}})
    assert saved.status_code == 200, saved.text[:400]
    done = client.post(f"{BASE}/uploads/{vid}/submit")
    assert done.status_code == 200, done.text[:400]
    return done.json()


@pytest.fixture
def people(make_account):
    for name, roles in (("boss", ["admin"]), ("alice", ["dev"]), ("bob", ["dev"]), ("carol", ["ops"])):
        make_account(name, roles)


@pytest.fixture
def shelf(live_app, people, login):
    """my-tester 1.0.0 以 admin 身份直接上架。返回 boss 的客户端。"""
    boss = login("boss")
    assert _publish(boss, _files())["status"] == "listed"
    return boss


def _package_bytes(live_app, name="my-tester", version="1.0.0") -> bytes:
    return package.package_path(live_app.settings.skills_root, name, version).read_bytes()


def _rows(live_app, sql, *args):
    c = connect(live_app.db)
    try:
        return [dict(r) for r in c.execute(sql, args)]
    finally:
        c.close()


def _prompt(client, *items, **extra):
    return client.post(f"{BASE}/install-prompt", json={"items": list(items), **extra})


def _ticket_of(prompt_text: str, name="my-tester") -> str:
    found = [m for m in TICKET_URL.finditer(prompt_text) if m.group(2) == name]
    assert found, prompt_text[:500]
    return found[0].group(1)


def _own_app(live_app, username, **overrides):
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


# ── 路由顺序 ───────────────────────────────────────────────────────────


def test_static_routes_are_registered_before_name_catchalls(live_app, shelf):
    from canon.web.api.skills import router

    order = [(r.path, sorted(r.methods or [])) for r in router.routes]
    paths = [p for p, _ in order]
    name_route = paths.index("/api/skills/{name}")
    assert paths.index("/api/skills/install-prompt") < name_route
    assert paths.index("/api/skills/dl/{ticket}/{name}/{filename}") < name_route
    # 真的走到各自的处理函数：假票是它们自己的 404，提示词端点要求登录（匿名 401，不是 405 / 被 /{name} 吞掉）
    anon = live_app()
    assert anon.get(f"{BASE}/dl/bogus/my-tester/1.0.0.zip").status_code == 404
    assert anon.post(f"{BASE}/install-prompt", json={"items": [{"name": "my-tester"}]}).status_code == 401


# ── 安装提示词 ─────────────────────────────────────────────────────────


def test_install_prompt_signs_a_ticket_and_embeds_the_download(live_app, shelf, login):
    bob = login("bob")
    r = _prompt(bob, {"name": "my-tester"})
    assert r.status_code == 200, r.text[:400]
    body = r.json()
    text = body["prompt"]

    sha = hashlib.sha256(_package_bytes(live_app)).hexdigest()
    assert "/api/skills/dl/" in text and sha in text
    assert body["items"] == [{"name": "my-tester", "version": "1.0.0", "sha256": sha}]
    assert f"到 {body['expires_at']}" in text
    assert "Bearer" not in text and "Authorization" not in text

    ticket = _ticket_of(text)
    assert [(r["username"], r["via"]) for r in _rows(live_app, "SELECT username, via FROM skill_ticket")] == [
        ("bob", "web")
    ]
    assert ticket not in str(_rows(live_app, "SELECT * FROM skill_ticket")) + str(_rows(live_app, "SELECT * FROM audit"))
    audit = _rows(live_app, "SELECT actor, detail FROM audit WHERE action = 'skill_prompt'")
    assert len(audit) == 1 and audit[0]["actor"] == "bob" and "my-tester@1.0.0" in audit[0]["detail"]


def test_install_prompt_site_comes_from_the_request_but_is_never_persisted(live_app, shelf, login):
    bob = login("bob")
    text = _prompt(bob, {"name": "my-tester"}).json()["prompt"]
    assert "http://testserver/api/skills/dl/" in text  # 没配 public_url：用请求自己的 Host
    dump = str(_rows(live_app, "SELECT * FROM audit")) + str(_rows(live_app, "SELECT * FROM skill_ticket"))
    assert "testserver" not in dump


def test_install_prompt_refusals(live_app, shelf, login):
    boss, alice, bob = shelf, login("alice"), login("bob")

    # 看不见 = 不存在
    assert _prompt(bob, {"name": "nope"}).status_code == 404
    assert boss.put(f"{BASE}/my-tester", json={"roles": ["ops"]}).status_code == 200
    hidden = _prompt(bob, {"name": "my-tester"})
    assert hidden.status_code == 404 and hidden.json()["detail"] == NOT_FOUND_TEXT
    assert _prompt(login("carol"), {"name": "my-tester"}).status_code == 200
    assert boss.put(f"{BASE}/my-tester", json={"roles": []}).status_code == 200

    # 只有被撤回的版本：看得见，但没有可装的
    assert _publish(boss, _files("my-old"))["status"] == "listed"
    assert boss.post(f"{BASE}/my-old/1.0.0/yank", json={"note": "有问题"}).status_code == 200
    gone = _prompt(bob, {"name": "my-old"})
    assert gone.status_code == 422 and "暂无可装版本" in gone.text and "my-old" in gone.text

    # 别人的待审版本：bob 指定 → 404；负责人自己装 → 200 且标「未上架版本」
    assert _publish(alice, _files("my-new", "1.0.0"))["status"] == "pending"
    assert boss.post(f"{BASE}/my-new/1.0.0/review", json={"decision": "approve"}).status_code == 200
    assert _publish(alice, _files("my-new", "1.1.0"))["status"] == "pending"
    assert _prompt(bob, {"name": "my-new", "version": "1.1.0"}).status_code == 404
    mine = _prompt(alice, {"name": "my-new", "version": "1.1.0"})
    assert mine.status_code == 200 and "未上架版本" in mine.json()["prompt"]
    assert _prompt(bob, {"name": "my-new", "version": "9.9.9"}).status_code == 404

    # 被拒的请求不留票：bob 那几次都没签
    assert _rows(live_app, "SELECT username FROM skill_ticket WHERE username = 'bob'") == []

    # 形状：1..20 个
    assert _prompt(bob).status_code == 422
    assert _prompt(bob, *[{"name": "my-tester"}] * 21).status_code == 422


def test_install_prompt_with_connect_and_needs_canon(live_app, shelf, login):
    boss = shelf
    assert _publish(boss, _files("my-kb", needs_canon=True))["status"] == "listed"
    bob = login("bob")
    plain = _prompt(bob, {"name": "my-kb"}).json()["prompt"]
    assert "`whoami`" in plain and "回网页勾上『顺带接入』重新复制" in plain
    joined = _prompt(bob, {"name": "my-kb"}, with_connect=True).json()["prompt"]
    assert "这是第二部分" in joined and "开新会话再自检" in joined


# ── 下载 ───────────────────────────────────────────────────────────────


def test_ticket_download_serves_the_exact_package(live_app, shelf, login):
    ticket = _ticket_of(_prompt(login("bob"), {"name": "my-tester"}).json()["prompt"])
    anon = live_app()  # 不带任何登录态：票就是凭据
    usage_stats.reset()
    r = anon.get(f"{BASE}/dl/{ticket}/my-tester/1.0.0.zip")

    assert r.status_code == 200, r.text[:200]
    sha = _rows(live_app, "SELECT package_sha256 FROM skill_version WHERE skill = 'my-tester'")[0]["package_sha256"]
    assert hashlib.sha256(r.content).hexdigest() == sha == hashlib.sha256(_package_bytes(live_app)).hexdigest()
    assert r.headers["cache-control"] == "private, no-store"
    assert r.headers["content-type"] == "application/zip"
    assert "my-tester-1.0.0.zip" in r.headers["content-disposition"]

    rec = _rows(live_app, "SELECT username, skill, version, via FROM skill_install")
    assert rec == [{"username": "bob", "skill": "my-tester", "version": "1.0.0", "via": "download"}]
    audit = _rows(live_app, "SELECT actor, detail FROM audit WHERE action = 'skill_download'")
    assert len(audit) == 1 and audit[0]["actor"] == "bob"
    assert '"skill": "my-tester"' in audit[0]["detail"] and '"via": "web"' in audit[0]["detail"]
    assert ticket not in audit[0]["detail"]

    c = connect(live_app.db)
    try:
        usage_stats.flush(c)
        rows = {(r["channel"], r["what"], r["status"]): r["n"] for r in c.execute("SELECT * FROM usage_daily")}
    finally:
        c.close()
    assert rows.get(("网页", "技能下载", "成功")) == 1

    # 装过之后 bob 的列表里 installed = 1.0.0
    items = login("bob").get(BASE).json()["items"]
    assert items[0]["installed"] == "1.0.0" and items[0]["action"] == "none"


def test_mcp_ticket_download_is_counted_as_mcp(live_app, shelf):
    c = connect(live_app.db)
    try:
        from canon.skills import tickets

        plain, _ = tickets.issue(c, "bob", via="mcp", items=["my-tester@1.0.0"])
    finally:
        c.close()
    usage_stats.reset()
    assert live_app().get(f"{BASE}/dl/{plain}/my-tester/1.0.0.zip").status_code == 200
    audit = _rows(live_app, "SELECT detail FROM audit WHERE action = 'skill_download'")
    assert '"via": "mcp"' in audit[0]["detail"]
    c = connect(live_app.db)
    try:
        usage_stats.flush(c)
        keys = {(r["channel"], r["what"]) for r in c.execute("SELECT * FROM usage_daily")}
    finally:
        c.close()
    assert ("mcp", "技能下载") in keys


def test_ticket_follows_current_roles_and_account_status(live_app, shelf, login):
    boss = shelf
    ticket = _ticket_of(_prompt(login("bob"), {"name": "my-tester"}).json()["prompt"])
    anon = live_app()
    url = f"{BASE}/dl/{ticket}/my-tester/1.0.0.zip"
    assert anon.get(url).status_code == 200

    # 角色被调小：技能改成只给 ops 之后，bob 手上的票立刻不能用
    assert boss.put(f"{BASE}/my-tester", json={"roles": ["ops"]}).status_code == 200
    gone = anon.get(url)
    assert gone.status_code == 404 and gone.json()["detail"] == NOT_FOUND_TEXT
    assert boss.put(f"{BASE}/my-tester", json={"roles": []}).status_code == 200
    assert anon.get(url).status_code == 200

    # 版本 / 文件名对不上、票是乱写的：都是 404，不是 401
    assert anon.get(f"{BASE}/dl/{ticket}/my-tester/9.9.9.zip").status_code == 404
    assert anon.get(f"{BASE}/dl/{ticket}/my-tester/1.0.0.tar").status_code == 404
    assert anon.get(f"{BASE}/dl/{ticket}/my-tester/1.0.0").status_code == 404
    assert anon.get(f"{BASE}/dl/{ticket}/nope/1.0.0.zip").status_code == 404
    assert anon.get(f"{BASE}/dl/not-a-ticket/my-tester/1.0.0.zip").status_code == 404

    # 过期（26 小时后）
    c = connect(live_app.db)
    try:
        c.execute("UPDATE skill_ticket SET expires_at = '2020-01-01T00:00:00+08:00'")
        assert anon.get(url).status_code == 404
        c.execute("UPDATE skill_ticket SET expires_at = '2999-01-01T00:00:00+08:00'")
        assert anon.get(url).status_code == 200
        # 停号
        set_status(c, "bob", "disabled")
    finally:
        c.close()
    assert anon.get(url).status_code == 404


def test_ticket_cannot_fetch_what_the_owner_cannot_see(live_app, shelf, login):
    """票只证明「这个账号要过包」：别人的待审版本，bob 的票也拿不到。"""
    alice = login("alice")
    assert _publish(alice, _files("my-new", "1.0.0"))["status"] == "pending"
    ticket = _ticket_of(_prompt(login("bob"), {"name": "my-tester"}).json()["prompt"])
    assert live_app().get(f"{BASE}/dl/{ticket}/my-new/1.0.0.zip").status_code == 404


def test_bearer_download(live_app, shelf, login):
    c = connect(live_app.db)
    try:
        token = issue_api_token(c, "bob", "t", can_write=False)
    finally:
        c.close()
    client = live_app()
    client.headers["Authorization"] = f"Bearer {token}"
    r = client.get(f"{BASE}/my-tester/1.0.0.zip")
    assert r.status_code == 200 and r.content == _package_bytes(live_app)
    assert r.headers["cache-control"] == "private, no-store"
    assert _rows(live_app, "SELECT username, version, via FROM skill_install") == [
        {"username": "bob", "version": "1.0.0", "via": "download"}
    ]
    audit = _rows(live_app, "SELECT detail FROM audit WHERE action = 'skill_download'")
    assert '"via": "web"' in audit[0]["detail"]
    # 版本详情的 JSON 照旧
    assert client.get(f"{BASE}/my-tester/1.0.0").json()["version"] == "1.0.0"

    assert live_app().get(f"{BASE}/my-tester/1.0.0.zip").status_code == 401
    # 会话 cookie 不行（只认 Bearer）；不存在的版本、看不见的技能一律 404
    bob = login("bob")
    assert bob.get(f"{BASE}/my-tester/1.0.0.zip").status_code == 404
    assert client.get(f"{BASE}/my-tester/2.0.0.zip").status_code == 404
    assert client.get(f"{BASE}/nope/1.0.0.zip").status_code == 404


def test_download_still_served_while_the_write_lock_is_held(live_app, shelf, login):
    ticket = _ticket_of(_prompt(login("bob"), {"name": "my-tester"}).json()["prompt"])
    anon = live_app()
    with _WriteLock(live_app.db):
        r = anon.get(f"{BASE}/dl/{ticket}/my-tester/1.0.0.zip")
    assert r.status_code == 200 and r.content == _package_bytes(live_app)
    assert _rows(live_app, "SELECT * FROM skill_install") == []  # 记不上就不记，文件照给
    assert _rows(live_app, "SELECT * FROM audit WHERE action = 'skill_download'") == []


def test_missing_package_file_is_404(live_app, shelf, login):
    ticket = _ticket_of(_prompt(login("bob"), {"name": "my-tester"}).json()["prompt"])
    package.package_path(live_app.settings.skills_root, "my-tester", "1.0.0").unlink()
    assert live_app().get(f"{BASE}/dl/{ticket}/my-tester/1.0.0.zip").status_code == 404
    assert _rows(live_app, "SELECT * FROM skill_install") == []


# ── 会话计数 ───────────────────────────────────────────────────────────


def test_session_carries_skill_counts(live_app, shelf, login):
    boss = shelf
    assert boss.get("/api/session").json()["skills"] == {"enabled": True, "updates": 0, "pending_review": 0}

    alice = login("alice")
    assert _publish(alice, _files("my-new", "1.0.0"))["status"] == "pending"
    assert boss.get("/api/session").json()["skills"] == {"enabled": True, "updates": 0, "pending_review": 1}
    assert login("bob").get("/api/session").json()["skills"]["pending_review"] == 0

    off = _own_app(live_app, "boss", skills_enabled=False)
    try:
        assert off.get("/api/session").json()["skills"] == {"enabled": False, "updates": 0, "pending_review": 0}
    finally:
        off.__exit__(None, None, None)


# ── 一键接入里的配套技能 ──────────────────────────────────────────────────


def test_quickstart_embeds_the_companion_skill_when_listed(live_app, shelf, login):
    boss = shelf
    configured = {"companion_skill": "my-kb"}
    with _own_app(live_app, "bob", **configured) as bob, _own_app(live_app, "carol", **configured) as carol:
        assert bob.post("/api/tokens/quickstart").json()["skill_install"] is None, "还没上架"
        assert _publish(boss, _files("my-kb", "1.3.0"))["status"] == "listed"
        assert boss.post("/api/tokens/quickstart").json()["skill_install"] is None, "没配配套技能的站点不带这一节"
        _check_companion(live_app, boss, bob, carol)


def _check_companion(live_app, boss, bob, carol):
    body = bob.post("/api/tokens/quickstart").json()
    text = body["skill_install"]
    assert "/api/skills/dl/" in text and "my-kb" in text
    assert body["secret"] not in text
    assert "这是第二部分：第一部分（接入 canon）做完再做这里" in text
    assert "### my-kb 1.3.0" in text
    assert [(r["username"], r["via"]) for r in _rows(live_app, "SELECT username, via FROM skill_ticket")] == [
        ("bob", "web")
    ]

    # 已经装到最新：球照样给安装提示词（重装），不省掉
    c = connect(live_app.db)
    try:
        from canon.skills import store

        store.record_install(c, "bob", "my-kb", "1.3.0", via="download")
    finally:
        c.close()
    assert "### my-kb 1.3.0" in bob.post("/api/tokens/quickstart").json()["skill_install"]

    # 看不见：None
    assert boss.put(f"{BASE}/my-kb", json={"roles": ["ops"]}).status_code == 200
    assert bob.post("/api/tokens/quickstart").json()["skill_install"] is None
    assert carol.post("/api/tokens/quickstart").json()["skill_install"] is not None


def test_quickstart_has_no_shelf_prompt_when_skills_are_off(live_app, shelf):
    assert _publish(shelf, _files("my-kb", "1.3.0"))["status"] == "listed"
    off = _own_app(live_app, "boss", skills_enabled=False, companion_skill="my-kb")
    try:
        assert off.post("/api/tokens/quickstart").json()["skill_install"] is None
    finally:
        off.__exit__(None, None, None)


# ── issue_prompt：网页与 MCP 共用的「建条目 → 签票 → 填地址 → 渲染」流水线 ──────────────


def test_issue_prompt_rejected_request_leaves_no_ticket(live_app, shelf):
    from canon.identity.access import viewer_from_db
    from canon.skills import prompt, store

    c = connect(live_app.db)
    try:
        bob = viewer_from_db(c, "bob")
        for requests in ([("nope", None)], [("my-tester", None), ("my-tester", "9.9.9")]):
            with pytest.raises(store.NotFound):
                prompt.issue_prompt(c, bob, requests, site="https://s", via="web")
        assert c.execute("SELECT COUNT(*) FROM skill_ticket").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM audit WHERE action = 'skill_prompt'").fetchone()[0] == 0
    finally:
        c.close()


def test_issue_prompt_fills_the_real_ticket_and_picks_the_channel(live_app, shelf):
    from canon.identity.access import viewer_from_db
    from canon.skills import prompt, tickets

    c = connect(live_app.db)
    try:
        bob = viewer_from_db(c, "bob")
        for via, expiry in (("web", "24 小时内有效"), ("mcp", "这张下载票在")):
            text, expires_at, items = prompt.issue_prompt(c, bob, [("my-tester", None)], site="https://s", via=via)
            ticket = _ticket_of(text)
            assert ticket and tickets.resolve(c, ticket) == ("bob", via)
            assert [i.url for i in items] == [f"https://s/api/skills/dl/{ticket}/my-tester/1.0.0.zip"]
            assert items[0].url in text and "/dl//" not in text
            assert expiry in text and expires_at in text
        # with_connect 原样传给渲染
        text, _, _ = prompt.issue_prompt(c, bob, [("my-tester", None)], site="https://s", via="web", with_connect=True)
        assert "这是第二部分" in text
    finally:
        c.close()


# ── 终审修复：装过 / 跳过之后还能再要安装提示词 ─────────────────────────────


def test_install_prompt_still_works_after_a_download(live_app, shelf, login):
    """下载过一次（记录 = 最新版，状态机的 target 变空）后，重装 / 换电脑 / 重试仍要拿得到提示词。"""
    bob = login("bob")
    ticket = _ticket_of(_prompt(bob, {"name": "my-tester"}).json()["prompt"])
    assert live_app().get(f"{BASE}/dl/{ticket}/my-tester/1.0.0.zip").status_code == 200

    again = _prompt(bob, {"name": "my-tester"})
    assert again.status_code == 200, again.text[:300]
    assert again.json()["items"][0]["version"] == "1.0.0"
    assert "/api/skills/dl/" in again.json()["prompt"]


def test_install_prompt_still_works_after_skipping_the_latest(live_app, shelf, login):
    bob = login("bob")
    ticket = _ticket_of(_prompt(bob, {"name": "my-tester"}).json()["prompt"])
    assert live_app().get(f"{BASE}/dl/{ticket}/my-tester/1.0.0.zip").status_code == 200
    assert _publish(shelf, _files(version="1.0.1"))["status"] == "listed"
    c = connect(live_app.db)
    try:
        from canon.skills import store

        store.record_skip(c, "bob", "my-tester", "1.0.1")
        c.commit()
    finally:
        c.close()

    got = _prompt(bob, {"name": "my-tester"})
    assert got.status_code == 200, got.text[:300]
    assert got.json()["items"][0]["version"] == "1.0.1"  # 没指定版本 = 最新上架版
    old = _prompt(bob, {"name": "my-tester", "version": "1.0.0"})
    assert old.status_code == 200 and old.json()["items"][0]["version"] == "1.0.0"
