"""投递（任务 2）：渲染、合并、退避、每轮上限与预算、通道路由、测试消息。

只有通知机器人（群 webhook）一个出口。
人物与夹具沿用 tests/test_notify_collect.py：zhangsan（qa，提交人）、lisi（dev，program 的写权限者）、boss（admin）。
传输函数一律是假的 ``Net``，**不发真请求**；webhook 地址、密钥都是编出来的，用来查它们有没有漏进任何出口。
"""

from __future__ import annotations

import dataclasses
import datetime
import inspect
import json
import logging
import sqlite3

import pytest

from canon.core.audit import CST
from canon.core.config import LarkSettings
from canon.identity.access import set_role_write_scopes, viewer_from_db
from canon.identity.users import create_user
from canon.notify import deliver, outbox, render
from canon.notify.collect import collect
from canon.notify.lark import LarkError
from canon.writeback import contributions as C
from canon.writeback import proposals as P

HOOK = "https://open.larksuite.com/open-apis/bot/v2/hook/SECRET-TOKEN"
HOOK_SECRET = "hook-secret-ABC"
PUBLIC = "https://canon.example"
GROUP_ONLY = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK, "CANON_LARK_WEBHOOK_SECRET": HOOK_SECRET})
OLD = "# crm · CustomerController"
SECRETS = ("SECRET-TOKEN", HOOK_SECRET)
OK = (200, b'{"code":0,"msg":"success"}')


class Net:
    """假传输：只有群机器人这一个出口。``error`` 非空时一切请求都抛它，``hook`` 是它的回复。"""

    def __init__(self):
        self.calls: list[tuple[str, dict, bytes]] = []
        self.hook = OK
        self.error: BaseException | None = None
        self.oks = 0

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, dict(headers), body))
        if self.error is not None:
            raise self.error
        if self.hook[0] == 200 and b'"code":0' in self.hook[1]:
            self.oks += 1
        return self.hook

    def hooks(self):
        return [c for c in self.calls if "/bot/v2/hook/" in c[0]]

    @staticmethod
    def card_text(call) -> str:
        """一次调用里能被收件人看到的全部文字。"""
        return call[2].decode("utf-8")


class Ticking:
    """每次被问到时间就走 ``step`` 秒的时钟。"""

    def __init__(self, step):
        self.t, self.step = 0.0, step

    def __call__(self):
        self.t += self.step
        return self.t


@pytest.fixture
def kb(wb):
    for name, roles, display in (("zhangsan", ["qa"], "张三"), ("lisi", ["dev"], "李四"), ("boss", ["admin"], "老板")):
        create_user(wb.conn, name, "pw-123456", roles=roles, display_name=display)
    set_role_write_scopes(wb.conn, "dev", [("program", True)])
    return wb


def V(kb, name):
    return viewer_from_db(kb.conn, name, write_allowed=True)


def S(kb, lark=GROUP_ONLY, **overrides):
    return dataclasses.replace(kb.settings, public_url=PUBLIC, lark=lark, **overrides)


def submit(kb, who="zhangsan", **kw):
    args = dict(type="error", description="标题少了中文名", basename="crm-Customer", quote=OLD)
    args.update(kw)
    return C.submit(kb.conn, kb.settings, V(kb, who), **args)


def propose_delete(kb, who="lisi"):
    return P.submit(kb.conn, V(kb, who), kind="delete", target_basename="crm-Customer", rationale="下线")


def armed(kb, lark=GROUP_ONLY, **overrides):
    """通知生效的 Settings，且「首次启用」那一轮收集已经消耗掉。"""
    s = S(kb, lark, **overrides)
    collect(kb.conn, s)
    return s


def rows(kb, **where):
    sql = "SELECT * FROM notification"
    if where:
        sql += " WHERE " + " AND ".join(f"{k} = ?" for k in where)
    return kb.conn.execute(sql + " ORDER BY id", tuple(where.values())).fetchall()


def statuses(kb):
    return [r["status"] for r in rows(kb)]


def run(kb, s, net, **kw):
    return deliver.run(kb.conn, s, transport=net, **kw)


