"""系统告警（任务 3）：只报边沿——变坏一条、恢复一条、一直坏着每 24 小时再提醒一条；发进通知机器人的群，卡片里只有通用话、没有原因全文。

三个监测量（写回就绪 / 推送 / 定时同步）各自一份状态存在 ``meta`` 里，**统一**「第一次看到坏 → 记起点 → 持续满 10 分钟才报；
恢复不设宽限」。**所有时间一律注入**（带 CST 时区），不依赖真实时钟。
传输函数是假的，不发真请求；webhook 地址与原因里的特征串是编出来的，用来查它们有没有漏进不该去的地方。
"""

from __future__ import annotations

import dataclasses
import datetime
import json

import pytest

from canon.core.audit import CST, now_iso
from canon.core.config import LarkSettings
from canon.core.db import get_meta, set_meta
from canon.notify import alerts, deliver, lark, outbox, render
from canon.writeback import readiness
from canon.writeback.sync import META_SYNC_ERROR

HOOK = "https://open.larksuite.com/open-apis/bot/v2/hook/SECRET-TOKEN"
PUBLIC = "https://canon.example"
GROUP_ONLY = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK})
OK = (200, b'{"code":0,"msg":"success"}')

T0 = datetime.datetime(2026, 11, 12, 10, 0, tzinfo=CST)
SEC = datetime.timedelta(seconds=1)
MIN = datetime.timedelta(minutes=1)
HOUR = datetime.timedelta(hours=1)
REASON = "工作树不干净（3 处改动）：/srv/canon/SECRET-PATH 被改过"
GRACE = 10 * MIN


class Net:
    def __init__(self):
        self.calls = []

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, body))
        return OK


@pytest.fixture
def kb(wb):
    return wb


def S(kb, lark=GROUP_ONLY, **overrides):
    return dataclasses.replace(kb.settings, public_url=PUBLIC, lark=lark, **overrides)


def good(kb, unpushed=0):
    readiness._store(kb.conn, readiness.Readiness(True, None, now_iso(T0), unpushed))


def broken(kb, reason=REASON, unpushed=0):
    readiness._store(kb.conn, readiness.Readiness(False, reason, now_iso(T0), unpushed))


def unpushed(kb, count):
    """推送监测量的数据源：``alerts.META_UNPUSHED``——只有 worker 的每分钟推送那件活写它，就绪缓存里的数不算数。"""
    set_meta(kb.conn, alerts.META_UNPUSHED, str(count))


def check(kb, s, now):
    return alerts.check(kb.conn, s, now=now)


def trip(kb, s, start=T0):
    """第一次看到坏、再过满宽限期：返回「报出来」那一刻的时间（第一次检查什么也没报）。"""
    assert check(kb, s, start) == 0, "第一次看到坏只记起点，不报"
    return start + GRACE


def rows(kb):
    return kb.conn.execute("SELECT * FROM notification ORDER BY id").fetchall()


def payloads(kb):
    return [json.loads(r["payload"]) for r in rows(kb)]


def _lines(card):
    return card["elements"][0]["text"]["content"].split("\n")


def _state(kb, name):
    raw = get_meta(kb.conn, f"notify_alert_{name}")
    return None if raw is None else json.loads(raw)


# ── 好的时候不吭声 ───────────────────────────────────────────────


def test_healthy_from_the_start_sends_nothing(kb):
    s = S(kb)
    for i in range(5):
        assert check(kb, s, T0 + i * HOUR) == 0, "还没人自检过（cached 为空）"
    good(kb)
    for i in range(5):
        assert check(kb, s, T0 + i * HOUR) == 0
    assert rows(kb) == []
    assert kb.conn.execute("SELECT count(*) FROM meta WHERE key LIKE 'notify_alert_%'").fetchone()[0] == 0, (
        "一直是好的：状态一个字节都不用写"
    )
    assert not kb.conn.in_transaction


# ── 就绪：变坏、恢复、提醒 ───────────────────────────────────────


