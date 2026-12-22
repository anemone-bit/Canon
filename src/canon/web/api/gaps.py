"""知识缺口的端点。

- ``/api/admin/gaps…``：搜不到的词。**仅 admin，非 admin 一律 404**；四个写动作走 ``AdminWriteDep``
  （只读 token → 403）并各记一条审计。审计 detail 里**没有搜索词原文，也没有备注**——删除这个动作
  本来就是为了抹掉误粘进搜索框的敏感内容，不能再让它留在审计流水里。
- ``/api/health/missing-targets``、``/api/health/missing-reports``：被引用的不存在文档、用户报的缺失，
  所有登录用户按各自可见范围看。

``/api/health/{report}`` 是路径参数，会把这里两条当成未知报告回 404，所以本路由器在 ``app.py`` 里
**必须挂在阅读路由器之前**（``tests/test_web_gaps.py`` 钉着）。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from canon.core import audit
from canon.query import gaps
from canon.web.deps import AdminDep, AdminWriteDep, ApiViewerDep, ConnDep, SettingsDep

router = APIRouter(prefix="/api", tags=["gaps"])


class DismissBody(BaseModel):
    #: 超过 NOTE_MAX 由 query 层截断；这里只拦住离谱的大体积
    note: str = Field(default="", max_length=2000)


class TrackBody(BaseModel):
    contribution_id: int


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="not found")


@router.get("/admin/gaps")
def gap_list(
    conn: ConnDep,
    viewer: AdminDep,
    status: str = "open",
    show_all: Annotated[bool, Query(alias="all")] = False,
) -> dict[str, Any]:
    """搜不到的词，``open`` 的带复核结果（用 admin 自己的可见范围现搜）。纯读，只读 token 也能看。"""
    try:
        return gaps.list_gaps(conn, viewer, status=status, show_all=show_all)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"reason": str(exc)}) from exc


# 静态路径 clear-resolved 与 {gap_id}/… 形状不同、不会互相吞；写在前面只为读着清楚
@router.post("/admin/gaps/clear-resolved")
def gap_clear(conn: ConnDep, viewer: AdminWriteDep) -> dict[str, int]:
    deleted = gaps.clear_resolved(conn, viewer)
    audit.record(conn, actor=viewer.user_id or "?", action="gap_clear", detail={"count": deleted})
    return {"deleted": deleted}


@router.post("/admin/gaps/{gap_id}/dismiss")
def gap_dismiss(
    conn: ConnDep, viewer: AdminWriteDep, gap_id: int, body: DismissBody | None = None
) -> dict[str, bool]:
    actor = viewer.user_id or "?"
    if not gaps.dismiss(conn, gap_id, actor=actor, note=body.note if body else ""):
        raise _not_found()
    audit.record(conn, actor=actor, action="gap_dismiss", detail={"id": gap_id})
    return {"ok": True}


@router.post("/admin/gaps/{gap_id}/track")
def gap_track(conn: ConnDep, viewer: AdminWriteDep, gap_id: int, body: TrackBody) -> dict[str, bool]:
    try:
        found = gaps.track(conn, viewer, gap_id, body.contribution_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"reason": str(exc)}) from exc
    if not found:
        raise _not_found()
    audit.record(
        conn,
        actor=viewer.user_id or "?",
        action="gap_track",
        detail={"id": gap_id, "contribution_id": body.contribution_id},
    )
    return {"ok": True}


@router.delete("/admin/gaps/{gap_id}", status_code=204)
def gap_delete(conn: ConnDep, viewer: AdminWriteDep, gap_id: int) -> None:
    if not gaps.delete(conn, gap_id):
        raise _not_found()
    audit.record(conn, actor=viewer.user_id or "?", action="gap_delete", detail={"id": gap_id})


@router.get("/health/missing-targets")
def missing_targets(conn: ConnDep, viewer: ApiViewerDep) -> dict[str, Any]:
    """被引用的不存在文档：断链按目标聚合，范围同断链清单。没配模型、没开写回也照常可用。"""
    return {"items": gaps.missing_targets(conn, viewer)}


@router.get("/health/missing-reports")
def missing_reports(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep) -> dict[str, Any]:
    """用户报的缺失（``missing`` 类型、还开着的贡献）。写回没开：贡献整组下线，这里给空。"""
    if not settings.writeback_enabled:
        return {"items": []}
    return {"items": gaps.missing_reports(conn, viewer)}
