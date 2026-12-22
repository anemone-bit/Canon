"""检索同义词表进索引。

- 索引器的后处理遍按 ``doc`` 表里那一篇的正文整表重建 ``synonym_term``，meta 里记版本号与问题清单；
- 词表文档自己只按标题进全文索引，正文不进（否则搜词表里的任何一个词，它都排在前面）；
- 全量、增量两条路径都这样；解析出岔子不让索引失败；schema 升级时连同 meta 一起忘掉；
- 解析词表要切词，切词不许占着写锁（``tests/test_index_incremental.py`` 的规矩）。
"""

from __future__ import annotations

import json

import jieba
import pytest
from conftest import commit_file, git
from synonym_helpers import LEXICON_PATH, doc, lexicon_doc, make_kb, reindex

from canon.core.db import SCHEMA_VERSION, get_meta, init_schema, set_meta
from canon.indexing.indexer import Indexer
from canon.parse.tokenizer import tokenize
from canon.query.search import Fts5SearchBackend


def _count(conn) -> int:
    return conn.execute("SELECT count(*) FROM synonym_term").fetchone()[0]


@pytest.fixture
def cuts_in_transaction(conn, monkeypatch):
    """记下 ``conn`` 占着写事务时的每一次 jieba 分词（切的文本）。分词本身照常做。"""
    real = jieba.cut_for_search
    seen: list[str] = []

    def spy(text, *args, **kwargs):
        if conn.in_transaction:
            seen.append(text)
        return real(text, *args, **kwargs)

    monkeypatch.setattr(jieba, "cut_for_search", spy)
    return seen


def _fts_body(conn, path: str) -> str:
    return conn.execute(
        "SELECT f.body FROM doc d JOIN doc_fts f ON f.rowid = d.id WHERE d.path = ?", (path,)
    ).fetchone()["body"]


def test_full_rebuild_fills_the_table_and_records_rev_and_issues(conn, tmp_path):
    kb = make_kb(tmp_path, {LEXICON_PATH: lexicon_doc("| 付款、存款 | 充值 | |", "| 存款、定存 | | |"),
                            "a/x.md": doc("甲", "付款流程")})
    reindex(conn, kb)
    rows = [tuple(r) for r in conn.execute("SELECT grp, kind, term, tokens FROM synonym_term ORDER BY id")]
    assert rows == [(1, "eq", "付款", "付款"), (1, "eq", "存款", "存款"), (1, "oneway", "充值", "充值"), (2, "eq", "定存", "定存")]
    assert len(get_meta(conn, "synonym_rev")) == 64
    assert [(i["table"], i["row"], i["term"]) for i in json.loads(get_meta(conn, "synonym_issues"))] == [(1, 2, "存款")]

def test_without_the_document_the_table_is_empty_and_rev_is_blank(conn, tmp_path):
    reindex(conn, make_kb(tmp_path, {"a/x.md": doc("甲", "付款")}))
    assert conn.execute("SELECT count(*) FROM synonym_term").fetchone()[0] == 0
    assert get_meta(conn, "synonym_rev") == "" and json.loads(get_meta(conn, "synonym_issues")) == []

def test_only_the_root_path_counts(conn, tmp_path):
    reindex(conn, make_kb(tmp_path, {"a/" + LEXICON_PATH: lexicon_doc("| 付款、存款 | | |")}))
    assert get_meta(conn, "synonym_rev") == ""

def test_the_lexicon_document_is_indexed_by_title_only(conn, tmp_path):
    reindex(conn, make_kb(tmp_path, {LEXICON_PATH: lexicon_doc("| 付款、存款 | | |")}))
    row = conn.execute("SELECT f.title, f.body, d.body AS raw FROM doc d JOIN doc_fts f ON f.rowid = d.id "
                       "WHERE d.path = ?", (LEXICON_PATH,)).fetchone()
    assert row["body"] == "" and row["title"] and "存款" in row["raw"]
    assert [h.basename for h in Fts5SearchBackend(conn).search("检索同义词表").hits] == ["00-检索同义词表"]

def test_incremental_picks_up_a_change_and_a_removal(conn, git_kb):
    # 全量 → 提交词表（付款、存款）→ incremental：表里 2 行、doc_fts.body 仍为空
    # → 改成（付款、充值）→ incremental：rev 变了、表里是新词 → git rm → incremental：表空、rev == ""
    repo, _ = git_kb
    ix = Indexer(conn)
    old = git(repo, "rev-parse", "HEAD").strip()
    ix.full_rebuild(repo, commit_sha=old)
    assert _count(conn) == 0 and get_meta(conn, "synonym_rev") == ""

    new = commit_file(repo, LEXICON_PATH, lexicon_doc("| 付款、存款 | | |"))
    ix.incremental(repo, old, new)
    assert _count(conn) == 2 and _fts_body(conn, LEXICON_PATH) == ""
    first_rev = get_meta(conn, "synonym_rev")
    assert len(first_rev) == 64

    old, new = new, commit_file(repo, LEXICON_PATH, lexicon_doc("| 付款、充值 | | |"))
    ix.incremental(repo, old, new)
    assert get_meta(conn, "synonym_rev") not in ("", first_rev)
    assert [r["term"] for r in conn.execute("SELECT term FROM synonym_term ORDER BY id")] == ["付款", "充值"]
    assert _fts_body(conn, LEXICON_PATH) == ""

    git(repo, "rm", "-q", "--", LEXICON_PATH)
    git(repo, "commit", "-qm", "删掉词表")
    old, new = new, git(repo, "rev-parse", "HEAD").strip()
    ix.incremental(repo, old, new)
    assert _count(conn) == 0 and get_meta(conn, "synonym_rev") == ""

