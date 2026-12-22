"""技能安装包的下载票。

票是网页 / MCP 给 agent 的短时凭据：agent 没有 MCP token（或不该把它写进提示词）时，凭票下载安装包。
库里只存 sha256，明文只在签发时返回一次；每次签票顺手删过期行，不依赖任何后台任务。
**票只证明「某个账号在 24 小时内要过这几个包」**——下载时按账号**当时**的角色再判一次可见范围
（调用方的事），账号停用则 ``resolve`` 直接不认。
"""

from __future__ import annotations

import datetime
import sqlite3
from collections.abc import Sequence

from canon.core import audit
from canon.core.audit import CST
from canon.core.db import rebuild_transaction
from canon.identity.auth import new_token, token_hash

TTL_HOURS = 24


def _now(now: datetime.datetime | None) -> datetime.datetime:
    return (now or datetime.datetime.now(CST)).astimezone(CST)


def issue(
    conn: sqlite3.Connection,
    username: str,
    *,
    via: str = "web",
    items: Sequence[str] = (),
    now: datetime.datetime | None = None,
) -> tuple[str, str]:
    """签一张票，返回 ``(明文, expires_at)``。先删过期行；写审计 ``skill_prompt``（``items`` 是「名@版本」）。"""
    if via not in ("web", "mcp"):
        raise ValueError(f"via 只能是 web 或 mcp：{via!r}")
    moment = _now(now)
    expires = moment + datetime.timedelta(hours=TTL_HOURS)
    plain, digest = new_token()
    with rebuild_transaction(conn):
        conn.execute("DELETE FROM skill_ticket WHERE expires_at <= ?", (audit.now_iso(moment),))
        conn.execute(
            "INSERT INTO skill_ticket (token_hash, username, via, created_at, expires_at) VALUES (?,?,?,?,?)",
            (digest, username, via, audit.now_iso(moment), audit.now_iso(expires)),
        )
        audit.record(
            conn,
            actor=username,
            action="skill_prompt",
            detail={"via": via, "items": list(items)},
            now=moment,
        )
    return plain, audit.now_iso(expires)


def resolve(conn: sqlite3.Connection, plain: str, *, now: datetime.datetime | None = None) -> tuple[str, str] | None:
    """``(username, via)``；票不存在 / 过期 / 账号不是 active → None。只读。"""
    if not plain:
        return None
    row = conn.execute(
        "SELECT t.username, t.via, t.expires_at, u.status FROM skill_ticket t "
        "JOIN user u ON u.username = t.username WHERE t.token_hash = ?",
        (token_hash(plain),),
    ).fetchone()
    if row is None or row["status"] != "active":
        return None
    try:
        expires = datetime.datetime.fromisoformat(row["expires_at"])
    except ValueError:
        return None
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=CST)
    if expires <= _now(now):
        return None
    return row["username"], row["via"]
