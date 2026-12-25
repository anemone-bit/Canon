"""检索认同义词：原词口径 E0 与扩展口径 E1 两个表达式、
原词在前、第 11–13 位留给同义词命中的固定全序、按单元降级、``exact`` 开关、摘要与高亮词。"""

from __future__ import annotations

import random
import sqlite3
import time

from synonym_helpers import LEXICON_PATH, doc, lexicon_doc, make_kb, reindex

from canon.core.db import connect, init_schema, set_meta
from canon.parse.terms import load_stopwords
from canon.parse.tokenizer import query_tokens
from canon.query.search import (
    SNIPPET_CAP_CHARS,
    Expansion,
    Fts5SearchBackend,
    _match_expr,
    _or_expr,
    _quoted,
    make_context_snippet,
    make_snippet,
)
from canon.query.synonyms import PlainUnit

LEX = lexicon_doc("| 付款、存款 | deposit | |", "| 提现、提款、取款 | withdrawal | |", "| 用户分组、user group | | |",
                  "| 信用金 | credit | |", "| 充值、topup | | |", "| c++、cpp | | |")


def ranked_docs():
    docs = {LEXICON_PATH: LEX}
    for i in range(1, 15): docs[f"a/o{i:02d}.md"] = doc(f"原词{i:02d}", "付款 " * i + "说明文字")     # 14 篇原词命中
    for i in range(1, 6):  docs[f"b/s{i:02d}.md"] = doc(f"同义{i:02d}", "deposit " * i + "说明文字")  # 5 篇只写 deposit
    for i in range(3):     docs[f"a/n{i}.md"] = doc(f"无关{i}", "别的内容 文档")
    return docs


def be_for(conn, tmp_path, docs): reindex(conn, make_kb(tmp_path, docs)); return Fts5SearchBackend(conn)
def names(out): return [h.basename for h in out.hits]


def test_originals_keep_their_top_ten_and_synonym_hits_take_slots_11_to_13(conn, tmp_path):
    be = be_for(conn, tmp_path, ranked_docs())
    out, base = be.search("付款", limit=50), be.search("付款", limit=50, exact=True)
    assert len(base.hits) == 14 and names(out)[:10] == names(base)[:10]
    assert [h.via_synonym for h in out.hits] == [False] * 10 + [True] * 3 + [False] * 4 + [True] * 2
    assert names(out)[13:17] == names(base)[10:14]
    assert out.match == "all" and out.dropped == () and out.synonym_count == 5
    assert out.expanded == (Expansion("付款", ("存款", "deposit")),)


def test_paging_and_page_size_do_not_change_the_order(conn, tmp_path):
    be = be_for(conn, tmp_path, ranked_docs()); full = names(be.search("付款", limit=50))
    assert sum((names(be.search("付款", limit=4, offset=o)) for o in range(0, 20, 4)), []) == full
    assert names(be.search("付款", limit=7)) == full[:7]
    assert be.search("付款", limit=4, offset=8).synonym_count == 5          # 总数，不随页变
    assert {be.search("付款", limit=n, offset=o).total for n, o in ((4, 0), (4, 8), (50, 0))} == {19}


def test_few_originals_let_synonym_hits_move_up(conn, tmp_path):
    docs = {k: v for k, v in ranked_docs().items() if not k.startswith("a/o") or k <= "a/o04.md"}
    out = be_for(conn, tmp_path, docs).search("付款", limit=50)
    assert [h.via_synonym for h in out.hits] == [False] * 4 + [True] * 5


def test_only_synonym_hits_still_count_as_all_and_paging_past_the_end_is_not_degraded(conn, tmp_path):
    be = be_for(conn, tmp_path, {LEXICON_PATH: LEX, "a/x.md": doc("甲", "topup 到账"), "a/y.md": doc("乙", "topup 失败")})
    out = be.search("充值")
    assert out.match == "all" and [h.via_synonym for h in out.hits] == [True, True] and out.synonym_count == 2
    assert out.expanded == (Expansion("充值", ("topup",)),)
    past = be.search("充值", offset=100)                                     # Review Focus 4
    assert past.hits == [] and past.match == "all" and past.dropped == ()


