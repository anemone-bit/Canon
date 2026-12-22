"""每日摘要（任务 3）：窗口、同日只一条、六个数、卡片不带文档名、clock_jobs 各自隔离；认领到期不再有任何提醒。

人物沿用 tests/test_notify_collect.py：zhangsan（qa，提交人）、lisi（dev，program 的写权限者）、boss（admin）。
**所有时间一律注入**，而且是带 CST 时区的 datetime——不依赖真实时钟，也不依赖容器时区。传输函数是假的，不发真请求。
"""

from __future__ import annotations

import dataclasses
import datetime
import json

import pytest

from canon.core.audit import CST, now_iso
from canon.core.config import LarkSettings
from canon.core.db import connect
from canon.identity.access import set_role_write_scopes, viewer_from_db
from canon.identity.users import create_user
from canon.notify import deliver, digest, outbox, render
from canon.writeback import contributions as C
from canon.writeback import proposals as P

HOOK = "https://open.larksuite.com/open-apis/bot/v2/hook/SECRET-TOKEN"
PUBLIC = "https://canon.example"
GROUP_ONLY = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK})
OLD = "# crm · CustomerController"
OK = (200, b'{"code":0,"msg":"success"}')


def at(hour, minute, day=12):
    """2026-11-12 是周四，2026-11-14 是周六。"""
    return datetime.datetime(2026, 11, day, hour, minute, tzinfo=CST)


THU = at(9, 31)
HOUR = datetime.timedelta(hours=1)
DAY = datetime.timedelta(days=1)


class Net:
    def __init__(self):
        self.calls = []

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, body))
        return OK


@pytest.fixture
def kb(wb):
    for name, roles, display in (("zhangsan", ["qa"], "张三"), ("lisi", ["dev"], "李四"), ("boss", ["admin"], "老板")):
        create_user(wb.conn, name, "pw-123456", roles=roles, display_name=display)
    set_role_write_scopes(wb.conn, "dev", [("program", True)])
    return wb


def S(kb, lark=GROUP_ONLY, **overrides):
    return dataclasses.replace(kb.settings, public_url=PUBLIC, lark=lark, **overrides)


def V(kb, name):
    return viewer_from_db(kb.conn, name, write_allowed=True)


def submit(kb, who="zhangsan", now=None, **kw):
    args = dict(type="error", description="标题少了中文名", basename="crm-Customer", quote=OLD)
    args.update(kw)
    return C.submit(kb.conn, kb.settings, V(kb, who), now=now, **args)


def make_todo(kb, claimed_by=None, expires=None, now=THU):
    """一条待修复；给了 ``claimed_by`` 就由他认领，到期时刻直接写成 ``expires``。"""
    c = submit(kb, now=now)
    C.send_to_todo(kb.conn, kb.settings, V(kb, "boss"), c.id, note="要核实", now=now)
    if claimed_by:
        C.claim(kb.conn, kb.settings, V(kb, claimed_by), c.id, now=now)
        kb.conn.execute("UPDATE contribution SET claim_expires_at = ? WHERE id = ?", (now_iso(expires), c.id))
    return c


def rows(kb, **where):
    sql = "SELECT * FROM notification"
    if where:
        sql += " WHERE " + " AND ".join(f"{k} = ?" for k in where)
    return kb.conn.execute(sql + " ORDER BY id", tuple(where.values())).fetchall()


def _one(kb, **where):
    [r] = [outbox._row(r) for r in rows(kb, **where)]
    return r


def _lines(card):
    return card["elements"][0]["text"]["content"].split("\n")


def with_work(kb):
    """摘要有东西可说：一条待审。"""
    return submit(kb, now=THU - HOUR)


# ── 每日摘要：什么时候发 ─────────────────────────────────────────


def test_digest_fires_inside_window_on_weekday(kb):
    s = S(kb)
    with_work(kb)
    assert digest.maybe_enqueue_digest(kb.conn, s, now=THU) is True
    [r] = rows(kb)
    assert (r["channel"], r["kind"], r["subject_kind"], r["status"]) == ("group", "digest", "digest", "pending")
    assert r["dedup_key"] == "digest:2026-11-12"
    assert r["recipient"] == ""
    assert not kb.conn.in_transaction