def later(hours):
    return datetime.datetime.now(CST) + datetime.timedelta(hours=hours)


def timed(kb, kind, now):
    """入队一条不来自流水的通知（摘要 / 告警），返回 id。"""
    digest = kind == "digest"
    return outbox.enqueue(
        kb.conn,
        channel="group",
        kind=kind,
        subject_kind="digest" if digest else "system",
        subject_id=0,
        payload={"date": now.date().isoformat(), "pending": 1} if digest else {"state": "bad", "since": now.isoformat()},
        dedup_key=f"{kind}:{now.isoformat()}",
        now=now,
    )


# ── 基本投递 ─────────────────────────────────────────────────────


def test_sends_and_marks_sent(kb):
    s, net = armed(kb), Net()
    c = submit(kb)
    collect(kb.conn, s)
    assert run(kb, s, net) == {"sent": 1, "retry": 0, "skipped": 0}
    [row] = rows(kb)
    assert (row["status"], row["attempts"], row["error"]) == ("sent", 0, None)
    assert row["sent_at"] and row["next_try_at"] is None

    [(url, headers, body)] = net.hooks()
    assert url == HOOK
    assert headers["Content-Type"] == "application/json; charset=utf-8"
    data = json.loads(body.decode("utf-8"))
    assert data["msg_type"] == "interactive" and data["timestamp"] and data["sign"], "配了签名密钥就带签名"
    card = data["card"]
    assert card["header"]["title"]["content"] == f"新贡献待审 #{c.id}"
    text = card["elements"][0]["text"]["content"]
    assert text == "类型：内容有误\n提交人：张三\n目录：program/apis/crm"
    assert card["elements"][-1]["actions"][0]["url"] == f"{PUBLIC}/review/c/{c.id}"

    assert run(kb, s, net) == {"sent": 0, "retry": 0, "skipped": 0}
    assert len(net.hooks()) == 1, "发过的不再发"


def test_a_webhook_without_a_secret_is_sent_unsigned(kb):
    bare = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK})
    s, net = armed(kb, bare), Net()
    submit(kb)
    collect(kb.conn, s)
    run(kb, s, net)
    data = json.loads(net.hooks()[0][2].decode("utf-8"))
    assert "sign" not in data and "timestamp" not in data


def test_disabled_notify_sends_nothing(kb):
    s, net = armed(kb), Net()
    submit(kb)
    collect(kb.conn, s)
    for off in (S(kb, None), S(kb, writeback_enabled=False), dataclasses.replace(s, public_url=""), None):
        assert run(kb, off, net) == {"sent": 0, "retry": 0, "skipped": 0}
    assert net.calls == [] and statuses(kb) == ["pending"]


def test_a_root_directory_reads_as_such(kb):
    s, net = armed(kb), Net()
    c = submit(kb)
    kb.conn.execute("UPDATE contribution SET target_dir = '' WHERE id = ?", (c.id,))
    collect(kb.conn, s)
    run(kb, s, net)
    assert "目录：根目录" in net.card_text(net.hooks()[0])


# ── 失败：退避、上限 ─────────────────────────────────────────────


def test_nonzero_code_goes_to_backoff_then_failed(kb):
    s, net = armed(kb), Net()
    net.hook = (200, b'{"code":19021,"msg":"sign match fail or timestamp is not within one hour from current time"}')
    submit(kb)
    collect(kb.conn, s)
    base = datetime.datetime.now(CST)

    assert run(kb, s, net) == {"sent": 0, "retry": 1, "skipped": 0}
    [row] = rows(kb)
    assert (row["status"], row["attempts"]) == ("pending", 1)
    assert row["error"].startswith("Lark 返回 19021：sign match fail")
    assert run(kb, s, net, now=base + datetime.timedelta(seconds=30)) == {"sent": 0, "retry": 0, "skipped": 0}, "退避里"
    assert len(net.hooks()) == 1

    for k in range(1, 5):  # 又四轮，每轮都推过上一档退避（最长 2 小时）
        run(kb, s, net, now=base + datetime.timedelta(hours=3 * k))
        assert rows(kb)[0]["attempts"] == k + 1
    [row] = rows(kb)
    assert (row["status"], row["attempts"]) == ("failed", 5)
    assert len(net.hooks()) == 5
    run(kb, s, net, now=base + datetime.timedelta(days=2))
    assert len(net.hooks()) == 5, "failed 不再自动重试"
    assert outbox.retry(kb.conn, row["id"]) is True
    assert run(kb, s, net)["retry"] == 1, "手动 retry 之后重新排队"


