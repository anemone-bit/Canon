"""MCP 上的贡献与审核工具。

全部只开在 mcp 面（``toolspec.SURFACES``）；``agent/tools.py`` 里的同名函数先认面（不是 MCP 就拒），
再把调用转到这里。拒绝一律回可读结果：贡献类回 ``{accepted: false, code, reason}``，审核类回
``{ok: false, code, reason, …}``；看不见的回 None（MCP 那层翻成 ``{found: false}``）。``code`` 是
``refusals.CODES`` 里的字符串，``reason`` 文案与 HTTP 状态码不变。

**写入与审核类**（``review_contribution`` / ``update_todo`` / ``review_proposal``）额外要 token 可写、写回开着
且就绪；``submit_contribution`` / ``list_queue`` / ``get_contribution`` 只读 token 也能用。
MCP 上**不提供「编辑后采纳」**（那要回传整篇全文）：要改草稿就 ``todo`` + ``claim=true``，再用
``write_kb(todo_id=…)`` 以替换的方式改。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from canon.core.scopes import dir_for_path
from canon.identity.access import Viewer
from canon.writeback import contributions, proposals, readiness, refusals, review
from canon.writeback.contributions import READ_ONLY_REVIEW, ContributionError, NotFound
from canon.writeback.publish import publish_or_refusal

QUEUE_VIEWS = ("review", "todo", "mine")
MAX_QUEUE = 200


def _no(reason: str, *, code: str, **extra: Any) -> dict[str, Any]:
    return refusals.refuse(code, reason, **extra)


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def write_guard(conn: sqlite3.Connection, settings: Any, viewer: Viewer) -> tuple[str, str] | None:
    """审核类工具的前置：token 可写、写回开着且就绪。能过回 None，否则回 ``(code, 原因)``。

    只读 token 排在最前（审核与待修复的每个动作都是写，admin 也一样）——
    底下的 ``contributions`` / ``proposals`` 也各自再拦一道，这里先给一句不用查库的回答。
    """
    if settings is None:
        return "error", "服务端没有给出配置"
    if viewer.user_id is None:
        return "unauthenticated", "先认证"
    if not viewer.write_allowed:
        return "read_only_token", READ_ONLY_REVIEW
    state = readiness.state(conn, settings, is_admin=viewer.is_admin)
    if not state["enabled"]:
        return "writeback_off", state["reason"]
    if not state["ready"]:
        return "not_ready", f"写回未就绪：{state['reason']}"
    return None


def _contribution_refusal(exc: ContributionError) -> dict[str, Any]:
    """ContributionError 的 MCP 出口。``exc.payload`` 要放在 ``code`` 之后：``LandingFailed`` 的 payload 带着引擎的
    ``code``（conflict / busy / rejected …），比 ``exc.kind`` 更准，要让它盖过去。``kind`` / ``code`` 不进 payload 本身
    （Web API 把 payload 并进 HTTP 响应体，那边不能变）。"""
    return {**_no(str(exc), code=exc.kind), **exc.payload}


def _proposal_code(exc: Exception) -> str:
    """审提案抛的 PermissionError / ValueError 的拒绝 code：``proposals`` 的 raise 处挂了 ``kind`` 的用它
    （not_reviewer / wrong_status / links_blocked / committed_cannot_reject / read_only_token），
    没挂的（驳回缺理由……）按异常类型兜底：PermissionError → forbidden，ValueError → invalid。"""
    return refusals.code_of(exc, "forbidden" if isinstance(exc, PermissionError) else "invalid")


def submit_contribution(
    conn: sqlite3.Connection,
    settings: Any,
    viewer: Viewer,
    *,
    type: str,  # noqa: A002 —— 与参数同名
    description: str,
    basename: str | None = None,
    directory: str | None = None,
    quote: str | None = None,
    suggestion: str | None = None,
    evidence: Any = None,
    agent: str | None = None,
    site: str = "",
) -> dict[str, Any]:
    if settings is None:
        return refusals.refuse("error", "服务端没有给出配置", key="accepted")
    try:
        c = contributions.submit(
            conn,
            settings,
            viewer,
            type=type,
            description=description,
            basename=basename,
            directory=directory,
            quote=quote,
            suggestion=suggestion,
            evidence=evidence,
            channel="mcp",
            agent_name=agent,
        )
    except ContributionError as exc:
        return refusals.refuse(exc.kind, str(exc), key="accepted")
    return {
        "accepted": True,
        "id": c.id,
        "status": c.status,
        "triage": c.triage_status,
        "url": f"{site.rstrip('/')}/contributions/{c.id}" if site else None,
        "open_on_same_doc": contributions.open_on_doc(conn, c.target_basename, exclude=c.id),
    }


def _proposal_item(conn: sqlite3.Connection, p: proposals.Proposal) -> dict[str, Any]:
    row = conn.execute(
        "SELECT dir FROM doc WHERE basename = ? AND visibility = 'public' ORDER BY path LIMIT 1",
        (p.target_basename or "",),
    ).fetchone()
    landing = p._safe_target_path()
    where = row["dir"] if row is not None else (dir_for_path(landing) if landing else None)
    return {
        "kind": "proposal",
        "id": p.id,
        "type": p.kind,
        "target": p.target_basename or p.target_filename,
        "dir": where,
        "summary": p.rationale[: contributions.SUMMARY_CHARS],
        "status": p.status,
        "author": p.author,
        "created_at": p.created_at,
        "claimed_by": None,
        "triage": None,
    }


def list_queue(conn: sqlite3.Connection, viewer: Viewer, *, view: str = "review", limit: Any = 50) -> dict[str, Any]:
    if view not in QUEUE_VIEWS:
        return _no("view 只能是 review / todo / mine", code="invalid")
    n = max(1, min(_int(limit) or 50, MAX_QUEUE))
    items = [contributions.item(c, mine=(view == "mine")) for c in contributions.list_view(conn, viewer, view, limit=n)]
    if view == "review":
        items += [_proposal_item(conn, p) for p in proposals.list_reviewable(conn, viewer, limit=n)]
    elif view == "mine" and viewer.user_id:
        items += [_proposal_item(conn, p) for p in proposals.list_proposals(conn, author=viewer.user_id, limit=n)]
    items.sort(key=lambda i: i["created_at"] or "", reverse=True)
    return {"view": view, "items": items[:n]}


def get_contribution(conn: sqlite3.Connection, settings: Any, viewer: Viewer, *, id: Any) -> dict[str, Any] | None:  # noqa: A002
    cid = _int(id)
    if cid is None:
        return _no("id 要是贡献编号（整数）", code="invalid")
    return review.detail(conn, settings, viewer, cid, surface="mcp")


def review_contribution(
    conn: sqlite3.Connection,
    settings: Any,
    viewer: Viewer,
    *,
    id: Any,  # noqa: A002
    action: str,
    note: str = "",
    claim: bool = False,
    site: str = "",
) -> dict[str, Any] | None:
    refused = write_guard(conn, settings, viewer)
    if refused:
        return _no(refused[1], code=refused[0])
    cid = _int(id)
    if cid is None:
        return _no("id 要是贡献编号（整数）", code="invalid")
    if claim and action != "todo":
        return _no('claim 只和 action="todo" 一起用（转入待修复的同时自己认领）', code="invalid")
    try:
        if action == "adopt":
            return review.adopt(conn, settings, viewer, cid, note=note, site=site)
        if action == "todo":
            c = contributions.send_to_todo(conn, settings, viewer, cid, note=note, claim=claim)
        elif action == "reject":
            c = contributions.reject(conn, viewer, cid, note)
        else:
            return _no(
                "action 只能是 adopt / todo / reject；MCP 上没有「编辑后采纳」："
                "要改草稿就 todo + claim=true，再用 write_kb(todo_id=…)",
                code="invalid",
            )
    except NotFound:
        return None
    except ContributionError as exc:
        return _contribution_refusal(exc)
    return {"ok": True, "id": c.id, "status": c.status, "claimed_by": c.claimed_by}


def update_todo(
    conn: sqlite3.Connection,
    settings: Any,
    viewer: Viewer,
    *,
    id: Any,  # noqa: A002
    action: str,
    note: str = "",
) -> dict[str, Any] | None:
    refused = write_guard(conn, settings, viewer)
    if refused:
        return _no(refused[1], code=refused[0])
    cid = _int(id)
    if cid is None:
        return _no("id 要是贡献编号（整数）", code="invalid")
    try:
        if action == "claim":
            c = contributions.claim(conn, settings, viewer, cid)
        elif action == "release":
            c = contributions.release(conn, viewer, cid, note=note)
        elif action == "close":
            c = contributions.close(conn, settings, viewer, cid, note)
        else:
            return _no("action 只能是 claim / release / close；修好了用 write_kb(todo_id=…)", code="invalid")
    except NotFound:
        return None
    except ContributionError as exc:
        return _contribution_refusal(exc)
    return {
        "ok": True,
        "id": c.id,
        "status": c.status,
        "claimed_by": c.claimed_by,
        "claim_expires_at": c.claim_expires_at,
    }


def review_proposal(
    conn: sqlite3.Connection,
    settings: Any,
    viewer: Viewer,
    *,
    id: Any,  # noqa: A002
    action: str,
    note: str = "",
) -> dict[str, Any] | None:
    refused = write_guard(conn, settings, viewer)
    if refused:
        return _no(refused[1], code=refused[0])
    pid = _int(id)
    if pid is None:
        return _no("id 要是提案编号（整数）", code="invalid")
    p = proposals.get(conn, pid)
    if p is None or not proposals.can_see(conn, viewer, p):
        return None
    if action == "approve":
        try:
            approved = proposals.approve(conn, viewer, pid, note)
        except (PermissionError, ValueError) as exc:
            return _no(str(exc), code=_proposal_code(exc))
        failed = publish_or_refusal(conn, settings, approved, viewer)
        fresh = proposals.get(conn, pid) or approved
        out: dict[str, Any] = {"ok": failed is None, "id": pid, "status": fresh.status, "commit": fresh.commit_sha}
        if failed:
            # 通过了但落库没成：状态 / commit 如实给出，code 按失败的类型（conflict / pending_push / …）
            out["code"], out["reason"] = failed
        return out
    if action == "reject":
        if not (note or "").strip():
            return _no("驳回提案必须写 note，提案人会看到", code="invalid")
        try:
            done = proposals.reject(conn, viewer, pid, note)
        except (PermissionError, ValueError) as exc:
            return _no(str(exc), code=_proposal_code(exc))
        return {"ok": True, "id": pid, "status": done.status}
    return _no("action 只能是 approve / reject", code="invalid")
