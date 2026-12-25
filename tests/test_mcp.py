"""MCP endpoint。

用直接的 JSON-RPC over streamable HTTP 请求打 /mcp，不引入 MCP 客户端——
测的是「外部 agent 用一个 token 打过来会看到什么」，那正是 HTTP 层面的事。
"""

import json

import pytest

from canon.identity.auth import issue_api_token
from canon.core.db import connect, init_schema

MCP_URL = "/mcp/"  # Mount 的落点带尾斜杠；裸 /mcp 会 307 过来
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def token_for(live_app, make_account):
    def issue(username, roles):
        make_account(username, roles)
        conn = connect(live_app.db)
        init_schema(conn)
        token = issue_api_token(conn, username, "test")
        conn.close()
        return token

    return issue


def _rpc(client, token, method, params=None, rpc_id=1):
    headers = dict(MCP_HEADERS)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return client.post(
        MCP_URL,
        headers=headers,
        json={"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params or {}},
    )


def _parse(resp):
    """streamable HTTP 可能回 SSE，也可能回纯 JSON。"""
    body = resp.text
    if body.lstrip().startswith("{"):
        return resp.json()
    for line in body.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    raise AssertionError(f"看不懂的响应：{body[:300]}")


def test_no_token_is_rejected_before_reaching_any_tool(live_app):
    r = _rpc(live_app(), None, "tools/list")
    assert r.status_code == 401
    assert r.json()["detail"] == "authentication required"


def test_garbage_token_is_rejected(live_app):
    assert _rpc(live_app(), "nonsense", "tools/list").status_code == 401


def test_revoked_token_is_rejected(live_app, token_for):
    from canon.identity.auth import revoke_api_token, token_hash

    token = token_for("u", ["admin"])
    conn = connect(live_app.db)
    init_schema(conn)
    revoke_api_token(conn, token_hash(token))
    conn.close()
    assert _rpc(live_app(), token, "tools/list").status_code == 401


def test_disabled_user_token_is_rejected(live_app, token_for):
    from canon.identity.users import set_status

    token = token_for("u", ["admin"])
    conn = connect(live_app.db)
    init_schema(conn)
    set_status(conn, "u", "disabled")
    conn.close()
    assert _rpc(live_app(), token, "tools/list").status_code == 401


def _session(client, token):
    """MCP 要求先 initialize。返回初始化后的 headers。"""
    r = _rpc(
        client,
        token,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    )
    assert r.status_code == 200, r.text[:300]
    headers = dict(MCP_HEADERS)
    headers["Authorization"] = f"Bearer {token}"
    sid = r.headers.get("mcp-session-id")
    if sid:
        headers["mcp-session-id"] = sid
    client.post(
        MCP_URL,
        headers=headers,
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    return headers


def _call(client, headers, name, args=None, rpc_id=9):
    r = client.post(
        MCP_URL,
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": rpc_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": args or {}},
        },
    )
    assert r.status_code == 200, r.text[:300]
    payload = _parse(r)
    text = payload["result"]["content"][0]["text"]
    return json.loads(text)


def test_tools_list_exposes_all_eight(live_app, token_for):
    from canon.agent import toolspec

    client = live_app()
    token = token_for("u", ["admin"])
    headers = _session(client, token)
    r = client.post(
        MCP_URL,
        headers=headers,
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    )
    names = {t["name"] for t in _parse(r)["result"]["tools"]}
    assert names == set(toolspec.names(toolspec.MCP))


def test_get_index_through_mcp(live_app, token_for):
    client = live_app()
    headers = _session(client, token_for("u", ["admin"]))
    out = _call(client, headers, "get_index")
    assert out["docs"] == 9
    assert out["viewer"]["user_id"] == "u"
    assert "verified=false" in out["hint"]


def test_search_kb_through_mcp_returns_no_body(live_app, token_for):
    client = live_app()
    headers = _session(client, token_for("u", ["admin"]))
    out = _call(client, headers, "search_kb", {"query": "库表结构"})
    assert out["count"] >= 1
    assert all("body" not in hit for hit in out["results"])
    assert all(len(hit["provenance"]) == 8 for hit in out["results"])


def test_get_doc_section_through_mcp(live_app, token_for):
    client = live_app()
    headers = _session(client, token_for("u", ["admin"]))
    out = _call(
        client, headers, "get_doc", {"basename": "crm-业务与数据流转", "section": "待确认"}
    )
    assert out["body"].startswith("## 待确认")


def test_the_same_endpoint_returns_a_different_world_per_token(live_app, token_for):
    """token 绑用户身份，天然多租户。"""
    admin_token = token_for("boss", ["admin"])
    product_token = token_for("petra", ["product"])
    client = live_app()

    admin_headers = _session(client, admin_token)
    assert len(_call(client, admin_headers, "find_api", {"service": "crm"})) == 3

    product_headers = _session(client, product_token)
    assert _call(client, product_headers, "find_api", {"service": "crm"}) == []
    assert _call(client, product_headers, "get_doc", {"basename": "crm-库表结构"}) == {
        "found": False,
        "detail": "不存在，或不在你的可见范围内",
    }


def test_find_table_through_mcp(live_app, token_for):
    client = live_app()
    headers = _session(client, token_for("u", ["admin"]))
    out = _call(client, headers, "find_table", {"db": "crm_db"})
    assert {t["table"] for t in out} == {"customers", "customer_tags"}


