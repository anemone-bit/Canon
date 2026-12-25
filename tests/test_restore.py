"""从备份恢复：docs/deployment.md 里写的命令原样拿来跑，只把容器里的路径换成临时目录。"""

from __future__ import annotations

import datetime
import re
import shutil
import subprocess

import pytest

from conftest import _quiet_config, commit_file, git
from test_deploy import ROOT, SH
from canon.core import backup
from canon.core.config import Settings
from canon.core.db import connect, init_schema
from canon.gitserve.bootstrap import bootstrap
from canon.identity.users import create_user, list_users
from canon.writeback import readiness

needs_sh = pytest.mark.skipif(SH is None, reason="没有 POSIX sh")


def follow_the_docs(about: str, **paths) -> None:
    """跑文档里提到 ``about`` 的那段容器内脚本。``paths``：容器里的顶层目录（``_`` 当 ``-``）换成哪儿。"""
    text = (ROOT / "docs" / "deployment.md").read_text(encoding="utf-8")
    (script,) = [body for body in re.findall(r"canon -c '\n(.*?)'\n", text, re.S) if about in body]
    for inside, outside in paths.items():
        script = re.sub(rf"(?<=\s)/{inside.replace('_', '-')}(?=[/\s])", outside.as_posix(), script + "\n")
    proc = subprocess.run([SH, "-ec", script], capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert proc.returncode == 0, proc.stderr


@pytest.fixture
def data(tmp_path):
    """停掉的站点：备份之后又出了事，出事那次写入还在 WAL 里（进程被杀，没来得及并回主库）。"""
    live, var = tmp_path / "live" / "index.db", tmp_path / "data" / "var"
    var.mkdir(parents=True)
    conn = connect(live)
    init_schema(conn)
    create_user(conn, "alice", "pw-1234567890", roles=["admin"])
    backup.backup_once(live, var / "backup", today=datetime.date(2026, 10, 14))
    conn.execute("DELETE FROM user")
    for suffix in ("", "-wal"):
        shutil.copyfile(f"{live}{suffix}", var / f"index.db{suffix}")
    (var / "index.db-shm").write_bytes(b"\0" * 32768)
    conn.close()
    return tmp_path / "data"


def _users(data) -> list[str]:
    conn = connect(data / "var" / "index.db")
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return [u.username for u in list_users(conn)]
    finally:
        conn.close()


@needs_sh
def test_the_documented_steps_bring_the_database_back(data):
    follow_the_docs("index.db-wal", data=data)
    assert _users(data) == ["alice"]


def test_the_leftover_wal_is_why_those_steps_delete_first(data):
    """只把备份覆盖上去：SQLite 会把旁边的旧 WAL 套上来，出事的那次写入又回来了。"""
    shutil.copyfile(data / "var" / "backup" / "index-20261014.db", data / "var" / "index.db")
    assert _users(data) == []


def _start(data) -> Settings:
    """容器启动的第一步，返回接下来 ``serve`` 看到的设置。"""
    env = {
        "CANON_KB_ROOT": str(data / "kb"),
        "CANON_DB_PATH": str(data / "var" / "index.db"),
        "CANON_BARE_REPO": str(data / "kb.git"),
    }
    bootstrap(Settings.from_env(env))
    return Settings.from_env(env)


@pytest.fixture
def written(data, tmp_path) -> str:
    """站点里写过一篇，也按文档克隆过一份 ``kb-backup``。返回那篇的 commit。"""
    _start(data)
    _quiet_config(data / "kb")
    commit = commit_file(data / "kb", "写过的.md", "# 写过的\n", "加一篇")
    git(data / "kb", "push", "-q")
    git(tmp_path, "clone", "-q", str(data / "kb.git"), "kb-backup")
    return commit


def _editable_at(settings, commit) -> bool:
    return (
        git(settings.kb_root, "rev-parse", "HEAD").strip() == commit
        and settings.writeback_enabled
        and readiness.full_check(settings.kb_root, settings.maint_dir) is None
    )


@needs_sh
def test_the_documented_steps_bring_the_knowledge_base_back(data, written, tmp_path):
    follow_the_docs("rm -rf /data/kb", data=data, kb_backup=tmp_path / "kb-backup")
    assert _editable_at(_start(data), written), "内容回来了，照常能在站内编辑"


@needs_sh
def test_the_documented_steps_move_the_site_to_another_machine(data, written, tmp_path):
    shutil.copytree(data / "var" / "backup", tmp_path / "canon-backup")
    moved = tmp_path / "新机器"
    moved.mkdir()
    follow_the_docs("mkdir -p /data/var", data=moved, **{"from": tmp_path})
    assert _editable_at(_start(moved), written)
    assert _users(moved) == ["alice"]
