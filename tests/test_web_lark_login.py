"""Lark 登录的接口：发起、回调、登录页信息、密码登录顺手绑定，
以及接口二：用别的用户名开通、已登录绑定、改用老账号、本人解绑。

假传输（``conftest.lark_site`` 把一个 ``FakeLark`` 挂在 ``app.state.lark_login_request``）：不碰网络。
``go(client)`` 走完一整趟「发起 → 回调」，返回回调的响应；客户端不跟随重定向，302 原样看。
"""

from __future__ import annotations

import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from burst_helpers import burst, slow_verify
from larklogin_helpers import APP_ID, SECRET, TOKEN, USER_DEFAULTS, FakeLark
from settings_helpers import RAW_KEY

from canon.core import appconfig, usage
from canon.core.db import connect, init_schema
from canon.identity import access, auth, lark_login, larkbind, users
from canon.identity.auth import issue_api_token
from canon.web.api import auth_lark

CODE = "AUTHCODESENTINEL"
PASSWORD = "pw-123456"
OAUTH = "canon_oauth"
PENDING = "canon_lark_pending"
SESSION = "canon_session"
CALLBACK = "/api/auth/lark/callback"


# ── 帮手 ────────────────────────────────────────────────────────────────


def start(client, next="/doc/x") -> str:
    """调 start，返回授权地址里的 state。"""
    r = client.get("/api/auth/lark/start", params={"next": next})
    assert r.status_code == 302, r.text
    return parse_qs(urlsplit(r.headers["location"]).query)["state"][0]


def callback(client, state, **extra):
    return client.get(CALLBACK, params={"code": CODE, "state": state, **extra})


def go(client, next="/doc/x"):
    return callback(client, start(client, next))


def set_cookies(response) -> dict[str, str]:
    """响应里每个 Set-Cookie：名字 → 整行。"""
    return {raw.split("=", 1)[0]: raw for raw in response.headers.get_list("set-cookie")}


def cleared(raw: str) -> bool:
    return 'Max-Age=0' in raw and raw.split("=", 1)[1].startswith('""')


