"""从文档标题抽取 API 路由与库表。

取舍 2：API 与库表给专用工具，不靠全文搜——这两类内容高度结构化
（路由前缀、HTTP 方法、控制器名、表名、库名），直接查索引列一次命中。

**只从标题抽，不从散文抽。** 标题是文档的结构，正则要么严格匹配要么不抽；
这与「service_edge 只允许四类确定性来源」是同一条纪律：宁可少抽，不可乱抽。
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from canon.parse.markdown_scan import split_sections

# `## POST /balance/ib/list — IBBalanceOrderList 【evidence: 源码核实】`
# 尾部的描述与 evidence 标记一律忽略，只吃 方法 / 路径 / 名字。
_ROUTE_RE = re.compile(
    r"^(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\s+(/\S*)\s*(?:[—–-]+\s*([^\s　【]+))?",
    re.IGNORECASE,
)

# `### \`verification_generate_history\``
_TABLE_RE = re.compile(r"^`([A-Za-z_][A-Za-z0-9_]*)`$")


def _fm(doc_row: sqlite3.Row) -> dict[str, Any]:
    try:
        data = json.loads(doc_row["frontmatter"])
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


# frontmatter 的 route_prefix 有三种形态：
#   1. 字面前缀，如 `balance`、`api/v1/finance` —— 直接拼；
#   2. ASP.NET 路由模板 `[controller]` / `api/[controller]` ——
#      按约定用 controller 名（去掉 Controller 后缀）替换，这是确定性的；
#   3. `(convention)` —— 文档在说「按约定路由」但没给出前缀。
#      **无法重建，就不重建**：full_path 只放相对路径并标 path_complete=0，
#      让 agent 知道这不是完整路径，而不是拿半截路径去当真。
_CONTROLLER_TOKEN = re.compile(r"\[controller\]", re.IGNORECASE)
_LITERAL_PREFIX = re.compile(r"^[A-Za-z0-9_./{}:@~-]+$")


def _controller_stem(controller: str | None) -> str | None:
    """``DepositController`` → ``deposit``。ASP.NET 的 [controller] 约定。"""
    if not controller:
        return None
    stem = controller[: -len("Controller")] if controller.endswith("Controller") else controller
    return stem.lower() or None


def resolve_prefix(prefix: str | None, controller: str | None) -> tuple[str | None, bool]:
    """返回 (可用前缀, 是否确定)。"""
    if not prefix:
        return None, True
    prefix = prefix.strip()
    if _CONTROLLER_TOKEN.search(prefix):
        stem = _controller_stem(controller)
        if not stem:
            return None, False
        return _CONTROLLER_TOKEN.sub(stem, prefix), True
    if _LITERAL_PREFIX.match(prefix):
        return prefix, True
    return None, False


def _join_path(prefix: str | None, path: str) -> str:
    if not prefix:
        return path
    return "/" + prefix.strip("/") + path


def extract_routes(doc_row: sqlite3.Row) -> list[dict[str, Any]]:
    """从接口文档（``kind = api``）的二级标题抽路由。"""
    if doc_row["kind"] != "api":
        return []
    fm = _fm(doc_row)
    raw_prefix = fm.get("route_prefix")
    raw_prefix = raw_prefix if isinstance(raw_prefix, str) else None
    controller = _str(fm.get("controller"))
    prefix, complete = resolve_prefix(raw_prefix, controller)
    out: list[dict[str, Any]] = []
    for sec in split_sections(doc_row["body"]):
        if sec.level != 2 or not sec.heading:
            continue
        m = _ROUTE_RE.match(sec.heading)
        if not m:
            continue
        path = m.group(2)
        # `[controller]` 也可能出现在标题的路径里（如 `## GET /[controller]/all`），
        # 用同一条约定替换，否则 full_path 里会残留模板占位符。
        full_path = _join_path(prefix, path)
        if _CONTROLLER_TOKEN.search(full_path):
            stem = _controller_stem(controller)
            if stem:
                full_path = _CONTROLLER_TOKEN.sub(stem, full_path)
            else:
                complete = False
        out.append(
            {
                "doc": doc_row["id"],
                "method": m.group(1).upper(),
                "path": path,
                "full_path": full_path,
                "route_prefix": raw_prefix,
                "path_complete": int(complete),
                "name": m.group(3),
                "service": _str(fm.get("service")),
                "controller": controller,
                "area": _str(fm.get("area")),
                "heading": sec.heading,
                "line": sec.start_line,
            }
        )
    return out


def extract_tables(doc_row: sqlite3.Row) -> list[dict[str, Any]]:
    """从库表文档（``kind = table``）的三级标题抽表名。"""
    if doc_row["kind"] != "table":
        return []
    fm = _fm(doc_row)
    out: list[dict[str, Any]] = []
    for sec in split_sections(doc_row["body"]):
        if sec.level != 3 or not sec.heading:
            continue
        m = _TABLE_RE.match(sec.heading.strip())
        if not m:
            continue
        out.append(
            {
                "doc": doc_row["id"],
                "table_name": m.group(1),
                "db": _str(fm.get("db")),
                "service": _str(fm.get("service")) or doc_row["basename"].split("-", 1)[0],
                "heading": sec.heading,
                "line": sec.start_line,
            }
        )
    return out


def _str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


_ROUTE_COLS = (
    "doc",
    "method",
    "path",
    "full_path",
    "route_prefix",
    "path_complete",
    "name",
    "service",
    "controller",
    "area",
    "heading",
    "line",
)
_TABLE_COLS = ("doc", "table_name", "db", "service", "heading", "line")


def rebuild_structure(conn: sqlite3.Connection, visibility: str) -> tuple[int, int]:
    """重建该 visibility 下的路由与表清单，返回 (路由数, 表数)。"""
    conn.execute(
        "DELETE FROM api_route WHERE doc IN (SELECT id FROM doc WHERE visibility = ?)",
        (visibility,),
    )
    conn.execute(
        "DELETE FROM db_table WHERE doc IN (SELECT id FROM doc WHERE visibility = ?)",
        (visibility,),
    )
    rows = conn.execute(
        "SELECT id, basename, kind, body, frontmatter FROM doc "
        "WHERE visibility = ? AND kind IN ('api', 'table')",
        (visibility,),
    ).fetchall()
    routes: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    for row in rows:
        routes.extend(extract_routes(row))
        tables.extend(extract_tables(row))
    if routes:
        conn.executemany(
            f"INSERT INTO api_route ({', '.join(_ROUTE_COLS)}) "
            f"VALUES ({', '.join(':' + c for c in _ROUTE_COLS)})",
            routes,
        )
    if tables:
        conn.executemany(
            f"INSERT INTO db_table ({', '.join(_TABLE_COLS)}) "
            f"VALUES ({', '.join(':' + c for c in _TABLE_COLS)})",
            tables,
        )
    return len(routes), len(tables)
