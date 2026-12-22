"""只读部署的自动刷新：文件变了就重建索引，没变就不动。"""

from __future__ import annotations

import os

import pytest

from canon.core.config import Settings
from canon.core.db import connect, init_schema
from canon.indexing.watch import Watcher
from canon.writeback.sync import reindex


@pytest.fixture
def site(tmp_path):
    root = tmp_path / "kb"
    root.mkdir()
    (root / "a.md").write_text("# a\n", encoding="utf-8")
    settings = Settings(kb_root=root, db_path=tmp_path / "i.db")
    conn = connect(settings.db_path)
    init_schema(conn)
    yield settings, conn, Watcher(settings)
    conn.close()


def names(conn) -> set[str]:
    return {r["basename"] for r in conn.execute("SELECT basename FROM doc")}


def test_a_change_shows_up_once_it_has_settled(site):
    settings, conn, watcher = site
    assert [watcher.tick(), watcher.tick(), watcher.tick()] == [False, True, False]
    assert names(conn) == {"a"}
    (settings.kb_root / "b.md").write_text("# b\n", encoding="utf-8")
    assert watcher.tick() is False, "刚变：可能还没写完，等下一轮"
    (settings.kb_root / "c.md").write_text("# c\n", encoding="utf-8")
    assert watcher.tick() is False, "又变了：继续等"
    assert watcher.tick() is True
    assert names(conn) == {"a", "b", "c"}
    (settings.kb_root / "a.md").unlink()
    watcher.tick()
    assert watcher.tick() is True and names(conn) == {"b", "c"}


def test_a_restart_does_not_rebuild_an_unchanged_directory(site):
    settings, _, watcher = site
    watcher.tick()
    watcher.tick()
    again = Watcher(settings)
    assert [again.tick(), again.tick()] == [False, False]


def test_editor_folders_do_not_count(site):
    settings, _, watcher = site
    watcher.tick()
    watcher.tick()
    (settings.kb_root / ".obsidian").mkdir()
    (settings.kb_root / ".obsidian" / "workspace.json").write_text("{}", encoding="utf-8")
    assert [watcher.tick(), watcher.tick()] == [False, False]


def test_a_commit_that_is_already_indexed_is_not_rebuilt(git_kb, tmp_path):
    """推送后的钩子已经把索引对齐了：这里只记下新状态，不再重建一遍。"""
    repo, _ = git_kb
    settings = Settings(kb_root=repo, db_path=tmp_path / "i.db")
    conn = connect(settings.db_path)
    init_schema(conn)
    from canon.indexing.gitsync import head_sha

    reindex(conn, repo, head_sha(repo))
    watcher = Watcher(settings)
    assert [watcher.tick(), watcher.tick()] == [False, False]
    target = repo / "README.md"
    target.write_text("# 没提交的改动\n", encoding="utf-8")
    os.utime(target, (1, 1))
    watcher.tick()
    assert watcher.tick() is True, "工作树里有没提交的改动：照磁盘上的重建"
    conn.close()
