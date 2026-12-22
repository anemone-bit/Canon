"""whoami 与会话载荷：我是谁、这枚 token 能不能写、写回开没开、有几条待办。"""

from __future__ import annotations

import dataclasses
import shutil

import pytest

from conftest import mcp_call
from canon.agent import tools, toolspec
from canon.agent.toolspec import ToolContext
from canon.core.config import WRITEBACK_OFF, LlmSettings, Settings
from canon.core.scopes import ALL
from canon.core.db import connect, init_schema
from canon.identity.access import Viewer, set_role_write_scopes, viewer_for, viewer_from_db
from canon.identity.auth import issue_api_token
from canon.identity.users import create_user
from canon.indexing.indexer import Indexer
from canon.writeback import readiness
from canon.writeback.counts import can_write_somewhere, counts_for


@pytest.fixture
def kb(conn, tmp_path, mini_kb):
    root = tmp_path / "kb"
    shutil.copytree(mini_kb, root)
    (root / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")
    (root / "00-目录细则.md").write_text("# 目录细则\n", encoding="utf-8")
    Indexer(conn).full_rebuild(root)
    create_user(conn, "lisi", "pw-123456", roles=["dev"], display_name="李四")
    set_role_write_scopes(conn, "dev", [("program", True), ("program/databases", False)])
    settings = Settings(kb_root=root, db_path=tmp_path / "index.db", writeback_enabled=True)
    return conn, settings


def _lisi(conn, *, write_allowed=True, token=None):
    return viewer_from_db(conn, "lisi", write_allowed=write_allowed, token_name=token)


def _contribution(conn, **kw):
    row = {
        "created_at": "2026-10-01T00:00:00+08:00",
        "updated_at": "2026-10-01T00:00:00+08:00",
        "author": "zhangsan",
        "channel": "web",
        "type": "error",
        "target_dir": "program/apis/crm",
        "description": "x",
        "status": "pending",
        "claimed_by": None,
        "author_seen": 1,
    }
    row.update(kw)
    cols = ", ".join(row)
    marks = ", ".join("?" * len(row))
    conn.execute(f"INSERT INTO contribution ({cols}) VALUES ({marks})", tuple(row.values()))


# ── whoami ───────────────────────────────────────────────────────


def test_whoami_describes_the_caller_and_the_token(kb):
    conn, settings = kb
    me = tools.whoami(
        conn,
        _lisi(conn, token="lisi-laptop"),
        settings=settings,
        ctx=ToolContext(surface=toolspec.MCP, site="https://kb.example.com"),
    )
    assert set(me) == {"user", "token", "writeback", "write", "counts", "rule_docs", "site", "server", "skills"}
    assert me["user"] == {"username": "lisi", "display_name": "李四", "roles": ["dev"]}
    assert me["token"] == {"name": "lisi-laptop", "can_write": True}
    assert me["write"] == {
        "can_write_any": True,
        "rules": [{"prefix": "program/databases", "allow": False}, {"prefix": "program", "allow": True}],
    }
    assert me["rule_docs"] == ["00-目录细则", "AGENTS"], "根级文档，去掉 README"
    assert me["site"] == "https://kb.example.com"
    assert me["server"]["api_version"] == 1
    # 这份知识库副本不是 git 仓库：开着，但没就绪；lisi 不是 admin，只看到通用提示，
    # 不是带路径 / git stderr 的真实原因（见 test_only_admins_see_the_real_writeback_reason）
    assert me["writeback"] == {
        "enabled": True,
        "ready": False,
        "reason": readiness.GENERIC_NOT_READY_REASON,
    }


def test_a_read_only_token_says_so(kb):
    conn, settings = kb
    me = tools.whoami(conn, _lisi(conn, write_allowed=False, token="ro"), settings=settings)
    assert me["token"] == {"name": "ro", "can_write": False}
    assert me["write"]["can_write_any"] is False
    assert me["site"] == "", "没有上下文就不编站点"


def test_writeback_off(kb):
    """lisi 不是 admin：关着时也只看到通用提示，不是 WRITEBACK_OFF 那句带环境变量名的原文
    （admin 看到的真原文见 test_only_admins_see_the_real_writeback_reason）。"""
    conn, settings = kb
    off = Settings(kb_root=settings.kb_root, db_path=settings.db_path)
    assert tools.whoami(conn, _lisi(conn), settings=off)["writeback"] == {
        "enabled": False,
        "ready": False,
        "reason": readiness.GENERIC_DISABLED_REASON,
    }


def test_only_admins_see_the_real_writeback_reason(kb):
    """reason 可能带 maint_dir 的绝对路径、git stderr（本地远端路径）——这些细节只该
    下发给 admin，其余人一律看通用提示。"""
    conn, settings = kb
    admin = viewer_for("boss", ["admin"])

    off = Settings(kb_root=settings.kb_root, db_path=settings.db_path)
    assert tools.whoami(conn, _lisi(conn), settings=off)["writeback"]["reason"] == (
        readiness.GENERIC_DISABLED_REASON
    )
    assert tools.whoami(conn, admin, settings=off)["writeback"]["reason"] == WRITEBACK_OFF

    not_ready_for_non_admin = tools.whoami(conn, _lisi(conn), settings=settings)["writeback"]
    assert not_ready_for_non_admin["reason"] == readiness.GENERIC_NOT_READY_REASON

    not_ready_for_admin = tools.whoami(conn, admin, settings=settings)["writeback"]
    assert "git" in not_ready_for_admin["reason"]


def test_an_admin_writes_everything_it_sees(kb):
    conn, settings = kb
    me = tools.whoami(conn, viewer_for("boss", ["admin"], write_allowed=True), settings=settings)
    assert me["write"]["rules"] == [{"prefix": "*", "allow": True}]


def test_rule_docs_follow_the_wall(kb):
    conn, settings = kb
    narrow = Viewer(user_id="x", roles=("x",), scopes=(("x", (("program", True),)),))
    assert tools.whoami(conn, narrow, settings=settings)["rule_docs"] == []


def test_features_come_from_the_registered_tools(kb, monkeypatch):
    conn, settings = kb
    monkeypatch.setitem(toolspec.SURFACES, "submit_contribution", (toolspec.MCP,))
    monkeypatch.setitem(toolspec.SURFACES, "submit_triage", (toolspec.TRIAGE,))
    features = tools.whoami(conn, _lisi(conn), settings=settings)["server"]["features"]
    assert "contributions" in features
    assert "triage" not in features, "没配模型就没有预处理"


def test_features_list_what_is_live(kb):
    """write_kb、contributions、review 已上 mcp 面；triage 还要配了模型才有——
    server.features 照实只回上了面的。refusal_codes（拒绝带 code）不是工具，无条件有。"""
    conn, settings = kb
    assert tools.whoami(conn, _lisi(conn), settings=settings)["server"]["features"] == [
        "write_kb",
        "contributions",
        "review",
        "skills",
        "refusal_codes",
    ]


def test_triage_sits_between_review_and_refusal_codes(kb):
    conn, settings = kb
    with_llm = dataclasses.replace(
        settings,
        llm=LlmSettings(provider="openai", base_url=None, api_key="sk-x", model="gpt-x"),
        triage_enabled=True,
    )
    assert tools.whoami(conn, _lisi(conn), settings=with_llm)["server"]["features"] == [
        "write_kb",
        "contributions",
        "review",
        "triage",
        "skills",
        "refusal_codes",
    ]


def test_triage_needs_both_a_surface_and_a_configured_model(kb, monkeypatch):
    """triage 要同时满足两个条件：submit_triage 上了某个面，**而且**预处理开着（配了模型 + 开关）。
    单独满足哪一个都不该出现，两个都满足了才出现。"""
    conn, settings = kb
    with_llm = Settings(
        kb_root=settings.kb_root,
        db_path=settings.db_path,
        writeback_enabled=True,
        llm=LlmSettings(provider="openai", base_url=None, api_key="sk-x", model="gpt-x"),
        triage_enabled=True,
    )
    # 配了模型，但 submit_triage 不在任何面上：不出现（本任务把它加进 SURFACES 了，先摘掉再验）
    monkeypatch.delitem(toolspec.SURFACES, "submit_triage", raising=False)
    assert "triage" not in tools.whoami(conn, _lisi(conn), settings=with_llm)["server"]["features"]

    monkeypatch.setitem(toolspec.SURFACES, "submit_triage", (toolspec.TRIAGE,))
    # 上了面，但没配模型：仍然不出现
    assert "triage" not in tools.whoami(conn, _lisi(conn), settings=settings)["server"]["features"]
    # 上了面、配了模型，但预处理开关没开（默认关）：仍然不出现
    model_only = dataclasses.replace(with_llm, triage_enabled=False)
    assert "triage" not in tools.whoami(conn, _lisi(conn), settings=model_only)["server"]["features"]
    # 两个条件都满足：才出现
    assert "triage" in tools.whoami(conn, _lisi(conn), settings=with_llm)["server"]["features"]


# ── counts ────────────────────────────────────────────────
def test_counts(kb):
    conn, _ = kb
    _contribution(conn)  # 我能审
    _contribution(conn, target_dir="program/databases")  # 扣掉的目录：不能审
    _contribution(conn, target_dir="requirements/PRD")  # 没有写权限
    _contribution(conn, author="lisi")  # 自己提的不能审
    _contribution(conn, status="todo")  # 能修
    _contribution(conn, status="todo", claimed_by="lisi")  # 能修，且是我认领的
    _contribution(conn, status="landed", author="lisi", author_seen=0)  # 我提的有更新
    got = counts_for(conn, _lisi(conn, write_allowed=False))
    assert got == {"review": 1, "todo": 2, "todo_claimed_by_me": 1, "mine_unseen": 1}, (
        "只读 token 也照样知道自己有几条待办"
    )


def test_todo_claimed_by_me_requires_visibility(kb):
    """认领的待修复在一个自己看不见的目录下（这里用 dev 角色看不见的 sensitive/）：
    不该被算进「我认领着的」——这道墙和 ``todo`` 本身是同一道。"""
    conn, _ = kb
    _contribution(conn, status="todo", claimed_by="lisi", target_dir="sensitive")
    got = counts_for(conn, _lisi(conn, write_allowed=False))
    assert got["todo"] == 0
    assert got["todo_claimed_by_me"] == 0


def test_admins_also_count_pending_proposals(kb):
    conn, _ = kb
    conn.execute(
        "INSERT INTO proposal (created_at, updated_at, author, author_kind, kind, content, rationale) "
        "VALUES ('t', 't', 'lisi', 'human', 'delete', '', 'r')"
    )
    assert counts_for(conn, viewer_for("boss", ["admin"]))["review"] == 1
    assert counts_for(conn, _lisi(conn))["review"] == 0, "提案审核权现在仍只在 admin"


def test_nobody_gets_zeros(kb):
    conn, _ = kb
    assert counts_for(conn, Viewer(user_id=None, roles=(), scopes=())) == {
        "review": 0,
        "todo": 0,
        "todo_claimed_by_me": 0,
        "mine_unseen": 0,
    }


# ── 经 MCP 与 REST ───────────────────────────────────────────────


def test_whoami_through_mcp_and_rest(wb_live):
    token = wb_live.account(
        "lisi", ["dev"], display_name="李四", write_rules={"dev": [("program", True)]}, can_write=True
    )
    client = wb_live(public_url="https://kb.example.com")
    me = mcp_call(client, token, "whoami")
    assert me["token"] == {"name": "lisi-laptop", "can_write": True}
    assert me["writeback"] == {"enabled": True, "ready": True, "reason": None}
    assert me["site"] == "https://kb.example.com"
    rest = client.post("/api/tools/whoami", json={}, headers={"Authorization": f"Bearer {token}"})
    assert rest.status_code == 200 and rest.json()["result"]["user"]["username"] == "lisi"


def test_whoami_takes_the_forwarded_host_without_a_public_url(wb_live):
    token = wb_live.account("lisi", ["dev"])
    me = mcp_call(
        wb_live(),
        token,
        "whoami",
        headers={"X-Forwarded-Host": "kb.example.com", "X-Forwarded-Proto": "https"},
    )
    assert me["site"] == "https://kb.example.com", "反代回源的 Host 是源站 IP，不能拿它拼链接"


# ── 会话载荷 ─────────────────────────────────────────────────────


def _grant(live_app, role, rules):
    c = connect(live_app.db)
    init_schema(c)
    set_role_write_scopes(c, role, rules)
    c.close()


def test_the_session_carries_writeback_can_write_any_and_counts(make_account, login, live_app):
    make_account("lisi", ["dev"])
    make_account("petra", ["product"])
    _grant(live_app, "dev", [("program", True)])
    body = login("lisi").get("/api/session").json()
    assert body["can_write_any"] is True
    assert body["writeback"]["enabled"] is True
    assert body["writeback"]["ready"] is False, "live_app 的知识库副本不是 git 仓库"
    assert body["counts"] == {"review": 0, "todo": 0, "todo_claimed_by_me": 0, "mine_unseen": 0}
    assert "proposals_enabled" not in body, "没有这个字段"
    assert login("petra").get("/api/session").json()["can_write_any"] is False


def test_the_login_response_has_the_same_shape(make_account, live_app):
    make_account("lisi", ["dev"])
    _grant(live_app, "dev", [("program", True)])
    body = live_app().post("/api/session", json={"username": "lisi", "password": "pw-123456"}).json()
    assert body["can_write_any"] is True and "writeback" in body and "counts" in body


def test_a_read_only_token_session_cannot_write(make_account, live_app):
    make_account("lisi", ["dev"])
    _grant(live_app, "dev", [("program", True)])
    c = connect(live_app.db)
    init_schema(c)
    token = issue_api_token(c, "lisi", "ro")
    c.close()
    body = live_app().get("/api/session", headers={"Authorization": f"Bearer {token}"}).json()
    assert body["can_write_any"] is False


# ── can_write_any 要看得见才算数（能写 = 看得见 ∩ 写规则） ───────
#
# Viewer.can_write_any 只问「可写 ∧ 有放行的写规则」，不管那条规则扣的目录看不看得见、
# 是不是被路径闸门（sensitive/ 等）永远拦死。can_write_somewhere 按"真的有目录能落笔"
# 重新判——whoami.write.can_write_any 与会话的 can_write_any 都改走它。


def test_a_write_rule_on_an_invisible_dir_does_not_count_as_writable(kb):
    """dev 唯一的写规则配在它看不见的目录上：旧口径 Viewer.can_write_any 会误判成 True，
    这正「能写 = 看得见 ∩ 写规则」交集口径要堵的洞。"""
    conn, settings = kb
    viewer = Viewer(
        user_id="x",
        roles=("x",),
        scopes=(("x", (("program", True),)),),  # 看得见 program，看不见 requirements
        write_scopes=(("x", (("requirements", True),)),),  # 唯一的写规则却配在 requirements
        write_allowed=True,
    )
    assert viewer.can_write_any is True, "旧口径在这里就该是错的——下面两行才是新口径"
    assert can_write_somewhere(conn, viewer) is False
    assert tools.whoami(conn, viewer, settings=settings)["write"]["can_write_any"] is False


# ── 没有文档的新目录也该算一个能落笔的候选 ──────────


def test_can_write_somewhere_counts_a_visible_allow_prefix_with_no_docs_yet(kb):
    """场景：角色唯一的写规则是 ``program/apis/newsvc``——这个目录还没有任何文档，不在
    索引里。can_write_somewhere 原来只遍历 index_dirs，会因为这个目录压根不在索引里就
    误判成 False；但后台「签可写 token」的入口仍按 has_write_grant 判，会给 True，
    两边对不上，write_kb 在这个目录里新建第一篇文档时也会莫名其妙地回「你没有任何目录
    的写权限」。"""
    conn, settings = kb
    viewer = Viewer(
        user_id="x",
        roles=("x",),
        scopes=(("x", (("program", True),)),),  # 看得见整个 program/
        write_scopes=(("x", (("program/apis/newsvc", True),)),),  # 唯一的写规则指向新目录
        write_allowed=True,
    )
    assert can_write_somewhere(conn, viewer) is True
    assert tools.whoami(conn, viewer, settings=settings)["write"]["can_write_any"] is True


def test_can_write_somewhere_still_respects_invisibility_for_a_docless_prefix(kb):
    """同一个没有文档的新目录，如果这个角色根本看不见它——仍然不算数。"""
    conn, settings = kb
    viewer = Viewer(
        user_id="x",
        roles=("x",),
        scopes=(("x", (("business_documentation", True),)),),  # 看不见 program/
        write_scopes=(("x", (("program/apis/newsvc", True),)),),
        write_allowed=True,
    )
    assert can_write_somewhere(conn, viewer) is False


def test_can_write_somewhere_still_respects_the_sensitive_hard_wall_for_a_docless_prefix(kb):
    """同一个没有文档的新目录，如果落在 sensitive/ 下——路径闸门永远拦着，仍然不算数。"""
    conn, settings = kb
    viewer = Viewer(
        user_id="x",
        roles=("x",),
        scopes=(("x", ((ALL, True),)),),  # 看得见全库，含 sensitive/
        write_scopes=(("x", (("sensitive", True),)),),
        write_allowed=True,
    )
    assert can_write_somewhere(conn, viewer) is False


def test_the_session_also_ignores_a_write_rule_on_an_invisible_dir(make_account, login, live_app):
    """product 角色看得见 business_documentation / requirements / program/pages，看不见
    program/apis——给它配一条只覆盖 program/apis 的写规则，会话的 can_write_any 仍须是 False。"""
    make_account("petra", ["product"])
    _grant(live_app, "product", [("program/apis", True)])
    body = login("petra").get("/api/session").json()
    assert body["can_write_any"] is False


def test_the_login_response_agrees_with_the_session_for_the_same_invisible_write_rule(
    make_account, live_app
):
    """登录响应（``POST /api/session``）与读会话（``GET /api/session``）走的是同一条
    ``_payload_for``：同一个账号、同一条看不见目录上的写规则，两边必须给出同一个
    can_write_any。"""
    make_account("petra", ["product"])
    _grant(live_app, "product", [("program/apis", True)])
    login_body = live_app().post(
        "/api/session", json={"username": "petra", "password": "pw-123456"}
    ).json()
    assert login_body["can_write_any"] is False


def test_an_admin_with_a_writable_credential_can_write_something(kb):
    conn, settings = kb
    me = tools.whoami(conn, viewer_for("boss", ["admin"], write_allowed=True), settings=settings)
    assert me["write"]["can_write_any"] is True


def test_an_admin_with_a_read_only_token_cannot_write(kb):
    conn, settings = kb
    me = tools.whoami(conn, viewer_for("boss", ["admin"], write_allowed=False), settings=settings)
    assert me["write"]["can_write_any"] is False


def test_git_sync_is_a_feature_only_when_the_bare_repo_is_configured(kb, tmp_path):
    conn, settings = kb
    assert "git_sync" not in tools.whoami(conn, _lisi(conn), settings=settings)["server"]["features"]
    on = dataclasses.replace(settings, bare_repo=tmp_path / "canon.git")
    assert tools.whoami(conn, _lisi(conn), settings=on)["server"]["features"][-1] == "git_sync"


def test_refusal_codes_comes_before_git_sync(kb, tmp_path):
    conn, settings = kb
    on = dataclasses.replace(settings, bare_repo=tmp_path / "canon.git")
    assert tools.whoami(conn, _lisi(conn), settings=on)["server"]["features"][-2:] == ["refusal_codes", "git_sync"]


def test_only_admins_get_the_sync_section(kb, tmp_path):
    conn, settings = kb
    on = dataclasses.replace(settings, bare_repo=tmp_path / "canon.git")
    ctx = ToolContext(surface=toolspec.MCP, site="https://kb.example.com")
    assert "sync" not in tools.whoami(conn, _lisi(conn), settings=on, ctx=ctx)
    create_user(conn, "boss", "pw-123456", roles=["admin"])
    rw = tools.whoami(conn, viewer_from_db(conn, "boss", write_allowed=True), settings=on, ctx=ctx)
    assert rw["sync"] == {"git_url": "https://kb.example.com/git/canon.git", "can_push": True}
    ro = tools.whoami(conn, viewer_from_db(conn, "boss", write_allowed=False), settings=on, ctx=ctx)
    assert ro["sync"]["can_push"] is False
    assert "sync" not in tools.whoami(conn, viewer_from_db(conn, "boss", write_allowed=True), settings=settings, ctx=ctx)


def test_whoami_skills_counts_are_off_without_settings(kb):
    conn, _ = kb
    assert tools.whoami(conn, _lisi(conn))["skills"] == {"enabled": False, "updates": 0, "pending_review": 0}
