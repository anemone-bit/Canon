"""每日摘要（G3）：按时钟、不按事件；``clock_jobs`` 是 worker 每分钟跑的那件活。

**摘要**：按北京时间，周一到周五、当前时刻落在 ``[notify_digest_at, notify_digest_at + DIGEST_WINDOW_MINUTES)`` 才发——
worker 当时没在跑、一小时内起来还补，再晚这天就不发了。``dedup_key = digest:<YYYY-MM-DD>``：同一天只一条，重启也是
（去重在队列表里，不靠内存）。六个数全是 0 不发也不入队；没配通知机器人不入队。数字是**全库口径**，只有数，不带任何文档名。

**清理**（``purge_if_due``）：``outbox.purge`` 是一条 DELETE，每分钟都跑就是每分钟抢一次写锁；改成每 ``PURGE_EVERY``
最多一次，上次清理的时刻记在 ``meta`` 的 ``notify_purged_at``，没到点不碰库。

时间一律按北京时间：``now`` 是 ``datetime``（None = 此刻），naive 的当 CST 的挂钟时间，带别的时区的先换成 CST。
"""

from __future__ import annotations

import datetime
import logging
import sqlite3
from typing import Any

from canon.core.audit import CST, now_iso
from canon.core.db import get_meta, set_meta
from canon.notify import alerts, enabled, outbox

#: 摘要的发送窗口：到点之后这么多分钟之内都还补发
DIGEST_WINDOW_MINUTES = 60
#: 摘要里「认领 N 小时内到期」的窗口（小时）
CLAIM_WINDOW_HOURS = 24
#: 清理旧通知行至多多久一次
PURGE_EVERY = datetime.timedelta(hours=1)
META_PURGED_AT = "notify_purged_at"

log = logging.getLogger("canon.notify")


# ── 六个数 ───────────────────────────────────────────────────────


def digest_numbers(conn: sqlite3.Connection, *, now: datetime.datetime | None = None) -> dict[str, int]:
    """摘要要的六个数（全库口径，不看是谁在看）。

    - ``pending``：待审贡献 + 待审提案；``oldest_days``：其中最老那条等了几天（向下取整，不会是负数）；
    - ``todo``：待修复总数；``unclaimed``：其中没人认领（或认领已过期、worker 还没来得及释放）的；
    - ``expiring``：认领在未来 24 小时内到期的（区间 ``(now, now + 24h]``）；
    - ``unpushed``：已通过、等着推送的提案（``approved_pending_push``）。
    """
    base = outbox.now_cst(now)
    stamp = now_iso(base)
    soon = now_iso(base + datetime.timedelta(hours=CLAIM_WINDOW_HOURS))
    c_pending, c_oldest = conn.execute(
        "SELECT count(*), min(created_at) FROM contribution WHERE status = 'pending'"
    ).fetchone()
    p_pending, p_oldest = conn.execute(
        "SELECT count(*), min(created_at) FROM proposal WHERE status = 'pending'"
    ).fetchone()
    todo, unclaimed, expiring = conn.execute(
        "SELECT count(*), "
        "coalesce(sum(coalesce(claimed_by, '') = '' OR (claim_expires_at IS NOT NULL AND claim_expires_at < ?)), 0), "
        "coalesce(sum(coalesce(claimed_by, '') <> '' AND claim_expires_at > ? AND claim_expires_at <= ?), 0) "
        "FROM contribution WHERE status = 'todo'",
        (stamp, stamp, soon),
    ).fetchone()
    unpushed = conn.execute("SELECT count(*) FROM proposal WHERE status = 'approved_pending_push'").fetchone()[0]
    return {
        "pending": c_pending + p_pending,
        "oldest_days": _oldest_days(base, c_oldest, p_oldest),
        "todo": todo,
        "unclaimed": unclaimed,
        "expiring": expiring,
        "unpushed": unpushed,
    }


