import datetime

import pytest

from canon.identity.auth import (
    create_session,
    hash_password,
    MAX_API_TOKENS,
    TokenLimit,
    count_api_tokens,
    issue_api_token,
    list_api_tokens,
    purge_expired_sessions,
    resolve_api_token,
    resolve_session,
    revoke_all_sessions,
    revoke_api_token,
    revoke_session,
    token_hash,
    verify_password,
)
from canon.identity.users import authenticate, create_user, set_password, set_status

NOW = datetime.datetime(2026, 8, 28, 10, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))


@pytest.fixture
def u(conn):
    create_user(conn, "henry", "s3cret", roles=["admin"], created_by="bootstrap")
    return conn


def test_password_hash_is_not_the_plaintext_and_is_salted():
    a = hash_password("s3cret")
    b = hash_password("s3cret")
    assert "s3cret" not in a
    assert a != b, "同一密码两次哈希必须不同（加盐）"
    assert verify_password(a, "s3cret") is True
    assert verify_password(b, "s3cret") is True


def test_verify_rejects_wrong_password_and_garbage():
    h = hash_password("s3cret")
    assert verify_password(h, "wrong") is False
    assert verify_password("not-a-hash", "s3cret") is False


def test_authenticate(u):
    assert authenticate(u, "henry", "s3cret").username == "henry"
    assert authenticate(u, "henry", "nope") is None
    assert authenticate(u, "ghost", "s3cret") is None


def test_disabled_user_cannot_authenticate_or_get_a_session(u):
    set_status(u, "henry", "disabled")
    assert authenticate(u, "henry", "s3cret") is None
    with pytest.raises(PermissionError):
        create_session(u, "henry")


def test_session_roundtrip(u):
    token = create_session(u, "henry", now=NOW)
    p = resolve_session(u, token, now=NOW)
    assert p is not None
    assert p.username == "henry"
    assert p.roles == ("admin",)
    assert p.via == "session"


def test_only_the_hash_is_stored(u):
    token = create_session(u, "henry", now=NOW)
    rows = u.execute("SELECT token_hash FROM session").fetchall()
    assert rows[0]["token_hash"] == token_hash(token)
    assert token not in rows[0]["token_hash"]
    assert u.execute("SELECT count(*) FROM session WHERE token_hash = ?", (token,)).fetchone()[0] == 0


def test_expired_session_does_not_resolve(u):
    token = create_session(u, "henry", days=1, now=NOW)
    later = NOW + datetime.timedelta(days=2)
    assert resolve_session(u, token, now=later) is None


def test_revoked_session_is_dead_immediately(u):
    token = create_session(u, "henry", now=NOW)
    revoke_session(u, token)
    assert resolve_session(u, token, now=NOW) is None


def test_disabling_a_user_kills_live_sessions(u):
    """停号必须断掉在用会话，否则「停号」只挡住下次登录。"""
    token = create_session(u, "henry", now=NOW)
    set_status(u, "henry", "disabled")
    assert resolve_session(u, token, now=NOW) is None


def test_changing_the_password_logs_everyone_out(u):
    token = create_session(u, "henry", now=NOW)
    set_password(u, "henry", "new-one")
    assert resolve_session(u, token, now=NOW) is None
    assert authenticate(u, "henry", "new-one").username == "henry"


def test_revoke_all_sessions(u):
    a = create_session(u, "henry", now=NOW)
    b = create_session(u, "henry", now=NOW)
    revoke_all_sessions(u, "henry")
    assert resolve_session(u, a, now=NOW) is None
    assert resolve_session(u, b, now=NOW) is None


def test_purge_expired_sessions(u):
    create_session(u, "henry", days=1, now=NOW)
    create_session(u, "henry", days=30, now=NOW)
    assert purge_expired_sessions(u, now=NOW + datetime.timedelta(days=2)) == 1
    assert u.execute("SELECT count(*) FROM session").fetchone()[0] == 1


def test_unknown_token_resolves_to_nothing(u):
    assert resolve_session(u, "made-up") is None
    assert resolve_session(u, "") is None


def test_api_token_roundtrip_and_last_used(u):
    token = issue_api_token(u, "henry", "mcp-laptop", now=NOW)
    p = resolve_api_token(u, token, now=NOW)
    assert p is not None and p.username == "henry" and p.via == "api_token"
    row = list_api_tokens(u, "henry")[0]
    assert row["name"] == "mcp-laptop"
    assert row["last_used"] is not None
    assert row["token_hash"] == token_hash(token)


