"""索引不该锁死全站。

改一篇文档以前要把全库重新过一遍 jieba，而且整个过程占着写锁——上千篇的库要十几秒，
这期间别的请求一写库就报 ``database is locked``。这里钉住三件事：

- 增量只给**变更的文档**重新分词，结果与全量重建一模一样；
- 分词在写事务**外面**做，事务里只剩落库；
- 删掉的文档不在 ``doc_fts`` 里留孤儿行。
"""

from __future__ import annotations

import shutil
import subprocess

import jieba
import pytest

from canon.core.db import connect, init_schema
from canon.indexing.gitsync import head_sha
from canon.indexing.indexer import Indexer
from canon.indexing.passes import count_terms, store_terms


def _git(repo, *args):
    subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8"
    )


@pytest.fixture
def kb_repo(tmp_path, mini_kb):
    repo = tmp_path / "kb"
    shutil.copytree(mini_kb, repo)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    return repo


def _commit(repo, message="change") -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)
    return head_sha(repo)


@pytest.fixture
def cut_spy(monkeypatch):
    """记下每一次 jieba 分词：切的是什么文本、当时在不在事务里。分词本身照常做。"""
    real = jieba.cut_for_search
    calls: list[dict] = []
    watched: list = []

    def spy(text, *args, **kwargs):
        calls.append(
            {"text": text, "in_transaction": any(c.in_transaction for c in watched)}
        )
        return real(text, *args, **kwargs)

    monkeypatch.setattr(jieba, "cut_for_search", spy)
    return calls, watched


def _fts_by_path(conn) -> dict[str, tuple[str, str]]:
    return {
        r["path"]: (r["title"], r["body"])
        for r in conn.execute(
            "SELECT d.path, f.title, f.body FROM doc d JOIN doc_fts f ON f.rowid = d.id"
        )
    }


def _terms(conn) -> list[tuple]:
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT dir, zone, term, n, docs FROM dir_term ORDER BY dir, term, n, docs"
        )
    ]


def _orphans(conn) -> int:
    return conn.execute(
        "SELECT count(*) FROM doc_fts WHERE rowid NOT IN (SELECT id FROM doc)"
    ).fetchone()[0]


# ── 增量：只动变更的文档 ───────────────────────────────────────────


def test_incremental_only_tokenizes_the_changed_document(conn, kb_repo, cut_spy):
    calls, _ = cut_spy
    ix = Indexer(conn)
    old = head_sha(kb_repo)
    ix.full_rebuild(kb_repo, commit_sha=old)
    (kb_repo / "新文档.md").write_text("# 新标题\n\n独角兽结算口径。\n", encoding="utf-8")
    new = _commit(kb_repo)
    calls.clear()

    ix.incremental(kb_repo, old, new)

    untouched = (kb_repo / "README.md").read_text(encoding="utf-8")
    assert calls, "变更的那篇总得分词"
    assert all("独角兽" in c["text"] or "新标题" in c["text"] for c in calls), (
        "没改的文档不该重新分词：" + repr([c["text"][:30] for c in calls])
    )
    assert not any(untouched[-40:] in c["text"] for c in calls)


def test_incremental_tokenizes_outside_the_write_transaction(conn, kb_repo, cut_spy):
    calls, watched = cut_spy
    ix = Indexer(conn)
    old = head_sha(kb_repo)
    ix.full_rebuild(kb_repo, commit_sha=old)
    (kb_repo / "新文档.md").write_text("# 新标题\n\n独角兽结算口径。\n", encoding="utf-8")
    new = _commit(kb_repo)
    calls.clear()
    watched.append(conn)

    ix.incremental(kb_repo, old, new)

    assert calls
    assert not any(c["in_transaction"] for c in calls), "分词期间不能占着写锁"


def test_full_rebuild_tokenizes_outside_the_write_transaction(conn, mini_kb, cut_spy):
    calls, watched = cut_spy
    watched.append(conn)

    Indexer(conn).full_rebuild(mini_kb)

    assert calls
    assert not any(c["in_transaction"] for c in calls), "分词期间不能占着写锁"


def test_incremental_makes_an_added_document_searchable(conn, kb_repo):
    from canon.query.search import Fts5SearchBackend

    ix = Indexer(conn)
    old = head_sha(kb_repo)
    ix.full_rebuild(kb_repo, commit_sha=old)
    (kb_repo / "新文档.md").write_text("# 新标题\n\n独角兽结算口径。\n", encoding="utf-8")
    ix.incremental(kb_repo, old, _commit(kb_repo))

    hits = Fts5SearchBackend(conn).search("独角兽").hits
    assert [h.basename for h in hits] == ["新文档"]