def test_bad_edge_then_100_checks_only_one(kb):
    s = S(kb)
    broken(kb)
    assert check(kb, s, T0) == 0
    for i in range(1, 60):
        assert check(kb, s, T0 + i * 10 * SEC) == 0  # 9 分 50 秒：还在宽限期里
    assert check(kb, s, T0 + GRACE) == 1, "满 10 分钟报一次"
    for i in range(61, 161):
        assert check(kb, s, T0 + i * 10 * SEC) == 0
    [r] = rows(kb)
    assert (r["channel"], r["recipient"], r["kind"], r["subject_kind"], r["subject_id"], r["status"]) == (
        "group", "", "alert_readiness", "system", 0, "pending",
    )
    assert r["dedup_key"] == f"alert:readiness:bad:{now_iso(T0)}"
    assert payloads(kb) == [
        {"state": "bad", "reason_public": readiness.GENERIC_NOT_READY_REASON, "since": now_iso(T0)}
    ], "原因全文不入库：群里的人不都是管理员"
    assert _state(kb, "readiness") == {"bad": True, "since": now_iso(T0), "reminded_at": None}
    assert not kb.conn.in_transaction


def test_recovery_sends_one(kb):
    s = S(kb)
    broken(kb)
    tripped = trip(kb, s)
    assert check(kb, s, tripped) == 1
    good(kb)
    assert check(kb, s, T0 + 15 * MIN) == 1, "恢复不设宽限"
    for i in range(1, 20):
        assert check(kb, s, T0 + 15 * MIN + i * MIN) == 0
    first, second = rows(kb)
    assert second["kind"] == "alert_readiness" and second["channel"] == "group"
    assert second["dedup_key"] == f"alert:readiness:ok:{now_iso(T0)}", "恢复那条按这一轮故障的起点去重"
    assert payloads(kb)[1] == {"state": "ok", "reason_public": "", "since": now_iso(T0)}
    assert _state(kb, "readiness") == {"bad": False, "since": None, "reminded_at": None}


def test_flapping_makes_a_new_episode_each_time(kb):
    s = S(kb)
    broken(kb)
    check(kb, s, T0)
    check(kb, s, T0 + GRACE)
    good(kb)
    check(kb, s, T0 + 11 * MIN)
    broken(kb, "又坏了")
    second = T0 + 12 * MIN
    assert check(kb, s, second) == 0, "新的一场：重新记起点"
    assert check(kb, s, second + GRACE) == 1
    assert [p["state"] for p in payloads(kb)] == ["bad", "ok", "bad"]
    assert rows(kb)[2]["dedup_key"] == f"alert:readiness:bad:{now_iso(second)}"


def test_reminder_after_24h(kb):
    s = S(kb)
    broken(kb)
    check(kb, s, T0)
    assert check(kb, s, T0 + GRACE) == 1
    assert check(kb, s, T0 + 24 * HOUR - SEC) == 0
    assert check(kb, s, T0 + 24 * HOUR) == 1
    assert check(kb, s, T0 + 25 * HOUR) == 0
    assert check(kb, s, T0 + 48 * HOUR - SEC) == 0
    assert check(kb, s, T0 + 48 * HOUR) == 1, "再满 24 小时再提醒一次"
    assert [p["state"] for p in payloads(kb)] == ["bad", "remind", "remind"]
    remind = rows(kb)[1]
    assert remind["dedup_key"] == f"alert:readiness:remind:{now_iso(T0 + 24 * HOUR)}"
    assert payloads(kb)[1]["since"] == now_iso(T0), "提醒说的还是同一场故障的起点"
    assert _state(kb, "readiness") == {"bad": True, "since": now_iso(T0), "reminded_at": now_iso(T0 + 48 * HOUR)}
    good(kb)
    assert check(kb, s, T0 + 49 * HOUR) == 1
    assert payloads(kb)[-1]["state"] == "ok"