def test_error_column_never_contains_webhook_token(kb):
    s, net = armed(kb), Net()
    submit(kb)
    submit(kb)
    collect(kb.conn, s)

    net.error = OSError(f"cannot reach {HOOK} with {HOOK_SECRET}")
    run(kb, s, net)
    errors = [r["error"] for r in rows(kb, status="pending")]
    assert len(errors) == 2 and set(errors) == {"连不上 Lark：OSError"}
    net.error = None
    net.hook = (200, b'{"code":19024,"msg":"Key Words Not Found"}')
    run(kb, s, net, now=later(1))
    everything = json.dumps([dict(r) for r in rows(kb)], ensure_ascii=False)
    for secret in SECRETS:
        assert secret not in everything
    assert {r["error"] for r in rows(kb)} >= {"Lark 返回 19024：Key Words Not Found"}


def test_the_error_text_is_clipped_to_300(kb):
    s, net = armed(kb), Net()
    submit(kb)
    collect(kb.conn, s)
    net.hook = (200, json.dumps({"code": 1, "msg": "长" * 1000}).encode())
    run(kb, s, net)
    assert len(rows(kb)[0]["error"]) <= 300


def test_no_secret_in_the_logs(kb, caplog):
    s, net = armed(kb), Net()
    submit(kb)
    submit(kb)
    collect(kb.conn, s)
    net.error = OSError(f"cannot reach {HOOK} with {HOOK_SECRET}")
    with caplog.at_level(logging.DEBUG):
        run(kb, s, net)
    assert [r["status"] for r in rows(kb, status="pending")] == ["pending", "pending"], "确实失败过"
    for secret in SECRETS:
        assert secret not in caplog.text


def test_an_unexpected_error_is_recorded_by_type_and_the_next_row_still_goes(kb, monkeypatch):
    s, net = armed(kb), Net()
    a, b = submit(kb), submit(kb)
    collect(kb.conn, s)
    real = render.render

    def flaky(conn, settings, row):
        if row.subject_id == a.id:
            raise RuntimeError(f"boom {HOOK}")
        return real(conn, settings, row)

    monkeypatch.setattr(render, "render", flaky)
    out = run(kb, s, net)
    first, second = rows(kb)
    assert (first["status"], first["attempts"], first["error"]) == ("pending", 1, "RuntimeError")
    assert second["status"] == "sent" and second["subject_id"] == b.id
    assert out["sent"] == 1 and out["retry"] == 1


def test_outage_then_recovery_delivers_exactly_once(kb):
    s, net = armed(kb), Net()
    submit(kb)
    collect(kb.conn, s)
    net.error = OSError("network is unreachable")
    for hours in (0, 1, 3):  # 断网期间每轮都失败、退避，审核照常
        run(kb, s, net, now=later(hours))
    assert net.oks == 0 and rows(kb)[0]["attempts"] == 3
    net.error = None
    assert run(kb, s, net, now=later(6))["sent"] == 1
    assert net.oks == 1
    run(kb, s, net, now=later(12))
    run(kb, s, net, now=later(24))
    assert net.oks == 1 and statuses(kb) == ["sent"], "恢复之后只补发这一条，也只发一次"


# ── 每轮上限、预算 ───────────────────────────────────────────────


def _alerts(kb, n):
    """n 条群里的系统告警：不参与「待审」合并，一条发一次，拿来数每轮的发送次数。"""
    for i in range(n):
        outbox.enqueue(
            kb.conn, channel="group", kind="alert_push", subject_kind="system", subject_id=0,
            payload={"state": "bad", "reason_public": "有提交还没推送上去，管理员会处理"}, dedup_key=f"alert-{i}",
        )
    assert len(rows(kb, status="pending", channel="group")) == n


