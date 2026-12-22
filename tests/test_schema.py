"""写回用到的表与列、文档版本号按原始字节算。"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import subprocess

import pytest

from canon.core.db import (
    _PERSISTENT_TABLES,
)
from canon.core.version import content_version
from canon.indexing.indexer import Indexer


def _cols(conn, table):
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def test_new_tables_and_columns_exist_on_a_fresh_database(conn):
    names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"role_write_scope", "contribution", "contribution_event"} <= names
    assert "content_sha" in _cols(conn, "doc")
    assert "can_write" in _cols(conn, "api_token")
    assert {"base_version", "contribution_id", "rewrite_links"} <= _cols(conn, "proposal")


def test_the_new_tables_are_persistent():
    assert {"role_write_scope", "contribution", "contribution_event"} <= set(_PERSISTENT_TABLES)


_ROW = (
    "2026-10-01T00:00:00+08:00",
    "2026-10-01T00:00:00+08:00",
    "lisi",
    "web",
    "error",
    "program/apis/crm",
    "状态枚举写错了",
)
_INSERT = (
    "INSERT INTO contribution (created_at, updated_at, author, channel, type, target_dir, "
    "description) VALUES (?,?,?,?,?,?,?)"
)


def test_a_contribution_starts_pending_and_checks_its_enums(conn):
    conn.execute(_INSERT, _ROW)
    row = conn.execute(
        "SELECT status, triage_status, author_seen, reopen_count, evidence_refs FROM contribution"
    ).fetchone()
    assert tuple(row) == ("pending", "none", 1, 0, "[]")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(_INSERT, (*_ROW[:3], "email", *_ROW[4:]))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE contribution SET status = 'merged'")


def test_contribution_events_go_with_their_contribution(conn):
    conn.execute(_INSERT, _ROW)
    cid = conn.execute("SELECT id FROM contribution").fetchone()[0]
    conn.execute(
        "INSERT INTO contribution_event (contribution_id, ts, actor, action) VALUES (?, 't', 'lisi', 'submit')",
        (cid,),
    )
    conn.execute("DELETE FROM contribution WHERE id = ?", (cid,))
    assert conn.execute("SELECT count(*) FROM contribution_event").fetchone()[0] == 0


def test_the_version_is_sha256_of_the_raw_bytes_cut_to_16_hex():
    raw = "# 标题\r\n正文\r\n".encode("utf-8")
    assert content_version(raw) == hashlib.sha256(raw).hexdigest()[:16]
    assert len(content_version(b"")) == 16


def test_the_indexer_stores_the_version_of_every_file(indexed_mini, mini_kb):
    conn, _ = indexed_mini
    rows = conn.execute("SELECT path, content_sha FROM doc").fetchall()
    assert rows
    for row in rows:
        assert row["content_sha"] == content_version((mini_kb / row["path"]).read_bytes()), row["path"]


def test_crlf_and_lf_get_different_versions_but_the_same_body(conn, tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "a.md").write_bytes(b"# A\r\n\r\nline\r\n")
    (kb / "b.md").write_bytes(b"# A\n\nline\n")
    Indexer(conn).full_rebuild(kb)
    rows = {r["path"]: r for r in conn.execute("SELECT path, body, content_sha FROM doc")}
    assert rows["a.md"]["body"] == rows["b.md"]["body"], "正文照旧按通用换行读"
    assert rows["a.md"]["content_sha"] != rows["b.md"]["content_sha"], "版本号必须按原始字节算"


def test_incremental_indexing_refreshes_the_version(conn, tmp_path, mini_kb):
    from canon.indexing.gitsync import head_sha

    kb = tmp_path / "kb"
    shutil.copytree(mini_kb, kb)

    def run(*args):
        subprocess.run(["git", *args], cwd=kb, check=True, capture_output=True)

    run("init", "-q", "-b", "main")
    for key, value in (
        ("user.email", "t@example.com"),
        ("user.name", "t"),
        ("core.autocrlf", "false"),
        ("commit.gpgsign", "false"),
    ):
        run("config", key, value)
    run("add", "-A")
    run("commit", "-qm", "init")
    old = head_sha(kb)
    Indexer(conn).full_rebuild(kb, commit_sha=old)

    target = kb / "README.md"
    target.write_bytes(target.read_bytes() + "\n补一句\n".encode("utf-8"))
    run("commit", "-qam", "改")
    Indexer(conn).incremental(kb, old, head_sha(kb))
    got = conn.execute("SELECT content_sha FROM doc WHERE path = 'README.md'").fetchone()[0]
    assert got == content_version(target.read_bytes())


def test_doc_views_carry_the_version(indexed_mini, mini_kb):
    from canon.identity.access import viewer_for
    from canon.query.docs import get_doc

    conn, _ = indexed_mini
    view = get_doc(conn, viewer=viewer_for("boss", ["admin"]), basename="crm-库表结构")
    assert view.version == content_version(
        (mini_kb / "program/databases/crm-库表结构.md").read_bytes()
    )
