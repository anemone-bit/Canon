"""会话快照的加密存取。

纯函数，不起线程：谁在什么时候调（启动预读、写库线程、定期清理）是运行时的事。这里只管三件事：

- **快照**（``Snapshot``）：一个会话要存的全部——历史、摘要、备忘、「压过还没说」；用 ``core/secretbox`` 加密，
  ``aad`` 带上 ``bot_id`` / ``chat_id`` / ``open_id``，把密文挪到别的行就解不开。
- **操作**（``Save`` / ``Drop``）：``SessionStore`` 在锁里发出来的「存这个会话」「删这个会话」，交给写库线程按顺序落库。
- **落库**（``write`` / ``delete`` / ``load_all`` / ``sweep``）：各自一条语句或一个短事务，不长占写锁；
  ``conn`` 用 ``isolation_level=None``（自动提交）的 ``sqlite3.Connection``。

**不露原文**（U6）：问题、回答、摘要、备忘所在的字段不进 ``repr``；解不开、形状不对只抛固定文字的 ``ValueError``，
日志只写机器人 id、异常类型名与数量。
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from canon.core import secretbox
from canon.larkbot.sessions import MAX_SESSIONS, Key, Memo

log = logging.getLogger(__name__)

_BAD_SHAPE = "会话快照的形状不对"
_ROLES = ("user", "assistant")


@dataclass(frozen=True, slots=True)
class Snapshot:
    """一个会话的全部内容。文字都是原文，不进 ``repr``（U6）。"""

    history: tuple[dict[str, Any], ...] = field(repr=False)
    summary: str = field(repr=False)
    memos: tuple[Memo, ...] = field(repr=False)
    compacted: bool


@dataclass(frozen=True, slots=True)
class Save:
    """存一个会话。``epoch`` 是写这一份时机器人的上下文代，``version`` 每存一次加一。"""

    key: Key
    snapshot: Snapshot
    used_at: float
    epoch: int
    version: int


@dataclass(frozen=True, slots=True)
class Drop:
    """删一个会话。"""

    key: Key


@dataclass(frozen=True, slots=True)
class Stored:
    """读回来的一个会话。"""

    key: Key
    snapshot: Snapshot
    used_at: float
    epoch: int
    version: int


def aad(key: Key) -> str:
    bot_id, chat_id, open_id = key
    return f"bot_session:{bot_id}:{chat_id}:{open_id}"


# ── 加解密 ──


def seal(master: bytes, key: Key, snapshot: Snapshot) -> str:
    """快照 → JSON（``ensure_ascii=False``）→ 密文。"""
    data = {
        "history": list(snapshot.history),
        "summary": snapshot.summary,
        "memos": [
            {"question": m.question, "docs": list(m.docs), "dirs": list(m.dirs), "card_message_id": m.card_message_id}
            for m in snapshot.memos
        ],
        "compacted": snapshot.compacted,
    }
    return secretbox.seal(master, json.dumps(data, ensure_ascii=False), aad=aad(key))


def unseal(master: bytes, key: Key, payload: str) -> Snapshot:
    """解不开、不是 JSON、形状不对都抛 ``ValueError``（解不开是它的子类 ``SecretBoxError``）；异常文字是固定的。"""
    text = secretbox.open_(master, payload, aad=aad(key))
    try:
        return _snapshot(json.loads(text))
    except ValueError:  # 含 json.JSONDecodeError；不带异常链：上游的异常文字里可能有片段
        raise ValueError(_BAD_SHAPE) from None


def _is_texts(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _entry(raw: Any) -> dict[str, Any]:
    """历史里的一条：user / assistant 要有文本，工具指针要有工具名与参数；只留这几个键。"""
    if isinstance(raw, dict):
        role = raw.get("role")
        if role in _ROLES and isinstance(raw.get("content"), str):
            return {"role": role, "content": raw["content"]}
        if role == "tool" and isinstance(raw.get("tool"), str) and isinstance(raw.get("args"), dict):
            return {"role": "tool", "tool": raw["tool"], "args": raw["args"]}
    raise ValueError(_BAD_SHAPE)


def _memo(raw: Any) -> Memo:
    if (
        isinstance(raw, dict)
        and isinstance(raw.get("question"), str)
        and _is_texts(raw.get("docs"))
        and _is_texts(raw.get("dirs"))
        and isinstance(raw.get("card_message_id"), str)
    ):
        return Memo(raw["question"], tuple(raw["docs"]), tuple(raw["dirs"]), raw["card_message_id"])
    raise ValueError(_BAD_SHAPE)


def _snapshot(data: Any) -> Snapshot:
    if not isinstance(data, dict):
        raise ValueError(_BAD_SHAPE)
    history, memos = data.get("history"), data.get("memos")
    if (
        not isinstance(history, list)
        or not isinstance(memos, list)
        or not isinstance(data.get("summary"), str)
        or not isinstance(data.get("compacted"), bool)
    ):
        raise ValueError(_BAD_SHAPE)
    return Snapshot(tuple(_entry(item) for item in history), data["summary"], tuple(_memo(item) for item in memos), data["compacted"])


# ── 落库 ──

#: 只在「机器人勾了存库、且上下文代对得上」时写（同一条语句里核）；已有行时只让新版本盖旧版本
_UPSERT = """
INSERT INTO bot_session (bot_id, chat_id, open_id, epoch, payload, used_at, version)
SELECT ?, ?, ?, ?, ?, ?, ? FROM bot WHERE id = ? AND keep_context = 1 AND context_epoch = ?
ON CONFLICT (bot_id, chat_id, open_id) DO UPDATE SET
    epoch = excluded.epoch, payload = excluded.payload, used_at = excluded.used_at, version = excluded.version