def test_tool_calls_are_audited(live_app, token_for):
    from canon.core.audit import recent

    client = live_app()
    headers = _session(client, token_for("u", ["admin"]))
    _call(client, headers, "get_index")
    _call(client, headers, "search_kb", {"query": "crm"})

    conn = connect(live_app.db)
    init_schema(conn)
    rows = recent(conn, action="mcp_tool")
    conn.close()
    assert {json.loads(r["detail"])["tool"] for r in rows} == {"get_index", "search_kb"}
    assert all(r["actor"] == "u" for r in rows)


def test_a_second_lifespan_on_the_same_app_does_not_crash(tmp_path, mini_kb):
    """MCP 的 session manager 每实例只能 run 一次；同一个 app 开两个 client
    不能把应用带崩。"""
    from fastapi.testclient import TestClient

    from canon.core.config import Settings
    from canon.core.db import connect as _connect
    from canon.core.db import init_schema as _init
    from canon.web.app import create_app

    db = tmp_path / "twice.db"
    c = _connect(db)
    _init(c)
    c.close()
    app = create_app(Settings(kb_root=mini_kb, db_path=db))
    with TestClient(app) as first:
        assert first.get("/login").status_code == 200
        with TestClient(app) as second:
            assert second.get("/login").status_code == 200


# ──工具面 ──────────────────────────────────────


def test_search_kb_exposes_the_outline_flag(live_app, token_for):
    client = live_app()
    headers = _session(client, token_for("u", ["admin"]))
    r = client.post(
        MCP_URL,
        headers=headers,
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    )
    spec = next(t for t in _parse(r)["result"]["tools"] if t["name"] == "search_kb")
    props = spec["inputSchema"]["properties"]
    assert "outline" in props
    # 预算是运维配的，不进工具签名
    assert "outline_budget" not in props and "max_body_bytes" not in props


def test_get_doc_through_mcp_gives_the_adaptive_outline(live_app, token_for):
    client = live_app()
    headers = _session(client, token_for("u", ["admin"]))
    out = _call(client, headers, "get_doc", {"basename": "crm-库表结构"})
    assert "sections" not in out
    assert [e["heading"] for e in out["outline"]] == ["crm 库表结构"]
    assert out["bytes"] > 0


def test_get_doc_section_through_mcp_takes_the_whole_chapter(live_app, token_for):
    client = live_app()
    headers = _session(client, token_for("u", ["admin"]))
    out = _call(client, headers, "get_doc", {"basename": "crm-库表结构", "section": "表结构"})
    assert "`customers`" in out["body"]
    assert out["section_path"] == ["crm 库表结构", "表结构"]


def test_instructions_describe_the_one_round_trip(live_app, token_for):
    from canon.agent.mcp_server import INSTRUCTIONS

    assert "outline" in INSTRUCTIONS
    assert "bytes" in INSTRUCTIONS


def test_the_instructions_teach_the_write_flow():
    from canon.agent.mcp_server import INSTRUCTIONS

    for word in (
        "whoami",
        "docs_for_repo",
        "write_kb",
        "base_version",
        "replacements",
        "submit_contribution",
        "propose_edit",
        "配套技能",
    ):
        assert word in INSTRUCTIONS, word


# ── 认证与审计都不许拖垮别人 ───────────────────────────────────


def test_authentication_runs_off_the_event_loop(live_app, token_for, monkeypatch):
    """认证要查库、偶尔还要写一笔 last_used。跑在事件循环里的话，写锁被占多久，全站（网页、问答、探针）就一起停多久。"""
    import asyncio

    from canon.agent import mcp_server

    on_loop = []
    real = mcp_server.resolve_api_token

    def spy(conn, plain):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return real(conn, plain)

    monkeypatch.setattr(mcp_server, "resolve_api_token", spy)
    assert _rpc(live_app(), token_for("u", ["admin"]), "tools/list").status_code == 200
    assert on_loop == [False]


def _audit_is_stuck(monkeypatch):
    """审计这一行怎么都写不进去：重建索引占着写锁时就是这个局面。"""
    import sqlite3

    from canon.core import audit

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(audit, "record", locked)


def test_a_read_tool_still_answers_when_its_audit_row_cannot_be_written(live_app, token_for, monkeypatch, caplog):
    """结果已经算出来了，不能因为少一行审计就整个丢掉；少的这一行要在日志里留个影子。"""
    client = live_app()
    headers = _session(client, token_for("u", ["admin"]))
    _audit_is_stuck(monkeypatch)
    assert _call(client, headers, "get_index")["docs"] == 9
    assert any("审计" in r.message and "get_index" in r.message for r in caplog.records)


def test_a_result_is_sent_once_not_twice(live_app, token_for):
    """返回值标注是 str，SDK 默认会把同一段文字再塞进 structuredContent：双份 token，第二份还多一层转义。"""
    client = live_app()
    headers = _session(client, token_for("u", ["admin"]))
    listed = client.post(
        MCP_URL, headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    )
    assert all(not t.get("outputSchema") for t in _parse(listed)["result"]["tools"])
    called = client.post(
        MCP_URL,
        headers=headers,
        json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_index", "arguments": {}}},
    )
    result = _parse(called)["result"]
    assert json.loads(result["content"][0]["text"])["docs"] == 9
    assert result.get("structuredContent") is None
