"""知识缺口：搜不到的词——判定、进程内记录、落盘与清理（core/gap_log.py）。

读请求不许写库：``observe`` 只改内存字典；库只在 ``flush`` 里写（走使用统计的落盘线程）。
表里**不存是谁搜的**。
"""

from __future__ import annotations

import datetime
import sqlite3

import pytest

from canon.core import gap_log, usage_stats
from canon.core.audit import CST, now_iso
from canon.core.db import connect, get_meta, init_schema, set_meta

T0 = datetime.datetime(2026, 11, 12, 10, 0, tzinfo=CST)
HOUR = datetime.timedelta(hours=1)
DAY = datetime.timedelta(days=1)
MINUTE = datetime.timedelta(minutes=1)


def _observe(query="退款对账", *, count=0, match="all", dropped=(), user="amy", channel="网页", filtered=False, now=T0):
    gap_log.observe(
        query=query, count=count, match=match, dropped=dropped, user=user, channel=channel,
        filtered=filtered, now=now,
    )


def _rows(conn) -> dict[tuple[str, str], sqlite3.Row]:
    return {(r["kind"], r["text"]): r for r in conn.execute("SELECT * FROM kb_gap")}


def _seed(conn, kind, text, *, n=1, days=1, last_at=T0, status="open", channels="网页", **extra):
    """直接往表里塞一行（造清理、状态保持的场景用）。"""
    cols = {
        "kind": kind, "text": text, "n": n, "days": days, "channels": channels, "status": status,
        "first_at": now_iso(last_at), "last_at": now_iso(last_at), **extra,
    }
    conn.execute(
        f"INSERT INTO kb_gap ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", list(cols.values())
    )


def _impatient(db_path) -> sqlite3.Connection:
    """等锁只等 50 毫秒的连接：撞上写锁立刻抛 ``database is locked``，测试不用干等。"""
    c = sqlite3.connect(db_path, timeout=0.05, isolation_level=None)
    c.row_factory = sqlite3.Row
    return c


# ── 规范化与判定 ─────────────────────────────────────────────────


def test_normalize():
    assert gap_log.normalize("  Foo   BAR \n baz ") == "foo bar baz"
    assert len(gap_log.normalize("x" * 200)) == 80
    assert gap_log.normalize(None) == ""
    assert gap_log.normalize("   \t ") == ""


def test_zero_hits_records_whole_query(conn):
    _observe("  Refund   RECON ", count=0, match="any")

    assert gap_log.pending() == 1
    assert gap_log.flush(conn, now=T0) == 1
    row = _rows(conn)[("query", "refund recon")]
    assert (row["n"], row["days"], row["channels"], row["status"]) == (1, 1, "网页", "open")
    assert row["first_at"] == row["last_at"] == "2026-11-12T10:00:00+08:00"
    assert list(_rows(conn)) == [("query", "refund recon")]


def test_subset_records_each_dropped_term_not_the_query(conn):
    _observe("客户 XYZZY plugh", count=3, match="subset", dropped=("XYZZY", "plugh", "xyzzy"))

    assert gap_log.flush(conn, now=T0) == 2
    assert set(_rows(conn)) == {("term", "xyzzy"), ("term", "plugh")}, "每个被丢的词一行，整条查询不记"
    assert {r["n"] for r in _rows(conn).values()} == {1}, "同一个词在 dropped 里重复，也只算一次"


def test_full_match_and_filtered_and_empty_record_nothing():
    _observe(count=5, match="all")  # 全词命中
    _observe(count=2, match="any")  # 放宽成任一命中但有结果：不是「库里没有」
    _observe(count=0, filtered=True)  # 带了筛选 / 翻页 / 只按标签
    _observe(count=3, match="subset", dropped=("xyzzy",), filtered=True)
    _observe(query="   \n ", count=0)
    _observe(query=None, count=0)
    _observe(count=3, match="subset", dropped=("", "  "))  # 丢掉的词是空的

    assert gap_log.pending() == 0


def test_same_user_same_text_once_per_hour_then_again(conn):
    _observe(now=T0)
    _observe(now=T0 + datetime.timedelta(minutes=59))  # 一小时内第二次：不计
    assert gap_log.flush(conn, now=T0) == 1
    assert _rows(conn)[("query", "退款对账")]["n"] == 1

    _observe(now=T0 + datetime.timedelta(minutes=61))  # 过了一小时：再计
    assert gap_log.flush(conn, now=T0 + HOUR) == 1
    assert _rows(conn)[("query", "退款对账")]["n"] == 2


