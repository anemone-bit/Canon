"""检索层。

``SearchBackend`` 是协议，第一实现是 SQLite FTS5；将来换向量检索
只需要再写一个实现类，调用方不动。

每条结果携带 ``provenance``——REST、MCP、站内 agent 共用这一个
结构，不做两套。

摘要带小节上下文；所有词都要命中（AND）却一条都没有时，按确定的规则逐步放宽。

检索认同义词：查询里认出了词表里的词，就走 ``Fts5SearchBackend._search_units``；没认出、``exact``、
词表为空时走普通检索。
"""

from __future__ import annotations

import datetime
import functools
import re
import sqlite3
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import accumulate
from typing import Any, Protocol

from canon.core.provenance import Provenance, from_doc_row
from canon.parse.markdown_scan import split_sections
from canon.parse.terms import load_stopwords
from canon.parse.tokenizer import query_tokens
from canon.query.synonyms import (
    _HAN_RE,
    PhraseUnit,
    PlainUnit,
    display_strings,
    load_lexicon,
    segment,
    unit_exprs,
)

#: 摘要的节扩展阈值与封顶。WeKnora merge_expand 用 350/850 喂模型；
#: 这里是给人看的列表摘要，还要顾 search_kb 的返回体积，取一半。
SNIPPET_MIN_CHARS = 200
SNIPPET_CAP_CHARS = 400

#: 认出同义词的查询，结果的固定全序：原词命中先占 ``HEAD_SLOTS`` 条，
#: 紧跟其后 ``SYNONYM_SLOTS`` 条留给同义词命中，然后是原词命中其余、同义词命中其余。
HEAD_SLOTS = 10
SYNONYM_SLOTS = 3


@dataclass(frozen=True, slots=True)
class SearchHit:
    doc_id: int
    basename: str
    title: str
    zone: str
    service: str | None
    snippet: str
    score: float
    provenance: Provenance
    #: 这篇是同义词命中（只匹配扩展口径 E1、不匹配原词口径 E0）
    via_synonym: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "basename": self.basename,
            "title": self.title,
            "zone": self.zone,
            "service": self.service,
            "snippet": self.snippet,
            "score": self.score,
            "provenance": self.provenance.as_dict(),
            "via_synonym": self.via_synonym,
        }


@dataclass(frozen=True, slots=True)
class Expansion:
    """一个做了扩展的词：用户打的词（词表里的原文）与带上的其它词。"""

    term: str
    synonyms: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {"term": self.term, "synonyms": list(self.synonyms)}


@dataclass(frozen=True, slots=True)
class SearchOutcome:
    """一次检索的结果 + 匹配口径。

    ``match`` 是这次结果按什么口径召回的：

    - ``all``：全部检索词 AND 命中（或没走 MATCH——纯标签浏览）；
    - ``subset``：删掉了 ``dropped`` 里的词才命中的——**不是精确命中**，
      调用方必须把这两个字段说出去，别让人误以为全词命中；
    - ``any``：放宽到任一词命中（OR）。DF 按同一套 WHERE 现算时，走到这步
      说明全部词都打空，结果必然为空——它是防御性的诚实兜底，不是常态。

    ``terms`` 是这次**实际参与匹配**的词（jieba 分过、去掉停用词与单字、再去掉
    ``dropped``），给界面做命中高亮。前端不能
    自己拿原始输入去切：「账户权限」分成「账户」「权限」后命中的片段，用整串去找
    一个也标不出来。纯增量字段——只按标签浏览、可见集合为空时是空元组，其他调用方
    （MCP 工具、站内 agent、CLI）不必理它。

    ``total`` 是按最终口径（降级、同义词、筛选都算进去）一共命中多少篇，与 ``limit`` / ``offset`` 无关：
    ``hits`` 只是其中一页，拿它的长度当「共几条」会把一千篇说成五十篇。

    认出同义词时：``expanded`` 是这次带上了同义词的词，
    ``synonym_count`` 是同义词命中的总篇数（与 ``limit`` / ``offset`` 无关）。没认出、``exact``、
    词表为空时都是空的。
    """

    hits: list[SearchHit]
    match: str = "all"
    dropped: tuple[str, ...] = ()
    terms: tuple[str, ...] = ()
    expanded: tuple[Expansion, ...] = ()
    synonym_count: int = 0
    total: int = 0

    def __bool__(self) -> bool:
        return bool(self.hits)


