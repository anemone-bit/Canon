"""就绪自检：写入口拿到的就绪状态与原因，以及 writeback repair。"""

from __future__ import annotations

import datetime
import os
import subprocess
import time

import pytest

from conftest import commit_file, git
from canon.core.audit import recent
from canon.core.config import WRITEBACK_OFF, Settings
from canon.core.db import get_meta
from canon.indexing.gitsync import head_sha
from canon.writeback import readiness
from canon.writeback.lock import kb_write_lock
from canon.writeback.repair import repair


def _conflicting_merge(repo):
    """在 repo 里造一个停在中间的 merge（README 两头都改了）。"""
    git(repo, "checkout", "-q", "-b", "side")
    commit_file(repo, "README.md", "# side\n", "side")
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "README.md", "# main\n", "main")
    proc = subprocess.run(["git", "merge", "side"], cwd=repo, capture_output=True)
    assert proc.returncode != 0, "这里就是要它冲突"


def test_a_clean_working_copy_with_an_upstream_is_ready(wb):
    r = readiness.refresh(wb.conn, wb.settings)
    assert (r.ready, r.reason, r.unpushed) == (True, None, 0)
    assert get_meta(wb.conn, readiness.META_READY) == "1"


def test_a_plain_directory_is_not_a_repository(tmp_path):
    (tmp_path / "kb").mkdir()
    assert "不是 git 仓库" in readiness.quick_check(tmp_path / "kb", tmp_path / "edit")


def test_a_directory_inside_some_other_repository_does_not_count(tmp_path):
    outer = tmp_path / "outer"
    outer.mkdir()
    git(outer, "init", "-q")
    (outer / "kb").mkdir()
    reason = readiness.quick_check(outer / "kb", tmp_path / "edit")
    assert "不是 git 仓库" in reason, "不许顺着父目录找到别人的仓库去写"


