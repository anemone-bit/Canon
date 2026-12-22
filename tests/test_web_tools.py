"""工具面的 REST 镜像：与 MCP 同一份 payload，同一道硬墙。"""

import json

from canon.agent import toolspec


def test_tool_listing(app_client):
    """REST 镜像只列 rest 面。"""
    assert set(app_client.get("/api/tools").json()["tools"]) == set(toolspec.names(toolspec.REST))


def test_rest_and_mcp_return_the_same_payload(live_app, make_account):
    """同构断言：两个消费者共用一套定义，返回必须一致。"""
    from canon.identity.auth import issue_api_token
    from canon.core.db import connect, init_schema

    make_account("u", ["admin"])
    conn = connect(live_app.db)
    init_schema(conn)
    token = issue_api_token(conn, "u")
    conn.close()

    client = live_app()
    headers = {"Authorization": f"Bearer {token}"}
    rest = client.post("/api/tools/find_table", json={"db": "crm_db"}, headers=headers)
    assert rest.status_code == 200
    rest_payload = rest.json()["result"]

    mcp_headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
    }
    client.post(
        "/mcp/",
        headers=mcp_headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "0"},
            },
        },
    )
    r = client.post(
        "/mcp/",
        headers=mcp_headers,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "find_table", "arguments": {"db": "crm_db"}},
        },
    )
    mcp_payload = json.loads(r.json()["result"]["content"][0]["text"])
    assert rest_payload == mcp_payload


def test_rest_tools_need_authentication(live_app):
    assert live_app().post("/api/tools/get_index").status_code == 401


def test_rest_tools_obey_the_hard_wall(client_factory):
    product = client_factory(["product"])
    admin = client_factory(["admin"])
    assert product.post("/api/tools/find_api", json={}).json()["result"] == []
    assert len(admin.post("/api/tools/find_api", json={}).json()["result"]) == 3
    assert product.post("/api/tools/get_doc", json={"basename": "crm-库表结构"}).status_code == 404


def test_unknown_tool_is_404(app_client):
    assert app_client.post("/api/tools/rm_rf", json={}).status_code == 404


def test_bad_arguments_are_422_not_500(app_client):
    r = app_client.post("/api/tools/get_doc", json={"nonsense": 1})
    assert r.status_code == 422


def test_search_kb_over_rest_still_has_no_body(app_client):
    out = app_client.post("/api/tools/search_kb", json={"query": "crm"}).json()["result"]
    assert all("body" not in hit for hit in out["results"])


# ── CLI ─────────────────────────────────────────────────────────


def test_cli_tool_runs_as_admin_by_default(tmp_path, mini_kb, capsys):
    from canon.cli import main

    db = tmp_path / "t.db"
    args = ["--kb-root", str(mini_kb), "--db", str(db)]
    main([*args, "index"])
    capsys.readouterr()
    assert main([*args, "tool", "get_index"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["docs"] == 9


def test_cli_tool_can_impersonate_a_users_visibility(tmp_path, mini_kb, capsys):
    from canon.cli import main

    db = tmp_path / "t.db"
    args = ["--kb-root", str(mini_kb), "--db", str(db)]
    main([*args, "index"])
    main([*args, "user", "add", "petra", "--password", "pw-123456", "--role", "product"])
    capsys.readouterr()

    assert main([*args, "tool", "find_api", "--as-user", "petra"]) == 0
    assert json.loads(capsys.readouterr().out) == []

    assert main([*args, "tool", "find_api"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 3


def test_cli_tool_takes_key_value_args(tmp_path, mini_kb, capsys):
    from canon.cli import main

    db = tmp_path / "t.db"
    args = ["--kb-root", str(mini_kb), "--db", str(db)]
    main([*args, "index"])
    capsys.readouterr()
    assert main([*args, "tool", "find_table", "--arg", "db=crm_db"]) == 0
    assert {t["table"] for t in json.loads(capsys.readouterr().out)} == {
        "customers",
        "customer_tags",
    }


def test_cli_tool_reports_unknown_names(tmp_path, mini_kb, capsys):
    from canon.cli import main

    db = tmp_path / "t.db"
    args = ["--kb-root", str(mini_kb), "--db", str(db)]
    main([*args, "index"])
    capsys.readouterr()
    assert main([*args, "tool", "nope"]) == 1
    assert "没有这个工具" in capsys.readouterr().err


# ── 请求体摊不开的东西 ─────────────────────────────────────────


def test_a_request_body_cannot_override_settings_or_viewer(app_client):
    """请求体整个被摊成 kwargs。settings 与 viewer 走位置参数，请求体里的同名键只能
    撞成 TypeError → 422：换不掉运维配的预算与开关，也冒充不了别人。"""
    for smuggled in ({"settings": "C:/"}, {"viewer": "admin"}):
        r = app_client.post(
            "/api/tools/get_doc", json={"basename": "crm-库表结构", **smuggled}
        )
        assert r.status_code == 422, f"{smuggled} 竟然被接受了：{r.status_code}"


def test_mcp_turns_a_refusal_into_a_readable_result(live_app, make_account, monkeypatch):
    """协议层异常客户端通常只显示 tool failed，agent 拿不到该改什么。"""
    from canon.agent import tools
    from canon.core.db import connect, init_schema
    from canon.identity.auth import issue_api_token

    def refuse(conn, viewer):
        raise ValueError("这一步不收——换个参数再试")

    monkeypatch.setitem(tools._DISPATCH, "get_index", refuse)
    make_account("petra", ["product"])
    conn = connect(live_app.db)
    init_schema(conn)
    token = issue_api_token(conn, "petra")
    conn.close()

    r = live_app().post(
        "/mcp/",
        headers={
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {token}",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "get_index", "arguments": {}},
        },
    )
    assert r.status_code == 200
    payload = json.loads(r.json()["result"]["content"][0]["text"])
    # 没挂 kind 的 ValueError：兜底给默认的 invalid；reason 文案照旧
    assert payload == {"ok": False, "code": "invalid", "reason": "这一步不收——换个参数再试"}
