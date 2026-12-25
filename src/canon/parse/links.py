"""wiki 链接的解析与断链判定。

解析不到就是断链，不做模糊匹配——让问题可见，而不是掩盖。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection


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


def twins_of(conn: sqlite3.Connection, path: str) -> frozenset[str]:
    """文件名相同的另外几篇（各目录的 README），去掉 .md 的路径。"""
    name = path.rsplit("/", 1)[-1]
    rows = conn.execute("SELECT path FROM doc WHERE visibility = 'public' AND path LIKE ?", (f"%{name}",))
    return frozenset(
        r["path"].removesuffix(".md") for r in rows if r["path"] != path and r["path"].rsplit("/", 1)[-1] == name
    )


def loses_short_name(basename: str, new_path: str, twins: Collection[str]) -> bool:
    """文件名没变、只是搬到 ``new_path``，裸名 ``[[basename]]`` 会不会因此改指另一篇重名的。

    与 ``assign_basenames`` 同一个排法：搬走之后 ``twins`` 里有更浅的，短名字就归它了。
    """
    key = new_path.removesuffix(".md")
    return "/" not in basename and any((t.count("/"), t) < (key.count("/"), key) for t in twins)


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

    Obsidian 允许 ``![[REQ-53-v2-1]]`` 这样省略扩展名地嵌入图片，所以三种键都要收。先收完全部路径，再收
    文件名：根目录的 ``image.png`` 路径与文件名是同一个键，混着收会被别的目录的同名图占走。
    先后顺序与 ``query.docs.find_asset`` 一致。
    """
    rows = conn.execute(
        "SELECT id, path, basename FROM asset WHERE visibility = ? ORDER BY path",
        (visibility,),
    ).fetchall()
    out: dict[str, int] = {row["path"]: row["id"] for row in rows}
    for row in rows:
        out.setdefault(row["basename"], row["id"])
    for row in rows:
        out.setdefault(row["basename"].rsplit(".", 1)[0], row["id"])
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