WHERE excluded.version > bot_session.version
"""

#: 还「活着」的行：机器人在、勾着存库、代对得上、没闲置过期；其余都该删
_DELETE_DEAD = """
DELETE FROM bot_session WHERE NOT EXISTS (
    SELECT 1 FROM bot WHERE bot.id = bot_session.bot_id AND bot.keep_context = 1
        AND bot.context_epoch = bot_session.epoch AND bot_session.used_at + bot.idle_minutes * 60 >= ?
)
"""

_DELETE_ONE = "DELETE FROM bot_session WHERE bot_id = ? AND chat_id = ? AND open_id = ?"


@contextmanager
def _transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """调用方没开事务就自己开一个短的（``BEGIN IMMEDIATE``）：出了异常回滚、没出就提交；调用方已经开了的不嵌套。"""
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if own:
            conn.rollback()
        raise
    if own:
        conn.commit()


def write(conn: sqlite3.Connection, master: bytes, op: Save) -> bool:
    """存一个会话；真写了（插入或覆盖）回 ``True``。

    机器人没勾存库、上下文代对不上（改过角色、取消过存库）、机器人已经不在了、库里已有同样新或更新的版本，
    都不写、回 ``False``。一条语句，自己是一个事务。"""
    bot_id, chat_id, open_id = op.key
    payload = seal(master, op.key, op.snapshot)
    cursor = conn.execute(
        _UPSERT, (bot_id, chat_id, open_id, op.epoch, payload, op.used_at, op.version, bot_id, op.epoch)
    )
    return cursor.rowcount == 1


def delete(conn: sqlite3.Connection, key: Key) -> None:
    conn.execute(_DELETE_ONE, key)


def sweep(conn: sqlite3.Connection, *, now: float) -> int:
    """删掉「机器人没勾存库」「代对不上」「``used_at + idle_minutes × 60 < now``」的行（各机器人用各自的闲置时长），回删了几行。"""
    return conn.execute(_DELETE_DEAD, (now,)).rowcount


def load_all(conn: sqlite3.Connection, master: bytes | None, *, now: float, limit: int = MAX_SESSIONS) -> list[Stored]:
    """启动预读：回还能用的会话，最近用过的在前，最多 ``limit`` 个。

    没有主密钥 → 读不了也不动库，回 ``[]``。否则先按 ``sweep`` 的规矩删掉不该留的，再按 ``used_at`` 从新到旧读：
    解不开的、超过 ``limit`` 的（排在后面、更旧的）也删。坏行不占 ``limit`` 的名额。"""
    if master is None:
        return []
    sweep(conn, now=now)
    kept: list[Stored] = []
    doomed: list[Key] = []
    failures: Counter[str] = Counter()
    for bot_id, chat_id, open_id, epoch, payload, used_at, version in conn.execute(
        "SELECT bot_id, chat_id, open_id, epoch, payload, used_at, version FROM bot_session ORDER BY used_at DESC"
    ).fetchall():
        key: Key = (int(bot_id), str(chat_id), str(open_id))
        if len(kept) >= limit:
            doomed.append(key)
            continue
        try:
            snapshot = unseal(master, key, payload)
        except ValueError as exc:
            failures[type(exc).__name__] += 1
            doomed.append(key)
            continue
        kept.append(Stored(key, snapshot, float(used_at), int(epoch), int(version)))
    if doomed:
        with _transaction(conn):
            conn.executemany(_DELETE_ONE, doomed)
    for name, count in failures.items():
        log.warning("预读时有 %d 份会话快照读不出来（%s），已删掉", count, name)
    return kept