def test_at_most_three_sends_per_run(kb):
    s, net = armed(kb), Net()
    _alerts(kb, 5)
    assert run(kb, s, net)["sent"] == 3
    assert len(net.hooks()) == 3 and statuses(kb).count("sent") == 3
    assert run(kb, s, net)["sent"] == 2, "剩下的留给下一轮"
    assert len(net.hooks()) == 5 and "pending" not in statuses(kb)


def test_budget_stops_the_run(kb):
    s, net = armed(kb), Net()
    _alerts(kb, 5)
    assert run(kb, s, net, clock=Ticking(10.0))["sent"] == 2, "每次问时钟 +10 秒：发 2 条就超了 15 秒"
    assert statuses(kb).count("pending") == 3


def test_skipped_rows_cost_neither_a_send_nor_budget(kb):
    s, net = armed(kb), Net()
    gone = [submit(kb) for _ in range(2)]
    keep = [submit(kb) for _ in range(2)]
    collect(kb.conn, s)
    for c in gone:
        C.withdraw(kb.conn, V(kb, "zhangsan"), c.id)
    out = run(kb, s, net)
    assert out == {"sent": 2, "retry": 0, "skipped": 2}
    assert [r["status"] for r in rows(kb)] == ["skipped", "skipped", "sent", "sent"]
    assert len(net.hooks()) == 2, "两条还在的不够 3 条，逐条发"
    assert {r["subject_id"] for r in rows(kb, status="sent")} == {c.id for c in keep}


# ── 发之前先占租约：记「已发」失败不会每轮重发（N2） ─────────────────
def _locked(*_a, **_kw):
    raise sqlite3.OperationalError("database is locked")


def _ticks(kb, s, net, base, *seconds):
    for sec in seconds:
        run(kb, s, net, now=base + datetime.timedelta(seconds=sec))


def test_a_mark_sent_that_keeps_failing_does_not_resend_every_tick(kb, monkeypatch):
    s, net = armed(kb), Net()
    submit(kb)
    collect(kb.conn, s)
    monkeypatch.setattr(outbox, "mark_sent", _locked)
    base = datetime.datetime.now(CST)
    _ticks(kb, s, net, base, 0, 5, 10, 15, 20, 25)  # 每 5 秒一轮，不抛
    assert len(net.hooks()) == 1, "锁一直占着，也只发过一次"
    assert statuses(kb) == ["pending"]
    _ticks(kb, s, net, base, 90)
    assert len(net.hooks()) == 2, "最坏的情形：租约（60 秒）到期后重发一次，而不是每 5 秒一次"


def test_a_merged_card_whose_mark_sent_fails_is_not_resent_every_tick_either(kb, monkeypatch):
    s, net = armed(kb), Net()
    for _ in range(4):
        submit(kb)
    collect(kb.conn, s)
    monkeypatch.setattr(outbox, "mark_sent", _locked)
    base = datetime.datetime.now(CST)
    _ticks(kb, s, net, base, 0, 5, 10, 15, 20)
    assert len(net.hooks()) == 1
    assert all(r["next_try_at"] for r in rows(kb)), "这一批的行都占了租约"


def test_a_lease_that_cannot_be_written_means_nothing_is_sent(kb, monkeypatch):
    s, net = armed(kb), Net()
    submit(kb)
    collect(kb.conn, s)
    monkeypatch.setattr(outbox, "lease", _locked)
    base = datetime.datetime.now(CST)
    _ticks(kb, s, net, base, 0, 5, 10)
    assert net.calls == [], "租约占不上就不发，留给下一轮"
    assert statuses(kb) == ["pending"]
    monkeypatch.undo()
    run(kb, s, net, now=base + datetime.timedelta(seconds=15))
    assert len(net.hooks()) == 1 and statuses(kb) == ["sent"], "库松开之后下一轮照常发"


