import datetime

from canon.query.search import Fts5SearchBackend, make_snippet
from canon.parse.tokenizer import query_tokens, tokenize

TODAY = datetime.date(2026, 8, 28)


def test_tokenize_splits_chinese_and_keeps_ascii():
    out = tokenize("CRM 客服工单批量转移").split()
    assert "CRM" in out
    assert "客服" in out
    assert "批量" in out


def test_tokenize_is_stable_and_whitespace_free():
    assert tokenize("  crm \n 库表结构 ") == tokenize("crm 库表结构")
    assert "  " not in tokenize("crm   库表结构")


def test_query_tokens_drops_punctuation():
    assert query_tokens("crm，库表？") == ["crm", "库表"]


def test_search_finds_chinese_substring_terms(indexed_mini):
    conn, _ = indexed_mini
    hits = Fts5SearchBackend(conn).search("库表结构").hits
    # jieba 把查询切成「库表 / 结构」，两个词都出现的文档都算命中；
    # 标题命中的那篇靠 bm25 的 title 权重排在最前。
    assert hits[0].basename == "crm-库表结构"
    assert {h.basename for h in hits} == {"crm-库表结构", "crm-业务与数据流转"}


def test_search_matches_title_as_well_as_body(indexed_mini):
    conn, _ = indexed_mini
    hits = Fts5SearchBackend(conn).search("管理端界面地图").hits
    assert "crm-管理端界面地图" in {h.basename for h in hits}


def test_search_requires_all_terms(indexed_mini):
    """AND 仍是第一口径（虚词不参与）；打空不再直接给空——降级，但必须诚实标注。

    「库表结构 根本不存在的词」里的「不/的/词」是虚词，剔除后其余词全部
    同篇命中，所以是精确命中（all），不是降级——虚词不该把查询拖进降级。
    """
    conn, _ = indexed_mini
    be = Fts5SearchBackend(conn)
    exact = be.search("库表结构")
    assert exact.match == "all" and exact.hits
    prose = be.search("库表结构 根本不存在的词")
    assert prose.match == "all"
    assert prose.dropped == ()
    assert {h.basename for h in prose.hits} <= {h.basename for h in exact.hits}
    # 真打空才降级：删了哪些词必须说出去，且结果是原词命中的子集。
    out = be.search("库表结构 qqqzzz")
    assert out.match == "subset"
    assert "qqqzzz" in out.dropped
    assert out.hits
    assert {h.basename for h in out.hits} <= {h.basename for h in exact.hits}


def test_search_filters_by_directory(indexed_mini):
    conn, _ = indexed_mini
    be = Fts5SearchBackend(conn)
    assert be.search("crm", dirs=["program/databases"]).hits != []
    assert be.search("crm", dirs=["investigation_reports"]).hits == []


def test_empty_dir_set_means_nothing_not_everything(indexed_mini):
    """dirs=() 是「可见集合为空」，不是「不过滤」——混淆这两者就是一个绕墙的洞。"""
    conn, _ = indexed_mini
    be = Fts5SearchBackend(conn)
    assert be.search("crm", dirs=[]).hits == []
    assert be.search("crm", dirs=None).hits != []


def test_search_filters_by_service_and_evidence(indexed_mini):
    conn, _ = indexed_mini
    be = Fts5SearchBackend(conn)
    assert {h.basename for h in be.search("crm", service="crm").hits} >= {"crm-Customer"}
    assert be.search("crm", evidence="实库提取(自动)").hits != []
    assert be.search("crm", evidence="不存在的证据类别").hits == []


def test_search_stale_before_finds_outdated_docs(indexed_mini):
    conn, _ = indexed_mini
    hits = Fts5SearchBackend(conn).search("界面地图", stale_before="2026-01-01").hits
    assert [h.basename for h in hits] == ["crm-管理端界面地图"]


