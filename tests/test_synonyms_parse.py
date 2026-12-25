"""检索同义词表的解析：纯函数，不碰库。"""

from __future__ import annotations

import time

from synonym_helpers import lexicon_doc

from canon.parse.synonyms import Parsed, parse_synonym_doc, prepare_synonyms, term_tokens


def texts(p): return [[t.text for t in g.equivalents] for g in p.groups]

def test_reads_only_tables_whose_first_header_is_等价词():
    body = ("# 词表\n\n| 词 | 解释 |\n|---|---|\n| 付款 | 别读我 |\n\n## 资金\n\n"
            "| 等价词 | 单向带上 | 说明 |\n|---|---|---|\n| 付款、存款，充值,deposit | | |\n| 信用金 | credit；CR | 太泛 |\n\n"
            "## 账户\n\n| 等价词 |\n|---|\n| `用户分组`; **user group** |\n| 固定套餐用户 |\n")
    p = parse_synonym_doc(body)
    assert texts(p) == [["付款", "存款", "充值", "deposit"], ["信用金"], ["用户分组", "user group"], ["固定套餐用户"]]
    assert [[t.text for t in g.oneway] for g in p.groups] == [[], ["credit", "CR"], [], []]
    assert [(g.table, g.row) for g in p.groups] == [(1, 1), (1, 2), (2, 1), (2, 2)]
    assert p.issues == ()

def test_term_tokens_follow_the_query_tokenizer_lowercased_without_bare_punctuation():
    assert term_tokens("信用金") == ("信用", "金")
    assert term_tokens("Code Review") == ("code", "review")
    assert term_tokens("user_group") == ("user", "group")
    assert term_tokens("——") == ()

def test_a_table_inside_a_code_fence_is_an_example_not_the_lexicon():
    assert parse_synonym_doc("```markdown\n| 等价词 |\n|---|\n| 付款、存款 |\n```\n").groups == ()

def test_a_term_claimed_by_an_earlier_row_is_dropped_from_the_later_row_only():
    p = parse_synonym_doc(lexicon_doc("| 付款、存款 | | |", "| 存款、Deposit、定存 | | |"))
    assert texts(p) == [["付款", "存款"], ["Deposit", "定存"]]
    assert [(i.table, i.row, i.term) for i in p.issues] == [(1, 2, "存款")]

def test_case_differences_are_the_same_term():
    p = parse_synonym_doc(lexicon_doc("| KYC、实名认证 | | |", "| kyc、身份验证 | | |"))
    assert texts(p) == [["KYC", "实名认证"], ["身份验证"]] and [i.term for i in p.issues] == ["kyc"]

def test_a_row_left_with_no_equivalents_is_dropped_whole():
    p = parse_synonym_doc(lexicon_doc("| ——、…… | credit | |", "| 付款 | | |"))
    assert texts(p) == [["付款"]] and (1, 1, "") in [(i.table, i.row, i.term) for i in p.issues]

def test_the_same_word_may_be_equivalent_in_one_row_and_oneway_in_another():
    p = parse_synonym_doc(lexicon_doc("| credit、额度 | | |", "| 信用金 | credit | |"))
    assert p.issues == () and [t.text for t in p.groups[1].oneway] == ["credit"]

def test_limits():
    many = "、".join(f"词{i:02d}甲" for i in range(13))
    p = parse_synonym_doc(lexicon_doc(f"| {many} | | |", f"| {'长' * 41}、付款 | | |"))
    assert len(p.groups[0].equivalents) == 12 and texts(p)[1] == ["付款"]
    assert len(p.issues) == 2
    rows = [f"| 独词{i:04d} | | |" for i in range(1001)]
    p = parse_synonym_doc(lexicon_doc(*rows))
    assert len(p.groups) == 1000 and [(i.row, i.term) for i in p.issues] == [(1001, "")]

def test_a_term_with_too_many_tokens_is_dropped():
    p = parse_synonym_doc(lexicon_doc("| a b c d e f g、付款 | | |"))
    assert texts(p) == [["付款"]] and [i.term for i in p.issues] == ["a b c d e f g"]

def test_empty_or_tableless_document_gives_no_groups():
    assert parse_synonym_doc("") == Parsed((), ()) and parse_synonym_doc("# 只有说明\n\n正文").groups == ()


NO_GROUPS = "没有读到任何一组词：要有一张表头第一格是「等价词」的表"

def issues(p): return [(i.table, i.row, i.term, i.problem) for i in p.issues]

def test_header_cells_are_trimmed_like_terms():
    for head in ("**等价词**", "`等价词`"):
        p = prepare_synonyms(f"| {head} | `单向带上` | **说明** |\n|---|---|---|\n| 付款、存款 | deposit | 随便 |\n")
        assert texts(p) == [["付款", "存款"]] and [t.text for t in p.groups[0].oneway] == ["deposit"] and p.issues == ()

def test_a_document_without_any_group_says_so_once():
    whole = [(0, 0, "", NO_GROUPS)]
    p = prepare_synonyms("# 检索同义词表\n\n| 同义词 | 单向带上 |\n|---|---|\n| 付款、存款 | |\n")
    assert p.groups == () and issues(p) == whole                             # 表头写成「同义词」：读不出
    assert issues(prepare_synonyms("# 检索同义词表\n")) == whole               # 空文档（只有标题）
    assert prepare_synonyms(None) == Parsed((), ())                          # 文档不存在：没有问题
    every_row_bad = prepare_synonyms(lexicon_doc("| ——、…… | | |"))         # 已经有别的问题：不再加这一条
    assert every_row_bad.groups == () and every_row_bad.issues and NO_GROUPS not in [i.problem for i in every_row_bad.issues]


def test_a_wide_gap_inside_a_term_does_not_stall_parsing():
    started = time.monotonic()
    p = parse_synonym_doc(lexicon_doc(f"| 付{' ' * 100_000}款、`** 存款 **` | | |"))
    assert texts(p) == [["存款"]] and len(p.issues) == 1
    assert time.monotonic() - started < 10
