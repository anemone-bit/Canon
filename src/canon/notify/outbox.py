"""待发队列：``notification`` 表的读写、退避、清理。

每行是「某件事要发进通知群的一条消息」。``dedup_key`` 唯一：同一件事只有一行，重复收集不会重复发。
投递失败退避重试（``BACKOFF``），第 ``MAX_ATTEMPTS`` 次还不行标 ``failed``，不再自动重试——
要重发用 ``retry``（命令行 ``canon notify retry``）。

时间一律按北京时间（``canon.core.audit.CST``）。``now`` 参数是 ``datetime``（None = 此刻），
naive 的当 CST 的挂钟时间——与 ``writeback.contributions`` 同一口径，测试可以注入。
"""

from __future__ import annotations

import datetime
import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from canon.core.audit import CST, now_iso

#: 第 1…4 次失败之后各自等多久再试（秒）
BACKOFF: tuple[int, ...] = (60, 300, 1800, 7200)
#: 第 5 次失败就标 failed
MAX_ATTEMPTS = 5
#: sent / skipped 留多少天
KEEP_DAYS = 30
#: failed 留多少天（留得久一点，管理员要看得到最近为什么发不出去）
KEEP_FAILED_DAYS = 90
#: 发送前占的租约有多长（秒），见 ``lease``
LEASE_SECONDS = 60
#: ``error`` 列最多存多少字：上游错误体可能很长，队列里只留够排查的几句（唯一的一处截断，调用方不必再自己截）
ERROR_MAX = 300


@dataclass(frozen=True, slots=True)
class Notification:
    id: int
    created_at: str
    channel: str
    recipient: str
    kind: str
    subject_kind: str
    subject_id: int
    payload: dict[str, Any]
    dedup_key: str
    status: str
    attempts: int
    next_try_at: str | None
    sent_at: str | None
    error: str | None


def now_cst(now: datetime.datetime | None) -> datetime.datetime:
    """``now`` 换成北京时间的 ``datetime``（None = 此刻；naive 的当 CST 的挂钟时间）。通知各模块共用这一份。"""
    if now is None:
        return datetime.datetime.now(CST)
    if now.tzinfo is None:
        return now.replace(tzinfo=CST)
    return now.astimezone(CST)


def _stamp(now: datetime.datetime | None) -> str:
    return now_iso(now_cst(now))


def _clip(text: str | None) -> str | None:
    if text is None:
        return None
    return text if len(text) <= ERROR_MAX else text[: ERROR_MAX - 1] + "…"


def _payload(raw: str | None) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _row(r: sqlite3.Row) -> Notification:
    return Notification(
        id=r["id"],
        created_at=r["created_at"],
        channel=r["channel"],
        recipient=r["recipient"],
        kind=r["kind"],
        subject_kind=r["subject_kind"],
        subject_id=r["subject_id"],
        payload=_payload(r["payload"]),
        dedup_key=r["dedup_key"],
        status=r["status"],
        attempts=r["attempts"],
        next_try_at=r["next_try_at"],
        sent_at=r["sent_at"],
        error=r["error"],
    )


def enqueue(
    conn: sqlite3.Connection,
    *,
    channel: str,
    kind: str,
    subject_kind: str,
    subject_id: int,
    payload: dict[str, Any],
    dedup_key: str,
    recipient: str = "",
    skip: str | None = None,
    now: datetime.datetime | None = None,
) -> int | None:
    """入队。``dedup_key`` 已经有了就什么也不做、返回 None（幂等）。

    ``skip`` 非空：不用发了，直接以 ``skipped`` 入表、``error`` 记原因——留一行是为了排查时看得到
    「这件事收集到过、为什么没发」。

    只放过 ``dedup_key`` 的唯一冲突（``ON CONFLICT … DO NOTHING``），不用 ``INSERT OR IGNORE``：
    后者连 CHECK / NOT NULL 违例也一并吞掉（通道名写错会悄悄丢消息），这里要让它响。
    """
    stamp = _stamp(now)
    cur = conn.execute(
        "INSERT INTO notification (created_at, channel, recipient, kind, subject_kind, subject_id, "
        "payload, dedup_key, status, next_try_at, error) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT (dedup_key) DO NOTHING",
        (
            stamp,
            channel,
            recipient,
            kind,
            subject_kind,
            int(subject_id),
            json.dumps(payload, ensure_ascii=False, default=str),
            dedup_key,
            "skipped" if skip else "pending",
            None if skip else stamp,  # 新行立刻可发
            _clip(skip) if skip else None,
        ),
    )
    return int(cur.lastrowid) if cur.rowcount == 1 else None


def due(
    conn: sqlite3.Connection, *, now: datetime.datetime | None = None, limit: int = 50
) -> list[Notification]:
    """到点该发的：``pending`` 且 ``next_try_at <= now``，按 id（先进先出）。"""
    rows = conn.execute(
        "SELECT * FROM notification WHERE status = 'pending' AND next_try_at <= ? ORDER BY id LIMIT ?",
        (_stamp(now), int(limit)),
    ).fetchall()
    return [_row(r) for r in rows]


def get(conn: sqlite3.Connection, notification_id: int) -> Notification | None:
    row = conn.execute("SELECT * FROM notification WHERE id = ?", (int(notification_id),)).fetchone()
    return None if row is None else _row(row)


