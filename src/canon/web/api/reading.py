"""JSON REST。

两条贯穿全局的约定：

1. **不可见与不存在都返回 404**，绝不用 403 区分——用状态码区分「无权」与
   「不存在」等于在硬墙上开一个存在性探测接口。
2. **每个文档项都带 provenance**，与 MCP 工具同一形状。
"""

from __future__ import annotations

import io
import tempfile
import time
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from canon.agent import tools as tools_mod
from canon.agent import toolspec
from canon.core import gap_log, usage
from canon.core.db import get_meta
from canon.core.layout import META_LAYOUT_ERROR
from canon.core.site import site_url
from canon.query import export as export_mod
from canon.query.export import _reassemble
from canon.query.docs import (
    get_doc,
    get_section,
    list_docs,
    list_sections,
    nav_docs,
    visible_dirs,
    recently_updated,
    zone_counts,
)
from canon.parse.render import DbResolver, render_document
from canon.query.graph import global_graph, local_graph, related, service_graph
from canon.core.scopes import ROOT, normalize_prefix
from canon.query.health import (
    broken_links,
    missing_frontmatter,
    orphan_docs,
    stale_docs,
)
from canon.query.search import Fts5SearchBackend
from canon.query.services import docs_for_service, public_services, service_doc_counts
from canon.query.synonyms import overview as synonyms_overview
from canon.web.deps import AdminDep, ApiViewerDep, ConnDep, SettingsDep, StatusDep

router = APIRouter(prefix="/api", tags=["api"])

MAX_LIMIT = 200


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="not found")


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


@router.get("/stats")
def stats(conn: ConnDep, viewer: ApiViewerDep, status: StatusDep) -> dict[str, Any]:
    zones = zone_counts(conn, viewer=viewer)
    return {
        "docs": sum(n for _, n in zones),
        "zones": [{"zone": z, "count": n} for z, n in zones],
        "services": len(public_services(conn, viewer=viewer)),
        "broken_links": len(broken_links(conn, viewer)),
        "index": status.as_dict(),
        "viewer": {"user_id": viewer.user_id, "roles": list(viewer.roles)},
    }


@router.get("/nav")
def nav(conn: ConnDep, viewer: ApiViewerDep) -> dict[str, Any]:
    """侧栏的全部可见文档。一次给完，前端自己建树。"""
    return {"docs": nav_docs(conn, viewer=viewer)}


@router.get("/search")
def search(
    request: Request,
    conn: ConnDep,
    viewer: ApiViewerDep,
    q: Annotated[str | None, Query(min_length=1)] = None,
    tag: str | None = None,
    zone: Annotated[list[str] | None, Query()] = None,   # 可重复；只取第一个做分面
    service: str | None = None,
    evidence: str | None = None,
    stale_before: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    # 只按字面检索：不认同义词表
    exact: bool = False,
) -> dict[str, Any]:
    # 请求里的 zone / tag 都只是展示分面，只能收窄不能扩宽——可见范围由 Viewer 定。
    if not q and not tag:
        raise HTTPException(status_code=422, detail="q 与 tag 至少给一个")
    started = time.monotonic()
    outcome = Fts5SearchBackend(conn).search(
        q,
        tag=tag,
        dirs=visible_dirs(conn, viewer),
        zone=(zone[0] if zone else None),
        service=service,
        evidence=evidence,
        stale_before=stale_before,
        limit=limit,
        offset=offset,
        exact=exact,
    )
    # 只计数，**不带搜索词**（detail 里也不带）：搜了什么是「知识缺口」那条线的事，不在使用看板里。
    usage.record(
        user=viewer.user_id,
        ip=_client_ip(request),
        channel="网页",
        what="搜索",
        status=usage.OK,
        seconds=time.monotonic() - started,
    )
    # 知识缺口：没搜到的词只记进内存缓冲（永不抛、不碰库），不记是谁搜的。带筛选 / 翻页 / 只按标签的不算；
    # exact 也不算——字面检索搜不到不代表库里没有。
    gap_log.observe(
        query=q,
        count=len(outcome.hits),
        match=outcome.match,
        dropped=outcome.dropped,
        user=viewer.user_id,
        channel="网页",
        filtered=bool(tag or zone or service or evidence or stale_before or offset > 0 or not q or exact),
    )
    return {
        "query": q or "",
        "tag": tag,
        "count": len(outcome.hits),
        # 一共命中多少篇，不随翻页变；count 只是这一页的条数
        "total": outcome.total,
        # 降级要说出来，别让人以为是全词精确命中
        "match": outcome.match,
        "dropped": list(outcome.dropped),
        # 实际参与匹配的词，界面拿去做命中高亮
        "terms": list(outcome.terms),
        # 同义词扩展了什么、同义词多找到几篇（总数，不随翻页变）；没扩展时是 [] 与 0
        "expanded": [e.as_dict() for e in outcome.expanded],
        "synonym_count": outcome.synonym_count,
        "results": [h.as_dict() for h in outcome.hits],
    }


