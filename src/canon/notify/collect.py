"""收集器：按游标读 ``contribution_event`` 与 ``audit`` 里新增的行，复核当前状态，写进待发队列。

通知是流水的读者：写回路径一行不改，收集器出任何问题也碰不到落库。每一轮：

1. 通知没生效（``notify.enabled``）→ 什么都不做，**不碰游标**；
2. 游标还不存在（第一次启用）→ 游标设成各表当前的 ``max(id)``，**本轮不入队**——不重放历史；
2b. 两个游标都在、且两张流水表都没有新行（``max(id)`` 没超过游标）→ 直接返回，**连事务都不开**：每 5 秒一轮，
   空转也去抢写锁，库被别的写者占着时 worker 每轮都要卡一个 busy timeout；
3. 整轮包在一个 ``BEGIN IMMEDIATE … COMMIT`` 里：入队与推进游标同生共死，出异常整轮回滚、下一轮从原游标重来；
4. 每行：太旧（早于 ``MAX_AGE_HOURS``）只推进游标；对象查不到、detail 坏了的行跳过；
   否则按词表（``events``）算出该发什么，入队。

入队前**按当前状态复核**：流水行写下之后对象的状态可能已经变了（刚提交就撤回、管理员直接落库），
那一行以 ``skipped`` 入表、原因「状态已变」，不发。

payload 只放渲染要的**标识**（编号、类型、提交人、目录），**绝不放**文档名、引文、说明、建议、
审核备注、提案正文——群里的人未必看得见那篇文档。
"""

from __future__ import annotations

import datetime
import json
import logging
import sqlite3
from dataclasses import dataclass
from typing import Any

from canon.core.audit import CST
from canon.core.db import get_meta, rebuild_transaction, set_meta
from canon.notify import enabled, events, outbox
from canon.skills import store
from canon.writeback import contributions, proposals

CURSOR_EVENT = "notify_cursor_contribution_event"
CURSOR_AUDIT = "notify_cursor_audit"
#: 流水行比这更旧就不通知了（服务停了一阵再起来，不该把积压的旧事一股脑发出去）
MAX_AGE_HOURS = 24
#: 每一轮每种流水至多读多少行
BATCH = 200

SKIP_CHANGED = "状态已变"

log = logging.getLogger("canon.notify")


def collect(conn: sqlite3.Connection, settings: Any, *, now: datetime.datetime | None = None) -> dict[str, int]:
    """收一轮。返回 ``{"enqueued": 新入队待发的行数, "skipped": 新入表即 skipped 的行数}``。"""
    out = {"enqueued": 0, "skipped": 0}
    ok, _ = enabled(settings)
    if not ok or not settings.lark.has_group:  # 没配通知机器人就没有群消息这回事：不入队、不碰游标
        return out
    base = outbox.now_cst(now)
    cutoff = base - datetime.timedelta(hours=MAX_AGE_HOURS)

    # 先**只读**看一眼：游标都在、两张表也都没有新行，这一轮就没有事可做，不拿写锁
    seen_event, seen_audit = _cursor(conn, CURSOR_EVENT), _cursor(conn, CURSOR_AUDIT)
    if (
        seen_event is not None
        and seen_audit is not None
        and _max_id(conn, "contribution_event") <= seen_event
        and _max_id(conn, "audit") <= seen_audit
    ):
        return out

    with rebuild_transaction(conn):  # BEGIN IMMEDIATE … COMMIT，异常回滚
        after_event = _cursor(conn, CURSOR_EVENT)
        after_audit = _cursor(conn, CURSOR_AUDIT)
        if after_event is None or after_audit is None:
            # 第一次启用：把缺的游标放到当前最大 id，历史不重放；本轮到此为止
            if after_event is None:
                set_meta(conn, CURSOR_EVENT, str(_max_id(conn, "contribution_event")))
            if after_audit is None:
                set_meta(conn, CURSOR_AUDIT, str(_max_id(conn, "audit")))
            return out

        new_event = _collect_events(conn, after_event, base, cutoff, out)
        new_audit = _collect_audit(conn, after_audit, base, cutoff, out)
        if new_event != after_event:
            set_meta(conn, CURSOR_EVENT, str(new_event))
        if new_audit != after_audit:
            set_meta(conn, CURSOR_AUDIT, str(new_audit))
    return out


# ── 两条流水 ─────────────────────────────────────────────────────


def _collect_events(conn, after: int, now, cutoff, out) -> int:
    """贡献事件：读 ``id > after`` 的至多 ``BATCH`` 行（不相干的动作也读，读到就算过），游标推到最后一行。"""
    rows = conn.execute(
        "SELECT id, contribution_id, ts, actor, action, detail FROM contribution_event "
        "WHERE id > ? ORDER BY id LIMIT ?",
        (after, BATCH),
    ).fetchall()
    for r in rows:
        for item in _planned("贡献事件", r["id"], _plan_contribution_event, conn, r, cutoff):
            _enqueue(conn, item, out, now=now)
    return rows[-1]["id"] if rows else after


