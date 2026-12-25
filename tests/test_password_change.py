"""自助修改密码 + 管理重置踢线一致性。

覆盖：改自己（验旧密码、踢其他设备、保当前会话）、试错限流（5 次 / 10 分钟）、
token 一律 403（只读与可写都算）、新密码规则边界、admin 网页重置踢掉目标全部会话、
改密不吊销 API token。
"""

from __future__ import annotations

import datetime

import pytest
from burst_helpers import burst, slow_verify

from canon.core.db import connect, init_schema
from canon.identity import auth as identity_auth
from canon.identity.auth import issue_api_token, token_hash


@pytest.fixture(autouse=True)
def _reset_lockout():
    """限流是进程内存——测试之间必须清零，不然一条用例的失败次数泄进下一条。"""
    identity_auth._password_failures.clear()
    yield
    identity_auth._password_failures.clear()


def _audit_actions(db, actor: str) -> list[str]:
    c = connect(db)
    init_schema(c)
    rows = c.execute(
        "SELECT action FROM audit WHERE actor=? ORDER BY id", (actor,)
    ).fetchall()
    c.close()
    return [r["action"] for r in rows]


NEW_PW = "new-pw-abcdef123"


def test_change_own_password_keeps_current_kicks_other_devices(make_account, login, live_app):
    make_account("lisi", ["dev"])
    here = login("lisi")
    other_device = login("lisi")

    r = here.put(
        "/api/session/password",
        json={"old_password": "pw-123456", "new_password": NEW_PW},
    )
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["ok"] is True and body["sessions_revoked"] >= 1

    assert here.get("/api/session").status_code == 200, "当前会话保留"
    assert other_device.get("/api/session").status_code == 401, "其他设备被踢"

    fresh = live_app()
    assert fresh.post("/api/session", json={"username": "lisi", "password": "pw-123456"}).status_code == 401
    assert fresh.post("/api/session", json={"username": "lisi", "password": NEW_PW}).status_code == 200
    assert "password_changed" in _audit_actions(live_app.db, "lisi")


def test_wrong_old_password_is_401_and_still_recoverable(make_account, login):
    make_account("lisi", ["dev"])
    c = login("lisi")

    r = c.put(
        "/api/session/password",
        json={"old_password": "totally-wrong", "new_password": NEW_PW},
    )
    # 403 而非 401：前端的 401 全局处理器会清会话踢登录页，输错旧密码不该登出
    assert r.status_code == 403
    assert r.json()["detail"]["reason"] == "旧密码不对"

    r = c.put(
        "/api/session/password",
        json={"old_password": "pw-123456", "new_password": NEW_PW},
    )
    assert r.status_code == 200, "失败次数没到 5 之前，正确的旧密码照样能改"


def test_five_failures_lock_the_window_then_expire(make_account, login):
    make_account("lisi", ["dev"])
    c = login("lisi")
    for _ in range(5):
        r = c.put(
            "/api/session/password",
            json={"old_password": "wrong-again", "new_password": NEW_PW},
        )
        assert r.status_code == 403

    r = c.put(
        "/api/session/password",
        json={"old_password": "pw-123456", "new_password": NEW_PW},
    )
    assert r.status_code == 429, "第 6 次即便旧密码对也先吃限流"
    assert "再试" in r.json()["detail"]["reason"]

    # 窗口滑过去：把记录的失败时间整体回拨 11 分钟（用 auth 自己的 _now，时区一致）
    stale = identity_auth._now() - datetime.timedelta(minutes=11)
    identity_auth._password_failures["lisi"] = [stale] * 5
    r = c.put(
        "/api/session/password",
        json={"old_password": "pw-123456", "new_password": NEW_PW},
    )
    assert r.status_code == 200


def test_a_burst_of_simultaneous_guesses_still_gets_only_five_tries(make_account, login, monkeypatch):
    make_account("lisi", ["dev"])
    c = login("lisi")
    tried = slow_verify(monkeypatch)

    codes = burst(12, lambda: c.put(
        "/api/session/password", json={"old_password": "wrong", "new_password": NEW_PW}
    ).status_code)

    assert sorted(codes) == [403] * 5 + [429] * 7
    assert len(tried) == 5


def test_success_clears_the_failure_counter(make_account, login):
    make_account("lisi", ["dev"])
    c = login("lisi")
    for _ in range(4):
        c.put("/api/session/password", json={"old_password": "x1", "new_password": NEW_PW})
    assert c.put(
        "/api/session/password", json={"old_password": "pw-123456", "new_password": NEW_PW}
    ).status_code == 200
    # 成功清零：再连错 5 次才会再锁
    for _ in range(4):
        c.put("/api/session/password", json={"old_password": "x2", "new_password": "another-pw-456"})
    assert c.put(
        "/api/session/password", json={"old_password": NEW_PW, "new_password": "another-pw-456"}
    ).status_code == 200