@router.get("/doc/{basename:path}/related")
def doc_related(
    conn: ConnDep,
    viewer: ApiViewerDep,
    basename: str,
    depth: Annotated[int, Query(ge=1, le=3)] = 1,
) -> dict[str, Any]:
    doc = get_doc(conn, viewer=viewer, basename=basename)
    if doc is None:
        raise _not_found()
    return {"basename": basename, **related(conn, doc.doc_id, viewer=viewer, depth=depth)}


@router.get("/doc/{basename:path}/source")
def doc_source(conn: ConnDep, viewer: ApiViewerDep, basename: str) -> dict[str, Any]:
    """原文全文（frontmatter + 正文），提案表单拿它做预填。

    走 ``get_doc`` 取可见性——看不到的文档在这里同样是 404。
    """
    view = get_doc(conn, viewer=viewer, basename=basename)
    if view is None:
        raise _not_found()
    row = conn.execute(
        "SELECT frontmatter, body, fm_present FROM doc WHERE id = ?", (view.doc_id,)
    ).fetchone()
    return {"basename": basename, "path": view.path, "source": _reassemble(row)}


@router.get("/doc/{basename:path}")
def doc(
    request: Request,
    conn: ConnDep,
    viewer: ApiViewerDep,
    basename: str,
    section: str | None = None,
    html: bool = False,
) -> dict[str, Any]:
    started = time.monotonic()
    view = get_doc(conn, viewer=viewer, basename=basename)
    if view is None:
        raise _not_found()
    payload = view.as_dict()
    payload["sections"] = list_sections(conn, basename, viewer=viewer)
    if section is not None:
        text = get_section(conn, basename, section, viewer=viewer)
        if text is None:
            raise _not_found()
        payload["section"] = section
        payload["body"] = text
    if html:
        payload["html"] = render_document(payload["body"], DbResolver(conn, viewer, view.path))
    # 本篇断链随文档一起给：正文里已经标红，页面底部还要能数清有几处。
    payload["broken_links"] = [
        {"target": r.target_raw, "form": r.form, "line": r.line}
        for r in broken_links(conn, viewer, doc_id=view.doc_id)
    ]
    # 成功返回才记（404 不记）；doc= 是规范 basename，热门文档按它汇总，不进日志行
    usage.record(
        user=viewer.user_id,
        ip=_client_ip(request),
        channel="网页",
        what="读文档",
        status=usage.OK,
        seconds=time.monotonic() - started,
        doc=view.basename,
    )
    return payload


@router.get("/service")
def services(conn: ConnDep, viewer: ApiViewerDep) -> dict[str, Any]:
    docs = service_doc_counts(conn, viewer=viewer)
    return {
        "services": [
            {
                "name": s["name"],
                "domain": s["domain"],
                "external": s["external"],
                "docs": docs.get(s["name"], 0),
            }
            for s in public_services(conn, viewer=viewer)
        ]
    }


@router.get("/service/{name}")
def service_detail(conn: ConnDep, viewer: ApiViewerDep, name: str) -> dict[str, Any]:
    found = public_services(conn, name, viewer=viewer)
    if not found:
        raise _not_found()
    row = found[0]
    grouped: dict[str, list[dict[str, Any]]] = {}
    for m in docs_for_service(conn, name, viewer=viewer):
        grouped.setdefault(m["zone"], []).append(
            {"basename": m["basename"], "path": m["path"], "title": m["title"]}
        )
    profile = None
    profile_html = None
    if row["profile"]:
        view = get_doc(conn, viewer=viewer, basename=row["profile"])
        if view is not None:
            profile = view.as_dict()
            profile_html = render_document(view.body, DbResolver(conn, viewer, view.path))
    return {
        "name": row["name"],
        "domain": row["domain"],
        "external": bool(row["external"]),
        "profile": profile,
        "profile_html": profile_html,
        "docs_by_zone": grouped,
    }