def sign_in(site, username="henry", password=PASSWORD):
    client = site()
    r = client.post("/api/session", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return client


def audits(site, action: str) -> list[tuple[str, dict]]:
    conn = connect(site.db)
    try:
        rows = conn.execute("SELECT actor, detail FROM audit WHERE action = ? ORDER BY id", (action,)).fetchall()
    finally:
        conn.close()
    return [(r["actor"], json.loads(r["detail"])) for r in rows]


def whole_audit(site) -> str:
    conn = connect(site.db)
    try:
        return "\n".join(f"{r['actor']} {r['action']} {r['detail']}" for r in conn.execute("SELECT * FROM audit"))
    finally:
        conn.close()


def count_users(site) -> int:
    conn = connect(site.db)
    try:
        return conn.execute("SELECT count(*) FROM user").fetchone()[0]
    finally:
        conn.close()


def bind(site, username="henry", union="on_u1", name=""):
    conn = connect(site.db)
    try:
        larkbind.bind(conn, username, union, lark_name=name, how="login")
    finally:
        conn.close()


def binding_of(site, username):
    conn = connect(site.db)
    try:
        return larkbind.binding_for_user(conn, username)
    finally:
        conn.close()


def lark_user(site, **user):
    """让假 Lark 回另一个人（``USER_DEFAULTS`` 上盖这几个字段）。"""
    site.fake.user_reply = (200, {"code": 0, "data": {**USER_DEFAULTS, **user}})


def methods(client) -> dict:
    return client.get("/api/auth/methods").json()


# ── 没生效 ──────────────────────────────────────────────────────────────


def test_off_means_404_and_methods_say_no(lark_site):
    c = lark_site()
    assert c.get("/api/auth/lark/start").status_code == 404
    assert c.delete("/api/auth/lark/pending").status_code == 404
    r = c.get("/api/auth/methods")
    assert r.json() == {"password": True, "lark": False, "self_provision": False}
    assert r.headers["cache-control"] == "no-store", "内容随 cookie 变，不许缓存"
    r = c.get(CALLBACK, params={"code": "x", "state": "y"})
    assert r.status_code == 302 and r.headers["location"] == "/login?error=state"
    assert lark_site.fake.calls == []


def test_enabled_but_missing_a_piece_is_still_off(lark_site):
    lark_site.configure()
    c = lark_site(public_url="")  # 没有对外地址：回调地址拼不出来
    assert c.get("/api/auth/lark/start").status_code == 404
    assert methods(c) == {"password": True, "lark": False, "self_provision": False}


def test_methods_reports_self_provision_only_when_in_effect(lark_site):
    lark_site.configure(self_provision=True, provision_roles=["dev"])
    assert methods(lark_site()) == {"password": True, "lark": True, "self_provision": True}
    assert methods(lark_site(public_url="")) == {"password": True, "lark": False, "self_provision": False}


# ── 发起 ────────────────────────────────────────────────────────────────


def test_start_redirects_with_pkce_and_sets_the_handle_cookie(lark_site):
    lark_site.configure()
    c = lark_site()
    r = c.get("/api/auth/lark/start", params={"next": "/doc/x"})
    assert r.status_code == 302
    assert r.headers["cache-control"] == "no-store"
    location = r.headers["location"]
    assert location.startswith("https://accounts.larksuite.com/open-apis/authen/v1/authorize?")
    query = parse_qs(urlsplit(location).query)
    assert query["redirect_uri"] == ["https://canon.example/api/auth/lark/callback"]
    assert query["client_id"] == [APP_ID]
    assert query["code_challenge_method"] == ["S256"]
    assert "scope" not in query, "默认不申请任何额外权限"

    raw = set_cookies(r)[OAUTH]
    attrs = raw.lower()
    assert "httponly" in attrs and "path=/api/auth/lark" in attrs and "max-age=600" in attrs and "samesite=lax" in attrs
    assert "secure" not in attrs.replace("samesite", ""), "本机 http：不带 Secure"
    handle = raw.split("=", 1)[1].split(";")[0]
    flow = lark_login.FLOWS.peek(handle)
    assert flow is not None and flow.state == query["state"][0] and flow.next == "/doc/x"
    assert flow.state not in raw and flow.verifier not in raw, "cookie 里只有随机句柄"
    digest = hashlib.sha256(flow.verifier.encode("ascii")).digest()
    assert query["code_challenge"] == [base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")]


@pytest.mark.parametrize(
    "values, domain, scope",
    [
        ({}, "https://accounts.larksuite.com", None),
        ({"platform": "feishu"}, "https://accounts.feishu.cn", None),
        ({"read_email": True}, "https://accounts.larksuite.com", "contact:user.email:readonly"),
    ],
)
def test_start_follows_the_platform_and_the_email_switch(lark_site, values, domain, scope):
    lark_site.configure(**values)
    location = lark_site().get("/api/auth/lark/start").headers["location"]
    assert location.startswith(f"{domain}/open-apis/authen/v1/authorize?")
    assert parse_qs(urlsplit(location).query).get("scope") == ([scope] if scope else None)


def test_cookies_are_secure_on_the_public_https_host(lark_site):
    lark_site.configure()
    c = lark_site()
    r = c.get("https://canon.example/api/auth/lark/start")
    assert "secure" in set_cookies(r)[OAUTH].lower().replace("samesite", "")


def test_a_malicious_next_lands_on_the_home_page(lark_site):
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    bind(lark_site)
    for evil in ("//evil.com", "https://evil.com/x", "/\\evil.com", "/login?x=1", "/api/session"):
        r = go(lark_site(), next=evil)
        assert r.status_code == 302 and r.headers["location"] == "/", evil


# ── 回调：成功 ──────────────────────────────────────────────────────────


def test_bound_user_logs_in_and_lands_on_next(lark_site):
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    bind(lark_site)
    c = lark_site()
    state_url = c.get("/api/auth/lark/start", params={"next": "/doc/x"}).headers["location"]
    query = parse_qs(urlsplit(state_url).query)
    r = callback(c, query["state"][0])
    assert r.status_code == 302 and r.headers["location"] == "/doc/x"
    assert r.headers["cache-control"] == "no-store"
    cookies = set_cookies(r)
    assert SESSION in cookies and "httponly" in cookies[SESSION].lower()
    assert cleared(cookies[OAUTH]), "发起的口令用后即清"

    me = c.get("/api/session").json()
    assert me["user_id"] == "henry"
    assert me["lark"] == {"available": True, "bound": True, "name": "", "has_password": True}

    ((actor, detail),) = audits(lark_site, "login")
    assert actor == "henry"
    assert detail["via"] == "lark" and detail["tenant_key"] == "t_main" and detail["roles"] == ["admin"] and "ip" in detail

    (exchange,) = lark_site.fake.calls_to("/oauth/token")
    body = json.loads(exchange[3])
    assert body["code"] == CODE and body["redirect_uri"] == "https://canon.example/api/auth/lark/callback"
    digest = hashlib.sha256(body["code_verifier"].encode("ascii")).digest()
    assert query["code_challenge"] == [base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")]
    assert set(lark_site.fake.timeouts) == {5.0}


def test_the_login_usage_line_says_lark(lark_site, monkeypatch):
    seen = []
    monkeypatch.setattr(usage, "record", lambda **kw: seen.append(kw))
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    bind(lark_site)
    go(lark_site())
    (line,) = seen
    assert line["user"] == "henry" and line["channel"] == "网页" and line["what"] == "登录" and line["status"] == usage.OK
    assert line["detail"] == {"方式": "Lark"}


def test_a_replayed_callback_is_a_state_error(lark_site):
    lark_site.configure(self_provision=True, provision_roles=["dev"])
    c = lark_site()
    state = start(c)
    first = callback(c, state)
    assert first.headers["location"] == "/doc/x?lark=welcome"
    users_after_first = count_users(lark_site)

    # 回调页被再打一次（后退重放）：发起记录第一次就取走了，口令 cookie 也清了
    c.cookies.delete(SESSION)
    second = callback(c, state)
    assert second.status_code == 302 and second.headers["location"] == "/login?error=state"
    assert count_users(lark_site) == users_after_first, "没有新账号"
    # 就算口令还被带着，记录没了就是没了
    c.cookies.set(OAUTH, "gone", path="/api/auth/lark")
    assert callback(c, state).headers["location"] == "/login?error=state"
    assert count_users(lark_site) == users_after_first


def test_a_replay_while_logged_in_goes_back_to_the_page(lark_site):
    """已登录的人再点回调：失败目标是 ``next?lark=<代码>``；发起记录没了就不知道 next，落到 ``/``。"""
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    bind(lark_site)
    c = lark_site()
    state = start(c)
    assert callback(c, state).headers["location"] == "/doc/x"
    assert callback(c, state).headers["location"] == "/?lark=state"
    # 带着发起记录、state 对不上：next 还认得
    assert callback(c, "nope-" + start(c, "/zone/api")).headers["location"] == "/zone/api?lark=state"


# ── 回调：失败 ──────────────────────────────────────────────────────────

ERROR_CASES = [
    # id, 期望的代码, 审计里的 union（取到人之前是空）
    ("no_cookie", "state", ""),
    ("bad_state", "state", ""),
    ("non_ascii_state", "state", ""),
    ("denied", "denied", ""),
    ("no_access_20010", "no_access", ""),
    ("lark_99", "lark", ""),
    ("oserror", "lark", ""),
    ("user_info_fails", "lark", ""),
    ("tenant", "no_access", "on_u1"),
    ("disabled", "no_access", "on_u1"),
]


@pytest.mark.parametrize("case, code, union", ERROR_CASES, ids=[c[0] for c in ERROR_CASES])
def test_callback_errors(lark_site, case, code, union):
    lark_site.configure(**({"tenant_key": "t_other"} if case == "tenant" else {}))
    lark_site.account("henry", ["admin"])
    if case == "disabled":
        bind(lark_site)
        conn = connect(lark_site.db)
        users.set_status(conn, "henry", "disabled")
        conn.close()
    fake = lark_site.fake
    if case == "no_access_20010":
        fake.token_reply = (200, {"code": 20010, "msg": "user has no app permission"})
    elif case == "lark_99":
        fake.token_reply = (200, {"code": 99, "msg": "boom"})
    elif case == "oserror":
        fake.raise_on = {"/oauth/token"}
    elif case == "user_info_fails":
        fake.user_reply = (401, {"code": 99991668, "msg": f"token {TOKEN} invalid"})
    c = lark_site()
    state = start(c)
    params = {"code": CODE, "state": state}
    if case == "bad_state":
        params["state"] = "wrong"
    elif case == "non_ascii_state":
        params["state"] = "状态"
    elif case == "denied":
        params = {"error": "access_denied", "state": state}
    elif case == "no_cookie":
        c.cookies.clear()
    r = c.get(CALLBACK, params=params)

    assert r.status_code == 302
    location = r.headers["location"]
    assert location.startswith(f"/login?error={code}"), location
    if case != "no_cookie":
        assert location == f"/login?error={code}&next=%2Fdoc%2Fx"
    assert SESSION not in set_cookies(r) and SESSION not in c.cookies
    if code in ("state", "denied"):
        assert fake.calls == [], "没走到 Lark"

    (_, detail) = audits(lark_site, "login_failed")[-1]
    assert detail["via"] == "lark" and detail["reason"] == code and detail["union"] == union
    assert detail["detail"], "细分原因要有"
    everything = whole_audit(lark_site) + str(r.headers)
    for secret in (SECRET, TOKEN, CODE):
        assert secret not in everything, "App Secret、token、授权 code 都不进审计与响应头"


def test_a_missing_code_is_a_lark_failure(lark_site):
    lark_site.configure()
    c = lark_site()
    r = c.get(CALLBACK, params={"state": start(c)})
    assert r.headers["location"].startswith("/login?error=lark")
    assert lark_site.fake.calls == []


def test_state_errors_are_logged_without_an_account_name(lark_site):
    lark_site.configure()
    c = lark_site()
    callback(c, "x")
    (actor, detail), = audits(lark_site, "login_failed")
    assert actor == "?" and detail["via"] == "lark"


def test_a_bearer_token_is_not_a_session_in_the_callback(lark_site):
    """回调里读会话只认 cookie：Bearer token 不算「已登录」，这一趟照常当匿名走（进待绑定页）。"""
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    conn = connect(lark_site.db)
    token = issue_api_token(conn, "henry", "t")
    conn.close()
    c = lark_site()
    state = start(c)
    r = c.get(CALLBACK, params={"code": CODE, "state": state}, headers={"Authorization": f"Bearer {token}"})
    assert r.headers["location"].startswith("/login?lark=pending")


# ── 待绑定 ──────────────────────────────────────────────────────────────


def test_unbound_without_self_provision_goes_to_pending(lark_site):
    lark_site.configure()
    c = lark_site()
    r = go(c)
    assert r.status_code == 302 and r.headers["location"] == "/login?lark=pending&next=%2Fdoc%2Fx"
    assert r.headers["cache-control"] == "no-store"
    raw = set_cookies(r)[PENDING].lower()
    assert "httponly" in raw and "path=/api;" in raw + ";" and "max-age=600" in raw and "samesite=lax" in raw
    assert SESSION not in c.cookies

    assert methods(c) == {
        "password": True,
        "lark": True,
        "self_provision": False,
        "pending": {"name": "张三", "clash": None, "can_provision": False},
    }
    gone = c.delete("/api/auth/lark/pending")
    assert gone.status_code == 204 and cleared(set_cookies(gone)[PENDING])
    assert "pending" not in methods(c)
    assert len(lark_login.PENDINGS) == 0, "记录也删了"


def test_pending_next_defaults_are_dropped_from_the_login_url(lark_site):
    lark_site.configure()
    r = go(lark_site(), next="/")
    assert r.headers["location"] == "/login?lark=pending"


def test_an_unknown_pending_cookie_is_cleared_by_methods(lark_site):
    lark_site.configure()
    c = lark_site()
    c.cookies.set(PENDING, "made-up", path="/api")
    r = c.get("/api/auth/methods")
    assert "pending" not in r.json()
    assert cleared(set_cookies(r)[PENDING])
    assert PENDING not in set_cookies(lark_site().get("/api/auth/methods"))


def test_a_pending_does_not_outlive_the_switch(lark_site):
    lark_site.configure()
    c = lark_site()
    go(c)
    assert "pending" in methods(c)
    lark_site.configure(enabled=False)
    assert methods(c) == {"password": True, "lark": False, "self_provision": False}


# ── 密码登录顺手绑定 ────────────────────────────────────────────────────


def test_password_login_with_pending_binds(lark_site):
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    c = lark_site()
    go(c)
    r = c.post("/api/session", json={"username": "henry", "password": PASSWORD})
    assert r.status_code == 200
    body = r.json()
    assert body["user_id"] == "henry" and body["lark_bind"] == "bound"
    assert cleared(set_cookies(r)[PENDING]) and SESSION in set_cookies(r)
    assert "pending" not in methods(c)

    binding = binding_of(lark_site, "henry")
    assert (binding.union_id, binding.how, binding.lark_name, binding.tenant_key) == ("on_u1", "login", "张三", "t_main")
    ((actor, detail),) = audits(lark_site, "user_lark_bound")
    assert actor == "henry" and detail == {"username": "henry", "how": "login", "union": "on_u1"}
    # 之后用 Lark 直接就是 henry
    c2 = lark_site()
    assert go(c2).headers["location"] == "/doc/x"
    assert c2.get("/api/session").json()["user_id"] == "henry"


def test_password_login_with_pending_conflict(lark_site):
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    bind(lark_site, "henry", "on_other")
    c = lark_site()
    go(c)
    r = c.post("/api/session", json={"username": "henry", "password": PASSWORD})
    assert r.status_code == 200 and r.json()["lark_bind"] == "conflict"
    assert SESSION in set_cookies(r), "登录照常成功"
    assert cleared(set_cookies(r)[PENDING]) and "pending" not in methods(c)
    assert binding_of(lark_site, "henry").union_id == "on_other"
    assert audits(lark_site, "user_lark_bound") == []


def test_wrong_password_keeps_the_pending(lark_site):
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    c = lark_site()
    go(c)
    r = c.post("/api/session", json={"username": "henry", "password": "wrong-password"})
    assert r.status_code == 401
    assert PENDING not in set_cookies(r)
    assert methods(c)["pending"]["name"] == "张三"
    assert len(auth._login_failures["henry"]) == 1, "试错限流照计"
    assert binding_of(lark_site, "henry") is None
    # 还能再试
    assert c.post("/api/session", json={"username": "henry", "password": PASSWORD}).json()["lark_bind"] == "bound"


def test_expired_pending_is_just_a_plain_login(lark_site):
    """授权回来后服务重启、待绑定过期，人再输密码：照常登录，不绑、没有 ``lark_bind``、cookie 被清。"""
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    c = lark_site()
    go(c)
    lark_login.PENDINGS.clear()
    r = c.post("/api/session", json={"username": "henry", "password": PASSWORD})
    assert r.status_code == 200 and "lark_bind" not in r.json()
    assert cleared(set_cookies(r)[PENDING])
    assert binding_of(lark_site, "henry") is None


def test_pending_is_ignored_once_the_switch_is_off(lark_site):
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    c = lark_site()
    go(c)
    lark_site.configure(enabled=False)
    r = c.post("/api/session", json={"username": "henry", "password": PASSWORD})
    assert r.status_code == 200 and "lark_bind" not in r.json()
    assert cleared(set_cookies(r)[PENDING]) and binding_of(lark_site, "henry") is None


def test_plain_login_is_unchanged(lark_site):
    lark_site.configure()
    lark_site.account("henry", ["admin", "dev"])
    c = lark_site()
    r = c.post("/api/session", json={"username": "henry", "password": PASSWORD})
    assert r.status_code == 200
    assert set(r.json()) == {
        "skills", "llm_ready", "writeback", "can_write_any", "counts", "user_id", "roles", "scopes", "is_admin",
        "index", "stale_days", "layout",
    }, "不带口令登录的响应：没有 lark_bind，也没有 lark"
    assert list(set_cookies(r)) == [SESSION]
    ((actor, detail),) = audits(lark_site, "login")
    assert actor == "henry" and detail == {"ip": "testclient", "roles": ["admin", "dev"]}


def test_session_info_when_unbound_and_when_off(lark_site):
    lark_site.account("henry", ["admin"])
    c = sign_in(lark_site)
    assert c.get("/api/session").json()["lark"] == {"available": False, "bound": False, "name": None, "has_password": True}
    lark_site.configure()
    assert c.get("/api/session").json()["lark"] == {"available": True, "bound": False, "name": None, "has_password": True}


# ── 自助开通与撞名 ──────────────────────────────────────────────────────


def test_direct_provision_on_first_login(lark_site, monkeypatch):
    seen = []
    monkeypatch.setattr(usage, "record", lambda **kw: seen.append(kw))
    lark_site.configure(self_provision=True, provision_roles=["dev"])
    lark_site.fake = FakeLark(user={"en_name": "Henry Ford"})
    c = lark_site()
    r = go(c)
    assert r.status_code == 302 and r.headers["location"] == "/doc/x?lark=welcome"
    assert SESSION in set_cookies(r)
    me = c.get("/api/session").json()
    assert me["user_id"] == "henry.ford" and me["roles"] == ["dev"]
    assert me["lark"] == {"available": True, "bound": True, "name": "张三", "has_password": False}

    ((_, created),) = audits(lark_site, "user_create")
    assert created["via"] == "lark_provision"
    ((_, login),) = audits(lark_site, "login")
    assert login["via"] == "lark"
    usages = {(kw["what"], kw["user"], kw["channel"], kw["status"]) for kw in seen}
    assert ("开通账号", "henry.ford", "网页", usage.OK) in usages
    assert ("登录", "henry.ford", "网页", usage.OK) in usages


def test_clash_goes_to_pending_with_clash(lark_site):
    lark_site.configure(self_provision=True, provision_roles=["dev"])
    lark_site.account("henry.ford", ["dev"])
    lark_site.fake = FakeLark(user={"en_name": "Henry Ford"})
    c = lark_site()
    r = go(c)
    assert r.headers["location"].startswith("/login?lark=pending")
    assert SESSION not in c.cookies and count_users(lark_site) == 1
    assert methods(c)["pending"] == {"name": "张三", "clash": "henry.ford", "can_provision": True}


def test_email_never_logs_you_in(lark_site):
    lark_site.configure(self_provision=True, provision_roles=["dev"], read_email=True)
    lark_site.account("henry", ["admin"])
    lark_user(lark_site, email="henry@corp.com", en_name="Somebody Else")
    c = lark_site()
    r = go(c)
    assert SESSION not in set_cookies(r) and SESSION not in c.cookies, "邮箱对得上也不放进去"
    assert r.headers["location"].startswith("/login?lark=pending")
    assert methods(c)["pending"]["clash"] == "henry"
    assert c.get("/api/session").status_code == 401
    assert binding_of(lark_site, "henry") is None
    # 输了 henry 的密码才绑得上
    assert c.post("/api/session", json={"username": "henry", "password": PASSWORD}).json()["lark_bind"] == "bound"


# ── 已登录的人从侧栏来 ──────────────────────────────────────────────────


def test_logged_in_callback_outcomes(lark_site):
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    lark_site.account("lisi", ["dev"])
    c = sign_in(lark_site)

    # 没绑：有会话也绝不直接绑，记待绑定，回页面弹框要密码
    r = go(c)
    assert r.headers["location"] == "/doc/x?lark=bind"
    assert PENDING in set_cookies(r) and SESSION not in set_cookies(r)
    assert binding_of(lark_site, "henry") is None
    assert methods(c)["pending"]["name"] == "张三"

    # 绑的就是自己
    bind(lark_site, "henry")
    assert go(c).headers["location"] == "/doc/x?lark=already"

    # 绑的是别人：不换号、不说是谁
    conn = connect(lark_site.db)
    larkbind.unbind(conn, "henry")
    conn.close()
    bind(lark_site, "lisi")
    r = go(c)
    assert r.headers["location"] == "/doc/x?lark=taken"
    assert c.get("/api/session").json()["user_id"] == "henry"

    # 回调出错：回页面带代码
    lark_site.fake.token_reply = (200, {"code": 99, "msg": "boom"})
    assert go(c).headers["location"] == "/doc/x?lark=lark"
    assert c.get("/api/session").json()["user_id"] == "henry"


def test_a_logged_in_pending_without_a_clash_cannot_provision(lark_site):
    """从侧栏来绑的人（有会话、没撞名）：开着自助开通也不给「用别的用户名开通」——那个选项只在撞名时有。"""
    lark_site.configure(self_provision=True, provision_roles=["dev"])
    lark_site.account("henry", ["admin"])
    c = sign_in(lark_site)
    r = go(c)
    assert r.headers["location"] == "/doc/x?lark=bind"
    assert methods(c)["pending"] == {"name": "张三", "clash": None, "can_provision": False}
    assert count_users(lark_site) == 1


def test_the_pending_cookie_is_replaced_by_a_newer_one(lark_site):
    lark_site.configure()
    c = lark_site()
    go(c)
    first = c.cookies.get(PENDING)
    go(c)
    assert c.cookies.get(PENDING) != first
    assert lark_login.PENDINGS.peek(first) is None, "旧的记录随新的一起换掉，不留着占位置"


def test_logging_out_drops_a_leftover_pending(lark_site):
    """侧栏发起绑定、回来后没绑就登出：这个浏览器里的待绑定记录随登出一起删，不留给下一个输对密码的人。"""
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    lark_site.account("lisi", ["dev"])
    c = sign_in(lark_site)
    assert go(c).headers["location"] == "/doc/x?lark=bind"
    token = c.cookies.get(PENDING)
    assert token and lark_login.PENDINGS.peek(token) is not None

    r = c.delete("/api/session")
    assert r.status_code == 204 and r.content == b""
    raws = set_cookies(r)
    assert cleared(raws[SESSION]) and cleared(raws[PENDING]) and "path=/api" in raws[PENDING].lower()
    assert len(lark_login.PENDINGS) == 0, "记录删了"

    # 就算口令还在（比如另一个标签页留着的 cookie），下一个用密码登录的人也不会被绑上前一个人的 Lark
    c.cookies.set(PENDING, token, path="/api")
    r = c.post("/api/session", json={"username": "lisi", "password": PASSWORD})
    assert r.status_code == 200 and "lark_bind" not in r.json()
    assert binding_of(lark_site, "lisi") is None and binding_of(lark_site, "henry") is None
    assert audits(lark_site, "user_lark_bound") == []


def test_logging_out_without_a_pending_cookie_is_unchanged(lark_site):
    """没带待绑定 cookie 的登出：响应里只有清会话 cookie 这一条 Set-Cookie，别的待绑定记录也原样不动。"""
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    other = lark_site()
    go(other)  # 另一个浏览器里的待绑定
    assert len(lark_login.PENDINGS) == 1

    c = sign_in(lark_site)
    r = c.delete("/api/session")
    assert r.status_code == 204 and r.content == b""
    assert list(set_cookies(r)) == [SESSION] and cleared(set_cookies(r)[SESSION])
    assert PENDING not in r.headers.get("set-cookie", "")
    assert len(lark_login.PENDINGS) == 1, "别人的待绑定不受影响"
    assert c.get("/api/session").status_code == 401, "登出本身照常"


# ── 走到一半管理员改了设置 ──────────────────────────────────────────────


def test_settings_changed_mid_flow(lark_site):
    lark_site.account("henry", ["admin"])

    # 关掉开关：回调回登录页的 state 提示，不对着一页 404
    lark_site.configure(self_provision=True, provision_roles=["dev"])
    c = lark_site()
    state = start(c)
    lark_site.configure(enabled=False)
    r = callback(c, state)
    assert r.status_code == 302 and r.headers["location"] == "/login?error=state"
    assert lark_site.fake.calls == [] and len(lark_login.FLOWS) == 0
    assert count_users(lark_site) == 1

    # 关掉自助开通：进待绑定页，不建号
    lark_site.configure(self_provision=True, provision_roles=["dev"])
    c = lark_site()
    state = start(c)
    lark_site.configure(self_provision=False)
    r = callback(c, state)
    assert r.headers["location"].startswith("/login?lark=pending")
    assert count_users(lark_site) == 1 and SESSION not in c.cookies
    assert methods(c)["pending"]["can_provision"] is False

    # 默认角色被删光（内置角色可能挂在账号上删不掉，所以先建一个自定义的）：待绑定页「暂时开通不了」，审计记原因
    conn = connect(lark_site.db)
    access.create_role(conn, "temp-role", label="临时")
    conn.close()
    lark_site.configure(self_provision=True, provision_roles=["temp-role"])
    c = lark_site()
    state = start(c)
    conn = connect(lark_site.db)
    access.delete_role(conn, "temp-role")
    conn.close()
    r = callback(c, state)
    assert r.headers["location"].startswith("/login?lark=pending")
    assert count_users(lark_site) == 1 and SESSION not in c.cookies
    assert methods(c)["pending"] == {"name": "张三", "clash": None, "can_provision": False}
    ((actor, detail),) = audits(lark_site, "lark_provision_refused")
    assert actor == "?" and detail == {"reason": "roles_missing", "union": "on_u1"}


# ── 接口二：用别的用户名开通、已登录绑定、改用老账号、解绑 ─────────────

EXPIRED = "绑定已过期，请重新用 Lark 登录"
NOT_SESSION = "这一步要网页登录"
CANNOT_PROVISION = "开通不了，请联系管理员"
ACCOUNT_BOUND = "这个账号已经绑定了另一个 Lark 账号；要换绑请找管理员解绑"
LARK_BOUND = "这个 Lark 账号已经绑定了另一个知识库账号；要换绑请找管理员解绑"
LOGIN_FAILED = "用户名或密码不正确，或账号已停用。"


def bearer(site, username="henry") -> dict[str, str]:
    """给 ``username`` 签一枚只读 token，返回带它的请求头。"""
    conn = connect(site.db)
    try:
        return {"Authorization": f"Bearer {issue_api_token(conn, username, 'ro')}"}
    finally:
        conn.close()


def provisioned(site, en_name="Henry Ford"):
    """开着自助开通，用英文名 ``en_name`` 的 Lark 用户走一趟：开通出一个没有密码的账号并登录。返回已登录的客户端。"""
    site.configure(self_provision=True, provision_roles=["dev"])
    site.fake = FakeLark(user={"en_name": en_name})
    c = site()
    assert go(c).headers["location"] == "/doc/x?lark=welcome"
    return c


def user_status(site, username) -> str:
    conn = connect(site.db)
    try:
        return users.get_user(conn, username).status
    finally:
        conn.close()


def test_provision_another_name_after_clash(lark_site, monkeypatch):
    seen = []
    monkeypatch.setattr(usage, "record", lambda **kw: seen.append(kw))
    lark_site.configure(self_provision=True, provision_roles=["dev"])
    lark_site.account("henry.ford", ["dev"])
    lark_site.fake = FakeLark(user={"en_name": "Henry Ford"})
    c = lark_site()
    go(c)
    assert methods(c)["pending"] == {"name": "张三", "clash": "henry.ford", "can_provision": True}
    seen.clear()

    r = c.post("/api/auth/lark/provision")
    assert r.status_code == 200
    body = r.json()
    assert body["user_id"] == "henry.ford-2" and body["roles"] == ["dev"]
    cookies = set_cookies(r)
    assert SESSION in cookies and cleared(cookies[PENDING]), "发会话、清待绑定"
    assert "pending" not in methods(c) and len(lark_login.PENDINGS) == 0
    assert c.get("/api/session").json()["user_id"] == "henry.ford-2"

    binding = binding_of(lark_site, "henry.ford-2")
    assert (binding.union_id, binding.how, binding.lark_name) == ("on_u1", "provision", "张三")
    assert binding_of(lark_site, "henry.ford") is None, "老账号不动"
    ((_, created),) = audits(lark_site, "user_create")
    assert created == {"username": "henry.ford-2", "roles": ["dev"], "via": "lark_provision"}
    ((_, bound),) = audits(lark_site, "user_lark_bound")
    assert bound == {"username": "henry.ford-2", "how": "provision", "union": "on_u1"}
    ((_, login),) = audits(lark_site, "login")
    assert login["via"] == "lark" and login["tenant_key"] == "t_main"
    usages = {(kw["what"], kw["user"], kw["channel"], kw["status"]) for kw in seen}
    assert ("开通账号", "henry.ford-2", "网页", usage.OK) in usages
    assert ("登录", "henry.ford-2", "网页", usage.OK) in usages


def test_provision_needs_a_live_pending(lark_site):
    lark_site.configure(self_provision=True, provision_roles=["dev"])
    c = lark_site()
    r = c.post("/api/auth/lark/provision")
    assert r.status_code == 404 and r.json() == {"detail": EXPIRED}
    c.cookies.set(PENDING, "made-up", path="/api")
    assert c.post("/api/auth/lark/provision").status_code == 404
    assert count_users(lark_site) == 0


def test_provision_refuses_a_pending_that_cannot_provision(lark_site):
    """clash 为空（没撞名）或现在开不了（设置变了）：409 同一句，不建号。"""
    # 没撞名：没开自助开通时进待绑定
    lark_site.configure()
    c = lark_site()
    go(c)
    assert methods(c)["pending"]["clash"] is None
    r = c.post("/api/auth/lark/provision")
    assert r.status_code == 409 and r.json() == {"detail": CANNOT_PROVISION}
    assert "pending" in methods(c), "拒了不清待绑定，还能用密码绑"
    assert count_users(lark_site) == 0

    # 撞名之后管理员关了自助开通
    lark_site.configure(self_provision=True, provision_roles=["dev"])
    lark_site.account("henry.ford", ["dev"])
    lark_site.fake = FakeLark(user={"en_name": "Henry Ford"})
    c = lark_site()
    go(c)
    assert methods(c)["pending"]["can_provision"] is True
    lark_site.configure(self_provision=False)
    r = c.post("/api/auth/lark/provision")
    assert r.status_code == 409 and r.json() == {"detail": CANNOT_PROVISION}
    assert count_users(lark_site) == 1 and audits(lark_site, "lark_provision_refused") == []


def test_provision_refused_by_a_race_is_audited_and_leaves_nothing(lark_site):
    """判定之后这个 Lark 被别处绑走了：建号与绑定同一个事务，整个回滚；409，记 ``lark_provision_refused``。"""
    lark_site.configure(self_provision=True, provision_roles=["dev"])
    lark_site.account("henry.ford", ["dev"])
    lark_site.account("lisi", ["dev"])
    lark_site.fake = FakeLark(user={"en_name": "Henry Ford"})
    c = lark_site()
    go(c)
    bind(lark_site, "lisi", "on_u1")
    r = c.post("/api/auth/lark/provision")
    assert r.status_code == 409 and r.json() == {"detail": CANNOT_PROVISION}
    assert count_users(lark_site) == 2, "没有留下半个账号"
    ((actor, detail),) = audits(lark_site, "lark_provision_refused")
    assert actor == "?" and detail == {"reason": "already_bound", "union": "on_u1"}
    assert SESSION not in c.cookies


def test_provision_claims_the_pending_once(lark_site, monkeypatch):
    """双击 / 两个标签页同时点「用别的用户名开通」：待绑定口令只能被一个请求取走，后到的 404，不多开号、不多记审计。"""
    lark_site.configure(self_provision=True, provision_roles=["dev"])
    lark_site.account("henry.ford", ["dev"])
    lark_site.fake = FakeLark(user={"en_name": "Henry Ford"})
    c = lark_site()
    go(c)
    token = c.cookies.get(PENDING)
    assert c.post("/api/auth/lark/provision").status_code == 200
    # 同一个口令再来一次（浏览器还带着它）
    c.cookies.set(PENDING, token, path="/api")
    second = c.post("/api/auth/lark/provision")
    assert second.status_code == 404 and second.json() == {"detail": EXPIRED}
    assert count_users(lark_site) == 2 and audits(lark_site, "lark_provision_refused") == []

    # 两个请求同时越过了「看一眼」：判定通过之后口令被别的请求取走了 → 这一个 404，什么都不建
    lark_site.account("zhao", ["dev"])
    c2 = lark_site()
    lark_user(lark_site, union_id="on_u2", en_name="Zhao")
    go(c2)
    real = auth_lark._can_provision

    def raced(conn, cfg, pending):
        ok = real(conn, cfg, pending)
        lark_login.PENDINGS.clear()  # 别的请求在这一刻取走了
        return ok

    monkeypatch.setattr(auth_lark, "_can_provision", raced)
    users_before = count_users(lark_site)
    r = c2.post("/api/auth/lark/provision")
    assert r.status_code == 404 and r.json() == {"detail": EXPIRED}
    assert count_users(lark_site) == users_before and binding_of(lark_site, "zhao") is None
    assert audits(lark_site, "lark_provision_refused") == []


def test_logged_in_bind_claims_the_pending_once(lark_site, monkeypatch):
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    lark_site.account("lisi", ["dev"])
    c = sign_in(lark_site)
    go(c)
    token = c.cookies.get(PENDING)
    assert c.post("/api/auth/lark/bind", json={"password": PASSWORD}).status_code == 200
    # 同一个口令再交一次：第一次已经取走了，是 404，不是 409
    c.cookies.set(PENDING, token, path="/api")
    second = c.post("/api/auth/lark/bind", json={"password": PASSWORD})
    assert second.status_code == 404 and second.json() == {"detail": EXPIRED}
    assert len(audits(lark_site, "user_lark_bound")) == 1

    # 密码验完、绑定之前，口令被别的请求取走了：这一个 404，什么都不绑
    d = sign_in(lark_site, "lisi")
    lark_user(lark_site, union_id="on_u2")
    go(d)
    real = auth_lark.users.authenticate

    def raced(conn, username, password):
        found = real(conn, username, password)
        lark_login.PENDINGS.clear()
        return found

    monkeypatch.setattr(auth_lark.users, "authenticate", raced)
    r = d.post("/api/auth/lark/bind", json={"password": PASSWORD})
    assert r.status_code == 404 and r.json() == {"detail": EXPIRED}
    assert binding_of(lark_site, "lisi") is None and len(audits(lark_site, "user_lark_bound")) == 1


def test_a_passwordless_session_cannot_bind_another_lark(lark_site):
    """反目标：Lark 开通的无密码账号（会话被偷的人只剩这个会话）拿到别的 Lark 的待绑定，也绑不上——没有密码可交。"""
    c = provisioned(lark_site)
    lark_user(lark_site, union_id="on_u2", name="李四", en_name="")
    assert go(c).headers["location"] == "/doc/x?lark=bind"
    assert methods(c)["pending"]["name"] == "李四"
    for guess in ("any-password", "!lark"):
        r = c.post("/api/auth/lark/bind", json={"password": guess})
        assert r.status_code == 403 and r.json() == {"detail": "密码不对"}, guess
    conn = connect(lark_site.db)
    try:
        assert larkbind.binding_for_union(conn, "on_u2") is None
        assert larkbind.binding_for_user(conn, "henry.ford").union_id == "on_u1"
    finally:
        conn.close()
    assert methods(c)["pending"]["name"] == "李四", "待绑定还在"
    assert audits(lark_site, "user_lark_bound") == [
        ("henry.ford", {"username": "henry.ford", "how": "provision", "union": "on_u1"})
    ]
    assert c.get("/api/session").json()["user_id"] == "henry.ford"


def test_logged_in_bind_needs_the_password(lark_site):
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    c = sign_in(lark_site)
    assert go(c).headers["location"] == "/doc/x?lark=bind"

    bad = c.post("/api/auth/lark/bind", json={"password": "wrong-password"})
    assert bad.status_code == 403, "不是 401：401 会让前端把人踢回登录页"
    assert bad.json() == {"detail": "密码不对"}
    assert len(auth._password_failures["henry"]) == 1, "计入自助改密那本账"
    assert "henry" not in auth._login_failures
    assert c.get("/api/session").json()["user_id"] == "henry", "会话还在"
    assert binding_of(lark_site, "henry") is None
    assert methods(c)["pending"]["name"] == "张三", "密码错，待绑定保留，可以再试"

    ok = c.post("/api/auth/lark/bind", json={"password": PASSWORD})
    assert ok.status_code == 200 and ok.json() == {"lark_bind": "bound", "name": "张三"}
    assert cleared(set_cookies(ok)[PENDING]) and "pending" not in methods(c)
    assert "henry" not in auth._password_failures, "对了就清账"
    binding = binding_of(lark_site, "henry")
    assert (binding.union_id, binding.how, binding.lark_name, binding.tenant_key) == ("on_u1", "session", "张三", "t_main")
    ((actor, detail),) = audits(lark_site, "user_lark_bound")
    assert actor == "henry" and detail == {"username": "henry", "how": "session", "union": "on_u1"}
    # 绑完用 Lark 直接是 henry
    assert go(lark_site()).headers["location"] == "/doc/x"


def test_logged_in_bind_is_locked_after_too_many_wrong_passwords(lark_site):
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    c = sign_in(lark_site)
    go(c)
    for _ in range(5):
        auth.note_password_failure("henry")
    r = c.post("/api/auth/lark/bind", json={"password": PASSWORD})
    assert r.status_code == 429 and r.json() == {"detail": "试错太多次了，10 分钟后再试。"}, "锁住期间对的密码也不放"
    assert binding_of(lark_site, "henry") is None and "pending" in methods(c)


def test_simultaneous_guesses_on_bind_and_move_get_five_tries(lark_site, monkeypatch):
    """绑定与「改用老账号」也是验密码的口子：一波同时到的，真去验的同样只有 5 个。"""
    lark_site.account("henry", ["admin"])
    c = provisioned(lark_site)  # 已登录成 henry.ford
    lark_user(lark_site, union_id="on_u2", name="李四", en_name="")
    go(c)
    tried = slow_verify(monkeypatch)

    codes = burst(9, lambda: c.post("/api/auth/lark/bind", json={"password": "wrong"}).status_code)
    assert sorted(codes) == [403] * 5 + [429] * 4 and len(tried) == 5

    tried.clear()
    codes = burst(9, lambda: c.post(
        "/api/auth/lark/move", json={"username": "henry", "password": "wrong"}
    ).status_code)
    assert sorted(codes) == [403] * 5 + [429] * 4 and len(tried) == 5


def test_logged_in_bind_needs_a_web_session_and_a_pending(lark_site):
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    # 没有待绑定：404
    c = sign_in(lark_site)
    r = c.post("/api/auth/lark/bind", json={"password": PASSWORD})
    assert r.status_code == 404 and r.json() == {"detail": EXPIRED}
    # token 不行：403（待绑定口令在也一样，不动它）
    t = lark_site()
    go(t)
    r = t.post("/api/auth/lark/bind", json={"password": PASSWORD}, headers=bearer(lark_site))
    assert r.status_code == 403 and r.json() == {"detail": NOT_SESSION}
    assert "pending" in methods(t) and binding_of(lark_site, "henry") is None
    # 没登录：401
    assert lark_site().post("/api/auth/lark/bind", json={"password": PASSWORD}).status_code == 401
    # 过期的口令（服务重启也一样）：404
    go(c)
    lark_login.PENDINGS.clear()
    assert c.post("/api/auth/lark/bind", json={"password": PASSWORD}).status_code == 404


def test_logged_in_bind_conflicts(lark_site):
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    lark_site.account("lisi", ["dev"])
    # 账号侧：henry 已经绑了另一个 Lark
    bind(lark_site, "henry", "on_other")
    c = sign_in(lark_site)
    assert go(c).headers["location"] == "/doc/x?lark=bind"
    r = c.post("/api/auth/lark/bind", json={"password": PASSWORD})
    assert r.status_code == 409 and r.json() == {"detail": ACCOUNT_BOUND}
    assert cleared(set_cookies(r)[PENDING]) and "pending" not in methods(c), "冲突也清待绑定"
    assert binding_of(lark_site, "henry").union_id == "on_other"
    assert audits(lark_site, "user_lark_bound") == []

    # Lark 侧：授权回来之后这个 Lark 被别的账号绑走了
    conn = connect(lark_site.db)
    larkbind.unbind(conn, "henry")
    conn.close()
    assert go(c).headers["location"] == "/doc/x?lark=bind"
    bind(lark_site, "lisi", "on_u1")
    r = c.post("/api/auth/lark/bind", json={"password": PASSWORD})
    assert r.status_code == 409 and r.json() == {"detail": LARK_BOUND}
    assert cleared(set_cookies(r)[PENDING]) and "pending" not in methods(c)
    assert binding_of(lark_site, "henry") is None and binding_of(lark_site, "lisi").union_id == "on_u1"
    assert audits(lark_site, "user_lark_bound") == []


def test_move_to_the_old_account(lark_site):
    lark_site.account("henry", ["admin"])
    c = provisioned(lark_site)  # 没撞上 henry，多出一个 henry.ford
    assert c.get("/api/session").json()["user_id"] == "henry.ford"
    old_cookie = c.cookies.get(SESSION)

    # 密码错：403（不是 401），计入登录那本账；什么都没动
    bad = c.post("/api/auth/lark/move", json={"username": "henry", "password": "wrong-password"})
    assert bad.status_code == 403 and bad.json() == {"detail": LOGIN_FAILED}
    assert len(auth._login_failures["henry"]) == 1 and "henry.ford" not in auth._password_failures
    assert c.get("/api/session").json()["user_id"] == "henry.ford"
    assert binding_of(lark_site, "henry") is None and user_status(lark_site, "henry.ford") == "active"

    r = c.post("/api/auth/lark/move", json={"username": "henry", "password": PASSWORD})
    assert r.status_code == 200
    body = r.json()
    assert body["user_id"] == "henry" and body["is_admin"] is True and body["roles"] == ["admin"]
    assert SESSION in set_cookies(r)
    assert "henry" not in auth._login_failures, "对了就清账"
    assert c.get("/api/session").json()["user_id"] == "henry"

    binding = binding_of(lark_site, "henry")
    assert (binding.union_id, binding.how, binding.lark_name) == ("on_u1", "move", "张三")
    assert binding_of(lark_site, "henry.ford") is None
    assert user_status(lark_site, "henry.ford") == "disabled"
    stale = lark_site()
    stale.cookies.set(SESSION, old_cookie)
    assert stale.get("/api/session").status_code == 401, "新号停用，它原来的会话作废"

    ((actor, moved),) = audits(lark_site, "user_lark_moved")
    assert actor == "henry" and moved == {"from": "henry.ford", "to": "henry"}
    statuses = audits(lark_site, "user_status")
    assert statuses == [("henry", {"username": "henry.ford", "status": "disabled", "via": "lark_move"})]
    logins = audits(lark_site, "login")
    assert [a for a, _ in logins] == ["henry.ford", "henry"] and logins[-1][1]["via"] == "lark"

    # 之后走 Lark 直接登录成 henry
    c2 = lark_site()
    assert go(c2).headers["location"] == "/doc/x"
    assert c2.get("/api/session").json()["user_id"] == "henry"


def test_move_refusals(lark_site):
    lark_site.account("henry", ["admin"])
    lark_site.account("lisi", ["dev"])
    c = provisioned(lark_site)

    # 老账号已经绑了别的 Lark：409（账号侧那句），什么都不动
    bind(lark_site, "henry", "on_other")
    r = c.post("/api/auth/lark/move", json={"username": "henry", "password": PASSWORD})
    assert r.status_code == 409 and r.json() == {"detail": ACCOUNT_BOUND}
    assert c.get("/api/session").json()["user_id"] == "henry.ford"
    assert binding_of(lark_site, "henry.ford").how == "provision" and user_status(lark_site, "henry.ford") == "active"
    assert audits(lark_site, "user_lark_moved") == []

    # 老账号停用 / 不存在：和密码错一模一样的 403，不透露它在不在
    conn = connect(lark_site.db)
    users.set_status(conn, "lisi", "disabled")
    conn.close()
    for name in ("lisi", "nobody"):
        r = c.post("/api/auth/lark/move", json={"username": name, "password": PASSWORD})
        assert r.status_code == 403 and r.json() == {"detail": LOGIN_FAILED}, name
    assert len(auth._login_failures["lisi"]) == 1 and len(auth._login_failures["nobody"]) == 1

    # 试错太多：429，对的密码也不放
    for _ in range(5):
        auth.note_login_failure("henry")
    r = c.post("/api/auth/lark/move", json={"username": "henry", "password": PASSWORD})
    assert r.status_code == 429 and r.json() == {"detail": "登录试错太多次了，10 分钟后再试。"}

    # token 不行
    r = lark_site().post(
        "/api/auth/lark/move", json={"username": "henry", "password": PASSWORD}, headers=bearer(lark_site)
    )
    assert r.status_code == 403 and r.json() == {"detail": NOT_SESSION}


def test_move_failures_leave_a_trail(lark_site, monkeypatch):
    """密码错、被锁住：和 ``POST /api/session`` 一样记 ``login_failed`` 审计与「拒绝」使用日志（审计多一个 via 记号）。"""
    seen = []
    monkeypatch.setattr(usage, "record", lambda **kw: seen.append(kw))
    lark_site.account("henry", ["admin"])
    c = provisioned(lark_site)
    seen.clear()

    r = c.post("/api/auth/lark/move", json={"username": "henry", "password": "wrong-password"})
    assert r.status_code == 403
    assert audits(lark_site, "login_failed") == [("henry", {"ip": "testclient", "via": "lark_move"})]
    (line,) = seen
    assert (line["user"], line["channel"], line["what"], line["status"]) == ("henry", "网页", "登录", usage.REFUSED)
    assert line["ip"] == "testclient" and line["detail"] == {"原因": "用户名或密码不对，或账号已停用"}

    seen.clear()
    for _ in range(4):
        auth.note_login_failure("henry")  # 加上刚才那次，一共 5 次
    r = c.post("/api/auth/lark/move", json={"username": "henry", "password": PASSWORD})
    assert r.status_code == 429
    assert audits(lark_site, "login_failed")[-1] == ("henry", {"ip": "testclient", "locked": True, "via": "lark_move"})
    (line,) = seen
    assert (line["user"], line["what"], line["status"]) == ("henry", "登录", usage.REFUSED)
    assert line["detail"] == {"原因": "试错太多，暂时锁定"}
    assert len(audits(lark_site, "login_failed")) == 2
    assert binding_of(lark_site, "henry") is None, "被拒了什么都没动"
    # 不记密码、不记新号的东西
    assert PASSWORD not in whole_audit(lark_site) and "wrong-password" not in whole_audit(lark_site)


def test_move_is_only_for_passwordless_lark_accounts(lark_site):
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    lark_site.account("lisi", ["dev"])
    bind(lark_site, "lisi", "on_u1")
    c = sign_in(lark_site, "lisi")
    # 有密码的账号：409
    r = c.post("/api/auth/lark/move", json={"username": "henry", "password": PASSWORD})
    assert r.status_code == 409 and r.json() == {"detail": "只有用 Lark 自助开通、还没有密码的账号才能改用老账号"}
    assert binding_of(lark_site, "lisi").how == "login" and binding_of(lark_site, "henry") is None
    # 填自己：409
    r = c.post("/api/auth/lark/move", json={"username": "lisi", "password": PASSWORD})
    assert r.status_code == 409 and r.json() == {"detail": "这就是你现在的账号"}
    assert c.get("/api/session").json()["user_id"] == "lisi"


def test_self_unbind(lark_site):
    lark_site.configure()
    lark_site.account("henry", ["admin"])
    bind(lark_site, "henry")
    c = sign_in(lark_site)
    assert c.get("/api/session").json()["lark"]["bound"] is True

    # token 不行（只带 token、不带会话 cookie 的客户端）
    r = lark_site().delete("/api/auth/lark/binding", headers=bearer(lark_site))
    assert r.status_code == 403 and r.json() == {"detail": NOT_SESSION}
    assert binding_of(lark_site, "henry") is not None
    assert lark_site().delete("/api/auth/lark/binding").status_code == 401

    # 有密码：解绑成功
    r = c.delete("/api/auth/lark/binding")
    assert r.status_code == 204 and r.content == b""
    assert binding_of(lark_site, "henry") is None
    assert c.get("/api/session").json()["lark"] == {"available": True, "bound": False, "name": None, "has_password": True}
    ((actor, detail),) = audits(lark_site, "user_lark_unbound")
    assert actor == "henry" and detail == {"username": "henry", "by": "self"}

    # 没绑：404
    assert c.delete("/api/auth/lark/binding").status_code == 404
    assert len(audits(lark_site, "user_lark_unbound")) == 1


def test_self_unbind_needs_a_password(lark_site):
    """没有密码的账号（Lark 开通的）自己解不了：解了就登不进来。"""
    c = provisioned(lark_site)
    r = c.delete("/api/auth/lark/binding")
    assert r.status_code == 409 and r.json() == {"detail": "你的账号没有密码，解绑后就登不进来了；请找管理员"}
    assert binding_of(lark_site, "henry.ford").how == "provision"
    assert audits(lark_site, "user_lark_unbound") == []
    assert c.get("/api/session").json()["user_id"] == "henry.ford"


def test_the_account_endpoints_are_404_when_lark_login_is_off(lark_site):
    lark_site.account("henry", ["admin"])
    bind(lark_site, "henry")
    c = sign_in(lark_site)
    assert c.post("/api/auth/lark/provision").status_code == 404
    assert c.post("/api/auth/lark/bind", json={"password": PASSWORD}).status_code == 404
    assert c.post("/api/auth/lark/move", json={"username": "henry", "password": PASSWORD}).status_code == 404
    assert c.delete("/api/auth/lark/binding").status_code == 404
    assert binding_of(lark_site, "henry") is not None
    assert auth._login_failures == {} and auth._password_failures == {}


# ── serve 启动时的一行 ──────────────────────────────────────────────────


def _serve_banner(tmp_path, mini_kb, monkeypatch, capsys, *, values=None, secret="", public_url=""):
    import uvicorn

    from canon import cli
    from canon.core.config import Settings
    from canon.writeback import worker as W

    monkeypatch.setenv("CANON_ENV_FILE", str(tmp_path / "no-such.env"))
    monkeypatch.setenv("CANON_SECRET_KEY", RAW_KEY)
    for name in ("CANON_PUBLIC_URL", "CANON_WRITEBACK_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    if public_url:
        monkeypatch.setenv("CANON_PUBLIC_URL", public_url)
    db = tmp_path / "s.db"
    if values is not None:
        base = Settings(kb_root=mini_kb, db_path=db, secret_key=RAW_KEY)
        conn = connect(db)
        init_schema(conn)
        data = {"enabled": True, "platform": "lark", "app_id": "", "tenant_key": "", "self_provision": False,
                "provision_roles": [], "read_email": False, **values}
        appconfig.save(conn, base, appconfig.plan_save(conn, base, "lark_login", data, {"app_secret": secret}), actor="t")
        conn.close()
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    monkeypatch.setattr(W, "start_background", lambda settings, **kw: (None, None))
    capsys.readouterr()
    assert cli.main(["--kb-root", str(mini_kb), "--db", str(db), "serve"]) == 0
    return capsys.readouterr().err


def test_serve_prints_the_lark_login_line(tmp_path, mini_kb, monkeypatch, capsys):
    # 生效，开着自助开通
    err = _serve_banner(
        tmp_path, mini_kb, monkeypatch, capsys,
        values={"app_id": APP_ID, "self_provision": True, "provision_roles": ["dev"]},
        secret=SECRET, public_url="https://canon.example",
    )
    assert "Lark 登录已启用（Lark），自助开通 ✓" in err
    assert SECRET not in err and APP_ID not in err


def test_serve_names_the_platform_and_skips_self_provision_when_it_is_off(tmp_path, mini_kb, monkeypatch, capsys):
    err = _serve_banner(
        tmp_path, mini_kb, monkeypatch, capsys,
        values={"app_id": APP_ID, "platform": "feishu"}, secret=SECRET, public_url="https://canon.example",
    )
    assert "Lark 登录已启用（飞书）" in err and "自助开通" not in err


def test_serve_warns_when_lark_login_is_on_but_not_in_effect(tmp_path, mini_kb, monkeypatch, capsys):
    err = _serve_banner(tmp_path, mini_kb, monkeypatch, capsys, values={"app_id": ""}, secret="")
    assert "⚠ Lark 登录已打开但没有生效：缺 App ID、App Secret、对外地址（CANON_PUBLIC_URL）" in err
    assert "已启用" not in err


def test_serve_says_nothing_when_lark_login_is_off(tmp_path, mini_kb, monkeypatch, capsys):
    assert "Lark 登录" not in _serve_banner(tmp_path, mini_kb, monkeypatch, capsys)


def test_serve_says_nothing_when_lark_login_is_configured_but_switched_off(tmp_path, mini_kb, monkeypatch, capsys):
    err = _serve_banner(
        tmp_path, mini_kb, monkeypatch, capsys,
        values={"enabled": False, "app_id": APP_ID}, secret=SECRET, public_url="https://canon.example",
    )
    assert "Lark 登录" not in err
