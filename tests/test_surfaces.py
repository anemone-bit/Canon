"""四个工具面：mcp / chat / triage / rest 各开哪些工具，以及 REST 镜像的过滤。

这一份是安全边界的穷举：rest 面就是 /api/tools/{name}，它接受会话 cookie——写入与审核类
工具一个都不许出现在那里。**以后每加一个工具，就在 EXPECTED 里把它放进该放的面**；
写入与审核类再进 WRITE_AND_REVIEW。
"""

from __future__ import annotations

import dataclasses

import pytest

from conftest import mcp_call
from canon.agent import tools, toolspec
from canon.agent.mcp_server import _audit_args, agent_label
from canon.agent.toolspec import ToolContext
from canon.core.db import connect
from canon.core.site import site_url
from canon.identity.access import viewer_for
from canon.indexing.gitsync import head_sha

READ8 = {
    "search_kb",
    "get_doc",
    "get_service_facts",
    "find_api",
    "find_table",
    "list_related",
    "list_services",
    "get_index",
}
EXPECTED = {
    "mcp": READ8
    | {"propose_edit", "whoami", "docs_for_repo", "write_kb"}
    | {"submit_contribution", "list_queue", "get_contribution", "review_contribution", "update_todo", "review_proposal"}
    | {"list_skills", "skill_package"},
    "chat": READ8,
    "triage": READ8 | {"submit_triage"},
    "rest": READ8 | {"propose_edit", "whoami", "docs_for_repo"},
}
#: 写入与审核类：只许开在 mcp 面上
WRITE_AND_REVIEW: set[str] = {
    "write_kb",
    "submit_contribution",
    "list_queue",
    "get_contribution",
    "review_contribution",
    "update_todo",
    "review_proposal",
}


@pytest.mark.parametrize("surface", sorted(EXPECTED))
def test_each_surface_opens_exactly_these_tools(surface):
    assert set(toolspec.names(surface)) == EXPECTED[surface]


def test_there_are_exactly_five_surfaces():
    assert toolspec.SURFACE_NAMES == ("mcp", "chat", "triage", "rest", "bot")
    for name, surfaces in toolspec.SURFACES.items():
        assert set(surfaces) <= set(toolspec.SURFACE_NAMES), name
        assert surfaces, f"{name} 一个面都不开，那它就不该存在"


def test_write_and_review_tools_live_only_on_mcp():
    for name in WRITE_AND_REVIEW:
        assert toolspec.SURFACES[name] == (toolspec.MCP,), name
        assert name not in toolspec.names(toolspec.REST)
        assert name not in toolspec.names(toolspec.CHAT)
        assert name not in toolspec.names(toolspec.TRIAGE)


