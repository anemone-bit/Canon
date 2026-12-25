"""检索片段带上下文 + 确定性降级。


是纯函数（直接喂字符串）；用一个专门构造的水果库控制文档频次。

关于降级终点的一个推论（写在这里防止后人误改）：DF 按同一套 WHERE 现算时，
梯子删到只剩一个词仍打空，说明那个词 DF=0；而删词顺序保证留到最后的是
DF>0 的词里最低频的——它单词必命中。所以「match=any 且有结果」理论上
不可达，OR 是防御性的诚实兜底（真走到 OR 说明全部词都打空，结果必然为空）。
"""

from __future__ import annotations

import pytest

from canon.query.search import (
    SNIPPET_CAP_CHARS,
    Fts5SearchBackend,
    SearchOutcome,
    make_context_snippet,
    make_snippet,
)

# ── make_context_snippet ───────────────────────────────


def test_snippet_picks_the_section_richest_in_terms():
    body = (
        "# 标题\n"
        "这里只提到 alpha。\n"
        "## 甲节\n"
        "这里出现 alpha 和 beta 两个词。\n"
        "## 乙节\n"
        "这里只有 beta。\n"
    )
    s = make_context_snippet(body, ["alpha", "beta"])
    assert s.startswith("标题 > 甲节:")
    assert "两个词" in s
    assert "乙节" not in s


def test_snippet_ties_go_to_the_earlier_section():
    body = "# t\n## 甲\nbeta。\n## 乙\nbeta。\n"
    s = make_context_snippet(body, ["beta"])
    assert s.startswith("t > 甲:")


def test_snippet_expands_short_section_with_next_first():
    filler = "后文内容。" * 60  # 300 字符,并一段就过 min
    body = "# t\n## 短节\n命中词。\n## 下一节\n" + filler + "\n## 再下一节\n无关内容。"
    s = make_context_snippet(body, ["命中词"])
    assert "命中词" in s and "后文内容" in s
    assert "无关内容" not in s  # 够长就停,不多并
    assert len(s) <= SNIPPET_CAP_CHARS + 30  # 并整节,可越过 min 但不许破 cap


def test_snippet_expands_backwards_when_there_is_no_next():
    body = "# t\n## 前节\n" + "前文内容。" * 80 + "\n## 尾节\n命中词。"
    s = make_context_snippet(body, ["命中词"])
    assert "命中词" in s and "前文内容" in s


def test_text_borrowed_from_the_section_before_carries_its_own_heading():
    """冒号后面紧跟的就是面包屑那一节的字；从上一节补来的另写标题，不能算在这一节头上。"""
    body = "开头没有标题。\n# 手册\n\n## 退款\n三天到账。\n\n## 提现\n命中词，当天到账。\n"
    s = make_context_snippet(body, ["命中词"])
    assert s == "手册 > 提现:命中词，当天到账。 … 退款:三天到账。"
    middle = make_context_snippet(body + "\n## 充值\n实时到账。\n", ["命中词"])
    assert middle == "手册 > 提现:命中词，当天到账。 实时到账。 … 退款:三天到账。"


def test_snippet_windows_inside_an_overlong_section():
    body = "# t\n" + "铺垫。" * 200 + "命中词。" + "收尾。" * 200
    s = make_context_snippet(body, ["命中词"])
    assert s.startswith("t:")  # 面包屑在窗外面
    assert "命中词" in s
    assert s.endswith("…") and "…" in s
    assert len(s) <= SNIPPET_CAP_CHARS + 30


def test_snippet_prefixes_the_heading_breadcrumb():
    body = "# 顶层\n## 中层\n### 叶子\n命中词在这里。\n"
    s = make_context_snippet(body, ["命中词"])
    assert s.startswith("顶层 > 中层 > 叶子:")
    assert "命中词在这里" in s


def test_snippet_in_preamble_has_no_breadcrumb():
    s = make_context_snippet("前言直接命中词，没有标题。", ["命中词"])
    assert ">" not in s
    assert "命中词" in s