def test_a_merged_batch_whose_lease_cannot_be_written_sends_nothing(kb, monkeypatch):
    s, net = armed(kb), Net()
    for _ in range(3):
        submit(kb)
    collect(kb.conn, s)
    monkeypatch.setattr(outbox, "lease", _locked)
    run(kb, s, net)
    assert net.calls == [] and statuses(kb) == ["pending"] * 3


def test_a_failed_send_still_backs_off_normally_under_the_lease(kb):
    s, net = armed(kb), Net()
    submit(kb)
    collect(kb.conn, s)
    net.hook = (200, b'{"code":11232,"msg":"frequency limited"}')
    base = datetime.datetime.now(CST)
    run(kb, s, net, now=base)
    [row] = rows(kb)
    assert (row["status"], row["attempts"]) == ("pending", 1)
    assert row["next_try_at"] == outbox._stamp(base + datetime.timedelta(seconds=outbox.BACKOFF[0])), "租约被正常退避取代"


# ── 合并 ─────────────────────────────────────────────────────────


def test_three_or_more_pending_reviews_merge_into_one(kb):
    s, net = armed(kb), Net()
    made = [submit(kb) for _ in range(4)]
    collect(kb.conn, s)
    assert run(kb, s, net) == {"sent": 4, "retry": 0, "skipped": 0}
    assert len(net.hooks()) == 1, "4 条新贡献 → 假传输只收到 1 次"
    assert statuses(kb) == ["sent"] * 4
    card = json.loads(net.hooks()[0][2].decode("utf-8"))["card"]
    assert "4 条新的待审" in card["header"]["title"]["content"]
    text = json.dumps(card, ensure_ascii=False)
    assert all(f"#{c.id}" in text for c in made)
    assert card["elements"][-1]["actions"][0]["url"] == f"{PUBLIC}/review"


def test_two_pending_reviews_go_one_by_one(kb):
    s, net = armed(kb), Net()
    for _ in range(2):
        submit(kb)
    collect(kb.conn, s)
    run(kb, s, net)
    assert len(net.hooks()) == 2


def test_contributions_and_proposals_merge_together(kb):
    s, net = armed(kb), Net()
    submit(kb)
    submit(kb)
    propose_delete(kb)
    collect(kb.conn, s)
    assert [r["kind"] for r in rows(kb)] == ["contribution_pending"] * 2 + ["proposal_pending"]
    run(kb, s, net)
    assert len(net.hooks()) == 1
    text = net.card_text(net.hooks()[0])
    assert "3 条新的待审" in text and "提案" in text and "贡献" in text


def test_merged_rows_that_were_withdrawn_are_not_counted_in(kb):
    s, net = armed(kb), Net()
    made = [submit(kb) for _ in range(4)]
    collect(kb.conn, s)
    C.withdraw(kb.conn, V(kb, "zhangsan"), made[0].id)
    assert run(kb, s, net) == {"sent": 3, "retry": 0, "skipped": 1}
    assert statuses(kb) == ["skipped", "sent", "sent", "sent"]
    assert len(net.hooks()) == 1 and "3 条新的待审" in net.card_text(net.hooks()[0])
    text = net.card_text(net.hooks()[0])
    assert f"#{made[0].id} ·" not in text and f"#{made[1].id} ·" in text


def test_a_failed_merge_fails_every_row_alike_and_retries_merged(kb):
    s, net = armed(kb), Net()
    for _ in range(3):
        submit(kb)
    collect(kb.conn, s)
    net.hook = (200, b'{"code":11232,"msg":"frequency limited psm[bot.api]"}')
    assert run(kb, s, net) == {"sent": 0, "retry": 3, "skipped": 0}
    assert [(r["status"], r["attempts"]) for r in rows(kb)] == [("pending", 1)] * 3
    assert {r["error"] for r in rows(kb)} == {"Lark 返回 11232：frequency limited psm[bot.api]"}
    net.hook = OK
    assert run(kb, s, net, now=later(1))["sent"] == 3
    assert len(net.hooks()) == 2, "重试时三条还是同一批，照样合成一条"


# ── 复核：发之前再看一眼 ─────────────────────────────────────────