def test_subset_records_at_most_the_first_20_distinct_dropped_terms(conn):
    assert gap_log.MAX_TERMS_PER_OBSERVE == 20
    # 一段粘贴来的话 / 很长的 agent 查询：丢掉的词有几十个，其中有重复的、有空的
    dropped = ["", "  "]
    for i in range(30):
        dropped += [f"词{i}", f"词{i}".upper()]
    _observe("客户 " + " ".join(dropped), count=3, match="subset", dropped=dropped)

    assert gap_log.pending() == 20
    gap_log.flush(conn, now=T0)
    assert set(_rows(conn)) == {("term", f"词{i}") for i in range(20)}, "前 20 个不同的词（规范化之后），后面的不记"


def test_a_few_dropped_terms_are_all_recorded(conn):
    _observe("甲 乙 丙 丁", count=1, match="subset", dropped=("甲", "乙", "丙"))

    assert gap_log.pending() == 3


def test_dedupe_is_per_user_per_kind_and_text_after_normalizing(conn):
    _observe("退款 对账", user="amy")
    _observe("  退款   对账 ", user="amy")  # 规范化后同一条：去重
    _observe("退款 对账", user="bob")  # 换个人：另算
    _observe("退款 对账 ", count=3, match="subset", dropped=("退款 对账",), user="amy")  # 换 kind：另算

    gap_log.flush(conn, now=T0)
    rows = _rows(conn)
    assert rows[("query", "退款 对账")]["n"] == 2
    assert rows[("term", "退款 对账")]["n"] == 1


def test_different_users_both_count(conn):
    _observe(user="amy")
    _observe(user="bob")
    _observe(user=None)  # 没有用户（单用户模式、库内调用）：不去重
    _observe(user=None)

    gap_log.flush(conn, now=T0)
    assert _rows(conn)[("query", "退款对账")]["n"] == 4


def test_dedupe_entries_older_than_the_window_are_dropped_as_new_ones_arrive():
    """去重集合不只按个数、也按年龄淘汰：过了一小时的条目没有去重价值，不该再把用户名和原文留在内存里。"""
    _observe("甲", user="amy", now=T0)
    _observe("乙", user="bob", now=T0 + 10 * MINUTE)
    assert len(gap_log._seen) == 2

    _observe("丙", user="carol", now=T0 + 65 * MINUTE)  # amy 的已经一小时零五分钟了；bob 的才 55 分钟
    assert set(gap_log._seen) == {("bob", "query", "乙"), ("carol", "query", "丙")}

    _observe("丁", user=None, now=T0 + 71 * MINUTE)  # 没有用户的不登记，但也顺手清掉过期的
    assert set(gap_log._seen) == {("carol", "query", "丙")}

    _observe("丙", user="carol", now=T0 + 66 * MINUTE)  # 没过期的照旧去重
    assert gap_log.pending() == 4


def test_flush_also_drops_expired_dedupe_entries_without_new_traffic(conn):
    """流量停了也要淡出：落盘线程每 10 秒调一次 flush，顺手把过期的去重条目清掉。"""
    _observe("甲", user="amy", now=T0)
    _observe("乙", user="bob", now=T0 + 30 * MINUTE)

    gap_log.flush(conn, now=T0 + 61 * MINUTE)
    assert set(gap_log._seen) == {("bob", "query", "乙")}

    gap_log.flush(conn, now=T0 + 91 * MINUTE)
    assert not gap_log._seen


def test_dedupe_set_is_bounded():
    for i in range(gap_log.DEDUPE_MAX + 100):
        _observe(f"词{i}", user="amy")

    assert len(gap_log._seen) <= gap_log.DEDUPE_MAX
    assert gap_log.pending() == gap_log.DEDUPE_MAX + 100, "去重集合满了丢最旧的，不影响记录本身"
    # 最旧的被挤掉了：同一个人再搜它会再计一次（有损的去重，不是错误）
    before = gap_log.pending()
    _observe("词0", user="amy")
    assert gap_log.pending() == before  # 键已在缓冲里，只是 n 加一
    assert gap_log._buffer[("query", "词0", "2026-11-12")][0] == 2


# ── 落盘 ─────────────────────────────────────────────────────────