def test_every_hit_carries_provenance(indexed_mini):
    conn, _ = indexed_mini
    (hit,) = Fts5SearchBackend(conn, today=TODAY).search(
        "库表结构", dirs=["program/databases"]
    ).hits
    p = hit.provenance
    assert p.layer == "kb"
    assert p.verified is False, "实库提取(自动) 不算已核实"
    assert p.path == "program/databases/crm-库表结构.md"
    assert p.evidence == "实库提取(自动)——demo-db 直连"
    assert p.baseline_date == "2026-08-27"
    assert p.updated == "2026-08-27"
    assert p.commit_sha == "deadbeef"
    assert p.stale is False


def test_provenance_marks_verified_and_stale_correctly(indexed_mini):
    conn, _ = indexed_mini
    be = Fts5SearchBackend(conn, today=TODAY)
    (verified,) = be.search("业务与数据流转", dirs=["business_documentation/platform/crm"]).hits
    assert verified.provenance.verified is True
    assert verified.provenance.stale is False
    (old,) = be.search("管理端界面地图", dirs=["program/pages"]).hits
    assert old.provenance.verified is False
    assert old.provenance.stale is True


def test_hit_as_dict_nests_provenance_in_the_spec_shape(indexed_mini):
    conn, _ = indexed_mini
    (hit,) = Fts5SearchBackend(conn, today=TODAY).search(
        "库表结构", dirs=["program/databases"]
    ).hits
    d = hit.as_dict()
    assert set(d) == {
        "doc_id",
        "basename",
        "title",
        "zone",
        "service",
        "snippet",
        "score",
        "provenance",
        "via_synonym",
    }
    assert set(d["provenance"]) == {
        "layer",
        "verified",
        "path",
        "evidence",
        "baseline_date",
        "updated",
        "commit_sha",
        "stale",
    }


def test_search_returns_a_readable_snippet_from_the_original_body(indexed_mini):
    conn, _ = indexed_mini
    (hit,) = Fts5SearchBackend(conn).search("库表结构", dirs=["program/databases"]).hits
    assert "库表结构" in hit.snippet
    assert " 库 表 " not in hit.snippet


def test_search_limit_and_offset(indexed_mini):
    conn, _ = indexed_mini
    be = Fts5SearchBackend(conn)
    all_hits = be.search("crm", limit=50).hits
    assert len(all_hits) > 1
    assert be.search("crm", limit=1).hits == all_hits[:1]
    assert be.search("crm", limit=1, offset=1).hits == all_hits[1:2]


def test_search_with_empty_query_returns_nothing(indexed_mini):
    conn, _ = indexed_mini
    assert Fts5SearchBackend(conn).search("   ").hits == []


def test_search_does_not_choke_on_fts_syntax(indexed_mini):
    conn, _ = indexed_mini
    for q in ['crm"', "crm AND", "*", "NEAR(", "crm OR NOT"]:
        # 不抛异常即可
        assert isinstance(Fts5SearchBackend(conn).search(q).hits, list)


def test_make_snippet_centers_on_the_first_hit():
    body = "前言" * 200 + "关键词" + "后文" * 200
    s = make_snippet(body, ["关键词"], width=40)
    assert "关键词" in s
    assert len(s) <= 44
    assert s.startswith("…")


def test_make_snippet_falls_back_to_the_head_when_no_term_matches():
    assert make_snippet("abcdefghij", ["zzz"], width=5) == "abcde…"


def test_search_by_tag_without_query(indexed_mini):
    """只按标签浏览：没有 q 也要能出结果。"""
    import json

    from canon.parse.tags import rebuild_tags
    from canon.query.search import Fts5SearchBackend

    conn, _ = indexed_mini
    conn.execute(
        "UPDATE doc SET frontmatter = ? WHERE path = ?",
        (json.dumps({"tags": ["team/crm"]}), "llm/services/crm.md"),
    )
    rebuild_tags(conn, "public")
    hits = Fts5SearchBackend(conn).search(None, tag="team/crm").hits
    assert [h.basename for h in hits] == ["crm"]
    assert hits[0].snippet, "没有 q 时摘要取正文开头，不该是空串"
    assert Fts5SearchBackend(conn).search(None, tag="不存在的标签").hits == []


def test_search_with_neither_query_nor_tag_returns_nothing(indexed_mini):
    from canon.query.search import Fts5SearchBackend

    conn, _ = indexed_mini
    assert Fts5SearchBackend(conn).search(None).hits == []
    assert Fts5SearchBackend(conn).search("").hits == []