def test_withdrawn_between_collect_and_deliver_is_skipped(kb):
    s, net = armed(kb), Net()
    c = submit(kb)
    collect(kb.conn, s)
    C.withdraw(kb.conn, V(kb, "zhangsan"), c.id)
    assert run(kb, s, net) == {"sent": 0, "retry": 0, "skipped": 1}
    [row] = rows(kb)
    assert (row["status"], row["error"]) == ("skipped", "状态已变")
    assert net.calls == []


def test_a_proposal_that_landed_meanwhile_is_skipped(kb):
    s, net = armed(kb), Net()
    p = propose_delete(kb)
    collect(kb.conn, s)
    P.reject(kb.conn, V(kb, "boss"), p.id, "不删")
    assert run(kb, s, net)["skipped"] == 1 and net.calls == []


@pytest.mark.parametrize("kind", ["digest", "alert_push"])
def test_a_digest_or_alert_left_over_from_a_long_pause_is_not_sent(kb, kind):
    """机器人停用了两个月才重新配上：当时没发出去的摘要和告警已经不是现在的事了。"""
    s, net = armed(kb), Net()
    timed(kb, kind, later(-60 * 24))
    assert run(kb, s, net) == {"sent": 0, "retry": 0, "skipped": 1}
    [row] = rows(kb)
    assert (row["status"], row["error"]) == ("skipped", deliver.SKIP_STALE) and net.calls == []


@pytest.mark.parametrize("kind", ["digest", "alert_push"])
def test_an_old_digest_or_alert_retried_by_hand_still_goes_out(kb, kind):
    """``canon notify retry`` 是人点名要重发的，不按过期算。"""
    s, net = armed(kb), Net()
    nid = timed(kb, kind, later(-60 * 24))
    run(kb, s, net)
    assert outbox.retry(kb.conn, nid)
    assert run(kb, s, net)["sent"] == 1


def test_a_backed_off_alert_is_not_stale(kb):
    s, net = armed(kb), Net()
    timed(kb, "alert_push", later(-3))
    assert run(kb, s, net)["sent"] == 1


def test_a_review_that_is_still_pending_is_sent_however_old(kb):
    """待审的发之前按当前状态复核过：还没审，就还值得说。"""
    s, net = armed(kb), Net()
    submit(kb)
    collect(kb.conn, s)
    assert run(kb, s, net, now=later(60 * 24))["sent"] == 1


def test_a_deleted_subject_is_skipped(kb):
    s, net = armed(kb), Net()
    c = submit(kb)
    collect(kb.conn, s)
    kb.conn.execute("DELETE FROM contribution WHERE id = ?", (c.id,))
    assert run(kb, s, net)["skipped"] == 1 and statuses(kb) == ["skipped"]


def test_an_unknown_kind_is_skipped(kb):
    s, net = armed(kb), Net()
    outbox.enqueue(kb.conn, channel="group", kind="from_the_future", subject_kind="system", subject_id=0,
                   payload={}, dedup_key="x")
    assert run(kb, s, net)["skipped"] == 1 and net.calls == []


# ── 群卡片的内容 ─────────────────────────────────────────────────


def test_group_card_has_no_doc_name_or_quote(kb):
    marks = {
        "basename": "MARK-BASENAME-7f3a",
        "quote": "MARK-QUOTE-7f3a",
        "description": "MARK-DESC-7f3a",
        "suggestion": "MARK-SUGG-7f3a",
        "note": "MARK-NOTE-7f3a",
        "rationale": "MARK-RATIONALE-7f3a",
    }
    s, net = armed(kb), Net()
    c = submit(kb, description=marks["description"], quote=marks["quote"], suggestion=marks["suggestion"])
    kb.conn.execute("UPDATE contribution SET target_basename = ? WHERE id = ?", (marks["basename"], c.id))
    p = propose_delete(kb)
    kb.conn.execute("UPDATE proposal SET rationale = ?, content = ? WHERE id = ?", (marks["rationale"], marks["quote"], p.id))
    collect(kb.conn, s)
    run(kb, s, net)
    assert len(net.hooks()) == 2
    for call in net.hooks():
        text = net.card_text(call)
        for label, mark in marks.items():
            assert mark not in text, f"群卡片里漏了 {label}"
    # 合并的那一种也一样
    more = [submit(kb, description=marks["description"], quote=marks["quote"]) for _ in range(3)]
    for m in more:
        kb.conn.execute("UPDATE contribution SET target_basename = ? WHERE id = ?", (marks["basename"], m.id))
    collect(kb.conn, s)
    run(kb, s, net)
    assert len(net.hooks()) == 3
    for mark in marks.values():
        assert mark not in net.card_text(net.hooks()[-1])