def test_the_reason_may_change_while_bad_without_a_new_alert(kb):
    s = S(kb)
    broken(kb, "原因甲")
    check(kb, s, T0)
    assert check(kb, s, T0 + GRACE) == 1
    broken(kb, "原因乙")
    assert check(kb, s, T0 + GRACE + MIN) == 0
    assert len(rows(kb)) == 1


def test_not_ready_without_a_recorded_reason_still_alerts(kb):
    broken(kb, None)
    s = S(kb)
    assert check(kb, s, trip(kb, s)) == 1
    assert payloads(kb)[0]["reason_public"] == readiness.GENERIC_NOT_READY_REASON


# ── 就绪与同步也要持续 10 分钟才报（N4） ──────────────────────────
def _make_bad(kb, name):
    if name == "readiness":
        broken(kb)
    else:
        set_meta(kb.conn, META_SYNC_ERROR, "fetch 失败：连不上 origin")


def _make_good(kb, name):
    if name == "readiness":
        good(kb)
    else:
        set_meta(kb.conn, META_SYNC_ERROR, "")


@pytest.mark.parametrize("name", ["readiness", "sync"])
def test_a_blip_shorter_than_ten_minutes_is_never_reported(kb, name):
    s = S(kb)
    _make_bad(kb, name)
    assert check(kb, s, T0) == 0
    assert _state(kb, name) == {"bad": False, "since": now_iso(T0), "reminded_at": None}, "记下起点"
    assert check(kb, s, T0 + 5 * MIN) == 0
    _make_good(kb, name)
    assert check(kb, s, T0 + 6 * MIN) == 0, "宽限期里自己好了：不报坏，也不报恢复"
    assert rows(kb) == []
    assert _state(kb, name) == {"bad": False, "since": None, "reminded_at": None}
    _make_bad(kb, name)  # 又坏：从这一次看到的时刻重新数
    assert check(kb, s, T0 + 7 * MIN) == 0
    assert check(kb, s, T0 + 7 * MIN + GRACE - SEC) == 0
    assert check(kb, s, T0 + 7 * MIN + GRACE) == 1
    assert payloads(kb)[0]["since"] == now_iso(T0 + 7 * MIN)


@pytest.mark.parametrize("name", ["readiness", "sync"])
def test_bad_for_ten_minutes_is_reported_once(kb, name):
    s = S(kb)
    _make_bad(kb, name)
    check(kb, s, T0)
    assert check(kb, s, T0 + GRACE - SEC) == 0
    assert check(kb, s, T0 + GRACE) == 1
    assert check(kb, s, T0 + GRACE + MIN) == 0
    assert [p["state"] for p in payloads(kb)] == ["bad"]
    _make_good(kb, name)
    assert check(kb, s, T0 + 12 * MIN) == 1
    assert [p["state"] for p in payloads(kb)] == ["bad", "ok"]


# ── 推送：未推送数持续超过 10 分钟才算坏 ─────────────────────────
# 数据源是通知自己的 ``alerts.META_UNPUSHED``（worker 每分钟写）；就绪缓存里的 ``META_UNPUSHED`` 不看


def test_the_push_monitor_ignores_the_readiness_caches_unpushed_count(kb):
    """就绪缓存会被页面访问（``readiness.current``）随时重算：没有上游时它必然写 0，不能当推送告警的依据。"""
    s = S(kb)
    good(kb, unpushed=7)  # 就绪缓存说有 7 个
    assert check(kb, s, T0) == 0 and check(kb, s, T0 + GRACE) == 0, "通知自己的数据源没有值：没有意见"
    assert rows(kb) == [] and _state(kb, "push") is None
    unpushed(kb, 3)
    good(kb, unpushed=0)  # 就绪缓存说 0，不影响
    check(kb, s, T0 + 20 * MIN)
    assert check(kb, s, T0 + 20 * MIN + GRACE) == 1
    assert payloads(kb)[0]["reason_public"] == "有提交还没推送上去，管理员会处理"