def test_flush_inserts_then_accumulates(conn):
    _observe(now=T0, user=None)
    _observe(now=T0 + datetime.timedelta(minutes=5), user=None)
    assert gap_log.flush(conn, now=T0) == 1
    row = _rows(conn)[("query", "退款对账")]
    assert (row["n"], row["days"]) == (2, 1)
    assert row["first_at"] == row["last_at"] == "2026-11-12T10:05:00+08:00", "新行的两个时间都取缓冲里最近一次"

    _observe(now=T0 + HOUR, user=None)  # 同一天再来一次
    assert gap_log.flush(conn, now=T0 + HOUR) == 1
    row = _rows(conn)[("query", "退款对账")]
    assert (row["n"], row["days"]) == (3, 1), "同一天 days 不变"
    assert row["first_at"] == "2026-11-12T10:05:00+08:00"
    assert row["last_at"] == "2026-11-12T11:00:00+08:00"

    _observe(now=T0 + DAY, user=None)  # 隔天
    assert gap_log.flush(conn, now=T0 + DAY) == 1
    row = _rows(conn)[("query", "退款对账")]
    assert (row["n"], row["days"]) == (4, 2)
    assert row["last_at"] == "2026-11-13T10:00:00+08:00"


def test_flush_counts_each_new_day_once_even_within_one_batch(conn):
    late = datetime.datetime(2026, 11, 12, 23, 59, tzinfo=CST)
    _observe(now=late, user=None)
    _observe(now=late + datetime.timedelta(minutes=2), user=None)  # 过了零点：另一个键
    _observe(now=late + datetime.timedelta(minutes=3), user=None)

    gap_log.flush(conn, now=late)
    row = _rows(conn)[("query", "退款对账")]
    assert (row["n"], row["days"]) == (3, 2)
    assert row["first_at"] == "2026-11-12T23:59:00+08:00"
    assert row["last_at"] == "2026-11-13T00:02:00+08:00"


def test_buffer_day_is_the_beijing_date_whatever_the_zone_of_now(conn):
    utc = datetime.timezone.utc
    _observe(now=datetime.datetime(2026, 11, 12, 17, 0, tzinfo=utc), user=None)  # 北京时间 11-13 01:00

    gap_log.flush(conn, now=T0)
    assert _rows(conn)[("query", "退款对账")]["last_at"] == "2026-11-13T01:00:00+08:00"
    assert list(gap_log._buffer) == []


def test_flush_merges_channels_in_fixed_order(conn):
    _observe(channel="问答", user=None)
    _observe(channel="mcp", user=None)
    _observe(channel="网页", user=None)
    _observe(channel="mcp", user=None)
    gap_log.flush(conn, now=T0)
    assert _rows(conn)[("query", "退款对账")]["channels"] == "网页,mcp,问答"

    _observe("别的词", channel="问答", user=None)
    gap_log.flush(conn, now=T0)
    _observe("别的词", channel="网页", user=None)  # 库里已经有「问答」：取并集，网页排前面
    gap_log.flush(conn, now=T0)
    assert _rows(conn)[("query", "别的词")]["channels"] == "网页,问答"


def test_flush_failure_puts_batch_back_without_double_count(tmp_path):
    db = tmp_path / "i.db"
    c = connect(db)
    init_schema(c)
    _observe(user=None)
    _observe(user=None)
    _observe("另一个词", channel="mcp", user=None)

    blocker = connect(db)
    blocker.execute("BEGIN IMMEDIATE")  # 占住写锁：重建索引期间别的连接看到的就是这个局面
    flusher = _impatient(db)
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            gap_log.flush(flusher, now=T0)
        assert not flusher.in_transaction
        assert gap_log.pending() == 2, "失败的这批并回缓冲"
        _observe(user=None)  # 失败之后又来一次：照常进缓冲
        assert gap_log.pending() == 2
    finally:
        blocker.rollback()
        blocker.close()

    assert gap_log.flush(flusher, now=T0) == 2
    flusher.close()
    rows = _rows(c)
    assert rows[("query", "退款对账")]["n"] == 3, "恰好 = 总次数，不多不少"
    assert rows[("query", "另一个词")]["channels"] == "mcp"
    assert gap_log.pending() == 0


