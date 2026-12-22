"""索引期回填 git 时间。"""

from __future__ import annotations

import shutil
import subprocess

from canon.core.db import connect, init_schema
from canon.indexing.indexer import Indexer


def _git_repo(src, dest):
    shutil.copytree(src, dest)

    def run(*args: str) -> None:
        subprocess.run(["git", *args], cwd=dest, check=True, capture_output=True)

    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "t")
    run("config", "commit.gpgsign", "false")
    run("add", "-A")
    run("commit", "-q", "-m", "init")
    return dest


def test_full_rebuild_fills_git_times(tmp_path, mini_kb):
    repo = _git_repo(mini_kb, tmp_path / "kb")
    conn = connect(tmp_path / "i.db")
    init_schema(conn)
    Indexer(conn).full_rebuild(repo, commit_sha="abc")
    rows = conn.execute(
        "SELECT path, created_at, git_updated_at FROM doc WHERE visibility = 'public'"
    ).fetchall()
    assert rows
    assert all(r["created_at"] for r in rows), "每篇都该有首次出现时间"
    assert all(r["git_updated_at"] >= r["created_at"] for r in rows)
    conn.close()


def test_full_rebuild_falls_back_to_mtime_outside_git(tmp_path, mini_kb):
    """知识库副本不是 git 仓库（或有没提交的新文件）时，用文件 mtime 兜底，不该整轮失败。"""
    plain = tmp_path / "notgit"
    shutil.copytree(mini_kb, plain)
    conn = connect(tmp_path / "i.db")
    init_schema(conn)
    Indexer(conn).full_rebuild(plain)
    rows = conn.execute("SELECT created_at, git_updated_at FROM doc").fetchall()
    assert rows
    assert all(r["created_at"] and r["created_at"] == r["git_updated_at"] for r in rows)
    conn.close()