@router.get("/graph/global")
def graph_global(
    conn: ConnDep,
    viewer: ApiViewerDep,
    limit: Annotated[int, Query(ge=1, le=2000)] = 800,
    service_hubs: bool = False,
) -> dict[str, Any]:
    """全局图。``service_hubs`` 额外把同一服务的文档连到一个服务枢纽上。"""
    return global_graph(conn, viewer=viewer, limit=limit, service_hubs=service_hubs).as_dict()


@router.get("/graph/service/{name}")
def graph_service(conn: ConnDep, viewer: ApiViewerDep, name: str) -> dict[str, Any]:
    graph = service_graph(conn, name, viewer=viewer)
    if not graph.nodes:
        raise _not_found()
    return graph.as_dict()


@router.get("/graph/local/{basename:path}")
def graph_local(
    conn: ConnDep,
    viewer: ApiViewerDep,
    basename: str,
    depth: Annotated[int, Query(ge=0, le=3)] = 2,
) -> dict[str, Any]:
    view = get_doc(conn, viewer=viewer, basename=basename)
    if view is None:
        raise _not_found()
    return local_graph(conn, view.doc_id, viewer=viewer, depth=depth).as_dict()


@router.get("/health/{report}")
def health(conn: ConnDep, viewer: ApiViewerDep, report: str, days: int = 90) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if report in ("broken", "all"):
        rows = broken_links(conn, viewer)
        out["broken"] = [
            {
                "src_path": r.src_path,
                "src_title": r.src_title,
                "target": r.target_raw,
                "form": r.form,
                "line": r.line,
            }
            for r in rows
        ]
    if report in ("frontmatter", "all"):
        out["frontmatter"] = [
            {"path": r.path, "zone": r.zone, "reason": r.reason, "indexed": r.indexed}
            for r in missing_frontmatter(conn, viewer)
        ]
    if report in ("stale", "all"):
        out["stale"] = [
            {
                "path": r.path,
                "zone": r.zone,
                "title": r.title,
                "updated": r.updated,
                "days_stale": r.days_stale,
            }
            for r in stale_docs(conn, days=days, viewer=viewer)
        ]
    if report in ("orphan", "all"):
        out["orphan"] = [
            {"path": r.path, "zone": r.zone, "title": r.title, "outgoing": r.outgoing}
            for r in orphan_docs(conn, viewer)
        ]
    if report in ("synonyms", "all"):
        # 词表在根级：看得见根目录的人才有这一栏，看不见的连这个键都没有
        dirs = visible_dirs(conn, viewer)
        if dirs is None or ROOT in dirs:
            out["synonyms"] = synonyms_overview(conn)
            if error := get_meta(conn, META_LAYOUT_ERROR):
                out["layout_error"] = error
    if not out:
        raise _not_found()
    return out


@router.get("/recent")
def recent(
    conn: ConnDep, viewer: ApiViewerDep, limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 20
) -> dict[str, Any]:
    return {
        "docs": [
            d.as_dict(include_body=False)
            for d in recently_updated(conn, viewer=viewer, limit=limit)
        ]
    }