def test_multi_token_terms_match_as_a_phrase_and_latin_phrases_reach_snake_case(conn, tmp_path):
    be = be_for(conn, tmp_path, {LEXICON_PATH: LEX, "a/a.md": doc("甲", "用户分组配置说明"),
        "a/b.md": doc("乙", "用户开立之后，过了很久，再做分组"), "a/c.md": doc("丙", "字段 user_group 的含义")})
    out = be.search("用户分组")
    assert [(h.basename, h.via_synonym) for h in out.hits] == [("a", False), ("c", True)]
    assert set(names(be.search("用户分组", exact=True))) == {"a", "b"}


def test_oneway_is_carried_but_does_not_carry_back(conn, tmp_path):
    be = be_for(conn, tmp_path, {LEXICON_PATH: LEX, "a/d.md": doc("丁", "信用金回收"), "a/e.md": doc("戊", "credit limit")})
    assert [(h.basename, h.via_synonym) for h in be.search("信用金").hits] == [("d", False), ("e", True)]
    back = be.search("credit")
    assert names(back) == ["e"] and back.expanded == () and back.synonym_count == 0


def test_plain_tokens_are_still_filtered_and_anded(conn, tmp_path):
    be = be_for(conn, tmp_path, {LEXICON_PATH: LEX, "a/f.md": doc("己", "withdrawal 申请进入审核队列"),
        "a/g.md": doc("庚", "withdrawal 手续费"), "a/h.md": doc("辛", "提现需要审核")})
    out = be.search("提现 的 审核")
    assert [(h.basename, h.via_synonym) for h in out.hits] == [("h", False), ("f", True)]
    assert out.match == "all" and out.dropped == () and "的" not in out.terms


def test_degradation_drops_whole_units_in_the_users_words(conn, tmp_path):
    be = be_for(conn, tmp_path, {LEXICON_PATH: LEX, "a/h.md": doc("辛", "提现需要审核"), "a/x.md": doc("甲", "退款审核流程")})
    out = be.search("提现 qqqzzz")
    assert out.match == "subset" and out.dropped == ("qqqzzz",) and names(out) == ["h"]
    assert out.expanded == (Expansion("提现", ("提款", "取款", "withdrawal")),)
    out = be.search("退款 信用金")                                           # 库里没有 信用金 / credit
    assert out.match == "subset" and out.dropped == ("信用金",) and names(out) == ["x"]
    assert out.expanded == () and out.terms == ("退款",)


def test_nothing_anywhere_still_reports_what_was_tried(conn, tmp_path):
    be = be_for(conn, tmp_path, {LEXICON_PATH: LEX, "a/x.md": doc("甲", "退款审核流程")})
    out = be.search("信用金")                                                # 只有一个单元、零命中 → any
    assert out.hits == [] and out.match == "any" and out.synonym_count == 0
    assert out.expanded == (Expansion("信用金", ("credit",)),) and set(out.terms) == {"信用金", "credit"}


def test_a_term_without_synonyms_rides_along_as_a_plain_phrase(conn, tmp_path):
    lex = lexicon_doc("| 付款、存款 | deposit | |", "| 固定套餐用户 | | |")
    be = be_for(conn, tmp_path, {LEXICON_PATH: lex, "a/p.md": doc("甲", "固定套餐用户的付款规则"),
        "a/q.md": doc("乙", "固定套餐用户支持 deposit"), "a/r.md": doc("丙", "固定额度的说明，套餐另选，用户自己定，然后付款")})   # r：五个 token 都在，但不相邻
    out = be.search("固定套餐用户 付款")
    assert [(h.basename, h.via_synonym) for h in out.hits] == [("p", False), ("q", True)]
    assert out.expanded == (Expansion("付款", ("存款", "deposit")),) and out.match == "all"
    assert set(names(be.search("固定套餐用户 付款", exact=True))) == {"p", "r"}             # 散词 AND 才会带出 r