def test_snippet_locates_terms_inside_code_fences():
    """doc_fts 索引的是含代码的正文，词只出现在代码里也要能定位——定位不剥代码。"""
    body = "# t\n正文没有那个词。\n## 代码\n```python\nx = 命中词\n```\n"
    s = make_context_snippet(body, ["命中词"])
    assert "命中词" in s


def test_snippet_falls_back_to_make_snippet_when_no_term_found():
    body = "# t\n" + "正文内容。" * 60
    assert make_context_snippet(body, ["根本不存在"]) == make_snippet(body, ["根本不存在"])


def test_snippet_finds_a_term_typed_in_another_case():
    """全文索引不分大小写：搜 mysql 命中写着 MySQL 的文档，摘要就得落在那里，不能是文章开头。"""
    body = "# 手册\n" + "铺垫。" * 200 + "\n## 主从\n" + "说明。" * 200 + "先停 MySQL 再切换。" + "收尾。" * 200
    for term in ("mysql", "MYSQL", "MySQL"):
        s = make_context_snippet(body, [term])
        assert s.startswith("手册 > 主从:") and "MySQL" in s


def test_snippet_counts_terms_of_either_case_together():
    body = "# 甲\n只有 mysql。\n# 乙\nmysql 与 OAuth 都有。\n"
    assert make_context_snippet(body, ["mysql", "oauth"]).startswith("乙:")


def test_snippet_without_terms_keeps_head_behavior():
    body = "开头一段没有查询词的正文。"
    assert make_context_snippet(body, []) == make_snippet(body, [])


# ── 经检索出口 ──────────────────────────────────────────


def test_backend_returns_outcome_with_section_aware_snippet(indexed_mini):
    conn, _ = indexed_mini
    out = Fts5SearchBackend(conn).search("库表结构", dirs=["program/databases"])
    assert isinstance(out, SearchOutcome)
    (hit,) = out.hits
    assert hit.snippet.startswith("crm 库表结构:")  # 面包屑带小节
    assert "主档表" in hit.snippet  # 短节向邻节扩展的证据


def test_backend_tag_browse_keeps_working(indexed_mini):
    import json

    from canon.parse.tags import rebuild_tags

    conn, _ = indexed_mini
    conn.execute(
        "UPDATE doc SET frontmatter = ? WHERE path = ?",
        (json.dumps({"tags": ["team/crm"]}), "llm/services/crm.md"),
    )
    rebuild_tags(conn, "public")
    out = Fts5SearchBackend(conn).search(None, tag="team/crm")
    assert [h.basename for h in out.hits] == ["crm"]
    assert out.match == "all" and out.dropped == ()


# ── 确定性降级 ─────────────────────────────────────────

_FRUITS = {
    "apples/a1.md": "# 苹果一号\n正文提到苹果。\n",
    "apples/a2.md": "# 苹果二号\n正文提到苹果。\n",
    "apples/a3.md": "# 苹果三号\n正文提到苹果。\n",
    "bananas/b1.md": "# 香蕉一号\n正文提到香蕉。\n",
    "bananas/b2.md": "# 香蕉二号\n正文提到香蕉。\n",
    "bananas/b3.md": "# 香蕉三号\n正文提到香蕉。\n",
    "bananas/b4.md": "# 苹果混入\n这一篇混在隔壁目录里，只提到苹果。\n",
    # 用户案例形状的陪衬：一篇与主题无关、只含「修饰词」的杂记
    "filler/f1.md": "# 杂记\n完全稀罕的一句话。\n",
    "filler/f2.md": "# 语气\n这里有个的字眼。\n",
}


@pytest.fixture
def fruit_kb(conn, tmp_path):
    from canon.indexing.indexer import Indexer

    root = tmp_path / "kb"
    for rel, text in _FRUITS.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    Indexer(conn).full_rebuild(root, commit_sha="deadbeef")
    return conn


