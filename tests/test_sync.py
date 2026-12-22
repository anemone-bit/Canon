"""写锁与写前同步：真 git + 同机 bare 远端。"""

from __future__ import annotations

import threading
import time

import pytest

from conftest import commit_file, git
from canon.core.db import get_meta
from canon.indexing.gitsync import BOT_EMAIL, bot_args, changed_paths, head_sha, rev_count
from canon.writeback.lock import BUSY, WriteBusy, kb_write_lock
from canon.writeback.sync import (
    META_SYNC_ERROR,
    META_SYNCED_AT,
    NotReady,
    foreign_unpushed,
    sync,
    sync_locked,
)


def _body(conn, path):
    row = conn.execute("SELECT body FROM doc WHERE path = ?", (path,)).fetchone()
    return None if row is None else row["body"]


# ── 写锁 ─────────────────────────────────────────────────────────


def test_the_lock_is_exclusive_and_times_out_with_a_readable_reason(tmp_path):
    lock = tmp_path / "var" / "kb-write.lock"
    with kb_write_lock(lock):
        with pytest.raises(WriteBusy) as exc:
            with kb_write_lock(lock, timeout=0.2):
                pass
    assert str(exc.value) == BUSY == "知识库正在写入，请稍后重试"
    with kb_write_lock(lock, timeout=0.2):
        pass  # 放掉之后立刻拿得到


def test_a_second_writer_waits_for_the_first(tmp_path):
    lock = tmp_path / "kb-write.lock"
    held = threading.Event()

    def holder():
        with kb_write_lock(lock):
            held.set()
            time.sleep(0.5)

    t = threading.Thread(target=holder)
    t.start()
    assert held.wait(5)
    started = time.monotonic()
    with kb_write_lock(lock, timeout=5):
        waited = time.monotonic() - started
    t.join()
    assert waited >= 0.3, "第二个写者要排队，不是直接失败"


def test_a_crashed_holder_releases_the_lock(tmp_path):
    lock = tmp_path / "kb-write.lock"
    with pytest.raises(RuntimeError):
        with kb_write_lock(lock):
            raise RuntimeError("落库到一半炸了")
    with kb_write_lock(lock, timeout=0.2):
        pass


# ── git 小工具 ───────────────────────────────────────────────────


def test_changed_paths_sees_every_file_and_both_ends_of_a_rename(wb):
    old = head_sha(wb.repo)
    git(wb.repo, "mv", "README.md", "READYOU.md")
    (wb.repo / "attachments" / "y.png").write_bytes(b"png")
    git(wb.repo, "add", "-A")
    git(wb.repo, "commit", "-qm", "mv")
    assert changed_paths(wb.repo, old, "HEAD") == {"README.md", "READYOU.md", "attachments/y.png"}


# ── 写前同步 ─────────────────────────────────────────────────────


def test_sync_fast_forwards_and_indexes_what_others_pushed(wb, clone_of):
    commit_file(
        clone_of(), "llm/services/新服务.md", "---\nupdated: 2026-10-01\n---\n\n# 新服务\n", "维护者发布", push=True
    )
    result = sync(wb.conn, wb.settings)
    assert result.fetch_error is None and result.fast_forwarded is True
    assert result.indexed == "incremental"
    assert head_sha(wb.repo) == git(wb.origin, "rev-parse", "main").strip()
    assert _body(wb.conn, "llm/services/新服务.md") is not None, "别人推上来的内容要一起索引进来"
    assert get_meta(wb.conn, "commit_sha") == head_sha(wb.repo)
    assert get_meta(wb.conn, META_SYNCED_AT)
    assert get_meta(wb.conn, META_SYNC_ERROR) == ""


def test_sync_when_nothing_changed_does_nothing(wb):
    result = sync(wb.conn, wb.settings)
    assert (result.fast_forwarded, result.rebased, result.indexed) == (False, 0, "none")


def test_unpushed_local_commits_are_rebased_onto_disjoint_remote_work(wb, clone_of):
    mine = commit_file(
        wb.repo,
        "program/pages/crm-管理端界面地图.md",
        "---\nupdated: 2026-10-01\n---\n\n# 本地改的\n",
        "推送失败留下的",
        as_bot=True,
    )
    commit_file(
        clone_of(),
        "llm/services/crm.md",
        "---\nservice: crm\nupdated: 2026-10-01\n---\n\n# 远端改的\n",
        "维护者发布",
        push=True,
    )
    result = sync(wb.conn, wb.settings)
    assert result.rebased == 1
    assert rev_count(wb.repo, "@{u}..HEAD") == 1, "只接到远端之上；推送是下一次落库 / 重推的事"
    assert git(wb.repo, "log", "-1", "--format=%s").strip() == "推送失败留下的"
    assert head_sha(wb.repo) != mine, "rebase 过，sha 变了"
    assert "远端改的" in _body(wb.conn, "llm/services/crm.md")
    assert "本地改的" in _body(wb.conn, "program/pages/crm-管理端界面地图.md")


