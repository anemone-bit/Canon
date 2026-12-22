"""把一行待发通知渲染成 Lark 卡片。

卡片**现查库拼**，``payload`` 只当标识用（编号、对象是谁）：发之前对象可能已经变了，所以这里同时做**发前复核**——
对象没了、状态已不是该通知描述的那个（贡献撤回了、提案被别人审了），一律返回 ``None``，调用方标 ``skipped``。

**卡片里不出现文档名、引文、说明、建议、审核备注**——群里的人未必看得见那篇文档，
只有编号、类型、提交人、目录、数字。

时钟类通知：每日摘要只用 payload 里的六个数；系统告警只用 payload，原因一律是通用话（``reason_public``）：
群里的人不都是管理员，原因全文（可能带路径、git 报错）不外流。
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Sequence
from typing import Any

from canon.notify import lark
from canon.notify.outbox import Notification
from canon.skills import store
from canon.writeback import contributions, proposals

log = logging.getLogger("canon.notify")

#: 合并卡片最多列几条
BATCH_LIST_MAX = 10

PROPOSAL_ACTIONS = {"delete": "删除", "move": "移动", "edit": "修改", "create": "新建"}

#: 系统告警：kind → {状态: 标题}。bad / remind 红色，ok 绿色
_ALERT_TITLES: dict[str, dict[str, str]] = {
    "alert_readiness": {"bad": "写回不可用", "ok": "写回已恢复", "remind": "写回仍不可用"},
    "alert_push": {"bad": "推送持续失败", "ok": "推送已恢复", "remind": "推送仍未成功"},
    "alert_sync": {"bad": "定时同步出错", "ok": "定时同步已恢复", "remind": "定时同步仍在出错"},
}

_SEP = " · "


def render(conn: sqlite3.Connection, settings: Any, row: Notification) -> dict[str, Any] | None:
    """一行 → 卡片；对象没了 / 发前复核不过 / 不认识的 ``kind`` → ``None``（调用方标 ``skipped``）。"""
    base = (getattr(settings, "public_url", "") or "").rstrip("/")
    kind = row.kind
    if kind == "contribution_pending":
        return _contribution_pending(conn, base, row)
    if kind == "proposal_pending":
        return _proposal_pending(conn, base, row)
    if kind == "skill_pending":
        return _skill_pending(conn, base, row)
    if kind == "digest":
        return _digest(base, row)
    if kind in _ALERT_TITLES:
        return _alert(base, row)
    log.warning("通知 #%s：不认识的类型 %r，没有渲染", row.id, kind)
    return None


def render_batch(settings: Any, rows: Sequence[Notification]) -> dict[str, Any]:
    """「N 条新的待审」合并卡片，只列前 ``BATCH_LIST_MAX`` 条。

    只用 ``payload`` 里的标识（合并发生在投递的批处理里，不再逐条查库；各行的复核已经在合并之前做过）。
    """
    base = (getattr(settings, "public_url", "") or "").rstrip("/")
    lines = [_batch_line(r) for r in rows[:BATCH_LIST_MAX]]
    if len(rows) > BATCH_LIST_MAX:
        lines.append(f"……另有 {len(rows) - BATCH_LIST_MAX} 条")
    return lark.card(f"{len(rows)} 条新的待审", lines, url=f"{base}/review", button="去审核", color="orange")


def _batch_line(row: Notification) -> str:
    p = row.payload
    if row.kind == "proposal_pending":
        dirs = "、".join(str(d) for d in (p.get("dirs") or [])) or "（未知）"
        return _SEP.join((f"提案 #{p.get('id', row.subject_id)}", PROPOSAL_ACTIONS.get(p.get("kind"), "提案"), str(p.get("author", "")), dirs))
    label = contributions.TYPE_LABELS.get(p.get("type"), str(p.get("type", "")))
    return _SEP.join((f"贡献 #{p.get('id', row.subject_id)}", label, str(p.get("author", "")), str(p.get("dir") or "根目录")))


# ── 群卡片 ───────────────────────────────────────────────────────


def _contribution_pending(conn, base: str, row: Notification) -> dict[str, Any] | None:
    c = contributions.get(conn, row.subject_id)
    if c is None or c.status != "pending":
        return None
    lines = [
        f"类型：{contributions.TYPE_LABELS.get(c.type, c.type)}",
        f"提交人：{_who(conn, c.author)}",
        f"目录：{c.target_dir or '根目录'}",
    ]
    return lark.card(f"新贡献待审 #{c.id}", lines, url=f"{base}/review/c/{c.id}", button="去审核", color="orange")


def _digest(base: str, row: Notification) -> dict[str, Any] | None:
    """每日摘要：只列非零的行，数字取自 payload（全库口径，没有任何文档名）。一行都列不出来就不发。"""
    p = row.payload
    pending, todo, expiring, unpushed = (_count(p, k) for k in ("pending", "todo", "expiring", "unpushed"))
    lines = []
    if pending:
        lines.append(f"待审 {pending} 条（最老的等了 {_count(p, 'oldest_days')} 天）")
    if todo:
        lines.append(f"待修复 {todo} 条（{_count(p, 'unclaimed')} 条没人认领）")
    if expiring:
        lines.append(f"{expiring} 条认领 24 小时内到期")
    if unpushed:
        lines.append(f"{unpushed} 条已通过待推送")
    if not lines:
        return None
    day = str(p.get("date") or row.created_at)[5:10]  # YYYY-MM-DD → MM-DD
    return lark.card(f"知识库待办摘要 · {day}", lines, url=f"{base}/review", button="去处理", color="blue")


def _proposal_pending(conn, base: str, row: Notification) -> dict[str, Any] | None:
    p = proposals.get(conn, row.subject_id)
    if p is None or p.status != "pending":
        return None
    dirs = proposals._involved(conn, p) or row.payload.get("dirs") or []
    lines = [
        f"动作：{PROPOSAL_ACTIONS.get(p.kind, p.kind)}",
        f"提交人：{_who(conn, p.author)}",
        f"目录：{'、'.join(str(d) for d in dirs) or '（未知）'}",
    ]
    return lark.card(f"新提案待审 #{p.id}", lines, url=f"{base}/review/p/{p.id}", button="去审核", color="orange")


def _skill_pending(conn, base: str, row: Notification) -> dict[str, Any] | None:
    """新技能待审：只有技能名、版本、上传者——不带更新说明、扫描命中与文件（群里的人未必都该看到）。"""
    v = store.get_version_by_id(conn, row.subject_id)
    if v is None or v.version is None or v.status != store.PENDING:
        return None
    return lark.card(
        f"新技能待审：{v.skill} {v.version}",
        [f"上传者：{_who(conn, v.uploaded_by)}"],
        url=f"{base}/skills/{v.skill}/review/{v.version}",
        button="去审核",
        color="orange",
    )


# ── 系统告警 ─────────────────────────────────────────────────────


def _alert(base: str, row: Notification) -> dict[str, Any] | None:
    """系统告警。只给通用话（``reason_public``）——群里的人不都是管理员，密钥、路径、git 报错不外流。"""
    p = row.payload
    state = p.get("state")
    title = _ALERT_TITLES[row.kind].get(state) if isinstance(state, str) else None
    if title is None:
        return None
    since = _clock_text(p.get("since"))
    if state == "ok":
        lines = ["已恢复正常"] + ([f"异常开始于：{since}"] if since else [])
    else:
        reason = p.get("reason_public")
        lines = ([f"原因：{reason}"] if reason else []) + ([f"开始于：{since}"] if since else [])
    return lark.card(
        title, lines, url=f"{base}/review", button="去看看", color="green" if state == "ok" else "red"
    )


# ── 小工具 ───────────────────────────────────────────────────────


def _count(payload: dict[str, Any], key: str) -> int:
    value = payload.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _clock_text(stamp: Any) -> str:
    """``2026-11-12T09:31:00+08:00`` → ``11-12 09:31``；读不出来就是空串（那一行不画）。"""
    return stamp[5:16].replace("T", " ") if isinstance(stamp, str) and len(stamp) >= 16 else ""


def _who(conn: sqlite3.Connection, username: str) -> str:
    """显示名，没有就用户名。"""
    r = conn.execute("SELECT display_name FROM user WHERE username = ?", (username,)).fetchone()
    return ((r["display_name"] if r else "") or "").strip() or username
