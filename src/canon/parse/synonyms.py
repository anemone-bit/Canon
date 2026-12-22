"""检索同义词表：解析知识库根级的 ``00-检索同义词表.md``，在索引器的后处理遍里重建小表
``synonym_term``。解析（要切词）在写事务外面做
（``prepare_synonyms``），事务里只落库（``store_synonyms``）。

- 文档里只读**表头第一格是「等价词」的表**；别的表格、正文、代码围栏里的示例一律不读。
- 一个词的身份是它的分词结果（``term_tokens``），不是字面：大小写不同、``user_group`` 与
  ``user group`` 这类写法差异都算同一个词。查询侧认词也在同一套 token 上做。
- **一行写错只废这一行（或这一个词）**，记成一条「问题」交给维护的人看，绝不让索引失败。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass

from canon.core.db import set_meta
from canon.parse.markdown_scan import _fence_mask
from canon.parse.tokenizer import query_tokens

log = logging.getLogger("canon.synonyms")

#: 词表只认这一个路径：知识库根级。别处同名、同格式的文档都不生效——否则对随便哪个目录
#: 有写权限的人都能改全库的搜索行为。
SYNONYM_DOC_PATH = "00-检索同义词表.md"

# 上限：防止词表把查询时的 MATCH 表达式撑爆。
#: 词表总行数（所有「等价词」表合计）
MAX_ROWS = 1000
#: 一行的词数（等价词与单向带上合计）
MAX_TERMS_PER_ROW = 12
#: 一个词的字数
MAX_TERM_CHARS = 40
#: 一个词分出的 token 数
MAX_TERM_TOKENS = 6

_HEAD = "等价词"
_ONEWAY = "单向带上"

#: token 里至少得有一个字母、数字或汉字；``_`` ``-`` ``#`` 这类分词器放行的纯符号不算词
_WORD_RE = re.compile(r"[0-9A-Za-z一-鿿]")
#: 没被反斜杠转义的 ``|``
_PIPE_RE = re.compile(r"(?<!\\)\|")
#: 分隔行的一格：``---``、``:---``、``---:``、``:---:``
_DELIM_CELL_RE = re.compile(r"^:?-+:?$")
#: 一格里多个词的分隔符。**空格不是**——``code review`` 是一个词
_TERM_SPLIT_RE = re.compile(r"[、，,；;]")
#: 词两边的空白、反引号、加粗星号
_TERM_TRIM_RE = re.compile(r"^[\s`*]+|[\s`*]+$")


@dataclass(frozen=True, slots=True)
class Term:
    #: 原文：去掉反引号、加粗星号、首尾空白之后
    text: str
    #: ``term_tokens(text)``——这个词的身份
    tokens: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Group:
    #: 第几张「等价词」表，从 1 起
    table: int
    #: 表内第几行数据，从 1 起
    row: int
    equivalents: tuple[Term, ...]
    oneway: tuple[Term, ...]


@dataclass(frozen=True, slots=True)
class Issue:
    """词表里的一处问题：哪张表哪一行、哪个词（整行的问题是 ``""``）、怎么回事。

    整篇的问题（解析失败、一组词都没读到，见 ``prepare_synonyms``）表与行都是 0。
    """

    table: int
    row: int
    term: str
    #: 给维护的人看的一句中文，要能看出该怎么改
    problem: str


@dataclass(frozen=True, slots=True)
class Parsed:
    groups: tuple[Group, ...]
    issues: tuple[Issue, ...]


def term_tokens(text: str) -> tuple[str, ...]:
    """一个词的身份：查询分词器（``query_tokens``）切出的 token，去掉不含字母、数字、汉字的，转小写。"""
    return tuple(t.lower() for t in query_tokens(text) if _WORD_RE.search(t))


def parse_synonym_doc(body: str) -> Parsed:
    """把词表文档的正文解析成词组与问题清单（纯函数，不碰 IO）。

    写错的词、写错的行跳过并记一条问题，别的照常：等价词与更早的行撞了，先出现的
    算数；分词为空、太长、token 太多的词忽略；一行超过上限，多出来的词忽略；一行忽略完
    没有等价词，整行不要；超过总行数上限，后面的行全部不要。
    """
    groups: list[Group] = []
    issues: list[Issue] = []
    # 等价词的 token 序列 → 先占了它的（第几张表, 第几行）。单向词不占位：它不是入口
    claimed: dict[tuple[str, ...], tuple[int, int]] = {}
    n_rows = 0
    n_tables = 0
    for raw_header, rows in _tables(body):
        # 表头格与词一样去掉两边的反引号、加粗星号、空白：| **等价词** | 也认
        header = [_TERM_TRIM_RE.sub("", c) for c in raw_header]
        if header[0] != _HEAD:
            continue
        n_tables += 1
        oneway_col = header.index(_ONEWAY) if _ONEWAY in header else None
        for row_no, cells in enumerate(rows, 1):
            n_rows += 1
            if n_rows > MAX_ROWS:
                issues.append(
                    Issue(n_tables, row_no, "", f"词表最多 {MAX_ROWS} 行，从这一行起全部忽略")
                )
                return Parsed(tuple(groups), tuple(issues))
            oneway = (
                cells[oneway_col] if oneway_col is not None and oneway_col < len(cells) else ""
            )
            group = _read_row(n_tables, row_no, cells[0], oneway, claimed, issues)
            if group is not None:
                groups.append(group)
    return Parsed(tuple(groups), tuple(issues))


def prepare_synonyms(body: str | None) -> Parsed:
    """把这一轮索引之后词表文档的正文解析好；``None`` = 库里没有这篇（没有、被删了、不在根级）。

    **在写事务外面调**：解析要切词（``term_tokens`` → jieba），切词不许占着写锁——占着的这段
    时间别的连接一写库就是 ``database is locked``，冷启动时 jieba 光加载词典就要半秒。

    解析出任何岔子都按「没有词表」处理、记一条问题，绝不让整轮索引失败；日志只记
    异常类型名，不带异常正文。

    这篇在、却一组词都没读到（表头写成了「同义词」、只有标题……）也没有别的问题时，记一条整篇的
    问题——不然概况上是「0 组 · 没有问题」，维护的人会以为词表生效了。
    """
    if body is None:
        return Parsed((), ())
    try:
        parsed = parse_synonym_doc(body)
    except Exception as exc:  # 词表写成什么样都不能拖垮索引
        log.warning("同义词表解析失败（%s），按没有词表处理", type(exc).__name__)
        problem = f"整篇解析失败（{type(exc).__name__}），这一版按没有词表处理；检查表格的写法"
        return Parsed((), (Issue(0, 0, "", problem),))
    if not parsed.groups and not parsed.issues:
        problem = "没有读到任何一组词：要有一张表头第一格是「等价词」的表"
        return Parsed((), (Issue(0, 0, "", problem),))
    return parsed


def store_synonyms(conn: sqlite3.Connection, parsed: Parsed) -> int:
    """按 ``prepare_synonyms`` 的结果整表重写 ``synonym_term``，写 meta 的 ``synonym_rev`` 与
    ``synonym_issues``；返回组数。

    索引器后处理遍在重建事务里调它：**自己不开事务、不提交、不分词**，只落库。

    ``synonym_rev`` 是表内容的哈希，查询侧按它认缓存的版本（同一个 rev 一定是同一份内容）；
    没有任何组时是空串。

    ``synonym_term`` 表不存在（同是 v8 的库可能没有它：表只在进程启动的 ``init_schema`` 里建，运行中
    库被换成旧备份就会缺）：按没有词表处理（rev 空串、问题清单为空、返回 0），记一行 warning，不抛——
    抛了整轮索引回滚，之后每一轮都失败，直到重启。
    """
    rows = [
        (grp, group.table, group.row, kind, term.text, " ".join(term.tokens))
        for grp, group in enumerate(parsed.groups, 1)
        for kind, terms in (("eq", group.equivalents), ("oneway", group.oneway))
        for term in terms
    ]
    try:
        conn.execute("DELETE FROM synonym_term")
    except sqlite3.OperationalError as exc:  # 失败的只是这一条语句，事务照常往下走
        log.warning("同义词表落不了库（%s），按没有词表处理", type(exc).__name__)
        set_meta(conn, "synonym_rev", "")
        set_meta(conn, "synonym_issues", "[]")
        return 0
    conn.executemany(
        "INSERT INTO synonym_term (grp, tbl, line, kind, term, tokens) VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    content = json.dumps(
        [(grp, kind, text, tokens) for grp, _, _, kind, text, tokens in rows], ensure_ascii=False
    )
    set_meta(conn, "synonym_rev", hashlib.sha256(content.encode("utf-8")).hexdigest() if rows else "")
    set_meta(
        conn,
        "synonym_issues",
        json.dumps(
            [
                {"table": i.table, "row": i.row, "term": i.term, "problem": i.problem}
                for i in parsed.issues
            ],
            ensure_ascii=False,
        ),
    )
    return len(parsed.groups)


def _read_row(
    table: int,
    row: int,
    eq_cell: str,
    oneway_cell: str,
    claimed: dict[tuple[str, ...], tuple[int, int]],
    issues: list[Issue],
) -> Group | None:
    """读一行：返回这一组（整行作废时是 None）；问题追加进 ``issues``，本行的等价词登记进 ``claimed``。"""
    # 本行见过的词（因为撞了更早的行而忽略的等价词也算）：再出现就悄悄去掉——同一行里的
    # 重复、单向词与本行等价词相同，都不是错
    here: set[tuple[str, ...]] = set()
    eq: list[Term] = []
    oneway: list[Term] = []
    overflow: list[str] = []

    def note(term: str, problem: str) -> None:
        issues.append(Issue(table, row, term, problem))

    for kind, cell in (("eq", eq_cell), ("oneway", oneway_cell)):
        for text in _split_terms(cell):
            if len(text) > MAX_TERM_CHARS:
                note(text, f"有 {len(text)} 个字，一个词最多 {MAX_TERM_CHARS} 个字，忽略")
                continue
            tokens = term_tokens(text)
            if not tokens:
                note(text, "只有标点，分不出词，忽略")
                continue
            if len(tokens) > MAX_TERM_TOKENS:
                note(
                    text,
                    f"分词后有 {len(tokens)} 段（{' / '.join(tokens)}），"
                    f"一个词最多 {MAX_TERM_TOKENS} 段，忽略；换个短些的叫法",
                )
                continue
            if tokens in here:
                continue
            here.add(tokens)
            if kind == "eq" and tokens in claimed:
                first_table, first_row = claimed[tokens]
                note(
                    text,
                    f"已在第 {first_table} 张表第 {first_row} 行的等价词里，这里忽略"
                    "（一个词只能属于一组；要合并就把两行并成一行）",
                )
                continue
            if len(eq) + len(oneway) >= MAX_TERMS_PER_ROW:
                overflow.append(text)
                continue
            (eq if kind == "eq" else oneway).append(Term(text, tokens))
    if overflow:
        note(
            "",
            f"一行最多 {MAX_TERMS_PER_ROW} 个词（等价词与单向带上合计），"
            f"多出来的忽略：{'、'.join(overflow)}",
        )
    if not eq:
        note("", "这一行没有可用的等价词，整行忽略")
        return None
    for term in eq:
        claimed[term.tokens] = (table, row)
    return Group(table, row, tuple(eq), tuple(oneway))


def _split_terms(cell: str) -> list[str]:
    """一格里的词：按分隔符切开，去掉两边的空白、反引号、加粗星号，空的不要。"""
    return [t for t in (_TERM_TRIM_RE.sub("", p) for p in _TERM_SPLIT_RE.split(cell)) if t]


def _tables(body: str) -> Iterator[tuple[list[str], list[list[str]]]]:
    """按出现顺序给出文档里的表格：（表头各格, 各数据行的各格）。代码围栏里的不算。

    一张表 = 表头行 + 分隔行（``|---|`` 那种）+ 连续的数据行，遇到不是表格行的那一行为止。
    """
    lines = body.split("\n")
    mask = _fence_mask(lines)
    i = 0
    while i + 1 < len(lines):
        header = None if mask[i] else _cells(lines[i])
        delim = None if header is None or mask[i + 1] else _cells(lines[i + 1])
        if header is None or delim is None or not all(_DELIM_CELL_RE.match(c) for c in delim):
            i += 1
            continue
        rows: list[list[str]] = []
        i += 2
        while i < len(lines) and not mask[i]:
            cells = _cells(lines[i])
            if cells is None:
                break
            rows.append(cells)
            i += 1
        yield header, rows


def _cells(line: str) -> list[str] | None:
    """按没被反斜杠转义的 ``|`` 把一行切成格（各格去首尾空白）；这一行没有 ``|`` 就不是表格行，返回 None。"""
    s = line.strip()
    if not _PIPE_RE.search(s):
        return None
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip().replace("\\|", "|") for c in _PIPE_RE.split(s)]
