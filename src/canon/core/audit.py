"""审计流水。

记登录、导出、文档访问、问答、提案与贡献、管理操作。导出是唯一「知识批量离开服务器」的动作，
所以审计不能关。
"""

from __future__ import annotations

import datetime
import json
import logging
import sqlite3
from collections.abc import Callable
from typing import Any

from canon.core.db import rebuild_transaction

CST = datetime.timezone(datetime.timedelta(hours=8))

log = logging.getLogger("canon.audit")

#: 顺手记账（下载记录、报上来的已装版本、token 最近用过）愿意等写锁的毫秒数：重建索引 / 写回占着锁时
#: 别让读请求干等默认的 5 秒
BOOKKEEPING_WAIT_MS = 200
#: 事后补记的审计（``record_done``）多等一会儿：改一篇文档的增量索引占锁通常不到一秒，等得起，不该为它
#: 丢一行；全量重建要占好几秒，不陪它等
DONE_AUDIT_WAIT_MS = 2000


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


def best_effort(conn: sqlite3.Connection, fn: Callable[[], object], *, wait_ms: int = BOOKKEEPING_WAIT_MS) -> bool:
    """在一个事务里跑 ``fn``（顺手记账），写锁被占着、等了 ``wait_ms`` 毫秒还写不进去就放弃，返回是否记上了。

    等锁时间只在这一次里收短，``finally`` 里**还原**成原来的值——同一条连接上后面的写不能因此只肯等这么一会儿。"""
    previous = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    try:
        conn.execute(f"PRAGMA busy_timeout = {int(wait_ms)}")
        with rebuild_transaction(conn):
            fn()
    except sqlite3.OperationalError:
        return False
    finally:
        conn.execute(f"PRAGMA busy_timeout = {int(previous)}")
    return True


def record_done(conn: sqlite3.Connection, actor: str, action: str, detail: dict[str, Any] | None = None) -> bool:
    """事情**已经做成**之后补的审计：库正忙写不进去就不记，往日志里留一行，返回是否记上了。

    到这一步结果已经有了（跑完的 MCP 工具、答完的问答、落了库的提案），为了少一行流水报成失败，读的结果
    白算，写的会被 agent 再写一遍。还没做成的改动用 ``record``，和改动放在同一个事务里：记不上就都不算。
    """
    if best_effort(conn, lambda: record(conn, actor, action, detail), wait_ms=DONE_AUDIT_WAIT_MS):
        return True
    log.warning(
        "这一行审计写不进库（多半是正在重建索引）：%s %s %s",
        actor,
        action,
        json.dumps(detail or {}, ensure_ascii=False, default=str),
    )
    return False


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
