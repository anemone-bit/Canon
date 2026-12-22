"""检索同义词表的查询侧纯逻辑：
读词表进内存、在分词结果上认词、拼 FTS5 表达式片段、给摘要与高亮的串。"""

from __future__ import annotations

import sqlite3

import pytest
from synonym_helpers import LEXICON_PATH, lexicon_doc, make_kb, reindex

from canon.core.db import connect, init_schema
from canon.parse.synonyms import Term, term_tokens
from canon.parse.tokenizer import query_tokens
from canon.query import synonyms
from canon.query.synonyms import (
    EMPTY,
    PhraseUnit,
    PlainUnit,
    display_strings,
    load_lexicon,
    phrase,
    segment,
    unit_exprs,
)

ROWS = ("| 信用金 | credit | |", "| 付款、存款、充值 | deposit | |", "| KYC、实名认证 | | |",
        "| IB、渠道合作方 | | |", "| 用户分组、user group | AG | |", "| 账户 | | |", "| 固定套餐用户 | | |")


@pytest.fixture
def lex(conn, tmp_path):
    reindex(conn, make_kb(tmp_path, {LEXICON_PATH: lexicon_doc(*ROWS)}))
    return load_lexicon(conn)


def typed(units): return [u.typed.text for u in units if isinstance(u, PhraseUnit)]


def test_load_is_empty_before_indexing_and_without_the_table(conn, tmp_path):
    assert load_lexicon(conn) is EMPTY                       # 没索引过：meta 里没有 rev
    reindex(conn, make_kb(tmp_path, {LEXICON_PATH: lexicon_doc("| 付款、存款 | | |")}))
    conn.execute("DROP TABLE synonym_term")                  # rev 还在、表没了
    assert load_lexicon(conn) is EMPTY                       # Review Focus 2：不抛


def test_load_follows_the_rev_not_a_stale_cache(conn, tmp_path):     # Review Focus 3
    kb = make_kb(tmp_path, {LEXICON_PATH: lexicon_doc("| 付款、存款 | | |")})
    reindex(conn, kb)
    assert typed(segment(["存款"], load_lexicon(conn))) == ["存款"]
    (kb / LEXICON_PATH).write_text(lexicon_doc("| 付款、充值 | | |"), encoding="utf-8")
    reindex(conn, kb)
    assert typed(segment(["存款"], load_lexicon(conn))) == []
    (kb / LEXICON_PATH).write_text(lexicon_doc("| 付款、存款 | | |"), encoding="utf-8")
    reindex(conn, kb)
    assert typed(segment(["存款"], load_lexicon(conn))) == ["存款"]


def test_a_table_read_while_the_rev_moved_is_used_but_not_cached(conn, tmp_path, monkeypatch):
    # 读 rev 与读整表之间索引器提交了新词表：读到的表不属于先读的那个 rev，不能记在它名下
    reindex(conn, make_kb(tmp_path, {LEXICON_PATH: lexicon_doc("| 付款、存款 | | |")}))
    revs = iter(["rev-a", "rev-b"])
    monkeypatch.setattr(synonyms, "get_meta", lambda c, key: next(revs))
    assert load_lexicon(conn)
    monkeypatch.setattr(synonyms, "get_meta", lambda c, key: "rev-a")
    conn.execute("DROP TABLE synonym_term")
    assert load_lexicon(conn) is EMPTY                       # 缓存里没有 rev-a：重读整表，表没了


def test_load_needs_no_write_lock(tmp_path):
    # 照 tests/test_read_path_no_write.py：一条连接 BEGIN IMMEDIATE 占着写锁，
    # 另一条 timeout=0.05 的连接 load_lexicon 立刻返回非空（要写锁的话 50 毫秒后就抛 database is locked）
    db = tmp_path / "index.db"
    c = connect(db)
    init_schema(c)
    reindex(c, make_kb(tmp_path, {LEXICON_PATH: lexicon_doc("| 付款、存款 | | |")}))
    c.close()

    writer = connect(db)
    writer.execute("BEGIN IMMEDIATE")
    reader = sqlite3.connect(db, timeout=0.05, isolation_level=None)
    reader.row_factory = sqlite3.Row
    try:
        assert load_lexicon(reader)
    finally:
        reader.close()
        writer.rollback()
        writer.close()


