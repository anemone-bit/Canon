"""收集器（任务 1）：按游标读贡献事件流水与审计流水，复核当前状态，写进待发队列。

人物（wb 夹具的库里建号，沿用 tests/test_worker.py 的做法）：
zhangsan（qa，提交人）、lisi（dev，program 的写权限者）、boss（admin）。

通知只发进通知机器人的群：贡献 / 提案 / 技能的「待审」入队，处理结果、认领过期等原来发私信的事件现在不通知。
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import time

import pytest

from canon.core import audit
from canon.core.audit import CST
from canon.core.config import LarkSettings
from canon.core.db import connect, get_meta
from canon.identity.access import set_role_write_scopes, viewer_from_db
from canon.identity.users import create_user
from canon.notify import collect as collect_mod
from canon.notify import outbox
from canon.notify.collect import CURSOR_AUDIT, CURSOR_EVENT, collect
from canon.writeback import contributions as C
from canon.writeback import proposals as P

HOOK = "https://open.larksuite.com/open-apis/bot/v2/hook/abc"
GROUP_ONLY = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK})
OLD = "# crm · CustomerController"
ZERO = {"enqueued": 0, "skipped": 0}


@pytest.fixture
def kb(wb):
    for name, roles, display in (("zhangsan", ["qa"], "张三"), ("lisi", ["dev"], "李四"), ("boss", ["admin"], "老板")):
        create_user(wb.conn, name, "pw-123456", roles=roles, display_name=display)
    set_role_write_scopes(wb.conn, "dev", [("program", True)])
    return wb


def V(kb, name):
    return viewer_from_db(kb.conn, name, write_allowed=True)


def S(kb, lark=GROUP_ONLY, **overrides):
    """通知生效的 Settings：写回开着（夹具已开）、配了对外地址、配了 Lark。"""
    return dataclasses.replace(kb.settings, public_url="https://canon.example", lark=lark, **overrides)


def submit(kb, who="zhangsan", *, now=None, **kw):
    args = dict(type="error", description="标题少了中文名", basename="crm-Customer", quote=OLD)
    args.update(kw)
    return C.submit(kb.conn, kb.settings, V(kb, who), now=now, **args)


def rows(kb, **where):
    sql = "SELECT * FROM notification"
    if where:
        sql += " WHERE " + " AND ".join(f"{k} = ?" for k in where)
    return kb.conn.execute(sql + " ORDER BY id", tuple(where.values())).fetchall()


def max_id(kb, table):
    return kb.conn.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()[0]


def arm(kb, settings):
    """第一次 collect：只落游标，不入队（把「首次启用」那一轮消耗掉）。"""
    assert collect(kb.conn, settings) == ZERO


# ── 首次启用 / 幂等 / 游标 ───────────────────────────────────────


def test_first_enable_does_not_replay_history(kb):
    s = S(kb)
    submit(kb)
    submit(kb)
    assert collect(kb.conn, s) == ZERO
    assert rows(kb) == []
    assert get_meta(kb.conn, CURSOR_EVENT) == str(max_id(kb, "contribution_event"))
    assert get_meta(kb.conn, CURSOR_AUDIT) == str(max_id(kb, "audit"))

    c = submit(kb)
    assert collect(kb.conn, s) == {"enqueued": 1, "skipped": 0}
    [row] = rows(kb)
    assert (row["channel"], row["kind"], row["status"], row["recipient"]) == ("group", "contribution_pending", "pending", "")
    assert (row["subject_kind"], row["subject_id"]) == ("contribution", c.id)
    event_id = kb.conn.execute(
        "SELECT id FROM contribution_event WHERE contribution_id = ? AND action = 'submit'", (c.id,)
    ).fetchone()["id"]
    assert row["dedup_key"] == f"ce:{event_id}:group:"
    assert row["next_try_at"] is not None, "新行立刻可发"


def test_first_enable_on_empty_tables_sets_cursors_to_zero(kb):
    arm(kb, S(kb))
    assert get_meta(kb.conn, CURSOR_EVENT) == "0" and get_meta(kb.conn, CURSOR_AUDIT) == "0"


def test_collect_twice_no_duplicates(kb):
    s = S(kb)
    arm(kb, s)
    submit(kb)
    assert collect(kb.conn, s) == {"enqueued": 1, "skipped": 0}
    assert collect(kb.conn, s) == ZERO
    assert len(rows(kb)) == 1


def test_cursor_survives_new_connection(kb):
    s = S(kb)
    arm(kb, s)
    a = submit(kb)
    assert collect(kb.conn, s) == {"enqueued": 1, "skipped": 0}
    b = submit(kb)
    other = connect(kb.settings.db_path)
    try:
        assert collect(other, s) == {"enqueued": 1, "skipped": 0}, "接着读，不重复 a、不漏 b"
        assert collect(other, s) == ZERO
    finally:
        other.close()
    assert [r["subject_id"] for r in rows(kb)] == [a.id, b.id]


def test_a_partly_missing_cursor_pair_is_filled_in_and_that_round_enqueues_nothing(kb):
    s = S(kb)
    arm(kb, s)
    submit(kb)
    kb.conn.execute("DELETE FROM meta WHERE key = ?", (CURSOR_AUDIT,))
    assert collect(kb.conn, s) == ZERO
    assert get_meta(kb.conn, CURSOR_AUDIT) == str(max_id(kb, "audit"))
    assert collect(kb.conn, s) == {"enqueued": 1, "skipped": 0}, "另一个游标没动，下一轮照常读到"


def test_disabled_notify_touches_nothing(kb):
    submit(kb)
    meta_before = kb.conn.execute("SELECT key, value FROM meta ORDER BY key").fetchall()
    for settings in (
        dataclasses.replace(kb.settings, public_url="https://canon.example"),  # 没配 lark
        dataclasses.replace(kb.settings, lark=GROUP_ONLY),  # 没配 public_url
        S(kb, writeback_enabled=False),  # 写回关着
        None,
    ):
        assert collect(kb.conn, settings) == ZERO
    assert get_meta(kb.conn, CURSOR_EVENT) is None and get_meta(kb.conn, CURSOR_AUDIT) is None
    assert kb.conn.execute("SELECT key, value FROM meta ORDER BY key").fetchall() == meta_before
    assert rows(kb) == []


def test_collect_leaves_no_open_transaction(kb):
    s = S(kb)
    arm(kb, s)
    submit(kb)
    collect(kb.conn, s)
    assert not kb.conn.in_transaction


# ── 复核与时效 ───────────────────────────────────────────────────


def test_withdrawn_before_collect_is_skipped(kb):
    s = S(kb)
    arm(kb, s)
    c = submit(kb)
    C.withdraw(kb.conn, V(kb, "zhangsan"), c.id)
    assert collect(kb.conn, s) == {"enqueued": 0, "skipped": 1}
    [row] = rows(kb)
    assert (row["status"], row["error"], row["next_try_at"]) == ("skipped", "状态已变", None)
    assert outbox.due(kb.conn, now=datetime.datetime.now(CST) + datetime.timedelta(days=1)) == []


def test_events_older_than_24h_only_advance_cursor(kb):
    s = S(kb)
    arm(kb, s)
    now = datetime.datetime.now(CST)
    submit(kb, now=now - datetime.timedelta(hours=25))
    assert collect(kb.conn, s, now=now) == ZERO
    assert rows(kb) == []
    assert get_meta(kb.conn, CURSOR_EVENT) == str(max_id(kb, "contribution_event")), "游标照样往前走"
    fresh = submit(kb, now=now - datetime.timedelta(hours=23))
    assert collect(kb.conn, s, now=now) == {"enqueued": 1, "skipped": 0}
    assert [r["subject_id"] for r in rows(kb)] == [fresh.id]


def test_old_audit_rows_only_advance_cursor_too(kb):
    s = S(kb)
    arm(kb, s)
    now = datetime.datetime.now(CST)
    p = P.submit(kb.conn, V(kb, "lisi"), kind="delete", target_basename="crm-Customer", rationale="下线",
                 now=now - datetime.timedelta(hours=30))
    assert p.status == "pending"
    assert collect(kb.conn, s, now=now) == ZERO
    assert rows(kb) == []
    assert get_meta(kb.conn, CURSOR_AUDIT) == str(max_id(kb, "audit"))


# ── 处理结果不再通知（原来发私信） ────────────────────────────────
def _adopt(kb, c, reviewer="boss"):
    return C.mark_landed(kb.conn, c.id, reviewer=reviewer, commit="abc1234", note="好")


def test_review_results_notify_nobody_only_the_pending_announcement_is_collected(kb):
    s = S(kb)
    arm(kb, s)
    lisi = V(kb, "lisi")
    a = submit(kb)  # 采纳
    _adopt(kb, a)
    b = submit(kb)  # 转待修复 → 修复
    C.send_to_todo(kb.conn, kb.settings, lisi, b.id, note="要核实")
    C.mark_fixed(kb.conn, b.id, fixer="lisi", commit="def5678", note="改了")
    c = submit(kb)  # 驳回
    C.reject(kb.conn, lisi, c.id, "库里是对的")
    d = submit(kb)  # 转待修复 → 判定无需修改
    C.send_to_todo(kb.conn, kb.settings, lisi, d.id, note="要核实")
    C.close(kb.conn, kb.settings, lisi, d.id, "核实过了，库里是对的")
    collect(kb.conn, s)
    # 四次提交各一条「新贡献待审」，其余动作（采纳 / 转待修复 / 修复 / 驳回 / 判定无需修改）一条都没有
    got = [(r["channel"], r["kind"], r["subject_id"], r["recipient"]) for r in rows(kb)]
    assert got == [("group", "contribution_pending", x.id, "") for x in (a, b, c, d)]
    assert all(r["status"] == "skipped" and r["error"] == "状态已变" for r in rows(kb)), "提交的行复核时早已处理完了"
    # 提交人重新打开 c：回到待审，群里再来一条
    C.reopen(kb.conn, kb.settings, V(kb, "zhangsan"), c.id, "我有新依据")
    collect(kb.conn, s)
    last = rows(kb)[-1]
    assert (last["channel"], last["kind"], last["subject_id"], last["status"]) == (
        "group", "contribution_pending", c.id, "pending",
    )


def test_a_claim_expiry_notifies_nobody(kb):
    s = S(kb)
    arm(kb, s)
    c = submit(kb)
    C.send_to_todo(kb.conn, kb.settings, V(kb, "boss"), c.id, note="要核实")
    C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    collect(kb.conn, s)
    before = [(r["id"], r["kind"]) for r in rows(kb)]
    assert before == [(before[0][0], "contribution_pending")]
    later = datetime.datetime.now(CST) + datetime.timedelta(days=8)
    assert C.expire_claims(kb.conn, now=later) == 1
    collect(kb.conn, s, now=later)
    assert [(r["id"], r["kind"]) for r in rows(kb)] == before, "过期释放没有产生任何通知"


def test_only_the_group_channel_is_ever_written(kb):
    s = S(kb)
    arm(kb, s)
    c = submit(kb)
    _adopt(kb, c)
    p = P.submit(kb.conn, V(kb, "lisi"), kind="delete", target_basename="crm-Customer", rationale="下线")
    P.approve(kb.conn, V(kb, "boss"), p.id, "行")
    collect(kb.conn, s)
    assert {r["channel"] for r in rows(kb)} == {"group"}
    assert {r["recipient"] for r in rows(kb)} == {""}


# ── 内容不出硬墙 ─────────────────────────────────────────────────

MARKS = {
    "basename": "MARK-BASENAME-7f3a",
    "quote": "MARK-QUOTE-7f3a",
    "description": "MARK-DESC-7f3a",
    "suggestion": "MARK-SUGG-7f3a",
    "note": "MARK-NOTE-7f3a",
    "rationale": "MARK-RATIONALE-7f3a",
}


def _all_payload_text(kb) -> str:
    return "\n".join(r["payload"] for r in kb.conn.execute("SELECT payload FROM notification"))


def test_group_payload_carries_no_content(kb):
    s = S(kb)
    arm(kb, s)
    c = submit(kb, description=MARKS["description"], quote=MARKS["quote"], suggestion=MARKS["suggestion"])
    kb.conn.execute("UPDATE contribution SET target_basename = ? WHERE id = ?", (MARKS["basename"], c.id))
    C.reject(kb.conn, V(kb, "lisi"), c.id, MARKS["note"])  # 审核备注同样不许进 payload
    collect(kb.conn, s)

    [row] = rows(kb)
    text = _all_payload_text(kb)
    for label, mark in MARKS.items():
        assert mark not in text, f"{label} 的特征串漏进了 payload"
    assert json.loads(row["payload"]) == {"id": c.id, "type": "error", "author": "zhangsan", "dir": "program/apis/crm"}


def test_proposal_payload_carries_no_content(kb):
    s = S(kb)
    arm(kb, s)
    p = P.submit(kb.conn, V(kb, "lisi"), kind="delete", target_basename="crm-Customer", rationale=MARKS["rationale"])
    kb.conn.execute(
        "UPDATE proposal SET content = ?, target_filename = ? WHERE id = ?",
        (MARKS["description"], MARKS["basename"], p.id),
    )
    P.approve(kb.conn, V(kb, "boss"), p.id, MARKS["note"])
    collect(kb.conn, s)
    assert [r["kind"] for r in rows(kb)] == ["proposal_pending"]
    text = _all_payload_text(kb)
    for label, mark in MARKS.items():
        assert mark not in text, f"{label} 的特征串漏进了 payload"


# ── 提案 ─────────────────────────────────────────────────────────


def test_proposal_submit_enqueues_group_and_admin_direct_landing_does_not(kb):
    s = S(kb)
    arm(kb, s)
    mine = P.submit(kb.conn, V(kb, "lisi"), kind="delete", target_basename="crm-Customer", rationale="接口下线了")
    # admin 的直接落库（API 的 apply=true）：覆盖闸门提交，再自己批自己
    direct = P.submit(
        kb.conn, V(kb, "boss"), kind="delete", target_basename="crm-库表结构", rationale="下线", override_gates=True
    )
    P.approve(kb.conn, V(kb, "boss"), direct.id, "管理员直接操作", change_type="admin")  # admin 的直接落库：提交即通过
    collect(kb.conn, s)

    [pending] = [r for r in rows(kb, subject_kind="proposal") if r["status"] == "pending"]
    assert (pending["channel"], pending["kind"], pending["subject_id"]) == ("group", "proposal_pending", mine.id)
    assert json.loads(pending["payload"]) == {
        "id": mine.id, "kind": "delete", "author": "lisi", "dirs": P._involved(kb.conn, mine),
    }
    assert json.loads(pending["payload"])["dirs"] == ["program/apis/crm"]
    # 直接落库的那条：没有 pending 行（有 skipped 的「状态已变」也行）
    assert [r for r in rows(kb, subject_kind="proposal", subject_id=direct.id) if r["status"] == "pending"] == []


def test_proposal_decisions_notify_nobody(kb):
    s = S(kb)
    arm(kb, s)
    ok = P.submit(kb.conn, V(kb, "lisi"), kind="delete", target_basename="crm-Customer", rationale="下线")
    no = P.submit(kb.conn, V(kb, "lisi"), kind="delete", target_basename="crm-Customer", rationale="也下线")
    P.approve(kb.conn, V(kb, "boss"), ok.id, "行")
    P.reject(kb.conn, V(kb, "boss"), no.id, "不行")
    assert collect(kb.conn, s) == {"enqueued": 0, "skipped": 2}
    # 只有两条「新提案待审」的群消息：提案已经转走，状态已变；通过 / 驳回本身不通知
    got = [(r["kind"], r["subject_id"], r["status"], r["error"]) for r in rows(kb)]
    assert got == [("proposal_pending", ok.id, "skipped", "状态已变"), ("proposal_pending", no.id, "skipped", "状态已变")]
    assert get_meta(kb.conn, CURSOR_AUDIT) == str(max_id(kb, "audit")), "通过 / 驳回的审计行读都不读，游标照样越过"


def test_a_proposal_audit_dedups_per_audit_row(kb):
    s = S(kb)
    arm(kb, s)
    p = P.submit(kb.conn, V(kb, "lisi"), kind="delete", target_basename="crm-Customer", rationale="下线")
    collect(kb.conn, s)
    collect(kb.conn, s)
    [row] = rows(kb)
    audit_id = kb.conn.execute(
        "SELECT id FROM audit WHERE action = 'proposal_submit' AND json_extract(detail, '$.id') = ?", (p.id,)
    ).fetchone()["id"]
    assert row["dedup_key"] == f"au:{audit_id}:group:"


# ── 没有新事件的轮次不拿写锁（N6） ──────────────────────────────────
def test_an_idle_round_takes_no_write_lock_so_a_busy_database_does_not_stall_it(kb):
    s = S(kb)
    arm(kb, s)
    submit(kb)
    assert collect(kb.conn, s) == {"enqueued": 1, "skipped": 0}
    other = connect(kb.settings.db_path)
    try:
        other.execute("BEGIN IMMEDIATE")  # 别的连接占着写锁
        started = time.monotonic()
        assert collect(kb.conn, s) == ZERO, "没有新行：立刻返回，不抛 database is locked"
        assert time.monotonic() - started < 1.0, "没有等 busy timeout"
        assert not kb.conn.in_transaction
    finally:
        other.rollback()
        other.close()


def test_an_idle_round_does_not_open_a_transaction_at_all(kb):
    s = S(kb)
    arm(kb, s)
    statements = []
    kb.conn.set_trace_callback(statements.append)
    try:
        assert collect(kb.conn, s) == ZERO
    finally:
        kb.conn.set_trace_callback(None)
    assert not any(st.lstrip().upper().startswith(("BEGIN", "INSERT", "UPDATE", "DELETE")) for st in statements)


def test_a_round_with_new_rows_still_writes_and_advances_the_cursors(kb):
    s = S(kb)
    arm(kb, s)
    submit(kb)
    audit.record(kb.conn, "lisi", "export", {})  # 不相干的审计行：游标也要越过它
    assert collect(kb.conn, s) == {"enqueued": 1, "skipped": 0}
    assert get_meta(kb.conn, CURSOR_EVENT) == str(max_id(kb, "contribution_event"))
    assert get_meta(kb.conn, CURSOR_AUDIT) == str(max_id(kb, "audit"))


# ── 坏行不拖垮一轮 ───────────────────────────────────────────────


def test_bad_rows_are_skipped_and_the_cursor_moves_on(kb):
    s = S(kb)
    arm(kb, s)
    good = submit(kb)
    kb.conn.execute("PRAGMA foreign_keys = OFF")
    kb.conn.execute(  # 对象查不到（贡献已被删）
        "INSERT INTO contribution_event (contribution_id, ts, actor, action, detail) VALUES (9999, ?, 'zhangsan', 'submit', '{}')",
        (audit.now_iso(),),
    )
    kb.conn.execute("PRAGMA foreign_keys = ON")
    kb.conn.execute(  # detail 不是 JSON
        "INSERT INTO contribution_event (contribution_id, ts, actor, action, detail) VALUES (?, ?, 'zhangsan', 'submit', 'not json')",
        (good.id, audit.now_iso()),
    )
    kb.conn.execute(  # detail 是 JSON 但不是对象
        "INSERT INTO contribution_event (contribution_id, ts, actor, action, detail) VALUES (?, ?, 'zhangsan', 'submit', '[1]')",
        (good.id, audit.now_iso()),
    )
    kb.conn.execute(  # ts 乱写
        "INSERT INTO contribution_event (contribution_id, ts, actor, action, detail) VALUES (?, 'garbage', 'lisi', 'submit', '{}')",
        (good.id,),
    )
    for detail in ("not json", "{}", '{"id": "x"}', '{"id": 99999}', "[]"):  # 审计：坏 JSON、缺 id、id 不是数、提案不存在
        kb.conn.execute(
            "INSERT INTO audit (ts, actor, action, detail) VALUES (?, 'lisi', 'proposal_submit', ?)",
            (audit.now_iso(), detail),
        )
    last = submit(kb)

    assert collect(kb.conn, s) == {"enqueued": 2, "skipped": 0}  # 不抛；只有 good、last 两条是好的
    assert {r["subject_id"] for r in rows(kb)} == {good.id, last.id}
    assert get_meta(kb.conn, CURSOR_EVENT) == str(max_id(kb, "contribution_event"))
    assert get_meta(kb.conn, CURSOR_AUDIT) == str(max_id(kb, "audit"))
    assert collect(kb.conn, s) == ZERO


def test_an_unreadable_proposal_row_is_skipped_not_fatal(kb):
    s = S(kb)
    arm(kb, s)
    broken = P.submit(kb.conn, V(kb, "lisi"), kind="delete", target_basename="crm-Customer", rationale="下线")
    kb.conn.execute("UPDATE proposal SET evidence_refs = 'not json' WHERE id = ?", (broken.id,))  # proposals.get 读它会抛
    good = submit(kb)
    assert collect(kb.conn, s) == {"enqueued": 1, "skipped": 0}
    assert [(r["subject_kind"], r["subject_id"]) for r in rows(kb)] == [("contribution", good.id)]
    assert get_meta(kb.conn, CURSOR_AUDIT) == str(max_id(kb, "audit")), "坏的那行也算读过，游标照样往前"


# ── 批量与事务 ───────────────────────────────────────────────────


def test_a_full_batch_moves_the_cursor_to_the_last_row_read(kb, monkeypatch):
    monkeypatch.setattr(collect_mod, "BATCH", 4)  # 一次提交写两行流水（submit + triage_skipped）：一批正好两条贡献
    s = S(kb)
    arm(kb, s)
    ids = [submit(kb).id for _ in range(5)]
    assert [collect(kb.conn, s)["enqueued"] for _ in range(4)] == [2, 2, 1, 0]
    assert [r["subject_id"] for r in rows(kb)] == ids


def test_audit_batches_skip_over_unrelated_rows_and_stop_at_the_upper_bound(kb, monkeypatch):
    monkeypatch.setattr(collect_mod, "BATCH", 2)
    s = S(kb)
    arm(kb, s)
    p = P.submit(kb.conn, V(kb, "lisi"), kind="delete", target_basename="crm-Customer", rationale="下线")  # 第 1 条
    for _ in range(2):  # 第 2、3 条，每条前面各垫一行不相干的审计
        audit.record(kb.conn, "lisi", "export", {})
        audit.record(kb.conn, "lisi", "proposal_submit", {"id": p.id})
    audit.record(kb.conn, "lisi", "export", {})
    assert collect(kb.conn, s)["enqueued"] == 2
    assert get_meta(kb.conn, CURSOR_AUDIT) != str(max_id(kb, "audit")), "读满了：只推进到最后读到的那一行"
    assert collect(kb.conn, s)["enqueued"] == 1
    assert get_meta(kb.conn, CURSOR_AUDIT) == str(max_id(kb, "audit")), "没读满：直接推到读之前的 max(id)"
    assert collect(kb.conn, s) == ZERO
    assert len(rows(kb)) == 3


def test_a_failure_midway_rolls_back_rows_and_cursors_together(kb, monkeypatch):
    s = S(kb)
    arm(kb, s)
    cursors = (get_meta(kb.conn, CURSOR_EVENT), get_meta(kb.conn, CURSOR_AUDIT))
    submit(kb)
    submit(kb)
    real = outbox.enqueue
    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise ValueError("入队炸了")  # 故意用 ValueError：「读懂一行」的保护只管读，不该吞到入队这一步
        return real(*args, **kwargs)

    monkeypatch.setattr(collect_mod.outbox, "enqueue", flaky)
    with pytest.raises(ValueError, match="入队炸了"):
        collect(kb.conn, s)
    assert not kb.conn.in_transaction
    assert rows(kb) == [], "第一条也一起回滚"
    assert (get_meta(kb.conn, CURSOR_EVENT), get_meta(kb.conn, CURSOR_AUDIT)) == cursors

    monkeypatch.setattr(collect_mod.outbox, "enqueue", real)
    assert collect(kb.conn, s) == {"enqueued": 2, "skipped": 0}, "下一轮从原游标重来，一条不丢"
