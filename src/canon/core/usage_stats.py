"""使用统计：进程内计数 + 后台线程合并落盘。

``usage.record`` 每打一行使用日志，就顺手往这里记一笔（日期、用户、渠道、做了什么、结果、耗时），
读文档、MCP 与 REST 的 ``get_doc`` 再记一笔「哪篇被读了」——同一个人、同一篇、同一渠道 10 分钟内只算一次
（``note_doc`` 的进程内去重，用户名只活在内存里）。两张按天聚合的表，**只存聚合**：
不存搜索词、不存问题、不存 IP，文档表没有 user 列。

**请求线程里只做一件事：在一把锁下往内存字典里加一，永不抛、永不碰库。**读请求不许拿写锁
（``tests/test_read_path_no_write.py``）——统计要是在请求路径上写库，重建索引占着写锁时读页面又要卡。
写库只发生在 ``flush``：后台线程每 10 秒把缓冲合并成一个事务写进去；撞上写锁就把这批并回缓冲，下一轮再来。

``FLUSHERS`` 给别的统计复用同一条落盘线程（比如「知识缺口」）：每个是 ``f(conn) -> 写了几行``，
``flush_all`` 逐个调、各自隔离——一个坏了不影响别的，也不影响本模块自己的两张表。

被杀掉最多丢一个周期的计数（这是统计，不是审计）；``canon serve`` 收到 SIGTERM（``docker stop`` / 停 pod）
时 uvicorn 先优雅停掉服务，再由 ``cli.cmd_serve`` 停线程、补落一次（见那里对信号的处理）；SIGKILL 与崩溃不落。
"""

from __future__ import annotations

import datetime
import logging
import math
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from canon.core.audit import CST
from canon.core.db import connect, ensure_schema, init_schema

FLUSH_SECONDS = 10.0
#: 用户不明（匿名、未认证）记在这个名字下；人员表只从 user 表来，永远不会列出它
ANONYMOUS = "?"
#: user / what 最多存这么多字（与使用日志的值截断同量级，防止乱写的名字撑大聚合表）
NAME_CAP = 80
#: 一次调用的耗时最多按一天算（毫秒）。乱写的巨大耗时不夹的话会算出装不进 SQLite INTEGER 的数，
#: 这批计数之后每轮落盘都 OverflowError、永远落不了盘。
MAX_MS = 86_400_000
#: 落盘线程的连接只等 1 秒写锁：等不到就留着下一轮，不在线程里干耗
BUSY_TIMEOUT_MS = 1000
THREAD_NAME = "canon-usage-stats"
#: 热门文档的去重窗口：同一个（人、文档、渠道）在这么多秒内只算一次阅读。读一篇文档往往要拿大纲、再按小节取好几次
#: （甚至根本没有不带参数的那次），按调用数计会把认真读的文档撑大。窗口从上一次**计数**的时刻起算。
DOC_DEDUPE_SECONDS = 600
#: 去重集合的上限，满了丢最旧的（另外，过了窗口的条目随时从头部淘汰，见 ``_expire_doc_seen``）
DOC_DEDUPE_MAX = 5000

log = logging.getLogger("canon.usage_stats")

#: 额外的落盘函数（别的统计复用落盘线程）：``f(conn) -> 写了几行``。``flush_all`` 逐个调，各自隔离。
FLUSHERS: list[Callable[[sqlite3.Connection], int]] = []

# 缓冲。键 → [次数, 耗时毫秒合计]。只在 _lock 下读写。
_lock = threading.Lock()
_usage: dict[tuple[str, str, str, str, str], list[int]] = {}
_docs: dict[tuple[str, str, str], int] = {}
# 去重：(人, 文档, 渠道) → 上次**计数**的时刻（``_clock``），按计数的先后排，最旧的在最前。只在 _lock 下读写，
# 只活在进程内存里：不落盘、不是缓冲的一部分（``usage_doc_daily`` 没有 user 列）。
_doc_seen: OrderedDict[tuple[str, str, str], float] = OrderedDict()
#: 去重用的时钟（单调时钟，不怕改系统时间）；测试替换它来拨时间
_clock = time.monotonic

def _today() -> str:
    return datetime.datetime.now(CST).date().isoformat()


def _name(value: Any, default: str) -> str:
    """空白折成一个空格、截到 NAME_CAP；空 → ``default``。"""
    text = "" if value is None else " ".join(str(value).split())
    return text[:NAME_CAP] or default


def _millis(seconds: Any) -> int:
    """耗时秒 → 毫秒，夹到 ``[0, MAX_MS]``。拿不到（None、乱写、nan / inf、负数）就当 0：调用照样计一次。"""
    if seconds is None:
        return 0
    try:
        value = float(seconds)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(value):
        return 0
    return max(0, min(MAX_MS, round(min(value, MAX_MS / 1000) * 1000)))