def test_a_push_alert_is_not_recovered_by_the_readiness_cache_dropping_to_zero(kb):
    s = S(kb)
    unpushed(kb, 3)
    check(kb, s, T0)
    assert check(kb, s, T0 + GRACE) == 1
    broken(kb, unpushed=0)  # 页面访问触发的就绪重算：没有上游时未就绪、未推送数写 0
    for i in range(1, 30):
        check(kb, s, T0 + GRACE + i * HOUR)
    states = [json.loads(r["payload"])["state"] for r in rows(kb) if r["kind"] == "alert_push"]
    assert states[0] == "bad" and "ok" not in states, "只会有 24 小时一次的提醒，没有「推送已恢复」"
    assert _state(kb, "push")["bad"] is True


@pytest.mark.parametrize("value", [None, "不是数字", "-1", ""])
def test_a_push_count_that_was_never_written_or_cannot_be_read_means_no_opinion(kb, value):
    """从没写过 / 读不出来 / 是 -1（不知道）：不是坏，也**不能**当成恢复。"""
    s = S(kb)
    if value is not None:
        set_meta(kb.conn, alerts.META_UNPUSHED, value)
    assert check(kb, s, T0) == 0 and check(kb, s, T0 + GRACE) == 0
    assert rows(kb) == []
    # 已经报过坏的，遇到「没有意见」也不报恢复、不动状态
    set_meta(kb.conn, "notify_alert_push", json.dumps({"bad": True, "since": now_iso(T0), "reminded_at": None}))
    assert check(kb, s, T0 + 2 * HOUR) == 0
    assert rows(kb) == []
    assert _state(kb, "push") == {"bad": True, "since": now_iso(T0), "reminded_at": None}


def test_push_needs_ten_minutes_of_unpushed(kb):
    s = S(kb)
    unpushed(kb, 2)
    assert check(kb, s, T0) == 0
    assert _state(kb, "push") == {"bad": False, "since": now_iso(T0), "reminded_at": None}, "第一次看到 > 0：记下起点"
    assert check(kb, s, T0 + 9 * MIN) == 0
    assert check(kb, s, T0 + 11 * MIN) == 1
    [r] = rows(kb)
    assert (r["channel"], r["kind"]) == ("group", "alert_push")
    assert payloads(kb)[0] == {
        "state": "bad",
        "reason_public": "有提交还没推送上去，管理员会处理",
        "since": now_iso(T0),
    }
    assert r["dedup_key"] == f"alert:push:bad:{now_iso(T0)}"
    assert check(kb, s, T0 + 12 * MIN) == 0


def test_push_blip_resets_the_clock(kb):
    s = S(kb)
    unpushed(kb, 1)
    check(kb, s, T0)
    unpushed(kb, 0)
    assert check(kb, s, T0 + 5 * MIN) == 0, "还没坏就好了：不用报恢复"
    assert _state(kb, "push") == {"bad": False, "since": None, "reminded_at": None}
    unpushed(kb, 1)
    check(kb, s, T0 + 8 * MIN)
    assert check(kb, s, T0 + 17 * MIN) == 0, "从第二次看到起才 9 分钟"
    assert check(kb, s, T0 + 19 * MIN) == 1
    assert rows(kb) and payloads(kb)[0]["since"] == now_iso(T0 + 8 * MIN)


def test_push_recovers_when_the_count_drops_to_zero(kb):
    s = S(kb)
    unpushed(kb, 3)
    check(kb, s, T0)
    check(kb, s, T0 + 11 * MIN)
    unpushed(kb, 0)
    assert check(kb, s, T0 + 20 * MIN) == 1
    assert [p["state"] for p in payloads(kb)] == ["bad", "ok"]
    assert rows(kb)[1]["dedup_key"] == f"alert:push:ok:{now_iso(T0)}"


