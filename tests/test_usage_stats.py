"""使用统计：进程内计数、合并落盘、后台线程（core/usage_stats.py）。

读请求不许写库：``note`` / ``note_doc`` / ``usage.record`` 只改内存字典；库只在 ``flush`` 里写。
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

from canon.core import usage, usage_stats
from canon.core.config import Settings
from canon.core.db import SCHEMA_VERSION, connect, init_schema, set_meta

D1, D2 = "2026-11-11", "2026-11-12"


def _usage_rows(conn) -> dict[tuple, tuple[int, int]]:
    return {
        (r["day"], r["user"], r["channel"], r["what"], r["status"]): (r["n"], r["ms_sum"])
        for r in conn.execute("SELECT * FROM usage_daily")
    }


def _doc_rows(conn) -> dict[tuple, int]:
    return {
        (r["day"], r["basename"], r["channel"]): r["n"] for r in conn.execute("SELECT * FROM usage_doc_daily")
    }


def _impatient(db_path) -> sqlite3.Connection:
    """等锁只等 50 毫秒的连接：撞上写锁立刻抛 ``database is locked``，测试不用干等。"""
    c = sqlite3.connect(db_path, timeout=0.05, isolation_level=None)
    c.row_factory = sqlite3.Row
    return c


def _wait_for(predicate, *, seconds: float = 5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


# ── 计数 ────────────────────────────────────────────────────────


def test_note_accumulates_same_key_and_splits_days(conn):
    same = dict(user="amy", channel="mcp", what="search_kb", status="成功")
    usage_stats.note(**same, seconds=0.040, day=D1)
    usage_stats.note(**same, seconds=0.060, day=D1)
    usage_stats.note(**same, day=D2)  # 没有耗时：只计次数
    usage_stats.note(**{**same, "status": "被拒"}, day=D1)  # 结果不同 → 另一个键
    usage_stats.note_doc("crm-Customer", "mcp", day=D1)
    usage_stats.note_doc("crm-Customer", "mcp", day=D1)
    usage_stats.note_doc("crm-Customer", "网页", day=D1)

    assert usage_stats.pending() == (3, 2)
    assert usage_stats.flush(conn) == 5
    assert _usage_rows(conn) == {
        (D1, "amy", "mcp", "search_kb", "成功"): (2, 100),
        (D2, "amy", "mcp", "search_kb", "成功"): (1, 0),
        (D1, "amy", "mcp", "search_kb", "被拒"): (1, 0),
    }
    assert _doc_rows(conn) == {(D1, "crm-Customer", "mcp"): 2, (D1, "crm-Customer", "网页"): 1}


def test_note_defaults_the_day_to_today_in_beijing_time(conn):
    from canon.core.audit import CST
    import datetime

    before = datetime.datetime.now(CST).date().isoformat()
    usage_stats.note(user="amy", channel="mcp", what="x", status="成功")
    after = datetime.datetime.now(CST).date().isoformat()
    usage_stats.flush(conn)
    (day,) = {key[0] for key in _usage_rows(conn)}
    assert day in {before, after}


def test_note_normalizes_blank_names_and_caps_long_ones(conn):
    usage_stats.note(user="", channel="网页", what="", status="成功", day=D1)
    usage_stats.note(user=None, channel="网页", what=None, status="成功", day=D1)
    usage_stats.note(user="u" * 200, channel="网页", what="w" * 200, status="成功", day=D1)
    usage_stats.flush(conn)
    assert _usage_rows(conn) == {
        (D1, "?", "网页", "-", "成功"): (2, 0),
        (D1, "u" * 80, "网页", "w" * 80, "成功"): (1, 0),
    }


def test_note_never_raises_on_garbage(conn):
    usage_stats.note(user=None, channel="mcp", what=None, status="成功", seconds="abc", day=D1)
    usage_stats.note(user=object(), channel=None, what=3.5, status=None, seconds=float("nan"), day=D1)
    usage_stats.note(user="a", channel="mcp", what="x", status="成功", seconds=float("inf"), day=D1)
    usage_stats.note(user="a", channel="mcp", what="x", status="成功", seconds=-1, day=D1)
    usage_stats.note_doc(None, "mcp")
    usage_stats.note_doc("", "mcp")
    usage_stats.note_doc("crm-Customer", None)
    assert usage_stats.pending()[0] >= 3  # 坏输入也算一次调用，耗时当作 0
    usage_stats.flush(conn)
    rows = _usage_rows(conn)
    assert rows[(D1, "?", "mcp", "-", "成功")] == (1, 0)
    assert rows[(D1, "a", "mcp", "x", "成功")] == (2, 0)


@pytest.mark.parametrize("seconds", [1e300, 1e306, 1e308, 86400 * 365 * 100])
def test_note_clamps_an_absurd_duration_so_the_flush_still_lands(conn, seconds):
    """耗时夹到 [0, 一天]：``seconds=1e300`` 以前算出一个装不进 SQLite INTEGER 的毫秒数，
    之后每轮 flush 都 OverflowError、这批计数永远落不了盘。"""
    usage_stats.note(user="amy", channel="mcp", what="x", status="成功", seconds=seconds, day=D1)
    usage_stats.note(user="amy", channel="mcp", what="x", status="成功", seconds=0.5, day=D1)
    assert usage_stats.flush(conn) == 1  # 不抛
    assert _usage_rows(conn) == {(D1, "amy", "mcp", "x", "成功"): (2, 86_400_000 + 500)}
    assert usage_stats.pending() == (0, 0)


def test_millis_bounds_and_non_finite_values():
    assert usage_stats._millis(1e300) == usage_stats.MAX_MS == 86_400_000
    assert usage_stats._millis(86_400) == 86_400_000
    assert usage_stats._millis(0.0004) == 0
    assert usage_stats._millis(-5) == 0
    for bad in (float("nan"), float("inf"), float("-inf"), None, "abc"):
        assert usage_stats._millis(bad) == 0, bad


# ── 热门文档的去重：同一个人、同一篇、同一渠道，10 分钟内只算一次 ─────────────────


class _Clock:
    """替掉 ``usage_stats._clock``：测试自己拨时间。"""

    def __init__(self, monkeypatch, start: float = 1000.0):
        self.t = start
        monkeypatch.setattr(usage_stats, "_clock", lambda: self.t)

    def advance(self, seconds: float) -> None:
        self.t += seconds


def _read(user, basename="crm-Customer", channel="mcp"):
    """一次成功的读文档，走和请求线程一样的入口（``usage.record`` 带 ``doc=``）。"""
    usage.record(user=user, ip="-", channel=channel, what="get_doc", status=usage.OK, doc=basename)


def _doc_total() -> int:
    return sum(usage_stats._docs.values())


def test_one_person_reading_one_doc_repeatedly_counts_once(monkeypatch):
    _Clock(monkeypatch)
    for _ in range(5):
        _read("amy")
    assert _doc_total() == 1
    assert usage_stats.pending() == (1, 1), "工具调用本身（usage_daily 的键）照旧每次都计，这里只是文档表去重"
    (n,) = usage_stats._usage.values()
    assert n[0] == 5


def test_two_different_docs_count_twice(monkeypatch):
    _Clock(monkeypatch)
    _read("amy", "crm-Customer")
    _read("amy", "crm-库表结构")
    assert _doc_total() == 2


def test_two_different_users_reading_the_same_doc_count_twice(monkeypatch):
    _Clock(monkeypatch)
    _read("amy")
    _read("bob")
    _read("amy")
    assert _doc_total() == 2


def test_the_web_and_mcp_channels_count_separately(monkeypatch):
    _Clock(monkeypatch)
    _read("amy", channel="mcp")
    _read("amy", channel="网页")
    _read("amy", channel="mcp")
    _read("amy", channel="网页")
    assert {(basename, channel): n for (_day, basename, channel), n in usage_stats._docs.items()} == {
        ("crm-Customer", "mcp"): 1,
        ("crm-Customer", "网页"): 1,
    }


def test_the_same_doc_counts_again_after_ten_minutes(monkeypatch):
    clock = _Clock(monkeypatch)
    assert usage_stats.DOC_DEDUPE_SECONDS == 600
    _read("amy")
    clock.advance(599)
    _read("amy")
    assert _doc_total() == 1, "10 分钟还没到"
    clock.advance(2)  # 距第一次计数 601 秒
    _read("amy")
    assert _doc_total() == 2
    clock.advance(300)
    _read("amy")
    assert _doc_total() == 2, "窗口从上一次**计数**的时刻起算：命中的那几次不顺延它"
    clock.advance(301)  # 距第二次计数 602 秒
    _read("amy")
    assert _doc_total() == 3


def test_anonymous_or_unknown_users_are_not_deduped(monkeypatch):
    _Clock(monkeypatch)
    for user in (None, "", "?"):
        _read(user)
        _read(user)
    assert _doc_total() == 6, "不知道是谁，就无从去重：每次都计"
    usage_stats.note_doc("crm-Customer", "mcp")
    usage_stats.note_doc("crm-Customer", "mcp")
    assert _doc_total() == 8


def test_reset_forgets_who_read_what(monkeypatch):
    _Clock(monkeypatch)
    _read("amy")
    usage_stats.reset()
    assert not usage_stats._doc_seen
    _read("amy")
    assert _doc_total() == 1, "reset 之后是一张白纸：同一个人同一篇又算一次"


def test_the_dedupe_set_is_bounded_and_expires_from_the_head(monkeypatch):
    clock = _Clock(monkeypatch)
    monkeypatch.setattr(usage_stats, "DOC_DEDUPE_MAX", 3)
    for n in range(5):
        _read(f"u{n}")
    assert len(usage_stats._doc_seen) == 3, "满了丢最旧的"
    assert [key[0] for key in usage_stats._doc_seen] == ["u2", "u3", "u4"]
    _read("u0")  # 已经被挤出去了：再读会再算一次
    assert _doc_total() == 6
    clock.advance(usage_stats.DOC_DEDUPE_SECONDS + 1)
    _read("u9")  # 一次登记就把过期的从头部全部淘汰
    assert list(usage_stats._doc_seen) == [("u9", "crm-Customer", "mcp")]


def test_idle_flush_lets_expired_dedupe_entries_fade_out(conn, monkeypatch):
    """流量停了也要让过期的条目淡出：落盘线程每 10 秒来一次，顺手淘汰。"""
    clock = _Clock(monkeypatch)
    _read("amy")
    usage_stats.flush(conn)
    assert len(usage_stats._doc_seen) == 1
    clock.advance(usage_stats.DOC_DEDUPE_SECONDS + 1)
    usage_stats.flush(conn)  # 缓冲是空的
    assert not usage_stats._doc_seen


def test_the_doc_table_still_has_no_user_column(conn, monkeypatch):
    """去重只活在进程内存里，用户名不进库：``usage_doc_daily`` 没有 user 列，库里也找不到用户名。"""
    _Clock(monkeypatch)
    _read("amy-the-reader")
    usage_stats.flush(conn)
    columns = [r[1] for r in conn.execute("PRAGMA table_info(usage_doc_daily)")]
    assert columns == ["day", "basename", "channel", "n"]
    assert "amy-the-reader" not in str(conn.execute("SELECT * FROM usage_doc_daily").fetchall())


def test_note_doc_with_garbage_never_raises(monkeypatch):
    _Clock(monkeypatch)
    usage_stats.note_doc("crm-Customer", "mcp", user=object())
    usage_stats.note_doc("crm-Customer", None, user=["x"])
    usage_stats.note_doc(None, "mcp", user="amy")
    usage_stats.note_doc("", "mcp", user="amy")
    monkeypatch.setattr(usage_stats, "_clock", lambda: 1 / 0)
    usage_stats.note_doc("crm-Customer", "mcp", user="amy")  # 时钟坏了也只是不记，不抛


def test_note_does_not_touch_the_database(tmp_path):
    """计数只改内存：另一条连接占着写锁，note / record 照常瞬间返回。"""
    db = tmp_path / "i.db"
    c = connect(db)
    init_schema(c)
    c.execute("BEGIN IMMEDIATE")
    try:
        start = time.perf_counter()
        usage_stats.note(user="a", channel="mcp", what="x", status="成功")
        usage_stats.note_doc("crm-Customer", "mcp")
        usage.record(user="a", ip="-", channel="mcp", what="x", status=usage.OK, doc="crm-Customer")
        assert time.perf_counter() - start < 0.5
    finally:
        c.rollback()
        c.close()


def test_usage_record_feeds_the_sink():
    got: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            got.append(record.getMessage())

    handler = Grab()
    logger = logging.getLogger("canon.usage")
    logger.addHandler(handler)
    try:
        usage.record(user="amy", ip="1.2.3.4", channel="mcp", what="search_kb", status=usage.OK, seconds=0.01)
        assert usage_stats.pending() == (1, 0)
        usage.record(
            user="amy", ip="1.2.3.4", channel="mcp", what="get_doc", status=usage.OK, seconds=0.01, doc="crm-Customer"
        )
        assert usage_stats.pending() == (2, 1)
        # 没有 doc= 的不进文档表
        usage.record(user="amy", ip="1.2.3.4", channel="mcp", what="get_doc", status=usage.REFUSED)
        assert usage_stats.pending() == (3, 1)
    finally:
        logger.removeHandler(handler)

    assert len(got) == 3
    assert all("crm-Customer" not in line for line in got), "doc 不进 stderr 那一行"
    assert got[1].startswith("amy 1.2.3.4 mcp get_doc 成功 ")


def test_record_files_rejected_logins_and_unauthenticated_calls_under_question_mark():
    """攻击者可控的字符串（登录框里填的用户名、git 基本认证里的用户名）不能成为 ``usage_daily`` 的键，
    误填进用户名框的密码也不再多存一份；但 stderr 那一行使用日志照旧写原文（给人 grep）。"""
    got: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            got.append(record.getMessage())

    handler = Grab()
    logger = logging.getLogger("canon.usage")
    logger.addHandler(handler)
    try:
        def rec(user, what, status):
            usage.record(user=user, ip="1.2.3.4", channel="网页", what=what, status=status)

        rec("Hunter2-misfiled", "登录", usage.REFUSED)  # 登录被拒（错密码、被锁）
        rec("amy", "登录", usage.FAILED)  # 登录出错：同样不是成功
        rec("amy", "登录", usage.OK)  # 成功：记真名
        rec("someone", "拉取", usage.UNAUTHENTICATED)  # 未认证：git 基本认证里的用户名是对方填的
        rec("amy", "搜索", usage.REFUSED)  # 别的动作被拒：人是认证过的，记真名
    finally:
        logger.removeHandler(handler)

    keys = {(user, what, status) for (_day, user, _ch, what, status) in usage_stats._usage}
    assert keys == {
        ("?", "登录", usage.REFUSED),
        ("?", "登录", usage.FAILED),
        ("amy", "登录", usage.OK),
        ("?", "拉取", usage.UNAUTHENTICATED),
        ("amy", "搜索", usage.REFUSED),
    }
    assert not any("Hunter2" in str(key) or "someone" in str(key) for key in usage_stats._usage)
    assert [line.split(" ")[0] for line in got] == ["Hunter2-misfiled", "amy", "amy", "someone", "amy"], "使用日志那一行不变"
    assert got[0] == "Hunter2-misfiled 1.2.3.4 网页 登录 被拒"


def test_usage_record_survives_a_broken_sink(monkeypatch):
    def boom(**kw):
        raise RuntimeError("计数坏了")

    monkeypatch.setattr(usage_stats, "note", boom)
    monkeypatch.setattr(usage_stats, "note_doc", boom)
    usage.record(user="a", ip="b", channel="mcp", what="x", status=usage.OK, doc="d")


def test_usage_record_counts_even_when_the_log_line_cannot_be_built():
    """日志行拼不出来（缺字段）是日志的事，计数照记不抛。"""
    usage.record(user="a", ip="b", what="x", status=usage.OK)  # 少了 channel：line() 抛了，被吞
    assert usage_stats.pending() == (1, 0)


# ── 落盘 ────────────────────────────────────────────────────────


def test_flush_writes_and_adds_to_existing_rows(conn):
    key = dict(user="amy", channel="mcp", what="search_kb", status="成功", day=D1)
    for _ in range(3):
        usage_stats.note(**key, seconds=0.010)
    usage_stats.note_doc("crm-Customer", "mcp", day=D1)
    assert usage_stats.flush(conn) == 2
    assert usage_stats.pending() == (0, 0), "落过盘的不再留在缓冲里"
    assert _usage_rows(conn)[(D1, "amy", "mcp", "search_kb", "成功")] == (3, 30)

    for _ in range(2):
        usage_stats.note(**key, seconds=0.020)
    usage_stats.note_doc("crm-Customer", "mcp", day=D1)
    assert usage_stats.flush(conn) == 2
    assert _usage_rows(conn)[(D1, "amy", "mcp", "search_kb", "成功")] == (5, 70), "落两次，n 与耗时都是两次之和"
    assert _doc_rows(conn)[(D1, "crm-Customer", "mcp")] == 2


def test_flush_failure_puts_counts_back_without_double_counting(tmp_path):
    db = tmp_path / "i.db"
    c = connect(db)
    init_schema(c)
    key = dict(user="amy", channel="mcp", what="search_kb", status="成功", day=D1)
    usage_stats.note(**key, seconds=0.010)
    usage_stats.note(**key, seconds=0.010)
    usage_stats.note_doc("crm-Customer", "mcp", day=D1)

    blocker = connect(db)
    blocker.execute("BEGIN IMMEDIATE")  # 占住写锁：重建索引期间别的连接看到的就是这个局面
    flusher = _impatient(db)
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            usage_stats.flush(flusher)
        assert not flusher.in_transaction
        assert usage_stats.pending() == (1, 1), "失败的这批并回缓冲"
        usage_stats.note(**key, seconds=0.010)  # 失败返回之后又来一次：累加在并回的这批上
        assert usage_stats.pending() == (1, 1)
    finally:
        blocker.rollback()
        blocker.close()

    assert usage_stats.flush(flusher) == 2
    flusher.close()
    assert _usage_rows(c) == {(D1, "amy", "mcp", "search_kb", "成功"): (3, 30)}, "恰好 = 总次数，不多不少"
    assert _doc_rows(c) == {(D1, "crm-Customer", "mcp"): 1}
    assert usage_stats.pending() == (0, 0)


class _FlakyConn:
    """包一条真连接，让 ``flush`` 走到指定的那一步时：先让「请求线程」记几笔（落盘进行中到达的计数），再抛锁错。

    ``fail_on``：``"begin"`` = 开事务那步（BEGIN IMMEDIATE 撞锁）；``"docs"`` = 写文档表那步
    （usage 表已经写进事务里了，要回滚）。
    """

    def __init__(self, real, *, fail_on, meanwhile):
        self._real, self._fail_on, self._meanwhile = real, fail_on, meanwhile
        self.fired = False

    def _maybe_fail(self, step):
        if step == self._fail_on and not self.fired:
            self.fired = True
            self._meanwhile()
            raise sqlite3.OperationalError("database is locked")

    def execute(self, sql, *args):
        if sql == "BEGIN IMMEDIATE":
            self._maybe_fail("begin")
        return self._real.execute(sql, *args)

    def executemany(self, sql, rows):
        if "usage_doc_daily" in sql:
            self._maybe_fail("docs")
        return self._real.executemany(sql, rows)

    @property
    def in_transaction(self):
        return self._real.in_transaction


@pytest.mark.parametrize("fail_on", ["begin", "docs"])
def test_counts_arriving_during_a_failing_flush_are_not_overwritten(tmp_path, fail_on):
    """落盘进行中（缓冲已经被整体换成空的）新来的计数，在失败并回时必须与快照**累加**，不能被快照覆盖。
    同一个键在落盘进行中又来了一次、文档键也一样；失败后与再次成功落盘后，两张表的 n 都是两批之和。"""
    db = tmp_path / "i.db"
    c = connect(db)
    init_schema(c)
    key = dict(user="amy", channel="mcp", what="search_kb", status="成功", day=D1)
    usage_stats.note(**key, seconds=0.010)
    usage_stats.note(**key, seconds=0.010)  # 第一批：n=2，耗时 20ms
    usage_stats.note_doc("crm-Customer", "mcp", day=D1)  # 第一批：文档键 n=1

    def meanwhile():  # 请求线程在 flush 拿走快照之后、写库失败之前到达的计数
        usage_stats.note(**key, seconds=0.030)  # 同一个 usage 键
        usage_stats.note(**{**key, "what": "get_doc"})  # 一个全新的键
        usage_stats.note_doc("crm-Customer", "mcp", day=D1)  # 同一个文档键

    flaky = _FlakyConn(c, fail_on=fail_on, meanwhile=meanwhile)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        usage_stats.flush(flaky)
    assert flaky.fired and not c.in_transaction
    assert _usage_rows(c) == {} and _doc_rows(c) == {}, "失败的这批一行都没留在库里"
    assert usage_stats.pending() == (2, 1), "并回之后两批合在一起"

    assert usage_stats.flush(c) == 3
    assert _usage_rows(c) == {
        (D1, "amy", "mcp", "search_kb", "成功"): (3, 50),  # 2 + 1 次，20 + 30 毫秒
        (D1, "amy", "mcp", "get_doc", "成功"): (1, 0),
    }
    assert _doc_rows(c) == {(D1, "crm-Customer", "mcp"): 2}, "文档表同样是两批之和"
    assert usage_stats.pending() == (0, 0)


def test_flush_is_all_or_nothing(conn):
    """第二张表写不进去：第一张表那部分也不留（一个事务），整批并回缓冲。"""
    usage_stats.note(user="amy", channel="mcp", what="x", status="成功", day=D1)
    usage_stats.note_doc("crm-Customer", "mcp", day=D1)
    conn.execute("DROP TABLE usage_doc_daily")

    with pytest.raises(sqlite3.OperationalError):
        usage_stats.flush(conn)

    assert not conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM usage_daily").fetchone()[0] == 0
    assert usage_stats.pending() == (1, 1)


def test_flush_empty_buffer_opens_no_transaction(tmp_path):
    db = tmp_path / "i.db"
    c = connect(db)
    init_schema(c)
    blocker = connect(db)
    blocker.execute("BEGIN IMMEDIATE")
    flusher = _impatient(db)
    try:
        # 要是开了事务，BEGIN IMMEDIATE 会撞上这把锁抛 database is locked
        assert usage_stats.flush(flusher) == 0
        assert not flusher.in_transaction
    finally:
        blocker.rollback()
        blocker.close()
        flusher.close()


def test_flush_all_isolates_a_failing_extra_flusher(conn):
    calls: list[str] = []

    def boom(c):
        calls.append("boom")
        raise RuntimeError("额外的落盘函数坏了")

    def fine(c):
        calls.append("fine")
        return 3

    usage_stats.FLUSHERS[:] = [boom, fine, *usage_stats.FLUSHERS]
    try:
        usage_stats.note(user="amy", channel="mcp", what="x", status="成功", day=D1)
        out = usage_stats.flush_all(conn)
    finally:
        usage_stats.FLUSHERS.remove(boom)
        usage_stats.FLUSHERS.remove(fine)

    assert out == {"usage": 1, "extra": 3, "errors": 1}
    assert calls == ["boom", "fine"], "前一个坏了不影响后一个"
    assert _usage_rows(conn) == {(D1, "amy", "mcp", "x", "成功"): (1, 0)}, "usage 照落"


def test_flush_all_reports_a_usage_flush_failure_and_still_runs_extras(tmp_path):
    db = tmp_path / "i.db"
    c = connect(db)
    init_schema(c)
    usage_stats.note(user="amy", channel="mcp", what="x", status="成功", day=D1)
    ran: list[int] = []
    usage_stats.FLUSHERS.append(lambda conn: ran.append(1) or 0)
    blocker = connect(db)
    blocker.execute("BEGIN IMMEDIATE")
    flusher = _impatient(db)
    try:
        out = usage_stats.flush_all(flusher)  # 不抛：线程靠它「出错记日志、下一轮再来」
    finally:
        usage_stats.FLUSHERS.pop()
        blocker.rollback()
        blocker.close()
        flusher.close()
    assert out == {"usage": 0, "extra": 0, "errors": 1}
    assert ran == [1]
    assert usage_stats.pending() == (1, 0), "没落下的留在缓冲里，下一轮补上"


def test_flush_all_keeps_its_public_shape_and_has_no_thread_local_side_channel():
    import inspect

    assert list(inspect.signature(usage_stats.flush_all).parameters) == ["conn"]
    assert not hasattr(usage_stats, "_round"), "线程局部的 _round.own_error 已去掉：线程自己逐块看结果"


@pytest.mark.parametrize("message", ["database is locked", "database table is locked", "database is busy"])
def test_an_extra_flusher_hitting_the_write_lock_logs_one_warning_line_not_a_traceback(conn, caplog, message):
    """重建索引占着写锁时，额外的落盘函数（知识缺口）每 10 秒撞一次锁：只打一行 warning，不刷整段 traceback。"""

    def busy(c):
        raise sqlite3.OperationalError(message)

    usage_stats.FLUSHERS.append(busy)
    try:
        with caplog.at_level(logging.DEBUG, logger="canon.usage_stats"):
            out = usage_stats.flush_all(conn)
    finally:
        usage_stats.FLUSHERS.remove(busy)
    assert out == {"usage": 0, "extra": 0, "errors": 1}
    mine = [r for r in caplog.records if r.name == "canon.usage_stats"]
    assert [r.levelno for r in mine] == [logging.WARNING], [r.getMessage() for r in mine]
    assert mine[0].exc_info is None and "busy" in mine[0].getMessage() and message in mine[0].getMessage()


def test_an_extra_flusher_failing_for_another_reason_still_logs_the_traceback(conn, caplog):
    def broken(c):
        raise sqlite3.OperationalError("no such table: kb_gap")

    usage_stats.FLUSHERS.append(broken)
    try:
        with caplog.at_level(logging.DEBUG, logger="canon.usage_stats"):
            usage_stats.flush_all(conn)
    finally:
        usage_stats.FLUSHERS.remove(broken)
    (rec,) = [r for r in caplog.records if r.name == "canon.usage_stats"]
    assert rec.levelno == logging.ERROR and rec.exc_info is not None


def test_gap_flusher_under_a_held_write_lock_is_one_warning_line(tmp_path, caplog):
    """真的占着写锁、真的用知识缺口的落盘函数（它自己挂在 FLUSHERS 上）：同样只一行 warning。"""
    from canon.core import gap_log

    db = tmp_path / "i.db"
    c = connect(db)
    init_schema(c)
    gap_log.observe(query="zzqxjv", count=0, match="any", dropped=(), user=None, channel="网页")
    blocker = connect(db)
    blocker.execute("BEGIN IMMEDIATE")
    flusher = _impatient(db)
    try:
        with caplog.at_level(logging.DEBUG, logger="canon.usage_stats"):
            out = usage_stats.flush_all(flusher)
    finally:
        blocker.rollback()
        blocker.close()
        flusher.close()
    assert out["errors"] == 1 and gap_log.pending() == 1, "这批缺口留在缓冲里"
    mine = [r for r in caplog.records if r.name == "canon.usage_stats"]
    assert [r.levelno for r in mine] == [logging.WARNING] and mine[0].exc_info is None


# ── 后台线程 ────────────────────────────────────────────────────


def _settings(tmp_path) -> Settings:
    return Settings(kb_root=tmp_path, db_path=tmp_path / "t.db")


def _count_usage(db) -> int:
    c = connect(db)
    try:
        return c.execute("SELECT COALESCE(SUM(n), 0) FROM usage_daily").fetchone()[0]
    except sqlite3.OperationalError:
        return 0
    finally:
        c.close()


def test_flush_thread_flushes_and_survives_errors(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    real = usage_stats._open
    opens = {"n": 0}

    def flaky(settings_, **kw):
        opens["n"] += 1
        if opens["n"] <= 2:
            raise OSError("这一轮连不上库")
        return real(settings_, **kw)

    monkeypatch.setattr(usage_stats, "_open", flaky)
    thread, stop = usage_stats.start_flush_thread(settings, interval=0.05)
    try:
        assert thread.name == "canon-usage-stats" and thread.daemon and thread.is_alive()
        for _ in range(3):
            usage_stats.note(user="amy", channel="mcp", what="x", status="成功", day=D1)
        assert _wait_for(lambda: _count_usage(settings.db_path) == 3), "线程每 interval 秒落一次盘"
        assert opens["n"] >= 3 and thread.is_alive(), "前两轮连不上库（抛了错），线程还活着"
        usage_stats.note(user="amy", channel="mcp", what="x", status="成功", day=D1)
        assert _wait_for(lambda: _count_usage(settings.db_path) == 4)
    finally:
        stop.set()
        thread.join(timeout=5)
    assert not thread.is_alive()


def test_flush_thread_flushes_once_more_when_told_to_stop(tmp_path):
    settings = _settings(tmp_path)
    thread, stop = usage_stats.start_flush_thread(settings, interval=60)  # 一轮要等一分钟
    try:
        assert _wait_for(thread.is_alive)
        usage_stats.note(user="amy", channel="mcp", what="x", status="成功", day=D1)
        usage_stats.note_doc("crm-Customer", "mcp", day=D1)
    finally:
        stop.set()
        thread.join(timeout=5)
    assert not thread.is_alive()
    c = connect(settings.db_path)
    assert _usage_rows(c) == {(D1, "amy", "mcp", "x", "成功"): (1, 0)}
    assert _doc_rows(c) == {(D1, "crm-Customer", "mcp"): 1}


def _spy_on_opens(monkeypatch) -> list[bool]:
    """记下落盘线程每次开连接时是不是「修复模式」（重连并补表）。"""
    opens: list[bool] = []
    real = usage_stats._open

    def spy(settings, **kw):
        opens.append(bool(kw.get("repair", False)))
        return real(settings, **kw)

    monkeypatch.setattr(usage_stats, "_open", spy)
    return opens


def test_flush_thread_outlasts_a_write_lock_longer_than_its_busy_timeout(tmp_path, monkeypatch):
    """另一条连接占着写锁的时间**超过**线程的 busy_timeout：线程的落盘真的失败了（记一条日志），
    这批计数留在缓冲里；锁一放，下一轮补上、恰好一次。锁错不是连接坏了，所以不重连。"""
    monkeypatch.setattr(usage_stats, "BUSY_TIMEOUT_MS", 100)  # 线程的连接只等 0.1 秒写锁
    opens = _spy_on_opens(monkeypatch)
    failures: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            failures.append(record.getMessage())

    handler = Grab()
    logger = logging.getLogger("canon.usage_stats")
    logger.addHandler(handler)

    settings = _settings(tmp_path)
    c = connect(settings.db_path)
    init_schema(c)
    usage_stats.note(user="amy", channel="mcp", what="x", status="成功", day=D1)
    c.execute("BEGIN IMMEDIATE")
    thread, stop = usage_stats.start_flush_thread(settings, interval=0.05)
    try:
        assert _wait_for(lambda: any("locked" in m for m in failures), seconds=8), "线程的落盘确实撞上了写锁、失败了"
        assert _count_usage(settings.db_path) == 0, "锁着的时候一行都没落下"
        c.rollback()
        assert _wait_for(lambda: _count_usage(settings.db_path) == 1, seconds=8)
    finally:
        stop.set()
        thread.join(timeout=5)
        logger.removeHandler(handler)
    assert _count_usage(settings.db_path) == 1, "恰好一次，不重复计"
    assert usage_stats.pending() == (0, 0)
    assert opens == [False], "锁错只是下一轮再来，不重连、不补表"


def test_flush_thread_recovers_when_the_stats_tables_vanish(tmp_path, monkeypatch):
    """库被换成一份没有统计表的旧备份（版本号没变，``ensure_schema`` 什么也不会做）：落盘报 no such table，
    不是锁错——线程要丢掉连接、重开、补表，这批计数落下来，恰好一次。"""
    opens = _spy_on_opens(monkeypatch)
    settings = _settings(tmp_path)
    thread, stop = usage_stats.start_flush_thread(settings, interval=0.05)
    try:
        usage_stats.note(user="amy", channel="mcp", what="x", status="成功", day=D1)
        assert _wait_for(lambda: _count_usage(settings.db_path) == 1), "先确认正常时是通的"

        c = connect(settings.db_path)  # 统计表没了
        c.execute("DROP TABLE usage_daily")
        c.execute("DROP TABLE usage_doc_daily")
        c.close()
        usage_stats.note(user="bob", channel="mcp", what="y", status="成功", day=D2)
        usage_stats.note(user="bob", channel="mcp", what="y", status="成功", day=D2)
        usage_stats.note_doc("crm-Customer", "mcp", day=D2)

        assert _wait_for(lambda: _count_usage(settings.db_path) == 2, seconds=8), "补表之后这批落下来了"
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=5)
    c = connect(settings.db_path)
    assert _usage_rows(c) == {(D2, "bob", "mcp", "y", "成功"): (2, 0)}, "恰好两次：不丢、不重复"
    assert _doc_rows(c) == {(D2, "crm-Customer", "mcp"): 1}
    assert usage_stats.pending() == (0, 0)
    assert opens[0] is False and True in opens, "第一次正常开；出了非锁错之后重开，这回是修复模式"


def test_flush_thread_reconnects_after_a_non_lock_failure_and_not_after_a_lock_one(tmp_path, monkeypatch):
    """线程里本模块的落盘出错：锁 / busy 留着下一轮（不重连），别的错（disk I/O 之类）重连补表；两种都不丢计数。"""
    opens = _spy_on_opens(monkeypatch)
    real_flush = usage_stats.flush
    script = ["database is locked", "disk I/O error", "database table is locked", "unable to open database file"]

    def scripted(conn):
        if script:
            raise sqlite3.OperationalError(script.pop(0))
        return real_flush(conn)

    monkeypatch.setattr(usage_stats, "flush", scripted)
    settings = _settings(tmp_path)
    usage_stats.note(user="amy", channel="mcp", what="x", status="成功", day=D1)
    thread, stop = usage_stats.start_flush_thread(settings, interval=0.05)
    try:
        assert _wait_for(lambda: _count_usage(settings.db_path) == 1, seconds=8)
    finally:
        stop.set()
        thread.join(timeout=5)
    # 初次开 + 两次非锁错（disk I/O、unable to open）各触发一次修复模式的重开；两次锁错不重开
    assert opens == [False, True, True]
    assert _count_usage(settings.db_path) == 1


def test_flush_thread_heals_when_only_the_gap_table_vanishes(tmp_path, monkeypatch):
    """只有 kb_gap 表没了（比如换回一份旧备份）：知识缺口那块落盘报 no such table。以前只有本模块自己的失败才触发
    「重开连接 + 补表」，缺口这块会一直失败；现在任何一块的非锁失败都触发，补表之后缺口落下来。"""
    from canon.core import gap_log

    opens = _spy_on_opens(monkeypatch)
    settings = _settings(tmp_path)
    c = connect(settings.db_path)
    init_schema(c)
    c.execute("DROP TABLE kb_gap")  # 只删这一张；usage 的两张表都在、版本号也没变（ensure_schema 什么也不会补）
    c.close()
    thread, stop = usage_stats.start_flush_thread(settings, interval=0.05)
    try:
        assert _wait_for(thread.is_alive)
        gap_log.observe(query="zzqxjv", count=0, match="any", dropped=(), user=None, channel="网页")

        def landed() -> bool:
            c2 = connect(settings.db_path)
            try:
                return c2.execute("SELECT COUNT(*) FROM kb_gap").fetchone()[0] == 1
            except sqlite3.OperationalError:
                return False
            finally:
                c2.close()

        assert _wait_for(landed, seconds=8), "自愈之后缺口记录落盘了"
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=5)
    assert gap_log.pending() == 0, "落下的不留在缓冲里，也没有重复"
    assert opens[0] is False and True in opens, "出了非锁错之后重开，这回是修复模式"


def test_any_flusher_failing_for_a_non_lock_reason_triggers_reconnect_and_repair_but_a_lock_does_not(
    tmp_path, monkeypatch
):
    opens = _spy_on_opens(monkeypatch)
    script = ["database is locked", "disk I/O error", "database is busy"]
    calls = {"n": 0}

    def extra(conn):
        calls["n"] += 1
        if script:
            raise sqlite3.OperationalError(script.pop(0))
        return 1

    monkeypatch.setattr(usage_stats, "FLUSHERS", [extra])
    settings = _settings(tmp_path)
    thread, stop = usage_stats.start_flush_thread(settings, interval=0.05)
    try:
        assert _wait_for(lambda: calls["n"] >= 5, seconds=8)
    finally:
        stop.set()
        thread.join(timeout=5)
    # 初次开 + disk I/O（非锁）一次修复模式的重开；两次锁 / busy 不重开
    assert opens == [False, True]


def test_flush_now_writes_once_and_swallows_errors(tmp_path):
    settings = _settings(tmp_path)
    usage_stats.note(user="amy", channel="mcp", what="x", status="成功", day=D1)
    usage_stats.flush_now(settings)
    assert _count_usage(settings.db_path) == 1

    # 库路径指向一个不是目录的地方：连不上，只记日志、不抛
    blocked = tmp_path / "afile"
    blocked.write_text("x")
    usage_stats.note(user="amy", channel="mcp", what="x", status="成功", day=D1)
    usage_stats.flush_now(Settings(kb_root=tmp_path, db_path=blocked / "sub" / "t.db"))


# ── serve ───────────────────────────────────────────────────────


def test_serve_runs_the_flush_thread_and_flushes_on_exit(tmp_path, mini_kb, monkeypatch, capsys):
    import uvicorn

    from canon import cli

    seen: dict = {}

    def fake_run(app, **kw):
        seen["alive"] = any(t.name == "canon-usage-stats" and t.is_alive() for t in threading.enumerate())
        usage_stats.note(user="amy", channel="网页", what="读文档", status="成功", day=D1)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    db = tmp_path / "x.db"
    assert cli.main(["--kb-root", str(mini_kb), "--db", str(db), "serve"]) == 0

    assert "使用统计已启动：每 10 秒落一次盘" in capsys.readouterr().err
    assert seen["alive"], "uvicorn.run 跑着的时候线程在"
    assert not any(t.name == "canon-usage-stats" and t.is_alive() for t in threading.enumerate()), "退出时线程停了"
    assert _count_usage(db) == 1, "退出时落了一次盘"


def test_serve_flushes_even_when_the_server_dies(tmp_path, mini_kb, monkeypatch):
    import uvicorn

    from canon import cli

    def fake_run(app, **kw):
        usage_stats.note(user="amy", channel="网页", what="读文档", status="成功", day=D1)
        raise RuntimeError("服务崩了")

    monkeypatch.setattr(uvicorn, "run", fake_run)
    db = tmp_path / "x.db"
    with pytest.raises(RuntimeError, match="服务崩了"):
        cli.main(["--kb-root", str(mini_kb), "--db", str(db), "serve"])
    assert _count_usage(db) == 1


def test_serve_turns_the_sigterm_uvicorn_re_raises_into_a_clean_exit_so_the_final_flush_runs(
    tmp_path, mini_kb, monkeypatch
):
    """进程内的等价探针（不依赖信号投递，Windows 上也能跑）。

    uvicorn 收到 SIGTERM 会优雅关停，然后把 SIGTERM 还原成**进入前的处理**再重发一次——进入前是默认处理的话，
    进程当场退出，``cmd_serve`` 的 ``finally`` 一行都不跑（docker stop / 停 pod 每次丢最后约 10 秒的计数）。
    所以 ``cmd_serve`` 在 ``uvicorn.run`` 之前装一个处理：把那次重发变成 ``sys.exit(0)``。
    这里假的 ``uvicorn.run`` 照 uvicorn 的做法办：取当时的 SIGTERM 处理、直接调它。"""
    import uvicorn

    from canon import cli

    before = signal.getsignal(signal.SIGTERM)
    seen: dict = {}

    def fake_run(app, **kw):
        handler = signal.getsignal(signal.SIGTERM)
        seen["installed"] = handler is not before and callable(handler)
        usage_stats.note(user="amy", channel="网页", what="读文档", status="成功", day=D1)
        handler(signal.SIGTERM, None)  # uvicorn 优雅关停之后重发的那一次
        seen["unreachable"] = True

    monkeypatch.setattr(uvicorn, "run", fake_run)
    db = tmp_path / "x.db"
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--kb-root", str(mini_kb), "--db", str(db), "serve"])

    assert seen.get("installed"), "uvicorn.run 之前装了 SIGTERM 处理"
    assert "unreachable" not in seen and exit_info.value.code == 0, "那次重发变成了干净的退出（码 0）"
    assert _count_usage(db) == 1, "finally 跑了：线程最后一轮 + flush_now 落了盘"
    assert not any(t.name == "canon-usage-stats" and t.is_alive() for t in threading.enumerate())
    assert signal.getsignal(signal.SIGTERM) is before, "serve 退出后把原来的处理还回去（别漏进测试进程 / 调用方）"


def test_a_second_sigterm_during_the_final_flush_does_not_abort_it(tmp_path, mini_kb, monkeypatch):
    """docker stop 之后性急的人再 kill 一次：最后那次落盘还在跑，第二个 SIGTERM 不能把它打断（SIGKILL 才是兜底）。"""
    import uvicorn

    from canon import cli

    def fake_run(app, **kw):
        usage_stats.note(user="amy", channel="网页", what="读文档", status="成功", day=D1)
        handler = signal.getsignal(signal.SIGTERM)
        with pytest.raises(SystemExit):
            handler(signal.SIGTERM, None)
        # 处理函数跑过一次之后，第二次来的同一个信号被忽略
        assert signal.getsignal(signal.SIGTERM) is signal.SIG_IGN
        raise SystemExit(0)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    db = tmp_path / "x.db"
    with pytest.raises(SystemExit):
        cli.main(["--kb-root", str(mini_kb), "--db", str(db), "serve"])
    assert _count_usage(db) == 1


_SERVE_CHILD = r"""
import sys
from canon.core import usage_stats
from canon import cli

