"""目录级词频，供首页词云用。

语料是 ``doc_fts.body``——索引器落全文索引时已经用 jieba 切过一遍并用空格连接了
（``indexing/indexer.py`` 的 ``_fts_row``），所以这里**一次分词都不用做**。因此本遍必须
排在全文索引落库之后。
"""

from __future__ import annotations

import collections
import sqlite3
from collections.abc import Collection
from functools import lru_cache
from pathlib import Path

_STOPWORDS_FILE = Path(__file__).with_name("stopwords.txt")

#: 每个目录留多少词。90 个目录 × 200 ≈ 1.8 万行，聚合是毫秒级的事。
TOP_N = 200

#: 按目录重算时最多点多少个目录；再多就整张重算。
_MAX_DIR_PARAMS = 500


@lru_cache(maxsize=1)
def load_stopwords() -> frozenset[str]:
    text = _STOPWORDS_FILE.read_text(encoding="utf-8")
    return frozenset(line.strip() for line in text.splitlines() if line.strip())


def is_noise(term: str) -> bool:
    """不该进词云的 token。

    四类：停用词（大小写不敏感，源文本里 CRM/crm 这类同词异形很常见）、单字
    （中文单字几乎不携带主题，英文单字更不）、纯数字、纯符号。

    纯符号这一类不是词表能穷举的：tokenizer 的保留字符集里有 ``- # . +``，
    Markdown 的 ``---`` / ``##`` / ``###`` 这类标题、分隔线标记因此会原样穿过
    分词，变成形似「词」的 token。它们不携带任何主题信息，用「整个 token 里
    有没有一个字母/数字/汉字」一刀切掉，不必在停用词表里穷举每一种符号组合。
    """
    stopwords = load_stopwords()
    if term in stopwords or term.lower() in stopwords:
        return True
    if len(term) < 2:
        return True
    if term.isdigit():
        return True
    return not any(ch.isalnum() for ch in term)


def rebuild_terms(
    conn: sqlite3.Connection,
    visibility: str,
    top_n: int = TOP_N,
    *,
    dirs: Collection[str] | None = None,
) -> int:
    """重建该 visibility 下的 dir_term，返回写入行数。

    ``dirs`` 给了就只重算这几个目录（增量索引用）：一个目录的词频只取决于它自己的文档，
    别的目录不必陪着重算——一千篇全算一遍要 1.5 秒，而且是占着写锁算的。目录里
    已经一篇文档都不剩时，它的旧行照样清掉。不给就是全量。

    同一个词的不同大小写写法（``CRM``/``crm``/``Crm``）按 casefold 归并成
    一行——否则词云会把同一个词画成好几个大小不一的词块。计数键用
    ``term.lower()``（对中文是恒等操作，不受影响）；展示用的 ``term`` 取该
    目录内出现次数最多的原始书写形式，不能一律转小写，那样 ``USD``/``JPY``
    这类本该一眼认出的词会变得难读。``docs``（文档频次）也按归并后的键算：
    一篇文档里同时出现 ``CRM`` 和 ``crm``，对这个词只能算一篇。
    """
    wanted = None if dirs is None else sorted(set(dirs))
    if wanted is not None and len(wanted) > _MAX_DIR_PARAMS:
        wanted = None  # 一次动了这么多目录，不如整张重算，也不去碰 SQLite 的参数个数上限
    if wanted is None:
        conn.execute("DELETE FROM dir_term WHERE visibility = ?", (visibility,))
        rows = conn.execute(
            "SELECT d.dir, d.zone, f.body FROM doc d JOIN doc_fts f ON f.rowid = d.id "
            "WHERE d.visibility = ?",
            (visibility,),
        ).fetchall()
    elif not wanted:
        return 0
    else:
        marks = ", ".join("?" * len(wanted))
        conn.execute(
            f"DELETE FROM dir_term WHERE visibility = ? AND dir IN ({marks})",
            (visibility, *wanted),
        )
        rows = conn.execute(
            "SELECT d.dir, d.zone, f.body FROM doc d JOIN doc_fts f ON f.rowid = d.id "
            f"WHERE d.visibility = ? AND d.dir IN ({marks})",
            (visibility, *wanted),
        ).fetchall()

    total: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    doc_freq: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    # 每个目录、每个归并键下，各原始书写形式出现了多少次——用来挑展示形式。
    spellings: dict[str, dict[str, collections.Counter[str]]] = collections.defaultdict(dict)
    zones: dict[str, str] = {}
    for r in rows:
        directory = r["dir"]
        zones.setdefault(directory, r["zone"])
        raw_counts = collections.Counter(
            t for t in (r["body"] or "").split() if not is_noise(t)
        )
        normalized: collections.Counter[str] = collections.Counter()
        dir_spellings = spellings[directory]
        for term, n in raw_counts.items():
            key = term.lower()
            normalized[key] += n
            dir_spellings.setdefault(key, collections.Counter())[term] += n
        total[directory].update(normalized)
        doc_freq[directory].update(normalized.keys())

    payload = [
        (
            directory,
            visibility,
            zones[directory],
            spellings[directory][key].most_common(1)[0][0],
            n,
            doc_freq[directory][key],
        )
        for directory, counter in total.items()
        for key, n in counter.most_common(top_n)
    ]
    conn.executemany(
        "INSERT INTO dir_term (dir, visibility, zone, term, n, docs) VALUES (?,?,?,?,?,?)",
        payload,
    )
    return len(payload)
