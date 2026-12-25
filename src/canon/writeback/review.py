"""审核台的落库与详情。

- **采纳并落库**：用草稿（或审核人编辑后的全文）组成单项变更集交给引擎，``base_version`` 取草稿基于的
  版本（编辑后采纳取编辑器载入时的版本）。文档在那之后被改过 → 409「草稿基于的版本已过期」；
- **网页修复**：认领后「我来改」——载入目标文档当前原文，改完落库，贡献变 ``fixed``；未认领时自动认领；
- **详情**：字段、预处理（按查看人过滤）、草稿 diff（对当前版本现算）、``draft_stale``、时间线、
  调用者此刻能做的动作；提交人打开即已读。

commit 的作者是落库的人（采纳 = 审核人，修复 = 修复人），提交者是 Canon Bot；署名行见
``writeback/attribution.py``。这是非 admin 写权限者在网页上**唯一**的编辑入口，而且必须挂在一条
贡献上；自由编辑仍然只有 admin。
"""

from __future__ import annotations

import datetime
import sqlite3
from pathlib import Path
from typing import Any

from canon.core.config import triage_on
from canon.core.layout import layout_of
from canon.identity.access import Viewer
from canon.query.docs import DocView, get_doc
from canon.writeback import contributions, drafts, engine, readiness, triage
from canon.writeback.attribution import Attribution
from canon.writeback.contributions import Conflict, Contribution, ContributionError, Forbidden, Invalid
from canon.writeback.direct import doc_url
from canon.writeback.gates import GateItem, run_changeset_gates

STALE_DRAFT = "草稿基于的版本已过期：重新预处理，或在最新版上手动编辑"
STALE_EDIT = "文档在你打开编辑器之后被改过：不会自动合并，先复制留底，再载入最新版重改"
#: 兜底：只读 token 已在 require_writable 拦下（READ_ONLY_REVIEW），走到这里只剩「这个目录落不了库」
READ_ONLY_LAND = "你这次的身份不能落库（只读 token，或没有这个目录的写权限）"
TARGET_GONE = "目标文档已不存在（被删除或改名了）：请驳回并注明"
NO_DRAFT = "这条贡献没有可用的草稿：在编辑器里改好再采纳"
#: MCP 上做得了的动作：adopt / todo / reject → review_contribution；claim / release / close →
#: update_todo；fix → write_kb(todo_id=…)。重新预处理、撤回、重新打开只在网页上
MCP_ACTIONS = ("adopt", "todo", "reject", "claim", "release", "fix", "close")
_LAND_CODES = {"conflict": 409, "push_conflict": 409, "rejected": 422, "busy": 503, "not_ready": 503}


class LandingFailed(ContributionError):
    """落库没成。``code`` ，``payload`` 是引擎给的冲突 / 不合规 / 闸门报告。"""


def _target(conn: sqlite3.Connection, viewer: Viewer, c: Contribution) -> DocView | None:
    """按 basename 找目标文档（只换目录不影响，改名或删除后就找不到了）。"""
    return get_doc(conn, viewer=viewer, basename=c.target_basename) if c.target_basename else None


def _subject(c: Contribution, summary: str | None, verb: str) -> str:
    lines = (summary or c.description).strip().splitlines()
    head = lines[0].strip() if lines else ""
    if len(head) > 60:
        head = head[:59] + "…"
    return f"{verb} {c.target_basename or c.target_dir}：{head}（贡献 #{c.id}）"


def _land(
    conn: sqlite3.Connection,
    settings: Any,
    viewer: Viewer,
    changeset: engine.Changeset,
    attribution: Attribution,
    *,
    stale: str,
) -> engine.Landed:
    landed = engine.land(conn, settings, changeset, attribution, viewer=viewer)
    if landed.ok:
        return landed
    # not_ready / error 的原因带服务器路径与异常原文，非 admin 只看通用提示
    payload = readiness.mask_landed_for_viewer(landed.as_dict(), is_admin=viewer.is_admin)
    payload.pop("ok", None)
    reason = payload.pop("reason", None) or "落库失败"
    if landed.code in ("conflict", "push_conflict"):
        reason = stale
    raise LandingFailed(reason, code=_LAND_CODES.get(landed.code, 500), payload=payload)