def test_unpushed_commits_that_clash_with_remote_work_stop_the_sync(wb, clone_of):
    before = commit_file(wb.repo, "llm/services/crm.md", "---\nservice: crm\n---\n\n# 本地\n", "本地")
    commit_file(clone_of(), "llm/services/crm.md", "---\nservice: crm\n---\n\n# 远端\n", "远端", push=True)
    with pytest.raises(NotReady) as exc:
        sync(wb.conn, wb.settings)
    assert "llm/services/crm.md" in str(exc.value)
    assert "writeback repair" in str(exc.value)
    assert head_sha(wb.repo) == before, "停下来：不 rebase、不合并"
    assert not (wb.repo / ".git" / "rebase-merge").exists()


def test_sync_never_rebases_commits_the_app_did_not_make(wb, clone_of):
    """本机桥 / 维护者在这份副本上做的提交（含 merge）可能已在别的远端共享过：只停下，不改写。"""
    git(wb.repo, "checkout", "-q", "-b", "side")
    commit_file(wb.repo, "program/pages/crm-管理端界面地图.md", "---\nupdated: 2026-10-01\n---\n\n# side\n", "side")
    git(wb.repo, "checkout", "-q", "main")
    commit_file(wb.repo, "README.md", "# 本地\n", "本地")
    git(wb.repo, "merge", "-q", "--no-ff", "-m", "桥带进来的 merge", "side")
    before = head_sha(wb.repo)
    commit_file(clone_of(), "llm/services/crm.md", "---\nservice: crm\n---\n\n# 远端\n", "远端", push=True)
    with pytest.raises(NotReady) as exc:
        sync(wb.conn, wb.settings)
    assert "不是站内落库做的" in str(exc.value)
    assert head_sha(wb.repo) == before, "本地提交与 merge 原样留着"


def test_a_mirror_never_rebases_bot_commits_already_shared_on_another_remote(tmp_path, wb, clone_of):
    """修复：D:\\kb 这类镜像的 upstream 是 origin，但还挂着另一个远端（server）—— 站内落库
    推过去的 Bot 提交会先出现在 server 上、再被这份工作副本快进拿到。提交者是 Bot 不代表
    「从没共享过」：已经在 server 上的提交绝不能因为 origin 这边落后就被 rebase 改写 sha，
    否则 server 上还留着改写前的旧版本，两边就分叉了。"""
    server = tmp_path / "server.git"
    git(tmp_path, "clone", "-q", "--bare", str(wb.origin), str(server))
    srv = tmp_path / "srv"
    git(tmp_path, "clone", "-q", "-c", "core.autocrlf=false", str(server), str(srv))
    git(srv, "config", "user.email", "t@example.com")
    git(srv, "config", "user.name", "t")
    git(srv, "config", "core.autocrlf", "false")
    git(srv, "config", "commit.gpgsign", "false")
    shas = [
        commit_file(srv, f"program/pages/bot{i}.md", f"# bot {i}\n", f"站内落库 {i}", push=True, as_bot=True)
        for i in range(2)
    ]
    git(wb.repo, "remote", "add", "server", str(server))
    git(wb.repo, "fetch", "-q", "server")
    git(wb.repo, "merge", "--ff-only", "-q", "server/main")
    before = head_sha(wb.repo)
    assert rev_count(wb.repo, "@{u}..HEAD") == 2, "这两个 Bot 提交对 origin 来说还没推送"
    commit_file(clone_of("company"), "llm/services/crm.md", "---\nservice: crm\n---\n\n# 公司仓库\n", "公司仓库", push=True)
    with pytest.raises(NotReady) as exc:
        sync(wb.conn, wb.settings)
    assert "已经在别的远端出现过" in str(exc.value)
    assert head_sha(wb.repo) == before, "已在 server 上分享过的提交不能被改写"
    assert git(server, "rev-parse", "main").strip() == shas[-1], "server 上的历史原样留着"


def test_foreign_unpushed_lists_non_bot_commits_and_merges(wb):
    commit_file(wb.repo, "README.md", "# 机器人\n", "推送失败留下的", as_bot=True)
    assert foreign_unpushed(wb.repo) == []
    mine = commit_file(wb.repo, "README.md", "# 人\n", "本机的人提交的")
    (line,) = foreign_unpushed(wb.repo)
    assert line.startswith(mine)


