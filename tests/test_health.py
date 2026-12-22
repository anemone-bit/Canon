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