def _landed(
    landed: engine.Landed, site: str, contribution_id: int, settled: tuple[str, str | None], *, is_admin: bool
) -> dict[str, Any]:
    """``settled`` 是 ``contributions.settle`` 的返回值。"""
    status, problem = settled
    out = readiness.mask_landed_for_viewer(landed.as_dict(), is_admin=is_admin)
    for f in out.get("files", []):
        f["url"] = doc_url(site, f["basename"])
    out["contribution"] = {"id": contribution_id, "status": status}
    if problem:
        out["note"] = "；".join(filter(None, (out.get("note"), problem)))
    return out


def adopt(
    conn: sqlite3.Connection,
    settings: Any,
    viewer: Viewer,
    contribution_id: int,
    *,
    content: str | None = None,
    base_version: str | None = None,
    note: str = "",
    site: str = "",
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    """采纳并落库。``content`` 给了就是编辑后采纳，否则用草稿原样落。"""
    c = contributions.visible(conn, viewer, contribution_id)
    contributions.require_writable(viewer)
    if c.status != "pending":
        raise Conflict(f"只有待审核的贡献能采纳，当前是 {c.status}")
    if not contributions.can_review(viewer, c):
        raise Forbidden(contributions.NOT_REVIEWER, kind="not_reviewer")
    if not viewer.can_write_dir(c.target_dir):
        raise Forbidden(READ_ONLY_LAND, kind="no_write_grant")
    doc = _target(conn, viewer, c)
    if doc is None:
        raise Conflict(TARGET_GONE, kind="target_gone")
    draft = drafts.draft_of(c)
    summary = (c.triage_result or {}).get("summary") if draft else None
    if content is None:
        if draft is None:
            raise Invalid(NO_DRAFT, kind="no_draft")
        if doc.version != draft.base_version:
            raise Conflict(STALE_DRAFT, kind="stale_draft")
        change = engine.Change(
            "edit", doc.path, replacements=draft.replacements, base_version=draft.base_version
        )
        from_draft, edited, stale = True, False, STALE_DRAFT
    else:
        version = (base_version or "").strip() or (draft.base_version if draft else "")
        if not version:
            raise Invalid("编辑后采纳要带 base_version（编辑器载入时的版本）")
        change = engine.Change("edit", doc.path, content=content, base_version=version)
        # 编辑器载入的是草稿：版本等于草稿基于的版本
        from_draft = draft is not None and version == draft.base_version
        edited, stale = from_draft, STALE_EDIT
    me = viewer.user_id or "?"
    agent = None
    if from_draft and draft is not None:
        agent = f"canon-triage ({draft.model})" if draft.model else "canon-triage"
    text = (note or "").strip()
    # 收尾（mark_landed）也查，但那时 commit 已经推上去了
    contributions._limit("采纳备注", text, contributions.DESCRIPTION_MAX)
    # 先占位再落库：落库那几秒里别人的驳回 / 转待修复、提交人的撤回都拿 409「另一位审核人正在
    # 采纳」，不会「commit 已经推上去、记录却成了驳回」；落库没成就把占位还回去
    contributions.hold_for_landing(conn, c, me, now=now)
    try:
        landed = _land(
            conn,
            settings,
            viewer,
            engine.Changeset(
                subject=_subject(c, summary, "修正"),
                body=text or summary or c.description,
                sources=tuple(c.evidence_refs),
                changes=(change,),
            ),
            Attribution(
                change_type="contribution",
                author=me,
                edited_by=me,
                reported_by=c.author,
                reviewed_by=me,
                agent=agent,
                contribution_id=c.id,
                draft_edited=edited,
                token_name=viewer.token_name,
            ),
            stale=stale,
        )
    except BaseException:
        contributions.release_landing(conn, c.id, me)
        raise
    settled = contributions.settle(
        conn, contributions.mark_landed, c, reviewer=me, commit=landed.commit, note=text, draft_edited=edited, now=now
    )
    return _landed(landed, site, c.id, settled, is_admin=viewer.is_admin)


def fix(
    conn: sqlite3.Connection,
    settings: Any,
    viewer: Viewer,
    contribution_id: int,
    *,
    content: str,
    base_version: str,
    note: str = "",
    site: str = "",
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    """网页修复：在目标文档当前原文上改好落库。未认领时自动认领，别人认领着就拒。

    只读 token 在自动认领之前就被拒（``require_writable``）——不留一笔「认领了却没修」。
    """
    c = contributions.visible(conn, viewer, contribution_id)
    contributions.require_writable(viewer)
    if c.status != "todo":
        raise Conflict(f"只有待修复的贡献能修，当前是 {c.status}")
    if not contributions.can_work(viewer, c):
        raise Forbidden(contributions.NO_WRITE_GRANT, kind="no_write_grant")
    if not viewer.can_write_dir(c.target_dir):
        raise Forbidden(READ_ONLY_LAND, kind="no_write_grant")
    doc = _target(conn, viewer, c)
    if doc is None:
        raise Conflict("目标文档已不存在：网页上修不了，用 MCP 的 write_kb 改到别处，或判定无需修改")
    version = (base_version or "").strip()
    if not version:
        raise Invalid("修复要带 base_version（编辑器载入时的版本）")
    text = (note or "").strip()
    contributions._limit("修复备注", text, contributions.DESCRIPTION_MAX)  # 要在落库之前，同 adopt
    c = contributions.claim(conn, settings, viewer, c.id, now=now, auto=True)
    me = viewer.user_id or "?"
    landed = _land(
        conn,
        settings,
        viewer,
        engine.Changeset(
            subject=_subject(c, None, "修复"),
            body=text or c.review_note or c.description,
            sources=tuple(c.evidence_refs),
            changes=(engine.Change("edit", doc.path, content=content, base_version=version),),
        ),
        Attribution(
            change_type="contribution",
            author=me,
            edited_by=me,
            reported_by=c.author,
            reviewed_by=c.reviewed_by,
            contribution_id=c.id,
            token_name=viewer.token_name,
        ),
        stale=STALE_EDIT,
    )
    settled = contributions.settle(
        conn,
        contributions.mark_fixed,
        c,
        fixer=me,
        commit=landed.commit,
        note=text,
        files=[f.path for f in landed.files],
        touched_target=True,
        now=now,
    )
    return _landed(landed, site, c.id, settled, is_admin=viewer.is_admin)


def detail(
    conn: sqlite3.Connection,
    settings: Any,
    viewer: Viewer,
    contribution_id: int,
    *,
    surface: str = "web",
    now: datetime.datetime | None = None,
) -> dict[str, Any] | None:
    """一条贡献的详情。看不见回 None。"""
    c = contributions.get(conn, contribution_id)
    if c is None or not contributions.can_see(viewer, c):
        return None
    contributions.mark_seen(conn, viewer, c)
    c = contributions.get(conn, c.id) or c
    doc = _target(conn, viewer, c)
    st = drafts.state(settings, c, doc.path if doc else None)
    gate_report: list[dict[str, Any]] = []
    if st.content is not None and doc is not None:
        old = drafts.as_text(drafts.read_raw(Path(settings.kb_root), doc.path))
        reports = run_changeset_gates(
            conn,
            [GateItem("edit", doc.basename, doc.path, content=st.content, old_text=old)],
            viewer,
            check_write=False,
        )
        gate_report = [r.as_dict() for r in reports]
    actions = contributions.actions_for(
        viewer, c, layout=layout_of(conn), triage_available=triage_on(settings), now=now
    )
    if surface == "mcp":
        actions = [a for a in actions if a in MCP_ACTIONS]
    return {
        **c.fields(),
        "target_exists": doc is not None,
        "triage": triage.triage_view_for(conn, viewer, c, gate_report=gate_report),
        "draft_diff": st.diff,
        "draft_content": st.content,
        "draft_base_version": st.base_version,
        "draft_stale": st.stale,
        "events": contributions.events(conn, c.id),
        "actions": actions,
    }