def test_digest_uses_beijing_time_not_container_tz(kb):
    s = S(kb)
    with_work(kb)
    utc_0135 = datetime.datetime(2026, 11, 12, 1, 35, tzinfo=datetime.timezone.utc)  # = 北京 09:35
    assert digest.maybe_enqueue_digest(kb.conn, s, now=utc_0135) is True
    assert rows(kb)[0]["dedup_key"] == "digest:2026-11-12"
    # 同一个 UTC 时刻的「日期」若按 UTC 算会差一天：UTC 周五 17:00 = 北京周六 01:00，不发
    utc_friday_evening = datetime.datetime(2026, 11, 13, 17, 0, tzinfo=datetime.timezone.utc)
    assert digest.maybe_enqueue_digest(kb.conn, s, now=utc_friday_evening) is False


def test_a_naive_now_is_taken_as_beijing_wall_time(kb):
    s = S(kb)
    with_work(kb)
    assert digest.maybe_enqueue_digest(kb.conn, s, now=datetime.datetime(2026, 11, 12, 9, 31)) is True


def test_digest_not_on_weekend(kb):
    s = S(kb)
    with_work(kb)
    for day in (14, 15):  # 周六、周日
        assert digest.maybe_enqueue_digest(kb.conn, s, now=at(9, 31, day)) is False
    assert rows(kb) == []
    assert digest.maybe_enqueue_digest(kb.conn, s, now=at(9, 31, 13)) is True, "周五照发"


def test_digest_not_outside_window(kb):
    s = S(kb)
    with_work(kb)
    assert digest.maybe_enqueue_digest(kb.conn, s, now=at(9, 29)) is False
    assert digest.maybe_enqueue_digest(kb.conn, s, now=at(10, 31)) is False
    assert digest.maybe_enqueue_digest(kb.conn, s, now=at(10, 30)) is False, "窗口是 [09:30, 10:30)，右边不含"
    assert rows(kb) == []
    assert digest.maybe_enqueue_digest(kb.conn, s, now=at(10, 29)) is True, "worker 晚起一小时之内仍补发"


def test_digest_window_starts_exactly_at_digest_at(kb):
    s = S(kb, notify_digest_at="14:05")
    with_work(kb)
    assert digest.maybe_enqueue_digest(kb.conn, s, now=at(14, 4)) is False
    assert digest.maybe_enqueue_digest(kb.conn, s, now=at(14, 5)) is True


def test_digest_once_per_day_even_after_restart(kb):
    s = S(kb)
    with_work(kb)
    assert digest.maybe_enqueue_digest(kb.conn, s, now=THU) is True
    assert digest.maybe_enqueue_digest(kb.conn, s, now=at(9, 40)) is False
    again = connect(kb.settings.db_path)  # 「重启」：换一条连接，什么内存状态都没有
    try:
        assert digest.maybe_enqueue_digest(again, s, now=at(10, 0)) is False
    finally:
        again.close()
    assert len(rows(kb)) == 1
    # 第二天照常
    assert digest.maybe_enqueue_digest(kb.conn, s, now=at(9, 31, 13)) is True
    assert [r["dedup_key"] for r in rows(kb)] == ["digest:2026-11-12", "digest:2026-11-13"]


def test_digest_skipped_when_all_zero(kb):
    s = S(kb)
    assert digest.digest_numbers(kb.conn, now=THU) == {
        "pending": 0, "oldest_days": 0, "todo": 0, "unclaimed": 0, "expiring": 0, "unpushed": 0,
    }
    assert digest.maybe_enqueue_digest(kb.conn, s, now=THU) is False
    assert rows(kb) == [], "全是 0：不入队，连 skipped 的行也不留"
    with_work(kb)  # 窗口还没过，之后有了东西照发
    assert digest.maybe_enqueue_digest(kb.conn, s, now=at(9, 50)) is True


def test_digest_disabled_by_empty_setting(kb):
    with_work(kb)
    assert digest.maybe_enqueue_digest(kb.conn, S(kb, notify_digest_at=""), now=THU) is False
    assert rows(kb) == []


def test_digest_needs_the_group_bot(kb):
    with_work(kb)
    assert digest.maybe_enqueue_digest(kb.conn, S(kb, LarkSettings()), now=THU) is False, "没配通知机器人：不入队"
    assert rows(kb) == []