# ── 用户可控的值不能被当成富文本（N1） ──────────────────────────────
AT_ALL = "<at id=all></at>"
HOSTILE_DIR = f"program/{AT_ALL}"


def _tags(node):
    """一张卡片 JSON 里出现过的全部 ``tag`` 取值（含嵌套）。"""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "tag":
                yield value
            yield from _tags(value)
    elif isinstance(node, list):
        for value in node:
            yield from _tags(value)


def _card_of(call):
    """一次发送里的卡片对象（body.card）。"""
    return json.loads(call[2].decode("utf-8"))["card"]


def _only_plain_text(call):
    card = _card_of(call)
    assert "lark_md" not in call[2].decode("utf-8"), "整个请求体里都不许出现 lark_md"
    assert set(_tags(card)) <= {"plain_text", "div", "action", "button"}
    return card


def test_a_hostile_directory_cannot_inject_rich_text_into_a_single_group_card(kb):
    s, net = armed(kb), Net()
    submit(kb, type="missing", description="缺了东西", basename=None, quote=None, directory=HOSTILE_DIR)
    collect(kb.conn, s)
    assert run(kb, s, net) == {"sent": 1, "retry": 0, "skipped": 0}
    [call] = net.hooks()
    card = _only_plain_text(call)
    assert f"目录：{HOSTILE_DIR}" in card["elements"][0]["text"]["content"], "照字面显示，不被解释"


def test_a_hostile_directory_cannot_inject_rich_text_into_a_merged_group_card(kb):
    s, net = armed(kb), Net()
    for _ in range(3):
        submit(kb, type="missing", description="缺了东西", basename=None, quote=None, directory=HOSTILE_DIR)
    collect(kb.conn, s)
    run(kb, s, net)
    [call] = net.hooks()
    card = _only_plain_text(call)
    assert "3 条新的待审" in card["header"]["title"]["content"]
    assert HOSTILE_DIR in card["elements"][0]["text"]["content"]


def test_a_hostile_directory_cannot_inject_rich_text_into_a_proposal_card(kb):
    s, net = armed(kb), Net()
    p = P.submit(kb.conn, V(kb, "lisi"), kind="move", target_basename="crm-Customer", rationale="挪一下",
                 target_zone="program/apis", target_dir="<at id=all></at>")
    assert p.status == "pending"
    collect(kb.conn, s)
    run(kb, s, net)
    [call] = net.hooks()
    card = _only_plain_text(call)
    assert AT_ALL in card["elements"][0]["text"]["content"]


def test_the_button_label_and_url_carry_nothing_user_controlled(kb):
    s, net = armed(kb), Net()
    c = submit(kb, type="missing", description="缺了东西", basename=None, quote=None, directory=HOSTILE_DIR)
    collect(kb.conn, s)
    run(kb, s, net)
    [button] = _card_of(net.hooks()[0])["elements"][-1]["actions"]
    assert button["text"] == {"tag": "plain_text", "content": "去审核"}
    assert button["url"] == f"{PUBLIC}/review/c/{c.id}"


# ── 渲染细节 ─────────────────────────────────────────────────────


def _one(kb, **where):
    [r] = [outbox._row(r) for r in rows(kb, **where)]
    return r


def _lines(card):
    return card["elements"][0]["text"]["content"].split("\n")