@pytest.mark.parametrize("query, expect", [
    ("信用金回收规则", ["信用金"]), ("信用金额", []), ("付款", ["付款"]), ("eKYC 流程", []),
    ("怎么申请成为IB", ["IB"]), ("user_group", ["user group"])])
def test_recognition_runs_on_tokens_not_on_the_raw_string(lex, query, expect):
    assert typed(segment(query_tokens(query), lex)) == expect


def test_longest_match_wins(lex):
    assert typed(segment(query_tokens("用户分组怎么配"), lex)) == ["用户分组"]


def test_matching_ignores_case_and_keeps_plain_tokens_as_typed(lex):
    units = segment(query_tokens("kyc 流程"), lex)
    assert typed(units) == ["KYC"] and [u.token for u in units if isinstance(u, PlainUnit)] == ["流程"]


def test_oneway_terms_are_not_entries(lex):
    assert typed(segment(["credit"], lex)) == [] and typed(segment(["AG"], lex)) == []


def test_others_are_the_rest_of_the_row_then_oneway(lex):
    (u,) = segment(["存款"], lex)
    assert [t.text for t in u.others] == ["付款", "充值", "deposit"]


def test_a_single_term_row_is_a_phrase_unit_without_others(lex):
    (u,) = [x for x in segment(query_tokens("固定套餐用户"), lex) if isinstance(x, PhraseUnit)]
    assert u.typed.text == "固定套餐用户" and u.others == ()


def test_a_repeated_term_is_one_unit_and_expansion_stops_after_six(conn, tmp_path):
    reindex(conn, make_kb(tmp_path, {LEXICON_PATH: lexicon_doc(*[f"| alpha{i}、beta{i} | | |" for i in range(7)])}))
    units = segment([f"alpha{i}" for i in range(7)] + ["alpha0"], load_lexicon(conn))
    assert len(units) == 7 and [bool(u.others) for u in units] == [True] * 6 + [False]


def test_single_term_rows_do_not_use_up_expansion_slots(conn, tmp_path):
    rows = ["| solo | | |"] + [f"| alpha{i}、beta{i} | | |" for i in range(6)]
    reindex(conn, make_kb(tmp_path, {LEXICON_PATH: lexicon_doc(*rows)}))
    units = segment(["solo"] + [f"alpha{i}" for i in range(6)], load_lexicon(conn))
    assert [bool(u.others) for u in units] == [False] + [True] * 6


def test_bare_punctuation_tokens_are_skipped_not_kept_as_units(lex):
    units = segment(["_", "付款", "--"], lex)
    assert typed(units) == ["付款"] and len(units) == 1


def test_phrase_and_unit_exprs():
    assert phrase(Term("信用金", ("信用", "金"))) == '"信用 金"'
    assert phrase(Term('a"b', ('a"b',))) == '"a""b"'
    assert unit_exprs(PlainUnit("流程")) == ('"流程"', '"流程"')
    u = PhraseUnit(Term("提现", ("提现",)), (Term("退款", ("退款",)), Term("code review", ("code", "review"))))
    assert unit_exprs(u) == ('"提现"', '("提现" OR "退款" OR "code review")')
    assert unit_exprs(PhraseUnit(Term("信用金", ("信用", "金")), ())) == ('"信用 金"', '"信用 金"')


def test_display_strings():
    assert display_strings(Term("信用金", ("信用", "金"))) == ("信用金",)
    assert display_strings(Term("user group", ("account", "group"))) == ("account", "group")
    assert display_strings(Term("C 端", ("c", "端"))) == ("C 端",)
    assert display_strings(Term("a b", ("a", "b"))) == ()


def test_symbol_terms_make_valid_match_expressions(conn):          # Review Focus 1
    for text in ("c++", ".net", "a.b-c", 'say "hi"', "c#"):
        conn.execute("SELECT count(*) FROM doc_fts WHERE doc_fts MATCH ?", (phrase(Term(text, term_tokens(text))),)).fetchone()