def _oldest_days(base: datetime.datetime, *stamps: str | None) -> int:
    """最老那条等了几天（向下取整）。没有、或时间戳读不懂都算 0；时钟比时间戳还早也是 0。"""
    waited = []
    for stamp in stamps:
        if not stamp:
            continue
        try:
            when = datetime.datetime.fromisoformat(stamp)
        except ValueError:
            continue
        waited.append(base - (when.replace(tzinfo=CST) if when.tzinfo is None else when))
    return max(0, int(max(waited).total_seconds() // 86400)) if waited else 0


# ── 摘要 ─────────────────────────────────────────────────────────


def _hhmm(text: str | None) -> tuple[int, int] | None:
    """``"09:30"`` → ``(9, 30)``；空串（关闭）与不合规的都是 None。"""
    try:
        hour, minute = (int(part) for part in (text or "").split(":"))
    except ValueError:
        return None
    return (hour, minute) if 0 <= hour <= 23 and 0 <= minute <= 59 else None


def maybe_enqueue_digest(
    conn: sqlite3.Connection, settings: Any, *, now: datetime.datetime | None = None
) -> bool:
    """窗口内、工作日、今天还没发过、有东西可说 → 入队一条摘要，返回 True；其余 False。"""
    if not enabled(settings)[0] or not settings.lark.has_group:
        return False
    at = _hhmm(getattr(settings, "notify_digest_at", ""))
    if at is None:  # 空 = 关闭
        return False
    local = outbox.now_cst(now)
    if local.weekday() >= 5:  # 周六、周日
        return False
    start = local.replace(hour=at[0], minute=at[1], second=0, microsecond=0)
    if not start <= local < start + datetime.timedelta(minutes=DIGEST_WINDOW_MINUTES):
        return False
    day = local.date().isoformat()
    key = f"digest:{day}"
    # 窗口里每分钟都会走到这里：今天发过了就别再算六个数、也别再抢写锁
    if conn.execute("SELECT 1 FROM notification WHERE dedup_key = ?", (key,)).fetchone():
        return False
    numbers = digest_numbers(conn, now=local)
    if not any(numbers.values()):  # 全是 0：不发也不入队
        return False
    nid = outbox.enqueue(
        conn,
        channel="group",
        kind="digest",
        subject_kind="digest",
        subject_id=int(local.strftime("%Y%m%d")),
        payload={"date": day, **numbers},
        dedup_key=key,
        now=local,
    )
    return nid is not None


# ── 清理 ─────────────────────────────────────────────────────────


def purge_if_due(conn: sqlite3.Connection, *, now: datetime.datetime | None = None) -> int:
    """距上次清理满 ``PURGE_EVERY`` 才清（没清过也算到点）；没到点只读一个 meta，不写库。返回删掉的行数。

    先清、后记时刻：清理没成功（抛出）就不记，下一分钟再来。时刻比现在还晚（时钟被拨回过）当作到点，不会永远不清。
    """
    base = outbox.now_cst(now)
    try:
        last = datetime.datetime.fromisoformat(get_meta(conn, META_PURGED_AT) or "")
    except ValueError:
        last = None
    if last is not None:
        last = last.replace(tzinfo=CST) if last.tzinfo is None else last
        if datetime.timedelta(0) <= base - last < PURGE_EVERY:
            return 0
    purged = outbox.purge(conn, now=base)
    set_meta(conn, META_PURGED_AT, now_iso(base))
    return purged


# ── worker 每分钟跑的那件活 ──────────────────────────────────────


def clock_jobs(conn: sqlite3.Connection, settings: Any, *, now: datetime.datetime | None = None) -> dict[str, Any]:
    """依次做：摘要、告警、清理旧行。**各自隔离**——哪一件出错只记日志，不耽误后面的。

    返回 ``{"digest": 入队了摘要?, "alerts": 告警入队几条, "purged": 清掉几行}``；
    出错的那一项留默认值（False / 0）。通知没生效什么都不做。
    """
    out: dict[str, Any] = {"digest": False, "alerts": 0, "purged": 0}
    if not enabled(settings)[0]:
        return out
    jobs = (
        ("digest", lambda: maybe_enqueue_digest(conn, settings, now=now)),
        ("alerts", lambda: alerts.check(conn, settings, now=now)),
        ("purged", lambda: purge_if_due(conn, now=now)),
    )
    for name, job in jobs:
        try:
            out[name] = job()
        except Exception:  # noqa: BLE001 —— 一件出错不拖累后面几件
            log.exception("通知定时：%s 出错，其余照常", name)
            if conn.in_transaction:  # 写到一半崩了：别把事务留在 worker 的连接上
                conn.rollback()
    return out
