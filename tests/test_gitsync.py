import shutil
import subprocess

import pytest

from canon.indexing import gitsync
from canon.indexing.gitsync import GitError, changed_markdown, git_run, head_sha
from canon.indexing.indexer import Indexer


def _git(repo, *args):
    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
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


def test_head_sha_returns_40_hex(kb_repo):
    sha = head_sha(kb_repo)
    assert len(sha) == 40
    int(sha, 16)


def test_head_sha_on_a_non_repo_raises_giterror(tmp_path):
    with pytest.raises(GitError):
        head_sha(tmp_path)


def test_git_run_without_a_timeout_behaves_exactly_as_before(kb_repo):
    """默认 ``timeout=None`` 的既有调用点一个字都不该变。"""
    proc = git_run(kb_repo, "rev-parse", "HEAD")
    assert proc.returncode == 0
    assert proc.stdout.strip() == head_sha(kb_repo)


def test_git_run_treats_a_timeout_as_a_failed_result_not_an_exception(kb_repo, monkeypatch):
    """挂起的子进程不该让调用方收到一个没见过的异常：返回码固定 124，
    stderr 换成一句能看懂的话，调用方照旧只看 returncode 就行。"""

    def hangs(cmd, *args, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

    monkeypatch.setattr(gitsync.subprocess, "run", hangs)
    proc = git_run(kb_repo, "status", "--porcelain", timeout=0.01)
    assert proc.returncode == 124
    assert "超时" in proc.stderr


def test_changed_markdown_reports_add_modify_delete(kb_repo):
    old = head_sha(kb_repo)
    (kb_repo / "新文档.md").write_text("---\nupdated: 2026-08-28\n---\n# 新\n", encoding="utf-8")
    (kb_repo / "README.md").write_text("# mini kb 改过了\n", encoding="utf-8")
    (kb_repo / "requirements" / "PRD" / "REQ-1-示例-PRD.md").unlink()
    _git(kb_repo, "add", "-A")
    _git(kb_repo, "commit", "-qm", "change")
    new = head_sha(kb_repo)
    got = dict(changed_markdown(kb_repo, old, new))
    assert got["新文档.md"] == "A"
    assert got["README.md"] == "M"
    assert got["requirements/PRD/REQ-1-示例-PRD.md"] == "D"


def test_changed_markdown_ignores_non_markdown(kb_repo):
    old = head_sha(kb_repo)
    (kb_repo / "note.txt").write_text("x", encoding="utf-8")
    _git(kb_repo, "add", "-A")
    _git(kb_repo, "commit", "-qm", "txt")
    assert changed_markdown(kb_repo, old, head_sha(kb_repo)) == []


def test_changed_markdown_splits_renames_into_delete_and_add(kb_repo):
    old = head_sha(kb_repo)
    _git(kb_repo, "mv", "README.md", "READYOU.md")
    _git(kb_repo, "commit", "-qm", "rename")
    got = dict(changed_markdown(kb_repo, old, head_sha(kb_repo)))
    assert got["README.md"] == "D"
    assert got["READYOU.md"] == "A"


def test_incremental_adds_a_document(conn, kb_repo):
    ix = Indexer(conn)
    old = head_sha(kb_repo)
    ix.full_rebuild(kb_repo, commit_sha=old)
    (kb_repo / "新文档.md").write_text(
        "---\nupdated: 2026-08-28\n---\n# 新\n\n看 [[crm-库表结构]]。\n", encoding="utf-8"
    )
    _git(kb_repo, "add", "-A")
    _git(kb_repo, "commit", "-qm", "add")
    new = head_sha(kb_repo)
    stats = ix.incremental(kb_repo, old, new)
    assert stats.docs == 10
    assert conn.execute("SELECT count(*) FROM doc WHERE path='新文档.md'").fetchone()[0] == 1


def test_incremental_removes_a_deleted_document_and_its_links(conn, kb_repo):
    ix = Indexer(conn)
    old = head_sha(kb_repo)
    ix.full_rebuild(kb_repo, commit_sha=old)
    (kb_repo / "requirements" / "PRD" / "REQ-1-示例-PRD.md").unlink()
    _git(kb_repo, "add", "-A")
    _git(kb_repo, "commit", "-qm", "rm")
    ix.incremental(kb_repo, old, head_sha(kb_repo))
    assert conn.execute("SELECT count(*) FROM doc").fetchone()[0] == 8
    assert (
        conn.execute(
            "SELECT count(*) FROM link WHERE src_doc NOT IN (SELECT id FROM doc)"
        ).fetchone()[0]
        == 0
    )


def test_incremental_heals_a_previously_broken_link(conn, kb_repo):
    """新增文档能让别处原本的断链变成通链——所以链接必须全局重算。"""
    ix = Indexer(conn)
    old = head_sha(kb_repo)
    ix.full_rebuild(kb_repo, commit_sha=old)
    assert (
        conn.execute(
            "SELECT count(*) FROM link WHERE target_resolved IS NULL AND target_asset IS NULL"
        ).fetchone()[0]
        == 1
    )
    (kb_repo / "根本没有这篇.md").write_text("# 现在有了\n", encoding="utf-8")
    _git(kb_repo, "add", "-A")
    _git(kb_repo, "commit", "-qm", "heal")
    stats = ix.incremental(kb_repo, old, head_sha(kb_repo))
    assert stats.broken_links == 0


def test_incremental_updates_the_stored_commit(conn, kb_repo):
    from canon.core.db import get_meta

    ix = Indexer(conn)
    old = head_sha(kb_repo)
    ix.full_rebuild(kb_repo, commit_sha=old)
    (kb_repo / "x.md").write_text("# x\n", encoding="utf-8")
    _git(kb_repo, "add", "-A")
    _git(kb_repo, "commit", "-qm", "x")
    new = head_sha(kb_repo)
    ix.incremental(kb_repo, old, new)
    assert get_meta(conn, "commit_sha") == new


def test_incremental_stamps_the_new_commit_only_on_changed_docs(conn, kb_repo):
    ix = Indexer(conn)
    old = head_sha(kb_repo)
    ix.full_rebuild(kb_repo, commit_sha=old)
    (kb_repo / "x.md").write_text("# x\n", encoding="utf-8")
    _git(kb_repo, "add", "-A")
    _git(kb_repo, "commit", "-qm", "x")
    new = head_sha(kb_repo)
    ix.incremental(kb_repo, old, new)
    assert conn.execute("SELECT commit_sha FROM doc WHERE path='x.md'").fetchone()[0] == new
    assert conn.execute("SELECT commit_sha FROM doc WHERE path='README.md'").fetchone()[0] == old


def test_incremental_rolls_back_and_keeps_the_old_commit_on_failure(conn, kb_repo, monkeypatch):
    from canon.core.db import get_meta

    ix = Indexer(conn)
    old = head_sha(kb_repo)
    ix.full_rebuild(kb_repo, commit_sha=old)
    (kb_repo / "x.md").write_text("# x\n", encoding="utf-8")
    _git(kb_repo, "add", "-A")
    _git(kb_repo, "commit", "-qm", "x")

    import canon.indexing.indexer as indexer_mod

    def boom(*a, **kw):
        raise RuntimeError("炸")

    monkeypatch.setattr(indexer_mod, "rebuild_links", boom)
    with pytest.raises(RuntimeError):
        ix.incremental(kb_repo, old, head_sha(kb_repo))
    assert get_meta(conn, "commit_sha") == old
    assert conn.execute("SELECT count(*) FROM doc").fetchone()[0] == 9


def test_git_times_reports_first_and_last_touch(tmp_path):
    """首次出现与最后改动分别来自最老与最新的那次提交。

    用 GIT_AUTHOR_DATE/GIT_COMMITTER_DATE 同时钉住两次提交的时间——
    实现读的是 committer date（%ct），只传 --date 只会改 author date，
    committer date 仍落在同一秒，first_a < last_a 会偶发失败。
    """
    import os
    import subprocess

    from canon.indexing.gitsync import git_times

    repo = tmp_path / "kb"
    repo.mkdir()

    def run(*args: str, when: str | None = None) -> None:
        env = None
        if when is not None:
            env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=env)

    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "t")
    run("config", "commit.gpgsign", "false")
    (repo / "a.md").write_text("one", encoding="utf-8")
    run("add", "-A")
    run("commit", "-q", "-m", "add a", when="2020-01-01T00:00:00Z")
    (repo / "a.md").write_text("two", encoding="utf-8")
    (repo / "b.md").write_text("b", encoding="utf-8")
    run("add", "-A")
    run("commit", "-q", "-m", "touch a, add b", when="2020-06-01T00:00:00Z")

    times = git_times(repo)
    assert set(times) == {"a.md", "b.md"}
    first_a, last_a = times["a.md"]
    assert first_a < last_a
    first_b, last_b = times["b.md"]
    assert first_b == last_b          # 只出现过一次
    assert first_b > first_a


