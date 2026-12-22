"""文档上的写回端点：网页上保存（修改 / 新建）、这篇未关闭的贡献、编辑器用的原文、修改历史。

**这个 router 必须注册在阅读 router 之前**：阅读那边有 ``/api/doc/{basename:path}``，路径参数是贪心的，
后注册的话 ``/api/doc/x/raw`` 会被它当成 basename 为 ``x/raw`` 的文档、回 404。

贡献与原文挂在写回开关下（关着 404）；修改历史不受开关影响。看不见的文档一律 404。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from canon.core.scopes import dir_for_path
from canon.core.version import content_version
from canon.query.docs import DocView, get_doc
from canon.web.api.proposals import EvidenceRef, require_writeback_enabled
from canon.web.deps import ApiViewerDep, ConnDep, SettingsDep
from canon.writeback import contributions, direct, drafts, history
from canon.core.layout import layout_of
from canon.writeback.gates import never_writable

router = APIRouter(prefix="/api/doc", tags=["doc-writeback"])
_WRITEBACK = [Depends(require_writeback_enabled)]
save_router = APIRouter(prefix="/api/save", tags=["doc-writeback"], dependencies=_WRITEBACK)

#: 拒绝的 code → HTTP 状态；没列的是 422（内容不合规）
_STATUS = {
    "unauthenticated": 401,
    "read_only_token": 403,
    "no_write_grant": 403,
    "forbidden": 403,
    "conflict": 409,
    "push_conflict": 409,
    "rate_limited": 429,
    "error": 500,
    "busy": 503,
    "not_ready": 503,
}


class SaveDoc(BaseModel):
    #: 给了就是改这一篇（要带打开时的 ``base_version``），不给就是在 ``directory`` 下新建 ``filename``
    basename: str | None = None
    base_version: str | None = None
    directory: str = Field("", max_length=1024)
    filename: str = Field("", max_length=255)
    content: str
    #: 改了什么。第一行进 commit 主题；不写就用默认的一句
    message: str = Field("", max_length=direct.MAX_MESSAGE_CHARS)
    sources: list[EvidenceRef] = Field(default_factory=list, max_length=direct.MAX_SOURCES)


@save_router.post("")
def save_doc(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, body: SaveDoc) -> dict[str, Any]:
    """网页上的「保存」：对这个目录有写权限就直接落成一个 commit。

    与 MCP 的 ``write_kb`` 是同一条写路（权限、版本比对、写入规则、署名都在那里），只是一次一篇。
    """
    if body.basename:
        change = {
            "op": "edit", "basename": body.basename, "base_version": body.base_version, "content": body.content,
        }
        message = body.message.strip() or f"编辑 {body.basename}"
    else:
        change = {"op": "create", "directory": body.directory, "filename": body.filename, "content": body.content}
        message = body.message.strip() or f"新建 {body.filename.strip().removesuffix('.md')}"
    out = direct.write(
        conn, settings, viewer, message=message, changes=[change], sources=[s.model_dump() for s in body.sources]
    )
    if out["ok"]:
        return out
    # 只有一篇，「1 处冲突，整组未落库」不如直接说是怎么回事
    problems = [*(out.get("conflicts") or []), *(out.get("errors") or [])]
    said = [e["message"] for e in problems if e.get("message")] or [
        g["message"]
        for f in out.get("gate_report") or []
        for g in f["results"]
        if not g["ok"] and g["level"] == "error"
    ]
    raise HTTPException(
        status_code=_STATUS.get(out["code"], 422),
        detail={**out, "reason": "；".join(said) or out.get("reason") or "没有保存"},
    )


def _doc_or_404(conn, viewer, basename: str) -> DocView:
    doc = get_doc(conn, viewer=viewer, basename=basename)
    if doc is None:
        raise HTTPException(status_code=404, detail="not found")
    return doc


@router.get("/{basename:path}/contributions", dependencies=_WRITEBACK)
def doc_contributions(conn: ConnDep, viewer: ApiViewerDep, basename: str) -> dict[str, Any]:
    """这篇尚未关闭的贡献：能看这篇的人都能看；``can_write`` 给文档页「⋯」画移动 / 删除用。"""
    doc = _doc_or_404(conn, viewer, basename)
    d = dir_for_path(doc.path)
    # 漂移扫描：「可写」不算路径闸门永远拦着的目录——admin 打开 sensitive/ 下的文档时
    # 前端不该画出必然被引擎拒绝的移动 / 删除
    return {
        "basename": doc.basename,
        "can_write": viewer.write_granted(d) and not never_writable(d, layout_of(conn)),
        "items": contributions.open_on_doc(conn, doc.basename),
    }


@router.get("/{basename:path}/raw", dependencies=_WRITEBACK)
def doc_raw(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, basename: str) -> dict[str, Any]:
    """文件原文 + 版本（编辑器用）：从工作副本读，原样换行；开头的 BOM 去掉（落库时引擎补回）。"""
    doc = _doc_or_404(conn, viewer, basename)
    raw = drafts.read_raw(Path(settings.kb_root), doc.path)
    if raw is None:
        raise HTTPException(status_code=404, detail="not found")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=422, detail={"reason": "这篇不是合法的 UTF-8，不能在线编辑，请在本地改"}
        ) from exc
    if text.startswith(drafts.BOM):
        text = text[1:]
    return {"basename": doc.basename, "path": doc.path, "version": content_version(raw), "raw": text}


# ── 修改历史：不挂写回开关——只读的 git 历史，写回关着也照常 ─────────
@router.get("/{basename:path}/history/{sha}")
def doc_history_diff(
    conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, basename: str, sha: str
) -> dict[str, Any]:
    out = history.doc_commit_diff(conn, settings, viewer, basename, sha)
    if out is None:
        raise HTTPException(status_code=404, detail="not found")
    return out


@router.get("/{basename:path}/history")
def doc_history(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, basename: str) -> dict[str, Any]:
    out = history.doc_history(conn, settings, viewer, basename)
    if out is None:
        raise HTTPException(status_code=404, detail="not found")
    return out
