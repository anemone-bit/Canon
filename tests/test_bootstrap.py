"""canon bootstrap：空卷、已有 bare、已有线上副本三种起点，都能重复跑。起步内容见 test_starter.py。"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import _quiet_config, commit_file, git
from canon import starter
from canon.core.config import MANAGED_MARK, Settings
from canon.core.db import connect, get_meta, init_schema
from canon.gitserve import bootstrap as B
from canon.writeback import readiness


@pytest.fixture
def vol(tmp_path):
    """一块空「卷」，关掉起步内容：等着把已有的库推上来。"""
    data = tmp_path / "data"
    data.mkdir()
    return Settings(kb_root=data / "canon", db_path=data / "var" / "index.db", bare_repo=data / "canon.git", starter=False)


def _seed(tmp_path, settings, mini_kb):
    """扮演「本机第一次推送」：mini_kb 推进 bare 的 main（不经钩子：先挪开钩子再推）。"""
    src = tmp_path / "seed"
    shutil.copytree(mini_kb, src)
    git(src, "init", "-q", "-b", "main")
    _quiet_config(src)
    git(src, "add", "-A")
    git(src, "commit", "-qm", "init")
    hooks = settings.bare_repo / "hooks"
    parked = tmp_path / "parked-hooks"
    shutil.move(str(hooks), str(parked))
    hooks.mkdir()
    git(src, "push", "-q", str(settings.bare_repo), "main")
    shutil.rmtree(hooks)
    shutil.move(str(parked), str(hooks))
    return src


def test_an_empty_volume_gets_a_configured_bare_repo_and_hooks(vol):
    lines = B.bootstrap(vol)
    assert (vol.bare_repo / "HEAD").is_file()
    for key, value in B.BARE_CONFIG:
        assert git(vol.bare_repo, "config", key).strip() == value
    for name in B.HOOKS:
        body = (vol.bare_repo / "hooks" / name).read_text(encoding="utf-8")
        assert body.startswith("#!/bin/sh\n")
        assert f"hook {name} --bare" in body and "-m canon.cli" in body
    assert not vol.kb_root.exists(), "bare 还是空的：不建线上副本"
    assert any("知识库还是空的" in line for line in lines)


def test_bootstrap_is_idempotent_and_rewrites_hooks(vol):
    B.bootstrap(vol)
    hook = vol.bare_repo / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    B.bootstrap(vol)
    assert "canon.cli" in hook.read_text(encoding="utf-8"), "每次启动都按镜像里的版本覆盖"


def test_a_bare_repo_with_main_gets_a_live_copy_and_a_full_index(vol, tmp_path, mini_kb):
    B.bootstrap(vol)
    _seed(tmp_path, vol, mini_kb)
    lines = B.bootstrap(vol)
    assert B.is_repo(vol.kb_root)
    assert git(vol.kb_root, "rev-parse", "HEAD").strip() == git(vol.bare_repo, "rev-parse", "main").strip()
    assert git(vol.kb_root, "rev-parse", "--abbrev-ref", "@{u}").strip() == "origin/main"
    assert not (vol.kb_root / ".git" / MANAGED_MARK).exists(), "推上来的库不是 canon 建的：站内编辑不默认开"
    conn = connect(vol.db_path)
    init_schema(conn)
    assert conn.execute("SELECT count(*) FROM doc").fetchone()[0] > 0
    assert get_meta(conn, "commit_sha") == git(vol.kb_root, "rev-parse", "HEAD").strip()
    conn.close()
    assert any("克隆" in line for line in lines)


def test_bootstrap_catches_the_index_up_after_a_restart(vol, tmp_path, mini_kb):
    """post-receive 同步到一半 pod 被杀：bare 前进了、线上副本和索引没跟上（Review Focus 4）。"""
    B.bootstrap(vol)
    src = _seed(tmp_path, vol, mini_kb)
    B.bootstrap(vol)
    new = commit_file(src, "llm/services/新服务.md", "# 新服务\n", "又一笔")
    hooks = vol.bare_repo / "hooks"
    shutil.rmtree(hooks)
    hooks.mkdir()
    git(src, "push", "-q", str(vol.bare_repo), "main")
    B.bootstrap(vol)
    assert git(vol.kb_root, "rev-parse", "HEAD").strip() == new
    conn = connect(vol.db_path)
    assert get_meta(conn, "commit_sha") == new
    conn.close()


def test_a_lock_left_by_a_killed_container_is_cleared_on_the_next_start(vol, tmp_path, mini_kb):
    """写到一半被强杀，git 留下 index.lock。不清掉的话重启后谁都写不了，要等管理员来修。"""
    B.bootstrap(vol)
    src = _seed(tmp_path, vol, mini_kb)
    B.bootstrap(vol)
    lock = vol.kb_root / ".git" / "index.lock"
    lock.write_bytes(b"")
    hooks = vol.bare_repo / "hooks"
    shutil.rmtree(hooks)
    hooks.mkdir()
    new = commit_file(src, "llm/services/新服务.md", "# 新服务\n", "又一笔")
    git(src, "push", "-q", str(vol.bare_repo), "main")
    lines = B.bootstrap(vol)
    assert not lock.exists() and any("index.lock" in line for line in lines)
    assert git(vol.kb_root, "rev-parse", "HEAD").strip() == new


def test_an_unexpected_sync_error_does_not_keep_the_container_from_starting(vol, tmp_path, mini_kb, monkeypatch):
    """bootstrap 失败容器就起不来，会一直重启；对不齐索引只是内容旧一点。"""
    B.bootstrap(vol)
    _seed(tmp_path, vol, mini_kb)

    def broken(*_args):
        raise UnicodeError("某个没料到的错")

    monkeypatch.setattr(B, "sync", broken)
    lines = B.bootstrap(vol)
    assert any("服务照起" in line and "某个没料到的错" in line for line in lines)


# ── 用户自己的目录挂进来：照样启动，一个字节都不动 ────────────────


def _files(root) -> dict[str, bytes]:
    """目录里的全部文件，含 .git 里的。"""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture(params=["新的卷", "跑过快速开始的卷"])
def volume(request, tmp_path):
    """容器的数据卷，返回「把知识库目录指到这里」的函数。跑过快速开始的，kb.git 里已经有起步内容。"""
    data = tmp_path / "data"

    def at(kb_root, bare="kb.git") -> Settings:
        return Settings.from_env(
            {"CANON_KB_ROOT": str(kb_root), "CANON_DB_PATH": str(data / "var" / "index.db"), "CANON_BARE_REPO": str(data / bare)}
        )

    at.seeded = request.param == "跑过快速开始的卷"
    if at.seeded:
        B.bootstrap(at(data / "kb"))
    return at


def _one_line_about(lines, root) -> str:
    (said,) = [line for line in lines if str(root) in line]
    return said


def test_a_mounted_directory_is_read_as_is(volume, tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("# a\n", encoding="utf-8")
    before = _files(docs)
    assert "只读" in _one_line_about(B.bootstrap(volume(docs)), docs)
    assert _files(docs) == before


def test_the_users_own_repository_is_never_fetched_or_merged(volume, tmp_path):
    """落后上游一个提交的个人克隆：上游是他自己的，拉不拉由他定。"""
    upstream, docs = tmp_path / "upstream", tmp_path / "docs"
    upstream.mkdir()
    git(upstream, "init", "-q", "-b", "main")
    _quiet_config(upstream)
    commit_file(upstream, "a.md", "# a\n", "第一版")
    git(tmp_path, "clone", "-q", str(upstream), str(docs))
    commit_file(upstream, "a.md", "# a v2\n", "第二版")
    before = _files(docs)
    assert "只读" in _one_line_about(B.bootstrap(volume(docs)), docs)
    assert _files(docs) == before


def test_an_empty_mounted_directory_gets_content(volume, tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    B.bootstrap(volume(docs))
    assert list(docs.rglob("*.md")) and volume(docs).writeback_enabled


def test_an_empty_directory_that_cannot_be_written_still_starts(volume, tmp_path, monkeypatch):
    """只读挂进来的空目录，或者路径写错、Docker 顺手建出来的那个（属主是 root）。"""
    docs = tmp_path / "docs"
    docs.mkdir()
    real = os.access
    monkeypatch.setattr(starter.os, "access", lambda p, *a, **k: Path(p) != docs and real(p, *a, **k))
    assert "空的" in _one_line_about(B.bootstrap(volume(docs)), docs)
    assert starter.create(volume(docs)) == [] and list(docs.iterdir()) == []


def test_canon_init_takes_over_a_mounted_directory(volume, tmp_path):
    """启动时那行提示说的就是这条命令，得真能用。kb.git 里已经有别的内容时不混进去，另配一个远端就行。"""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("# a\n", encoding="utf-8")
    assert "canon init" in _one_line_about(B.bootstrap(volume(docs)), docs)
    bare = "kb.git"
    if volume.seeded:
        with pytest.raises(starter.StarterError, match="CANON_BARE_REPO"):
            starter.adopt(volume(docs))
        bare = "docs.git"
        B.bootstrap(volume(docs, bare))
    starter.adopt(volume(docs, bare))
    settings = volume(docs, bare)
    assert settings.writeback_enabled and readiness.full_check(docs, settings.maint_dir) is None
    assert any(line.startswith("索引") for line in B.bootstrap(settings)), "从此是 canon 管的线上副本，照常同步"


def test_hook_script_quotes_paths_for_sh():
    body = B.hook_script(
        "pre-receive", python="/app/.venv/bin/python", kb_root="/data/canon", db_path="/data/var/index.db", bare="/data/canon.git"
    )
    assert body.splitlines()[-1] == (
        "exec /app/.venv/bin/python -m canon.cli --kb-root /data/canon --db /data/var/index.db "
        "hook pre-receive --bare /data/canon.git"
    )
    spaced = B.hook_script("post-receive", python="C:/Program Files/py.exe", kb_root="D:/k b", db_path="D:/i.db", bare="D:/b")
    assert "'C:/Program Files/py.exe'" in spaced and "'D:/k b'" in spaced


def test_an_empty_volume_still_serves(vol):
    """Review Focus 3：bare 空着、线上副本不存在，服务照样起得来、探针绿。"""
    from canon.web.app import create_app

    B.bootstrap(vol)
    with TestClient(create_app(vol)) as c:
        assert c.get("/healthz/ready").status_code == 200
        assert c.get("/healthz/live").status_code == 200


def test_the_cli_runs_bootstrap(vol, monkeypatch, capsys):
    from canon import cli

    monkeypatch.setenv("CANON_BARE_REPO", str(vol.bare_repo))
    monkeypatch.setenv("CANON_STARTER", "0")
    rc = cli.main(["--kb-root", str(vol.kb_root), "--db", str(vol.db_path), "bootstrap"])
    assert rc == 0
    assert "钩子" in capsys.readouterr().out
    assert not vol.kb_root.exists()
