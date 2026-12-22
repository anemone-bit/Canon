"""frontmatter 的 ``tags`` 拆平进 doc_tag。

留在 frontmatter 的 JSON 里就只能全表扫着解析，标签分布与按标签检索都做不动。
拆平之后能 JOIN doc，可见范围仍旧由 ``query.docs.scope_clause`` 一处收口。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any


def tags_of(data: dict[str, Any]) -> list[str]:
    """从 frontmatter 取标签。标量与数组都收，去空白、去前导 ``#``、去重保序。

    层级标签（``ops/runbook``）原样保留；也有人写成裸标量。
    """
    raw = data.get("tags")
    if raw is None:
        return []
    items = raw if isinstance(raw, list) else [raw]
    out: list[str] = []
    for item in items:
        tag = str(item).strip().lstrip("#").strip()
        if tag and tag not in out:
            out.append(tag)
    return out


def rebuild_tags(conn: sqlite3.Connection, visibility: str) -> int:
    """重建该 visibility 下的 doc_tag，返回写入行数。

    只清这个 visibility 下那批文档的行，别的行不碰。
    """
    conn.execute(
        "DELETE FROM doc_tag WHERE doc IN (SELECT id FROM doc WHERE visibility = ?)",
        (visibility,),
    )
    rows = conn.execute(
        "SELECT id, frontmatter FROM doc WHERE visibility = ?", (visibility,)
    ).fetchall()
    pairs = [(r["id"], tag) for r in rows for tag in tags_of(_load(r["frontmatter"]))]
    conn.executemany("INSERT OR IGNORE INTO doc_tag (doc, tag) VALUES (?, ?)", pairs)
    return len(pairs)


def _load(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