def test_digest_not_enqueued_when_notify_is_not_in_effect(kb):
    with_work(kb)
    no_url = dataclasses.replace(kb.settings, public_url="", lark=GROUP_ONLY)
    assert digest.maybe_enqueue_digest(kb.conn, no_url, now=THU) is False
    assert digest.maybe_enqueue_digest(kb.conn, dataclasses.replace(kb.settings, public_url=PUBLIC), now=THU) is False
    assert rows(kb) == []


# ── 六个数 ───────────────────────────────────────────────────────


def test_digest_numbers(kb):
    submit(kb, now=THU - 3 * DAY - 2 * HOUR)  # 待审，3 天零 2 小时前
    submit(kb, now=THU - HOUR)  # 待审
    make_todo(kb)  # 待修复，没人认领
    make_todo(kb, claimed_by="lisi", expires=THU + 12 * HOUR)  # 待修复，认领 12 小时后到期
    assert digest.digest_numbers(kb.conn, now=THU) == {
        "pending": 2,
        "oldest_days": 3,
        "todo": 2,
        "unclaimed": 1,
        "expiring": 1,
        "unpushed": 0,
    }


def test_digest_numbers_count_proposals_expired_claims_and_far_claims(kb):
    submit(kb, now=THU - HOUR)
    p1 = P.submit(kb.conn, V(kb, "lisi"), kind="delete", target_basename="crm-Customer", rationale="下线", now=THU)
    p2 = P.submit(kb.conn, V(kb, "lisi"), kind="delete", target_basename="crm-Customer", rationale="下线", now=THU)
    kb.conn.execute("UPDATE proposal SET created_at = ? WHERE id = ?", (now_iso(THU - 5 * DAY - HOUR), p1.id))
    kb.conn.execute("UPDATE proposal SET status = 'approved_pending_push' WHERE id = ?", (p2.id,))
    make_todo(kb, claimed_by="lisi", expires=THU - HOUR)  # 认领过期了、worker 还没释放：算没人认领
    make_todo(kb, claimed_by="lisi", expires=THU + 3 * DAY)  # 认领还早：不算
    make_todo(kb, claimed_by="lisi", expires=THU + 25 * HOUR)  # 25 小时后：还不算
    make_todo(kb, claimed_by="lisi", expires=THU + 24 * HOUR)  # 恰好 24 小时：算（区间右闭）
    assert digest.digest_numbers(kb.conn, now=THU) == {
        "pending": 2,  # 一条贡献 + 一条提案
        "oldest_days": 5,  # 最老的是提案
        "todo": 4,
        "unclaimed": 1,
        "expiring": 1,
        "unpushed": 1,
    }


def test_digest_numbers_ignore_everything_that_is_not_waiting(kb):
    a = submit(kb, now=THU)
    C.withdraw(kb.conn, V(kb, "zhangsan"), a.id)  # 撤回了：不算待审
    b = make_todo(kb, claimed_by="lisi", expires=THU + 12 * HOUR)
    kb.conn.execute("UPDATE contribution SET status = 'fixed' WHERE id = ?", (b.id,))  # 修好了：不算待修复
    assert digest.digest_numbers(kb.conn, now=THU)["todo"] == 0
    assert digest.digest_numbers(kb.conn, now=THU)["expiring"] == 0
    assert digest.digest_numbers(kb.conn, now=THU)["pending"] == 0


def test_digest_numbers_an_oldest_in_the_future_is_zero_days(kb):
    submit(kb, now=THU + HOUR)  # 注入的时钟比这条还早（测试或时钟回拨）
    assert digest.digest_numbers(kb.conn, now=THU)["oldest_days"] == 0


# ── 摘要卡片 ─────────────────────────────────────────────────────


def _digest_card(kb, s, now=THU):
    assert digest.maybe_enqueue_digest(kb.conn, s, now=now) is True
    return render.render(kb.conn, s, _one(kb, kind="digest"))


def test_digest_card_lists_only_the_nonzero_lines(kb):
    s = S(kb)
    submit(kb, now=THU - 3 * DAY - 2 * HOUR)
    submit(kb, now=THU - HOUR)
    make_todo(kb)
    make_todo(kb, claimed_by="lisi", expires=THU + 12 * HOUR)
    card = _digest_card(kb, s)
    assert card["header"]["title"]["content"] == "知识库待办摘要 · 11-12"
    assert _lines(card) == [
        "待审 2 条（最老的等了 3 天）",
        "待修复 2 条（1 条没人认领）",
        "1 条认领 24 小时内到期",
    ]
    button = card["elements"][-1]["actions"][0]
    assert button["url"] == f"{PUBLIC}/review"