class SearchBackend(Protocol):
    def search(
        self,
        query: str | None = None,
        *,
        dirs: Sequence[str] | None = None,
        zone: str | None = None,
        service: str | None = None,
        evidence: str | None = None,
        stale_before: str | None = None,
        tag: str | None = None,
        limit: int = 20,
        offset: int = 0,
        exact: bool = False,
    ) -> SearchOutcome: ...


def make_snippet(body: str, terms: Sequence[str], width: int = 120) -> str:
    """从原文（不是分词串）里截一段可读的摘要。"""
    clean = " ".join(body.split())
    pos = -1
    for term in terms:
        pos = clean.find(term)
        if pos >= 0:
            break
    if pos < 0:
        head = clean[:width]
        return head + "…" if len(clean) > width else head
    start = max(0, pos - width // 3)
    end = min(len(clean), start + width)
    out = clean[start:end]
    if start > 0:
        out = "…" + out
    if end < len(clean):
        out = out + "…"
    return out


def _section_body(text: str, has_heading: bool) -> str:
    """一节的展示文本：折掉空白；标题行不重复进正文（标题走面包屑）。"""
    lines = text.split("\n")
    if has_heading:
        lines = lines[1:]
    return " ".join("\n".join(lines).split())


def _loose_finder(needle: str) -> re.Pattern[str]:
    """词表带出来的串怎么在原文里找：不分大小写；不含汉字的串两边不能紧挨
    ASCII 字母或数字——``ib`` 不认 attribute，``account`` 认 user_group。"""
    pattern = re.escape(needle)
    if not _HAN_RE.search(needle):
        pattern = r"(?<![0-9A-Za-z])" + pattern + r"(?![0-9A-Za-z])"
    return re.compile(pattern, re.IGNORECASE)


#: ``str.lower()`` 与不分大小写的正则说法不一的字符：``İ`` 小写后是两个字（位置会错开），正则里它等同 ``i``；
#: ``ı``、``ſ`` 在正则里等同 ``i``、``s``，也算 ASCII 字母。正文里有它们，loose 串就退回逐节正则找
_LOWER_TRAPS = ("İ", "ı", "ſ")


def _lowered_ok(text: str, needles: Sequence[str]) -> bool:
    """在 ``text`` 里找 ``needles`` 能不能先小写、再按 ``_lowered_finder`` 找，代替 ``_loose_finder``。

    串里只有 ASCII 与不分大小写的字（汉字、标点）、正文里没有 ``_LOWER_TRAPS`` 时，两种找法逐字相同：
    小写不改变长度，正则认作同一个字母的恰好是小写相同的，算作 ASCII 字母数字的恰好是小写后是的。
    """
    return not any(t in text for t in _LOWER_TRAPS) and all(
        s.isascii() or all(c.isascii() or c.lower() == c.upper() for c in s) for s in needles
    )


@functools.lru_cache(maxsize=1024)
def _lowered_finder(needle: str) -> tuple[str, re.Pattern[str] | None]:
    """``needle`` 在小写过的正文里怎么找（规则同 ``_loose_finder``）：（小写的串, 正则）。

    含汉字的不看边界，正则是 None，直接 ``str.find``。否则是一条区分大小写的正则：字面串打头（正则引擎
    按前缀扫，不在每个位置上试断言），前一个字不是 ASCII 字母数字用反向断言补在后面。
    """
    low = needle.lower()
    if _HAN_RE.search(needle):
        return low, None
    lit = re.escape(low)
    return low, re.compile(lit + r"(?<![0-9a-z]" + lit + r")(?![0-9a-z])")


def _find_loose(low: str, needle: str, start: int = 0) -> int:
    """在小写过的 ``low`` 里从 ``start`` 起找 ``needle``：第一处合格的位置，没有是 -1。"""
    lowered, finder = _lowered_finder(needle)
    if finder is None:
        return low.find(lowered, start)
    m = finder.search(low, start)
    return -1 if m is None else m.start()


def _loose_candidates(
    texts: Sequence[str], needles: Sequence[str]
) -> tuple[list[list[str]], bool]:
    """各节（``texts`` 是各节原文）要找哪些 loose 串，以及找的时候能不能先小写（``_lowered_ok``）。

    逐节逐串各跑一次正则是「节数 × 串数」次调用，词多、节多的文档超出第 4 条的预算。这里把各节
    原文连起来、小写过，**不含空白的串整篇只扫一遍**：一节里找到一处就记下这一节、跳到下一节的起点。
    这样的串落在一个词（连续的非空白）里，折空白前后出现在同样的节、两边的字也一样（空白不是字母数字），
    所以只剩找到过它的节需要在 ``clean`` 里再找位置（``_loose_positions``）。含空白的串（折空白会改变它
    对不对得上）每节都要找；``_lowered_ok`` 不成立时全部每节都找，用原来的正则。
    """
    if not needles:
        return [[] for _ in texts], True
    raw = "\n".join(texts)  # 节与节之间隔一个换行：不含空白的串跨不了节
    if not _lowered_ok(raw, needles):
        return [list(needles) for _ in texts], False
    spaced = [s for s in needles if any(c.isspace() for c in s)]
    todo = [list(spaced) for _ in texts]
    low = raw.lower()
    starts = [0, *accumulate(len(t) + 1 for t in texts[:-1])]
    for needle in needles:
        if needle in spaced:
            continue
        pos = _find_loose(low, needle)
        while pos >= 0:
            k = bisect_right(starts, pos) - 1
            todo[k].append(needle)
            if k + 1 == len(starts):
                break
            pos = _find_loose(low, needle, starts[k + 1])
    return todo, True


def _loose_positions(clean: str, needles: Sequence[str], lowered: bool) -> list[int]:
    """``needles`` 各自在一节折过空白的文本 ``clean`` 里第一处的位置，找不到的不算。"""
    if not needles:
        return []
    if lowered:
        low = clean.lower()
        return [p for p in (_find_loose(low, s) for s in needles) if p >= 0]
    return [m.start() for m in (_loose_finder(s).search(clean) for s in needles) if m]


def _first_loose(text: str, needles: Sequence[str]) -> int:
    """开窗用：按 ``needles`` 的顺序，第一个在 ``text`` 里找得到的串的第一处位置；都找不到是 -1。"""
    if _lowered_ok(text, needles):
        low = text.lower()
        return next((p for p in (_find_loose(low, s) for s in needles) if p >= 0), -1)
    return next((m.start() for m in (_loose_finder(s).search(text) for s in needles) if m), -1)


def make_context_snippet(
    body: str,
    terms: Sequence[str],
    *,
    loose: Sequence[str] = (),
    min_len: int = SNIPPET_MIN_CHARS,
    cap: int = SNIPPET_CAP_CHARS,
) -> str:
    """带小节上下文的摘要。

    定位：按标题切节，取「命中的不同检索词最多」的那节，平分取先出现的。
    定位**不剥代码**——doc_fts 索引的是含代码的正文，词可能只在代码块里。
    短节按阅读顺序往下并，再从上一节补，并到 ``min_len`` 为止；超长节在
    节内以命中词开窗，封顶 ``cap``。面包屑 = 祖先标题 > 本节标题，后面紧跟本节的字；从前面几节补来的
    放在最后、各带自己的标题，不然读起来像是本节写的。

    ``terms`` 先按打的写法找；正文里没有这种写法（搜 mysql，写的是 MySQL——全文索引不分大小写，照样命中）
    就和 ``loose`` 一样找。``loose`` 是词表带出来的串，换一种找法（见 ``_loose_finder``），与 ``terms`` 一起计分；
    开窗先找 ``terms``、再找 ``loose``。loose 串先整篇扫一遍、定下各节要找哪些（``_loose_candidates``），
    不逐节逐串跑正则。

    找不到任何词 / 没有词：退回 ``make_snippet`` 的旧行为（开头），保持兼容。
    """
    typed = [t for t in terms if t]
    tokens = [t for t in typed if t in body]
    needles = [*(t for t in typed if t not in body), *(s for s in loose if s)]
    if not tokens and not needles:
        return make_snippet(body, tokens)
    sections = split_sections(body)
    loose_todo, lowered = _loose_candidates([sec.text for sec in sections], needles)
    best_idx = -1
    best_score = 0
    best_first = -1
    for i, sec in enumerate(sections):
        clean = " ".join(sec.text.split())  # 计分含标题行：标题里的词也是命中
        found = [p for p in (clean.find(t) for t in tokens) if p >= 0]
        found += _loose_positions(clean, loose_todo[i], lowered)
        if not found:
            continue
        first = min(found)
        if len(found) > best_score or (len(found) == best_score and first < best_first):
            best_idx, best_score, best_first = i, len(found), first
    if best_idx < 0:
        return make_snippet(body, tokens)

    chosen = sections[best_idx]
    pieces = [_section_body(chosen.text, chosen.level > 0)]
    earlier: list[str] = []
    total = len(pieces[0])
    i_next, i_prev = best_idx + 1, best_idx - 1
    while total < min_len and (i_next < len(sections) or i_prev >= 0):
        if i_next < len(sections):
            nxt = sections[i_next]
            pieces.append(_section_body(nxt.text, nxt.level > 0))
            total += len(pieces[-1])
            i_next += 1
        if total < min_len and i_prev >= 0:
            prv = sections[i_prev]
            text = _section_body(prv.text, prv.level > 0)
            if text and prv.heading:  # 首个标题之前的文字没有标题可写，不补
                earlier.append(f"… {prv.heading}:{text}")
                total += len(text)
            i_prev -= 1
    merged = " ".join(p for p in [*pieces, *earlier] if p)

    if len(merged) > cap:
        pos = -1
        for t in tokens:
            pos = merged.find(t)
            if pos >= 0:
                break
        if pos < 0:
            # 再找词表带出来的串；还没有就是命中词只在标题行里：窗从节首开
            pos = max(_first_loose(merged, needles), 0)
        start = max(0, pos - cap // 3)
        end = start + cap
        merged = ("…" if start > 0 else "") + merged[start:end] + (
            "…" if end < len(merged) else ""
        )

    if chosen.level == 0:
        return merged
    chain: list[str] = [chosen.heading]
    level = chosen.level
    for j in range(best_idx - 1, -1, -1):
        s = sections[j]
        if s.level < level and s.heading:
            chain.append(s.heading)
            level = s.level
        if level <= 1:
            break
    return " > ".join(reversed(chain)) + ":" + merged


def _quoted(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


def _match_expr(tokens: Sequence[str]) -> str:
    """把 token 拼成 FTS5 MATCH 表达式；每个 token 加引号，避免用户输入被当成语法。"""
    return " AND ".join(_quoted(t) for t in tokens)


def _or_expr(tokens: Sequence[str]) -> str:
    return " OR ".join(_quoted(t) for t in tokens)


Unit = PlainUnit | PhraseUnit

#: 「不是原词命中」：接在 WHERE 后面，参数是 E0。同义词命中那一段与它的计数共用
_NOT_ORIGINAL = " AND d.id NOT IN (SELECT rowid FROM doc_fts WHERE doc_fts MATCH ?)"


def _usable_units(units: Sequence[Unit]) -> list[Unit]:
    """普通单元照旧过滤——去重保序、去掉停用词与单字，口径同旧路径的 ``usable``；词组单元原样保留。"""
    stopwords = load_stopwords()
    seen: set[str] = set()
    out: list[Unit] = []
    for u in units:
        if isinstance(u, PlainUnit):
            if u.token in seen or len(u.token) < 2 or u.token.lower() in stopwords:
                continue
            seen.add(u.token)
        out.append(u)
    return out


def _unit_match(units: Sequence[Unit]) -> tuple[str, str]:
    """一组单元的原词口径 E0 与扩展口径 E1：各单元 ``unit_exprs`` 的两项分别 AND 起来。"""
    pairs = [unit_exprs(u) for u in units]
    return " AND ".join(p[0] for p in pairs), " AND ".join(p[1] for p in pairs)


def _said(unit: Unit) -> str:
    """单元的用户原话（``dropped`` 里放它）：词组单元是用户打的那个词，普通单元是 token。"""
    return unit.token if isinstance(unit, PlainUnit) else unit.typed.text


class Fts5SearchBackend:
    """SQLite FTS5 实现。``today`` 只为让 provenance 的 stale 判定在测试里可控。"""

    _COLS = (
        "SELECT d.id, d.path, d.basename, d.title, d.zone, d.service, d.evidence, "
        "       d.evidence_cat, d.verified, d.baseline_date, d.updated, d.undated, d.commit_sha, "
        "       d.body, "
    )

    def __init__(self, conn: sqlite3.Connection, today: datetime.date | None = None) -> None:
        self.conn = conn
        self.today = today

    def search(
        self,
        query: str | None = None,
        *,
        dirs: Sequence[str] | None = None,
        zone: str | None = None,
        service: str | None = None,
        evidence: str | None = None,
        stale_before: str | None = None,
        tag: str | None = None,
        limit: int = 20,
        offset: int = 0,
        exact: bool = False,
    ) -> SearchOutcome:
        tokens = query_tokens(query) if query else []
        # q 与 tag 至少要有一个：两个都没有就不是一次检索，别把全库端出去
        if not tokens and not tag:
            return SearchOutcome([])
        # dirs=None 表示不受目录限制；dirs=() 表示可见集合为空 —— 必须返回空结果，
        # 绝不能退化成「不过滤」。这两者混为一谈就是一个绕过硬墙的洞。
        # 空可见集合也不进降级：它与「没命中」是两回事。
        if dirs is not None and not dirs:
            return SearchOutcome([])

        where, wparams = self._where(dirs, zone, service, evidence, stale_before, tag)
        if not tokens:
            # 只按标签浏览：没有 MATCH 就没有相关度，按最近更新排更有用
            rows = self._select(None, where, wparams, limit, offset, by_recency=True)
            total = self._total(None, where, wparams, rows, limit, offset)
            return SearchOutcome(self._hits(rows, tokens), total=total)

        # 认同义词：exact 不读词表；一个词组单元都没认出
        # （含词表为空）就照下面原来的走
        if not exact:
            units = segment(tokens, load_lexicon(self.conn))
            if any(isinstance(u, PhraseUnit) for u in units):
                return self._search_units(units, where, wparams, limit, offset)

        # 去重保序：jieba cut_for_search 常同时产出母子词
        uniq = list(dict.fromkeys(tokens))
        # 停用词与单字不参与 AND：它们让多词查询无意义地打空（「crm 的库表」
        # 不该因为一个「的」就降级），也不进 dropped 展示——用户不关心虚词。
        # 整串查询全是虚词时退回原词照查，别让搜索变空。
        usable = [t for t in uniq if len(t) >= 2 and t.lower() not in load_stopwords()]
        if not usable:
            usable = uniq
        try:
            rows = self._select(_match_expr(usable), where, wparams, limit, offset)
            match, dropped = "all", ()
            # 这一页空有两种成因：真的没命中，和**翻页翻过了头**。只有前者才
            # 该降级——后者降级等于翻一页就换了检索口径。判定用
            # offset=0 探一条，不受本页 offset 影响。
            if not rows and not self._select(_match_expr(usable), where, wparams, 1, 0):
                rows, match, dropped = self._relax(usable, where, wparams, limit, offset)
            kept = [t for t in usable if t not in dropped]
            final = _or_expr(usable) if match == "any" else _match_expr(kept)
            total = self._total(final, where, wparams, rows, limit, offset)
        except sqlite3.OperationalError:
            # 用户输入被 FTS5 当成语法时不该 500，返回空结果
            return SearchOutcome([])
        # 高亮只认真正参与了匹配的词：降级删掉的词不在命中口径里。
        return SearchOutcome(self._hits(rows, usable), match, dropped, tuple(kept), total=total)

    def _search_units(
        self,
        units: Sequence[Unit],
        where: str,
        wparams: list[Any],
        limit: int,
        offset: int,
    ) -> SearchOutcome:
        """查询里认出了词组单元。

        原词命中（匹配 E0）与同义词命中（匹配 E1、不匹配 E0）排成与每页条数无关的固定全序；
        E1 打空按单元降级；摘要与高亮多给词组单元里各词的串。
        """
        units = _usable_units(units)
        # 摘要的字面词：过滤后的全部普通单元，含被降级删掉的（与旧路径把 usable 整个交进去一致）
        strict = [u.token for u in units if isinstance(u, PlainUnit)]
        try:
            kept, match, dropped = self._narrow_units(units, where, wparams)
            e0, e1 = _unit_match(kept)
            synonym_count = 0
            if match == "any":
                # 走到这一步说明每个单元都打空，结果必然为空：不分两段、不标同义词命中
                final = " OR ".join(unit_exprs(u)[1] for u in units)
                rows = self._select(final, where, wparams, limit, offset)
                via = [False] * len(rows)
            elif (final := e1) == e0:  # 留下的词组单元都没有词可带
                rows = self._select(e0, where, wparams, limit, offset)
                via = [False] * len(rows)
            else:
                rows = self._select_ranked(e0, e1, where, wparams, limit, offset)
                via = [bool(r["via"]) for r in rows]
                synonym_count = self._match_count(e1, where + _NOT_ORIGINAL, [*wparams, e0])
            total = self._total(final, where, wparams, rows, limit, offset)
        except sqlite3.OperationalError:
            # 与旧路径一致：FTS5 认不了的输入不该 500，返回空结果
            return SearchOutcome([])

        phrases = [u for u in kept if isinstance(u, PhraseUnit)]
        loose = tuple(
            dict.fromkeys(s for u in phrases for t in (u.typed, *u.others) for s in display_strings(t))
        )
        terms = tuple(dict.fromkeys([*(u.token for u in kept if isinstance(u, PlainUnit)), *loose]))
        # any 时一个单元都没删，照样报出带上了哪些词——零命中也告诉人「同义词也试过了」
        expanded = tuple(
            Expansion(u.typed.text, tuple(t.text for t in u.others)) for u in phrases if u.others
        )
        hits = self._unit_hits(rows, strict, loose, via)
        return SearchOutcome(hits, match, dropped, terms, expanded, synonym_count, total)

    def _narrow_units(
        self, units: list[Unit], where: str, wparams: list[Any]
    ) -> tuple[list[Unit], str, tuple[str, ...]]:
        """定这次的匹配口径：(留下的单元, match, dropped)。

        E1 有命中就是 ``all``——哪怕 E0 一条没有、全靠同义词。打空了走降级阶梯，
        规则同 ``_relax``，单位换成单元：频次 = 单元的 E1 项在同一段 WHERE 下的命中篇数，频次 0
        的先删、其余升序，删一个用剩下的重拼 E1 探一次。探针都固定 ``offset=0``——这是查询级的
        判断，翻页不换口径。只剩一个仍空 → ``any``，留下的是全部单元。
        """
        if self._select(_unit_match(units)[1], where, wparams, 1, 0):
            return units, "all", ()
        freqs = {u: self._match_count(unit_exprs(u)[1], where, wparams) for u in units}
        victims = sorted(units, key=lambda u: (freqs[u] != 0, freqs[u]))
        kept = list(units)
        dropped: list[str] = []
        for victim in victims:
            if len(kept) <= 1:
                break
            kept.remove(victim)
            dropped.append(_said(victim))
            if self._select(_unit_match(kept)[1], where, wparams, 1, 0):
                return kept, "subset", tuple(dropped)
        return units, "any", ()

    def _select_ranked(
        self,
        e0: str,
        e1: str,
        where: str,
        wparams: list[Any],
        limit: int,
        offset: int,
    ) -> list[sqlite3.Row]:
        """两段按固定全序取一页：原词命中前 ``HEAD_SLOTS`` 条、同义词命中前
        ``SYNONYM_SLOTS`` 条、原词命中其余、同义词命中其余。段内各按自己的表达式算相关度，平分按
        路径——全序与 ``limit`` / ``offset`` 无关。行里多一列 ``via``：0 原词命中、1 同义词命中。"""
        sql = (
            "WITH o AS ("
            " SELECT d.id AS id, bm25(doc_fts, 10.0, 1.0) AS score, d.path AS path"
            " FROM doc_fts JOIN doc d ON d.id = doc_fts.rowid"
            f" WHERE doc_fts MATCH ? AND {where}"
            "), s AS ("
            " SELECT d.id AS id, bm25(doc_fts, 10.0, 1.0) AS score, d.path AS path"
            " FROM doc_fts JOIN doc d ON d.id = doc_fts.rowid"
            f" WHERE doc_fts MATCH ? AND {where}{_NOT_ORIGINAL}"
            "), r AS ("
            " SELECT id, score, 0 AS via, row_number() OVER (ORDER BY score, path) AS rn FROM o"
            " UNION ALL"
            " SELECT id, score, 1 AS via, row_number() OVER (ORDER BY score, path) AS rn FROM s"
            ") "
            + self._COLS
            + "r.score AS score, r.via AS via "
            "FROM r JOIN doc d ON d.id = r.id "
            "ORDER BY CASE WHEN r.via = 0 AND r.rn <= ? THEN 0 WHEN r.via = 1 AND r.rn <= ? THEN 1 "
            "WHEN r.via = 0 THEN 2 ELSE 3 END, r.rn "
            "LIMIT ? OFFSET ?"
        )
        params = [e0, *wparams, e1, *wparams, e0, HEAD_SLOTS, SYNONYM_SLOTS, limit, offset]
        return self.conn.execute(sql, params).fetchall()

    def _match_count(self, match_expr: str, where: str, wparams: list[Any]) -> int:
        """命中 ``match_expr`` 的篇数，条件是同一段 WHERE（单元的频次、同义词命中的总数都用它）。"""
        row = self.conn.execute(
            "SELECT count(*) FROM doc_fts JOIN doc d ON d.id = doc_fts.rowid "
            f"WHERE doc_fts MATCH ? AND {where}",
            [match_expr, *wparams],
        ).fetchone()
        return int(row[0])

    def _total(
        self,
        match_expr: str | None,
        where: str,
        wparams: list[Any],
        rows: list[sqlite3.Row],
        limit: int,
        offset: int,
    ) -> int:
        """一共命中多少篇。这一页没装满（且没翻过头）时数得出来，不必再查一次。"""
        if len(rows) < limit and (rows or offset == 0):
            return offset + len(rows)
        if match_expr is None:
            return int(self.conn.execute(f"SELECT count(*) FROM doc d WHERE {where}", wparams).fetchone()[0])
        return self._match_count(match_expr, where, wparams)

    def _unit_hits(
        self,
        rows: list[sqlite3.Row],
        strict: Sequence[str],
        loose: Sequence[str],
        via: Sequence[bool],
    ) -> list[SearchHit]:
        """同 ``_hits``，多两样：摘要也按词表带出来的串定位，标出同义词命中。"""
        return [
            SearchHit(
                doc_id=r["id"],
                basename=r["basename"],
                title=r["title"],
                zone=r["zone"],
                service=r["service"],
                snippet=make_context_snippet(r["body"], strict, loose=loose),
                score=float(r["score"]),
                provenance=from_doc_row(r, today=self.today),
                via_synonym=v,
            )
            for r, v in zip(rows, via, strict=True)
        ]

    def _where(
        self,
        dirs: Sequence[str] | None,
        zone: str | None,
        service: str | None,
        evidence: str | None,
        stale_before: str | None,
        tag: str | None,
    ) -> tuple[str, list[Any]]:
        """主查询、降级重查、DF 统计共用这一段 WHERE——一处拼，处处同。"""
        # 与 query.docs.scope_clause 同一条硬条件
        where = ["d.visibility = 'public'"]
        params: list[Any] = []
        if dirs is not None:
            where.append("d.dir IN (" + ", ".join("?" * len(dirs)) + ")")
            params.extend(sorted(dirs))
        if zone:
            # zone 只是展示分面，它收窄结果、但不放宽可见范围
            where.append("d.zone = ?")
            params.append(zone)
        if service:
            where.append("d.service = ?")
            params.append(service)
        if evidence:
            where.append("d.evidence_cat = ?")
            params.append(evidence)
        if stale_before:
            where.append("(d.updated IS NULL OR d.updated < ?)")
            params.append(stale_before)
        if tag:
            # 与 zone 同理：标签是展示分面，收窄结果、不放宽可见范围
            where.append("d.id IN (SELECT doc FROM doc_tag WHERE tag = ?)")
            params.append(tag)
        return " AND ".join(where), params

    def _select(
        self,
        match_expr: str | None,
        where: str,
        wparams: list[Any],
        limit: int,
        offset: int,
        *,
        by_recency: bool = False,
    ) -> list[sqlite3.Row]:
        if match_expr:
            sql = (
                self._COLS + "bm25(doc_fts, 10.0, 1.0) AS score "
                "FROM doc_fts JOIN doc d ON d.id = doc_fts.rowid "
                f"WHERE doc_fts MATCH ? AND {where} "
                "ORDER BY score, d.path LIMIT ? OFFSET ?"
            )
            params: list[Any] = [match_expr, *wparams, limit, offset]
        elif by_recency:
            sql = (
                self._COLS + "0.0 AS score FROM doc d "
                f"WHERE {where} "
                "ORDER BY d.updated DESC, d.path LIMIT ? OFFSET ?"
            )
            params = [*wparams, limit, offset]
        else:  # pragma: no cover —— by_recency=False 且无 MATCH 不该发生
            raise ValueError("无 MATCH 的查询必须显式选择排序方式")
        return self.conn.execute(sql, params).fetchall()

    def _count(self, token: str, where: str, wparams: list[Any]) -> int:
        """该 token 在**同一套 WHERE** 下的文档频次（DF 不许另拼条件）。"""
        row = self.conn.execute(
            "SELECT count(*) FROM doc_fts JOIN doc d ON d.id = doc_fts.rowid "
            f"WHERE doc_fts MATCH ? AND {where}",
            [_quoted(token), *wparams],
        ).fetchone()
        return int(row[0])

    def _relax(
        self,
        uniq: list[str],
        where: str,
        wparams: list[Any],
        limit: int,
        offset: int,
    ) -> tuple[list[sqlite3.Row], str, tuple[str, ...]]:
        """AND 打空后的确定性降级阶梯。

        删词顺序两段，都是「谁最可能是打空元凶谁先走」：

        1. DF=0 的词最先进——它把 AND 锁死且不携带任何可检索信息。
        2. 其余按 DF **升序**（罕见词先删）。任务书原想的是「删最高频」
           （高频=信息量低），但在领域库里频次是语料相对的、方向正好相反：
           这里的高频词恰恰是领域核心词（「库表」DF 574/821），是查询的主题；
           让 AND 打空的通常是与主题无关的罕见修饰词（「完全」「存在」）。
           先删罕见词，保住主题词，结果才对得上用户意图——实测「库表结构
           完全不存在的词xyz」在旧顺序下会丢掉「库表」、留下两条无关命中。

        删一个查一次，删到只剩一个词仍空 → 整体退 OR 兜底。
        """
        freqs = {t: self._count(t, where, wparams) for t in uniq}
        victims = sorted(uniq, key=lambda t: (freqs[t] != 0, freqs[t]))
        kept = list(uniq)
        dropped: list[str] = []
        for victim in victims:
            if len(kept) <= 1:
                break
            kept.remove(victim)
            dropped.append(victim)
            # 「删到这一步够不够」是查询级的判断，探针固定 offset=0；确定了
            # 口径再按调用方要的这一页取。否则降级结果的第二页会继续删词，
            # 同一个查询翻页翻出两套口径。
            if self._select(_match_expr(kept), where, wparams, 1, 0):
                rows = self._select(_match_expr(kept), where, wparams, limit, offset)
                return rows, "subset", tuple(dropped)
        rows = self._select(_or_expr(uniq), where, wparams, limit, offset)
        return rows, "any", ()

    def _hits(self, rows: list[sqlite3.Row], tokens: Sequence[str]) -> list[SearchHit]:
        return [
            SearchHit(
                doc_id=r["id"],
                basename=r["basename"],
                title=r["title"],
                zone=r["zone"],
                service=r["service"],
                snippet=make_context_snippet(r["body"], tokens),
                score=float(r["score"]),
                provenance=from_doc_row(r, today=self.today),
            )
            for r in rows
        ]
