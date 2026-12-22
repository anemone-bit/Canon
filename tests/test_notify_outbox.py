"""待发队列（任务 1）：入队幂等、退避到 failed、到点才出队、重试、清理、统计。"""

from __future__ import annotations

import datetime
import sqlite3

import pytest

from canon.core.audit import CST
from canon.notify import outbox

T0 = datetime.datetime(2026, 11, 12, 10, 0, 0, tzinfo=CST)


def _iso(dt: datetime.datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _add(conn, key="k1", *, now=T0, **kw) -> int:
    args = dict(
        channel="group", kind="contribution_pending", subject_kind="contribution", subject_id=1,
        payload={"id": 1}, dedup_key=key, now=now,
    )
    args.update(kw)
    nid = outbox.enqueue(conn, **args)
    assert nid is not None
    return nid


def _row(conn, nid):
    return conn.execute("SELECT * FROM notification WHERE id = ?", (nid,)).fetchone()


def test_notification_is_a_persistent_table():
    from canon.core.db import _PERSISTENT_TABLES

    assert "notification" in _PERSISTENT_TABLES


def test_the_table_has_the_expected_columns(conn):
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(notification)")}
    assert cols == {
        "id", "created_at", "channel", "recipient", "kind", "subject_kind", "subject_id", "payload",
        "dedup_key", "status", "attempts", "next_try_at", "sent_at", "error",
    }


def test_enqueue_is_idempotent_on_dedup_key(conn):
    first = outbox.enqueue(
        conn, channel="group", kind="contribution_pending", subject_kind="contribution", subject_id=7,
        payload={"id": 7}, dedup_key="ce:1:group:", now=T0,
    )
    again = outbox.enqueue(
        conn, channel="group", kind="contribution_pending", subject_kind="contribution", subject_id=7,
        payload={"id": 7}, dedup_key="ce:1:group:", now=T0,
    )
    assert isinstance(first, int) and again is None
    assert conn.execute("SELECT count(*) FROM notification").fetchone()[0] == 1


def test_a_new_row_is_pending_and_due_immediately(conn):
    nid = _add(conn, payload={"id": 7, "author": "张三"})
    n = outbox.get(conn, nid)
    assert (n.status, n.attempts, n.sent_at, n.error) == ("pending", 0, None, None)
    assert n.next_try_at == _iso(T0) and n.created_at == _iso(T0)
    assert n.payload == {"id": 7, "author": "张三"}, "中文原样存，不转义"
    assert "张三" in _row(conn, nid)["payload"]
    assert n.recipient == "" and n.subject_kind == "contribution" and n.subject_id == 1


def test_a_skip_reason_goes_straight_to_skipped(conn):
    nid = _add(conn, "k-skip", skip="通知机器人没配")
    n = outbox.get(conn, nid)
    assert (n.status, n.error, n.next_try_at, n.recipient) == ("skipped", "通知机器人没配", None, "")
    assert outbox.due(conn, now=T0 + datetime.timedelta(days=1)) == [], "skipped 不会出队"


def test_a_duplicate_with_a_skip_reason_is_still_ignored(conn):
    _add(conn, "same")
    assert outbox.enqueue(
        conn, channel="group", kind="x", subject_kind="contribution", subject_id=1, payload={},
        dedup_key="same", skip="随便", now=T0,
    ) is None


def test_a_bad_channel_is_an_error_not_a_silent_no_op(conn):
    with pytest.raises(sqlite3.IntegrityError):
        outbox.enqueue(
            conn, channel="nope", kind="x", subject_kind="contribution", subject_id=1, payload={},
            dedup_key="bad", now=T0,
        )


def test_backoff_then_failed_on_fifth(conn):
    nid = _add(conn)
    expected = (60, 300, 1800, 7200)
    assert outbox.BACKOFF == expected and outbox.MAX_ATTEMPTS == 5
    for i, wait in enumerate(expected, start=1):
        now = T0 + datetime.timedelta(minutes=10 * i)
        assert outbox.mark_error(conn, nid, f"boom {i}", now=now) == "pending"
        n = outbox.get(conn, nid)
        assert n.attempts == i and n.status == "pending" and n.error == f"boom {i}"
        assert n.next_try_at == _iso(now + datetime.timedelta(seconds=wait))
    now = T0 + datetime.timedelta(hours=5)
    assert outbox.mark_error(conn, nid, "boom 5", now=now) == "failed"
    n = outbox.get(conn, nid)
    assert (n.status, n.attempts, n.error, n.next_try_at) == ("failed", 5, "boom 5", None)
    assert outbox.due(conn, now=now + datetime.timedelta(days=30)) == [], "failed 不再重试"


def test_mark_error_on_a_missing_row_is_loud(conn):
    with pytest.raises(KeyError):
        outbox.mark_error(conn, 999, "x", now=T0)


def test_mark_error_clips_a_huge_message(conn):
    nid = _add(conn)
    outbox.mark_error(conn, nid, "x" * 5000, now=T0)
    assert len(outbox.get(conn, nid).error) <= outbox.ERROR_MAX == 300


def test_mark_sent_and_mark_skipped(conn):
    a, b = _add(conn, "a"), _add(conn, "b")
    outbox.mark_error(conn, a, "earlier failure", now=T0)
    outbox.mark_sent(conn, a, now=T0 + datetime.timedelta(minutes=2))
    outbox.mark_skipped(conn, b, "状态已变")
    sent, skipped = outbox.get(conn, a), outbox.get(conn, b)
    assert (sent.status, sent.sent_at, sent.next_try_at, sent.error) == (
        "sent", _iso(T0 + datetime.timedelta(minutes=2)), None, None,
    )
    assert (skipped.status, skipped.error, skipped.next_try_at, skipped.sent_at) == ("skipped", "状态已变", None, None)


def test_due_respects_next_try_at(conn):
    a = _add(conn, "a")
    b = _add(conn, "b")
    c = _add(conn, "c")
    outbox.mark_error(conn, b, "later", now=T0)  # b 推到 T0+60s
    outbox.mark_sent(conn, c, now=T0)
    assert [n.id for n in outbox.due(conn, now=T0)] == [a]
    assert [n.id for n in outbox.due(conn, now=T0 + datetime.timedelta(seconds=59))] == [a]
    assert [n.id for n in outbox.due(conn, now=T0 + datetime.timedelta(seconds=60))] == [a, b], "到点即出，按 id"


def test_lease_pushes_pending_rows_out_of_due_for_a_while(conn):
    a, b, c = _add(conn, "a"), _add(conn, "b"), _add(conn, "c")
    outbox.mark_sent(conn, c, now=T0)
    outbox.lease(conn, [a, c], now=T0)  # 默认 60 秒；已 sent 的不动
    assert outbox.get(conn, a).next_try_at == _iso(T0 + datetime.timedelta(seconds=60))
    assert outbox.get(conn, a).status == "pending" and outbox.get(conn, a).attempts == 0
    assert outbox.get(conn, c).status == "sent" and outbox.get(conn, c).next_try_at is None
    assert [n.id for n in outbox.due(conn, now=T0 + datetime.timedelta(seconds=59))] == [b]
    assert [n.id for n in outbox.due(conn, now=T0 + datetime.timedelta(seconds=60))] == [a, b], "租约到期又能取到"
    outbox.lease(conn, [b], now=T0, seconds=300)
    assert outbox.get(conn, b).next_try_at == _iso(T0 + datetime.timedelta(seconds=300))
    outbox.lease(conn, [], now=T0)  # 空列表什么也不做、不报错


def test_due_limit(conn):
    ids = [_add(conn, f"k{i}") for i in range(5)]
    assert [n.id for n in outbox.due(conn, now=T0, limit=3)] == ids[:3]


def test_get_missing_is_none(conn):
    assert outbox.get(conn, 12345) is None


def test_retry_resets_failed(conn):
    nid = _add(conn)
    for _ in range(5):
        outbox.mark_error(conn, nid, "boom", now=T0)
    assert outbox.get(conn, nid).status == "failed"
    later = T0 + datetime.timedelta(hours=1)
    assert outbox.retry(conn, nid, now=later) is True
    n = outbox.get(conn, nid)
    assert (n.status, n.attempts, n.next_try_at) == ("pending", 0, _iso(later))
    assert [x.id for x in outbox.due(conn, now=later)] == [nid]


def test_retry_also_revives_skipped(conn):
    nid = _add(conn, skip="通知机器人没配")
    assert outbox.retry(conn, nid, now=T0) is True
    assert outbox.get(conn, nid).status == "pending"


def test_retry_leaves_pending_and_sent_alone_and_reports_missing(conn):
    a, b = _add(conn, "a"), _add(conn, "b")
    outbox.mark_sent(conn, b, now=T0)
    assert outbox.retry(conn, a, now=T0) is False, "pending 不用重试"
    assert outbox.retry(conn, b, now=T0) is False, "已发出去的不能重发"
    assert outbox.get(conn, b).status == "sent"
    assert outbox.retry(conn, 999, now=T0) is False


def test_list_rows_newest_first_and_filtered(conn):
    a, b, c = _add(conn, "a"), _add(conn, "b"), _add(conn, "c")
    for _ in range(5):
        outbox.mark_error(conn, b, "boom", now=T0)
    assert [n.id for n in outbox.list_rows(conn)] == [c, b, a]
    assert [n.id for n in outbox.list_rows(conn, status="failed")] == [b]
    assert [n.id for n in outbox.list_rows(conn, limit=2)] == [c, b]
    assert outbox.list_rows(conn, status="sent") == []


def test_purge_keeps_recent(conn):
    now = T0
    day = datetime.timedelta(days=1)

    def aged(key, days, finish):
        nid = _add(conn, key, now=now - days * day)
        finish(nid, now - days * day)
        return nid

    def sent(nid, at):
        outbox.mark_sent(conn, nid, now=at)

    def skipped(nid, at):
        outbox.mark_skipped(conn, nid, "状态已变")

    def failed(nid, at):
        for _ in range(5):
            outbox.mark_error(conn, nid, "boom", now=at)

    def pending(nid, at):
        pass

    gone = [aged("s31", 31, sent), aged("k31", 31, skipped), aged("f91", 91, failed)]
    kept = [
        aged("s29", 29, sent), aged("k29", 29, skipped), aged("f89", 89, failed),
        aged("f31", 31, failed),  # failed 留 90 天，31 天前的还在
        aged("p200", 200, pending),  # pending 永不删
    ]
    assert outbox.purge(conn, now=now) == 3
    left = {r["id"] for r in conn.execute("SELECT id FROM notification")}
    assert left == set(kept) and not (left & set(gone))


def test_purge_on_an_empty_table(conn):
    assert outbox.purge(conn, now=T0) == 0


def test_stats(conn):
    assert outbox.stats(conn) == {"pending": 0, "failed": 0, "last_sent_at": None, "last_error": None}
    a, b, c, d = (_add(conn, k) for k in "abcd")
    outbox.mark_sent(conn, a, now=T0 + datetime.timedelta(minutes=1))
    outbox.mark_sent(conn, b, now=T0 + datetime.timedelta(minutes=5))
    outbox.mark_error(conn, c, "第一次失败", now=T0)  # 仍是 pending，但已经失败过一次
    for _ in range(5):
        outbox.mark_error(conn, d, "彻底失败", now=T0)
    s = outbox.stats(conn)
    assert s["pending"] == 1 and s["failed"] == 1
    assert s["last_sent_at"] == _iso(T0 + datetime.timedelta(minutes=5))
    assert s["last_error"] == "彻底失败", "最近（id 最大）一条失败过的行的原因"
    assert set(s) == {"pending", "failed", "last_sent_at", "last_error"}


def test_stats_does_not_report_skip_reasons_as_errors(conn):
    _add(conn, "a", skip="通知机器人没配")
    assert outbox.stats(conn)["last_error"] is None


def test_stats_error_goes_away_once_the_row_is_sent(conn):
    a = _add(conn)
    outbox.mark_error(conn, a, "超时", now=T0)
    assert outbox.stats(conn)["last_error"] == "超时"
    outbox.mark_sent(conn, a, now=T0 + datetime.timedelta(minutes=2))
    assert outbox.stats(conn)["last_error"] is None


def test_a_row_with_garbled_payload_still_reads(conn):
    nid = _add(conn)
    conn.execute("UPDATE notification SET payload = 'not json' WHERE id = ?", (nid,))
    assert outbox.get(conn, nid).payload == {}