def test_render_proposal_pending_card(kb):
    s = armed(kb)
    p = propose_delete(kb)
    collect(kb.conn, s)
    row = _one(kb)
    assert render.render(kb.conn, s, row)["header"]["title"]["content"] == f"新提案待审 #{p.id}"
    card = render.render(kb.conn, s, row)
    assert _lines(card) == ["动作：删除", "提交人：李四", "目录：program/apis/crm"]
    assert card["elements"][-1]["actions"][0]["url"] == f"{PUBLIC}/review/p/{p.id}"
    P.reject(kb.conn, V(kb, "boss"), p.id, "不删")
    assert render.render(kb.conn, s, row) is None, "提案已经被审过：发前复核不过"


def test_render_uses_display_name_or_username(kb):
    s = armed(kb)
    create_user(kb.conn, "nameless", "pw-123456", roles=["qa"])
    submit(kb, "nameless")
    submit(kb, "zhangsan")
    collect(kb.conn, s)
    first, second = (render.render(kb.conn, s, outbox._row(r)) for r in rows(kb))
    assert "提交人：nameless" in _lines(first) and "提交人：张三" in _lines(second)


def test_group_rows_use_the_group_hook(kb):
    s, net = armed(kb), Net()
    submit(kb)
    collect(kb.conn, s)
    run(kb, s, net)
    assert net.hooks()[0][0] == HOOK


# ── 测试消息 ─────────────────────────────────────────────────────


def test_send_test_goes_straight_out_and_never_into_the_table(kb):
    s, net = S(kb), Net()
    deliver.send_test(s, transport=net)
    [(url, _, body)] = net.hooks()
    assert url == HOOK
    data = json.loads(body.decode("utf-8"))
    assert data["sign"], "配了签名密钥就带签名"
    card = data["card"]
    assert card["header"]["title"]["content"] == "测试消息"
    assert "通知机器人" in card["elements"][0]["text"]["content"]
    assert rows(kb) == []


def test_send_test_has_no_channel_any_more(kb):
    assert "channel" not in inspect.signature(deliver.send_test).parameters
    assert "email" not in inspect.signature(deliver.send_test).parameters
    with pytest.raises(TypeError):
        deliver.send_test(S(kb), "group", transport=Net())  # type: ignore[call-arg]


def test_send_test_on_an_unconfigured_bot_points_at_the_system_settings_page(kb):
    net = Net()
    for lark_settings in (None, LarkSettings()):
        with pytest.raises(ValueError) as exc:
            deliver.send_test(S(kb, lark_settings), transport=net)
        assert str(exc.value) == "通知机器人没配（在「系统设置」里配通知机器人）"
        assert "CANON_" not in str(exc.value)
    assert net.calls == []


def test_send_test_names_who_triggered_it(kb):
    """测试消息不能匿名：群里的人得看得出是谁点的。"""
    net = Net()
    deliver.send_test(S(kb), actor="zhangsan", transport=net)
    assert "由 zhangsan 触发" in _card_of(net.hooks()[0])["elements"][0]["text"]["content"].split("\n")


def test_send_test_actor_is_optional_and_then_the_line_is_simply_left_out(kb):
    net = Net()
    deliver.send_test(S(kb), transport=net)
    assert "触发" not in _card_of(net.hooks()[0])["elements"][0]["text"]["content"]


def test_the_actor_in_a_test_card_is_plain_text_too(kb):
    net = Net()
    deliver.send_test(S(kb), actor="<at id=all></at>", transport=net)
    [call] = net.hooks()
    assert "lark_md" not in call[2].decode("utf-8")
    assert "由 <at id=all></at> 触发" in _card_of(call)["elements"][0]["text"]["content"]


def test_send_test_lark_errors_propagate_without_the_url(kb):
    net = Net()
    net.hook = (200, b'{"code":19021,"msg":"sign match fail"}')
    with pytest.raises(LarkError) as e:
        deliver.send_test(S(kb), transport=net)
    assert e.value.code == 19021 and "SECRET-TOKEN" not in str(e.value)
    net.error = OSError(HOOK)
    with pytest.raises(LarkError) as e2:
        deliver.send_test(S(kb), transport=net)
    assert "SECRET-TOKEN" not in str(e2.value)