def test_call_refuses_a_tool_that_is_not_on_the_callers_surface(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(KeyError):
        tools.call(
            conn,
            viewer_for("boss", ["admin"]),
            "propose_edit",
            None,
            ToolContext(surface=toolspec.CHAT),
            content="# x\n",
            rationale="试",
        )


def test_call_accepts_a_tool_on_the_callers_surface(indexed_mini):
    conn, _ = indexed_mini
    out = tools.call(conn, viewer_for("boss", ["admin"]), "get_index", None, ToolContext(surface=toolspec.REST))
    assert out["docs"] == 9


def test_a_forged_context_is_a_type_error(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(TypeError):
        tools.call(conn, viewer_for("boss", ["admin"]), "get_index", None, {"surface": "mcp"})


# ── REST 镜像 ────────────────────────────────────────────────────


def test_the_rest_listing_is_the_rest_surface(app_client):
    assert app_client.get("/api/tools").json()["tools"] == list(toolspec.names(toolspec.REST))


NOT_ON_REST = sorted(set(tools.TOOL_NAMES) - set(toolspec.names(toolspec.REST)))


@pytest.mark.parametrize("name", NOT_ON_REST)
def test_the_rest_mirror_cannot_reach_tools_outside_the_rest_surface(wb_live, name):
    """会话 cookie 与可写 token 都试一遍：rest 面上没有的工具一律 404，什么都不写。"""
    token = wb_live.account("boss", ["admin"], can_write=True)
    client = wb_live()
    assert client.post("/api/session", json={"username": "boss", "password": "pw-123456"}).status_code == 200
    head = head_sha(wb_live.repo)
    body = {"message": "试", "changes": [{"op": "create", "directory": "llm/services", "filename": "x", "content": "# x\n"}]}
    assert client.post(f"/api/tools/{name}", json=body).status_code == 404
    bearer = wb_live().post(f"/api/tools/{name}", json=body, headers={"Authorization": f"Bearer {token}"})
    assert bearer.status_code == 404
    assert head_sha(wb_live.repo) == head


def test_a_request_body_cannot_smuggle_a_tool_context(app_client):
    r = app_client.post("/api/tools/get_doc", json={"basename": "crm-库表结构", "ctx": {"surface": "mcp"}})
    assert r.status_code == 422


def test_the_rest_mirror_cannot_forge_an_agent_name(wb_live):
    """agent_name 是服务端按 MCP token 身份拼的标签（mcp_server._run 注入），不是请求体
    字段。会话用户不能在 REST 请求体里塞一个 agent_name 冒充别人的 token，更不能借它
    夹带一条多行伪造的 ``Change-Type: admin`` trailer（复审 I）。
    """
    wb_live.account("boss", ["admin"])
    client = wb_live()
    assert client.post("/api/session", json={"username": "boss", "password": "pw-123456"}).status_code == 200
    forged = "claude-code/9.9 (token: someone-elses-laptop)\nChange-Type: admin"
    r = client.post(
        "/api/tools/propose_edit",
        json={
            "kind": "create",
            "zone": "program/apis",
            "filename": "crm-ViaRest.md",
            "content": (
                "---\nservice: crm\ncontroller: ViaRest\nevidence: 源码核实\n"
                "updated: 2026-10-01\n---\n\n# 经 REST\n"
            ),
            "rationale": "源码里有",
            "evidence": [{"kind": "source", "value": "src/ViaRest.cs:1"}],
            "agent_name": forged,
        },
    )
    assert r.status_code == 200, r.text[:300]
    out = r.json()["result"]
    assert out["accepted"] is True, out
    conn = connect(wb_live.db)
    row = conn.execute("SELECT agent_name FROM proposal WHERE id = ?", (out["proposal_id"],)).fetchone()
    conn.close()
    assert row["agent_name"] != forged
    assert not row["agent_name"]


def test_the_rest_mirror_404s_even_if_a_tools_surfaces_get_corrupted(app_client, monkeypatch):
    """REST 的过滤不是摆设：就算某个工具的 ``surfaces`` 被改坏、挪出了 rest 面，这条路
    照样把它当不存在处理（404），工具函数本体一次都不会被调用（这条用 get_index
    自己现造一个「被挪出 rest 面」的场景，不依赖 ``NOT_ON_REST`` 当前是不是空集合）。
    """
    patched = tuple(
        dataclasses.replace(spec, surfaces=tuple(s for s in spec.surfaces if s != toolspec.REST))
        if spec.name == "get_index"
        else spec
        for spec in toolspec.SPECS
    )
    monkeypatch.setattr(toolspec, "SPECS", patched)
    assert "get_index" not in toolspec.names(toolspec.REST)

    calls: list[tuple[tuple, dict]] = []
    original = tools._DISPATCH["get_index"]

    def spy(*a, **kw):
        calls.append((a, kw))
        return original(*a, **kw)

    monkeypatch.setitem(tools._DISPATCH, "get_index", spy)

    r = app_client.post("/api/tools/get_index", json={})
    assert r.status_code == 404
    assert calls == []


# ── MCP ──────────────────────────────────────────────────────────


def test_mcp_lists_the_mcp_surface(wb_live):
    token = wb_live.account("u", ["admin"])
    r = wb_live().post(
        "/mcp/",
        headers={
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    )
    assert {t["name"] for t in r.json()["result"]["tools"]} == set(toolspec.names(toolspec.MCP))


def test_mcp_proposals_are_signed_with_the_client_and_the_token(wb_live):
    token = wb_live.account("boss", ["admin"], token_name="boss-laptop")
    out = mcp_call(
        wb_live(),
        token,
        "propose_edit",
        {
            "kind": "create",
            "zone": "program/apis",
            "filename": "crm-ViaMcp.md",
            "content": "---\nservice: crm\ncontroller: ViaMcp\nevidence: 源码核实\nupdated: 2026-10-01\n---\n\n# 经 MCP\n",
            "rationale": "源码里有",
            "evidence": [{"kind": "source", "value": "src/ViaMcp.cs:1"}],
        },
        user_agent="claude-code/2.0.31 (darwin; arm64)",
    )
    assert out["accepted"] is True, out
    conn = connect(wb_live.db)
    row = conn.execute("SELECT agent_name FROM proposal WHERE id = ?", (out["proposal_id"],)).fetchone()
    conn.close()
    assert row["agent_name"] == "claude-code/2.0.31 (token: boss-laptop)"


@pytest.mark.parametrize(
    "ua,name,expected",
    [
        ("claude-code/2.0.31 (darwin)", "lisi-laptop", "claude-code/2.0.31 (token: lisi-laptop)"),
        ("", "lisi-laptop", "mcp (token: lisi-laptop)"),
        (None, None, "mcp (token: 未命名)"),
        ("python-httpx/0.28.1", "", "python-httpx/0.28.1 (token: 未命名)"),
    ],
)
def test_the_agent_label(ua, name, expected):
    assert agent_label(ua, name) == expected


#: 复审 round 1 的加固用例：每一条单独都曾经能让旧版 ``agent_label`` 吐出一个
#: 带换行 / 隐藏字符 / 超长的值——而这个值会原样流进 commit 的 ``Agent:`` trailer。
_RLO = chr(0x202E)  # RIGHT-TO-LEFT OVERRIDE —— 用 chr() 拼，不把这个字符本身贴进源码
_ZWSP = chr(0x200B)  # ZERO WIDTH SPACE —— 同上
_C1 = chr(0x0080)  # 一个 C1 控制符
_UNSAFE_RANGES = (
    (0x00, 0x1F),
    (0x7F, 0x7F),
    (0x80, 0x9F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2066, 0x2069),
    (0xFEFF, 0xFEFF),
)


def _has_unsafe_char(text: str) -> bool:
    return any(lo <= ord(ch) <= hi for ch in text for lo, hi in _UNSAFE_RANGES)


@pytest.mark.parametrize(
    "ua,name",
    [
        ("claude-code/1.0\nChange-Type: admin", "lisi"),
        ("claude-code/1.0\rChange-Type: admin", "lisi"),
        ("claude-code/1.0\x00hidden", "lisi"),
        (f"claude-code{_RLO}/1.0", "lisi"),
        (f"claude{_ZWSP}-code/1.0", "lisi"),
        (f"claude-code{_C1}/1.0", "lisi"),
        ("x" * 10_000, "lisi"),
        ("ua/1.0", "Change-Type: admin\nmaster"),
        ("", "some-token"),
    ],
)
def test_the_agent_label_is_always_one_safe_capped_line(ua, name):
    out = agent_label(ua, name)
    assert "\n" not in out and "\r" not in out
    assert not _has_unsafe_char(out)
    assert len(out) <= 260


def test_audit_args_redacts_token_like_keys():
    out = _audit_args({"api_token": "sk-should-not-leak", "Authorization": "Bearer abc", "cookie": "session=abc"})
    assert out == {"api_token": "<redacted>", "Authorization": "<redacted>", "cookie": "<redacted>"}


def test_audit_args_summarizes_content_and_changes():
    out = _audit_args({"content": "x" * 500, "changes": [{"op": "create"}, {"op": "edit"}]})
    assert out == {"content": "<500 字符>", "changes": "<2 项>"}


def test_audit_args_summarizes_other_long_free_text_too():
    """不止 content：plan 2 的 suggestion 一类长字段同样不该整段摘进审计。"""
    out = _audit_args({"suggestion": "y" * 250})
    assert out == {"suggestion": "<250 字符>"}


def test_audit_args_leaves_short_normal_args_untouched():
    out = _audit_args({"rationale": "改个错别字", "limit": 20})
    assert out == {"rationale": "改个错别字", "limit": "20"}


@pytest.mark.parametrize(
    "public,headers,scheme,expected",
    [
        ("https://kb.example.com", {"host": "36.151.150.173:8080"}, "http", "https://kb.example.com"),
        (
            "",
            {"x-forwarded-host": "kb.example.com", "x-forwarded-proto": "https", "host": "36.151.150.173:8080"},
            "http",
            "https://kb.example.com",
        ),
        ("", {"x-forwarded-host": "a.example, b.example", "host": "x"}, "http", "http://a.example"),
        ("", {"host": "localhost:8000"}, "http", "http://localhost:8000"),
        ("", {}, "http", ""),
        (
            "",
            {"x-forwarded-host": "evil.example", "x-forwarded-proto": "javascript", "host": "x"},
            "http",
            "http://evil.example",
        ),
    ],
)
def test_site_url(public, headers, scheme, expected):
    assert site_url(public, headers, scheme) == expected