def test_amending_a_bot_commit_makes_it_foreign(wb):
    """P2：committer 身份是 git 记的事实，不是「谁跑的那次 commit_file」——人用
    ``commit --amend`` 碰过的提交，提交者就不再是 Bot 了，必须算 foreign。"""
    commit_file(wb.repo, "README.md", "# bot\n", "bot", as_bot=True)
    git(wb.repo, "commit", "-q", "--amend", "-m", "人改了 bot 的提交")
    assert len(foreign_unpushed(wb.repo)) == 1


def test_an_engine_style_commit_with_a_human_author_and_bot_committer_is_not_foreign(wb):
    """P4：判定用的是提交者（``%ce``），不是作者（``%ae``）——引擎代人落库时作者是干活的人、
    提交者恒为 Bot，这类提交不该被当成 foreign。"""
    import os
    import subprocess

    (wb.repo / "README.md").write_text("# engine\n", encoding="utf-8")
    git(wb.repo, "add", "README.md")
    env = dict(os.environ, GIT_AUTHOR_NAME="alice", GIT_AUTHOR_EMAIL="alice@canon.local")
    subprocess.run(
        ["git", *bot_args(), "commit", "-qm", "engine"], cwd=wb.repo, env=env, check=True
    )
    assert foreign_unpushed(wb.repo) == []


def test_a_merge_committed_by_bot_is_still_foreign(wb):
    """P5：merge 判定靠父提交数（``len(parts) > 3``），和提交者是不是 Bot 无关——即便提交者是
    Bot，只要是 merge 就不能自动 rebase。"""
    git(wb.repo, "checkout", "-q", "-b", "side")
    commit_file(wb.repo, "program/pages/x.md", "# x\n", "x", as_bot=True)
    git(wb.repo, "checkout", "-q", "main")
    commit_file(wb.repo, "README.md", "# y\n", "y", as_bot=True)
    git(wb.repo, *bot_args(), "merge", "-q", "--no-ff", "-m", "bot merge", "side")
    lines = foreign_unpushed(wb.repo)
    assert len(lines) == 1
    assert BOT_EMAIL in lines[0]


def test_a_rebase_conflict_aborts_cleanly_and_leaves_no_trace(wb, clone_of):
    """P6a：rebase 真正冲突时（这里用目录改名 + 远端独立新增同名文件制造一个 raw path 比对
    漏不掉的 add/add 冲突）必须 ``rebase --abort`` 干净收场：HEAD 退回检查前、不留
    ``rebase-merge`` / ``rebase-apply``、工作树干净——不能把半成品状态留给下一次 sync 或
    管理员的 ``writeback repair``。"""
    other = clone_of()
    commit_file(other, "zz/a.md", "# a\n", "a", push=False)
    commit_file(other, "zz/b.md", "# b\n", "b", push=True)
    sync(wb.conn, wb.settings)  # 快进拿到 zz/
    mine = commit_file(wb.repo, "zz/c.md", "# c\n", "bot adds into zz", as_bot=True)
    git(other, "mv", "zz", "yy")
    commit_file(other, "yy/c.md", "# remote c\n", "rename dir + add yy/c.md", push=False)
    git(other, "push", "-q", "origin", "HEAD")
    with pytest.raises(NotReady) as exc:
        sync(wb.conn, wb.settings)
    assert "接到远端之上失败" in str(exc.value)
    assert head_sha(wb.repo) == mine
    assert not (wb.repo / ".git" / "rebase-merge").exists()
    assert not (wb.repo / ".git" / "rebase-apply").exists()
    assert git(wb.repo, "status", "--porcelain") == ""


def test_an_unreachable_remote_is_reported_not_raised(wb):
    git(wb.repo, "remote", "set-url", "origin", str(wb.repo.parent / "nope.git"))
    result = sync(wb.conn, wb.settings)
    assert result.fetch_error
    assert get_meta(wb.conn, META_SYNC_ERROR) == result.fetch_error


def test_sync_fetches_the_branchs_own_remote_not_a_hardcoded_origin(tmp_path, wb, clone_of):
    """修复：``@{u}`` 比的是 upstream 分支所在的那个远端，fetch 却硬编码 origin 就是白等——
    这份工作副本的 upstream 换成 ``server/main`` 后，sync 必须去 fetch ``server``，不是
    ``origin``。"""
    server = tmp_path / "server.git"
    git(tmp_path, "clone", "-q", "--bare", str(wb.origin), str(server))
    git(wb.repo, "remote", "add", "server", str(server))
    git(wb.repo, "fetch", "-q", "server")
    git(wb.repo, "branch", "-q", "--set-upstream-to=server/main", "main")
    srv = tmp_path / "srv"
    git(tmp_path, "clone", "-q", "-c", "core.autocrlf=false", str(server), str(srv))
    git(srv, "config", "user.email", "t@example.com")
    git(srv, "config", "user.name", "t")
    git(srv, "config", "core.autocrlf", "false")
    git(srv, "config", "commit.gpgsign", "false")
    commit_file(srv, "README.md", "# from server\n", "来自 server", push=True)
    result = sync(wb.conn, wb.settings)
    assert result.fetch_error is None and result.fast_forwarded is True
    assert head_sha(wb.repo) == git(server, "rev-parse", "main").strip()
    assert "from server" in _body(wb.conn, "README.md")