def test_records_arriving_during_a_failed_flush_are_added_to_the_batch_not_overwritten(conn, monkeypatch):
    """落盘进行中（快照已经换出缓冲）又来了记录，然后这次落盘失败：并回时只能累加，不能让快照盖掉新来的。

    上一条测的是「失败之后」才来的记录，那时缓冲里只有并回的数据，没有任何东西交错。这里在事务里、
    快照换出之后，对**同一个键**和**新键**各记一笔，再让这一批失败。
    """
    _observe("同一个词", channel="网页", user=None, now=T0)
    _observe("同一个词", channel="网页", user=None, now=T0)  # 快照里 n = 2，最近一次 10:00
    _observe("早一点的词", channel="网页", user=None, now=T0 + 10 * MINUTE)  # 快照里最近一次 10:10
    real_merge = gap_log._merge

    def merge_then_fail(c, snapshot):
        assert gap_log.pending() == 0, "快照已经换出缓冲：这时来的记录进的是新缓冲"
        _observe("同一个词", channel="mcp", user=None, now=T0 + 5 * MINUTE)  # 同键，比快照的最近一次晚
        _observe("早一点的词", channel="mcp", user=None, now=T0)  # 同键，比快照的最近一次早
        _observe("新来的词", channel="问答", user=None, now=T0)  # 新键
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(gap_log, "_merge", merge_then_fail)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        gap_log.flush(conn, now=T0)

    assert not conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM kb_gap").fetchone()[0] == 0
    assert gap_log.pending() == 3
    slot = gap_log._buffer[("query", "同一个词", "2026-11-12")]
    assert (slot[0], slot[1], slot[2]) == (3, {"网页", "mcp"}, T0 + 5 * MINUTE), "快照 2 次 + 期间 1 次，渠道并集"
    assert gap_log._buffer[("query", "早一点的词", "2026-11-12")][2] == T0 + 10 * MINUTE, "最近一次取较晚的"

    monkeypatch.setattr(gap_log, "_merge", real_merge)
    assert gap_log.flush(conn, now=T0) == 3
    rows = _rows(conn)
    same = rows[("query", "同一个词")]
    assert (same["n"], same["channels"], same["last_at"]) == (3, "网页,mcp", "2026-11-12T10:05:00+08:00")
    early = rows[("query", "早一点的词")]
    assert (early["n"], early["channels"], early["last_at"]) == (2, "网页,mcp", "2026-11-12T10:10:00+08:00")
    fresh = rows[("query", "新来的词")]
    assert (fresh["n"], fresh["channels"]) == (1, "问答")
    assert gap_log.pending() == 0