_real = usage_stats.start_flush_thread
# 一轮要等一小时：除了退出时那最后一轮，别的什么都不会把计数落盘
usage_stats.start_flush_thread = lambda settings, **kw: _real(settings, interval=3600)
usage_stats.note(user="sigterm-probe", channel="网页", what="读文档", status="成功", day="2026-11-12")
usage_stats.note_doc("crm-Customer", "网页", day="2026-11-12")
raise SystemExit(cli.main(sys.argv[1:]))
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_listening(proc: subprocess.Popen, port: int, *, seconds: float = 60.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"服务进程提前退出了：{proc.returncode}")
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            return
        except OSError:
            time.sleep(0.1)
    raise AssertionError("服务没有在时限内起来")


@pytest.mark.skipif(
    sys.platform == "win32" and not hasattr(signal, "CTRL_BREAK_EVENT"), reason="需要能给子进程发控制台信号"
)
def test_a_real_serve_process_flushes_the_last_counts_when_told_to_stop(tmp_path, mini_kb):
    """真的起一个 ``canon serve`` 子进程（真 uvicorn），计数缓冲里有两笔、落盘间隔一小时，然后让它停：
    退出码 0、两张表里都有那两笔——证明「停线程 + 最后一次落盘」在真实的优雅关停之后确实跑到了。

    **POSIX 上发的是 SIGTERM**（docker stop / k8s 停 pod 发的就是它）。**Windows 上 SIGTERM 就是
    TerminateProcess，进程根本收不到**，所以这里发 CTRL_BREAK_EVENT（uvicorn 与 ``cmd_serve`` 都当作停止信号处理，
    走的是同一条「优雅关停 → 还原处理 → 重发 → 干净退出 → finally」的路）。容器里真实的 SIGTERM 另在 Docker 验收里看。"""
    db = tmp_path / "child.db"
    port = _free_port()
    env = {
        **os.environ,
        "CANON_ENV_FILE": str(tmp_path / "no-such.env"),  # 不读仓库里的 .env
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    for name in ("CANON_BACKUP_DIR", "CANON_WRITEBACK_ENABLED"):
        env.pop(name, None)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    proc = subprocess.Popen(
        [sys.executable, "-c", _SERVE_CHILD, "--kb-root", str(mini_kb), "--db", str(db), "serve",
         "--host", "127.0.0.1", "--port", str(port)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=flags,
    )
    try:
        _wait_listening(proc, port)
        assert _count_usage(db) == 0, "落盘间隔一小时：停之前库里什么都没有"
        proc.send_signal(signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGTERM)
        out, _ = proc.communicate(timeout=30)
    except BaseException:
        proc.kill()
        proc.communicate()
        raise
    text = out.decode("utf-8", "replace")
    assert proc.returncode == 0, f"退出码 {proc.returncode}（SIGTERM 默认处理是 143）：{text[-1500:]}"
    c = connect(db)
    try:
        assert _usage_rows(c) == {("2026-11-12", "sigterm-probe", "网页", "读文档", "成功"): (1, 0)}
        assert _doc_rows(c) == {("2026-11-12", "crm-Customer", "网页"): 1}
    finally:
        c.close()


# ── 持久 ────────────────────────────────────────────────────────


def test_stats_survive_full_reindex(indexed_mini, mini_kb):
    from canon.indexing.indexer import Indexer

    conn, _ = indexed_mini
    usage_stats.note(user="amy", channel="mcp", what="x", status="成功", day=D1)
    usage_stats.note_doc("crm-Customer", "mcp", day=D1)
    usage_stats.flush(conn)
    before = (_usage_rows(conn), _doc_rows(conn))

    Indexer(conn).full_rebuild(mini_kb, commit_sha="cafef00d")
    assert (_usage_rows(conn), _doc_rows(conn)) == before

    # schema 版本落后时 init_schema 会丢掉派生表重建——统计表不在其中
    set_meta(conn, "schema_version", str(SCHEMA_VERSION - 1))
    init_schema(conn)
    assert (_usage_rows(conn), _doc_rows(conn)) == before
