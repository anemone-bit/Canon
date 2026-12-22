from canon.indexing.indexer import Indexer
from canon.parse.links import backlinks, build_basename_map, outgoing, resolve_target


def test_mini_kb_link_counts(indexed_mini):
    conn, stats = indexed_mini
    assert stats.links == 7
    assert stats.broken_links == 1, "指向真实附件的嵌入不算断链"
    forms = {
        r["form"]: r["n"] for r in conn.execute("SELECT form, count(*) n FROM link GROUP BY form")
    }
    assert forms == {"bare": 4, "path": 2, "anchor": 1}


def test_code_examples_are_not_links(indexed_mini):
    conn, _ = indexed_mini
    raws = {r["target_raw"] for r in conn.execute("SELECT target_raw FROM link")}
    assert "内联里的不算" not in raws
    assert "围栏里的也不算" not in raws


def test_broken_link_is_recorded_but_unresolved(indexed_mini):
    conn, _ = indexed_mini
    rows = conn.execute(
        "SELECT target_raw FROM link "
        "WHERE target_resolved IS NULL AND target_asset IS NULL"
    ).fetchall()
    assert [r["target_raw"] for r in rows] == ["根本没有这篇"]


def test_attachment_embed_resolves_to_an_asset_not_a_broken_link(indexed_mini):
    conn, _ = indexed_mini
    row = conn.execute(
        "SELECT l.target_raw, a.path FROM link l JOIN asset a ON a.id = l.target_asset"
    ).fetchone()
    assert row["target_raw"] == "attachments/x.png"
    assert row["path"] == "attachments/x.png"


def test_assets_are_indexed_separately_from_docs(indexed_mini):
    conn, _ = indexed_mini
    rows = conn.execute("SELECT path, basename FROM asset").fetchall()
    assert [(r["path"], r["basename"]) for r in rows] == [("attachments/x.png", "x.png")]
    assert conn.execute("SELECT count(*) FROM doc WHERE path LIKE '%.png'").fetchone()[0] == 0


def test_extensionless_embed_still_finds_the_asset(conn, mini_kb, tmp_path):
    """Obsidian 允许 ![[x]] 省略扩展名嵌入图片。"""
    import shutil

    kb = tmp_path / "kb"
    shutil.copytree(mini_kb, kb)
    (kb / "note.md").write_text("# note\n\n![[x]]\n", encoding="utf-8")
    stats = Indexer(conn).full_rebuild(kb)
    assert stats.broken_links == 1  # 仍然只有「根本没有这篇」那一条
    assert (
        conn.execute(
            "SELECT count(*) FROM link WHERE target_asset IS NOT NULL"
        ).fetchone()[0]
        == 2
    )


def test_anchor_link_resolves_to_its_own_document(indexed_mini):
    conn, _ = indexed_mini
    row = conn.execute(
        "SELECT l.src_doc, l.target_resolved, l.target_section "
        "FROM link l WHERE l.form = 'anchor'"
    ).fetchone()
    assert row["src_doc"] == row["target_resolved"]
    assert row["target_section"] == "待确认"


def test_path_form_resolves_through_full_path(indexed_mini):
    conn, _ = indexed_mini
    row = conn.execute(
        "SELECT d.path FROM link l JOIN doc d ON d.id = l.target_resolved "
        "WHERE l.form = 'path' AND l.embed = 0"
    ).fetchone()
    assert row["path"] == "program/pages/crm-管理端界面地图.md"


def test_embed_flag_is_kept(indexed_mini):
    conn, _ = indexed_mini
    row = conn.execute("SELECT target_raw, embed FROM link WHERE embed = 1").fetchone()
    assert row["target_raw"] == "attachments/x.png"


def test_alias_and_line_are_kept(indexed_mini):
    conn, _ = indexed_mini
    row = conn.execute(
        "SELECT alias, line FROM link WHERE alias IS NOT NULL"
    ).fetchone()
    assert row["alias"] == "业务流转"
    assert row["line"] >= 0


def test_build_basename_map_prefers_lexicographically_smallest_path(indexed_mini):
    conn, _ = indexed_mini
    m = build_basename_map(conn, "public")
    readme_path = conn.execute(
        "SELECT path FROM doc WHERE id = ?", (m["README"],)
    ).fetchone()["path"]
    assert readme_path == "README.md"


def test_resolve_target_does_no_fuzzy_matching():
    by_basename = {"finance-4.0.4-业务与数据流转": 7}
    by_path: dict[str, int] = {}
    assert resolve_target("finance-4.0", "bare", 1, by_basename, by_path) is None
    assert resolve_target("finance-4.0.4-业务与数据流转", "bare", 1, by_basename, by_path) == 7


def test_resolve_target_anchor_points_at_source():
    assert resolve_target("", "anchor", 42, {}, {}) == 42


def test_outgoing_and_backlinks(indexed_mini):
    conn, _ = indexed_mini
    src = conn.execute(
        "SELECT id FROM doc WHERE basename = 'crm-业务与数据流转'"
    ).fetchone()["id"]
    tgt = conn.execute("SELECT id FROM doc WHERE basename = 'crm-库表结构'").fetchone()["id"]
    assert tgt in {r["target_resolved"] for r in outgoing(conn, src)}
    assert src in {r["src_doc"] for r in backlinks(conn, tgt)}