def test_incremental_replaces_the_old_text_of_a_modified_document(conn, kb_repo):
    from canon.query.search import Fts5SearchBackend

    ix = Indexer(conn)
    (kb_repo / "x.md").write_text("# x\n\n独角兽结算口径。\n", encoding="utf-8")
    old = _commit(kb_repo)
    ix.full_rebuild(kb_repo, commit_sha=old)
    (kb_repo / "x.md").write_text("# x\n\n长颈鹿对账流程。\n", encoding="utf-8")
    ix.incremental(kb_repo, old, _commit(kb_repo))

    backend = Fts5SearchBackend(conn)
    assert [h.basename for h in backend.search("长颈鹿").hits] == ["x"]
    assert backend.search("独角兽").hits == []
    assert conn.execute("SELECT count(*) FROM doc_fts").fetchone()[0] == (
        conn.execute("SELECT count(*) FROM doc").fetchone()[0]
    )


def test_incremental_drops_the_fulltext_row_of_a_deleted_document(conn, kb_repo):
    ix = Indexer(conn)
    (kb_repo / "x.md").write_text("# x\n\n独角兽结算口径。\n", encoding="utf-8")
    old = _commit(kb_repo)
    ix.full_rebuild(kb_repo, commit_sha=old)
    (kb_repo / "x.md").unlink()
    ix.incremental(kb_repo, old, _commit(kb_repo))

    assert _orphans(conn) == 0
    assert (
        conn.execute("SELECT count(*) FROM doc_fts WHERE doc_fts MATCH '独角兽'").fetchone()[0]
        == 0
    )


def test_full_rebuild_leaves_no_orphan_fulltext_rows_when_documents_disappear(conn, kb_repo):
    ix = Indexer(conn)
    ix.full_rebuild(kb_repo)
    (kb_repo / "requirements" / "PRD" / "REQ-1-示例-PRD.md").unlink()
    (kb_repo / "sensitive" / "README.md").unlink()

    ix.full_rebuild(kb_repo)

    assert _orphans(conn) == 0


def test_incremental_matches_a_full_rebuild(tmp_path, conn, kb_repo):
    """加一篇、改一篇、删一篇、挪一篇之后，增量出来的全文索引与词频和从头重建的逐行相同。"""
    ix = Indexer(conn)
    old = head_sha(kb_repo)
    ix.full_rebuild(kb_repo, commit_sha=old)

    (kb_repo / "llm" / "services" / "新服务.md").write_text(
        "---\nservice: neo\n---\n# 新服务\n\n独角兽结算口径，CRM 对账。\n", encoding="utf-8"
    )
    crm = kb_repo / "program" / "databases" / "crm-库表结构.md"
    crm.write_text(crm.read_text(encoding="utf-8") + "\n\n长颈鹿对账流程。\n", encoding="utf-8")
    (kb_repo / "requirements" / "PRD" / "REQ-1-示例-PRD.md").unlink()
    report = kb_repo / "investigation_reports" / "2026-01-01-示例排查报告.md"
    (kb_repo / "program" / "pages" / report.name).write_text(
        report.read_text(encoding="utf-8"), encoding="utf-8"
    )
    report.unlink()
    new = _commit(kb_repo)

    ix.incremental(kb_repo, old, new)

    fresh = connect(tmp_path / "fresh.db")
    try:
        init_schema(fresh)
        Indexer(fresh).full_rebuild(kb_repo, commit_sha=new)
        assert _fts_by_path(conn) == _fts_by_path(fresh)
        assert _terms(conn) == _terms(fresh)
        assert _orphans(conn) == 0
    finally:
        fresh.close()


# ── 词频：只重算点到的目录 ─────────────────────────────────────────


def test_storing_terms_of_some_dirs_leaves_other_dirs_alone(indexed_mini):
    conn, _ = indexed_mini
    conn.execute(
        "INSERT INTO dir_term (dir, visibility, zone, term, n, docs) "
        "VALUES ('program/databases', 'public', 'program', '哨兵词', 99, 1)"
    )
    conn.execute("DELETE FROM dir_term WHERE dir = 'llm/services'")

    store_terms(conn, "public", count_terms([("llm/services", "llm", "订单 订单 支付")]), dirs={"llm/services"})

    assert conn.execute(
        "SELECT count(*) FROM dir_term WHERE dir = 'program/databases' AND term = '哨兵词'"
    ).fetchone()[0] == 1, "没点到的目录不该动"
    assert conn.execute(
        "SELECT count(*) FROM dir_term WHERE dir = 'llm/services'"
    ).fetchone()[0] > 0, "点到的目录要重算出来"


def test_storing_terms_clears_a_dir_that_has_no_documents_left(indexed_mini):
    conn, _ = indexed_mini
    conn.execute(
        "INSERT INTO dir_term (dir, visibility, zone, term, n, docs) "
        "VALUES ('gone/dir', 'public', 'gone', '旧词', 3, 1)"
    )

    store_terms(conn, "public", [], dirs={"gone/dir"})

    assert conn.execute(
        "SELECT count(*) FROM dir_term WHERE dir = 'gone/dir'"
    ).fetchone()[0] == 0
