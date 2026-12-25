"""链接与词频。

每一样都分成两步：算（``extract_links`` / ``count_terms``，纯 CPU，在写事务外面做）和存
（``store_links`` / ``store_terms``，在写事务里做）。几千篇的库算一遍要好几秒，占着写锁算的话，
这段时间登录、MCP 调用都会等到超时。
"""

from __future__ import annotations

import collections
import functools
import json
import sqlite3
from collections.abc import Collection, Iterable, Mapping

from canon.parse.links import build_asset_map, build_basename_map, build_path_map, resolve_asset, resolve_target
from canon.parse.markdown_scan import WikiLink, extract_relative_links, extract_wiki_links
from canon.parse.terms import is_noise

#: 每个目录留多少词。90 个目录 × 200 ≈ 1.8 万行，聚合是毫秒级的事。
TOP_N = 200

_LINK_COLS = "target_raw, target_section, alias, target_resolved, target_asset, form, embed, line"


# ── 链接 ─────────────────────────────────────────────────────────


def extract_links(path: str, body: str) -> list[WikiLink]:
    """一篇正文里的全部链接，还没解析目标。"""
    return [*extract_wiki_links(body), *extract_relative_links(body, path)]


def store_links(
    conn: sqlite3.Connection, visibility: str, found: Mapping[str, list[WikiLink]]
) -> tuple[int, int]:
    """给 ``found``（路径 → 这篇的链接）解析目标、写进 link 表，返回**全库**的 (总数, 断链数)。

    只看 ``found`` 里的文档，算出来和库里一样的不写。解析顺序：文档 → 附件 → 断链。指向真实存在的附件
    不算断链，否则图片的嵌入会把库健康清单淹掉。
    """
    by_basename = build_basename_map(conn, visibility)
    by_path = build_path_map(conn, visibility)
    by_asset = build_asset_map(conn, visibility)
    for path, links in found.items():
        doc_id = by_path[path]
        rows = []
        for link in links:
            resolved = resolve_target(link.target, link.form, doc_id, by_basename, by_path)
            asset = None
            if resolved is None:
                asset = by_asset.get(link.target) if link.form == "rel" else resolve_asset(link.raw, link.target, by_asset)
                if asset is None and link.form == "rel" and "." not in link.target.rsplit("/", 1)[-1]:
                    continue  # 指向目录：不是断链，也没有哪篇文档可连
            rows.append(
                (link.target, link.section, link.alias, resolved, asset, link.form, int(link.embed), link.line)
            )
        stored = conn.execute(f"SELECT {_LINK_COLS} FROM link WHERE src_doc = ? ORDER BY id", (doc_id,))
        if [tuple(r) for r in stored] == rows:
            continue
        conn.execute("DELETE FROM link WHERE src_doc = ?", (doc_id,))
        conn.executemany(
            f"INSERT INTO link (src_doc, {_LINK_COLS}) VALUES (?,?,?,?,?,?,?,?,?)", [(doc_id, *row) for row in rows]
        )
    total, broken = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE l.target_resolved IS NULL AND l.target_asset IS NULL) "
        "FROM link l JOIN doc d ON d.id = l.src_doc WHERE d.visibility = ?",
        (visibility,),
    ).fetchone()
    return total, broken


# ── 目录级词频，供首页词云用 ─────────────────────────────────────


def count_terms(docs: Iterable[tuple[str, str, str]], top_n: int = TOP_N) -> list[tuple]:
    """``docs`` 每项是（目录, 分区, 分好词的正文）；返回每个目录最常见的词：（目录, 分区, 词, 次数, 出现在几篇里）。

    同一个词的不同大小写写法（``CRM``/``crm``/``Crm``）归并成一行——否则词云会把同一个词画成好几个
    大小不一的词块。计数键用 ``term.lower()``（对中文是恒等操作）；展示用的 ``term`` 取该目录内出现次数
    最多的原始书写形式，不能一律转小写，那样 ``USD``/``JPY`` 这类本该一眼认出的词会变得难读。
    """
    noise = functools.cache(is_noise)
    zones: dict[str, str] = {}
    total: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    doc_freq: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    spellings: dict[tuple[str, str], collections.Counter[str]] = collections.defaultdict(collections.Counter)
    for directory, zone, body in docs:
        zones.setdefault(directory, zone)
        seen = set()
        for term, n in collections.Counter(body.split()).items():
            if noise(term):
                continue
            key = term.lower()
            seen.add(key)
            total[directory][key] += n
            spellings[directory, key][term] += n
        doc_freq[directory].update(seen)
    return [
        (directory, zones[directory], spellings[directory, key].most_common(1)[0][0], n, doc_freq[directory][key])
        for directory, counter in total.items()
        for key, n in counter.most_common(top_n)
    ]


def store_terms(
    conn: sqlite3.Connection, visibility: str, rows: Iterable[tuple], *, dirs: Collection[str] | None
) -> None:
    """换掉 ``dirs`` 这几个目录的词频（None = 整张表）。目录里一篇文档都不剩时，旧行照样清掉。"""
    if dirs is None:
        conn.execute("DELETE FROM dir_term WHERE visibility = ?", (visibility,))
    else:
        conn.execute(
            "DELETE FROM dir_term WHERE visibility = ? AND dir IN (SELECT value FROM json_each(?))",
            (visibility, json.dumps(sorted(dirs))),
        )
    conn.executemany(
        "INSERT INTO dir_term (dir, visibility, zone, term, n, docs) VALUES (?1, ?6, ?2, ?3, ?4, ?5)",
        [(*row, visibility) for row in rows],
    )
