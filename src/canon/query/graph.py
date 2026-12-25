"""关系图：两层语义、三个视图。

两层语义 = 零推断的链接层（wiki 链接，逐条可溯源）+ 确定性的服务层
（四类 derivation，绝不从正文抽实体）。

**贯穿三个视图的不变量：先按可见 zone 筛节点，再在剩余节点上算边；任何一端
不在节点集里的边直接丢弃，不留灰色占位。** 占位会泄露不可见节点的存在性，
那等于在硬墙上开一个信息侧信道。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from typing import Any

from canon.identity.access import Viewer
from canon.query.docs import scope_clause
from canon.query.services import public_services, visible_edge_sql

#: 一张图最多画多少篇文档；再多浏览器画不动，也看不出东西
MAX_DOCS = 800


@dataclass(frozen=True, slots=True)
class Node:
    id: str
    label: str
    kind: str  # doc | service
    zone: str | None = None
    href: str | None = None
    focus: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "data": {
                "id": self.id,
                "label": self.label,
                "kind": self.kind,
                "zone": self.zone,
                "href": self.href,
                "focus": self.focus,
            }
        }


@dataclass(frozen=True, slots=True)
class Edge:
    source: str
    target: str
    kind: str  # link | service
    derivation: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "data": {
                "id": f"{self.source}->{self.target}:{self.kind}:{self.derivation or ''}",
                "source": self.source,
                "target": self.target,
                "kind": self.kind,
                "derivation": self.derivation,
            }
        }


@dataclass(frozen=True, slots=True)
class Graph:
    nodes: list[Node] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    truncated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "elements": {
                "nodes": [n.as_dict() for n in self.nodes],
                "edges": [e.as_dict() for e in self.edges],
            },
            "counts": {"nodes": len(self.nodes), "edges": len(self.edges)},
            "truncated": self.truncated,
        }


def doc_node_id(doc_id: int) -> str:
    return f"doc:{doc_id}"


def service_node_id(name: str) -> str:
    return f"svc:{name}"


def _visible_docs(
    conn: sqlite3.Connection, viewer: Viewer, ids: Iterable[int] | None = None
) -> dict[int, sqlite3.Row]:
    """可见文档表。这是节点集的唯一来源，边一律事后按它过滤。"""
    scope = scope_clause(conn, viewer, alias="doc")
    if scope is None:
        return {}
    clause, params = scope
    params = list(params)
    if ids is not None:
        ids = list(ids)
        if not ids:
            return {}
        clause += " AND doc.id IN (" + ", ".join("?" * len(ids)) + ")"
        params.extend(ids)
    return {
        r["id"]: r
        for r in conn.execute(
            f"SELECT doc.id, doc.basename, doc.title, doc.zone FROM doc WHERE {clause}",
            params,
        )
    }


def _node_for(row: sqlite3.Row, focus: bool = False) -> Node:
    return Node(
        id=doc_node_id(row["id"]),
        label=row["title"] or row["basename"],
        kind="doc",
        zone=row["zone"],
        href=f"/doc/{row['basename']}",
        focus=focus,
    )


def _link_edges(
    conn: sqlite3.Connection, ids: Iterable[int], allowed: set[int]
) -> list[Edge]:
    """节点集内部的链接边。跨到集合外的一律丢弃。"""
    ids = list(ids)
    if not ids:
        return []
    marks = ", ".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT DISTINCT src_doc, target_resolved FROM link "
        f"WHERE target_resolved IS NOT NULL AND src_doc <> target_resolved "
        f"AND (src_doc IN ({marks}) OR target_resolved IN ({marks}))",
        [*ids, *ids],
    ).fetchall()
    out = []
    for r in rows:
        if r["src_doc"] in allowed and r["target_resolved"] in allowed:
            out.append(Edge(doc_node_id(r["src_doc"]), doc_node_id(r["target_resolved"]), "link"))
    return out


def _neighbours(conn: sqlite3.Connection, ids: Iterable[int]) -> set[int]:
    ids = list(ids)
    if not ids:
        return set()
    marks = ", ".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT src_doc AS a, target_resolved AS b FROM link "
        f"WHERE target_resolved IS NOT NULL "
        f"AND (src_doc IN ({marks}) OR target_resolved IN ({marks}))",
        [*ids, *ids],
    ).fetchall()
    out: set[int] = set()
    for r in rows:
        out.add(r["a"])
        out.add(r["b"])
    return out


def _best_connected(conn: sqlite3.Connection, ids: Collection[int], limit: int) -> list[int]:
    """``ids`` 里链接（出链加反链）最多的 ``limit`` 篇。"""
    degrees = {
        r["id"]: r["n"]
        for r in conn.execute(
            "SELECT id, ("
            "  SELECT count(*) FROM link WHERE src_doc = doc.id AND target_resolved IS NOT NULL"
            ") + ("
            "  SELECT count(*) FROM link WHERE target_resolved = doc.id"
            ") AS n FROM doc"
        )
    }
    return sorted(ids, key=lambda i: (-degrees.get(i, 0), i))[:limit]


def local_graph(
    conn: sqlite3.Connection, doc_id: int, *, viewer: Viewer, depth: int = 2, limit: int = MAX_DOCS
) -> Graph:
    """以某篇为中心的 N 跳邻域。出链与反链都走。

    超过 ``limit`` 篇就截断并标 truncated，先留近的，同样近的留链接多的：有一篇链到全库的目录页时，
    两跳就能走遍整个库。
    """
    centre = _visible_docs(conn, viewer, [doc_id])
    if doc_id not in centre:
        return Graph()
    frontier = {doc_id}
    reached = {doc_id}
    truncated = False
    for _ in range(max(0, depth)):
        candidates = _neighbours(conn, frontier) - reached
        # 每一跳都先过可见性再扩散：不可见的节点不参与后续扩散，
        # 否则会出现「经由一个看不见的节点连起来的两篇」这种泄露。
        visible = set(_visible_docs(conn, viewer, candidates))
        if not visible:
            break
        room = limit - len(reached)
        if len(visible) > room:
            reached.update(_best_connected(conn, visible, room))
            truncated = True
            break
        reached |= visible
        frontier = visible
    rows = _visible_docs(conn, viewer, reached)
    nodes = [_node_for(r, focus=(i == doc_id)) for i, r in sorted(rows.items())]
    edges = _link_edges(conn, rows, set(rows))
    hub_nodes, hub_edges = _service_hubs(conn, rows, viewer=viewer, shared_only=True)
    return Graph(nodes=nodes + hub_nodes, edges=edges + hub_edges, truncated=truncated)


def service_graph(conn: sqlite3.Connection, service: str, *, viewer: Viewer) -> Graph:
    """服务视角：选定服务，展开其归属文档，按 zone 分布。"""
    if not public_services(conn, service, viewer=viewer):
        return Graph()
    edge, params = visible_edge_sql(conn, viewer, "se")
    members = conn.execute(
        f"SELECT se.doc, se.derivation FROM service_edge se WHERE se.service = ? AND {edge}",
        [service, *params],
    ).fetchall()
    docs = _visible_docs(conn, viewer, [m["doc"] for m in members])
    if not docs:
        return Graph()
    hub = Node(
        id=service_node_id(service),
        label=service,
        kind="service",
        href=f"/service/{service}",
        focus=True,
    )
    nodes = [hub] + [_node_for(r) for _, r in sorted(docs.items())]
    edges = [
        Edge(hub.id, doc_node_id(m["doc"]), "service", m["derivation"])
        for m in members
        if m["doc"] in docs
    ]
    edges += _link_edges(conn, docs, set(docs))
    return Graph(nodes=nodes, edges=edges)


def _service_hubs(
    conn: sqlite3.Connection, docs: dict[int, sqlite3.Row], *, viewer: Viewer, shared_only: bool = False
) -> tuple[list[Node], list[Edge]]:
    """把「同一服务」画成星形，而不是两两相连。

    同服务两两连边是 O(n²)——一个 200 篇的服务就是
    两万条边，图既画不动也看不出东西。改成每个服务一个枢纽节点、文档连到枢纽，
    边数降到 O(n)，而且一眼能看出哪些文档归同一个服务。

    只列出**有可见文档**的服务：一个服务全是你看不见的文档，它对你就不存在。``shared_only`` 再去掉只有
    一篇的：局部图看的是这几篇之间有什么关系，一个枢纽只挂一篇连不起谁。
    """
    if not docs:
        return [], []
    marks = ", ".join("?" * len(docs))
    # 枢纽节点上写的就是服务名：文档和边都看得见，名字才看得见
    edge, params = visible_edge_sql(conn, viewer, "se")
    rows = conn.execute(
        f"SELECT se.service, se.doc, se.derivation FROM service_edge se WHERE se.doc IN ({marks}) AND {edge}",
        [*docs, *params],
    ).fetchall()
    members: dict[str, set[int]] = {}
    for r in rows:
        members.setdefault(r["service"], set()).add(r["doc"])
    services = sorted(name for name, ids in members.items() if len(ids) > 1 or not shared_only)
    nodes = [
        Node(
            id=service_node_id(name),
            label=name,
            kind="service",
            href=f"/service/{name}",
        )
        for name in services
    ]
    edges = [
        Edge(service_node_id(r["service"]), doc_node_id(r["doc"]), "service", r["derivation"])
        for r in rows
        if len(members[r["service"]]) > 1 or not shared_only
    ]
    return nodes, edges


def global_graph(
    conn: sqlite3.Connection,
    *,
    viewer: Viewer,
    limit: int = MAX_DOCS,
    service_hubs: bool = False,
) -> Graph:
    """全局图，按角色过滤。

    超过 limit 时按度数保留最连通的一批并标 truncated——宁可截断也不端一张
    画不动的图给浏览器。

    ``service_hubs`` 额外画出服务枢纽。很多文档一条链接都没有，
    只看链接的话它们就是一圈孤点；按服务归属连起来才看得出结构。
    """
    docs = _visible_docs(conn, viewer)
    if not docs:
        return Graph()
    truncated = False
    if len(docs) > limit:
        docs = {i: docs[i] for i in _best_connected(conn, docs, limit)}
        truncated = True
    nodes = [_node_for(r) for _, r in sorted(docs.items())]
    edges = _link_edges(conn, docs, set(docs))
    if service_hubs:
        hub_nodes, hub_edges = _service_hubs(conn, docs, viewer=viewer)
        nodes += hub_nodes
        edges += hub_edges
    return Graph(nodes=nodes, edges=edges, truncated=truncated)


def related(
    conn: sqlite3.Connection, doc_id: int, *, viewer: Viewer, depth: int = 1
) -> dict[str, list[dict[str, Any]]]:
    """出链 / 反链 / 服务同侪。``list_related`` 工具 直接用它。"""
    docs = _visible_docs(conn, viewer, [doc_id])
    if doc_id not in docs:
        return {"outgoing": [], "backlinks": [], "siblings": []}

    def _rows(ids: Iterable[int]) -> list[dict[str, Any]]:
        visible = _visible_docs(conn, viewer, ids)
        return [
            {
                "doc_id": r["id"],
                "basename": r["basename"],
                "title": r["title"],
                "zone": r["zone"],
            }
            for _, r in sorted(visible.items())
        ]

    out_ids = [
        r["target_resolved"]
        for r in conn.execute(
            "SELECT DISTINCT target_resolved FROM link "
            "WHERE src_doc = ? AND target_resolved IS NOT NULL AND target_resolved <> ?",
            (doc_id, doc_id),
        )
    ]
    back_ids = [
        r["src_doc"]
        for r in conn.execute(
            "SELECT DISTINCT src_doc FROM link WHERE target_resolved = ? AND src_doc <> ?",
            (doc_id, doc_id),
        )
    ]
    own, own_params = visible_edge_sql(conn, viewer, "own")
    edge, edge_params = visible_edge_sql(conn, viewer, "se")
    sib_ids = [
        r["doc"]
        for r in conn.execute(
            # 两头的边都得看得见，这篇自己连到服务的那条也算
            "SELECT DISTINCT se.doc FROM service_edge se WHERE se.service IN "
            f"(SELECT own.service FROM service_edge own WHERE own.doc = ? AND {own}) AND se.doc <> ? "
            f"AND {edge}",
            (doc_id, *own_params, doc_id, *edge_params),
        )
    ]
    return {
        "outgoing": _rows(out_ids),
        "backlinks": _rows(back_ids),
        "siblings": _rows(sib_ids),
    }