def test_exact_and_unrecognized_queries_equal_the_empty_lexicon_result(conn, tmp_path):
    be = be_for(conn, tmp_path, ranked_docs())
    queries = ["付款", "付款 文字", "别的内容", "deposit 说明文字", "qqqzzz 文档"]   # 「说明」「文档」「内容」是停用词
    with_exact = [be.search(q, limit=50, exact=True) for q in queries]
    plain = be.search("别的内容 文档", limit=50)                              # 不含词表里的词
    conn.execute("DELETE FROM synonym_term"); set_meta(conn, "synonym_rev", "")
    assert [be.search(q, limit=50) for q in queries] == with_exact
    assert be.search("别的内容 文档", limit=50) == plain
    assert all(o.expanded == () and o.synonym_count == 0 and not any(h.via_synonym for h in o.hits) for o in with_exact)


def test_exact_tag_browsing_and_empty_scope_never_read_the_lexicon(conn, tmp_path, monkeypatch):
    be = be_for(conn, tmp_path, ranked_docs())
    monkeypatch.setattr("canon.query.search.load_lexicon", lambda conn: 1 / 0)
    assert be.search("付款", exact=True).hits and be.search("付款", dirs=()).hits == []
    be.search(None, tag="随便")                                              # 只按标签浏览也不读


def test_a_missing_lexicon_table_means_no_expansion_not_an_error(conn, tmp_path):        # Review Focus 2
    be = be_for(conn, tmp_path, ranked_docs()); base = be.search("付款", limit=50, exact=True)
    conn.execute("DROP TABLE synonym_term")
    assert be.search("付款", limit=50) == base


def test_the_wall_holds_for_synonym_hits(conn, tmp_path):
    be = be_for(conn, tmp_path, ranked_docs())
    out = be.search("付款", dirs=["a"], limit=50)
    assert len(out.hits) == 14 and out.synonym_count == 0 and not any(h.via_synonym for h in out.hits)
    out = be.search("付款", dirs=["b"], limit=50)
    assert len(out.hits) == 5 and out.synonym_count == 5 and out.match == "all"
    empty = be.search("付款", dirs=())
    assert empty.hits == [] and empty.expanded == ()


def test_filters_narrow_both_segments(conn, tmp_path):
    fm = "---\nservice: fin\n---\n"
    be = be_for(conn, tmp_path, {LEXICON_PATH: LEX, "a/o1.md": fm + doc("甲", "付款"), "a/o2.md": doc("乙", "付款"),
                                 "a/s1.md": fm + doc("丙", "deposit"), "a/s2.md": doc("丁", "deposit")})
    out = be.search("付款", service="fin")
    assert [(h.basename, h.via_synonym) for h in out.hits] == [("o1", False), ("s1", True)] and out.synonym_count == 1


def test_the_lexicon_document_never_shows_up_for_its_own_words(conn, tmp_path):
    be = be_for(conn, tmp_path, ranked_docs())
    for q in ("存款", "deposit", "付款", "用户分组"):
        assert "00-检索同义词表" not in names(be.search(q, limit=50))
    assert names(be.search("检索同义词表")) == ["00-检索同义词表"]


def test_snippet_lands_on_the_synonym_whatever_its_case(conn, tmp_path):
    body = "## 概述\n\n这里讲流程。\n\n## 申请\n\nWithdrawal 申请要先过审。\n"
    (hit,) = be_for(conn, tmp_path, {LEXICON_PATH: LEX, "a/w.md": doc("操作手册", body)}).search("提现").hits
    assert hit.via_synonym and hit.snippet.startswith("操作手册 > 申请:") and "Withdrawal" in hit.snippet


def test_loose_needles_need_word_boundaries_for_latin():
    body = "# A\n\nattribute 列表\n\n# B\n\n成为 IB 的条件\n"
    assert make_context_snippet(body, [], loose=["ib"]).startswith("B:")
    assert make_context_snippet("# A\n\n字段 user_group 的含义\n", [], loose=["account", "group"]).startswith("A:")


def test_loose_opens_the_window_on_a_late_hit_in_a_long_section():
    body = "# 概述\n\n短短一句。\n\n# 长节\n\n" + "填充的说明文字。" * 150 + "这里写 Deposit 的规则。" + "后面还有。" * 60 + "\n"
    out = make_context_snippet(body, [], loose=["deposit"])
    crumb, text = out.split(":", 1)
    assert crumb == "长节" and "Deposit" in text and text.startswith("…") and text.endswith("…")
    assert len(text.strip("…")) <= SNIPPET_CAP_CHARS
    assert make_context_snippet(body, ["规则"], loose=["deposit"]) == make_context_snippet(body, ["规则"])   # 开窗先找字面词