def test_revoked_api_token_stops_working(u):
    token = issue_api_token(u, "henry", now=NOW)
    revoke_api_token(u, token_hash(token))
    assert resolve_api_token(u, token, now=NOW) is None


def test_disabling_a_user_revokes_their_api_tokens(u):
    token = issue_api_token(u, "henry", now=NOW)
    set_status(u, "henry", "disabled")
    assert resolve_api_token(u, token, now=NOW) is None


def test_api_token_inherits_current_roles(u):
    from canon.identity.users import set_roles

    token = issue_api_token(u, "henry", now=NOW)
    set_roles(u, "henry", ["product"])
    p = resolve_api_token(u, token, now=NOW)
    assert p.roles == ("product",), "token 继承的是当下角色，不是签发时的快照"


# ── token 上限与列表口径 ──────────────────────────────────────────


def test_issuing_stops_at_the_cap(u):
    for i in range(MAX_API_TOKENS):
        issue_api_token(u, "henry", f"t{i}", now=NOW)
    with pytest.raises(TokenLimit):
        issue_api_token(u, "henry", "one-too-many", now=NOW)


def test_the_cap_counts_only_live_tokens(u):
    """吊销一个就腾出一个位置，不然轮换五次之后就永远签不出来了。"""
    tokens = [issue_api_token(u, "henry", f"t{i}", now=NOW) for i in range(MAX_API_TOKENS)]
    revoke_api_token(u, token_hash(tokens[0]))
    assert count_api_tokens(u, "henry") == MAX_API_TOKENS - 1
    issue_api_token(u, "henry", "rotated", now=NOW)  # 不炸就是对的


def test_the_cap_is_per_user(u):
    from canon.identity.users import create_user

    create_user(u, "petra", "pw-123456", roles=["product"], created_by="test")
    for i in range(MAX_API_TOKENS):
        issue_api_token(u, "henry", f"t{i}", now=NOW)
    issue_api_token(u, "petra", "mine", now=NOW)  # 别人满了不影响我


def test_the_cap_can_be_lifted_for_scripts(u):
    for i in range(MAX_API_TOKENS + 3):
        issue_api_token(u, "henry", f"t{i}", now=NOW, limit=None)
    assert count_api_tokens(u, "henry") == MAX_API_TOKENS + 3


def test_listing_hides_revoked_tokens_by_default(u):
    live = issue_api_token(u, "henry", "live", now=NOW)
    dead = issue_api_token(u, "henry", "dead", now=NOW)
    revoke_api_token(u, token_hash(dead))
    assert [r["name"] for r in list_api_tokens(u, "henry")] == ["live"]
    assert {r["name"] for r in list_api_tokens(u, "henry", include_revoked=True)} == {
        "live",
        "dead",
    }
    assert token_hash(live)  # 静音 linter


def test_revoke_scoped_to_a_user_refuses_other_peoples_tokens(u):
    """自助吊销走这条路：SQL 里就把范围收到本人名下。"""
    from canon.identity.users import create_user

    create_user(u, "petra", "pw-123456", roles=["product"], created_by="test")
    mine = issue_api_token(u, "petra", "petra-laptop", now=NOW)
    assert revoke_api_token(u, token_hash(mine), username="henry") is False
    assert resolve_api_token(u, mine, now=NOW) is not None, "别人动不了它"
    assert revoke_api_token(u, token_hash(mine), username="petra") is True
    assert resolve_api_token(u, mine, now=NOW) is None


def test_revoking_twice_reports_no_change(u):
    token = issue_api_token(u, "henry", now=NOW)
    assert revoke_api_token(u, token_hash(token), username="henry") is True
    assert revoke_api_token(u, token_hash(token), username="henry") is False


def test_revoked_rows_stay_in_the_table(u):
    """行不删，只置 revoked——删掉就没法回答「这个 hash 曾经签发过吗」。"""
    token = issue_api_token(u, "henry", "gone", now=NOW)
    revoke_api_token(u, token_hash(token))
    row = u.execute(
        "SELECT revoked FROM api_token WHERE token_hash = ?", (token_hash(token),)
    ).fetchone()
    assert row is not None and row["revoked"] == 1
