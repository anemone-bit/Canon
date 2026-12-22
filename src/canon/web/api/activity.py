"""审计流水与使用看板的只读端点（管理后台）。

**仅 admin，非 admin 一律 404**；纯读，所以 admin 的只读 token 也能用。
看审计、看看板这件事本身**不记审计**：不然每翻一页流水里就多一行「看流水」；
看板同理也不记进使用统计。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query

from canon.query import audit_log, usage_board
from canon.web.deps import AdminDep, ConnDep

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/audit")
def audit_rows(
    conn: ConnDep,
    viewer: AdminDep,
    actor: str | None = None,
    action: Annotated[list[str] | None, Query()] = None,  # 可重复
    group: str | None = None,
    since: str | None = None,
    until: str | None = None,
    q: str | None = None,
    before: int | None = None,
    limit: int = audit_log.DEFAULT_LIMIT,  # 越界由 search 夹到 [1, MAX_LIMIT]，不报错
) -> dict[str, Any]:
    try:
        return audit_log.search(
            conn,
            actor=actor,
            actions=action or (),
            group=group,
            since=since,
            until=until,
            q=q,
            before=before,
            limit=limit,
        )
    except audit_log.BadFilter as exc:
        raise HTTPException(status_code=422, detail={"reason": str(exc)}) from exc


@router.get("/audit/facets")
def audit_facets(conn: ConnDep, viewer: AdminDep) -> dict[str, Any]:
    return audit_log.facets(conn)


@router.get("/usage")
def usage_overview(conn: ConnDep, viewer: AdminDep, days: int = 30) -> dict[str, Any]:
    """使用看板：``days`` 取 7 / 30 / 90，别的值 422。一次给完（人数、渠道趋势、人员、工具、热门文档）。

    数据来自两张按天聚合的表，由落盘线程每 10 秒写一次——最近几秒的调用可能还没到。
    """
    try:
        return usage_board.board(conn, viewer, days=days)
    except usage_board.BadRange as exc:
        raise HTTPException(status_code=422, detail={"reason": str(exc)}) from exc