@pytest.mark.parametrize("can_write", [False, True])
def test_tokens_cannot_change_password(make_account, login, live_app, can_write):
    make_account("lisi", ["dev"])
    c = connect(live_app.db)
    init_schema(c)
    plain = issue_api_token(c, "lisi", "e2e", can_write=can_write)
    c.close()

    r = live_app().put(
        "/api/session/password",
        json={"old_password": "pw-123456", "new_password": NEW_PW},
        headers={"Authorization": f"Bearer {plain}"},
    )
    assert r.status_code == 403, "token 一律改不了密码，可写也一样"
    assert "网页登录" in r.json()["detail"]["reason"]


def test_anonymous_gets_401(live_app):
    r = live_app().put(
        "/api/session/password", json={"old_password": "x", "new_password": NEW_PW}
    )
    assert r.status_code == 401


@pytest.mark.parametrize(
    ("new_pw", "why"),
    [
        ("short9!", "长度"),
        ("changeme-user", "用户名"),
        ("middle-pw-123", "旧密码"),
    ],
)
def test_bad_new_password_is_422_with_reason(make_account, login, new_pw, why):
    # 用户名/旧密码的用例要先让它们本身过长度关（规则按长度 → 用户名 → 旧密码的顺序报第一条）
    make_account("changeme-user", ["dev"])
    c = login("changeme-user")
    current = "pw-123456"
    if new_pw == "middle-pw-123":  # 让旧密码本身先过长度关
        ok = c.put(
            "/api/session/password",
            json={"old_password": current, "new_password": "middle-pw-123"},
        )
        assert ok.status_code == 200
        current = "middle-pw-123"
    r = c.put(
        "/api/session/password", json={"old_password": current, "new_password": new_pw}
    )
    assert r.status_code == 422
    assert why in r.json()["detail"]["reason"]


def test_password_length_boundaries(make_account, login):
    make_account("lisi", ["dev"])
    c = login("lisi")
    assert c.put(
        "/api/session/password", json={"old_password": "pw-123456", "new_password": "a" * 9}
    ).status_code == 422
    assert c.put(
        "/api/session/password", json={"old_password": "pw-123456", "new_password": "a" * 10}
    ).status_code == 200
    assert c.put(
        "/api/session/password", json={"old_password": "a" * 10, "new_password": "b" * 256}
    ).status_code == 200
    assert c.put(
        "/api/session/password", json={"old_password": "b" * 256, "new_password": "c" * 257}
    ).status_code == 422


def test_admin_web_reset_kicks_all_sessions(make_account, login, live_app):
    make_account("lisi", ["dev"])
    make_account("boss", ["admin"])
    lisi_a = login("lisi")
    lisi_b = login("lisi")
    admin = login("boss")

    r = admin.put("/api/admin/users/lisi/password", json={"password": "reset-pw-12345"})
    assert r.status_code == 200, r.text[:300]
    assert r.json()["sessions_revoked"] == 2, "网页重置与 CLI 对齐：目标全部会话都踢"
    assert lisi_a.get("/api/session").status_code == 401
    assert lisi_b.get("/api/session").status_code == 401
    assert live_app().post(
        "/api/session", json={"username": "lisi", "password": "reset-pw-12345"}
    ).status_code == 200


def test_admin_reset_still_refuses_read_only_tokens(make_account, login, live_app):
    make_account("boss", ["admin"])
    c = connect(live_app.db)
    init_schema(c)
    plain = issue_api_token(c, "boss", "ro", can_write=False)
    c.close()
    r = live_app().put(
        "/api/admin/users/lisi/password",
        json={"password": "reset-pw-12345"},
        headers={"Authorization": f"Bearer {plain}"},
    )
    assert r.status_code == 403


def test_password_change_keeps_api_tokens(make_account, login, live_app):
    make_account("lisi", ["dev"])
    c = connect(live_app.db)
    init_schema(c)
    plain = issue_api_token(c, "lisi", "keep-me", can_write=False)
    c.close()
    who = live_app()

    r = login("lisi").put(
        "/api/session/password", json={"old_password": "pw-123456", "new_password": NEW_PW}
    )
    assert r.status_code == 200
    r = who.get("/api/session", headers={"Authorization": f"Bearer {plain}"})
    assert r.status_code == 200, "改密码不吊销 API token——token 是独立凭据"


def test_token_hash_helper_is_stable():
    assert token_hash("abc") == token_hash("abc")
    assert token_hash("abc") != token_hash("abd")