def note(
    *,
    user: Any,
    channel: str,
    what: Any,
    status: str,
    seconds: float | None = None,
    day: str | None = None,
) -> None:
    """记一次调用。只改内存，永不抛、永不碰库。``day`` 缺省取北京时间的今天。"""
    try:
        key = (
            day or _today(),
            _name(user, ANONYMOUS),
            _name(channel, "-"),
            _name(what, "-"),
            _name(status, "-"),
        )
        ms = _millis(seconds)
        with _lock:
            slot = _usage.get(key)
            if slot is None:
                _usage[key] = [1, ms]
            else:
                slot[0] += 1
                slot[1] += ms
    except Exception:  # noqa: BLE001 —— 统计出问题不能拖垮请求
        pass


def _expire_doc_seen(now: float) -> None:
    """（在 ``_lock`` 下调）把去重集合里过了 ``DOC_DEDUPE_SECONDS`` 的条目从头部丢掉。

    集合按计数的先后排，从头丢到第一个没过期的为止，摊下来每次 O(1)。过期的条目没有去重价值，
    却带着用户名留在进程内存里，要能淡出。
    """
    while _doc_seen:
        oldest = next(iter(_doc_seen.values()))
        if now - oldest < DOC_DEDUPE_SECONDS:
            break
        _doc_seen.popitem(last=False)


def _admit_read(who: str, basename: str, channel: str) -> bool:
    """（在 ``_lock`` 下调）这个人这篇这个渠道 10 分钟内算过 → False；否则登记并放行。"""
    now = _clock()
    _expire_doc_seen(now)
    key = (who, basename, channel)
    if key in _doc_seen:  # 没过期的才留得下来（上面刚淘汰过），所以命中就是窗口内
        return False
    _doc_seen[key] = now
    while len(_doc_seen) > DOC_DEDUPE_MAX:
        _doc_seen.popitem(last=False)
    return True


def note_doc(basename: str, channel: str, *, day: str | None = None, user: Any = None) -> None:
    """记一次「这篇被读了」。只改内存，永不抛、永不碰库。没有 basename 就不记。

    给了 ``user`` 就按（人、文档、渠道）去重：``DOC_DEDUPE_SECONDS`` 内重复读同一篇只算第一次（先拿大纲、再按小节取、
    再取原文是同一次阅读）。没给 ``user``、或是 ``?``（不知道是谁）就无从去重，每次都计。用户名只用来在内存里去重，
    **不进**文档表。
    """
    try:
        name = "" if basename is None else str(basename).strip()
        if not name:
            return
        chan = _name(channel, "-")
        who = None if user is None else _name(user, ANONYMOUS)
        key = (day or _today(), name, chan)
        with _lock:
            if who not in (None, ANONYMOUS) and not _admit_read(who, name, chan):
                return
            _docs[key] = _docs.get(key, 0) + 1
    except Exception:  # noqa: BLE001
        pass


def pending() -> tuple[int, int]:
    """缓冲里有几个 usage 键、几个 doc 键（测试与排查用）。"""
    with _lock:
        return len(_usage), len(_docs)


def reset() -> None:
    """清空缓冲（测试用）。"""
    with _lock:
        _usage.clear()
        _docs.clear()
        _doc_seen.clear()


def _put_back(usage_snap: dict, doc_snap: dict) -> None:
    """落盘失败：把这批**加回**缓冲。落盘期间新来的计数已经在缓冲里了，只能累加，不能覆盖。"""
    with _lock:
        for key, (n, ms) in usage_snap.items():
            slot = _usage.get(key)
            if slot is None:
                _usage[key] = [n, ms]
            else:
                slot[0] += n
                slot[1] += ms
        for key, n in doc_snap.items():
            _docs[key] = _docs.get(key, 0) + n


_UPSERT_USAGE = (
    "INSERT INTO usage_daily (day, user, channel, what, status, n, ms_sum) VALUES (?,?,?,?,?,?,?) "
    "ON CONFLICT (day, user, channel, what, status) "
    "DO UPDATE SET n = n + excluded.n, ms_sum = ms_sum + excluded.ms_sum"
)
_UPSERT_DOC = (
    "INSERT INTO usage_doc_daily (day, basename, channel, n) VALUES (?,?,?,?) "
    "ON CONFLICT (day, basename, channel) DO UPDATE SET n = n + excluded.n"
)


def flush(conn: sqlite3.Connection) -> int:
    """把缓冲合并写库，返回写了几个键（usage 与 doc 加起来）。

    锁内把两个字典整体换成空的，拿着快照在**一个**事务里 upsert（累加，不覆盖）。空缓冲直接返回 0，
    不开事务。任何异常（含 ``database is locked``）：回滚、把这批并回缓冲、再抛——
    重试时不丢也不重复计。
    """
    global _usage, _docs
    with _lock:
        _expire_doc_seen(_clock())  # 流量停了也要让过期的去重条目淡出：落盘线程每 10 秒来一次
        usage_snap, doc_snap = _usage, _docs
        if not usage_snap and not doc_snap:
            return 0
        _usage, _docs = {}, {}
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany(
                _UPSERT_USAGE,
                [(*key, n, ms) for key, (n, ms) in usage_snap.items()],
            )
            conn.executemany(_UPSERT_DOC, [(*key, n) for key, n in doc_snap.items()])
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    except BaseException:
        _put_back(usage_snap, doc_snap)
        raise
    return len(usage_snap) + len(doc_snap)


