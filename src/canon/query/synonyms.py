"""检索同义词表的查询侧。

- ``load_lexicon``：把小表 ``synonym_term`` 读成内存里的词典。只读（读路径不写库），按 meta 的
  ``synonym_rev``（表内容的哈希）认缓存的版本；库里出任何岔子都按「没有词表」处理。
- ``segment``：在查询的分词结果上认词——认词在 token 上做，不在原始字符串上做。
- ``phrase`` / ``unit_exprs``：拼 FTS5 的表达式片段，原词口径 E0 与扩展口径 E1 各一项。
- ``display_strings``：一个词交给摘要定位与高亮的串。
- ``overview`` / ``report``：给维护词表的人看的概况与逐组核对（库健康页、``canon synonyms``）。只读。
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Any

from canon.core.db import get_meta
from canon.parse.synonyms import _WORD_RE, SYNONYM_DOC_PATH, Term

#: 一次查询里做扩展的词组单元最多几个；之后认出的仍按整词短语匹配，只是不带同义词
MAX_EXPAND = 6

#: 含汉字的词整词交给摘要与高亮，不拆成 token
_HAN_RE = re.compile(r"[一-鿿]")


@dataclass(frozen=True, slots=True)
class Lexicon:
    """内存里的词表。进程内缓存的那一份各请求共用，所以几张表都是只读视图。"""

    #: 等价词的 token 序列 → (组号, 词)；单向词不在里面——它不是入口
    entries: Mapping[tuple[str, ...], tuple[int, Term]]
    #: 组号 → 等价词，按文档顺序
    equivalents: Mapping[int, tuple[Term, ...]]
    #: 组号 → 单向词
    oneway: Mapping[int, tuple[Term, ...]]
    #: entries 里最长的 token 序列有几个 token
    longest: int

    def __bool__(self) -> bool:
        """有没有任何入口。"""
        return bool(self.entries)


EMPTY = Lexicon(MappingProxyType({}), MappingProxyType({}), MappingProxyType({}), 0)

#: 进程内缓存，只留一份：(synonym_rev, 词典)。同一个 rev 一定是同一份内容，所以跨库也不会串
_cached: tuple[str, Lexicon] | None = None


def load_lexicon(conn: sqlite3.Connection) -> Lexicon:
    """读词表。只 ``SELECT``，不要写锁。

    先读 meta 的 ``synonym_rev``：没有（从没索引过）或空串（词表为空）→ ``EMPTY``；与缓存的
    rev 相同 → 缓存那一份；否则读整表。任何 ``sqlite3.Error``（表不存在、库被换了）→ ``EMPTY``，
    不抛，也不把这次失败记进缓存。
    """
    global _cached
    try:
        rev = get_meta(conn, "synonym_rev")
        if not rev:
            return EMPTY
        cached = _cached
        if cached is not None and cached[0] == rev:
            return cached[1]
        rows = conn.execute(
            "SELECT grp, kind, term, tokens FROM synonym_term ORDER BY id"
        ).fetchall()
        # 两次读之间索引器可能刚提交了一版新词表：rev 变了，读到的就不是这个 rev 的内容，
        # 照用但不进缓存——否则旧 rev 名下存着新内容，词表改回旧版时就借错了
        settled = get_meta(conn, "synonym_rev") == rev
    except sqlite3.Error:
        return EMPTY
    lexicon = _build(rows)
    if settled:
        _cached = (rev, lexicon)
    return lexicon


def reset_cache() -> None:
    """清掉进程内缓存。给测试用：各用例的词表内容常常相同（rev 相同），不清会互相借到对方的结果。"""
    global _cached
    _cached = None


def _build(rows: Iterable[Sequence]) -> Lexicon:
    """``synonym_term`` 的行（按 id 排，即文档顺序）→ 词典。``tokens`` 列是空格连接的 token 序列。"""
    entries: dict[tuple[str, ...], tuple[int, Term]] = {}
    equivalents: dict[int, list[Term]] = {}
    oneway: dict[int, list[Term]] = {}
    for grp, kind, text, tokens in rows:
        term = Term(text, tuple(tokens.split(" ")))
        if kind == "eq":
            entries.setdefault(term.tokens, (grp, term))
            equivalents.setdefault(grp, []).append(term)
        else:  # 'oneway'
            oneway.setdefault(grp, []).append(term)
    return Lexicon(
        entries=MappingProxyType(entries),
        equivalents=MappingProxyType({g: tuple(ts) for g, ts in equivalents.items()}),
        oneway=MappingProxyType({g: tuple(ts) for g, ts in oneway.items()}),
        longest=max(map(len, entries), default=0),
    )


@dataclass(frozen=True, slots=True)
class PlainUnit:
    """普通单元：没认出词的一个 token。"""

    #: 用户打的那个 token，原样
    token: str


@dataclass(frozen=True, slots=True)
class PhraseUnit:
    """词组单元：认出来的一个等价词。"""

    #: 认出来的那个等价词（词表里的原文与 token 序列）
    typed: Term
    #: 带上的其它词：同组其余等价词（文档顺序）+ 单向词；不扩展时是 ()
    others: tuple[Term, ...]


def segment(tokens: Sequence[str], lexicon: Lexicon) -> list[PlainUnit | PhraseUnit]:
    """把查询的 token 切成单元。

    丢掉不含字母、数字、汉字的 token（单独的 ``_``、``--``），比较一律用小写。从左到右，
    每个位置取最长的、与某个等价词的 token 序列完全相同的一段 → 词组单元，跳到这段之后；
    没有 → 普通单元（留用户打的原样）。同一个词重复出现只留第一次；前 ``MAX_EXPAND`` 个
    有词可带的词组单元带上同义词，之后的不带——只有一个词的行本来就不带词，不占名额（
    数的是「做扩展的词组」）。普通单元不在这里去重、去停用词（那是检索后端的事）。
    """
    words = [t for t in tokens if _WORD_RE.search(t)]
    keys = [t.lower() for t in words]
    units: list[PlainUnit | PhraseUnit] = []
    seen: set[tuple[str, ...]] = set()
    expanded = 0
    i = 0
    while i < len(words):
        hit = _longest_entry(keys, i, lexicon)
        if hit is None:
            units.append(PlainUnit(words[i]))
            i += 1
            continue
        grp, term = hit
        i += len(term.tokens)
        if term.tokens in seen:
            continue
        seen.add(term.tokens)
        others: tuple[Term, ...] = ()
        if expanded < MAX_EXPAND:
            others = (
                tuple(t for t in lexicon.equivalents[grp] if t.tokens != term.tokens)
                + lexicon.oneway.get(grp, ())
            )
            expanded += bool(others)
        units.append(PhraseUnit(term, others))
    return units


def _longest_entry(keys: Sequence[str], i: int, lexicon: Lexicon) -> tuple[int, Term] | None:
    """从第 ``i`` 个 token 起、在词表入口里的最长一段：(组号, 词)；一段都没有是 None。"""
    for n in range(min(lexicon.longest, len(keys) - i), 0, -1):
        hit = lexicon.entries.get(tuple(keys[i : i + n]))
        if hit is not None:
            return hit
    return None


def _quoted(text: str) -> str:
    """FTS5 的字符串：加双引号，里面的双引号写两遍——用户输入、词表里的符号都不会被当成语法。"""
    return '"' + text.replace('"', '""') + '"'


def phrase(term: Term) -> str:
    """一个词的 FTS5 短语：它的 token 紧挨着、顺序一致（``'"信用 金"'``）。"""
    return _quoted(" ".join(term.tokens))


def unit_exprs(unit: PlainUnit | PhraseUnit) -> tuple[str, str]:
    """一个单元在原词口径 E0、扩展口径 E1 里各是哪一项。

    普通单元两边都是它的 token；词组单元 E0 是用户打的那个词的短语，E1 是它与带上的各词的
    短语 OR 起来（不带同义词时与 E0 相同）。
    """
    if isinstance(unit, PlainUnit):
        q = _quoted(unit.token)
        return q, q
    head = phrase(unit.typed)
    if not unit.others:
        return head, head
    return head, "(" + " OR ".join(phrase(t) for t in (unit.typed, *unit.others)) + ")"


def display_strings(term: Term) -> tuple[str, ...]:
    """一个词交给摘要定位与高亮的串：含汉字的给整词原文；否则给两个字符以上的各 token。"""
    if _HAN_RE.search(term.text):
        return (term.text,)
    return tuple(t for t in term.tokens if len(t) >= 2)


#: 逐组核对里「多出来的文档」列几篇标题
EXTRA_TITLES = 5


def overview(conn: sqlite3.Connection) -> dict[str, Any]:
    """词表概况（库健康页的「同义词表」一栏、``canon synonyms``）。只读。

    ``exists``：词表文档在不在索引里；``groups`` / ``terms``：组数、词数（等价词 + 单向词）；
    ``issues``：索引时存进 meta ``synonym_issues`` 的问题清单，原样给出——整篇解析失败那一条
    的表、行都是 0。从没索引过（meta 里没有清单）、``synonym_term`` 表不存在：按没有词表算。
    """
    exists = (
        conn.execute(
            "SELECT 1 FROM doc WHERE path = ? AND visibility = 'public'", (SYNONYM_DOC_PATH,)
        ).fetchone()
        is not None
    )
    try:
        groups, terms = conn.execute(
            "SELECT count(DISTINCT grp), count(*) FROM synonym_term"
        ).fetchone()
    except sqlite3.Error:
        groups, terms = 0, 0
    return {
        "path": SYNONYM_DOC_PATH,
        "basename": PurePosixPath(SYNONYM_DOC_PATH).stem,
        "exists": exists,
        "groups": groups,
        "terms": terms,
        "issues": json.loads(get_meta(conn, "synonym_issues") or "[]"),
    }


def report(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """逐组核对（``--report``）：每组一项，按文档顺序。只读，不走可见范围。

    每个词：``literal`` 是标题或正文字面含它的篇数（不分大小写，不算词表文档自己），``phrase``
    是按短语命中的篇数——两者差得多，说明这个词切得不稳或写法多。整组：``first`` 只搜第一个
    等价词（短语）命中的篇数，``expanded`` 整组任一词命中的篇数，``extra`` 多出来的文档按整组
    表达式的相关度取前 ``EXTRA_TITLES`` 篇的标题。``synonym_term`` 表不存在时是 ``[]``。
    """
    try:
        rows = conn.execute(
            "SELECT grp, tbl, line, kind, term, tokens FROM synonym_term ORDER BY id"
        ).fetchall()
    except sqlite3.Error:
        return []
    # 组号 → (第几张表, 第几行, [(kind, 词), …])；行按 id 排，组与组内的词都是文档顺序
    groups: dict[int, tuple[int, int, list[tuple[str, Term]]]] = {}
    for grp, tbl, line, kind, text, tokens in rows:
        term = Term(text, tuple(tokens.split(" ")))
        groups.setdefault(grp, (tbl, line, []))[2].append((kind, term))
    out: list[dict[str, Any]] = []
    for tbl, line, terms in groups.values():
        items = [
            {
                "text": term.text,
                "kind": kind,
                "tokens": list(term.tokens),
                "literal": _literal_count(conn, term.text),
                "phrase": _match_count(conn, phrase(term)),
            }
            for kind, term in terms
        ]
        head = next(i for i, (kind, _) in enumerate(terms) if kind == "eq")
        whole = " OR ".join(phrase(term) for _, term in terms)
        extra = conn.execute(
            "SELECT d.title FROM doc_fts JOIN doc d ON d.id = doc_fts.rowid"
            " WHERE doc_fts MATCH ? AND d.visibility = 'public'"
            " AND d.id NOT IN (SELECT rowid FROM doc_fts WHERE doc_fts MATCH ?)"
            " ORDER BY bm25(doc_fts, 10.0, 1.0), d.path LIMIT ?",
            (whole, phrase(terms[head][1]), EXTRA_TITLES),
        ).fetchall()
        out.append(
            {
                "table": tbl,
                "row": line,
                "terms": items,
                "first": items[head]["phrase"],
                "expanded": _match_count(conn, whole),
                "extra": [r[0] for r in extra],
            }
        )
    return out


def _literal_count(conn: sqlite3.Connection, text: str) -> int:
    """标题或正文字面含 ``text`` 的公共文档篇数（不分大小写），不算词表文档自己。"""
    row = conn.execute(
        "SELECT count(*) FROM doc WHERE visibility = 'public' AND path <> ?"
        " AND instr(lower(title || char(10) || body), lower(?)) > 0",
        (SYNONYM_DOC_PATH, text),
    ).fetchone()
    return int(row[0])


def _match_count(conn: sqlite3.Connection, match_expr: str) -> int:
    """全文索引里命中 ``match_expr`` 的公共文档篇数。"""
    row = conn.execute(
        "SELECT count(*) FROM doc_fts JOIN doc d ON d.id = doc_fts.rowid"
        " WHERE doc_fts MATCH ? AND d.visibility = 'public'",
        (match_expr,),
    ).fetchone()
    return int(row[0])