def test_the_lexicon_is_tokenized_outside_the_write_transaction(conn, git_kb, cuts_in_transaction):
    repo, _ = git_kb
    ix = Indexer(conn)
    old = commit_file(repo, LEXICON_PATH, lexicon_doc("| 付款、存款 | 充值 | |"))
    ix.full_rebuild(repo, commit_sha=old)
    assert _count(conn) == 3 and cuts_in_transaction == []          # 全量

    new = commit_file(repo, LEXICON_PATH, lexicon_doc("| 付款、存款、定存 | | |"))
    ix.incremental(repo, old, new)
    assert _count(conn) == 3 and cuts_in_transaction == []          # 增量：词表在这次变更里

    conn.execute("DELETE FROM synonym_term")                         # 每轮都重写：清掉也会补回来
    old, new = new, commit_file(repo, "a/x.md", doc("甲", "付款流程"))
    ix.incremental(repo, old, new)
    assert _count(conn) == 3 and cuts_in_transaction == []          # 增量：词表不在变更里，正文从库里取

def test_a_parser_crash_does_not_fail_the_index(conn, tmp_path, monkeypatch):
    monkeypatch.setattr("canon.parse.synonyms.parse_synonym_doc", lambda body: 1 / 0)
    reindex(conn, make_kb(tmp_path, {LEXICON_PATH: lexicon_doc("| 付款、存款 | | |")}))   # 不抛
    assert get_meta(conn, "synonym_rev") == "" and len(json.loads(get_meta(conn, "synonym_issues"))) == 1

def test_a_missing_table_does_not_fail_the_index(conn, git_kb, caplog):
    # 同是 v8 的库可能没有这张表（表只在进程启动的 init_schema 里建，运行中库被换成旧备份就会缺）
    repo, _ = git_kb
    ix = Indexer(conn)
    old = commit_file(repo, LEXICON_PATH, lexicon_doc("| 付款、存款 | | |"))
    ix.full_rebuild(repo, commit_sha=old)
    assert get_meta(conn, "synonym_rev") != ""
    conn.execute("DROP TABLE synonym_term")

    ix.full_rebuild(repo, commit_sha=old)                            # 全量：不抛
    assert get_meta(conn, "synonym_rev") == "" and json.loads(get_meta(conn, "synonym_issues")) == []
    new = commit_file(repo, "a/x.md", doc("甲", "付款流程"))
    ix.incremental(repo, old, new)                                   # 增量：不抛
    assert get_meta(conn, "commit_sha") == new and get_meta(conn, "synonym_rev") == ""
    assert "OperationalError" in caplog.text

    out = Fts5SearchBackend(conn).search("付款")                     # 搜索照常，没有扩展
    assert [h.basename for h in out.hits] == ["x"] and out.expanded == () and out.synonym_count == 0

def _leave_lexicon_body_in_fts(conn) -> None:
    """模拟旧版本留下的状态：词表文档的正文进了全文索引（旧版本不认词表，按普通文档索引它）。"""
    conn.execute(
        "UPDATE doc_fts SET body = ? WHERE rowid = (SELECT id FROM doc WHERE path = ?)",
        (tokenize("付款、存款都在这一行"), LEXICON_PATH),
    )


def _names(conn, q):
    return [h.basename for h in Fts5SearchBackend(conn).search(q, limit=50).hits]


def test_a_lexicon_body_left_in_full_text_heals_on_the_next_incremental(conn, git_kb):
    repo, _ = git_kb
    ix = Indexer(conn)
    old = commit_file(repo, LEXICON_PATH, lexicon_doc("| 付款、存款 | | |"))
    ix.full_rebuild(repo, commit_sha=old)
    _leave_lexicon_body_in_fts(conn)
    assert "00-检索同义词表" in _names(conn, "存款")

    new = commit_file(repo, "a/x.md", doc("甲", "别的内容"))       # 这一轮不涉及词表文档
    ix.incremental(repo, old, new)
    assert "00-检索同义词表" not in _names(conn, "存款") and _fts_body(conn, LEXICON_PATH) == ""
    assert _names(conn, "检索同义词表") == ["00-检索同义词表"]   # 标题那一列不动
    conn.execute("INSERT INTO doc_fts (doc_fts) VALUES ('integrity-check')")

def test_a_lexicon_body_left_in_full_text_heals_on_the_next_full_rebuild(conn, tmp_path):
    kb = make_kb(tmp_path, {LEXICON_PATH: lexicon_doc("| 付款、存款 | | |"), "a/x.md": doc("甲", "别的内容")})
    reindex(conn, kb)
    _leave_lexicon_body_in_fts(conn)
    assert "00-检索同义词表" in _names(conn, "存款")
    reindex(conn, kb)
    assert "00-检索同义词表" not in _names(conn, "存款") and _fts_body(conn, LEXICON_PATH) == ""
    assert _names(conn, "检索同义词表") == ["00-检索同义词表"]
    conn.execute("INSERT INTO doc_fts (doc_fts) VALUES ('integrity-check')")

def test_schema_upgrade_forgets_the_old_rev(conn, tmp_path):
    reindex(conn, make_kb(tmp_path, {LEXICON_PATH: lexicon_doc("| 付款、存款 | | |")}))
    set_meta(conn, "schema_version", str(SCHEMA_VERSION - 1)); init_schema(conn)
    assert get_meta(conn, "synonym_rev") is None and conn.execute("SELECT count(*) FROM synonym_term").fetchone()[0] == 0