def _is_busy(exc: BaseException) -> bool:
    """锁 / busy（别的连接占着写锁，``database is locked``）：留着这批、下一轮再写就行，连接没坏。"""
    text = str(exc).lower()
    return isinstance(exc, sqlite3.OperationalError) and ("locked" in text or "busy" in text)


def _flush_round(conn: sqlite3.Connection) -> tuple[dict[str, int], list[Exception]]:
    """一轮落盘：先 ``flush``、再逐个调 ``FLUSHERS``，**不抛**——每一块各自 try / except 记日志，互不牵连。

    返回 ``(摘要, 这一轮各块抛出的异常)``。落盘线程要看的是后者：**任何一块**（本模块自己的、缺口的、以后别的）
    出了非锁错，都说明连接 / 库可能坏了，线程据此重开连接并补表；全是锁 / busy 就留着下一轮。
    """
    out = {"usage": 0, "extra": 0, "errors": 0}
    failures: list[Exception] = []
    try:
        out["usage"] = flush(conn)
    except Exception as exc:  # noqa: BLE001
        failures.append(exc)
        out["errors"] += 1
        log.warning("使用统计落盘失败，计数留着下一轮：%s: %s", type(exc).__name__, exc)
    for extra in list(FLUSHERS):
        name = getattr(extra, "__name__", extra)
        try:
            out["extra"] += int(extra(conn) or 0)
        except Exception as exc:  # noqa: BLE001
            failures.append(exc)
            out["errors"] += 1
            if _is_busy(exc):
                # 重建索引占着写锁的那几分钟里每 10 秒撞一次：一行 warning 就够，不刷整段 traceback
                log.warning("额外的统计落盘函数 %s 撞上写锁，这批留着下一轮：%s", name, exc)
            else:
                log.exception("额外的统计落盘函数 %s 出错，别的不受影响", name)
    return out, failures


def flush_all(conn: sqlite3.Connection) -> dict[str, int]:
    """``flush`` + 逐个调 ``FLUSHERS``，**不抛**：每一块各自 try / except 记日志，互不牵连。

    返回 ``{"usage": 本模块写了几个键, "extra": 额外落盘函数写了几行, "errors": 几块出了错}``。
    本模块自己那块出错（比如撞写锁）计入 errors、计数留在缓冲里下一轮再写。
    """
    return _flush_round(conn)[0]


def _open(settings: Any, *, repair: bool = False) -> sqlite3.Connection:
    """开落盘用的连接。``repair=True``（上一轮出了非锁错、连接已经丢掉）时跑一遍 ``init_schema`` 补表；
    平时只做 ``ensure_schema``（库已是当前版本就是一条只读查询）。"""
    conn = connect(settings.db_path)
    try:
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        (init_schema if repair else ensure_schema)(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def start_flush_thread(
    settings: Any, *, interval: float = FLUSH_SECONDS
) -> tuple[threading.Thread, threading.Event]:
    """起守护线程：每 ``interval`` 秒落一次盘（``flush``，再逐个调 ``FLUSHERS``）；收到停止信号后**再落一次**再退出。

    线程自己开连接（SQLite 连接不跨线程共享）。任何异常只记日志，线程不死（与备份线程、写回 worker 同口径）。
    任何一块（本模块自己的、缺口的……）落盘失败时分两种：**锁 / busy**——连接没坏，这批留在缓冲里下一轮再写；
    **别的错**（``no such table``：运行中被换成了没有统计表 / 缺口表的旧备份、``disk I/O error``、连接指着被换掉的
    文件……）——丢掉连接、下一轮重开，并跑一遍 ``init_schema`` 补表。两种情况计数都不丢、不重复（失败的一块会把整批
    并回缓冲）。
    """
    stop = threading.Event()

    def main() -> None:
        conn: sqlite3.Connection | None = None
        repair = False  # 上一轮出了非锁错：重开连接时要补表

        def drop() -> None:
            nonlocal conn
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
                conn = None

        while True:
            stopping = stop.wait(interval)  # True = 收到了停止信号：这是最后一轮
            try:
                if conn is None:
                    conn = _open(settings, repair=repair)
                    repair = False
                _, failures = _flush_round(conn)
                broken = [exc for exc in failures if not _is_busy(exc)]
                if broken:
                    log.warning(
                        "使用统计落盘出了非锁错误（%s），丢掉连接、下一轮重开并补表", type(broken[0]).__name__
                    )
                    repair = True
                    drop()
            except Exception:  # noqa: BLE001 —— 统计落盘失败不能拖垮服务，也不能让线程死掉
                log.exception("使用统计落盘线程这一轮出错，下一轮重来")
                drop()
            if stopping:
                break
        drop()

    thread = threading.Thread(target=main, name=THREAD_NAME, daemon=True)
    thread.start()
    return thread, stop


def flush_now(settings: Any) -> None:
    """开一条连接落一次盘，出错只记日志（``serve`` 退出时调）。"""
    try:
        conn = _open(settings)
        try:
            flush_all(conn)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        log.exception("退出时的使用统计落盘失败，这批计数丢了")
