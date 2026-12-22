"""canon bootstrap：空卷、已有 bare、已有线上副本三种起点，都能重复跑。起步内容见 test_starter.py。"""

from __future__ import annotations

import shutil

import pytest
from fastapi.testclient import TestClient

from conftest import _quiet_config, commit_file, git
from canon.core.config import Settings
from canon.core.db import connect, get_meta, init_schema
from canon.gitserve import bootstrap as B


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


def test_a_non_repo_live_dir_with_files_is_left_alone(vol, tmp_path, mini_kb):
    B.bootstrap(vol)
    _seed(tmp_path, vol, mini_kb)
    vol.kb_root.mkdir(parents=True)
    (vol.kb_root / "别人放的.txt").write_text("x", encoding="utf-8")
    with pytest.raises(B.BootstrapError, match="不是 git 仓库也不是空目录"):
        B.bootstrap(vol)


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
