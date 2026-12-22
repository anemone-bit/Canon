"""跨进程写锁。

服务端的落库、CLI ``canon sync`` / ``index``（post-receive 调的就是 sync）、``writeback repair``
可能同时去动线上工作副本。用一个独立 SQLite 文件上的 ``BEGIN IMMEDIATE`` 做互斥：零依赖、
同一进程的不同线程与不同进程一样排队、持有者崩溃时操作系统自动放锁。

**不可重入**：持锁时要做同步就调 ``sync.sync_locked``，不要再拿一次锁（会自己等自己到超时）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

LOCK_TIMEOUT = 30.0
BUSY = "知识库正在写入，请稍后重试"


class WriteBusy(RuntimeError):
    """等锁超时。消息就是给人看的那一句。"""


@contextmanager
def kb_write_lock(path: Path | str, *, timeout: float = LOCK_TIMEOUT) -> Iterator[None]:
    lock_path = Path(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(lock_path, timeout=timeout, isolation_level=None, check_same_thread=False)
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise WriteBusy(BUSY) from exc
        try:
            yield
        finally:
            conn.execute("ROLLBACK")
    finally:
        conn.close()
