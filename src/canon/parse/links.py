"""wiki 链接的解析与断链判定。

解析不到就是断链，不做模糊匹配——让问题可见，而不是掩盖。
"""

from __future__ import annotations

import sqlite3

from canon.parse.markdown_scan import extract_relative_links, extract_wiki_links


def assign_basenames(conn: sqlite3.Connection, visibility: str) -> None:
    """给每篇文档定下唯一的名字（``doc.basename``，页面地址与工具都用它找文档）。

    平时就是去掉扩展名的文件名。重名时（每个目录一个 README 很常见）目录最浅的那篇用文件名，其余用去掉
    扩展名的完整路径——不然它们只有一篇打得开。每轮索引都重算：一篇删了，另一篇就该拿回短名字。
    """
    groups: dict[str, list[tuple[int, str, str]]] = {}
    for row in conn.execute("SELECT id, path, basename FROM doc WHERE visibility = ?", (visibility,)):
        key = row["path"].rsplit(".", 1)[0]
        groups.setdefault(key.rsplit("/", 1)[-1], []).append((row["id"], key, row["basename"]))
    changes = []
    for stem, docs in groups.items():
        docs.sort(key=lambda d: (d[1].count("/"), d[1]))
        for i, (doc_id, key, current) in enumerate(docs):
            want = stem if i == 0 else key
            if current != want:
                changes.append((want, doc_id))
    conn.executemany("UPDATE doc SET basename = ? WHERE id = ?", changes)


def build_basename_map(conn: sqlite3.Connection, visibility: str) -> dict[str, int]:
    """basename → doc id。

    全库唯一是知识库准入规则；万一重名，取 path 字典序最小者，保证确定性。
    """
    out: dict[str, int] = {}
    for row in conn.execute(
        "SELECT id, basename FROM doc WHERE visibility = ? ORDER BY path", (visibility,)
    ):
        out.setdefault(row["basename"], row["id"])
    return out


def build_asset_map(conn: sqlite3.Connection, visibility: str) -> dict[str, int]:
    """附件的查找表：路径、含扩展名的文件名、不含扩展名的文件名都能命中。

    Obsidian 允许 ``![[REQ-53-v2-1]]`` 这样省略扩展名地嵌入图片，所以三种键都要收。
    """
    out: dict[str, int] = {}
    for row in conn.execute(
        "SELECT id, path, basename FROM asset WHERE visibility = ? ORDER BY path",
        (visibility,),
    ):
        out.setdefault(row["path"], row["id"])
        out.setdefault(row["basename"], row["id"])
        stem = row["basename"].rsplit(".", 1)[0]
        out.setdefault(stem, row["id"])
    return out


def build_path_map(conn: sqlite3.Connection, visibility: str) -> dict[str, int]:
    return {
        row["path"]: row["id"]
        for row in conn.execute(
            "SELECT id, path FROM doc WHERE visibility = ?", (visibility,)
        )
    }


def resolve_target(
    target: str,
    form: str,
    src_id: int,
    by_basename: dict[str, int],
    by_path: dict[str, int],
) -> int | None:
    """每种写法一条规则，都不做模糊匹配。"""
    if form == "anchor":
        return src_id
    if form == "rel":
        return by_path.get(target)
    if form == "path":
        hit = by_path.get(target + ".md")
        if hit is not None:
            return hit
        return by_basename.get(target.rsplit("/", 1)[-1])
    return by_basename.get(target)


def rebuild_links(conn: sqlite3.Connection, visibility: str) -> tuple[int, int]:
    """整表替换该 visibility 下的链接，返回 (总数, 断链数)。

    解析顺序：文档 → 附件 → 断链。指向真实存在的附件不算断链，否则 22 张图的
    嵌入会把库健康清单淹掉。
    """
    conn.execute(
        "DELETE FROM link WHERE src_doc IN (SELECT id FROM doc WHERE visibility = ?)",
        (visibility,),
    )
    by_basename = build_basename_map(conn, visibility)
    by_path = build_path_map(conn, visibility)
    by_asset = build_asset_map(conn, visibility)
    rows: list[tuple] = []
    broken = 0
    for doc in conn.execute(
        "SELECT id, path, body FROM doc WHERE visibility = ?", (visibility,)
    ).fetchall():
        for link in [*extract_wiki_links(doc["body"]), *extract_relative_links(doc["body"], doc["path"])]:
            resolved = resolve_target(
                link.target, link.form, doc["id"], by_basename, by_path
            )
            asset = None
            if resolved is None:
                asset = by_asset.get(link.target) if link.form == "rel" else resolve_asset(link.raw, link.target, by_asset)
                if asset is None and link.form == "rel" and "." not in link.target.rsplit("/", 1)[-1]:
                    continue  # 指向目录：不是断链，也没有哪篇文档可连
                if asset is None:
                    broken += 1
            rows.append(
                (
                    doc["id"],
                    link.target,
                    link.section,
                    link.alias,
                    resolved,
                    asset,
                    link.form,
                    int(link.embed),
                    link.line,
                )
            )
    conn.executemany(
        "INSERT INTO link (src_doc, target_raw, target_section, alias, target_resolved, "
        "target_asset, form, embed, line) VALUES (?,?,?,?,?,?,?,?,?)",
        rows,
    )
    return len(rows), broken


def resolve_asset(raw: str, target: str, by_asset: dict[str, int]) -> int | None:
    """按原文与去掉 .md 的目标各查一次——``x.md`` 的 .md 是被链接解析剥掉的，
    附件的扩展名不能跟着丢。"""
    head = raw.split("|")[0].split("#")[0].strip()
    for key in (head, target):
        if key and key in by_asset:
            return by_asset[key]
    return None


def outgoing(conn: sqlite3.Connection, doc_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM link WHERE src_doc = ? ORDER BY line", (doc_id,)
    ).fetchall()


def backlinks(conn: sqlite3.Connection, doc_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM link WHERE target_resolved = ? AND src_doc <> ? ORDER BY src_doc, line",
        (doc_id, doc_id),
    ).fetchall()
