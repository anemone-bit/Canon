import datetime

from canon.query.health import broken_links, missing_frontmatter, stale_docs


def test_broken_links_lists_only_unresolved_ones(indexed_mini):
    conn, _ = indexed_mini
    rows = broken_links(conn)
    assert [(r.src_path, r.target_raw, r.form) for r in rows] == [
        (
            "business_documentation/platform/crm/crm-业务与数据流转.md",
            "根本没有这篇",
            "bare",
        )
    ]
    assert rows[0].line >= 0
    assert rows[0].src_title == "crm 业务与数据流转"


def test_anchor_links_never_show_up_as_broken(indexed_mini):
    conn, _ = indexed_mini
    assert all(r.form != "anchor" for r in broken_links(conn))


def test_attachment_embeds_never_show_up_as_broken(indexed_mini):
    conn, _ = indexed_mini
    assert all("x.png" not in r.target_raw for r in broken_links(conn))


def test_missing_frontmatter_lists_absent_and_unparsable(indexed_mini):
    conn, _ = indexed_mini
    rows = {r.path: r.reason for r in missing_frontmatter(conn)}
    assert rows["program/apis/crm/crm-Customer.md"].startswith("YAML 解析失败")
    assert "llm/services/crm.md" not in rows
    # 规则/说明类文档按库约定不要求 frontmatter，不该出现在清单里
    assert "README.md" not in rows
    assert "sensitive/README.md" not in rows


def test_stale_docs_uses_the_90_day_rule(indexed_mini):
    conn, _ = indexed_mini
    rows = stale_docs(conn, days=90, today=datetime.date(2026, 8, 28))
    paths = {r.path for r in rows}
    assert "program/pages/crm-管理端界面地图.md" in paths  # updated 2020-01-01
    assert "requirements/PRD/REQ-1-示例-PRD.md" in paths  # updated 2025-01-01
    assert "program/databases/crm-库表结构.md" not in paths  # updated 2026-08-27


def test_stale_docs_reports_days_and_sorts_worst_first(indexed_mini):
    conn, _ = indexed_mini
    rows = stale_docs(conn, days=90, today=datetime.date(2026, 8, 28))
    assert rows[0].path == "program/pages/crm-管理端界面地图.md"
    assert rows[0].days_stale == (datetime.date(2026, 8, 28) - datetime.date(2020, 1, 1)).days
    dated = [r.days_stale for r in rows if r.days_stale is not None]
    assert dated == sorted(dated, reverse=True)


def test_docs_without_updated_are_reported_as_stale_with_none(indexed_mini):
    """规范要求写 updated 却没写的算过期，days_stale 为 None（说明文档除外）。"""
    conn, _ = indexed_mini
    conn.execute("UPDATE doc SET updated = NULL, undated = 1 WHERE path = ?",
                 ("program/apis/crm/crm-Customer.md",))
    rows = stale_docs(conn, days=90, today=datetime.date(2026, 8, 28))
    hit = [r for r in rows if r.path == "program/apis/crm/crm-Customer.md"]
    assert len(hit) == 1
    assert hit[0].updated is None
    assert hit[0].days_stale is None
    assert not [r for r in rows if r.path in ("README.md", "sensitive/README.md")]




def test_orphan_docs_lists_documents_nobody_links_to(indexed_mini):
    """零反链清单：生成的那一层挂在图外面时，界面上要看得出来。"""
    from canon.query.health import orphan_docs

    conn, _ = indexed_mini
    paths = {r.path for r in orphan_docs(conn)}
    # 夹具里 crm-业务与数据流转 被别的文档链着，不该进清单
    assert "business_documentation/platform/crm/crm-业务与数据流转.md" not in paths
    # README 是天然入口，规则文档同理，一律豁免
    assert not [p for p in paths if p.endswith("README.md")]
    # 其余没人链的文档要在清单里，并带上它自己的出链数（判断是"孤岛"还是"只出不进"）
    assert paths
    rows = {r.path: r for r in orphan_docs(conn)}
    for row in rows.values():
        assert row.outgoing >= 0


def test_orphan_docs_respect_the_visible_directories(indexed_mini):
    from canon.identity.access import viewer_for
    from canon.query.health import orphan_docs

    conn, _ = indexed_mini
    product = viewer_for("p", ["product"])
    for row in orphan_docs(conn, product):
        directory = row.path.rsplit("/", 1)[0] if "/" in row.path else "."
        assert product.can_see_dir(directory)


def test_broken_links_of_one_document(indexed_mini):
    """打开一篇文档只要它自己的断链：结果与「全库取出来再挑」一样，可见范围照样管用。"""
    from canon.identity.access import viewer_for

    conn, _ = indexed_mini
    ids = {r["path"]: r["id"] for r in conn.execute("SELECT id, path FROM doc")}
    everything = broken_links(conn)
    assert everything
    for path, doc_id in ids.items():
        assert broken_links(conn, doc_id=doc_id) == [r for r in everything if r.src_path == path]
    nobody = viewer_for(None, [])
    assert all(broken_links(conn, nobody, doc_id=doc_id) == [] for doc_id in ids.values())


def test_a_file_left_out_of_the_index_is_listed_once(indexed_mini):
    """读不了的那篇还留着上一版，上一版的 frontmatter 又是坏的：只说「没有更新进索引」这一条。"""
    from canon.core.db import META_SKIPPED, set_meta

    conn, _ = indexed_mini
    path = "program/apis/crm/crm-Customer.md"
    assert path in {r.path for r in missing_frontmatter(conn)}
    set_meta(conn, META_SKIPPED, f'[["{path}", "文件读不了"]]')
    assert [r.reason for r in missing_frontmatter(conn) if r.path == path] == ["文件读不了"]


def test_rows_say_whether_the_document_has_a_page(indexed_mini):
    """文件名不合规、第一次就没收进来的，站上没有它的页面，前端不能给链接；读不了但留着上一版的有。"""
    from canon.core.db import META_SKIPPED, set_meta

    conn, _ = indexed_mini
    kept, absent = "program/apis/crm/crm-Customer.md", "program/apis/crm/坏.md"
    assert {r.path: r.indexed for r in missing_frontmatter(conn)} == {kept: True}
    set_meta(conn, META_SKIPPED, f'[["{kept}", "文件读不了"], ["{absent}", "解析出错"]]')
    assert {r.path: r.indexed for r in missing_frontmatter(conn)} == {kept: True, absent: False}