def test_all_terms_hit_stays_exact(fruit_kb):
    out = Fts5SearchBackend(fruit_kb).search("苹果", dirs=["apples"])
    assert out.match == "all"
    assert out.dropped == ()
    assert len(out.hits) == 3


def test_stopwords_and_single_chars_do_not_force_degradation(fruit_kb):
    """「的/了/单字」不该让多词查询无意义地打空——它们压根不进 AND。"""
    out = Fts5SearchBackend(fruit_kb).search("苹果 的")
    assert out.match == "all"
    assert out.dropped == ()
    assert {h.basename for h in out.hits} == {"a1", "a2", "a3", "b4"}


def test_a_pure_noise_query_still_searches_as_typed(fruit_kb):
    """整串查询全是停用词时退回原词照查，别让搜索变空。"""
    out = Fts5SearchBackend(fruit_kb).search("的")
    assert out.match == "all"
    assert {h.basename for h in out.hits} == {"f1", "f2"}


def test_the_topic_word_survives_while_prose_falls_first(fruit_kb):
    """用户案例的形状：主题词是领域高频词（苹果 DF=4），陪衬词罕见（完全/
    稀罕 DF=1）。AND 打空时先删罕见修饰词、保住主题——而不是反过来把
    「苹果」删掉、留下一条无关杂记。"""
    out = Fts5SearchBackend(fruit_kb).search("苹果 完全 稀罕")
    assert out.match == "subset"
    assert list(out.dropped) == ["完全", "稀罕"]
    assert {h.basename for h in out.hits} == {"a1", "a2", "a3", "b4"}


def test_ladder_drops_the_rarest_term_first(fruit_kb):
    out = Fts5SearchBackend(fruit_kb).search("苹果 香蕉")
    # 全库 DF：苹果=4、香蕉=3，都存在；AND 打空（没有同篇出现的），
    # 先删罕见的香蕉。领域库里高频=核心词汇=更可能是主题（见 _relax 注释）。
    assert out.match == "subset"
    assert list(out.dropped) == ["香蕉"]
    assert {h.basename for h in out.hits} == {"a1", "a2", "a3", "b4"}


def test_ladder_drops_absent_terms_before_rare_ones(fruit_kb):
    """DF=0 的词把 AND 锁死且不携带任何可检索信息——它比罕见词更该先删。"""
    out = Fts5SearchBackend(fruit_kb).search("苹果 香蕉 qqqzzz")
    assert out.match == "subset"
    assert list(out.dropped) == ["qqqzzz", "香蕉"]
    assert {h.basename for h in out.hits} == {"a1", "a2", "a3", "b4"}


def test_ladder_queries_the_final_single_word_before_or(conn, tmp_path):
    """删到只剩一个词时仍要查那一个词：DF>0 的单词必命中，subset 优于 OR。"""
    from canon.indexing.indexer import Indexer

    root = tmp_path / "kb2"
    (root / "d").mkdir(parents=True)
    (root / "d" / "one.md").write_text("# 甲文档\n提到甲词。\n", encoding="utf-8")
    (root / "d" / "two.md").write_text("# 乙文档\n提到乙词。\n", encoding="utf-8")
    Indexer(conn).full_rebuild(root, commit_sha="deadbeef")
    out = Fts5SearchBackend(conn).search("甲词 乙词")
    # 两词 DF 相同（各 1），删谁都会命中；按删除顺序，先删的 Victims 里轮到谁
    # 取决于稳定排序，但结果一定是 subset 且恰好一篇。
    assert out.match == "subset"
    assert len(out.hits) == 1
    assert out.dropped == ("甲词",) or out.dropped == ("乙词",)


def test_or_is_the_honest_terminal_when_every_word_misses(fruit_kb):
    out = Fts5SearchBackend(fruit_kb).search("qqqzzz zzzqqq")
    # 全部词 DF=0：删到剩一个仍空，退 OR 也空——match=any 标记「已放宽到任一」。
    assert out.match == "any"
    assert out.hits == []