def test_push_reminds_after_24h_of_still_unpushed(kb):
    s = S(kb)
    unpushed(kb, 3)
    check(kb, s, T0)
    check(kb, s, T0 + 11 * MIN)
    unpushed(kb, 5)  # 数字变了：不是新事件
    assert check(kb, s, T0 + 12 * HOUR) == 0
    assert check(kb, s, T0 + 25 * HOUR) == 1
    assert payloads(kb)[-1]["state"] == "remind"
    assert payloads(kb)[-1]["reason_public"] == "有提交还没推送上去，管理员会处理", "提醒也只有通用话，不带数"


# ── 定时同步 ─────────────────────────────────────────────────────


def test_sync_error_bad_then_ok(kb):
    s = S(kb)
    assert check(kb, s, T0) == 0
    set_meta(kb.conn, META_SYNC_ERROR, "fetch 失败：连不上 origin")
    assert check(kb, s, T0 + MIN) == 0, "第一次看到：记起点"
    assert check(kb, s, T0 + MIN + GRACE) == 1
    assert check(kb, s, T0 + 12 * MIN) == 0
    set_meta(kb.conn, META_SYNC_ERROR, "")  # sync 成功时写回空串
    assert check(kb, s, T0 + 13 * MIN) == 1
    assert check(kb, s, T0 + 14 * MIN) == 0
    assert [r["kind"] for r in rows(kb)] == ["alert_sync", "alert_sync"]
    bad, ok = payloads(kb)
    assert bad["state"] == "bad" and bad["reason_public"] == "定时同步出错，管理员会处理"
    assert ok["state"] == "ok"


def test_a_whitespace_sync_error_is_not_an_error(kb):
    set_meta(kb.conn, META_SYNC_ERROR, "  \n")
    assert check(kb, S(kb), T0) == 0


def test_the_three_monitors_are_independent(kb):
    s = S(kb)
    broken(kb)
    unpushed(kb, 3)
    set_meta(kb.conn, META_SYNC_ERROR, "同步出错")
    assert check(kb, s, T0) == 0  # 三个都先记起点
    assert check(kb, s, T0 + 11 * MIN) == 3
    assert sorted(r["kind"] for r in rows(kb)) == ["alert_push", "alert_readiness", "alert_sync"]
    assert all(r["status"] == "pending" for r in rows(kb))
    for name in ("readiness", "push", "sync"):
        assert _state(kb, name)["bad"] is True


# ── 通道与原因 ───────────────────────────────────────────────────


def test_alert_reason_is_always_masked_in_the_group(kb):
    s, net = S(kb), Net()
    broken(kb)
    tripped = trip(kb, s)
    assert check(kb, s, tripped) == 1
    row = outbox._row(rows(kb)[0])
    card = render.render(kb.conn, s, row)
    text = json.dumps(card, ensure_ascii=False)
    assert readiness.GENERIC_NOT_READY_REASON in text
    assert "SECRET-PATH" not in text and "工作树" not in text
    assert deliver.run(kb.conn, s, transport=net, now=tripped) == {"sent": 1, "retry": 0, "skipped": 0}
    [(url, body)] = net.calls
    assert url == HOOK, "发进通知机器人的群"
    assert b"SECRET-PATH" not in body
    assert readiness.GENERIC_NOT_READY_REASON.encode("utf-8") in body


# ── 每个监测量各有一句通用话（N5） ──────────────────────────────────
#: 监测量 → (该看到的通用话, 原因全文里的特征串)
GENERIC = {
    "readiness": (readiness.GENERIC_NOT_READY_REASON, "SECRET-PATH"),
    "push": ("有提交还没推送上去，管理员会处理", "有 3 个提交"),
    "sync": ("定时同步出错，管理员会处理", "SYNC-SECRET-URL"),
}


def _break(kb, name):
    if name == "readiness":
        broken(kb)
    elif name == "push":
        unpushed(kb, 3)
    else:
        set_meta(kb.conn, META_SYNC_ERROR, "fetch https://git.example/SYNC-SECRET-URL 失败")


