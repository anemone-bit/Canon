"""可写 token：Principal 带写开关与备注，Viewer 的 write_allowed 由认证方式定。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from canon.core.config import Settings
from canon.identity.access import set_role_write_scopes, viewer_for_principal
from canon.identity.auth import (
    Principal,
    create_session,
    issue_api_token,
    list_api_tokens,
    resolve_api_token,
    resolve_session,
)
from canon.identity.users import create_user, set_status
from canon.web.deps import SESSION_COOKIE, get_viewer


@pytest.fixture
def writer(conn):
    create_user(conn, "lisi", "pw-123456", roles=["dev"], display_name="李四")
    set_role_write_scopes(conn, "dev", [("program", True)])
    return conn


def test_tokens_are_read_only_unless_asked(writer):
    p = resolve_api_token(writer, issue_api_token(writer, "lisi", "laptop"))
    assert (p.can_write, p.token_name) == (False, "laptop")
    assert list_api_tokens(writer, "lisi")[0]["can_write"] == 0


def test_a_writable_token_says_so(writer):
    p = resolve_api_token(writer, issue_api_token(writer, "lisi", "laptop", can_write=True))
    assert p.can_write is True and p.via == "api_token"
    assert list_api_tokens(writer, "lisi")[0]["can_write"] == 1


def test_an_unnamed_token_has_no_name(writer):
    assert resolve_api_token(writer, issue_api_token(writer, "lisi")).token_name is None


def test_sessions_carry_no_token_flags(writer):
    p = resolve_session(writer, create_session(writer, "lisi"))
    assert (p.via, p.can_write, p.token_name) == ("session", False, None)


@pytest.mark.parametrize(
    "via,can_write,expected",
    [("session", False, True), ("api_token", True, True), ("api_token", False, False), ("cli", True, False)],
)
def test_the_viewer_is_writable_by_how_the_request_was_authenticated(writer, via, can_write, expected):
    name = "t" if via == "api_token" else None
    viewer = viewer_for_principal(writer, Principal("lisi", ("dev",), via, can_write=can_write, token_name=name))
    assert viewer.write_allowed is expected
    assert viewer.can_write_dir("program/apis/crm") is expected
    assert viewer.token_name == name


def test_a_read_only_token_cannot_write_even_for_an_admin(conn):
    create_user(conn, "boss", "pw", roles=["admin"])
    viewer = viewer_for_principal(conn, resolve_api_token(conn, issue_api_token(conn, "boss", "ro")))
    assert viewer.is_admin and viewer.has_write_grant
    assert not any(viewer.can_write_dir(d) for d in (".", "program", "llm/services", "将来/新目录"))


def test_a_disabled_account_gets_no_viewer(writer):
    p = resolve_session(writer, create_session(writer, "lisi"))
    set_status(writer, "lisi", "disabled")
    assert viewer_for_principal(writer, p) is None


def test_a_row_written_without_the_flag_is_read_only(writer):
    """不写 can_write 的行吃列默认值 0：已签发的旧 token 全部视为只读。"""
    from canon.identity.auth import new_token

    plain, digest = new_token()
    writer.execute(
        "INSERT INTO api_token (token_hash, username, name, created_at) VALUES (?, 'lisi', 'old', 't')",
        (digest,),
    )
    assert resolve_api_token(writer, plain).can_write is False


def _request(settings, headers):
    app = SimpleNamespace(state=SimpleNamespace(settings=settings))
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "app": app,
    }
    return Request(scope)


def test_get_viewer_follows_the_credentials(writer, tmp_path):
    settings = Settings(kb_root=tmp_path, db_path=tmp_path / "index.db")
    ro = issue_api_token(writer, "lisi", "ro")
    rw = issue_api_token(writer, "lisi", "rw", can_write=True)
    session = create_session(writer, "lisi")

    assert get_viewer(_request(settings, {"Authorization": f"Bearer {ro}"})).write_allowed is False
    got = get_viewer(_request(settings, {"Authorization": f"Bearer {rw}"}))
    assert got.write_allowed is True and got.token_name == "rw"
    via_cookie = get_viewer(_request(settings, {"Cookie": f"{SESSION_COOKIE}={session}"}))
    assert via_cookie.write_allowed is True and via_cookie.token_name is None


def _through_mcp_auth(settings, headers):
    """直接把一个请求塞进 MCP 的认证中间件，看它交给工具层的 Viewer。"""
    from canon.agent import mcp_server

    seen = {}

    async def inner(scope, receive, send):
        seen["ctx"] = mcp_server._request_ctx.get()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    asyncio.run(mcp_server._AuthMiddleware(inner, settings)(scope, receive, send))
    return seen.get("ctx"), sent[0]["status"]


def test_the_mcp_endpoint_hands_the_token_flags_to_the_tools(writer, tmp_path):
    settings = Settings(kb_root=tmp_path, db_path=tmp_path / "index.db")
    rw = issue_api_token(writer, "lisi", "lisi-laptop", can_write=True)
    ctx, status = _through_mcp_auth(settings, {"Authorization": f"Bearer {rw}"})
    assert status == 200
    viewer = ctx[1]
    assert viewer.write_allowed is True and viewer.token_name == "lisi-laptop"

    ro = issue_api_token(writer, "lisi", "ro")
    ctx, _ = _through_mcp_auth(settings, {"Authorization": f"Bearer {ro}"})
    assert ctx[1].write_allowed is False
