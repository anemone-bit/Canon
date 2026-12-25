"""目录级词频。"""

from __future__ import annotations

from synonym_helpers import doc, make_kb, reindex

from canon.indexing.passes import count_terms, store_terms
from canon.parse.terms import load_stopwords


def test_stopwords_cover_the_obvious_noise():
    words = load_stopwords()
    for w in ("的", "了", "是", "the", "and"):
        assert w in words


def test_terms_are_counted_per_directory(indexed_mini):
    conn, _ = indexed_mini
    rows = conn.execute(
        "SELECT dir, zone, visibility, term, n, docs FROM dir_term "
        "WHERE dir = 'llm/services' ORDER BY n DESC"
    ).fetchall()
    assert rows, "llm/services 目录应当有词"
    assert rows[0]["visibility"] == "public"
    assert rows[0]["zone"] == "llm/services"
    assert all(r["n"] >= r["docs"] for r in rows), "总频次不可能小于出现文档数"


def test_terms_drop_stopwords_and_single_chars(indexed_mini):
    conn, _ = indexed_mini
    terms = {r["term"] for r in conn.execute("SELECT term FROM dir_term")}
    assert terms and "的" not in terms
    assert not any(len(t) == 1 for t in terms), "单字不进词云"
    assert not any(t.isdigit() for t in terms), "纯数字不进词云"


def test_storing_the_same_terms_again_replaces_them(conn):
    rows = count_terms([("llm", "llm", "订单 支付"), ("guide", "guide", "订单")])
    for _ in range(2):
        store_terms(conn, "public", rows, dirs=None)
        assert conn.execute("SELECT count(*) FROM dir_term").fetchone()[0] == 3


def test_top_n_cap_per_dir():
    rows = count_terms([("a", "a", "订单 订单 支付 退款 对账"), ("b", "b", "订单")], top_n=3)
    assert [r[0] for r in rows] == ["a", "a", "a", "b"]
    assert rows[0] == ("a", "a", "订单", 2, 1), "留下的是出现最多的"


def test_terms_merge_case_variants():
    """同一个词的不同大小写写法归并成一行；展示用的是出现次数最多的那种写法，出现在几篇里也只算一次。"""
    assert count_terms([("llm/services", "llm", "CRM CRM crm")]) == [("llm/services", "llm", "CRM", 3, 1)]


def test_terms_drop_percentages_and_escaped_urls(conn, tmp_path):
    """「50%」和网址里转义过的中文（``%E6%8E%A5``）搜得到，但不是主题词。"""
    reindex(conn, make_kb(tmp_path, {"a.md": doc(
        "占比", "库存占比 50%，见 [说明](https://example.com/%E6%8E%A5%E5%8F%A3)。")}))
    terms = {r["term"] for r in conn.execute("SELECT term FROM dir_term")}
    assert "库存" in terms and "example" in terms
    assert not [t for t in terms if "%" in t]
