"""服务节点与服务→文档边。

只允许四类确定性来源，每条边如实记录 derivation，便于溯源。
绝不从正文抽取实体。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from canon.core.layout import Layout, layout_of

def rebuild_services(conn: sqlite3.Connection) -> tuple[int, int]:
    """重建 service 与 service_edge，返回 (服务数, 边数)。

    服务名来自两处：服务档案（``kind = service``，文件名就是服务名）与各文档 frontmatter 的
    ``service``。

    整表重建：总量小，边集始终与 doc 表一致，不会留下指向已删文档的悬挂边。
    """
    # ORDER BY id：下面 dossiers 同名时后来者胜，即 id 最大的那篇——写明，不靠全表扫描碰巧的顺序。
    docs = conn.execute(
        "SELECT id, path, basename, kind, service, frontmatter FROM doc "
        "WHERE visibility = 'public' ORDER BY id"
    ).fetchall()
    layout = layout_of(conn)
    by_basename: dict[str, int] = {}
    for d in sorted(docs, key=lambda d: d["path"]):
        by_basename.setdefault(d["basename"], d["id"])

    dossiers = {d["basename"]: d for d in docs if d["kind"] == "service"}
    names: set[str] = set(dossiers)
    names |= {d["service"] for d in docs if d["service"]}

    conn.execute("DELETE FROM service_edge")
    conn.execute("DELETE FROM service")
    for name in sorted(names):
        dossier = dossiers.get(name)
        domain = None
        if dossier is not None:
            domain = json.loads(dossier["frontmatter"]).get("domain")
        conn.execute(
            "INSERT INTO service (name, profile_doc, domain, external) VALUES (?,?,?,?)",
            (
                name,
                dossier["id"] if dossier else None,
                domain if isinstance(domain, str) else None,
                0 if dossier else 1,
            ),
        )

    edges: set[tuple[str, int, str]] = set()
    for doc in docs:
        if doc["service"] in names:
            edges.add((doc["service"], doc["id"], "frontmatter"))
        for name in _dir_services(layout, doc["path"], names):
            edges.add((name, doc["id"], "directory"))
        if doc["kind"] == "table":
            prefix = doc["basename"].split("-", 1)[0]
            if prefix in names:
                edges.add((prefix, doc["id"], "filename_prefix"))

    for name, dossier in dossiers.items():
        for src in _profile_sources(dossier["frontmatter"]):
            target = by_basename.get(src)
            if target is not None:
                edges.add((name, target, "profile_sources"))

    conn.executemany(
        "INSERT OR IGNORE INTO service_edge (service, doc, derivation) VALUES (?,?,?)",
        sorted(edges),
    )
    return len(names), len(edges)


def _dir_services(layout: Layout, path: str, names: set[str]) -> list[str]:
    """``by_service`` 分区的下一级目录名，若是已知服务名就成边。"""
    parts = path.split("/")
    out: list[str] = []
    for section in layout.sections:
        if not section.by_service:
            continue
        anchor = section.path.split("/")
        n = len(anchor)
        if len(parts) > n and parts[:n] == anchor and parts[n] in names:
            out.append(parts[n])
    return out


def _profile_sources(frontmatter_json: str) -> list[str]:
    """服务档案 frontmatter 里登记的文档名，去掉 .md 后缀。

    ``sources`` 直接写成列表，或者写成 ``{done: […], pending: […]}``——后者只认 ``done``。
    """
    try:
        data = json.loads(frontmatter_json)
    except ValueError:
        return []
    sources = data.get("sources") if isinstance(data, dict) else None
    done = sources.get("done") if isinstance(sources, dict) else sources
    if not isinstance(done, list):
        return []
    out = []
    for item in done:
        if not isinstance(item, str):
            continue
        name = item.strip()
        out.append(name[:-3] if name.endswith(".md") else name)
    return out


def service_names(conn: sqlite3.Connection) -> list[str]:
    return [r["name"] for r in conn.execute("SELECT name FROM service ORDER BY name")]


def docs_for_service(conn: sqlite3.Connection, name: str) -> list[sqlite3.Row]:
    """该服务名下的全部文档，按分区再按路径排序。目录墙由调用方逐条 ``viewer.can_see_dir`` 过。"""
    return conn.execute(
        "SELECT DISTINCT d.id, d.path, d.basename, d.title, d.zone, d.dir "
        "FROM service_edge e JOIN doc d ON d.id = e.doc "
        "WHERE e.service = ? AND d.visibility = 'public' "
        "ORDER BY d.zone, d.path",
        (name,),
    ).fetchall()


def public_service_sql(name: str) -> str:
    """SQL 条件：服务名 ``name``（一个列名，如 ``se.service``）由现有文档撑着——有同名的服务档案，
    或有文档的 ``service`` 写着它。"""
    return (
        "EXISTS (SELECT 1 FROM doc pub WHERE pub.visibility = 'public' AND ("
        f"pub.service = {name} OR (pub.basename = {name} AND pub.kind = 'service')))"
    )


def public_services(conn: sqlite3.Connection, name: str | None = None) -> list[dict[str, Any]]:
    """全部服务，按名字排序；给了 ``name`` 就只看那一个。对外的出口只从这里读 service 表。

    档案取同名服务档案里 id 最大的一篇（与 ``rebuild_services`` 同名时后来者胜一致），domain 读它的
    frontmatter；没有档案的是外部服务。
    """
    sql = (
        "SELECT s.name, p.id AS profile_doc, p.basename AS profile, p.frontmatter AS profile_fm "
        "FROM service s LEFT JOIN doc p ON p.id = ("
        "  SELECT max(d.id) FROM doc d WHERE d.visibility = 'public' "
        "  AND d.kind = 'service' AND d.basename = s.name) "
        f"WHERE {public_service_sql('s.name')}"
    )
    params: list[Any] = []
    if name is not None:
        sql += " AND s.name = ?"
        params.append(name)
    out = []
    for r in conn.execute(sql + " ORDER BY s.name", params).fetchall():
        domain = None
        if r["profile_fm"] is not None:
            domain = json.loads(r["profile_fm"]).get("domain")
        out.append(
            {
                "name": r["name"],
                "domain": domain if isinstance(domain, str) else None,
                "external": r["profile_doc"] is None,
                "profile_doc": r["profile_doc"],
                "profile": r["profile"],
            }
        )
    return out
