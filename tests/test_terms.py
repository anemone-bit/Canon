"""目录级词频。"""

from __future__ import annotations

from canon.parse.terms import load_stopwords, rebuild_terms


def test_stopwords_cover_the_obvious_noise():
    words = load_stopwords()
    for w in ("的", "了", "是", "the", "and"):
        assert w in words


def test_rebuild_terms_aggregates_per_dir(indexed_mini):
    conn, _ = indexed_mini
    n = rebuild_terms(conn, "public")
    assert n > 0
    rows = conn.execute(
        "SELECT dir, zone, visibility, term, n, docs FROM dir_term "
        "WHERE dir = 'llm/services' ORDER BY n DESC"
    ).fetchall()
    assert rows, "llm/services 目录应当有词"
    assert rows[0]["visibility"] == "public"
    assert rows[0]["zone"] == "llm/services"
    assert all(r["n"] >= r["docs"] for r in rows), "总频次不可能小于出现文档数"


def test_rebuild_terms_drops_stopwords_and_single_chars(indexed_mini):
    conn, _ = indexed_mini
    rebuild_terms(conn, "public")
    terms = {r["term"] for r in conn.execute("SELECT term FROM dir_term")}
    assert "的" not in terms
    assert not any(len(t) == 1 for t in terms), "单字不进词云"
    assert not any(t.isdigit() for t in terms), "纯数字不进词云"


def test_rebuild_terms_is_idempotent(indexed_mini):
    conn, _ = indexed_mini
    first = rebuild_terms(conn, "public")
    assert first > 0
    assert rebuild_terms(conn, "public") == first
    assert conn.execute("SELECT count(*) FROM dir_term").fetchone()[0] == first


def test_top_n_cap_per_dir(indexed_mini):
    conn, _ = indexed_mini
    rebuild_terms(conn, "public", top_n=3)
    rows = conn.execute(
        "SELECT dir, count(*) AS n FROM dir_term GROUP BY dir"
    ).fetchall()
    assert rows and all(r["n"] <= 3 for r in rows)


def test_rebuild_terms_merges_case_variants(conn):
    """同一个词的不同大小写写法要按 casefold 归并成一行，不能各占一行。

    展示用的 term 取该目录内出现次数最多的原始书写形式（CRM 出现 2 次，
    crm 出现 1 次，所以合并后的展示形式应该是 CRM）。
    """
    conn.execute(
        "INSERT INTO doc (id, path, basename, title, zone, dir, body, visibility) "
        "VALUES (1, 'a.md', 'a', 'A', 'llm', 'llm/services', '', 'public')"
    )
    conn.execute("INSERT INTO doc_fts (rowid, title, body) VALUES (1, '', 'CRM CRM crm')")

    rebuild_terms(conn, "public")

    rows = conn.execute(
        "SELECT term, n, docs FROM dir_term WHERE dir = 'llm/services'"
    ).fetchall()
    assert len(rows) == 1, "CRM/crm 应当归并成一行，不是两行"
    assert rows[0]["term"] == "CRM", "展示形式应取目录内出现最多的原始书写"
    assert rows[0]["n"] == 3
    assert rows[0]["docs"] == 1
