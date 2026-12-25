"""知识库工具面。

**一套定义，两个消费者**：MCP endpoint 与站内 agent 打的是同一批函数。工具建在
repository 层之上，zone 硬墙**自动继承**——本模块不写一行权限代码，
出现 ``WHERE zone`` 就是设计错误。

设计成可导航的多步工具，而不是一次性召回：每个工具对应 AGENTS.md 里已有的一条
检索路，agent 走的是既定策略。

三个关键取舍：

1. ``get_doc`` 必须支持按小节取。``crm-库表结构`` 4000+ 行、201 张表，整篇灌入
   会吃掉大半上下文窗口。``search_kb`` 只回摘要 + 路径，正文按需按节取——
   这是上下文预算的主要控制点，所以 ``search_kb`` 的返回里**没有 body 字段**。
2. API 与库表给专用工具，不靠全文搜。
3. 每个返回携带基线元数据（provenance），使 agent 能自判新鲜度并强制引用出处。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from canon.agent import toolspec
from canon.core import gap_log
from canon.core.config import DEFAULT_MAX_BODY_BYTES, DEFAULT_OUTLINE_BUDGET, WRITEBACK_OFF, triage_on
from canon.core.db import get_meta
from canon.core.paths import resolved_rel
from canon.core.provenance import from_doc_row
from canon.core.version import content_version
from canon.gitserve import GIT_URL_PATH
from canon.identity.access import Viewer
from canon.query.docs import get_doc as _get_doc
from canon.query.docs import (
    build_outline,
    docs_by_repo,
    root_rule_docs,
    scope_clause,
    section_view,
    visible_dirs,
    zone_counts,
)
from canon.query.graph import related as _related
from canon.query.search import Fts5SearchBackend
from canon.query.services import docs_for_service, public_services, service_doc_counts
from canon.skills import card as skill_card
from canon.skills import prompt as skill_prompt
from canon.skills import store as skill_store
from canon.writeback import readiness, refusals
from canon.writeback.counts import can_write_somewhere, counts_for

MAX_LIMIT = 100

TOOL_NAMES = (
    "search_kb",
    "get_doc",
    "get_service_facts",
    "find_api",
    "find_table",
    "list_related",
    "list_services",
    "get_index",
    "propose_edit",
    "whoami",
    "docs_for_repo",
    "write_kb",
    "submit_triage",
    "submit_contribution",
    "list_queue",
    "get_contribution",
    "review_contribution",
    "update_todo",
    "review_proposal",
    "list_skills",
    "skill_package",
)


def _clamp(limit: int) -> int:
    return max(1, min(int(limit), MAX_LIMIT))


def _visible_docs_clause(
    conn: sqlite3.Connection, viewer: Viewer, alias: str = "d"
) -> tuple[str, list[Any]] | None:
    """给 find_api / find_table 用的 join 条件。

    **直接借 ``docs.scope_clause``**——这里没有第二套权限判断，只是把同一组条件
    拼到 join 上（全库只有一处过滤实现）。
    """
    return scope_clause(conn, viewer, alias=alias)


def _prov(row: sqlite3.Row) -> dict[str, Any]:
    return from_doc_row(row).as_dict()


# ── 1. 全文 + 结构化过滤（兜底 grep） ──────────────────────────
def search_kb(
    conn: sqlite3.Connection,
    viewer: Viewer,
    query: str,
    *,
    service: str | None = None,
    zone: str | None = None,
    evidence: str | None = None,
    stale_before: str | None = None,
    limit: int = 20,
    outline: bool = False,
    outline_budget: int = DEFAULT_OUTLINE_BUDGET,
    exact: bool = False,
) -> dict[str, Any]:
    """全文 + 结构化过滤。**只回摘要与路径，不回正文。**

    每条带 ``bytes``（正文的 UTF-8 字节数）——它单独就足以判断「整篇拿还是
    按节拿」，是最便宜的那一半信息。

    ``outline=True`` 额外给每条的目录，省掉一次探测。**默认关**：返回体会大
    六七成，而一次检索通常只打开 1–2 篇。定点查一篇、已经知道要往里钻的时候再开它。

    认同义词：有扩展时才多出 ``expanded`` 与
    ``synonym_count``，``hint`` 最前面说一句扩展了什么；结果行只在是同义词命中时带
    ``"via_synonym": true``（省 token）。``exact=True`` 不读词表。
    """
    outcome = Fts5SearchBackend(conn).search(
        query,
        dirs=visible_dirs(conn, viewer),
        zone=zone,
        service=service,
        evidence=evidence,
        stale_before=stale_before,
        limit=_clamp(limit),
        exact=exact,
    )
    hits = outcome.hits
    sizes, bodies = _hit_bodies(conn, [h.doc_id for h in hits], want_body=outline)
    results: list[dict[str, Any]] = []
    for h in hits:
        row: dict[str, Any] = {
            "basename": h.basename,
            "title": h.title,
            "zone": h.zone,
            "service": h.service,
            "snippet": h.snippet,
            "bytes": sizes.get(h.doc_id, 0),
            "provenance": h.provenance.as_dict(),
        }
        if h.via_synonym:
            row["via_synonym"] = True
        if outline:
            entries = build_outline(bodies.get(h.doc_id, ""), budget=outline_budget)
            # 一条的大纲等于没有大纲，不值这个 token
            if len(entries) > 1:
                row["outline"] = entries
        results.append(row)
    hint = (
        "正文用 get_doc(basename, section=…) 按小节取，别整篇灌。"
        "bytes 就是整篇多大；不确定该取哪节就 search_kb(..., outline=True) 连目录一起拿。"
    )
    more = outcome.total > len(hits)
    if more:
        hint = (
            f"共 {outcome.total} 篇命中，这里只列了最相关的 {len(hits)} 篇；"
            f"要缩小范围就加词或带 service / zone，要看更多就调大 limit。{hint}"
        )
    # 降级要说出来——模型也需要知道自己拿到的不是全词精确命中。
    if outcome.match == "subset":
        hint = (
            f"注意：库里没有同时包含全部检索词的文档，以下结果是删掉"
            f"「{'、'.join(outcome.dropped)}」之后的命中，不是精确命中。{hint}"
        )
    elif outcome.match == "any":
        hint = f"注意：已放宽到任一命中，仍无结果。{hint}"
    # 同义词扩展说在降级提示之前：先说搜了哪些词，再说删了哪些
    if outcome.expanded:
        said = "；".join(f"{e.term} → {'、'.join(e.synonyms)}" for e in outcome.expanded)
        hint = (
            f"已按同义词扩展：{said}（多找到 {outcome.synonym_count} 篇）。"
            f"带 via_synonym 的是同义词命中的。只要字面命中就传 exact=true。{hint}"
        )
    out: dict[str, Any] = {
        "query": query,
        "count": len(hits),
        "match": outcome.match,
        "dropped": list(outcome.dropped),
        "results": results,
        "hint": hint,
    }
    if more:
        out["total"] = outcome.total
    if outcome.expanded:
        out["expanded"] = [e.as_dict() for e in outcome.expanded]
        out["synonym_count"] = outcome.synonym_count
    return out


def _hit_bodies(
    conn: sqlite3.Connection, doc_ids: list[int], *, want_body: bool
) -> tuple[dict[int, int], dict[int, str]]:
    """命中文档的字节数（以及需要时的正文）。

    不要 body 的时候只查长度——为了算个大小把 20 篇正文捞进内存，正是这个
    工具存在的意义的反面。``length()`` 数的是字符，套 ``CAST AS BLOB`` 才是字节。
    """
    if not doc_ids:
        return {}, {}
    marks = ", ".join("?" * len(doc_ids))
    cols = "id, length(CAST(body AS BLOB)) AS n" + (", body" if want_body else "")
    rows = conn.execute(f"SELECT {cols} FROM doc WHERE id IN ({marks})", doc_ids).fetchall()
    sizes = {r["id"]: r["n"] for r in rows}
    bodies = {r["id"]: r["body"] for r in rows} if want_body else {}
    return sizes, bodies


# ── 2. 穿透主树原文 ──────────────────────────────────────────


def _utf8(text: str) -> int:
    return len(text.encode("utf-8"))


def _fit(text: str, cap: int) -> tuple[str, int]:
    """按 UTF-8 字节截到 ``cap`` 以内，**切在行边界上**。

    切在字节中间会把一个汉字劈成两半；切在行中间会把一行表格 / 一条列表项
    劈成半句，读的人分不清那是原文还是截断。返回（正文, 实际字节数）。
    """
    size = _utf8(text)
    if size <= cap:
        return text, size
    kept: list[str] = []
    used = 0
    for line in text.split("\n"):
        add = _utf8(line) + (1 if kept else 0)
        if used + add > cap:
            break
        kept.append(line)
        used += add
    return "\n".join(kept), used


def get_doc(
    conn: sqlite3.Connection,
    viewer: Viewer,
    basename: str,
    *,
    section: str | None = None,
    raw: bool = False,
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    outline_budget: int = DEFAULT_OUTLINE_BUDGET,
    kb_root: str | Path | None = None,
) -> dict[str, Any] | None:
    """取整篇或指定小节。不可见即不存在（返回 None）。

    上下文预算在**这一层**，不在 ``query.docs``——网页端在浏览器里
    渲染，没有预算，给它一个截断过的正文只会让页面变成半截。

    - 无 section 且整篇超预算 → **只回大纲，不回正文**。这一步把「白扔的探测
      调用」变成「本来就该有的目录调用」。
    - 带 section → 只回该节内部的下一级标题，不再把整份目录重复一遍。
    - 带 section 且仍超预算 → 行边界截断并标出来。照大纲走不会走到这里，
      这是防调用方自己拼 section 名的兜底。

    ``path`` 永远回。``version``（这篇当前的版本号，用 write_kb 改它时作
    base_version）通常也回，但 ``raw=True`` 时如果取不到真实字节（没给 ``kb_root``、磁盘上
    的真实落点跟索引记录的不一致——比如符号链接、读盘失败），既不回 ``version`` 也不回
    ``bytes``：那几种情况下没有"现在的字节"可言，回一个只是索引旧记录的 ``version`` 会被
    误当成 base_version（复审 round 1/2）。``raw=True`` 且没给 section → 回**文件原文**
    （含 frontmatter、原样换行，从工作副本读），不回 body；原文超过 ``max_body_bytes`` 时
    不回原文，只提示用 replacements 改。``raw`` 与 ``section`` 同时给时忽略 ``raw``。
    """
    doc = _get_doc(conn, viewer=viewer, basename=basename)
    if doc is None:
        return None
    head: dict[str, Any] = {
        "basename": basename,
        "title": doc.title,
        "zone": doc.zone,
        "service": doc.service,
        "section": section,
        "path": doc.path,
        "version": doc.version,
    }
    prov = doc.provenance.as_dict()

    if section is None and raw:
        return _raw_doc(
            head,
            doc,
            prov,
            kb_root=kb_root,
            max_body_bytes=max_body_bytes,
            outline_budget=outline_budget,
        )

    if section is None:
        size = _utf8(doc.body)
        out = {
            **head,
            "bytes": size,
            "outline": build_outline(doc.body, budget=outline_budget),
        }
        if size > max_body_bytes:
            out["body_omitted"] = True
            out["hint"] = (
                f"整篇 {size} 字节，超过 {max_body_bytes} 字节的上限，没回正文。"
                "按 outline 里的 heading 用 get_doc(basename, section=…) 取，"
                "每条的 bytes 就是那一节多大。"
            )
        else:
            out["body"] = doc.body
        out["provenance"] = prov
        return out

    view = section_view(conn, basename, section, viewer=viewer)
    if view is None:
        return {
            **head,
            "error": f"没有名为 {section!r} 的小节",
            "outline": build_outline(doc.body, budget=outline_budget),
            "provenance": prov,
        }
    total = _utf8(view.text)
    body, returned = _fit(view.text, max_body_bytes)
    out = {
        **head,
        "section_path": view.path,
        "siblings": {"prev": view.prev, "next": view.next},
        # 该节内部的下一级——还能不能往下钻。整份目录调用方已经有了。
        "outline": view.children,
    }
    if returned < total:
        out["truncated"] = True
        out["returned_bytes"] = returned
        out["total_bytes"] = total
        out["hint"] = (
            f"这一节 {total} 字节，超过 {max_body_bytes} 字节的上限，只回了前半截。"
            "按 outline 里的子标题分开取。"
        )
    else:
        out["bytes"] = total
    out["body"] = body
    out["provenance"] = prov
    return out


def _raw_doc(
    head: dict[str, Any],
    doc: Any,
    prov: dict[str, Any],
    *,
    kb_root: str | Path | None,
    max_body_bytes: int,
    outline_budget: int,
) -> dict[str, Any]:
    """``get_doc(raw=True)``：从工作副本读原文。版本按读到的字节现算——write_kb 比对的就是它。

    没能读到真实字节的几条分支（没给 kb_root / 路径指向别处 / 读盘出错）一律不回
    ``version``：``head`` 里带的是索引记录的旧版本号，跟"磁盘上现在是什么"对不上，
    回了反而会被当成 base_version 误用。
    """
    out: dict[str, Any] = {**head, "outline": build_outline(doc.body, budget=outline_budget)}
    if kb_root is None:
        out.pop("version", None)
        out["raw_omitted"] = True
        out["hint"] = "这里取不到工作副本里的原文，用 get_doc(basename) 读正文。"
        out["provenance"] = prov
        return out
    root = Path(kb_root)
    resolved = resolved_rel(root, doc.path)
    if resolved is None or resolved != doc.path:
        # 索引器已经不收符号链接，这里是第二道：索引落后于磁盘变化时
        # （比如索引之后才建的符号链接），`doc.path` 仍可能在磁盘上指向库外或库内
        # 别处——跟 writeback.engine 的 _resolved_rel 同一道闸门，绝不读这个路径。
        out.pop("version", None)
        out["raw_omitted"] = True
        out["hint"] = "这篇在工作副本里指向别处（符号链接），不能取原文。"
        out["provenance"] = prov
        return out
    try:
        data = (root / doc.path).read_bytes()
    except OSError:
        out.pop("version", None)
        out["raw_omitted"] = True
        out["hint"] = "工作副本里读不到这篇（索引可能落后了），稍后再试。"
        out["provenance"] = prov
        return out
    out["version"] = content_version(data)
    out["bytes"] = len(data)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        out["raw_omitted"] = True
        out["hint"] = "这篇不是合法的 UTF-8，不能在线修改，请在本地改。"
    else:
        if len(data) > max_body_bytes:
            out["raw_omitted"] = True
            out["hint"] = (
                f"原文 {len(data)} 字节，超过 {max_body_bytes} 字节的上限，没回原文。"
                "改它请用 write_kb 的 replacements 精确替换，不要整篇重写；"
                "要看内容就照 outline 用 get_doc(basename, section=…) 取。"
            )
        else:
            out["raw"] = text
    out["provenance"] = prov
    return out


# ── 3. 服务事实：优先给服务档案（kind = service） ──────────────────────────
def _counts_by_service(conn: sqlite3.Connection, viewer: Viewer, table: str) -> dict[str, int]:
    """服务名 → 看得见的接口（``api_route``）或库表（``db_table``）有几个。在库里数，不拿 find_api / find_table
    的清单数：那两个最多列 ``MAX_LIMIT`` 条，多出来的会被数没。"""
    scope = _visible_docs_clause(conn, viewer)
    if scope is None:
        return {}
    clause, params = scope
    rows = conn.execute(
        f"SELECT x.service, count(*) AS n FROM {table} x JOIN doc d ON d.id = x.doc "
        f"WHERE x.service IS NOT NULL AND {clause} GROUP BY x.service",
        params,
    ).fetchall()
    return {r["service"]: r["n"] for r in rows}


def get_service_facts(
    conn: sqlite3.Connection,
    viewer: Viewer,
    service: str,
    *,
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    outline_budget: int = DEFAULT_OUTLINE_BUDGET,
) -> dict[str, Any] | None:
    """服务档案、它的文档与接口 / 库表数。档案超过预算时与 ``get_doc`` 一样：只回大纲，不回正文。"""
    found = public_services(conn, service, viewer=viewer)
    if not found:
        return None
    row = found[0]
    grouped: dict[str, list[dict[str, Any]]] = {}
    for m in docs_for_service(conn, service, viewer=viewer):
        grouped.setdefault(m["zone"], []).append(
            {"basename": m["basename"], "title": m["title"], "path": m["path"]}
        )
    profile = None
    if row["profile"]:
        doc = _get_doc(conn, viewer=viewer, basename=row["profile"])
        if doc is not None:
            profile = {"basename": doc.basename}
            size = _utf8(doc.body)
            if size > max_body_bytes:
                profile |= {
                    "bytes": size,
                    "body_omitted": True,
                    "outline": build_outline(doc.body, budget=outline_budget),
                    "hint": (
                        f"档案 {size} 字节，超过 {max_body_bytes} 字节的上限，没回正文。"
                        f"按 outline 里的 heading 用 get_doc({doc.basename!r}, section=…) 取。"
                    ),
                }
            else:
                profile["body"] = doc.body
            profile["provenance"] = doc.provenance.as_dict()
    return {
        "name": row["name"],
        "domain": row["domain"],
        "external": bool(row["external"]),
        "profile": profile,
        "docs_by_zone": grouped,
        "route_count": _counts_by_service(conn, viewer, "api_route").get(service, 0),
        "table_count": _counts_by_service(conn, viewer, "db_table").get(service, 0),
    }


# ── 4. 要接口契约：按路由/控制器直查 ─────────────────────────


def find_api(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    service: str | None = None,
    method: str | None = None,
    path_pattern: str | None = None,
    controller: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    scope = _visible_docs_clause(conn, viewer)
    if scope is None:
        return []
    clause, params = scope
    where = [clause]
    if service:
        where.append("r.service = ?")
        params.append(service)
    if method:
        where.append("r.method = ?")
        params.append(method.upper())
    if path_pattern:
        where.append("r.full_path LIKE ?")
        params.append(f"%{path_pattern}%")
    if controller:
        where.append("r.controller = ?")
        params.append(controller)
    rows = conn.execute(
        "SELECT r.method, r.full_path, r.path, r.route_prefix, r.path_complete, "
        "       r.name, r.service, r.controller, r.area, "
        "       r.heading, d.basename, d.path AS doc_path, d.evidence, d.evidence_cat, d.verified, "
        "       d.baseline_date, d.updated, d.undated, d.commit_sha "
        "FROM api_route r JOIN doc d ON d.id = r.doc "
        f"WHERE {' AND '.join(where)} "
        "ORDER BY r.service, r.full_path LIMIT ?",
        [*params, _clamp(limit)],
    ).fetchall()
    return [
        {
            "method": r["method"],
            "full_path": r["full_path"],
            # 0 表示文档只写了「按约定路由」，前缀无从重建——别把半截路径当真
            "path_complete": bool(r["path_complete"]),
            "route_prefix": r["route_prefix"],
            "name": r["name"],
            "service": r["service"],
            "controller": r["controller"],
            "area": r["area"],
            "basename": r["basename"],
            "section": r["heading"],
            "provenance": _prov(_route_prov_row(r)),
        }
        for r in rows
    ]


def _route_prov_row(r: sqlite3.Row) -> dict[str, Any]:
    return {
        "path": r["doc_path"],
        "evidence": r["evidence"],
        "evidence_cat": r["evidence_cat"],
        "verified": r["verified"],
        "baseline_date": r["baseline_date"],
        "updated": r["updated"],
        "undated": r["undated"],
        "commit_sha": r["commit_sha"],
    }


# ── 5. 查库表 ────────────────────────────────────────────────


def find_table(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    table: str | None = None,
    db: str | None = None,
    service: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    scope = _visible_docs_clause(conn, viewer)
    if scope is None:
        return []
    clause, params = scope
    where = [clause]
    if table:
        where.append("t.table_name LIKE ?")
        params.append(f"%{table}%")
    if db:
        where.append("t.db = ?")
        params.append(db)
    if service:
        where.append("t.service = ?")
        params.append(service)
    rows = conn.execute(
        "SELECT t.table_name, t.db, t.service, t.heading, d.basename, d.path AS doc_path, "
        "       d.evidence, d.evidence_cat, d.verified, d.baseline_date, d.updated, d.undated, d.commit_sha "
        "FROM db_table t JOIN doc d ON d.id = t.doc "
        f"WHERE {' AND '.join(where)} "
        "ORDER BY t.db, t.table_name LIMIT ?",
        [*params, _clamp(limit)],
    ).fetchall()
    return [
        {
            "table": r["table_name"],
            "db": r["db"],
            "service": r["service"],
            "basename": r["basename"],
            "section": r["heading"],
            "provenance": _prov(_route_prov_row(r)),
        }
        for r in rows
    ]


# ── 6. 关系图能力给 agent ────────────────────────────────────


def list_related(
    conn: sqlite3.Connection, viewer: Viewer, basename: str, *, depth: int = 1
) -> dict[str, Any] | None:
    doc = _get_doc(conn, viewer=viewer, basename=basename)
    if doc is None:
        return None
    return {"basename": basename, **_related(conn, doc.doc_id, viewer=viewer, depth=depth)}


# ── 7 / 8. 导航兜底 ──────────────────────────────────────────


def list_services(conn: sqlite3.Connection, viewer: Viewer) -> list[dict[str, Any]]:
    docs = service_doc_counts(conn, viewer=viewer)
    routes = _counts_by_service(conn, viewer, "api_route")
    tables = _counts_by_service(conn, viewer, "db_table")
    return [
        {
            "name": r["name"],
            "domain": r["domain"],
            "external": bool(r["external"]),
            "docs": docs.get(r["name"], 0),
            "routes": routes.get(r["name"], 0),
            "tables": tables.get(r["name"], 0),
        }
        for r in public_services(conn, viewer=viewer)
    ]


def get_index(conn: sqlite3.Connection, viewer: Viewer) -> dict[str, Any]:
    counts = zone_counts(conn, viewer=viewer)
    return {
        "docs": sum(n for _, n in counts),
        "zones": [{"zone": z, "count": n} for z, n in counts],
        "services": len(public_services(conn, viewer=viewer)),
        "commit_sha": get_meta(conn, "commit_sha"),
        "indexed_at": get_meta(conn, "indexed_at"),
        "viewer": {"user_id": viewer.user_id, "roles": list(viewer.roles)},
        "hint": (
            "先查 get_service_facts(service)；要接口契约用 find_api；要库表用 find_table；"
            "不知道去哪就 search_kb。引用任何内容前看 provenance：verified=false 的是"
            "未核实材料，不得与知识库事实并列陈述。"
        ),
    }


# ── 9. 写回：提案队列 ─────────────────────────────


def propose_edit(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    content: str = "",
    rationale: str,
    evidence: list[Any] | None = None,
    kind: str = "edit",
    basename: str | None = None,
    zone: str | None = None,
    directory: str | None = None,
    filename: str | None = None,
    rewrite_links: bool = False,
    agent_name: str | None = None,
) -> dict[str, Any]:
    """提交一条提案进待审队列。

    **不直接写库**：经合规校验与人工审核后才落回 git。非 admin 只收删除 / 移动，
    且要能写涉及的目录；改内容用 write_kb 或 submit_contribution（拒绝时原样回一句话）。
    agent 提的 edit / create（只剩 admin）仍必须带可验证的源码位置或 commit。
    """
    from canon.writeback.proposals import NotAllowed, Rejected, check_initiator, submit

    try:
        check_initiator(
            conn,
            viewer,
            kind=kind,
            target_basename=basename,
            target_zone=zone,
            target_dir=directory,
            target_filename=filename,
        )
        proposal = submit(
            conn,
            viewer,
            kind=kind,
            content=content,
            rationale=rationale,
            evidence_refs=evidence,
            target_basename=basename,
            target_zone=zone,
            target_dir=directory,
            target_filename=filename,
            author_kind="agent",
            agent_name=agent_name,
            rewrite_links=rewrite_links,
        )
    except NotAllowed as exc:
        # 没挂 kind 的 NotAllowed 只会是发起人不对——没有可写的权限
        return refusals.refuse(refusals.code_of(exc, "no_write_grant"), str(exc), key="accepted")
    except Rejected as exc:
        # 没挂 kind 的 Rejected（缺 rationale、没给依据、未知 zone……）都是参数问题：invalid
        return refusals.refuse(
            refusals.code_of(exc, "invalid"),
            str(exc),
            key="accepted",
            gate_report=exc.gate_report,
            hint="改好再提。无依据、闸门未过的提案不会进队列。",
        )
    return {
        "accepted": True,
        "proposal_id": proposal.id,
        "status": proposal.status,
        "gate_report": proposal.gate_report,
        "hint": "已进待审队列，等另一位写权限者或 admin 审核后才会落回 git。",
    }


# ── 10. 我是谁 ─────────────────────────────────
API_VERSION = 1
#: whoami.server.features 的来源：功能 → 代表它的工具。工具在 SURFACES 里才算有
#: 加上 submit_contribution / review_contribution / submit_triage 之后自动出现，不用回来改这里。
FEATURES: tuple[tuple[str, str], ...] = (
    ("write_kb", "write_kb"),
    ("contributions", "submit_contribution"),
    ("review", "review_contribution"),
    ("triage", "submit_triage"),
    ("skills", "list_skills"),
)


def _skills_on(settings: Any) -> bool:
    """技能区开着没有。没有 Settings（库内直接调用）当作关着：技能区的开关在运维配的 Settings 里。"""
    return settings is not None and bool(settings.skills_enabled)


def _features(settings: Any) -> list[str]:
    out = []
    for feature, tool in FEATURES:
        if tool not in toolspec.SURFACES:
            continue
        if feature == "triage" and not triage_on(settings):
            continue  # 预处理没开（开关默认关，或没配模型）
        if feature == "skills" and not _skills_on(settings):
            continue  # 技能区关着
        out.append(feature)
    # 写侧工具的拒绝都带 code：不是工具、不看配置，无条件有；
    # skill 看到它才按 code 分情况，没有就回退到读 reason 的老办法
    out.append("refusal_codes")
    # git 同步入口不是工具，配了 bare 仓库就有
    if settings is not None and getattr(settings, "bare_repo", None) is not None:
        out.append("git_sync")
    return out


def whoami(
    conn: sqlite3.Connection, viewer: Viewer, *, settings: Any = None, ctx: Any = None
) -> dict[str, Any]:
    """会话开头先调一次：我是谁、这枚 token 能不能写、能写哪里、写回开没开、有几条待办。"""
    row = (
        conn.execute("SELECT display_name FROM user WHERE username = ?", (viewer.user_id,)).fetchone()
        if viewer.user_id
        else None
    )
    writeback = (
        readiness.state(conn, settings, is_admin=viewer.is_admin)
        if settings is not None
        else {"enabled": False, "ready": False, "reason": WRITEBACK_OFF}
    )
    out = {
        "user": {
            "username": viewer.user_id,
            "display_name": (row["display_name"] if row is not None else "") or viewer.user_id,
            "roles": list(viewer.roles),
        },
        "token": {"name": viewer.token_name, "can_write": viewer.write_allowed},
        "writeback": writeback,
        "write": {
            "can_write_any": can_write_somewhere(conn, viewer),
            "rules": [{"prefix": p, "allow": a} for p, a in viewer.flat_write_scopes],
        },
        "counts": counts_for(conn, viewer),
        "rule_docs": root_rule_docs(conn, viewer=viewer),
        "site": getattr(ctx, "site", "") or "",
        "server": {"api_version": API_VERSION, "features": _features(settings)},
        "skills": (
            skill_store.counts(conn, viewer, settings)
            if settings is not None
            else {"enabled": False, "updates": 0, "pending_review": 0}
        ),
    }
    if viewer.is_admin and "git_sync" in out["server"]["features"]:
        # 只给 admin：拉取 / 推送都要 admin；客户端用 git_url 设远端
        site = out["site"]
        out["sync"] = {"git_url": f"{site}{GIT_URL_PATH}" if site else "", "can_push": viewer.write_allowed}
    return out


# ── 11. 按代码仓库找文档 ────────────────────────
MAX_REPO_DOCS = 500
#: 代码基线的 commit 写在 frontmatter 的哪个键上：先认 baseline_commit（库里实际用的），再认 commit，
#: 最后 code_commit
_CODE_COMMIT_KEYS = ("baseline_commit", "commit", "code_commit")


def normalize_repo(repo: str) -> str:
    """仓库名或 git 地址 → 仓库名：取最后一段（``/``、``\\`` 或 ``:`` 之后），去掉 ``.git``。

    吃的是 untrusted 输入（工具参数），各种写法都得拿到合理结果、不许炸：
    scp 式 ``git@host:group/repo.git``、``https://…/repo.git``、``ssh://…``、裸仓库名、
    收尾斜杠、Windows 路径里的反斜杠。按 ``\\`` 切在 ``:`` 之前，``D:\\repos\\x`` 这种
    盘符冒号才不会被误当成 scp 的分隔符。空白或空值切完也是空字符串，调用方按「拒绝」处理。
    """
    text = (repo or "").strip().rstrip("/\\")
    for sep in ("/", "\\", ":"):
        if sep in text:
            text = text.rsplit(sep, 1)[-1]
    if text.lower().endswith(".git"):
        text = text[:-4]
    return text.strip()


def _repo_doc(view: Any) -> dict[str, Any]:
    fm = view.frontmatter
    code_commit = next(
        (str(fm[k]).strip() for k in _CODE_COMMIT_KEYS if str(fm.get(k) or "").strip()), None
    )
    branch = str(fm.get("branch") or "").strip() or None
    return {
        "basename": view.basename,
        "path": view.path,
        "zone": view.zone,
        "service": view.service,
        "title": view.title,
        "code_commit": code_commit,
        "branch": branch,
        "baseline_date": view.provenance.baseline_date,
        "updated": view.provenance.updated,
        "version": view.version,
    }


def docs_for_repo(
    conn: sqlite3.Connection, viewer: Viewer, repo: str, *, limit: int = 200
) -> dict[str, Any]:
    """按 frontmatter ``repo`` 找写这个仓库的文档，只回看得见的，每篇带代码基线与 version。"""
    key = normalize_repo(repo)
    if not key:
        raise ValueError("repo 要给仓库名（acme.crm）或 git 地址")
    views = docs_by_repo(conn, key, viewer=viewer, limit=max(1, min(int(limit), MAX_REPO_DOCS)))
    docs = [_repo_doc(v) for v in views]
    if docs:
        hint = (
            "按 code_commit / branch / baseline_date 判断每篇是基于哪一版代码写的；"
            "要改先 get_doc(basename, raw=True) 拿原文与 version，再用 write_kb。"
        )
    else:
        hint = (
            f"你看得见的范围内没有写着 repo: {key} 的文档。搜不到不等于不存在——"
            "也可能不在你的可见范围内；确实没有的话，能写就新建，不能写就提一条 missing 贡献。"
        )
    return {
        "repo": key,
        "services": sorted({d["service"] for d in docs if d["service"]}),
        "docs": docs,
        "hint": hint,
    }


# ── 12. 直改 ──────────────────────────────────
def write_kb(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    message: str,
    changes: list[Any],
    sources: list[Any] | None = None,
    todo_id: Any = None,
    settings: Any = None,
    ctx: Any = None,
) -> dict[str, Any]:
    """MCP 直改。真正的事在 ``writeback.direct``；这里只认面：write_kb **只在 MCP 上开放**——
    rest 面不注册它之外的第二道（REST 镜像接受会话 cookie）。带 ``todo_id`` 是修一条待修复。"""
    if ctx is None or ctx.surface != toolspec.MCP:
        return refusals.refuse("invalid", "write_kb 只在 MCP 上开放")
    from canon.writeback import direct

    return direct.write(
        conn,
        settings,
        viewer,
        message=message,
        changes=changes,
        sources=sources,
        agent=ctx.agent,
        site=ctx.site,
        todo_id=todo_id,
    )


# ── 13. 预处理的终止工具 ──────────────────────
def submit_triage(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    route: str,
    summary: str,
    reasoning: str = "",
    confidence: str = "medium",
    located: Any = None,
    duplicate_of: Any = None,
    draft: Any = None,
    suggested_location: Any = None,
    settings: Any = None,
    ctx: Any = None,
) -> dict[str, Any]:
    """预处理 agent 交结论用。结论由 ``writeback.triage`` 的循环当场接住并校验——它根本不经过这里；
    这里只是给 SURFACES 一个落点。从 triage 面之外调到这里一律拒绝（第二道）。"""
    if ctx is None or ctx.surface != toolspec.TRIAGE:
        return {"ok": False, "reason": "submit_triage 只给服务端的预处理 agent 用"}
    return {"ok": True, "hint": "结论由预处理循环校验，这里不落任何东西"}


# ── 14. 贡献与审核（只开在 MCP） ──────────────────
def _mcp_only(ctx: Any) -> str | None:
    """第二道：SURFACES 之外，函数自己也只认 MCP 面。"""
    if ctx is None or ctx.surface != toolspec.MCP:
        return "这个工具只在 MCP 上开放"
    return None


def submit_contribution(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    type: str,  # noqa: A002 ——参数名
    description: str,
    basename: str | None = None,
    directory: str | None = None,
    quote: str | None = None,
    suggestion: str | None = None,
    evidence: list[Any] | None = None,
    settings: Any = None,
    ctx: Any = None,
) -> dict[str, Any]:
    refused = _mcp_only(ctx)
    if refused:
        return refusals.refuse("invalid", refused, key="accepted")
    from canon.writeback import tooling

    return tooling.submit_contribution(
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
        agent=ctx.agent,
        site=ctx.site,
    )


def list_queue(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    view: str = "review",
    limit: int = 50,
    settings: Any = None,
    ctx: Any = None,
) -> dict[str, Any]:
    refused = _mcp_only(ctx)
    if refused:
        return refusals.refuse("invalid", refused)
    from canon.writeback import tooling

    return tooling.list_queue(conn, viewer, view=view, limit=limit)


def get_contribution(
    conn: sqlite3.Connection, viewer: Viewer, *, id: Any, settings: Any = None, ctx: Any = None  # noqa: A002
) -> dict[str, Any] | None:
    refused = _mcp_only(ctx)
    if refused:
        return refusals.refuse("invalid", refused)
    from canon.writeback import tooling

    return tooling.get_contribution(conn, settings, viewer, id=id)


def review_contribution(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    id: Any,  # noqa: A002
    action: str,
    note: str = "",
    claim: bool = False,
    settings: Any = None,
    ctx: Any = None,
) -> dict[str, Any] | None:
    refused = _mcp_only(ctx)
    if refused:
        return refusals.refuse("invalid", refused)
    from canon.writeback import tooling

    return tooling.review_contribution(conn, settings, viewer, id=id, action=action, note=note, claim=claim, site=ctx.site)


def update_todo(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    id: Any,  # noqa: A002
    action: str,
    note: str = "",
    settings: Any = None,
    ctx: Any = None,
) -> dict[str, Any] | None:
    refused = _mcp_only(ctx)
    if refused:
        return refusals.refuse("invalid", refused)
    from canon.writeback import tooling

    return tooling.update_todo(conn, settings, viewer, id=id, action=action, note=note)


def review_proposal(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    id: Any,  # noqa: A002
    action: str,
    note: str = "",
    settings: Any = None,
    ctx: Any = None,
) -> dict[str, Any] | None:
    refused = _mcp_only(ctx)
    if refused:
        return refusals.refuse("invalid", refused)
    from canon.writeback import tooling

    return tooling.review_proposal(conn, settings, viewer, id=id, action=action, note=note)


# ── 15. 技能区（只开在 MCP） ──────────────────
MAX_SKILL_REPORTS = 200


def _skills_gate(settings: Any, ctx: Any) -> dict[str, Any] | None:
    """两个技能工具共用的前置拒绝：不是 MCP 面 → invalid；技能区关着 → skills_off。"""
    refused = _mcp_only(ctx)
    if refused:
        return refusals.refuse("invalid", refused)
    if not _skills_on(settings):
        return refusals.refuse("skills_off", "这个站点没有开技能区")
    return None


def _reports(label: str, value: Any) -> list[tuple[str, str]] | str:
    """``[{name: str, version: str}]``，至多 ``MAX_SKILL_REPORTS`` 条 → ``[(名字, 版本)]``（同名的以后一条为准）；
    形状不对返回一句拒绝原因。"""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_SKILL_REPORTS:
        return f"{label} 要是至多 {MAX_SKILL_REPORTS} 项的列表：[{{\"name\": …, \"version\": …}}]"
    out: dict[str, str] = {}
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not isinstance(item.get("version"), str):
            return f"{label} 的每一项都要是 {{\"name\": 字符串, \"version\": 字符串}}"
        out[item["name"]] = item["version"]
    return list(out.items())


def _bookkeep(conn: sqlite3.Connection, fn: Any) -> None:
    """跑一段记账写入；库被占着（重建索引在写）就不记，不让它拖垮读工具。等锁时间会还原（``skill_store.best_effort``）。"""
    skill_store.best_effort(conn, fn)


def list_skills(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    installed: Any = None,
    skip: Any = None,
    settings: Any = None,
    ctx: Any = None,
) -> dict[str, Any]:
    refused = _skills_gate(settings, ctx)
    if refused:
        return refused
    reported = _reports("installed", installed)
    skipped = _reports("skip", skip)
    for parsed in (reported, skipped):
        if isinstance(parsed, str):
            return refusals.refuse("invalid", parsed)
    user = viewer.user_id
    # 报上来的：看得见（含已下架的）才认。版本号不合格的当没报——不记、也不拿它算动作
    known: dict[str, tuple[skill_store.Skill, str | None]] = {}
    unknown: list[str] = []
    for name, version in reported:
        skill = skill_store.get_skill(conn, name)
        if skill is None or not skill_store.can_see(conn, viewer, skill, include_archived=True):
            unknown.append(name)
        else:
            known[name] = (skill, version if skill_card.parse_semver(version) is not None else None)
    recorded = [(s.name, v) for s, v in known.values() if v is not None]
    skips = []
    for name, version in skipped:
        skill = skill_store.get_skill(conn, name)
        if skill is not None and skill_card.parse_semver(version) is not None and skill_store.can_see(
            conn, viewer, skill, include_archived=True
        ):
            skips.append((name, version))
    if user is not None and (recorded or skips):

        def write() -> None:
            for name, version in recorded:
                skill_store.record_install(conn, user, name, version, via="report")
            for name, version in skips:
                skill_store.record_skip(conn, user, name, version)

        _bookkeep(conn, write)

    site = ctx.site
    shown = skill_store.visible_skills(conn, viewer)
    shown_names = {s.name for s in shown}
    # 看得见但不在列表里的（已下架的、负责人还没上架的）：报过才回，告诉 agent 它们现在是什么状态
    extra = [s for s, _ in known.values() if s.name not in shown_names]
    rows = []
    for skill in [*shown, *extra]:
        version = known[skill.name][1] if skill.name in known else None
        row = skill_store.summary(conn, viewer, skill, reported=version)
        rows.append({**row, "url": f"{site}/skills/{skill.name}"})
    rows.extend({"name": name, "action": "unknown"} for name in unknown)
    return {"skills": rows, "site": site}


def skill_package(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    name: Any,
    version: Any = None,
    settings: Any = None,
    ctx: Any = None,
) -> dict[str, Any]:
    refused = _skills_gate(settings, ctx)
    if refused:
        return refused
    if not isinstance(name, str) or not (version is None or isinstance(version, str)):
        return refusals.refuse("invalid", "name 与 version 都要是字符串")
    skill = skill_store.get_skill(conn, name)
    # 看不见的技能永远先报 not_found（不暗示它存在），然后才轮到版本的问题
    if skill is None or not skill_store.can_see(conn, viewer, skill):
        return refusals.refuse("not_found", skill_store.NOT_FOUND_TEXT)
    try:
        steps, expires_at, items = skill_prompt.issue_prompt(
            conn, viewer, [(name, version)], site=ctx.site, via="mcp"
        )
    except skill_store.SkillError as exc:
        return refusals.refuse("invalid", str(exc))
    item = items[0]
    return {
        "name": item.name,
        "version": item.version,
        "listed": item.listed,
        "sha256": item.sha256,
        "size": item.size,
        "download_url": item.url,
        "expires_at": expires_at,
        "card": {
            k: item.card[k] for k in ("requires", "setup", "check", "user_todo", "recommends", "needs_canon")
        },
        "steps": steps,
    }


# ── 分发（MCP 与 REST 共用） ─────────────────────────────────
_DISPATCH = {
    "search_kb": search_kb,
    "get_doc": get_doc,
    "get_service_facts": get_service_facts,
    "find_api": find_api,
    "find_table": find_table,
    "list_related": list_related,
    "list_services": list_services,
    "get_index": get_index,
    "propose_edit": propose_edit,
    "whoami": whoami,
    "docs_for_repo": docs_for_repo,
    "write_kb": write_kb,
    "submit_triage": submit_triage,
    "submit_contribution": submit_contribution,
    "list_queue": list_queue,
    "get_contribution": get_contribution,
    "review_contribution": review_contribution,
    "update_todo": update_todo,
    "review_proposal": review_proposal,
    "list_skills": list_skills,
    "skill_package": skill_package,
}

# 这几个吃上下文预算。预算由**运维配的 Settings** 说了算，请求体说了不算——
# REST 镜像把请求体整个摊成 kwargs，不先抹掉的话谁都能自己把上限调到无穷大，
# 这条闸门就白设了。get_doc 的 kb_root 同理（raw 从工作副本读原文）：
# 请求体给一个别的目录，就能让它去读服务器上别处的文件。
_BUDGETED: dict[str, tuple[str, ...]] = {
    "get_doc": ("max_body_bytes", "outline_budget", "kb_root"),
    "get_service_facts": ("max_body_bytes", "outline_budget"),
    "search_kb": ("outline_budget",),
}

#: 受写回总开关管的工具。关着时在分发口一律拒，MCP 与 REST 镜像一起管住。
_WRITEBACK_TOOLS: frozenset[str] = frozenset(
    {
        "propose_edit",
        "write_kb",
        "submit_contribution",
        "list_queue",
        "get_contribution",
        "review_contribution",
        "update_todo",
        "review_proposal",
    }
)

#: 要服务端上下文（Settings、ToolContext）的工具。它们的函数签名多收两个关键字参数
#: ``settings=`` 与 ``ctx=``，由这里注入——请求体给不了。
_NEEDS_CONTEXT: frozenset[str] = frozenset(
    {
        "whoami",
        "write_kb",
        "submit_triage",
        "submit_contribution",
        "list_queue",
        "get_contribution",
        "review_contribution",
        "update_todo",
        "review_proposal",
        "list_skills",
        "skill_package",
    }
)


def call(
    conn: sqlite3.Connection,
    viewer: Viewer,
    name: str,
    /,
    settings: Any = None,
    ctx: Any = None,
    **kwargs: Any,
) -> Any:
    """按名字分发一次工具调用。工具名是仅位置参数：skill_package 有一个叫 ``name`` 的工具参数。

    **settings 与 ctx 走位置参数，不走 kwargs**：REST 镜像 /api/tools/{name} 把请求体整个摊成
    kwargs，请求体里再出现 ``settings`` / ``ctx`` 只会撞成 TypeError → 422，换不掉运维配的预算
    与开关，也冒充不了消费者的面。``ctx`` 给了就按它的面再把一次关：不在那一面上的
    工具当作不存在（KeyError）——各消费者自己的过滤之外，这里是第二道。
    """
    fn = _DISPATCH.get(name)
    if fn is None:
        raise KeyError(name)
    if ctx is not None:
        if not isinstance(ctx, toolspec.ToolContext):
            raise TypeError("ctx 由服务端注入，不是工具参数")
        if name not in toolspec.names(ctx.surface):
            raise KeyError(name)
        if ctx.surface != toolspec.MCP:
            # agent_name 是服务端按 MCP token 身份拼的标签（mcp_server._run 注入），不是请求体的
            # 字段。REST 镜像把请求体整个摊成 kwargs，这里不挡的话任何登录会话都能在请求体里塞
            # 一个 agent_name 自称是别的 token/agent——连带多行注入一条假的 trailer。
            # 静默丢弃而不是 422：这是服务端该管的事，不是调用方的参数错误。
            kwargs.pop("agent_name", None)
    # 写回总开关（Settings.writeback_enabled）。在分发口拦，MCP 与 REST 镜像两条路
    # 一起管住。getattr 缺省 True：直接构造工具调用的库内用法（测试）不带 settings，
    # 不该被这个 web 层开关误伤。
    if name in _WRITEBACK_TOOLS and settings is not None and not getattr(
        settings, "writeback_enabled", True
    ):
        raise refusals.tag(ValueError(WRITEBACK_OFF), "writeback_off")
    for key in _BUDGETED.get(name, ()):
        kwargs.pop(key, None)
        if settings is not None:
            kwargs[key] = getattr(settings, key)
    if name in _NEEDS_CONTEXT:
        kwargs["settings"] = settings
        kwargs["ctx"] = ctx
    result = fn(conn, viewer, **kwargs)
    if name == "search_kb":
        _note_search_gap(viewer, ctx, kwargs, result)
    return result


def _note_search_gap(viewer: Viewer, ctx: Any, kwargs: dict[str, Any], result: Any) -> None:
    """知识缺口：``search_kb`` 成功返回之后记一笔「没搜到」（只进内存缓冲，永不抛、不碰库）。

    MCP、REST 镜像、站内问答、Lark 机器人四个入口共用这一处，渠道按 ``ctx.surface`` 定；去重的键是
    ``ctx.gap_user``（机器人按「谁在问」去重，不按机器人自己的 Viewer），没给就用 ``viewer.user_id``。``ctx`` 为空（库内直接调用）
    和不在 ``gap_log.CHANNELS`` 里的面（预处理 triage）不记。带了 service / zone / evidence / stale_before
    任一个筛选的不算；带 ``exact`` 的也不算（字面检索搜不到不代表库里没有）。记录出了岔子不能让工具调用失败。
    """
    try:
        if ctx is None or ctx.surface not in gap_log.CHANNELS:
            return
        gap_log.observe(
            query=kwargs.get("query"),
            count=result["count"],
            match=result["match"],
            dropped=result["dropped"],
            user=getattr(ctx, "gap_user", None) or viewer.user_id,
            channel=gap_log.CHANNELS[ctx.surface],
            filtered=any(kwargs.get(k) for k in ("service", "zone", "evidence", "stale_before", "exact")),
        )
    except Exception:  # noqa: BLE001
        pass
