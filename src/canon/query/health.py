"""库健康四份清单：断链、缺 frontmatter、基线超期、零反链。

这三份是索引器的天然副产品。本应用只负责暴露，修复走知识库自身流程。
"""

from __future__ import annotations

import datetime
import json
import sqlite3
from dataclasses import dataclass

from canon.core.db import META_SKIPPED, get_meta
from canon.core.layout import Layout, is_guide, layout_of
from canon.core.provenance import STALE_DAYS
from canon.core.scopes import dir_for_path
from canon.identity.access import Viewer
from canon.query.docs import scope_clause


@dataclass(frozen=True, slots=True)
class BrokenLinkRow:
    src_path: str
    src_title: str
    target_raw: str
    form: str
    line: int


@dataclass(frozen=True, slots=True)
class MissingFrontmatterRow:
    path: str
    zone: str
    reason: str
    #: 索引里有没有它：没收进来的没有页面，界面上不能给链接
    indexed: bool


@dataclass(frozen=True, slots=True)
class OrphanDocRow:
    path: str
    zone: str
    title: str
    outgoing: int


@dataclass(frozen=True, slots=True)
class StaleDocRow:
    path: str
    zone: str
    title: str
    updated: str | None
    days_stale: int | None


def _scope(conn: sqlite3.Connection, viewer: Viewer | None) -> tuple[str, list[object]] | None:
    """可见范围过滤。``viewer=None`` 表示不限（CLI 用），语义与 admin 一致。

    这里不自己拼条件，直接借 ``docs.scope_clause``——全库只有那一处过滤实现。
    """
    if viewer is None:
        return "d.visibility = 'public'", []
    return scope_clause(conn, viewer)


def _is_ignored_target(layout: Layout, raw: str) -> bool:
    """指向规范 ``ignore`` 里的路径：它本来就不在库里，不算断链。"""
    target = raw.split("|")[0].split("#")[0].strip().replace("\\", "/")
    return layout.is_ignored(target) or layout.is_ignored(f"{target}.md")


def broken_links(
    conn: sqlite3.Connection,
    viewer: Viewer | None = None,
    *,
    doc_id: int | None = None,
) -> list[BrokenLinkRow]:
    """既没解析到文档、也没解析到附件的链接。给了 ``doc_id`` 就只看这一篇里的。"""
    scope = _scope(conn, viewer)
    if scope is None:
        return []
    clause, params = scope
    if doc_id is not None:
        clause, params = f"{clause} AND l.src_doc = ?", [*params, doc_id]
    rows = conn.execute(
        "SELECT d.path, d.title, l.target_raw, l.form, l.line "
        "FROM link l JOIN doc d ON d.id = l.src_doc "
        "WHERE l.target_resolved IS NULL AND l.target_asset IS NULL "
        f"AND {clause} "
        "ORDER BY d.path, l.line",
        params,
    ).fetchall()
    layout = layout_of(conn)
    return [
        BrokenLinkRow(r["path"], r["title"], r["target_raw"], r["form"], r["line"])
        for r in rows
        if not _is_ignored_target(layout, r["target_raw"])
    ]


def missing_frontmatter(
    conn: sqlite3.Connection,
    viewer: Viewer | None = None,
) -> list[MissingFrontmatterRow]:
    """frontmatter 解析不了的，加上规范要求了必填字段却整个没写的。规范没要求，没写就不算毛病。

    没能收进索引的文件也列在这里（索引器记下的，见 ``META_SKIPPED``）：它们在站上别处都看不到。
    """
    scope = _scope(conn, viewer)
    if scope is None:
        return []
    clause, params = scope
    layout = layout_of(conn)
    rows = [
        r
        for r in conn.execute(
            "SELECT d.path, d.zone, d.fm_present, d.fm_error FROM doc d "
            f"WHERE (d.fm_present = 0 OR d.fm_error IS NOT NULL) AND {clause} "
            "ORDER BY d.path",
            params,
        ).fetchall()
        if not is_guide(r["path"]) and (r["fm_error"] or layout.required_for(r["path"]))
    ]
    skipped = dict(json.loads(get_meta(conn, META_SKIPPED) or "[]"))

    def indexed(path: str) -> bool:
        # 暂时读不了的那篇还留着上一版，页面照样打得开
        return conn.execute("SELECT 1 FROM doc WHERE path = ? AND visibility = 'public'", (path,)).fetchone() is not None

    return [
        MissingFrontmatterRow(path, layout.zone_for(path), reason, indexed(path))
        for path, reason in skipped.items()
        if viewer is None or viewer.can_see_dir(dir_for_path(path))
    ] + [
        MissingFrontmatterRow(
            r["path"],
            r["zone"],
            "缺失" if not r["fm_present"] else f"YAML 解析失败: {r['fm_error']}",
            True,
        )
        for r in rows
        if r["path"] not in skipped
    ]


def stale_docs(
    conn: sqlite3.Connection,
    days: int = STALE_DAYS,
    today: datetime.date | None = None,
    viewer: Viewer | None = None,
) -> list[StaleDocRow]:
    """``updated`` 超过 days 天的文档；规范要求写 ``updated`` 的分区，没写也算。"""
    scope = _scope(conn, viewer)
    if scope is None:
        return []
    today = today or datetime.date.today()
    cutoff = (today - datetime.timedelta(days=days)).isoformat()
    clause, params = scope
    rows = [
        r
        for r in conn.execute(
            "SELECT d.path, d.zone, d.title, d.updated FROM doc d "
            f"WHERE (d.undated OR d.updated < ?) AND {clause} "
            "ORDER BY d.path",
            [cutoff, *params],
        ).fetchall()
        if not is_guide(r["path"])
    ]
    out: list[StaleDocRow] = []
    for r in rows:
        days_stale = None
        if r["updated"]:
            days_stale = (today - datetime.date.fromisoformat(r["updated"])).days
        out.append(StaleDocRow(r["path"], r["zone"], r["title"], r["updated"], days_stale))
    out.sort(key=lambda x: (x.days_stale is not None, x.days_stale or 0), reverse=True)
    return out


def orphan_docs(
    conn: sqlite3.Connection,
    viewer: Viewer | None = None,
) -> list[OrphanDocRow]:
    """**没有任何入链**的文档（零反链）。

    豁免目录入口（``README`` / ``index``）与根级文档：它们本来就是被人从外面打开的页面，不靠站内链接进来。
    """
    scope = _scope(conn, viewer)
    if scope is None:
        return []
    clause, params = scope
    rows = conn.execute(
        "SELECT d.path, d.zone, d.title, "
        "  (SELECT count(*) FROM link l WHERE l.src_doc = d.id "
        "     AND l.target_resolved IS NOT NULL) AS outgoing "
        f"FROM doc d WHERE {clause} AND NOT EXISTS ("
        "  SELECT 1 FROM link l2 WHERE l2.target_resolved = d.id AND l2.src_doc <> d.id"
        ") ORDER BY d.path",
        params,
    ).fetchall()
    out: list[OrphanDocRow] = []
    for r in rows:
        if is_guide(r["path"]):
            continue
        out.append(OrphanDocRow(r["path"], r["zone"], r["title"], r["outgoing"]))
    return out