@pytest.mark.parametrize("name", ["readiness", "push", "sync"])
def test_each_monitor_has_its_own_generic_line(kb, name):
    s = S(kb)
    generic, _ = GENERIC[name]
    _break(kb, name)
    check(kb, s, T0)
    check(kb, s, T0 + GRACE)
    [row] = [outbox._row(r) for r in rows(kb)]
    assert row.kind == f"alert_{name}"
    assert row.payload["reason_public"] == generic
    assert _lines(render.render(kb.conn, s, row))[0] == f"原因：{generic}"


@pytest.mark.parametrize("name", ["readiness", "push", "sync"])
def test_the_full_reason_is_neither_stored_nor_shown(kb, name):
    _, full_mark = GENERIC[name]
    s = S(kb)
    _break(kb, name)
    check(kb, s, T0)
    check(kb, s, T0 + GRACE)
    row = outbox._row(rows(kb)[0])
    assert "reason" not in row.payload
    assert full_mark not in json.dumps(row.payload, ensure_ascii=False)
    assert full_mark not in json.dumps(render.render(kb.conn, s, row), ensure_ascii=False)


def test_no_alert_without_the_group_bot(kb):
    broken(kb)
    set_meta(kb.conn, META_SYNC_ERROR, "同步出错")
    assert check(kb, S(kb, None), T0) == 0, "没配通知机器人"
    assert check(kb, S(kb, LarkSettings()), T0) == 0, "配了个空的也一样"
    assert rows(kb) == []
    assert get_meta(kb.conn, "notify_alert_readiness") is None, "没发出去就不记状态：以后配上群还会报"
    assert check(kb, S(kb, GROUP_ONLY), T0 + HOUR) == 0, "配上群之后重新数 10 分钟"
    assert check(kb, S(kb, GROUP_ONLY), T0 + HOUR + GRACE) == 2


def test_check_does_nothing_when_notify_is_not_in_effect(kb):
    broken(kb)
    assert alerts.check(kb.conn, dataclasses.replace(kb.settings, lark=GROUP_ONLY), now=T0) == 0  # 没有对外地址
    assert alerts.check(kb.conn, dataclasses.replace(kb.settings, public_url=PUBLIC), now=T0) == 0  # 没配 Lark
    assert rows(kb) == [] and get_meta(kb.conn, "notify_alert_readiness") is None


# ── 时区、状态、事务 ─────────────────────────────────────────────


def test_a_utc_now_is_converted_to_beijing_time(kb):
    broken(kb)
    utc = datetime.timezone.utc
    check(kb, S(kb), datetime.datetime(2026, 11, 12, 2, 0, tzinfo=utc))  # = 北京 10:00
    check(kb, S(kb), datetime.datetime(2026, 11, 12, 2, 10, tzinfo=utc))
    assert payloads(kb)[0]["since"] == "2026-11-12T10:00:00+08:00"


def test_a_corrupt_state_is_treated_as_no_state(kb):
    s = S(kb)
    set_meta(kb.conn, "notify_alert_readiness", "这不是 JSON")
    good(kb)
    assert check(kb, s, T0) == 0
    set_meta(kb.conn, "notify_alert_readiness", json.dumps(["不是对象"]))
    broken(kb)
    assert check(kb, s, T0 + MIN) == 0, "状态读不懂：按第一次检查处理，现在是坏的就记起点"
    assert check(kb, s, T0 + MIN + GRACE) == 1
    assert _state(kb, "readiness")["bad"] is True


def test_a_failed_enqueue_leaves_no_state_behind_so_the_next_check_retries(kb, monkeypatch):
    s = S(kb)
    broken(kb)
    real = outbox.enqueue

    def boom(*a, **k):
        raise RuntimeError("队列写不进去")

    assert check(kb, s, T0) == 0  # 记起点
    monkeypatch.setattr(outbox, "enqueue", boom)
    with pytest.raises(RuntimeError):
        check(kb, s, T0 + GRACE)
    assert not kb.conn.in_transaction
    assert _state(kb, "readiness")["bad"] is False, "没入队就不能记成「已经报过了」"
    monkeypatch.setattr(outbox, "enqueue", real)
    assert check(kb, s, T0 + GRACE + MIN) == 1
    assert payloads(kb)[0]["since"] == now_iso(T0), "起点还是第一次看到的那一刻"