def test_no_baseline_means_a_full_rebuild(wb):
    wb.conn.execute("DELETE FROM meta WHERE key = 'commit_sha'")
    assert sync(wb.conn, wb.settings).indexed == "full"


def test_sync_waits_for_a_writer_holding_the_lock(wb):
    held = threading.Event()

    def holder():
        with kb_write_lock(wb.settings.lock_path):
            held.set()
            time.sleep(0.4)

    t = threading.Thread(target=holder)
    t.start()
    assert held.wait(5)
    started = time.monotonic()
    sync(wb.conn, wb.settings, timeout=5)
    t.join()
    assert time.monotonic() - started >= 0.2, "post-receive 触发的 sync 要排队等落库写完"


def test_sync_locked_does_not_take_the_lock_itself(wb):
    with kb_write_lock(wb.settings.lock_path):
        assert sync_locked(wb.conn, wb.settings).indexed == "none"


def test_sync_locked_refuses_to_rebase_if_head_moved_during_the_checks(wb, clone_of, monkeypatch):
    """修复：检查（clash / foreign）用的 head_at_check 和真正 rebase 时的 HEAD 必须是
    同一个——这里在 foreign 检查返回之前，模拟 HEAD 被别的东西（哪怕只是一次 amend）动了一下，
    验证最后那道「rebase 前再确认一遍」的闸门会拦下来，不会拿着旧检查结果去 rebase 新状态。"""
    import canon.writeback.sync as sync_mod

    commit_file(
        wb.repo,
        "program/pages/crm-管理端界面地图.md",
        "---\nupdated: 2026-10-01\n---\n\n# 本地改的\n",
        "推送失败留下的",
        as_bot=True,
    )
    commit_file(
        clone_of(),
        "llm/services/crm.md",
        "---\nservice: crm\nupdated: 2026-10-01\n---\n\n# 远端改的\n",
        "维护者发布",
        push=True,
    )
    real_foreign_unpushed = sync_mod.foreign_unpushed

    def racing_foreign_unpushed(root, **kwargs):
        git(root, "commit", "-q", "--amend", "--no-edit")  # 模拟检查期间 HEAD 被动了
        return real_foreign_unpushed(root, **kwargs)

    monkeypatch.setattr(sync_mod, "foreign_unpushed", racing_foreign_unpushed)
    with pytest.raises(NotReady) as exc:
        sync(wb.conn, wb.settings)
    assert "HEAD 和检查时不一致" in str(exc.value)


# ── CLI ──────────────────────────────────────────────────────────


def test_the_cli_sync_uses_the_shared_function(wb, clone_of, capsys):
    from canon.cli import main

    commit_file(clone_of(), "README.md", "# mini kb\n\n别处改的\n", "改 README", push=True)
    rc = main(["--kb-root", str(wb.repo), "--db", str(wb.settings.db_path), "sync"])
    assert rc == 0
    assert "增量完成" in capsys.readouterr().out
    assert "别处改的" in _body(wb.conn, "README.md")


def test_the_cli_sync_stops_on_a_clash(wb, clone_of, capsys):
    from canon.cli import main

    commit_file(wb.repo, "README.md", "# 本地\n", "本地")
    commit_file(clone_of(), "README.md", "# 远端\n", "远端", push=True)
    assert main(["--kb-root", str(wb.repo), "--db", str(wb.settings.db_path), "sync"]) == 1
    assert "writeback repair" in capsys.readouterr().err


def test_the_cli_index_waits_for_the_write_lock(wb):
    """canon index 也会和落库同时动工作副本：一样排队。"""
    from canon.cli import main

    held = threading.Event()

    def holder():
        with kb_write_lock(wb.settings.lock_path):
            held.set()
            time.sleep(0.4)

    t = threading.Thread(target=holder)
    t.start()
    assert held.wait(5)
    started = time.monotonic()
    assert main(["--kb-root", str(wb.repo), "--db", str(wb.settings.db_path), "index"]) == 0
    t.join()
    assert time.monotonic() - started >= 0.2