def test_digest_card_with_only_pushes_waiting(kb):
    s = S(kb)
    p = P.submit(kb.conn, V(kb, "lisi"), kind="delete", target_basename="crm-Customer", rationale="下线", now=THU)
    kb.conn.execute("UPDATE proposal SET status = 'approved_pending_push' WHERE id = ?", (p.id,))
    assert _lines(_digest_card(kb, s)) == ["1 条已通过待推送"]


def test_digest_card_has_no_doc_names(kb):
    marks = {
        "basename": "MARK-BASENAME-7f3a",
        "quote": "MARK-QUOTE-7f3a",
        "description": "MARK-DESC-7f3a",
        "suggestion": "MARK-SUGG-7f3a",
        "note": "MARK-NOTE-7f3a",
    }
    a = submit(kb, description=marks["description"], suggestion=marks["suggestion"], now=THU - HOUR)
    b = submit(kb, description=marks["description"], now=THU - HOUR)
    C.send_to_todo(kb.conn, kb.settings, V(kb, "boss"), b.id, note=marks["note"], now=THU)
    kb.conn.execute("UPDATE contribution SET target_basename = ?, quote = ? WHERE id IN (?, ?)",
                    (marks["basename"], marks["quote"], a.id, b.id))
    s = S(kb)
    card = _digest_card(kb, s)
    everything = rows(kb)[0]["payload"] + json.dumps(card, ensure_ascii=False)
    for name, mark in marks.items():
        assert mark not in everything, name
    assert "crm-Customer" not in everything
    assert "crm" not in rows(kb)[0]["payload"], "payload 里只有日期和六个数"
    assert set(json.loads(rows(kb)[0]["payload"])) == {
        "date", "pending", "oldest_days", "todo", "unclaimed", "expiring", "unpushed",
    }


def test_digest_is_delivered_to_the_review_group(kb):
    s, net = S(kb), Net()
    with_work(kb)
    digest.maybe_enqueue_digest(kb.conn, s, now=THU)
    assert deliver.run(kb.conn, s, transport=net, now=THU) == {"sent": 1, "retry": 0, "skipped": 0}
    [(url, body)] = net.calls
    assert url == HOOK
    assert "知识库待办摘要 · 11-12".encode("utf-8") in body
    assert _one(kb).status == "sent"


# ── 认领到期：不再有任何提醒 ─────────────────────────────────────


def test_there_is_no_claim_reminder_any_more(kb):
    assert not hasattr(digest, "enqueue_claim_reminders"), "认领到期原先私信提醒，私信整套删了"
    make_todo(kb, claimed_by="lisi", expires=THU + 12 * HOUR)
    out = digest.clock_jobs(kb.conn, S(kb), now=THU)
    assert "reminders" not in out
    assert [r["kind"] for r in rows(kb)] == ["digest"], "认领快到期了：只有群里的摘要（数里带「快到期」），没有给认领人的提醒"
    assert rows(kb)[0]["channel"] == "group"


# ── clock_jobs ───────────────────────────────────────────────────


def test_clock_jobs_runs_the_three_jobs(kb):
    s = S(kb)
    with_work(kb)
    # 一条很旧的已发行：清理会删掉它
    outbox.enqueue(kb.conn, channel="group", kind="digest", subject_kind="digest", subject_id=1, payload={},
                   dedup_key="digest:old", now=THU - 40 * DAY)
    kb.conn.execute("UPDATE notification SET status = 'sent' WHERE dedup_key = 'digest:old'")
    out = digest.clock_jobs(kb.conn, s, now=THU)
    assert out == {"digest": True, "alerts": 0, "purged": 1}
    assert sorted(r["kind"] for r in rows(kb)) == ["digest"]
    assert not kb.conn.in_transaction
    # 再来一遍：什么都没有新增
    assert digest.clock_jobs(kb.conn, s, now=THU + datetime.timedelta(minutes=1)) == {
        "digest": False, "alerts": 0, "purged": 0,
    }


