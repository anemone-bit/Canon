"""会话。

SPA 上线之后，「未登录」的表现变了：任何非 API 路径都照常拿到那个空壳
（前端路由自己跳登录页），**数据一律 401**。这样才对——壳子里没有数据。
"""

import pytest

# /private 是已删除页面的旧书签：后端照样给壳子，由前端路由判成「不存在」。
SPA_PATHS = ["/", "/doc/crm-库表结构", "/zone/llm", "/search", "/graph", "/health", "/private"]
API_PATHS = [
    "/api/session",
    "/api/home",
    "/api/stats",
    "/api/search?q=crm",
    "/api/doc/crm-库表结构",
    "/api/export",
    "/api/nav",
    "/api/facets",
    "/api/zones",
    "/api/proposals",
    "/api/admin/users",
]


@pytest.mark.parametrize("path", API_PATHS)
def test_api_returns_401_when_signed_out(live_app, path):
    """/api/* 一律 401，不跳转——脚本拿到 302 会一头雾水。"""
    r = live_app().get(path)
    assert r.status_code == 401
    assert r.json()["detail"] == "authentication required"


@pytest.mark.parametrize("path", SPA_PATHS)
def test_spa_shell_is_served_without_a_session(live_app, path):
    """壳子谁都能拿，因为壳子里什么都没有。门在每一个 API 上。"""
    r = live_app().get(path)
    assert r.status_code in (200, 503)


def test_login_returns_the_viewer_and_sets_a_cookie(make_account, live_app):
    make_account("henry", ["admin"])
    c = live_app()
    r = c.post("/api/session", json={"username": "henry", "password": "pw-123456"})
    assert r.status_code == 200
    body = r.json()
    assert body["user_id"] == "henry"
    assert body["is_admin"] is True
    assert {s["prefix"] for s in body["scopes"]} == {"*"}, "admin 是全库放行一条规则"
    assert body["index"]["commit_sha"] == "deadbeef"


def test_login_then_browse(make_account, login):
    make_account("henry", ["admin"])
    c = login("henry")
    assert c.get("/api/home").status_code == 200
    assert c.get("/api/stats").json()["viewer"]["user_id"] == "henry"


def test_session_cookie_is_httponly(live_app, make_account):
    make_account("henry", ["admin"])
    c = live_app()
    r = c.post("/api/session", json={"username": "henry", "password": "pw-123456"})
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "samesite=lax" in cookie.lower()


def test_wrong_password_and_unknown_user_give_the_same_answer(live_app, make_account):
    """区分「密码错」与「用户不存在」等于给出一个用户名探测接口。"""
    make_account("henry", ["admin"])
    c = live_app()
    a = c.post("/api/session", json={"username": "henry", "password": "nope"})
    b = c.post("/api/session", json={"username": "ghost", "password": "nope"})
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()
    assert "用户名或密码不正确" in a.json()["detail"]


def test_disabled_user_cannot_log_in(live_app, make_account):
    from canon.core.db import connect, init_schema
    from canon.identity.users import set_status

    make_account("henry", ["admin"])
    conn = connect(live_app.db)
    init_schema(conn)
    set_status(conn, "henry", "disabled")
    conn.close()
    r = live_app().post("/api/session", json={"username": "henry", "password": "pw-123456"})
    assert r.status_code == 401


def test_disabling_a_user_kills_their_live_session(live_app, make_account, login):
    from canon.core.db import connect, init_schema
    from canon.identity.users import set_status

    make_account("henry", ["admin"])
    c = login("henry")
    assert c.get("/api/stats").status_code == 200
    conn = connect(live_app.db)
    init_schema(conn)
    set_status(conn, "henry", "disabled")
    conn.close()
    assert c.get("/api/stats").status_code == 401


def test_logout_kills_the_session(make_account, login):
    make_account("henry", ["admin"])
    c = login("henry")
    assert c.delete("/api/session").status_code == 204
    assert c.get("/api/stats").status_code == 401


def test_login_and_failure_are_audited(live_app, make_account):
    from canon.core.audit import recent
    from canon.core.db import connect, init_schema

    make_account("henry", ["admin"])
    c = live_app()
    c.post("/api/session", json={"username": "henry", "password": "nope"})
    c.post("/api/session", json={"username": "henry", "password": "pw-123456"})
    conn = connect(live_app.db)
    init_schema(conn)
    actions = [r["action"] for r in recent(conn)]
    conn.close()
    assert "login" in actions
    assert "login_failed" in actions


def test_bearer_api_token_authenticates(live_app, make_account):
    from canon.identity.auth import issue_api_token
    from canon.core.db import connect, init_schema

    make_account("henry", ["product"])
    conn = connect(live_app.db)
    init_schema(conn)
    token = issue_api_token(conn, "henry", "mcp")
    conn.close()

    c = live_app()
    r = c.get("/api/stats", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert r.json()["viewer"]["user_id"] == "henry"
    assert r.json()["viewer"]["roles"] == ["product"]


def test_bearer_token_carries_the_same_hard_wall(live_app, make_account):
    """同一 endpoint 对不同用户返回不同的世界。"""
    from canon.identity.auth import issue_api_token
    from canon.core.db import connect, init_schema

    make_account("p", ["product"])
    make_account("a", ["admin"])
    conn = connect(live_app.db)
    init_schema(conn)
    ptok = issue_api_token(conn, "p")
    atok = issue_api_token(conn, "a")
    conn.close()

    c = live_app()
    assert (
        c.get("/api/doc/crm-库表结构", headers={"Authorization": f"Bearer {ptok}"}).status_code
        == 404
    )
    assert (
        c.get("/api/doc/crm-库表结构", headers={"Authorization": f"Bearer {atok}"}).status_code
        == 200
    )


def test_garbage_bearer_token_is_not_authenticated(live_app):
    r = live_app().get("/api/stats", headers={"Authorization": "Bearer nonsense"})
    assert r.status_code == 401
