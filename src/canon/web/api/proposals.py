"""提案队列的 JSON 端点。

人走 SPA 的 `/propose`，agent 走 MCP 的 ``propose_edit``——**同一条队列**。

规矩：
- 非 admin 只能提删除 / 移动，而且要能写源目录（移动还要能写目标目录）；改内容走贡献或直改，这里回 403
  并说清去处；
- 审核人 = 涉及目录的另一位写权限者，或 admin（admin 可自批）。没有审核权一律 404——403 等于告诉
  对方「这里有一条你审不了的提案」；
- 审得了、但这一次请求是只读 token（admin 也一样）：通过 / 拒绝 / 重推一律 403 ``READ_ONLY_REVIEW``，
  在任何状态变化之前（审核即写）；
- 能打开一份提案的：提案人、涉及目录的写权限者、admin；重推仍只给 admin。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from canon.core import audit
from canon.web.deps import AdminDep, ApiViewerDep, ConnDep, SettingsDep
from canon.writeback import proposals as store
from canon.writeback import readiness, refusals
from canon.writeback.contributions import READ_ONLY_REVIEW
from canon.writeback.proposals import NotAllowed, ReadOnlyReview, Rejected
from canon.writeback.publish import (
    mask_publish_failed,
    mask_push_failed,
    publish_or_reason,
    retry_push,
)

#: 同一个 logger 名字，engine.py 也用它——broad except 记日志留审计。
log = logging.getLogger("canon.writeback")


def require_writeback_enabled(settings: SettingsDep) -> None:
    """写回总开关（Settings.writeback_enabled）。

    关掉时整组端点 404 而不是 403——与「不可见即不存在」的口径一致，
    也不给外面留一个「这里有个提案系统」的探测信号。
    """
    if not settings.writeback_enabled:
        raise HTTPException(status_code=404, detail="not found")


router = APIRouter(
    prefix="/api/proposals",
    tags=["proposals"],
    dependencies=[Depends(require_writeback_enabled)],
)


class EvidenceRef(BaseModel):
    kind: str = Field(max_length=32)
    value: str = Field(max_length=1024)


class NewProposal(BaseModel):
    kind: str = "edit"
    target_basename: str | None = None
    target_zone: str | None = None
    target_dir: str | None = None
    target_filename: str | None = None
    content: str = ""
    rationale: str
    evidence: list[EvidenceRef] = Field(default_factory=list)
    # 移动时一起改写指向它的链接：反链都要是提案人能写的
    rewrite_links: bool = False
    # 打开这篇时的版本（``/api/doc/{basename}/raw`` 的 version）：中间被别人改过就回 409
    base_version: str | None = None
    # 从哪条贡献转来的删除 / 移动提案
    contribution_id: int | None = None
    # ↓ 两个只有 admin 能用的开关，非 admin 传了直接 403。
    #
    # apply：提交即落库，不排队等自己审自己。**它不是第二条写路**——
    # 走的还是 submit → approve → publish 这一条，只是不停在中间。
    apply: bool = False
    # override：闸门照跑、结论照记，但不拦。每次覆盖都写审计。
    override_gates: bool = False


class ReviewNote(BaseModel):
    note: str = ""


def _detail(conn, viewer, p: store.Proposal, publish_error: str | None = None) -> dict[str, Any]:
    return {
        **p.as_dict(),
        "content": p.content,
        "diff": store.diff_for(conn, viewer, p),
        # 已通过但还没完成时，得让人看见原因——状态停在 approved_pending_push，
        # 页面上还能重推。吞掉这句话，人只会对着一个「已通过」发呆。
        "publish_error": publish_error,
    }


def _publish_quietly(conn, p: store.Proposal, settings, viewer, change_type: str = "proposal") -> str | None:
    """落库。失败不抛，把原因带回去让页面显示（几种失败的归宿与遮罩见 ``publish.publish_or_reason``）。"""
    return publish_or_reason(conn, settings, p, viewer, change_type=change_type)


@router.get("")
def list_all(
    conn: ConnDep, viewer: ApiViewerDep, scope: str = "mine", status: str | None = None
) -> dict[str, Any]:
    """自己的提案；``scope=review`` 我能审的待审提案；``scope=all`` 仅 admin 有效，
    非 admin 静默降级为 mine。"""
    if scope == "review":
        items = store.list_reviewable(conn, viewer)
        return {"scope": "review", "proposals": [_detail(conn, viewer, p) for p in items]}
    author = None if (scope == "all" and viewer.is_admin) else (viewer.user_id or "")
    items = store.list_proposals(conn, status=status, author=author)
    return {
        "scope": "all" if author is None else "mine",
        "proposals": [_detail(conn, viewer, p) for p in items],
    }


@router.post("", status_code=201)
def create(
    conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, body: NewProposal
) -> dict[str, Any]:
    if (body.apply or body.override_gates) and not viewer.is_admin:
        # 这两个开关是管理动作，不是提案参数。非 admin 碰到就是越权，明说。
        raise HTTPException(status_code=403, detail={"reason": "只有管理员能直接落库或覆盖闸门"})
    if (body.apply or body.override_gates) and not viewer.write_allowed:
        # 只读 token 不能做任何管理改动（admin 也一样）
        raise HTTPException(status_code=403, detail={"reason": "正在用只读 token：不能直接落库或覆盖闸门"})
    try:
        store.check_initiator(
            conn,
            viewer,
            kind=body.kind,
            target_basename=body.target_basename or None,
            target_zone=body.target_zone or None,
            target_dir=body.target_dir or None,
            target_filename=body.target_filename or None,
        )
        p = store.submit(
            conn,
            viewer,
            kind=body.kind,
            target_basename=body.target_basename or None,
            target_zone=body.target_zone or None,
            target_dir=body.target_dir or None,
            target_filename=body.target_filename or None,
            content=body.content,
            rationale=body.rationale,
            evidence_refs=[e.model_dump() for e in body.evidence],
            rewrite_links=body.rewrite_links,
            contribution_id=body.contribution_id,
            override_gates=body.override_gates,
            seen_version=body.base_version,
        )
    except NotAllowed as exc:
        raise HTTPException(status_code=403, detail={"reason": str(exc)}) from exc
    except Rejected as exc:
        # 422 而不是 400：拒收是内容层面的判断，且要把闸门结论一起给回去。
        raise HTTPException(
            status_code=409 if refusals.code_of(exc, "rejected") == "conflict" else 422,
            detail={"reason": str(exc), "gate_report": getattr(exc, "gate_report", None)},
        ) from exc

    if body.override_gates:
        blocked = [g for g in p.gate_report if not g["ok"] and g["level"] == "error"]
        if blocked:
            audit.record(
                conn,
                actor=viewer.user_id or "?",
                action="gate_override",
                detail={
                    "id": p.id,
                    "kind": p.kind,
                    "target": p.target_basename or p.target_filename,
                    "gates": [g["gate"] for g in blocked],
                },
            )

    if not body.apply:
        return _detail(conn, viewer, p)
    return _apply_now(conn, viewer, settings, p, body.rationale)


def _apply_now(conn, viewer, settings, p: store.Proposal, note: str) -> dict[str, Any]:
    """admin 的直接操作：自己批自己，立刻落库。

    刻意**不**另开一条写路径——还是 approve + publish 那一条，所以冲突检查、
    commit message、审计、失败重试的行为一模一样。「直接」的意思是不用等，
    不是绕过 git。
    """
    # change_type="admin" 记死在提案行上：这条提案第一次落库用的是「管理员直改」，
    # 不是普通审核通过——往后不管 publish 失败几次、retry 几次，这件事都不能丢。
    p = store.approve(conn, viewer, p.id, note or "管理员直接操作", change_type="admin")
    audit.record(
        conn,
        actor=viewer.user_id or "?",
        action="direct_apply",
        detail={"id": p.id, "kind": p.kind, "target": p.target_basename or p.target_filename},
    )
    error = _publish_quietly(conn, p, settings, viewer, change_type="admin")
    fresh = store.get(conn, p.id)
    return _detail(conn, viewer, fresh, error) if fresh else {}


def _visible(conn, viewer, proposal_id: int) -> store.Proposal:
    p = store.get(conn, proposal_id)
    if p is None or not store.can_see(conn, viewer, p):
        raise HTTPException(status_code=404, detail="not found")
    return p


@router.get("/{proposal_id}")
def read_one(conn: ConnDep, viewer: ApiViewerDep, proposal_id: int) -> dict[str, Any]:
    return _detail(conn, viewer, _visible(conn, viewer, proposal_id))


@router.post("/{proposal_id}/approve")
def approve(
    conn: ConnDep,
    viewer: ApiViewerDep,
    settings: SettingsDep,
    proposal_id: int,
    body: ReviewNote,
) -> dict[str, Any]:
    try:
        p = store.approve(conn, viewer, proposal_id, body.note)
    except ReadOnlyReview as exc:
        # 审得了但这一次是只读 token：审核即写，状态一点不动
        raise HTTPException(status_code=403, detail={"reason": str(exc)}) from exc
    except (KeyError, PermissionError) as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # 审核已在页面上完成，直接 commit + push（不再走 MR）
    error = _publish_quietly(conn, p, settings, viewer)
    fresh = store.get(conn, proposal_id)
    return _detail(conn, viewer, fresh, error) if fresh else {}


@router.post("/{proposal_id}/reject")
def reject(
    conn: ConnDep, viewer: ApiViewerDep, proposal_id: int, body: ReviewNote
) -> dict[str, Any]:
    current = store.get(conn, proposal_id)
    if current is None or not store.can_review(conn, viewer, current):
        raise HTTPException(status_code=404, detail="not found")
    if not viewer.write_allowed:
        raise HTTPException(status_code=403, detail={"reason": READ_ONLY_REVIEW})
    if not body.note.strip():
        raise HTTPException(status_code=422, detail={"reason": "拒绝必须写明理由"})
    try:
        p = store.reject(conn, viewer, proposal_id, body.note)
    except ReadOnlyReview as exc:
        raise HTTPException(status_code=403, detail={"reason": str(exc)}) from exc
    except (KeyError, PermissionError) as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _detail(conn, viewer, p)


@router.post("/{proposal_id}/retry")
def retry(
    conn: ConnDep, viewer: AdminDep, settings: SettingsDep, proposal_id: int
) -> dict[str, Any]:
    """重推整条走落库：没有「审核照常、落库那步再拒」的中间状态可言——重推本身就是在写。
    只读 token（哪怕是 admin 的）一律 403。

    ``retry_push`` 可能抛 ``PushFailed`` / ``PublishFailed``（含 git stderr），按异常类型分开：
    ``Conflict`` / ``ValueError``（落点冲突、当前状态不对）是状态本身的话，原样给出去；
    ``PushFailed`` / 带内部细节的 ``PublishFailed`` 按身份遮；真正没想到的异常（编程错误）记日志，
    非 admin 只看通用提示。
    """
    p = store.get(conn, proposal_id)
    if p is None:
        raise HTTPException(status_code=404, detail="not found")
    if not viewer.write_allowed:
        # 重推是审核的最后一步，同一句话
        raise HTTPException(status_code=403, detail={"reason": READ_ONLY_REVIEW})
    from canon.writeback.publish import Conflict, PublishFailed, PushFailed

    try:
        retry_push(conn, settings, p, viewer)
    except Conflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PushFailed as exc:
        raise HTTPException(status_code=409, detail=mask_push_failed(exc, is_admin=viewer.is_admin)) from exc
    except PublishFailed as exc:
        raise HTTPException(status_code=409, detail=mask_publish_failed(exc, is_admin=viewer.is_admin)) from exc
    except Exception as exc:  # noqa: BLE001 —— 推不上去就留着，把原因给前端；但这是最后一道防线，
        # 记日志、留痕，非 admin 仍只看通用提示。
        log.exception("writeback[retry] 出了一个没预料到的异常")
        raise HTTPException(
            status_code=409,
            detail=readiness.public_reason(
                str(exc), is_admin=viewer.is_admin, generic=readiness.GENERIC_PUBLISH_FAILURE_REASON
            ),
        ) from exc
    fresh = store.get(conn, proposal_id)
    return _detail(conn, viewer, fresh) if fresh else {}
