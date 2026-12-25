"""登录口的三件小事：试错限流、cookie 的 Secure、过期会话清理。

站点已经公网可达。自助改密一直有 5 次 / 10 分钟的限流（test_password_change.py），登录口
却是裸的——同一把密码，换个入口就能无限试。
"""

from __future__ import annotations

import datetime

from burst_helpers import burst, slow_verify

from canon.core.audit import CST
from canon.core.db import connect, init_schema

GOOD = "pw-123456"


def _post(client, username, password):
    return client.post("/api/session", json={"username": username, "password": password})


def test_login_is_refused_after_five_wrong_passwords(live_app, make_account):
    make_account("henry", ["admin"])
    c = live_app()
    for _ in range(5):
        assert _post(c, "henry", "nope").status_code == 401

    locked = _post(c, "henry", GOOD)

    assert locked.status_code == 429, "锁住期间连对的密码也不放——不然猜中的那一次照样进得来"
    assert "10 分钟" in locked.json()["detail"]
    assert "set-cookie" not in locked.headers


def test_the_lockout_lifts_once_the_failures_are_ten_minutes_old(live_app, make_account):
    from canon.identity import auth as identity_auth

    make_account("henry", ["admin"])
    stale = datetime.datetime.now(CST) - datetime.timedelta(minutes=11)
    identity_auth._login_failures["henry"] = [stale] * 5

    assert _post(live_app(), "henry", GOOD).status_code == 200


def test_a_successful_login_clears_the_failure_count(live_app, make_account):
    make_account("henry", ["admin"])
    c = live_app()
    for _ in range(4):
        _post(c, "henry", "nope")
    assert _post(c, "henry", GOOD).status_code == 200
    for _ in range(4):
        _post(c, "henry", "nope")

    assert _post(c, "henry", GOOD).status_code == 200


def test_unknown_usernames_are_locked_the_same_way(live_app, make_account):
    """不存在的用户名也照样计数、照样锁：429 不能变成「这个用户名存在」的探测信号。"""
    make_account("henry", ["admin"])
    c = live_app()
    for _ in range(5):
        assert _post(c, "ghost", "nope").status_code == 401

    assert _post(c, "ghost", "nope").status_code == 429


def test_the_lockout_is_per_username(live_app, make_account):
    make_account("henry", ["admin"])
    make_account("amy", ["dev"])
    c = live_app()
    for _ in range(5):
        _post(c, "henry", "nope")

    assert _post(c, "amy", GOOD).status_code == 200


def test_a_locked_out_attempt_is_audited(live_app, make_account):
    make_account("henry", ["admin"])
    c = live_app()
    for _ in range(6):
        _post(c, "henry", "nope")

    conn = connect(live_app.db)
    try:
        rows = conn.execute(
            "SELECT detail FROM audit WHERE actor = 'henry' AND action = 'login_failed'"
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) == 6
    assert sum('"locked": true' in r["detail"] for r in rows) == 1


def test_a_burst_of_simultaneous_guesses_still_gets_only_five_tries(live_app, make_account, monkeypatch):
    """同一刻到的请求不能都看到「还没锁」：一波 16 个，真去验密码的只有 5 个，其余 429。"""
    make_account("henry", ["admin"])
    c = live_app()
    tried = slow_verify(monkeypatch)

    codes = burst(16, lambda: _post(c, "henry", "nope").status_code)

    assert sorted(codes) == [401] * 5 + [429] * 11
    assert len(tried) == 5
    assert _post(c, "henry", GOOD).status_code == 429


def test_simultaneous_correct_logins_never_lock_the_account(live_app, make_account, monkeypatch):
    """正在验的那几次还没有结果，不能当失败算：几个标签页一起登、密码都对，一个都不该被拒。"""
    make_account("henry", ["admin"])
    c = live_app()
    for _ in range(4):
        _post(c, "henry", "nope")
    slow_verify(monkeypatch, 0.01)

    assert burst(8, lambda: _post(c, "henry", GOOD).status_code) == [200] * 8


# ── cookie 的 Secure ───────────────────────────────────────────────


def _app_with_public_url(tmp_path, mini_kb, public_url):
    import shutil

    from canon.core.config import Settings
    from canon.identity.users import create_user
    from canon.web.app import create_app

    kb = tmp_path / "kb"
    shutil.copytree(mini_kb, kb)
    db = tmp_path / "live.db"
    conn = connect(db)
    init_schema(conn)
    create_user(conn, "henry", GOOD, roles=["admin"], created_by="test")
    conn.close()
    return create_app(Settings(kb_root=kb, db_path=db, public_url=public_url))


def _login_cookie(app, base_url) -> str:
    from fastapi.testclient import TestClient

    with TestClient(app, base_url=base_url) as client:
        r = _post(client, "henry", GOOD)
        assert r.status_code == 200, r.text[:300]
        return r.headers["set-cookie"].lower()


def test_session_cookie_is_secure_on_the_https_public_address(tmp_path, mini_kb):
    """TLS 在 Cloudflare / 网关上就卸了，到应用这里是 http——认的是「这个域名对外是 https」。"""
    app = _app_with_public_url(tmp_path, mini_kb, "https://kb.example.com")
    assert "secure" in _login_cookie(app, "http://kb.example.com")


def test_session_cookie_is_secure_when_the_request_itself_is_https(tmp_path, mini_kb):
    app = _app_with_public_url(tmp_path, mini_kb, "")
    assert "secure" in _login_cookie(app, "https://testserver")


def test_session_cookie_is_not_secure_over_plain_http(tmp_path, mini_kb):
    """本机 http://127.0.0.1、kubectl port-forward：带了 Secure 浏览器就不回传，登不进去。"""
    app = _app_with_public_url(tmp_path, mini_kb, "https://kb.example.com")
    assert "secure" not in _login_cookie(app, "http://testserver")


# ── 过期会话 ───────────────────────────────────────────────────────


def test_logging_in_sweeps_expired_sessions(live_app, make_account, login):
    from canon.identity.auth import create_session

    make_account("henry", ["admin"])
    conn = connect(live_app.db)
    long_ago = datetime.datetime.now(CST) - datetime.timedelta(days=30)
    create_session(conn, "henry", now=long_ago)
    assert conn.execute("SELECT count(*) FROM session").fetchone()[0] == 1

    login("henry")

    try:
        assert conn.execute("SELECT count(*) FROM session").fetchone()[0] == 1, (
            "只剩刚登录的这一条，过期的那条该清掉"
        )
    finally:
        conn.close()