def test_loose_scores_count_distinct_strings_and_ties_go_to_the_earlier_hit():
    both = "# A\n\n存款 在这\n\n# B\n\n存款 与 deposit 都在\n"
    assert make_context_snippet(both, [], loose=["存款", "deposit"]).startswith("B:")          # 含得多的那节胜出
    tie = "# A\n\n存款 在这\n\n# B\n\ndeposit 在这\n"
    assert make_context_snippet(tie, [], loose=["存款", "deposit"]).startswith("A:")           # 一样多、节内位置也一样：靠前的节
    later = "# A\n\n前面先说几句 存款\n\n# B\n\ndeposit 在这\n"
    assert make_context_snippet(later, [], loose=["存款", "deposit"]).startswith("B:")         # 一样多：节内出现得早的胜出
    mixed = "# A\n\n存款 规则\n\n# B\n\n存款 与 Deposit\n"
    assert make_context_snippet(mixed, ["存款"], loose=["deposit"]).startswith("B:")           # 字面词与 loose 串一起计分


def test_loose_boundaries_apply_only_to_strings_without_han():
    for word in ("attribute", "distribution", "ib2", "2ib"):
        body = f"# A\n\n{word} 列表\n"
        assert make_context_snippet(body, [], loose=["ib"]) == make_snippet(body, [])          # 紧挨字母数字：不认
    for word in ("user_group", "User.", "(user)", "用户user"):
        assert make_context_snippet(f"# A\n\n别的\n\n# B\n\n{word} 说明\n", [], loose=["user"]).startswith("B:")
    assert make_context_snippet("# A\n\n别的\n\n# B\n\n预付款规则\n", [], loose=["付款"]).startswith("B:")   # 含汉字：不看边界
    assert make_context_snippet("# A\n\n别的\n\n# B\n\nxKYC认证y\n", [], loose=["kyc认证"]).startswith("B:")


def test_loose_and_strict_both_ignore_case():
    for word in ("Deposit", "DEPOSIT", "dEpOsIt"):
        body = f"# A\n\n别的\n\n# B\n\n{word} 规则\n"
        assert make_context_snippet(body, [], loose=["deposit"]).startswith("B:")
        assert make_context_snippet(body, [], loose=["DEPOSIT"]).startswith("B:")
        assert make_context_snippet(body, ["deposit"]).startswith("B:")


def test_loose_positions_survive_characters_whose_lowercase_is_longer():
    # İ 小写后是两个字：拿小写过的正文数位置会往后错，窗就开歪了；ı、ſ 在不分大小写的正则里等同 i、s
    body = "# 长节\n\n" + "İ" * 300 + " 说明 " + "填充" * 100 + " deposit 规则 " + "尾巴" * 200 + "\n"
    text = make_context_snippet(body, [], loose=["deposit"]).split(":", 1)[1]
    assert text.index("deposit") == 1 + SNIPPET_CAP_CHARS // 3
    assert make_context_snippet("# A\n\n别的\n\n# B\n\nıb 规则\n", [], loose=["ib"]).startswith("B:")
    assert make_context_snippet("# A\n\nſib 别的\n\n# B\n\nib 规则\n", [], loose=["ib"]).startswith("B:")


def test_strict_terms_prefer_the_spelling_typed():
    body = "# A\n\n开头 available\n\n# B\n\nAI 说明\n\n# C\n\nDeposit 说明\n"
    assert make_context_snippet(body, ["AI"]).startswith("B:")                              # 写法对得上就按写法找，不落在别的词里
    assert make_context_snippet(body, ["deposit"]).startswith("C:")                         # 对不上再不分大小写找
    assert make_context_snippet(body, ["DEPOSI"]) == make_snippet(body, [])                 # 那样找时不认半个词