def lease(
    conn: sqlite3.Connection,
    notification_ids: Sequence[int],
    *,
    now: datetime.datetime | None = None,
    seconds: int = LEASE_SECONDS,
) -> None:
    """发送前先占一个短租约：把这些 ``pending`` 行的 ``next_try_at`` 推到 ``now + seconds``。

    投递「先发后标」：发成功之后记 ``sent`` 那一步若写失败（库被锁、进程被杀），行仍是 ``pending`` 且早已到点，
    下一个 tick 就会再发一遍。有了租约，最坏是 ``seconds`` 秒后重发一次，而不是每个 tick 一次。
    发送失败走 ``mark_error``（重设 ``next_try_at``）、成功走 ``mark_sent``（清空），都会取代这个租约。
    一条 UPDATE，自动提交；写失败就抛 ``sqlite3.Error``——调用方据此**不发**。
    """
    ids = [int(i) for i in notification_ids]
    if not ids:
        return
    marks = ",".join("?" * len(ids))
    conn.execute(
        f"UPDATE notification SET next_try_at = ? WHERE status = 'pending' AND id IN ({marks})",  # noqa: S608 —— 只拼占位符
        (now_iso(now_cst(now) + datetime.timedelta(seconds=seconds)), *ids),
    )


def mark_sent(conn: sqlite3.Connection, notification_id: int, *, now: datetime.datetime | None = None) -> None:
    """发出去了。清掉之前失败留下的 ``error``——它说的是已经过去的事。"""
    conn.execute(
        "UPDATE notification SET status = 'sent', sent_at = ?, next_try_at = NULL, error = NULL WHERE id = ?",
        (_stamp(now), int(notification_id)),
    )


def mark_skipped(conn: sqlite3.Connection, notification_id: int, reason: str) -> None:
    """不用发了（发之前复核，状态已变）。``reason`` 记进 ``error``。"""
    conn.execute(
        "UPDATE notification SET status = 'skipped', error = ?, next_try_at = NULL WHERE id = ?",
        (_clip(reason), int(notification_id)),
    )


def mark_error(
    conn: sqlite3.Connection, notification_id: int, error: str, *, now: datetime.datetime | None = None
) -> str:
    """这一次没发成：``attempts += 1``。到 ``MAX_ATTEMPTS`` 次标 ``failed``，否则留 ``pending`` 并把
    ``next_try_at`` 推到 ``now + BACKOFF[attempts - 1]``。返回新状态。

    ``error`` 是调用方整理好的一句话——**不许带 webhook 地址与密钥**（密钥只在服务端，
    这一列会出现在写回总览与命令行里）。
    """
    row = conn.execute("SELECT attempts FROM notification WHERE id = ?", (int(notification_id),)).fetchone()
    if row is None:
        raise KeyError(notification_id)
    attempts = row["attempts"] + 1
    if attempts >= MAX_ATTEMPTS:
        status, next_try = "failed", None
    else:
        status = "pending"
        next_try = now_iso(now_cst(now) + datetime.timedelta(seconds=BACKOFF[attempts - 1]))
    conn.execute(
        "UPDATE notification SET attempts = ?, status = ?, next_try_at = ?, error = ? WHERE id = ?",
        (attempts, status, next_try, _clip(error), int(notification_id)),
    )
    return status


def retry(conn: sqlite3.Connection, notification_id: int, *, now: datetime.datetime | None = None) -> bool:
    """``failed`` / ``skipped`` 重新排队：回到 ``pending``、``attempts`` 清零、立刻可发。

    不存在、或本来就不是这两种状态（``pending`` 不用重试，``sent`` 不能重发）返回 False。
    """
    cur = conn.execute(
        "UPDATE notification SET status = 'pending', attempts = 0, next_try_at = ?, error = NULL "
        "WHERE id = ? AND status IN ('failed', 'skipped')",
        (_stamp(now), int(notification_id)),
    )
    return cur.rowcount == 1


def list_rows(conn: sqlite3.Connection, *, status: str | None = None, limit: int = 50) -> list[Notification]:
    """新的在前。``status`` 给了就只看这一种。"""
    if status is None:
        rows = conn.execute("SELECT * FROM notification ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM notification WHERE status = ? ORDER BY id DESC LIMIT ?", (status, int(limit))
        ).fetchall()
    return [_row(r) for r in rows]


def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """写回总览要的几个数。**只读**——GET 端点调它，不许写库。

    ``last_error``：最近（id 最大）一条**投递失败过**的行的原因——``failed``，或者还在退避重试的
    ``pending``；``skipped`` 的原因（通知机器人没配、状态已变、私信已停用）不是故障，不算。
    """
    count = {
        r["status"]: r["n"]
        for r in conn.execute("SELECT status, count(*) AS n FROM notification GROUP BY status")
    }
    last_sent = conn.execute("SELECT max(sent_at) FROM notification WHERE status = 'sent'").fetchone()[0]
    last_error = conn.execute(
        "SELECT error FROM notification WHERE status IN ('pending', 'failed') AND error IS NOT NULL "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return {
        "pending": count.get("pending", 0),
        "failed": count.get("failed", 0),
        "last_sent_at": last_sent,
        "last_error": None if last_error is None else last_error["error"],
    }


def purge(conn: sqlite3.Connection, *, now: datetime.datetime | None = None) -> int:
    """清理：``sent`` / ``skipped`` 留 ``KEEP_DAYS`` 天，``failed`` 留 ``KEEP_FAILED_DAYS`` 天，
    ``pending`` 永不删。按 ``created_at`` 算（对所有状态同一个口径；一件事从产生到发出去至多几小时）。
    返回删掉的行数。
    """
    base = now_cst(now)
    cur = conn.execute(
        "DELETE FROM notification WHERE "
        "(status IN ('sent', 'skipped') AND created_at < ?) OR (status = 'failed' AND created_at < ?)",
        (
            now_iso(base - datetime.timedelta(days=KEEP_DAYS)),
            now_iso(base - datetime.timedelta(days=KEEP_FAILED_DAYS)),
        ),
    )
    return cur.rowcount