def test_single_missing_token_reports_any(fruit_kb):
    out = Fts5SearchBackend(fruit_kb).search("qqqzzz")
    assert out.match == "any"
    assert out.hits == []


def test_document_frequency_respects_the_directory_scope(fruit_kb):
    """DF 必须按同一套 WHERE 现算：全局升序会先删罕见的香蕉(3<4)；
    bananas 目录内 DF 是苹果(1)<香蕉(3)，该先删苹果、留下香蕉那三篇。
    删的词不同，正说明 DF 用的是目录内的口径。"""
    out = Fts5SearchBackend(fruit_kb).search("苹果 香蕉", dirs=["bananas"])
    assert out.match == "subset"
    assert list(out.dropped) == ["苹果"]
    assert {h.basename for h in out.hits} == {"b1", "b2", "b3"}


def test_empty_scope_short_circuits_before_the_ladder(fruit_kb):
    """dirs=() 是「可见集合为空」——早退,不进降级,不与「没命中」混同。"""
    out = Fts5SearchBackend(fruit_kb).search("苹果 香蕉", dirs=[])
    assert out.hits == []
    assert out.match == "all" and out.dropped == ()


def test_restricted_viewer_ladder_does_not_leak(conn, tmp_path):
    """降级的每一步都在 viewer 自己的可见集合里——借降级也不能摸到越界文档。

    secret 目录那篇同时含香蕉与苹果（两个查询词都命中它）；
    只给 bananas 目录的 viewer 查同一串词，结果里绝不能出现它。
    """
    from canon.indexing.indexer import Indexer

    root = tmp_path / "kb3"
    for rel, text in {
        **_FRUITS,
        "secret/s.md": "# 机密果篮\n这里同时提到香蕉和苹果。\n",
    }.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    Indexer(conn).full_rebuild(root, commit_sha="deadbeef")
    out = Fts5SearchBackend(conn).search("苹果 香蕉 qqqzzz", dirs=["bananas"])
    names = {h.basename for h in out.hits}
    assert names <= {"b1", "b2", "b3", "b4"}
    assert "s" not in names


def test_fts_syntax_garbage_still_does_not_raise(fruit_kb):
    for q in ['苹果"', "苹果 AND", "*", "NEAR(", "苹果 OR NOT"]:
        Fts5SearchBackend(fruit_kb).search(q)  # 不抛异常即可


# ── 经三个出口 ──────────────────────────────────────────


def test_rest_search_response_carries_match_and_dropped(app_client):
    r = app_client.get("/api/search", params={"q": "库表结构"}).json()
    assert r["match"] == "all"
    assert r["dropped"] == []
    # AND 打空 → 降级后字段要说清发生了什么
    r2 = app_client.get("/api/search", params={"q": "库表结构 qqqzzz"}).json()
    assert r2["match"] == "subset"
    assert "qqqzzz" in r2["dropped"]
    assert r2["count"] == len(r2["results"]) > 0


def test_search_kb_carries_match_and_dropped(indexed_mini):
    from canon.agent.tools import search_kb
    from canon.identity.access import SINGLE_USER_VIEWER

    conn, _ = indexed_mini
    out = search_kb(conn, SINGLE_USER_VIEWER, "库表结构 qqqzzz")
    assert out["match"] == "subset"
    assert "qqqzzz" in out["dropped"]


def test_paging_past_the_end_does_not_degrade(fruit_kb):
    """翻页翻过头 ≠ AND 打空。

    「苹果 混入」精确命中恰好一篇 b4。请求第二页时 AND 依然打空——但那是
    翻过了头，不是没命中。旧实现把两者混同，于是第二页悄悄变成降级查询，
    返回的 a2 根本不含「混入」：翻一页就换了口径，还标成 subset。
    """
    be = Fts5SearchBackend(fruit_kb)
    exact = be.search("苹果 混入", limit=10, offset=0)
    assert [h.basename for h in exact.hits] == ["b4"]
    assert exact.match == "all"

    page2 = be.search("苹果 混入", limit=1, offset=1)
    assert page2.hits == []
    assert page2.match == "all" and page2.dropped == ()