@router.get("/zone/{zone:path}")
def zone_listing(
    conn: ConnDep,
    viewer: ApiViewerDep,
    zone: str,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    if zone not in {z for z, _ in zone_counts(conn, viewer=viewer)}:
        raise _not_found()
    docs = list_docs(conn, viewer=viewer, zone=zone, limit=limit, offset=offset)
    return {"zone": zone, "docs": [d.as_dict(include_body=False) for d in docs]}


@router.get("/dir")
def dir_listing(
    conn: ConnDep,
    viewer: ApiViewerDep,
    path: str = "",
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    """一个目录**及其子目录**下的全部可见文档。

    ``path`` 省略即根级（``.``，不递归）。用查询参数而不是路径参数，是因为根级的
    规范值 ``.`` 在 URL 路径里会被点段规则折叠掉。
    """
    directory = normalize_prefix(path)
    # 硬墙口径：看不见的目录不是「无权限」，是「不存在」。这道判定必须**与分页无关**
    # ——拿 offset 去判会让 `?path=program/databases&offset=5` 返回 200 空列表，等于给硬墙开了
    # 一个翻页就能绕过的口子（`/api/zone/{zone}` 的存在性判定同样与 offset 无关）。
    if not list_docs(conn, viewer=viewer, dir=directory, limit=1, offset=0):
        raise _not_found()
    docs = list_docs(conn, viewer=viewer, dir=directory, limit=limit, offset=offset)
    return {"dir": directory, "docs": [d.as_dict(include_body=False) for d in docs]}


@router.get("/tools")
def tools_list() -> dict[str, Any]:
    """工具清单：只列 rest 面上的。写入与审核类只走 MCP。"""
    return {"tools": list(toolspec.names(toolspec.REST))}


@router.post("/tools/{name}")
def tools_call(
    request: Request,
    conn: ConnDep,
    viewer: ApiViewerDep,
    settings: SettingsDep,
    name: str,
    args: Annotated[dict[str, Any], Body(default_factory=dict)],
) -> dict[str, Any]:
    """REST 镜像：与 MCP 同一份 payload。请求体就是工具参数。

    给不跑 MCP 的脚本用，也让工具面能在没有 MCP 客户端的情况下被测。**只认 rest 面**：
    这条路接受会话 cookie，写入与审核类工具在这里一律不存在，不是 403 是 404。
    """
    ip = request.client.host if request.client else ""
    started = time.monotonic()

    def used(status: str, reason: Any = None, doc: str | None = None) -> None:
        usage.record(
            user=viewer.user_id,
            ip=ip,
            channel="网页",
            what=name,
            status=status,
            seconds=time.monotonic() - started,
            detail={**usage.digest_args(args), "原因": reason},
            doc=doc,
        )

    if name not in toolspec.names(toolspec.REST):
        used(usage.REFUSED, "没有这个工具")
        raise _not_found()
    ctx = toolspec.ToolContext(
        surface=toolspec.REST,
        site=site_url(settings.public_url, request.headers, request.url.scheme),
        ip=ip,
    )
    try:
        # settings 与 ctx 都是位置参数，请求体里再出现同名键也只会撞成 TypeError → 422，
        # 盖不掉运维配的预算与开关，也冒充不了 MCP 面。
        result = tools_mod.call(conn, viewer, name, settings, ctx, **args)
    except KeyError as exc:
        used(usage.REFUSED, "没有这个工具")
        raise _not_found() from exc
    except (TypeError, ValueError) as exc:
        used(usage.REFUSED, str(exc))
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PermissionError as exc:
        used(usage.REFUSED, str(exc))
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        used(usage.FAILED, f"{type(exc).__name__}: {exc}")
        raise
    if result is None:
        used(usage.OK, "不存在或看不见")
        raise _not_found()
    if isinstance(result, dict) and result.get("ok") is False:
        used(usage.REFUSED, result.get("reason") or result.get("code"))
    else:
        used(usage.OK, doc=usage.doc_read(name, result, args))
    return {"tool": name, "result": result}


@router.get("/export")
def export(conn: ConnDep, viewer: AdminDep) -> StreamingResponse:
    """导出端点。**只给 admin**：别的角色和管理后台一样 404。

    可见范围**只来自 Viewer**，不接受任何查询参数覆盖——否则导出就成了绕过
    硬墙的旁路（规则①）。审计照旧无条件写（规则③）。
    """
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "kb.zip"
        manifest = export_mod.export_zip(
            conn,
            dest,
            user=viewer.user_id or "anonymous",
            viewer=viewer,
        )
        payload = dest.read_bytes()
    stamp = manifest.exported_at[:10]
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="canon-{stamp}.zip"',
            "X-Canon-Doc-Count": str(manifest.doc_count),
            "X-Canon-Commit": manifest.kb_commit_sha or "",
        },
    )