def test_tag_filter_empty_dirs_short_circuits(indexed_mini):
    """``dirs=()`` 是既有的「可见集合为空」早退分支——这条测的是那一段旧代码，
    不是 tag 子句本身；真正测 tag 子句参与 WHERE 的是下面那条
    ``..._nonempty_dirs_still_filters``。"""
    import json

    from canon.parse.tags import rebuild_tags
    from canon.query.search import Fts5SearchBackend

    conn, _ = indexed_mini
    conn.execute(
        "UPDATE doc SET frontmatter = ? WHERE path = ?",
        (json.dumps({"tags": ["team/crm"]}), "llm/services/crm.md"),
    )
    rebuild_tags(conn, "public")
    assert Fts5SearchBackend(conn).search(None, tag="team/crm", dirs=()).hits == []


def test_tag_filter_nonempty_dirs_still_filters(indexed_mini):
    """``dirs`` 非空但不含目标目录：必须走到「无 MATCH」分支拼出的 WHERE 里，
    真正被 ``d.dir IN (...)`` 挡住——不是靠 dirs=() 那条早退分支蒙混过关。

    同时用同一个 tag、换成**包含**目标目录的 dirs 做正向断言：证明这条测试
    不是恒空——tag 子句确实让人拿得到结果，不只是「什么都过滤不出来」。
    """
    import json

    from canon.parse.tags import rebuild_tags
    from canon.query.search import Fts5SearchBackend

    conn, _ = indexed_mini
    conn.execute(
        "UPDATE doc SET frontmatter = ? WHERE path = ?",
        (json.dumps({"tags": ["team/crm"]}), "llm/services/crm.md"),
    )
    rebuild_tags(conn, "public")
    # llm/services/crm.md 的 dir 是 "llm/services"；给一个不包含它的目录集合，
    # 「无 MATCH」分支的 WHERE 必须真正挡住这篇。
    assert (
        Fts5SearchBackend(conn).search(None, tag="team/crm", dirs=("requirements/PRD",)).hits
        == []
    )
    # 换成包含目标目录的 dirs：同一个 tag 这次必须拿得到结果。
    hits = Fts5SearchBackend(conn).search(None, tag="team/crm", dirs=("llm/services",)).hits
    assert [h.basename for h in hits] == ["crm"]


# ── 总数：一页只给 limit 条，得说得出一共命中多少 ──────────


def test_total_counts_every_match_not_just_this_page(indexed_mini):
    conn, _ = indexed_mini
    be = Fts5SearchBackend(conn)
    everything = be.search("crm", limit=200)
    assert everything.total == len(everything.hits) > 2
    page = be.search("crm", limit=2)
    assert len(page.hits) == 2 and page.total == everything.total
    beyond = be.search("crm", limit=2, offset=100)
    assert beyond.hits == [] and beyond.total == everything.total


def test_total_follows_the_relaxed_query_and_the_filters(indexed_mini):
    """降级之后数的是降级后的命中；筛选条件与可见目录同样收窄总数。"""
    conn, _ = indexed_mini
    be = Fts5SearchBackend(conn)
    relaxed = be.search("库表结构 qqqzzz", limit=1)
    assert relaxed.match == "subset"
    assert relaxed.total == be.search("库表结构", limit=1).total == 2
    one_dir = {conn.execute("SELECT dir FROM doc WHERE basename = 'crm-库表结构'").fetchone()[0]}
    assert be.search("库表结构", limit=1, dirs=tuple(one_dir)).total == 1
    assert be.search("库表结构", dirs=()).total == 0


def test_total_when_browsing_by_tag(indexed_mini):
    conn, _ = indexed_mini
    conn.execute("INSERT INTO doc_tag(doc, tag) SELECT id, '客服' FROM doc WHERE basename LIKE 'crm-%'")
    n = conn.execute("SELECT count(*) FROM doc_tag WHERE tag = '客服'").fetchone()[0]
    assert n > 1
    page = Fts5SearchBackend(conn).search(tag="客服", limit=1)
    assert len(page.hits) == 1 and page.total == n