def test_a_degraded_query_keeps_one_verdict_across_pages(fruit_kb):
    """降级一旦定了口径，翻页不得再改口径。

    「苹果 稀罕」打空后降级成只查「苹果」，命中四篇。第二页必须仍是同一个
    subset 口径、同一份 dropped——而不是在第二页上继续删词，让同一个查询
    翻出两套口径。梯子的「够不够」判定因此固定用 offset=0 探针。
    """
    be = Fts5SearchBackend(fruit_kb)
    page1 = be.search("苹果 稀罕", limit=2, offset=0)
    assert page1.match == "subset" and list(page1.dropped) == ["稀罕"]

    page2 = be.search("苹果 稀罕", limit=2, offset=2)
    assert page2.match == "subset" and list(page2.dropped) == ["稀罕"]

    got = [h.basename for h in page1.hits] + [h.basename for h in page2.hits]
    assert sorted(got) == ["a1", "a2", "a3", "b4"]


# ── 实际参与匹配的词（界面拿去做命中高亮） ──────────────


def test_outcome_terms_default_to_empty():
    """纯增量：不传 terms 的构造方式（MCP、站内 agent、老测试）照旧能用。"""
    assert SearchOutcome([]).terms == ()


def test_exact_match_terms_are_the_usable_words(fruit_kb):
    out = Fts5SearchBackend(fruit_kb).search("苹果", dirs=["apples"])
    assert out.terms == ("苹果",)


def test_stopwords_and_single_chars_are_not_terms(fruit_kb):
    """「的」本来就不参与 AND（见上面的降级测试），也就不该被高亮。"""
    out = Fts5SearchBackend(fruit_kb).search("苹果 的")
    assert out.terms == ("苹果",)


def test_subset_terms_leave_out_the_dropped_words(fruit_kb):
    out = Fts5SearchBackend(fruit_kb).search("苹果 完全 稀罕")
    assert out.match == "subset"
    assert out.terms == ("苹果",)
    assert not set(out.terms) & set(out.dropped)


def test_any_keeps_every_usable_word(fruit_kb):
    out = Fts5SearchBackend(fruit_kb).search("qqqzzz zzzqqq")
    assert out.match == "any"
    assert set(out.terms) == {"qqqzzz", "zzzqqq"}


def test_tag_browse_has_no_terms(indexed_mini):
    import json

    from canon.parse.tags import rebuild_tags

    conn, _ = indexed_mini
    conn.execute(
        "UPDATE doc SET frontmatter = ? WHERE path = ?",
        (json.dumps({"tags": ["team/crm"]}), "llm/services/crm.md"),
    )
    rebuild_tags(conn, "public")
    out = Fts5SearchBackend(conn).search(None, tag="team/crm")
    assert out.hits
    assert out.terms == ()


def test_rest_search_response_carries_terms(app_client):
    """响应带 terms，且 subset 口径下 terms 不含 dropped 里的词。"""
    r = app_client.get("/api/search", params={"q": "库表结构"}).json()
    assert r["terms"]
    assert all(isinstance(t, str) for t in r["terms"])
    r2 = app_client.get("/api/search", params={"q": "库表结构 qqqzzz"}).json()
    assert r2["match"] == "subset"
    assert "qqqzzz" in r2["dropped"]
    assert r2["terms"]
    assert not set(r2["terms"]) & set(r2["dropped"])


def test_rest_tag_only_search_has_empty_terms(app_client):
    r = app_client.get("/api/search", params={"tag": "fm/no-such-tag"}).json()
    assert r["terms"] == []
