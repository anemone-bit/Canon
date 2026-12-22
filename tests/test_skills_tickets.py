"""技能安装包的下载票。"""

from __future__ import annotations

import datetime
import json

import pytest

from canon.core.audit import CST, now_iso
from canon.identity.auth import token_hash
from canon.identity.users import create_user, set_status
from canon.skills import tickets

NOW = datetime.datetime(2026, 12, 9, 10, 0, tzinfo=CST)
HOUR = datetime.timedelta(hours=1)


@pytest.fixture(autouse=True)
def users(conn, monkeypatch):
    monkeypatch.setattr("canon.identity.users.hash_password", lambda password: "x")  # argon2 太慢，这里用不上
    for name in ("alice", "bob"):
        create_user(conn, name, "pw-for-tests-1", roles=["dev"])


def dump(conn, table):
    return json.dumps([dict(r) for r in conn.execute(f"SELECT * FROM {table}")], ensure_ascii=False)


def test_issue_stores_only_the_hash_and_audits(conn):
    plain, expires_at = tickets.issue(conn, "alice", via="web", items=["my-tester@1.0.0", "my-kb@1.2.0"], now=NOW)

    assert plain and expires_at == now_iso(NOW + 24 * HOUR)
    row = conn.execute("SELECT * FROM skill_ticket").fetchone()
    assert (row["token_hash"], row["username"], row["via"]) == (token_hash(plain), "alice", "web")
    assert (row["created_at"], row["expires_at"]) == (now_iso(NOW), expires_at)
    assert plain not in dump(conn, "skill_ticket") and plain not in dump(conn, "audit")

    audit = conn.execute("SELECT actor, action, detail FROM audit WHERE action = 'skill_prompt'").fetchone()
    assert audit["actor"] == "alice"
    assert json.loads(audit["detail"]) == {"via": "web", "items": ["my-tester@1.0.0", "my-kb@1.2.0"]}


def test_issue_validates_via_and_defaults_items(conn):
    with pytest.raises(ValueError):
        tickets.issue(conn, "alice", via="ftp", now=NOW)
    assert conn.execute("SELECT COUNT(*) FROM skill_ticket").fetchone()[0] == 0
    plain, _ = tickets.issue(conn, "alice", via="mcp", now=NOW)
    assert tickets.resolve(conn, plain, now=NOW) == ("alice", "mcp")
    assert json.loads(conn.execute("SELECT detail FROM audit").fetchone()[0]) == {"via": "mcp", "items": []}


def test_every_ticket_is_different(conn):
    a, _ = tickets.issue(conn, "alice", now=NOW)
    b, _ = tickets.issue(conn, "alice", now=NOW)
    assert a != b and conn.execute("SELECT COUNT(*) FROM skill_ticket").fetchone()[0] == 2


def test_resolve_a_live_ticket(conn):
    plain, _ = tickets.issue(conn, "bob", now=NOW)
    assert tickets.resolve(conn, plain, now=NOW + HOUR) == ("bob", "web")
    assert tickets.resolve(conn, plain, now=NOW + 23 * HOUR) == ("bob", "web")


def test_resolve_expired_disabled_and_unknown(conn):
    plain, _ = tickets.issue(conn, "alice", now=NOW)
    assert tickets.resolve(conn, plain, now=NOW + 25 * HOUR) is None
    assert tickets.resolve(conn, plain, now=NOW + 24 * HOUR) is None  # 到点就失效

    set_status(conn, "alice", "disabled")
    assert tickets.resolve(conn, plain, now=NOW + HOUR) is None
    set_status(conn, "alice", "active")
    assert tickets.resolve(conn, plain, now=NOW + HOUR) == ("alice", "web")

    assert tickets.resolve(conn, "not-a-ticket", now=NOW) is None
    assert tickets.resolve(conn, "", now=NOW) is None
    assert tickets.resolve(conn, token_hash(plain), now=NOW) is None  # 库里的哈希不能当票用


def test_resolve_never_deletes(conn):
    plain, _ = tickets.issue(conn, "alice", now=NOW)
    assert tickets.resolve(conn, plain, now=NOW + 30 * HOUR) is None
    assert conn.execute("SELECT COUNT(*) FROM skill_ticket").fetchone()[0] == 1


def test_issue_sweeps_expired_rows(conn):
    old, _ = tickets.issue(conn, "alice", now=NOW)
    mid, _ = tickets.issue(conn, "bob", now=NOW + 10 * HOUR)
    new, _ = tickets.issue(conn, "alice", now=NOW + 25 * HOUR)  # 此刻第一张已过期
    hashes = {r[0] for r in conn.execute("SELECT token_hash FROM skill_ticket")}
    assert hashes == {token_hash(mid), token_hash(new)}
    assert tickets.resolve(conn, old, now=NOW + 25 * HOUR) is None
    assert tickets.resolve(conn, mid, now=NOW + 25 * HOUR) == ("bob", "web")
