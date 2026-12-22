"""贡献的 JSON 端点。

全部挂在写回开关下（关着整组 404）。权限与状态机都在 ``writeback/contributions.py``，落库与详情在
``writeback/review.py``——这里只做 HTTP 的翻译：拒绝一律 ``{"detail": {"reason": …}}``，状态码按
``ContributionError.code``。不落库的动作成功后回最新的详情，前端照它重画。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from canon.core.site import site_url
from canon.web.api.proposals import require_writeback_enabled
from canon.web.deps import ApiViewerDep, ConnDep, SettingsDep
from canon.writeback import contributions as store
from canon.writeback import review
from canon.writeback.contributions import ContributionError

router = APIRouter(
    prefix="/api/contributions",
    tags=["contributions"],
    dependencies=[Depends(require_writeback_enabled)],
)


class EvidenceIn(BaseModel):
    kind: str = Field(default="note", max_length=32)
    value: str = Field(max_length=1024)
    note: str = Field(default="", max_length=512)


class NewContribution(BaseModel):
    # 长度上限由 writeback/contributions.py 判，好把「最多 N 字」作为 reason 回给前端
    type: str
    description: str = ""
    basename: str | None = None
    directory: str | None = None
    quote: str | None = None
    quote_section: str | None = None
    suggestion: str | None = None
    evidence: list[EvidenceIn] = Field(default_factory=list)


class NoteBody(BaseModel):
    note: str = ""


class AdoptBody(BaseModel):
    content: str | None = None
    base_version: str | None = None
    note: str = ""


class FixBody(BaseModel):
    content: str
    base_version: str
    note: str = ""


def _refuse(exc: ContributionError) -> HTTPException:
    return HTTPException(status_code=exc.code, detail={"reason": str(exc), **exc.payload})


def _site(request: Request, settings) -> str:
    return site_url(settings.public_url, request.headers, request.url.scheme)


def _detail(conn, settings, viewer, cid: int) -> dict[str, Any]:
    out = review.detail(conn, settings, viewer, cid)
    if out is None:
        raise HTTPException(status_code=404, detail="not found")
    return out


def _act(conn, settings, viewer, cid: int, step: Callable[[], Any]) -> dict[str, Any]:
    try:
        step()
    except ContributionError as exc:
        raise _refuse(exc) from exc
    return _detail(conn, settings, viewer, cid)


@router.post("", status_code=201)
def create(
    request: Request, conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, body: NewContribution
) -> dict[str, Any]:
    try:
        c = store.submit(
            conn,
            settings,
            viewer,
            type=body.type,
            description=body.description,
            basename=body.basename,
            directory=body.directory,
            quote=body.quote,
            quote_section=body.quote_section,
            suggestion=body.suggestion,
            evidence=[e.model_dump() for e in body.evidence],
            channel="web",
        )
    except ContributionError as exc:
        raise _refuse(exc) from exc
    site = _site(request, settings)
    return {
        "accepted": True,
        "id": c.id,
        "status": c.status,
        "triage": c.triage_status,
        "url": f"{site}/contributions/{c.id}",
        "open_on_same_doc": store.open_on_doc(conn, c.target_basename, exclude=c.id),
    }


@router.get("")
def listing(conn: ConnDep, viewer: ApiViewerDep, view: str = "mine") -> dict[str, Any]:
    try:
        items = store.list_view(conn, viewer, view)
    except ContributionError as exc:
        raise _refuse(exc) from exc
    return {"view": view, "items": [store.item(c, mine=(view == "mine")) for c in items]}


@router.get("/{cid}")
def read_one(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, cid: int) -> dict[str, Any]:
    return _detail(conn, settings, viewer, cid)


@router.post("/{cid}/adopt")
def adopt(
    request: Request, conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, cid: int, body: AdoptBody
) -> dict[str, Any]:
    try:
        return review.adopt(
            conn,
            settings,
            viewer,
            cid,
            content=body.content,
            base_version=body.base_version,
            note=body.note,
            site=_site(request, settings),
        )
    except ContributionError as exc:
        raise _refuse(exc) from exc


@router.post("/{cid}/fix")
def fix(
    request: Request, conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, cid: int, body: FixBody
) -> dict[str, Any]:
    try:
        return review.fix(
            conn,
            settings,
            viewer,
            cid,
            content=body.content,
            base_version=body.base_version,
            note=body.note,
            site=_site(request, settings),
        )
    except ContributionError as exc:
        raise _refuse(exc) from exc


@router.post("/{cid}/todo")
def to_todo(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, cid: int, body: NoteBody) -> dict[str, Any]:
    return _act(conn, settings, viewer, cid, lambda: store.send_to_todo(conn, settings, viewer, cid, note=body.note))


@router.post("/{cid}/reject")
def reject(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, cid: int, body: NoteBody) -> dict[str, Any]:
    return _act(conn, settings, viewer, cid, lambda: store.reject(conn, viewer, cid, body.note))


@router.post("/{cid}/retriage")
def retriage(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, cid: int) -> dict[str, Any]:
    return _act(conn, settings, viewer, cid, lambda: store.retriage(conn, settings, viewer, cid))


@router.post("/{cid}/claim")
def claim(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, cid: int) -> dict[str, Any]:
    return _act(conn, settings, viewer, cid, lambda: store.claim(conn, settings, viewer, cid))


@router.post("/{cid}/release")
def release(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, cid: int, body: NoteBody | None = None) -> dict[str, Any]:
    note = body.note if body else ""
    return _act(conn, settings, viewer, cid, lambda: store.release(conn, viewer, cid, note=note))


@router.post("/{cid}/close")
def close(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, cid: int, body: NoteBody) -> dict[str, Any]:
    return _act(conn, settings, viewer, cid, lambda: store.close(conn, settings, viewer, cid, body.note))


@router.post("/{cid}/withdraw")
def withdraw(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, cid: int) -> dict[str, Any]:
    return _act(conn, settings, viewer, cid, lambda: store.withdraw(conn, viewer, cid))


@router.post("/{cid}/reopen")
def reopen(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, cid: int, body: NoteBody) -> dict[str, Any]:
    return _act(conn, settings, viewer, cid, lambda: store.reopen(conn, settings, viewer, cid, body.note))