def test_git_times_treats_rename_as_a_new_file(tmp_path):
    """不用 --follow：改名后的新路径算新增，这是写明了的偏差。"""
    import subprocess

    from canon.indexing.gitsync import git_times

    repo = tmp_path / "kb"
    repo.mkdir()

    def run(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "t")
    run("config", "commit.gpgsign", "false")
    (repo / "old.md").write_text("x", encoding="utf-8")
    run("add", "-A")
    run("commit", "-q", "-m", "add")
    run("mv", "old.md", "new.md")
    run("commit", "-q", "-a", "-m", "rename")

    times = git_times(repo)
    assert "new.md" in times
    assert "old.md" not in times      # 已删的路径不在结果里


def test_git_times_handles_non_ascii_paths(tmp_path):
    """中文路径不能被 git 的八进制转义弄成乱码——所以要关 core.quotepath。"""
    import subprocess

    from canon.indexing.gitsync import git_times

    repo = tmp_path / "kb"
    repo.mkdir()

    def run(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "t")
    run("config", "commit.gpgsign", "false")
    run("config", "core.quotepath", "true")      # 显式打开，验证我们确实压过它
    (repo / "付款说明.md").write_text("x", encoding="utf-8")
    run("add", "-A")
    run("commit", "-q", "-m", "add")

    assert "付款说明.md" in git_times(repo)