def test_flush_is_all_or_nothing(conn):
    _observe("甲", user=None)
    _observe("乙", user=None)
    conn.execute(  # 第二行必定写不进去：甲已经插进去了，要靠回滚才能不留
        "CREATE TRIGGER boom BEFORE INSERT ON kb_gap WHEN NEW.text = '乙' "
        "BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )

    with pytest.raises(sqlite3.DatabaseError, match="boom"):
        gap_log.flush(conn, now=T0)

    assert not conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM kb_gap").fetchone()[0] == 0, "一个事务：甲也不留"
    assert gap_log.pending() == 2


def test_flush_empty_buffer_opens_no_transaction(tmp_path):
    db = tmp_path / "i.db"
    c = connect(db)
    init_schema(c)
    set_meta(c, gap_log.META_CLEANUP_DAY, "2026-11-12")  # 今天已经清过了
    blocker = connect(db)
    blocker.execute("BEGIN IMMEDIATE")
    flusher = _impatient(db)
    try:
        # 要是开了事务，BEGIN IMMEDIATE 会撞上这把锁抛 database is locked
        assert gap_log.flush(flusher, now=T0) == 0
        assert not flusher.in_transaction
    finally:
        blocker.rollback()
        blocker.close()
        flusher.close()


def test_dismissed_and_tracked_rows_accumulate_but_keep_status(conn):
    _seed(conn, "query", "已忽略", n=3, days=2, status="dismissed", note="别的系统的词", handled_by="henry",
          handled_at="2026-11-01T09:00:00+08:00")
    _seed(conn, "term", "已转贡献", n=5, days=3, status="tracked", contribution_id=42, channels="mcp")
    _observe("已忽略", user=None, now=T0 + DAY)
    _observe("已转贡献", count=2, match="subset", dropped=("已转贡献",), channel="问答", user=None)

    assert gap_log.flush(conn, now=T0) == 2
    rows = _rows(conn)
    ignored = rows[("query", "已忽略")]
    assert (ignored["n"], ignored["days"], ignored["status"]) == (4, 3, "dismissed")
    assert (ignored["note"], ignored["handled_by"], ignored["handled_at"]) == (
        "别的系统的词", "henry", "2026-11-01T09:00:00+08:00",
    )
    tracked = rows[("term", "已转贡献")]
    assert (tracked["n"], tracked["days"], tracked["status"], tracked["contribution_id"]) == (6, 3, "tracked", 42)
    assert tracked["channels"] == "mcp,问答"


def test_table_has_no_user_column(conn):
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(kb_gap)")}
    assert cols == {
        "id", "kind", "text", "n", "days", "channels", "first_at", "last_at", "status", "contribution_id",
        "note", "handled_by", "handled_at",
    }


def test_the_buffer_holds_no_user(conn):
    _observe("退款对账", user="who-searched-zz9")
    _observe("别的", count=2, match="subset", dropped=("别的",), user="who-searched-zz9")

    assert "who-searched-zz9" not in repr(gap_log._buffer)
    gap_log.flush(conn, now=T0)
    dump = [tuple(r) for r in conn.execute("SELECT * FROM kb_gap")]
    assert "who-searched-zz9" not in repr(dump)


def test_flush_is_registered_with_usage_stats():
    assert gap_log.flush in usage_stats.FLUSHERS
    assert usage_stats.FLUSHERS.count(gap_log.flush) == 1


def test_usage_stats_flush_all_lands_the_gaps(conn):
    _observe(user=None, now=datetime.datetime.now(CST))

    out = usage_stats.flush_all(conn)

    assert out["errors"] == 0 and out["extra"] >= 1
    assert ("query", "退款对账") in _rows(conn)


# ── 清理 ─────────────────────────────────────────────────────────


def test_cleanup_drops_stale_singletons_only(conn):
    _seed(conn, "query", "三十一天前", n=1, last_at=T0 - 31 * DAY)
    _seed(conn, "query", "二十九天前", n=1, last_at=T0 - 29 * DAY)
    _seed(conn, "query", "搜过两次", n=2, last_at=T0 - 60 * DAY)
    _seed(conn, "query", "忽略的单次", n=1, last_at=T0 - 60 * DAY, status="dismissed")
    _seed(conn, "term", "转了贡献的单次", n=1, last_at=T0 - 60 * DAY, status="tracked")

    assert gap_log.cleanup(conn, now=T0) == 1
    assert {text for _, text in _rows(conn)} == {"二十九天前", "搜过两次", "忽略的单次", "转了贡献的单次"}
    assert not conn.in_transaction


def test_cleanup_caps_open_rows_lowest_n_oldest_first(conn, monkeypatch):
    monkeypatch.setattr(gap_log, "MAX_OPEN", 3)
    # 都不是「超过 30 天的单次」，只有数量上限在起作用
    _seed(conn, "query", "n=5 最新", n=5, last_at=T0)
    _seed(conn, "query", "n=5 较旧", n=5, last_at=T0 - 2 * DAY)
    _seed(conn, "query", "n=3", n=3, last_at=T0 - 5 * DAY)
    _seed(conn, "query", "n=2 较新", n=2, last_at=T0 - 1 * DAY)
    _seed(conn, "query", "n=2 较旧", n=2, last_at=T0 - 3 * DAY)
    _seed(conn, "query", "已忽略不算数", n=1, last_at=T0 - 10 * DAY, status="dismissed")

    assert gap_log.cleanup(conn, now=T0) == 2
    assert {text for _, text in _rows(conn)} == {"n=5 最新", "n=5 较旧", "n=3", "已忽略不算数"}, (
        "open 行剩 3 个：n 最大的；dismissed 不占名额也不删"
    )


def test_cleanup_runs_once_a_day_via_flush(conn):
    _seed(conn, "query", "陈年单次", n=1, last_at=T0 - 40 * DAY)

    gap_log.flush(conn, now=T0)  # 缓冲是空的，但今天还没清过：照样清
    assert ("query", "陈年单次") not in _rows(conn)
    assert get_meta(conn, gap_log.META_CLEANUP_DAY) == "2026-11-12"

    _seed(conn, "query", "又一个陈年单次", n=1, last_at=T0 - 40 * DAY)
    _observe("今天的词", user=None)
    gap_log.flush(conn, now=T0 + HOUR)  # 同一天第二次：不清
    assert ("query", "又一个陈年单次") in _rows(conn)

    gap_log.flush(conn, now=T0 + DAY)  # 隔天：清
    assert ("query", "又一个陈年单次") not in _rows(conn)
    assert get_meta(conn, gap_log.META_CLEANUP_DAY) == "2026-11-13"


def test_a_failing_daily_cleanup_does_not_hide_the_merge(conn, monkeypatch):
    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(gap_log, "cleanup", boom)
    _observe(user=None)

    assert gap_log.flush(conn, now=T0) == 1, "合并已经提交了：清理失败只记日志，明天（下一次）再来"
    assert ("query", "退款对账") in _rows(conn)
    assert get_meta(conn, gap_log.META_CLEANUP_DAY) is None
    assert not conn.in_transaction


# ── 只改内存、永不抛 ─────────────────────────────────────────────


def test_observe_never_raises_on_garbage():
    gap_log.observe(query=123, count="x", match=None, dropped=None, user=object(), channel=None)
    gap_log.observe(query={"a": 1}, count=0, match="any", dropped=5, user=[1], channel=3, now="昨天")
    gap_log.observe(query="词", count=3, match="subset", dropped=[None, 7, ["x"]], user={}, channel="a,b")
    gap_log.observe(query="词", count=None, match="subset", dropped=("甲",), user="amy", channel="网页")
    gap_log.observe(query="词" * 500, count=0, match="all", dropped=(), user="amy", channel="网页",
                    now=datetime.datetime(2026, 1, 1))  # 没带时区
    # 到这里没抛就行；记没记不是这条要钉的


def test_reset_clears_buffer_and_dedupe_set():
    _observe()
    assert gap_log.pending() == 1 and gap_log._seen

    gap_log.reset()

    assert gap_log.pending() == 0 and not gap_log._seen
    _observe()  # 去重集合也清了：同一个人同一条再来，照记
    assert gap_log.pending() == 1


# ── forget：删除一行时连缓冲里没落盘的那份一起忘掉 ─────────────────


def test_forget_drops_buffer_entries_for_every_day_and_dedupe_entries_for_every_user(conn):
    _observe("手机号 13800000000", user="amy", now=T0)
    _observe("手机号 13800000000", user="bob", now=T0 + DAY)  # 另一天、另一个人：缓冲里是两个键
    _observe("别的词", user="amy", now=T0)
    _observe("别的词", user="cat", now=T0, count=3, match="subset", dropped=["别的词"])  # term 种类、同文本
    assert gap_log.pending() == 4

    gap_log.forget("query", "手机号 13800000000")

    assert gap_log.pending() == 2  # 另一个词的 query 与 term 都还在
    assert gap_log.flush(conn, now=T0 + DAY) == 2
    assert set(_rows(conn)) == {("query", "别的词"), ("term", "别的词")}
    # 去重集合里这条词的登记（任何用户）也清了：他们再搜照记，不会被「一小时内记过」吞掉
    assert not [k for k in gap_log._seen if k[1:] == ("query", "手机号 13800000000")]
    _observe("手机号 13800000000", user="amy", now=T0 + MINUTE)
    _observe("手机号 13800000000", user="bob", now=T0 + MINUTE)
    assert gap_log.pending() == 1
    assert gap_log.flush(conn, now=T0 + 2 * MINUTE) == 1
    assert _rows(conn)[("query", "手机号 13800000000")]["n"] == 2


def test_forget_matches_kind_and_text_exactly():
    _observe("词甲", user="amy")
    _observe("词甲", user="amy", count=2, match="subset", dropped=["词甲"])
    assert gap_log.pending() == 2

    gap_log.forget("term", "词甲")
    assert [k[:2] for k in gap_log._buffer] == [("query", "词甲")]
    gap_log.forget("query", "词")  # 前缀不算
    gap_log.forget("query", "词甲 ")  # 不替调用方规范化：行里存的本来就是规范化后的
    assert gap_log.pending() == 1


def test_forget_of_something_absent_is_a_noop(conn):
    _observe("在的词", user="amy")
    before = (dict(gap_log._buffer), dict(gap_log._seen))

    gap_log.forget("query", "不在的词")
    gap_log.forget("term", "在的词")

    assert (dict(gap_log._buffer), dict(gap_log._seen)) == before
    gap_log.reset()
    gap_log.forget("query", "什么都没有")  # 空缓冲也不抛
    assert gap_log.pending() == 0


def test_forget_never_raises_on_garbage():
    _observe("在的词", user="amy")
    for kind, text in ((None, None), (1, 2), ([], {}), ("query", None), (object(), "x")):
        gap_log.forget(kind, text)  # type: ignore[arg-type]
    assert gap_log.pending() == 1


# ── forget 与落盘的竞态：快照已换出缓冲时 forget 不能落空 ──────────────
#
# 写锁被占时，flush 拿着快照在 BEGIN IMMEDIATE 上最多等 busy timeout（约一秒）：这期间 forget 在缓冲里找不到
# 那个词（快照已经换走），随后排在锁后面的 DELETE 把行删了，下一步落盘却把快照并进去、行就回来了。
# 墓碑就是堵这个口子：forget 在「有一批在途」时多记一笔，落盘的并入与失败后的并回都跳过在**换出快照之后**
# 才被 forget 的键；批次一结束（提交或并回完）墓碑就清掉。

WORD = "手机号 13800000000"


def _before_transaction(monkeypatch, hook):
    """让落盘卡在「快照已换出缓冲、写事务还没开」：第一次进写事务之前先跑 ``hook``（嵌套的 flush 不再触发）。"""
    real = gap_log._in_write_transaction
    started = []

    def wrapper(c, work):
        if not started:
            started.append(True)
            hook()
        return real(c, work)

    monkeypatch.setattr(gap_log, "_in_write_transaction", wrapper)


def _locked_db(tmp_path):
    """一个库、一个占着写锁的连接、一个只等 50 毫秒的落盘连接。"""
    db = tmp_path / "race.db"
    c = connect(db)
    init_schema(c)
    blocker = connect(db)
    return c, blocker, _impatient(db)


def test_a_forget_while_the_batch_is_out_is_not_undone_by_the_merge(conn, monkeypatch):
    _observe(WORD, user="amy")
    gap_log.flush(conn, now=T0)  # 库里已经有这一行
    _observe(WORD, user="bob")  # 另一个人又搜了一次：只在缓冲里
    _observe("无关的词", user="bob")

    def forget_and_delete():
        assert gap_log.pending() == 0, "快照已经换出缓冲：这时 forget 在缓冲里找不到任何东西"
        gap_log.forget("query", WORD)
        conn.execute("DELETE FROM kb_gap WHERE kind = 'query' AND text = ?", (WORD,))  # 管理端的 DELETE

    _before_transaction(monkeypatch, forget_and_delete)
    assert gap_log.flush(conn, now=T0) == 1, "被忘掉的键没并，只数真正并进去的"

    assert {text: r["n"] for (_, text), r in _rows(conn).items()} == {"无关的词": 1}, "行没有被重建，别的词恰好一次"
    assert gap_log.pending() == 0
    assert not gap_log._tombstones, "批次结束，墓碑清掉"


def test_a_forget_while_a_failing_batch_is_out_is_not_put_back(tmp_path, monkeypatch):
    c, blocker, flusher = _locked_db(tmp_path)
    _observe(WORD, user="amy")
    _observe("无关的词", user="amy")
    blocker.execute("BEGIN IMMEDIATE")  # 占住写锁：落盘在 BEGIN IMMEDIATE 上等不到
    _before_transaction(monkeypatch, lambda: gap_log.forget("query", WORD))
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            gap_log.flush(flusher, now=T0)
        assert [k[:2] for k in gap_log._buffer] == [("query", "无关的词")], "并回时跳过被忘掉的词，别的词照常并回"
        assert gap_log._buffer[("query", "无关的词", "2026-11-12")][0] == 1
        assert not gap_log._tombstones, "失败并回之后墓碑也清掉"
    finally:
        blocker.rollback()
        blocker.close()

    assert gap_log.flush(flusher, now=T0) == 1
    flusher.close()
    assert list(_rows(c)) == [("query", "无关的词")]


def test_an_observation_after_a_forget_is_a_genuine_new_record(conn, monkeypatch):
    _observe(WORD, user="amy")
    _observe(WORD, user="bob")  # 快照里 n = 2

    def forget_then_search_again():
        gap_log.forget("query", WORD)
        _observe(WORD, user="carol", channel="mcp")  # forget 之后的新观察（同一个词）

    _before_transaction(monkeypatch, forget_then_search_again)
    assert gap_log.flush(conn, now=T0) == 0, "快照里的那份在 forget 之前，整份丢掉"
    assert not _rows(conn)
    assert gap_log.pending() == 1, "新观察在新缓冲里，没被墓碑拦"

    assert gap_log.flush(conn, now=T0) == 1
    row = _rows(conn)[("query", WORD)]
    assert (row["n"], row["channels"]) == (1, "mcp"), "只有 forget 之后的这一次，不带旧计数"


def test_a_failed_flush_does_not_fold_the_old_count_into_a_post_forget_observation(tmp_path, monkeypatch):
    c, blocker, flusher = _locked_db(tmp_path)
    _observe(WORD, user="amy", channel="网页")
    _observe(WORD, user="bob", channel="网页")  # 快照里 n = 2

    def forget_then_search_again():
        gap_log.forget("query", WORD)
        _observe(WORD, user="carol", channel="mcp")

    blocker.execute("BEGIN IMMEDIATE")
    _before_transaction(monkeypatch, forget_then_search_again)
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            gap_log.flush(flusher, now=T0)
        slot = gap_log._buffer[("query", WORD, "2026-11-12")]
        assert (slot[0], slot[1]) == (1, {"mcp"}), "并回时旧快照里的这个词不能复活、不能把旧次数与渠道并进新观察"
    finally:
        blocker.rollback()
        blocker.close()

    assert gap_log.flush(flusher, now=T0) == 1
    flusher.close()
    row = _rows(c)[("query", WORD)]
    assert (row["n"], row["channels"]) == (1, "mcp")


def test_overlapping_flushes_each_honour_the_forgets_made_after_their_own_snapshot(conn, monkeypatch):
    """第一批卡着、forget、再搜一次、第二批整个跑完——第一批这时才继续：它的旧快照仍要被拦，第二批的新观察要并进去。"""
    _observe(WORD, user="amy")
    _observe(WORD, user="bob")

    def forget_search_and_run_a_second_flush():
        gap_log.forget("query", WORD)
        _observe(WORD, user="carol")
        assert gap_log.flush(conn, now=T0) == 1  # 第二批：只含 forget 之后的那一次
        assert gap_log._tombstones, "第一批还没结束，墓碑不能被第二批的收尾清掉"

    _before_transaction(monkeypatch, forget_search_and_run_a_second_flush)
    assert gap_log.flush(conn, now=T0) == 0

    assert _rows(conn)[("query", WORD)]["n"] == 1, "恰好是 forget 之后的一次：不丢、不把旧快照的两次并进来"
    assert not gap_log._tombstones and not gap_log._inflight


def test_a_forget_made_while_the_batch_is_merging_does_not_block_or_leak(conn, monkeypatch):
    """forget 落在事务里（墓碑已经读过了）：这一批本来就在写事务里，随后管理端的 DELETE 要等锁、排在提交之后，行照样被删掉。"""
    _observe(WORD, user="amy")
    real_merge = gap_log._merge

    def forget_during_merge(c, snapshot):
        gap_log.forget("query", WORD)
        real_merge(c, snapshot)

    monkeypatch.setattr(gap_log, "_merge", forget_during_merge)
    assert gap_log.flush(conn, now=T0) == 1
    assert ("query", WORD) in _rows(conn)
    assert not gap_log._tombstones

    conn.execute("DELETE FROM kb_gap WHERE kind = 'query' AND text = ?", (WORD,))  # forget 之后的 DELETE
    assert gap_log.flush(conn, now=T0) == 0
    assert not _rows(conn), "没有任何东西把行重建出来"


def test_a_tombstone_exists_only_while_a_batch_is_out(conn, monkeypatch):
    gap_log.forget("query", WORD)  # 没有任何批次在途：缓冲里的已经删了，没有什么需要拦
    assert not gap_log._tombstones and not gap_log._inflight

    _observe("别的词", user="amy")
    seen = []

    def forget_mid_flush():
        assert len(gap_log._inflight) == 1
        gap_log.forget("query", WORD)
        gap_log.forget("term", "另一个词")
        seen.append(set(gap_log._tombstones))

    _before_transaction(monkeypatch, forget_mid_flush)
    gap_log.flush(conn, now=T0)

    assert seen == [{("query", WORD), ("term", "另一个词")}]
    assert not gap_log._tombstones and not gap_log._inflight
    assert gap_log.flush(conn, now=T0) == 0  # 空缓冲不登记在途批次
    assert not gap_log._inflight


def test_reset_clears_the_tombstones(conn, monkeypatch):
    _observe("别的词", user="amy")
    leftover = []

    def forget_then_reset():
        gap_log.forget("query", WORD)
        assert gap_log._tombstones
        gap_log.reset()
        leftover.append(dict(gap_log._tombstones))

    _before_transaction(monkeypatch, forget_then_reset)
    gap_log.flush(conn, now=T0)  # reset 清了缓冲之外的东西，批次自己照样收尾
    assert leftover == [{}]
    assert not gap_log._tombstones and not gap_log._inflight