def test_terms_carry_whole_cjk_terms_and_latin_tokens(conn, tmp_path):
    be = be_for(conn, tmp_path, {LEXICON_PATH: LEX, "a/a.md": doc("甲", "用户分组配置流程")})
    assert set(be.search("用户分组 流程").terms) == {"流程", "用户分组", "user", "group"}


def test_symbol_terms_in_a_query_do_not_error(conn, tmp_path):                 # Review Focus 1
    out = be_for(conn, tmp_path, {LEXICON_PATH: LEX, "a/x.md": doc("甲", "cpp 教程")}).search("c++ 教程")
    assert [(h.basename, h.via_synonym) for h in out.hits] == [("x", True)]


def test_expanded_search_needs_no_write_lock(tmp_path):
    """照 tests/test_read_path_no_write.py 的办法：另一条连接占着写锁（重建索引时的局面），用一条等锁只等
    50 毫秒的连接搜——要写锁的话就抛 database is locked，被搜索吞成空结果、或让读词表退成「没有词表」，
    同义词命中都会消失。"""
    db = tmp_path / "locked.db"
    c = connect(db)
    init_schema(c)
    reindex(c, make_kb(tmp_path, ranked_docs()))
    c.close()

    writer = connect(db)
    writer.execute("BEGIN IMMEDIATE")
    reader = sqlite3.connect(db, timeout=0.05, isolation_level=None)
    reader.row_factory = sqlite3.Row
    try:
        start = time.perf_counter()
        out = Fts5SearchBackend(reader).search("付款")
        elapsed = time.perf_counter() - start
    finally:
        reader.close()
        writer.rollback()
        writer.close()

    assert any(h.via_synonym for h in out.hits) and out.synonym_count == 5
    assert elapsed < 2, f"搜索等了 {elapsed:.1f} 秒写锁"


def test_new_helpers_agree_with_the_old_ones_on_plain_tokens(conn, tmp_path):
    """search.py 里三对近乎重复的函数（「旧路径一行不改」的代价）：只含普通 token 时新旧给的一样——
    防以后只改一边。旧路径的口径照 ``search()`` 的写法拼：AND 有命中是 all，否则交给 ``_relax``。"""
    rnd = random.Random(20261211)
    words = ["付款", "提现", "审核", "接口", "流程", "账户", "配置", "规则", "报表", "风控", "deposit", "withdrawal", "crm"]
    docs = {}
    for i in range(40):
        fm = "---\nservice: fin\n---\n" if i % 3 == 0 else ""
        docs[f"{'ab'[i % 2]}/d{i:02d}.md"] = fm + doc(f"文档{i:02d}", " ".join(rnd.sample(words, rnd.randint(2, 6))))
    be = be_for(conn, tmp_path, docs)
    queries = ["付款", "付款 审核", "提现 接口 流程", "账户 配置 规则 报表", "deposit crm", "付款 qqqzzz",
               "风控 报表 withdrawal 审核 接口", "qqqzzz xxxyyy", "crm 提现 qqqzzz 规则", "流程 的 规则",
               "withdrawal deposit 付款 提现 审核 风控"]
    seen = set()
    for q in queries:
        uniq = list(dict.fromkeys(query_tokens(q)))
        usable = [t for t in uniq if len(t) >= 2 and t.lower() not in load_stopwords()] or uniq
        for dirs, service in ((None, None), (["a"], None), (None, "fin"), (["b"], "fin")):
            where, wparams = be._where(dirs, None, service, None, None, None)
            hit = be._select(_match_expr(usable), where, wparams, 1, 0)
            old = ("all", ()) if hit else be._relax(usable, where, wparams, 20, 0)[1:]
            assert be._narrow_units([PlainUnit(t) for t in usable], where, wparams)[1:] == old, (q, dirs, service)
            seen.add(old[0])
            for t in usable:
                assert be._match_count(_quoted(t), where, wparams) == be._count(t, where, wparams), (t, dirs, service)
            rows = be._select(_or_expr(usable), where, wparams, 50, 0)
            assert be._unit_hits(rows, usable, (), [False] * len(rows)) == be._hits(rows, usable), (q, dirs, service)
    assert seen == {"all", "subset", "any"}                                     # 三种口径都走到了