def test_the_purge_runs_at_most_once_an_hour(kb, monkeypatch):
    s = S(kb)
    calls = []
    real = outbox.purge

    def counting(conn, **kw):
        calls.append(kw.get("now"))
        return real(conn, **kw)

    monkeypatch.setattr(outbox, "purge", counting)
    minute = datetime.timedelta(minutes=1)
    assert digest.clock_jobs(kb.conn, s, now=THU)["purged"] == 0
    assert len(calls) == 1, "第一次：到点就清"
    for k in (1, 2, 30, 59):
        out = digest.clock_jobs(kb.conn, s, now=THU + k * minute)
        assert out["purged"] == 0
    assert len(calls) == 1, "一小时内再跑几十次也不再清（不开写事务）"
    assert not kb.conn.in_transaction
    digest.clock_jobs(kb.conn, s, now=THU + 61 * minute)
    assert len(calls) == 2, "满一小时再清一次"


def test_a_due_purge_still_deletes_old_rows_and_reports_how_many(kb):
    s = S(kb)
    outbox.enqueue(kb.conn, channel="group", kind="digest", subject_kind="digest", subject_id=1, payload={},
                   dedup_key="digest:old", now=THU - 40 * DAY)
    kb.conn.execute("UPDATE notification SET status = 'sent' WHERE dedup_key = 'digest:old'")
    assert digest.clock_jobs(kb.conn, s, now=THU)["purged"] == 1
    outbox.enqueue(kb.conn, channel="group", kind="digest", subject_kind="digest", subject_id=2, payload={},
                   dedup_key="digest:old2", now=THU - 40 * DAY)
    kb.conn.execute("UPDATE notification SET status = 'sent' WHERE dedup_key = 'digest:old2'")
    assert digest.clock_jobs(kb.conn, s, now=THU + datetime.timedelta(minutes=5))["purged"] == 0, "没到点：留着"
    assert digest.clock_jobs(kb.conn, s, now=THU + datetime.timedelta(hours=1))["purged"] == 1


def test_a_failed_purge_is_retried_on_the_next_minute(kb, monkeypatch):
    s = S(kb)
    real = outbox.purge
    monkeypatch.setattr(outbox, "purge", lambda *a, **k: 1 / 0)
    assert digest.clock_jobs(kb.conn, s, now=THU)["purged"] == 0
    monkeypatch.setattr(outbox, "purge", real)
    outbox.enqueue(kb.conn, channel="group", kind="digest", subject_kind="digest", subject_id=1, payload={},
                   dedup_key="digest:old", now=THU - 40 * DAY)
    kb.conn.execute("UPDATE notification SET status = 'sent' WHERE dedup_key = 'digest:old'")
    assert digest.clock_jobs(kb.conn, s, now=THU + datetime.timedelta(minutes=1))["purged"] == 1, "上次没成：不算「清过」"


def test_clock_jobs_is_a_no_op_when_notify_is_not_in_effect(kb):
    with_work(kb)
    out = digest.clock_jobs(kb.conn, dataclasses.replace(kb.settings, lark=GROUP_ONLY), now=THU)  # 没有对外地址
    assert out == {"digest": False, "alerts": 0, "purged": 0}
    assert rows(kb) == []


@pytest.mark.parametrize("broken", ["digest", "alerts", "purged"])
def test_one_failing_clock_job_does_not_stop_the_others(kb, monkeypatch, caplog, broken):
    s = S(kb)
    with_work(kb)
    outbox.enqueue(kb.conn, channel="group", kind="digest", subject_kind="digest", subject_id=1, payload={},
                   dedup_key="digest:old", now=THU - 40 * DAY)
    kb.conn.execute("UPDATE notification SET status = 'sent' WHERE dedup_key = 'digest:old'")
    from canon.notify import alerts

    def boom(*a, **k):
        # 出错前先开一个事务，模拟「写到一半崩了」：clock_jobs 不许把它留在连接上
        kb.conn.execute("BEGIN IMMEDIATE")
        raise RuntimeError("boom")

    target = {
        "digest": (digest, "maybe_enqueue_digest"),
        "alerts": (alerts, "check"),
        "purged": (outbox, "purge"),
    }[broken]
    monkeypatch.setattr(target[0], target[1], boom)
    with caplog.at_level("ERROR", logger="canon.notify"):
        out = digest.clock_jobs(kb.conn, s, now=THU)
    expect = {"digest": True, "alerts": 0, "purged": 1}
    expect[broken] = False if broken == "digest" else 0
    assert out == expect
    assert not kb.conn.in_transaction
    assert any(r.exc_info and "boom" in str(r.exc_info[1]) for r in caplog.records), "出错要有日志"