def test_no_origin(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    git(kb, "init", "-q")
    assert "origin" in readiness.quick_check(kb, tmp_path / "edit")


def test_no_upstream(wb):
    git(wb.repo, "branch", "--unset-upstream")
    assert "上游" in readiness.quick_check(wb.repo, wb.settings.maint_dir)


@pytest.mark.parametrize("dirt", ["modified", "untracked"])
def test_a_dirty_tree_points_the_maintainer_elsewhere(wb, dirt):
    if dirt == "modified":
        (wb.repo / "README.md").write_text("有人直接改了线上副本\n", encoding="utf-8")
    else:
        (wb.repo / "顺手放的.md").write_text("x\n", encoding="utf-8")
    reason = readiness.quick_check(wb.repo, wb.settings.maint_dir)
    assert "工作树不干净" in reason
    assert "克隆" in reason, "提示里点明批量维护该怎么做"
    assert "writeback repair" in reason


def test_a_merge_left_half_way_is_not_ready(wb):
    _conflicting_merge(wb.repo)
    assert "merge" in readiness.quick_check(wb.repo, wb.settings.maint_dir)


def test_an_unreachable_remote_fails_only_the_full_check(wb):
    git(wb.repo, "remote", "set-url", "origin", str(wb.repo.parent / "nope.git"))
    assert readiness.quick_check(wb.repo, wb.settings.maint_dir) is None
    assert "推送不通" in readiness.full_check(wb.repo, wb.settings.maint_dir)


def test_a_hung_remote_times_out_instead_of_blocking_the_lock(wb, monkeypatch):
    """挂起的远端不该让这次自检、以及它占着的写锁，一直卡住：``push --dry-run``
    超时当失败处理，状态落成「未就绪」、原因写清楚是超时，锁正常放掉——随后再拿一次
    立刻成功，不必等锁自己的默认超时（30 秒）。"""
    import subprocess as sp

    from canon.indexing import gitsync
    from canon.writeback.lock import kb_write_lock

    real_run = sp.run

    def hangs_on_push_dry_run(cmd, *args, **kwargs):
        if "push" in cmd and "--dry-run" in cmd:
            raise sp.TimeoutExpired(cmd, kwargs.get("timeout"))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(gitsync.subprocess, "run", hangs_on_push_dry_run)

    result = readiness.refresh(wb.conn, wb.settings)
    assert result.ready is False
    assert result.reason == readiness.TIMED_OUT_REASON

    with kb_write_lock(wb.settings.lock_path, timeout=1.0):
        pass


def test_a_detached_head_is_not_ready(wb):
    git(wb.repo, "checkout", "-q", "--detach", "HEAD")
    assert readiness.full_check(wb.repo, wb.settings.maint_dir) is not None
    assert readiness.evaluate(wb.conn, wb.settings).ready is False


def test_being_behind_the_remote_is_still_ready(wb, clone_of):
    commit_file(clone_of(), "README.md", "# 别处\n", "别处", push=True)
    assert readiness.full_check(wb.repo, wb.settings.maint_dir) is None, (
        "落后只是还没同步，写前同步会快进"
    )


def test_unpushed_commits_are_counted(wb):
    commit_file(wb.repo, "README.md", "# 本地\n", "本地")
    r = readiness.refresh(wb.conn, wb.settings)
    assert r.ready is True and r.unpushed == 1


def test_state_when_switched_off(wb):
    off = Settings(kb_root=wb.repo, db_path=wb.settings.db_path)
    assert readiness.state(wb.conn, off, is_admin=True) == {
        "enabled": False,
        "ready": False,
        "reason": WRITEBACK_OFF,
    }


def test_state_when_on(wb):
    assert readiness.state(wb.conn, wb.settings, is_admin=True) == {
        "enabled": True,
        "ready": True,
        "reason": None,
    }


def test_state_requires_is_admin_to_be_passed_explicitly(wb):
    """amendment (a)：``is_admin`` 不再有默认值——漏传直接报 TypeError，不能悄悄
    放行给所有人（之前的默认值是 ``True``，没有任何调用点依赖过它）。"""
    with pytest.raises(TypeError):
        readiness.state(wb.conn, wb.settings)


def test_the_first_look_in_a_process_is_a_real_check(tmp_path, conn):
    """meta 里写着「就绪」也不信：本进程第一次有人问一定真查一遍（= 启动时自检）。"""
    kb = tmp_path / "kb"
    kb.mkdir()
    settings = Settings(kb_root=kb, db_path=tmp_path / "index.db", writeback_enabled=True)
    readiness._store(conn, readiness.Readiness(True, None, "2026-10-01T00:00:00+08:00", 0))
    got = readiness.state(conn, settings, is_admin=True)
    assert got["ready"] is False and "不是 git 仓库" in got["reason"]


def test_a_ready_verdict_is_reused_for_an_hour(wb):
    first = readiness.refresh(wb.conn, wb.settings)
    (wb.repo / "README.md").write_text("脏了\n", encoding="utf-8")
    t0 = datetime.datetime.fromisoformat(first.checked_at)
    assert readiness.current(wb.conn, wb.settings, now=t0 + datetime.timedelta(minutes=30)).ready is True
    assert readiness.current(wb.conn, wb.settings, now=t0 + datetime.timedelta(minutes=90)).ready is False


def test_a_not_ready_verdict_is_rechecked_after_a_minute(wb):
    readiness.refresh(wb.conn, wb.settings)
    readiness.mark_not_ready(wb.conn, "刚才有人弄脏了")
    t0 = datetime.datetime.fromisoformat(readiness.cached(wb.conn).checked_at)
    soon = readiness.current(wb.conn, wb.settings, now=t0 + datetime.timedelta(seconds=30))
    assert (soon.ready, soon.reason) == (False, "刚才有人弄脏了")
    assert readiness.current(wb.conn, wb.settings, now=t0 + datetime.timedelta(minutes=2)).ready is True


def test_a_check_during_a_landing_does_not_mark_the_copy_dirty(wb):
    """落库写到一半时工作树本来就是脏的：自检等不到锁就用旧结论，不能把它记成未就绪。"""
    readiness.refresh(wb.conn, wb.settings)
    with kb_write_lock(wb.settings.lock_path):
        (wb.repo / "README.md").write_text("落库写到一半\n", encoding="utf-8")
        got = readiness.refresh(wb.conn, wb.settings, timeout=0.2)
        git(wb.repo, "checkout", "--", "README.md")
    assert got.ready is True
    assert get_meta(wb.conn, readiness.META_READY) == "1"


# ── repair ───────────────────────────────────────────────────────


def test_repair_reports_without_touching_anything(wb):
    (wb.repo / "README.md").write_text("误改\n", encoding="utf-8")
    report = repair(wb.conn, wb.settings)
    assert report.ready is False
    assert any("没提交的改动" in line for line in report.lines)
    assert any("--discard-uncommitted" in line for line in report.lines)
    assert (wb.repo / "README.md").read_text(encoding="utf-8") == "误改\n", "默认只报告"


def test_repair_can_discard_uncommitted_changes(wb):
    original = (wb.repo / "README.md").read_bytes()
    (wb.repo / "README.md").write_text("误改\n", encoding="utf-8")
    (wb.repo / "顺手放的.md").write_text("x\n", encoding="utf-8")
    report = repair(wb.conn, wb.settings, discard_uncommitted=True)
    assert report.ready is True
    assert (wb.repo / "README.md").read_bytes() == original
    assert not (wb.repo / "顺手放的.md").exists()
    assert any(r["action"] == "writeback_repair" for r in recent(wb.conn))


def test_repair_can_abort_a_half_done_merge(wb):
    _conflicting_merge(wb.repo)
    report = repair(wb.conn, wb.settings, discard_uncommitted=True)
    assert report.ready is True
    assert not (wb.repo / ".git" / "MERGE_HEAD").exists()


def test_repair_can_drop_unpushed_commits(wb):
    commit_file(wb.repo, "README.md", "# 本地\n", "本地")
    report = repair(wb.conn, wb.settings)
    assert any("没推到远端的提交" in line for line in report.lines)
    report = repair(wb.conn, wb.settings, discard_unpushed=True)
    assert head_sha(wb.repo) == git(wb.origin, "rev-parse", "main").strip()
    assert report.ready is True
    assert get_meta(wb.conn, "commit_sha") == head_sha(wb.repo), "丢掉提交后索引也要对齐"


def test_discard_unpushed_alone_refuses_when_the_tree_is_also_dirty(wb):
    """脏 + 未推送同时存在时，只给 --discard-unpushed 不许动——否则 reset --hard @{u}
    会把没提交的改动一起静默冲掉（复核发现的数据丢失路径）。"""
    commit_file(wb.repo, "README.md", "# 本地\n", "本地")
    unpushed_sha = head_sha(wb.repo)
    (wb.repo / "README.md").write_text("误改\n", encoding="utf-8")
    report = repair(wb.conn, wb.settings, discard_unpushed=True)
    assert any(
        "先处理没提交的改动（加 --discard-uncommitted）再丢弃未推送的提交" in line
        for line in report.lines
    )
    assert (wb.repo / "README.md").read_text(encoding="utf-8") == "误改\n", "没提交的改动必须原样还在"
    assert head_sha(wb.repo) == unpushed_sha, "未推送的提交必须原样还在，没被 reset 掉"
    assert head_sha(wb.repo) != git(wb.origin, "rev-parse", "main").strip()


def test_discard_unpushed_with_discard_uncommitted_still_discards_both(wb):
    """两个开关都给了：先清没提交的改动，再丢未推送的提交，和复核前的行为一致。"""
    original = (wb.repo / "README.md").read_bytes()
    commit_file(wb.repo, "README.md", "# 本地\n", "本地")
    (wb.repo / "README.md").write_text("误改\n", encoding="utf-8")
    report = repair(wb.conn, wb.settings, discard_uncommitted=True, discard_unpushed=True)
    assert report.ready is True
    assert (wb.repo / "README.md").read_bytes() == original
    assert head_sha(wb.repo) == git(wb.origin, "rev-parse", "main").strip()


def _index_lock(repo, *, minutes):
    """git 写到一半被强杀留下的锁。"""
    lock = repo / ".git" / "index.lock"
    lock.write_bytes(b"")
    then = time.time() - minutes * 60
    os.utime(lock, (then, then))
    return lock


def test_a_leftover_index_lock_is_not_ready(wb):
    _index_lock(wb.repo, minutes=0)
    reason = readiness.quick_check(wb.repo, wb.settings.maint_dir)
    assert "index.lock" in reason and "writeback repair" in reason


def test_repair_removes_an_index_lock_nobody_can_still_hold(wb):
    """容器在一次保存中间被杀：之后每次写入都失败，照提示修一次就该好。"""
    lock = _index_lock(wb.repo, minutes=30)
    report = repair(wb.conn, wb.settings)
    assert report.ready is True and not lock.exists()
    assert any("index.lock" in line and "30 分钟" in line for line in report.lines), "删了什么要说出来"
    assert any(r["action"] == "writeback_repair" for r in recent(wb.conn))
    commit_file(wb.repo, "README.md", "# 又能写了\n", "改一笔")


def test_repair_leaves_a_fresh_index_lock_alone(wb):
    """刚出现的锁可能还有 git 在用：不删，也不去做会撞上它的丢弃。"""
    lock = _index_lock(wb.repo, minutes=1)
    (wb.repo / "README.md").write_text("误改\n", encoding="utf-8")
    report = repair(wb.conn, wb.settings, discard_uncommitted=True)
    assert report.ready is False and lock.exists()
    assert any("10 分钟" in line for line in report.lines), "告诉他等多久再来"
    assert (wb.repo / "README.md").read_text(encoding="utf-8") == "误改\n"


def test_repair_clears_the_lock_before_discarding(wb):
    """写到一半被杀，锁和改动一起留下：一次就收拾干净。"""
    original = (wb.repo / "README.md").read_bytes()
    _index_lock(wb.repo, minutes=30)
    (wb.repo / "README.md").write_text("误改\n", encoding="utf-8")
    assert repair(wb.conn, wb.settings, discard_uncommitted=True).ready is True
    assert (wb.repo / "README.md").read_bytes() == original


def test_the_cli_status_and_repair(wb, capsys):
    from canon.cli import main

    base = ["--kb-root", str(wb.repo), "--db", str(wb.settings.db_path)]
    assert main([*base, "writeback", "status"]) == 0
    out = capsys.readouterr().out
    assert "就绪" in out and "未推送" in out
    (wb.repo / "README.md").write_text("误改\n", encoding="utf-8")
    assert main([*base, "writeback", "status"]) == 1
    assert main([*base, "writeback", "repair"]) == 1
    assert main([*base, "writeback", "repair", "--discard-uncommitted"]) == 0
