"""技能区的 MCP 工具：``list_skills`` / ``skill_package`` 与 ``whoami.skills``（任务 6）。

权限口径：不读知识库文档，只按技能区自己的可见范围过滤（看不见 = 不存在）。
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import re
import zipfile

import pytest
from fastapi.testclient import TestClient

from conftest import mcp_call
from canon.agent import tools, toolspec
from canon.agent.mcp_server import INSTRUCTIONS
from canon.core.db import connect
from canon.identity.auth import issue_api_token
from canon.skills import package
from canon.web.app import create_app

BASE = "/api/skills"


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, data in files.items():
            zf.writestr(path, data)
    return buf.getvalue()


def _files(name="my-tester", version="1.0.0") -> dict[str, str]:
    return {
        "SKILL.md": f"---\nname: {name}\ndescription: 打 beta 接口\n---\n# 正文\n",
        "scripts/run.py": "print('hi')\n",
        "canon-skill.toml": f'version = "{version}"\n',
    }


def _publish(client, files, *, changes="这一版的改动") -> dict:
    draft = client.post(f"{BASE}/uploads", files={"file": ("pkg.zip", _zip(files), "application/zip")})
    assert draft.status_code == 201, draft.text[:400]
    vid = draft.json()["id"]
    assert client.put(f"{BASE}/uploads/{vid}", json={"card": {"changes": changes}}).status_code == 200
    done = client.post(f"{BASE}/uploads/{vid}/submit")
    assert done.status_code == 200, done.text[:400]
    return done.json()


def _rows(live_app, sql, *args):
    c = connect(live_app.db)
    try:
        return [dict(r) for r in c.execute(sql, args)]
    finally:
        c.close()


@pytest.fixture
def people(make_account):
    for name, roles in (("boss", ["admin"]), ("alice", ["dev"]), ("bob", ["dev"]), ("carol", ["ops"])):
        make_account(name, roles)


@pytest.fixture
def shelf(live_app, people, login):
    """my-tester 1.0.0 由 admin 直接上架。返回 boss 的网页客户端。"""
    boss = login("boss")
    assert _publish(boss, _files())["status"] == "listed"
    return boss


@pytest.fixture
def token(live_app):
    def issue(username):
        c = connect(live_app.db)
        try:
            return issue_api_token(c, username, f"{username}-agent", can_write=False)
        finally:
            c.close()

    return issue


def _pkg(live_app, name="my-tester", version="1.0.0") -> bytes:
    return package.package_path(live_app.settings.skills_root, name, version).read_bytes()


def _call(live_app, tok, name, args=None) -> dict:
    return mcp_call(live_app(), tok, name, args)


def _skill(out: dict, name="my-tester") -> dict:
    return next(s for s in out["skills"] if s["name"] == name)


def test_list_skills_lists_visible_skills_with_actions(live_app, shelf, token):
    out = _call(live_app, token("bob"), "list_skills")
    assert [s["name"] for s in out["skills"]] == ["my-tester"]
    s = out["skills"][0]
    assert s["action"] == "install" and s["target"] == "1.0.0" and s["latest"] == "1.0.0"
    assert s["installed"] is None and s["owner"] == "boss"
    assert out["site"] == "http://testserver"
    assert s["url"] == "http://testserver/skills/my-tester"
    # 只读：什么都没记
    assert _rows(live_app, "SELECT * FROM skill_install") == []


def test_reported_versions_are_recorded_and_unknown_echoed(live_app, shelf, token):
    out = _call(
        live_app,
        token("bob"),
        "list_skills",
        {"installed": [{"name": "my-tester", "version": "1.0.0"}, {"name": "nope", "version": "1.0.0"}]},
    )
    assert _skill(out)["installed"] == "1.0.0" and _skill(out)["action"] == "none"
    assert {"name": "nope", "action": "unknown"} in out["skills"]
    assert _rows(live_app, "SELECT username, skill, version, via FROM skill_install") == [
        {"username": "bob", "skill": "my-tester", "version": "1.0.0", "via": "report"}
    ]


def test_invisible_skill_is_echoed_exactly_like_a_missing_one(live_app, shelf, token):
    assert shelf.put(f"{BASE}/my-tester", json={"roles": ["dev"]}).status_code == 200
    out = _call(live_app, token("carol"), "list_skills", {"installed": [{"name": "my-tester", "version": "1.0.0"}]})
    assert out["skills"] == [{"name": "my-tester", "action": "unknown"}]
    assert _rows(live_app, "SELECT * FROM skill_install") == []


def test_archived_skill_that_was_reported_says_archived(live_app, shelf, token):
    bob = token("bob")
    _call(live_app, bob, "list_skills", {"installed": [{"name": "my-tester", "version": "1.0.0"}]})
    assert shelf.put(f"{BASE}/my-tester", json={"status": "archived"}).status_code == 200
    out = _call(live_app, bob, "list_skills", {"installed": [{"name": "my-tester", "version": "1.0.0"}]})
    assert _skill(out)["action"] == "archived" and _skill(out)["installed"] == "1.0.0"
    # 没报过的人看不见已下架的技能
    assert _call(live_app, token("alice"), "list_skills")["skills"] == []


def test_skip_silences_the_update_and_whoami_counts(live_app, shelf, token):
    bob = token("bob")
    report = [{"name": "my-tester", "version": "1.0.0"}]
    _call(live_app, bob, "list_skills", {"installed": report})
    assert _call(live_app, bob, "whoami")["skills"] == {"enabled": True, "updates": 0, "pending_review": 0}

    assert _publish(shelf, _files(version="1.0.1"))["status"] == "listed"
    assert _call(live_app, bob, "whoami")["skills"]["updates"] == 1
    assert _skill(_call(live_app, bob, "list_skills"))["action"] == "update"

    out = _call(live_app, bob, "list_skills", {"skip": [{"name": "my-tester", "version": "1.0.1"}]})
    assert _skill(out)["action"] == "none" and _skill(out)["skipped"] == "1.0.1"
    assert _call(live_app, bob, "whoami")["skills"]["updates"] == 0

    assert _publish(shelf, _files(version="1.0.2"))["status"] == "listed"
    assert _call(live_app, bob, "whoami")["skills"]["updates"] == 1


def test_rollback_after_yank_cannot_be_skipped(live_app, shelf, token):
    assert _publish(shelf, _files(version="1.0.1"))["status"] == "listed"
    assert _publish(shelf, _files(version="1.0.2"))["status"] == "listed"
    bob = token("bob")
    _call(live_app, bob, "list_skills", {"installed": [{"name": "my-tester", "version": "1.0.2"}]})
    assert shelf.post(f"{BASE}/my-tester/1.0.2/yank", json={"note": "有 bug"}).status_code == 200

    out = _call(live_app, bob, "list_skills")
    s = _skill(out)
    assert s["action"] == "rollback" and s["target"] == "1.0.1" and s["withdrawn_note"] == "有 bug"
    assert _call(live_app, bob, "whoami")["skills"]["updates"] == 1

    out = _call(live_app, bob, "list_skills", {"skip": [{"name": "my-tester", "version": "1.0.1"}]})
    assert _skill(out)["action"] == "rollback"
    assert _call(live_app, bob, "whoami")["skills"]["updates"] == 1


def test_skill_package_latest_old_and_pending(live_app, shelf, token, login):
    bob = token("bob")
    out = _call(live_app, bob, "skill_package", {"name": "my-tester"})
    assert out["name"] == "my-tester" and out["version"] == "1.0.0" and out["listed"] is True
    assert "/api/skills/dl/" in out["download_url"] and out["download_url"].startswith("http://testserver/")
    assert out["sha256"] == hashlib.sha256(_pkg(live_app)).hexdigest()
    assert out["size"] == len(_pkg(live_app)) and out["expires_at"]
    assert out["download_url"] in out["steps"] and out["sha256"] in out["steps"]
    assert "Bearer" not in out["steps"] and "Authorization" not in out["steps"]
    assert set(out["card"]) == {"requires", "setup", "check", "user_todo", "recommends", "needs_canon"}
    assert [r["via"] for r in _rows(live_app, "SELECT via FROM skill_ticket")] == ["mcp"]

    assert _publish(shelf, _files(version="1.0.1"))["status"] == "listed"
    assert _call(live_app, bob, "skill_package", {"name": "my-tester"})["version"] == "1.0.1"
    old = _call(live_app, bob, "skill_package", {"name": "my-tester", "version": "1.0.0"})
    assert old["version"] == "1.0.0" and old["sha256"] == hashlib.sha256(_pkg(live_app)).hexdigest()

    # 负责人拿自己的待审版本：listed False；别人看不见这个技能
    assert _publish(login("alice"), _files("my-new", "1.0.0"))["status"] == "pending"
    mine = _call(live_app, token("alice"), "skill_package", {"name": "my-new", "version": "1.0.0"})
    assert mine["listed"] is False and mine["version"] == "1.0.0"
    refused = _call(live_app, token("alice"), "skill_package", {"name": "my-new"})
    assert refused["ok"] is False and refused["code"] == "invalid" and "暂无可装版本" in refused["reason"]
    assert _call(live_app, bob, "skill_package", {"name": "my-new", "version": "1.0.0"})["code"] == "not_found"


def test_skill_package_refusals(live_app, shelf, token):
    bob = token("bob")
    out = _call(live_app, bob, "skill_package", {"name": "nope"})
    assert out["ok"] is False and out["code"] == "not_found"
    out = _call(live_app, bob, "skill_package", {"name": "my-tester", "version": "9.9.9"})
    assert out["ok"] is False and out["code"] == "invalid"

    # 看不见的技能永远先报 not_found，哪怕版本也不对
    assert shelf.put(f"{BASE}/my-tester", json={"roles": ["dev"]}).status_code == 200
    carol = token("carol")
    for version in (None, "1.0.0", "9.9.9"):
        out = _call(live_app, carol, "skill_package", {"name": "my-tester", "version": version})
        assert out["ok"] is False and out["code"] == "not_found", version
    assert _rows(live_app, "SELECT * FROM skill_ticket") == []  # 被拒的请求不留票

    # （不是列表、列表里不是对象这两种，MCP 协议层按 schema 就挡掉了；这里是 schema 放过的）
    bad = [
        [{"name": "my-tester"}],
        [{"name": 1, "version": "1.0.0"}],
        [{"name": "my-tester", "version": 1}],
        [{"name": "my-tester", "version": "1.0.0"}] * 201,
    ]
    for value in bad:
        for key in ("installed", "skip"):
            out = _call(live_app, bob, "list_skills", {key: value})
            assert out["ok"] is False and out["code"] == "invalid", (key, value)
    assert _rows(live_app, "SELECT * FROM skill_install") == []


def test_garbage_versions_are_not_recorded(live_app, shelf, token):
    out = _call(live_app, token("bob"), "list_skills", {"installed": [{"name": "my-tester", "version": "latest"}]})
    assert _skill(out)["installed"] is None and _skill(out)["action"] == "install"
    assert _rows(live_app, "SELECT * FROM skill_install") == []


def test_skills_off(live_app, shelf, token):
    bob = token("bob")
    client = TestClient(create_app(dataclasses.replace(live_app.settings, skills_enabled=False)), follow_redirects=False)
    client.__enter__()
    try:
        for name, args in (("list_skills", {}), ("skill_package", {"name": "my-tester"})):
            out = mcp_call(client, bob, name, args)
            assert out["ok"] is False and out["code"] == "skills_off", name
        me = mcp_call(client, bob, "whoami")
        assert me["skills"] == {"enabled": False, "updates": 0, "pending_review": 0}
        assert "skills" not in me["server"]["features"]
    finally:
        client.__exit__(None, None, None)
    assert _rows(live_app, "SELECT * FROM skill_ticket") == []


def test_whoami_features_and_api_version(live_app, shelf, token):
    me = _call(live_app, token("boss"), "whoami")
    assert "skills" in me["server"]["features"]
    assert me["server"]["api_version"] == 1
    assert me["skills"]["enabled"] is True


def test_instructions_item_11():
    assert "11." in INSTRUCTIONS and "list_skills" in INSTRUCTIONS and "一个会话只问一次" in INSTRUCTIONS
    assert "skill_package" in INSTRUCTIONS and ".canon-skill.json" in INSTRUCTIONS


def test_not_on_the_rest_mirror(live_app, shelf, token):
    assert toolspec.SURFACES["list_skills"] == (toolspec.MCP,)
    assert toolspec.SURFACES["skill_package"] == (toolspec.MCP,)
    client = live_app()
    headers = {"Authorization": f"Bearer {token('bob')}"}
    assert client.post("/api/tools/list_skills", json={}, headers=headers).status_code == 404
    assert client.post("/api/tools/skill_package", json={"name": "my-tester"}, headers=headers).status_code == 404


def test_tools_refuse_outside_the_mcp_surface(live_app, shelf):
    from canon.identity.access import viewer_from_db

    c = connect(live_app.db)
    try:
        viewer = viewer_from_db(c, "bob")
        for name, kwargs in (("list_skills", {}), ("skill_package", {"name": "my-tester"})):
            fn = getattr(tools, name)
            for ctx in (None, toolspec.ToolContext(surface=toolspec.CHAT)):
                out = fn(c, viewer, settings=live_app.settings, ctx=ctx, **kwargs)
                assert out["ok"] is False and out["code"] == "invalid"
    finally:
        c.close()


def test_package_download_via_mcp_ticket_counts_as_mcp(live_app, shelf, token):
    out = _call(live_app, token("bob"), "skill_package", {"name": "my-tester"})
    path = re.search(r"/api/skills/dl/.+", out["download_url"]).group(0)
    r = live_app().get(path)
    assert r.status_code == 200 and r.content == _pkg(live_app)
    audit = _rows(live_app, "SELECT detail FROM audit WHERE action = 'skill_download'")
    assert '"via": "mcp"' in audit[0]["detail"]
    # 票明文只出现在下载地址里：库与审计里没有
    ticket = out["download_url"].split("/dl/")[1].split("/")[0]
    dump = str(_rows(live_app, "SELECT * FROM skill_ticket")) + str(_rows(live_app, "SELECT * FROM audit"))
    assert ticket not in dump


def test_tool_level_shape_guards(live_app, shelf):
    from canon.identity.access import viewer_from_db

    c = connect(live_app.db)
    try:
        viewer = viewer_from_db(c, "bob")
        ctx = toolspec.ToolContext(surface=toolspec.MCP, site="http://x")
        for kwargs in ({"installed": "x"}, {"skip": ["my-tester"]}, {"installed": {"name": "a", "version": "1"}}):
            out = tools.list_skills(c, viewer, settings=live_app.settings, ctx=ctx, **kwargs)
            assert out["ok"] is False and out["code"] == "invalid", kwargs
        for kwargs in ({"name": 3}, {"name": "my-tester", "version": 1}):
            out = tools.skill_package(c, viewer, settings=live_app.settings, ctx=ctx, **kwargs)
            assert out["ok"] is False and out["code"] == "invalid", kwargs
    finally:
        c.close()


def test_list_skills_still_answers_while_the_write_lock_is_held(live_app, shelf):
    from canon.identity.access import viewer_from_db

    c = connect(live_app.db)
    holder = connect(live_app.db)
    try:
        viewer = viewer_from_db(c, "bob")
        ctx = toolspec.ToolContext(surface=toolspec.MCP, site="http://x")
        holder.execute("BEGIN IMMEDIATE")
        try:
            out = tools.list_skills(
                c, viewer, installed=[{"name": "my-tester", "version": "1.0.0"}], settings=live_app.settings, ctx=ctx
            )
        finally:
            holder.rollback()
    finally:
        holder.close()
        c.close()
    # 记账写不进去就不记，但答案照给（报上来的版本盖过记录）
    assert _skill(out)["installed"] == "1.0.0" and _skill(out)["action"] == "none"
    assert _rows(live_app, "SELECT * FROM skill_install") == []


def test_skill_package_still_gives_the_latest_after_it_was_installed(live_app, shelf, token):
    bob = token("bob")
    _call(live_app, bob, "list_skills", {"installed": [{"name": "my-tester", "version": "1.0.0"}]})
    out = _call(live_app, bob, "list_skills", {})
    assert _skill(out)["installed"] == "1.0.0" and _skill(out)["action"] == "none"
    pkg = _call(live_app, bob, "skill_package", {"name": "my-tester"})
    assert pkg.get("ok") is not False, pkg
    assert pkg["version"] == "1.0.0" and pkg["sha256"] == hashlib.sha256(_pkg(live_app)).hexdigest()


def test_list_skills_with_installed_survives_a_short_write_lock_through_the_mcp_path(live_app, shelf, token, monkeypatch):
    """走 ``mcp_server._run``：记账放弃后，同一条连接上写 ``mcp_tool`` 审计仍要肯等到锁释放（busy_timeout 已还原）。

    锁要正好在记账开始时被占上（之前的鉴权等步骤也会等锁，占得太早它们先把锁等没了）：包一层 ``best_effort``，
    进去之前先在另一条连接上 ``BEGIN IMMEDIATE``，约 1 秒后释放。"""
    import threading
    import time

    from canon.skills import store

    real = store.best_effort
    holder = connect(live_app.db)
    state = {"gave_up": None}

    def hold_then_book(conn, fn, **kw):
        holder.execute("BEGIN IMMEDIATE")
        threading.Timer(1.0, holder.rollback).start()
        state["gave_up"] = real(conn, fn, **kw)
        return state["gave_up"]

    monkeypatch.setattr(store, "best_effort", hold_then_book)
    tok = token("bob")
    client = live_app()
    try:
        out = mcp_call(client, tok, "list_skills", {"installed": [{"name": "my-tester", "version": "1.0.0"}]})
    finally:
        time.sleep(1.1)  # 等 Timer 把锁放掉再关
        holder.close()
    assert state["gave_up"] is False  # 记账确实撞上了锁、放弃了
    assert _skill(out)["installed"] == "1.0.0" and _skill(out)["action"] == "none"
    # 审计最终写上了（它在同一条连接上等到了锁释放）
    assert any("list_skills" in r["detail"] for r in _rows(live_app, "SELECT detail FROM audit WHERE action = 'mcp_tool'"))
