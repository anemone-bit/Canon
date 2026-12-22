"""审计流水。

记登录、导出、文档访问、问答、提案与贡献、管理操作。导出是唯一「知识批量离开服务器」的动作，
所以审计不能关。
"""

from __future__ import annotations

import datetime
import json
import sqlite3
from typing import Any

CST = datetime.timezone(datetime.timedelta(hours=8))


def now_iso(now: datetime.datetime | None = None) -> str:
    return (now or datetime.datetime.now(CST)).isoformat(timespec="seconds")


def record(
    conn: sqlite3.Connection,
    actor: str,
    action: str,
    detail: dict[str, Any] | None = None,
    now: datetime.datetime | None = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO audit (ts, actor, action, detail) VALUES (?,?,?,?)",
        (
            now_iso(now),
            actor,
            action,
            json.dumps(detail or {}, ensure_ascii=False, default=str),
        ),
    )
    return int(cur.lastrowid)


def recent(
    conn: sqlite3.Connection, limit: int = 50, action: str | None = None
) -> list[sqlite3.Row]:
    if action is None:
        return conn.execute(
            "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return conn.execute(
        "SELECT * FROM audit WHERE action = ? ORDER BY id DESC LIMIT ?", (action, limit)
    ).fetchall()