def _collect_audit(conn, after: int, now, cutoff, out) -> int:
    """审计：只读 ``AUDIT_ACTIONS`` 里的动作（审计表里大半是别的）。

    读之前先取一次 ``max(id)`` 当上界：没读满 ``BATCH`` 行，说明 ``(after, 上界]`` 里相干的都读完了，
    游标直接推到上界、不必再扫那一段不相干的行；读满了就只推到最后一行，下一轮接着读。
    """
    upper = _max_id(conn, "audit")
    marks = ", ".join("?" * len(events.AUDIT_ACTIONS))
    rows = conn.execute(
        f"SELECT id, ts, actor, action, detail FROM audit WHERE id > ? AND action IN ({marks}) "
        "ORDER BY id LIMIT ?",
        (after, *events.AUDIT_ACTIONS, BATCH),
    ).fetchall()
    for r in rows:
        plan = _plan_skill_audit if r["action"] in events.SKILL_AUDIT_ACTIONS else _plan_audit
        for item in _planned("审计", r["id"], plan, conn, r, cutoff):
            _enqueue(conn, item, out, now=now)
    return rows[-1]["id"] if len(rows) >= BATCH else max(after, upper)


# ── 一行一行处理：先「读懂这一行」，再入队 ───────────────────────


@dataclass(frozen=True, slots=True)
class _Item:
    """从一行流水里读出来的一条待入队的通知。"""

    target: events.Target
    #: 对象（贡献 / 提案 / 技能版本）此刻的状态，复核用
    status: str
    subject_kind: str
    subject_id: int
    payload: dict[str, Any]
    dedup_key: str


def _planned(label: str, row_id: int, plan, *args) -> list[_Item]:
    """读懂一行流水（detail 解析、对象查找、payload 拼装）；这一步出了差错只丢这一行。

    只有「读懂这一行」被保护：坏数据（detail 不是 JSON、对象已删、提案行本身读不出来）不该让整条流水卡住。
    **入队不在保护里**——库本身出问题（锁、磁盘满）或入队代码有 bug，要让整轮回滚、游标留在原处、下一轮重来，
    吞掉它就等于把游标推过去、丢通知。
    """
    try:
        return plan(*args)
    except sqlite3.Error:
        raise
    except Exception:  # noqa: BLE001 —— 见上
        log.warning("通知：%s #%s 读不懂，已跳过", label, row_id, exc_info=True)
        return []


def _plan_contribution_event(conn, r, cutoff) -> list[_Item]:
    if not _recent(r["ts"], cutoff):
        return []
    detail = _detail(r["detail"])
    c = contributions.get(conn, r["contribution_id"])
    if detail is None or c is None:
        return []
    payload = {"id": c.id, "type": c.type, "author": c.author, "dir": c.target_dir}
    return [
        _Item(t, c.status, "contribution", c.id, payload, f"ce:{r['id']}:{events.GROUP}:")
        for t in events.for_contribution_event(r["action"])
    ]


def _plan_audit(conn, r, cutoff) -> list[_Item]:
    if not _recent(r["ts"], cutoff):
        return []
    detail = _detail(r["detail"])
    pid = None if detail is None else detail.get("id")
    if not isinstance(pid, int) or isinstance(pid, bool):
        return []
    p = proposals.get(conn, pid)
    if p is None:
        return []
    payload = {"id": p.id, "kind": p.kind, "author": p.author, "dirs": proposals._involved(conn, p) or []}
    return [
        _Item(t, p.status, "proposal", p.id, payload, f"au:{r['id']}:{events.GROUP}:")
        for t in events.for_audit(r["action"])
    ]


def _plan_skill_audit(conn, r, cutoff) -> list[_Item]:
    """技能审计：靠 detail 里的 ``version_id`` 找版本行（草稿丢弃、清理之后行可能没了——跳过）。
    群消息只带技能名、版本、上传者。"""
    if not _recent(r["ts"], cutoff):
        return []
    detail = _detail(r["detail"])
    version_id = None if detail is None else detail.get("version_id")
    if not isinstance(version_id, int) or isinstance(version_id, bool):
        return []
    v = store.get_version_by_id(conn, version_id)
    if v is None or v.version is None:
        return []
    payload = {"skill": v.skill, "version": v.version, "uploader": v.uploaded_by}
    return [
        _Item(t, v.status, "skill_version", v.id, payload, f"sk:{v.id}:{t.kind}:{events.GROUP}:")
        for t in events.for_audit(r["action"])
    ]


def _enqueue(conn, item: _Item, out, *, now) -> None:
    """入队一条：对象状态已变的以 skipped 入表（原因见模块说明）。"""
    t = item.target
    skip = SKIP_CHANGED if item.status not in t.expect else None
    nid = outbox.enqueue(
        conn,
        channel=events.GROUP,
        kind=t.kind,
        subject_kind=item.subject_kind,
        subject_id=item.subject_id,
        payload=item.payload,
        dedup_key=item.dedup_key,
        skip=skip,
        now=now,
    )
    if nid is not None:
        out["skipped" if skip else "enqueued"] += 1


# ── 小工具 ───────────────────────────────────────────────────────


def _max_id(conn: sqlite3.Connection, table: str) -> int:
    return conn.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()[0]  # noqa: S608 —— 字面量表名


def _cursor(conn: sqlite3.Connection, key: str) -> int | None:
    """游标。没有、或存的不是整数（被人手改坏了）都当「没有」——按首次启用处理，宁可漏不重放。"""
    raw = get_meta(conn, key)
    try:
        return None if raw is None else int(raw)
    except ValueError:
        return None


def _recent(ts: str, cutoff: datetime.datetime) -> bool:
    """这行流水够新（不早于 ``cutoff``）。时间戳读不懂的行按「不知道多旧」处理——不发。"""
    try:
        when = datetime.datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=CST)
    return when >= cutoff


def _detail(raw: str | None) -> dict[str, Any] | None:
    """流水行的 detail 解成对象；不是合法 JSON、或不是对象 → None（这一行跳过）。"""
    try:
        value = json.loads(raw or "")
    except ValueError:
        return None
    return value if isinstance(value, dict) else None