def test_a_failed_state_write_rolls_the_enqueued_row_back_too(kb, monkeypatch):
    """入队与记状态是一个事务：状态没记上，已入队的那行也要撤掉——否则下一轮会把同一次提醒再发一遍。"""
    s = S(kb)
    broken(kb)

    def boom(*a, **k):
        raise RuntimeError("meta 写不进去")

    assert check(kb, s, T0) == 0  # 记起点
    monkeypatch.setattr(alerts, "set_meta", boom)
    with pytest.raises(RuntimeError):
        check(kb, s, T0 + GRACE)
    assert rows(kb) == []
    assert not kb.conn.in_transaction
    monkeypatch.undo()
    assert check(kb, s, T0 + GRACE + MIN) == 1
    assert len(rows(kb)) == 1


def test_alert_cards(kb):
    """三种监测 × 三种状态的标题与颜色。"""
    s = S(kb)
    titles = {
        "alert_readiness": ("写回不可用", "写回已恢复", "写回仍不可用"),
        "alert_push": ("推送持续失败", "推送已恢复", "推送仍未成功"),
        "alert_sync": ("定时同步出错", "定时同步已恢复", "定时同步仍在出错"),
    }
    n = 0
    for kind, (bad, ok, remind) in titles.items():
        for state, title, color in (("bad", bad, "red"), ("ok", ok, "green"), ("remind", remind, "red")):
            n += 1
            payload = {
                "state": state,
                "reason_public": "" if state == "ok" else "通用话",
                "since": "2026-11-12T09:31:00+08:00",
            }
            outbox.enqueue(kb.conn, channel="group", kind=kind, subject_kind="system", subject_id=0,
                           payload=payload, dedup_key=f"card:{n}")
            card = render.render(kb.conn, s, outbox._row(rows(kb)[-1]))
            assert card["header"]["title"]["content"] == title
            assert card["header"]["template"] == color
            assert card["elements"][-1]["actions"][0]["url"] == f"{PUBLIC}/review"
            if state == "ok":
                assert _lines(card) == ["已恢复正常", "异常开始于：11-12 09:31"]
            else:
                assert _lines(card) == ["原因：通用话", "开始于：11-12 09:31"]


def test_an_unknown_alert_state_is_not_rendered(kb):
    s = S(kb)
    outbox.enqueue(kb.conn, channel="group", kind="alert_sync", subject_kind="system", subject_id=0,
                   payload={"state": "???"}, dedup_key="x")
    assert render.render(kb.conn, s, outbox._row(rows(kb)[0])) is None


def test_alert_card_survives_a_payload_without_since(kb):
    s = S(kb)
    outbox.enqueue(kb.conn, channel="group", kind="alert_push", subject_kind="system", subject_id=0,
                   payload={"state": "bad", "reason_public": "r"}, dedup_key="x")
    assert _lines(render.render(kb.conn, s, outbox._row(rows(kb)[0]))) == ["原因：r"]


def test_readiness_alert_card_in_full(kb):
    # 渲染出来的就是 lark.card：标题、两行字段、一个去审核台的按钮、红色
    s = S(kb)
    broken(kb)
    check(kb, s, T0)
    check(kb, s, T0 + GRACE)
    card = render.render(kb.conn, s, outbox._row(rows(kb)[0]))
    assert card == lark.card(
        "写回不可用", [f"原因：{readiness.GENERIC_NOT_READY_REASON}", "开始于：11-12 10:00"],
        url=f"{PUBLIC}/review", button="去看看", color="red",
    )
