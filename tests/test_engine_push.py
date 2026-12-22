"""推送竞争与重推：真 git + 临时 bare 远端。"""

from __future__ import annotations

import json
import os
import sqlite3

import pytest

from conftest import commit_file, git
from canon.core.audit import recent
from canon.core.version import content_version
from canon.identity.access import viewer_for
from canon.identity.users import create_user
from canon.indexing.gitsync import GitError, bot_args, head_sha, rev_count
from canon.writeback import engine, readiness
from canon.writeback import sync as sync_mod
from canon.writeback.attribution import Attribution
from canon.writeback.engine import Change, Changeset, find_commit_with_trailer, land, push_pending
from canon.writeback.lock import BUSY, kb_write_lock

LISI = viewer_for("lisi", ["dev"], write_allowed=True, write_rules={"dev": (("program", True), ("llm", True))})
API = "program/apis/crm/crm-Customer.md"
DIRECT = Attribution(change_type="direct", author="lisi", edited_by="lisi")


@pytest.fixture
def kb(wb):
    create_user(wb.conn, "lisi", "pw-123456", roles=["dev"], display_name="李四")
    return wb


def _edit_api(kb):
    return Change(
        "edit",
        API,
        replacements=(("# crm · CustomerController", "# crm · 客户接口"),),
        base_version=content_version((kb.repo / API).read_bytes()),
    )


def _land(kb, attribution=DIRECT):
    return land(kb.conn, kb.settings, Changeset("改一笔", (_edit_api(kb),)), attribution, viewer=LISI)


def _race_once(monkeypatch, other, rel, text):
    """写前同步刚做完、还没推送时，让「维护者」抢先往 bare 仓库推一笔。"""
    real = sync_mod.sync_locked
    fired: list[str] = []

    def racing(conn, settings):
        result = real(conn, settings)
        if not fired:
            fired.append(commit_file(other, rel, text, "维护者抢先发布", push=True))
        return result

    monkeypatch.setattr(sync_mod, "sync_locked", racing)
    return fired


def test_a_race_on_a_different_file_is_rebased_and_pushed(kb, clone_of, monkeypatch):
    other = clone_of()
    fired = _race_once(
        monkeypatch, other, "llm/services/crm.md", "---\nservice: crm\nupdated: 2026-10-01\n---\n\n# 维护者改的\n"
    )
    landed = _land(kb)
    assert landed.ok and landed.pushed, landed.as_dict()
    assert git(kb.origin, "rev-parse", "main").strip() == landed.commit == head_sha(kb.repo)
    assert git(kb.repo, "rev-parse", "HEAD~1").strip() == fired[0], "维护者的提交原样留着，只 rebase 我这一个"
    assert git(kb.repo, "log", "-1", "--format=%an").strip() == "李四", "rebase 不换作者"
    assert "客户接口" in (kb.repo / API).read_text(encoding="utf-8")
    assert "维护者改的" in (kb.repo / "llm/services/crm.md").read_text(encoding="utf-8")
    row = kb.conn.execute("SELECT content_sha FROM doc WHERE path = ?", (API,)).fetchone()
    assert row["content_sha"] == landed.files[0].version


def test_a_race_on_the_same_file_undoes_the_local_commit(kb, clone_of, monkeypatch):
    other = clone_of()
    theirs = (other / API).read_text(encoding="utf-8") + "\n维护者加的一句\n"
    fired = _race_once(monkeypatch, other, API, theirs)
    landed = _land(kb)
    assert (landed.ok, landed.code) == (False, "push_conflict")
    assert "重新读取" in landed.reason
    assert [c["path"] for c in landed.conflicts] == [API]
    assert head_sha(kb.repo) == fired[0] == git(kb.origin, "rev-parse", "main").strip(), (
        "撤掉本地 commit，快进到远端那一版"
    )
    text = (kb.repo / API).read_text(encoding="utf-8")
    assert "维护者加的一句" in text and "客户接口" not in text, "同一个文件绝不自动合并"
    assert git(kb.repo, "status", "--porcelain") == ""
    row = kb.conn.execute("SELECT content_sha FROM doc WHERE path = ?", (API,)).fetchone()
    assert row["content_sha"] == content_version((kb.repo / API).read_bytes()), "索引跟着远端那一版"
    assert recent(kb.conn, action="kb_write_undone")
    assert not recent(kb.conn, action="kb_write")


def test_a_network_failure_keeps_the_commit_and_push_pending_retries(kb, tmp_path):
    good = str(kb.origin)
    git(kb.repo, "remote", "set-url", "origin", str(tmp_path / "nope.git"))
    landed = _land(kb)
    assert landed.ok and landed.pushed is False
    assert landed.push_paused is False, "网络失败是稍后自动重推，不是暂停"
    assert "稍后自动重推" in landed.reason
    assert "push_paused" not in landed.as_dict(), "as_dict 被审核台共用，push_paused 只由 write_kb 出口补"
    assert landed.as_dict()["note"] == landed.reason
    assert "客户接口" in (kb.repo / API).read_text(encoding="utf-8"), "服务端上的内容已经生效"
    assert push_pending(kb.conn, kb.settings).pushed is False, "远端还够不着"

    git(kb.repo, "remote", "set-url", "origin", good)
    result = push_pending(kb.conn, kb.settings)
    assert (result.pushed, result.unpushed) == (True, 0)
    assert git(kb.origin, "rev-parse", "main").strip() == landed.commit
    assert recent(kb.conn, action="kb_push_retry")


def test_push_pending_with_nothing_to_push(kb):
    assert push_pending(kb.conn, kb.settings) == engine.PushResult(True, 0, None)


def test_push_pending_rebases_disjoint_remote_work_first(kb, clone_of):
    commit_file(
        kb.repo, "program/pages/crm-管理端界面地图.md", "---\nupdated: 2026-10-01\n---\n\n# 本地\n", "推送失败留下的", as_bot=True
    )
    theirs = commit_file(clone_of(), "llm/services/crm.md", "---\nservice: crm\n---\n\n# 远端\n", "远端", push=True)
    result = push_pending(kb.conn, kb.settings)
    assert result.pushed is True
    assert git(kb.origin, "rev-parse", "main~1").strip() == theirs


def test_push_pending_never_rebases_a_commit_the_app_did_not_make(kb, clone_of):
    """未推送里有维护者手工做的提交 → 不 rebase、不推，标未就绪等 repair。"""
    mine = commit_file(kb.repo, "llm/services/notes.md", "# 手工提交\n", "维护者在线上副本里手工提交")
    theirs = commit_file(clone_of(), "llm/services/crm.md", "---\nservice: crm\n---\n\n# 远端\n", "远端", push=True)
    result = push_pending(kb.conn, kb.settings)
    assert result.pushed is False and "repair" in result.reason
    assert head_sha(kb.repo) == mine, "本地提交原样留着，没被改写"
    assert git(kb.origin, "rev-parse", "main").strip() == theirs
    assert readiness.cached(kb.conn).ready is False


def test_an_older_unpushed_commit_on_a_file_the_remote_just_changed_is_never_merged(kb, clone_of, monkeypatch):
    """更早推送失败留下的提交改了 X，推送时远端也刚改了 X：不 rebase（那是自动三方合并），停下等 repair。"""
    x = "llm/services/big.md"
    body = "---\nupdated: 2026-10-01\n---\n\n# big\n\n" + "".join(f"line {i}\n" for i in range(60))
    commit_file(kb.repo, x, body, "big", push=True)
    other = clone_of()
    commit_file(kb.repo, x, body.replace("line 1\n", "LOCAL line 1\n"), "推送失败留下的", as_bot=True)
    _race_once(monkeypatch, other, x, body.replace("line 58\n", "REMOTE line 58\n"))
    landed = _land(kb)
    assert landed.ok and landed.pushed is False
    assert "repair" in landed.reason
    assert landed.push_paused is True
    assert "LOCAL line 1" not in git(kb.origin, "show", f"main:{x}")
    text = (kb.repo / x).read_text(encoding="utf-8")
    assert "LOCAL line 1" in text and "REMOTE" not in text
    assert readiness.cached(kb.conn).ready is False


def test_a_foreign_commit_that_slipped_in_is_never_rebased_while_pushing(kb, clone_of, monkeypatch):
    """防御：推送被抢先、要 rebase 时，未推送里混着不是站内做的提交 → 不 rebase，pushed=False。"""
    other = clone_of()
    real = sync_mod.sync_locked
    fired: list[str] = []

    def racing(conn, settings):
        result = real(conn, settings)
        if not fired:
            commit_file(kb.repo, "llm/services/notes.md", "# 手工提交\n", "写前同步之后才冒出来的手工提交")
            fired.append(commit_file(other, "llm/services/crm.md", "---\nservice: crm\n---\n\n# 远端\n", "抢先", push=True))
        return result

    monkeypatch.setattr(sync_mod, "sync_locked", racing)
    landed = _land(kb)
    assert landed.ok and landed.pushed is False and "repair" in landed.reason
    assert landed.push_paused is True
    assert git(kb.origin, "rev-parse", "main").strip() == fired[0], "远端只有维护者那一笔"
    assert git(kb.repo, "log", "-1", "--format=%an").strip() == "李四", "本地提交没被 rebase 改写"
    assert readiness.cached(kb.conn).ready is False


def test_a_rejecting_hook_is_not_mistaken_for_a_race(kb):
    hook = kb.origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 钩子拒了 >&2\nexit 1\n", encoding="utf-8", newline="\n")
    os.chmod(hook, 0o755)
    landed = _land(kb)
    assert landed.ok and landed.pushed is False, "远端没前进：不是被抢先，是钩子 / 权限 / 磁盘"
    assert landed.push_paused is False, "钩子拒了：commit 留着等重推，不是暂停"
    assert rev_count(kb.repo, "@{u}..HEAD") == 1, "commit 留在工作副本，等重推"


def test_the_commit_of_a_proposal_can_be_found_by_its_trailer(kb):
    attribution = Attribution(change_type="proposal", author="lisi", proposed_by="lisi", proposal_id=7)
    landed = _land(kb, attribution)
    assert find_commit_with_trailer(kb.repo, "Proposal", 7) == landed.commit
    assert find_commit_with_trailer(kb.repo, "Proposal", 77) is None


# ── ──────────────────


def test_push_and_fetch_follow_the_upstreams_own_remote_not_a_hardcoded_origin(kb, tmp_path):
    """补充 1（``server`` 必须是跟 ``origin`` 不同的物理仓库，不然「永远推
    origin」的旧代码也会蒙混过关——两个远端名字指向同一个仓库时，推哪个看起来都「对」）。
    真实拓扑（``D:\\kb`` 式镜像）是 origin 还在、当前分支的上游却配在另一个远端名上。
    ``readiness.quick_check`` 要求 origin 这个名字存在，那是 readiness 自己的检查、不在
    本任务范围内，origin 原样留着；只把 upstream 改指到新加的、真正独立的 server 远端，
    落库要推去 server，origin 不该被碰；本地也不该再「还有未推送的提交」。

    自查：把这条测试临时改成 monkeypatch ``sync_mod._upstream_remote`` 恒定返回
    ``"origin"``，这条测试会红——落库会把提交推去 origin（能推成功，``landed.pushed``
    还是 True），但 ``server`` 的 main 不会动，``origin`` 的 main 会被碰，
    ``rev_count(... "@{u}..HEAD")`` 还会是 1（没推到真正的 upstream）。
    """
    server = tmp_path / "server.git"
    git(tmp_path, "clone", "-q", "--bare", str(kb.origin), str(server))
    before_origin = git(kb.origin, "rev-parse", "main").strip()
    git(kb.repo, "remote", "add", "server", str(server))
    git(kb.repo, "fetch", "-q", "server")
    git(kb.repo, "branch", "--set-upstream-to=server/main", "main")
    landed = _land(kb)
    assert landed.ok and landed.pushed, landed.as_dict()
    assert git(server, "rev-parse", "main").strip() == landed.commit == head_sha(kb.repo)
    assert git(kb.origin, "rev-parse", "main").strip() == before_origin, "origin 不该被碰"
    assert rev_count(kb.repo, "@{u}..HEAD") == 0


def test_a_successful_push_is_never_reported_as_not_pushed(kb, monkeypatch):
    """补充 2：push 的子进程已经成功之后，哪怕紧接着读 HEAD 出了 git 错误，也不能把这次
    推送报成 pushed=False——HEAD 要在每次尝试推送**之前**读好，成功就直接拿那个值用，
    不必推送成功之后再多问 git 一次。"""
    real_head_sha = engine.head_sha
    real_git_run = engine.git_run
    state = {"pushed": False}

    def flaky_head(root):
        if state["pushed"]:
            raise GitError("模拟 head_sha 在推送成功之后抖了一下")
        return real_head_sha(root)

    def watch_push(root, *args, **kwargs):
        proc = real_git_run(root, *args, **kwargs)
        if args[:1] == ("push",) and proc.returncode == 0:
            state["pushed"] = True
        return proc

    monkeypatch.setattr(engine, "head_sha", flaky_head)
    monkeypatch.setattr(engine, "git_run", watch_push)
    landed = _land(kb)
    assert landed.ok and landed.pushed is True, landed.as_dict()


def test_a_failed_kb_write_undone_audit_does_not_crash_the_push_conflict_report(kb, clone_of, monkeypatch):
    """补充 3：push_conflict 分支里写 kb_write_undone 审计这一步本身出错，也不能让
    land() 炸出去——跟 post-commit 的 kb_write 审计一样兜住，把问题带进 reason。"""
    other = clone_of()
    theirs = (other / API).read_text(encoding="utf-8") + "\n维护者加的一句\n"
    _race_once(monkeypatch, other, API, theirs)
    real_record = engine.audit.record

    def flaky_record(conn, actor, action, detail=None, now=None):
        if action == "kb_write_undone":
            raise RuntimeError("模拟审计写入失败（database is locked）")
        return real_record(conn, actor, action, detail, now)

    monkeypatch.setattr(engine.audit, "record", flaky_record)
    landed = _land(kb)
    assert (landed.ok, landed.code) == (False, "push_conflict")
    assert "重新读取" in landed.reason
    assert "kb_write_undone" in landed.reason and "审计" in landed.reason
    assert git(kb.repo, "status", "--porcelain") == ""


def test_the_kb_write_undone_audit_failure_detail_is_masked_for_non_admins(kb, clone_of, monkeypatch):
    """push_conflict 的 reason 里，kb_write_undone 审计失败那半句话原样
    带着异常原文——可能是 SQLite 内部诊断文本（"database is locked" 之类）。非 admin
    落库人不该看到这段原文，只有「这一步失败了」这件事本身（admin 才看原文）。"""
    other = clone_of()
    theirs = (other / API).read_text(encoding="utf-8") + "\n维护者加的一句\n"
    _race_once(monkeypatch, other, API, theirs)
    real_record = engine.audit.record

    def flaky_record(conn, actor, action, detail=None, now=None):
        if action == "kb_write_undone":
            raise RuntimeError("模拟审计写入失败（database is locked）")
        return real_record(conn, actor, action, detail, now)

    monkeypatch.setattr(engine.audit, "record", flaky_record)
    landed = _land(kb)  # LISI：非 admin
    assert (landed.ok, landed.code) == (False, "push_conflict")
    assert "database is locked" not in landed.reason
    assert "kb_write_undone" in landed.reason, "静态说明不算系统内部细节，不用遮"

    other2 = clone_of("other2")
    theirs2 = (other2 / API).read_text(encoding="utf-8") + "\n再来一次\n"
    _race_once(monkeypatch, other2, API, theirs2)
    admin_landed = land(
        kb.conn,
        kb.settings,
        Changeset("改一笔", (_edit_api(kb),)),
        Attribution(change_type="admin", author="boss", edited_by="boss"),
        viewer=viewer_for("boss", ["admin"], write_allowed=True),
    )
    assert (admin_landed.ok, admin_landed.code) == (False, "push_conflict")
    assert "database is locked" in admin_landed.reason, "admin 该看到原文"


# ── fix round 1 ──────────────────────────
def test_a_sync_error_right_after_the_undo_still_reports_push_conflict(kb, clone_of, monkeypatch):
    """reset --hard 已经把本地那个 commit 撤掉了，紧接着再同步又出 git 错——不能让这个
    异常漏到 _land_locked 的 except 里被当成「commit 还在，只是没推上去」：那样会返回
    ok=True / code=landed / 还带一条 kb_write 审计，但内容其实已经被撤销了。写前同步自己
    那一次（撤销之前，提供真正的竞争）要正常跑；只在 _push 撤销之后那一次再出错。"""
    other = clone_of()
    theirs = (other / API).read_text(encoding="utf-8") + "\n维护者加的一句\n"
    real_sync_locked = sync_mod.sync_locked
    calls = {"n": 0}

    def flaky(conn, settings):
        calls["n"] += 1
        if calls["n"] == 1:
            result = real_sync_locked(conn, settings)
            commit_file(other, API, theirs, "维护者抢先发布", push=True)
            return result
        raise GitError("模拟撤销之后再同步时 git 出错")

    monkeypatch.setattr(sync_mod, "sync_locked", flaky)
    landed = _land(kb)
    assert (landed.ok, landed.code) == (False, "push_conflict")
    assert recent(kb.conn, action="kb_write_undone")
    assert not recent(kb.conn, action="kb_write")


def test_mark_not_ready_raising_sqlite_error_in_the_older_unpushed_path_does_not_crash(kb, clone_of, monkeypatch):
    """「更早的未推送提交和远端改了同一批文件」分支里，mark_not_ready 自己
    写 meta 失败（模拟 sqlite3.OperationalError）——不能让 land() 把这个异常漏出去。"""
    x = "llm/services/big.md"
    body = "---\nupdated: 2026-10-01\n---\n\n# big\n\n" + "".join(f"line {i}\n" for i in range(60))
    commit_file(kb.repo, x, body, "big", push=True)
    other = clone_of()
    commit_file(kb.repo, x, body.replace("line 1\n", "LOCAL line 1\n"), "推送失败留下的", as_bot=True)
    _race_once(monkeypatch, other, x, body.replace("line 58\n", "REMOTE line 58\n"))

    def flaky_mark_not_ready(conn, reason):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(readiness, "mark_not_ready", flaky_mark_not_ready)
    landed = _land(kb)
    assert landed.ok and landed.pushed is False
    assert "repair" in landed.reason


def test_sync_raising_a_sqlite_error_right_after_the_undo_does_not_crash(kb, clone_of, monkeypatch):
    """撤销已经成功之后，再同步这一步抛的不是 GitError / NotReady，
    而是一个纯 SQLite 错误（比如 sync_locked 内部 set_meta 失败）——一样不能漏出去。"""
    other = clone_of()
    theirs = (other / API).read_text(encoding="utf-8") + "\n维护者加的一句\n"
    _race_once(monkeypatch, other, API, theirs)
    real_sync_locked = sync_mod.sync_locked
    calls = {"n": 0}

    def flaky(conn, settings):
        calls["n"] += 1
        if calls["n"] == 1:
            return real_sync_locked(conn, settings)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(sync_mod, "sync_locked", flaky)
    landed = _land(kb)
    assert (landed.ok, landed.code) == (False, "push_conflict")
    assert recent(kb.conn, action="kb_write_undone")


def test_find_commit_with_trailer_ignores_body_lines_that_merely_look_like_a_trailer(kb):
    """``Changeset.body`` 是调用者可控的文本，谁都能在正文里写一行 ``Proposal: 12``
    （``commit_message`` 总是在正文和真正的 trailer 块之间空一行，这一行永远进不了 trailer
    块）——不能让它劫持到这次落库上，得继续认那个真正带着 ``Proposal: 12`` trailer 的旧提交。"""
    real = land(
        kb.conn,
        kb.settings,
        Changeset("老提案落库", (_edit_api(kb),)),
        Attribution(change_type="proposal", author="lisi", proposed_by="lisi", proposal_id=12),
        viewer=LISI,
    )
    assert real.ok, real.as_dict()
    decoy_change = Change(
        "edit",
        API,
        replacements=(("# crm · 客户接口", "# crm · 客户接口 v2"),),
        base_version=content_version((kb.repo / API).read_bytes()),
    )
    decoy = land(
        kb.conn,
        kb.settings,
        Changeset(
            "后面这次改动，正文里恰好提了一句",
            (decoy_change,),
            body="这次改动的说明里有一行\nProposal: 12\n但这不是署名行。",
        ),
        Attribution(change_type="direct", author="lisi", edited_by="lisi"),
        viewer=LISI,
    )
    assert decoy.ok, decoy.as_dict()
    assert decoy.commit != real.commit
    assert find_commit_with_trailer(kb.repo, "Proposal", 12) == real.commit


def test_find_commit_with_trailer_does_not_match_on_a_numeric_prefix(kb):
    """按去空白之后的精确值比对，不是子串包含——1、123 都不该命中 12。"""
    landed = _land(kb, Attribution(change_type="proposal", author="lisi", proposed_by="lisi", proposal_id=12))
    assert find_commit_with_trailer(kb.repo, "Proposal", 1) is None
    assert find_commit_with_trailer(kb.repo, "Proposal", 123) is None
    assert find_commit_with_trailer(kb.repo, "Proposal", 12) == landed.commit


def test_push_pending_survives_a_failed_kb_push_retry_audit(kb, tmp_path, monkeypatch):
    """推送已经成功，紧接着写 kb_push_retry 审计这一步出错——不能让 push_pending 报
    pushed=False，更不能让异常漏出去。"""
    good = str(kb.origin)
    git(kb.repo, "remote", "set-url", "origin", str(tmp_path / "nope.git"))
    landed = _land(kb)
    assert landed.pushed is False
    git(kb.repo, "remote", "set-url", "origin", good)
    real_record = engine.audit.record

    def flaky_record(conn, actor, action, detail=None, now=None):
        if action == "kb_push_retry":
            raise RuntimeError("模拟审计写入失败")
        return real_record(conn, actor, action, detail, now)

    monkeypatch.setattr(engine.audit, "record", flaky_record)
    result = push_pending(kb.conn, kb.settings)
    assert result.pushed is True
    assert git(kb.origin, "rev-parse", "main").strip() == landed.commit


def test_when_rebase_fails_and_abort_also_fails_it_does_not_promise_a_retry(kb, clone_of, monkeypatch):
    """rebase 失败之后连 rebase --abort 都失败了——工作副本可能停在 rebase 中间，不能
    再说「稍后自动重推」（那是在许一个做不到的承诺），得老实说中止也没能成功、要管理员
    run repair。"""
    other = clone_of()
    _race_once(monkeypatch, other, "llm/services/crm.md", "---\nservice: crm\nupdated: 2026-10-01\n---\n\n# 维护者改的\n")
    real_git_run = engine.git_run

    class _Fake:
        returncode = 1
        stdout = ""
        stderr = "模拟 rebase 失败"

    def flaky(root, *args, **kwargs):
        if "rebase" in args:
            return _Fake()
        return real_git_run(root, *args, **kwargs)

    monkeypatch.setattr(engine, "git_run", flaky)
    landed = _land(kb)
    assert landed.ok and landed.pushed is False
    assert landed.reason == (
        "推送暂停：自动 rebase 失败且没能中止，请管理员运行 canon writeback repair；内容已在服务端生效"
    )
    assert landed.push_paused is True
    assert readiness.cached(kb.conn).ready is False


def test_when_the_undo_reset_fails_it_pauses_the_push_instead_of_reporting_a_conflict(kb, clone_of, monkeypatch):
    """撞了同一个文件、要 reset --hard 撤销本地 commit，可 reset 自己失败——
    本地那个 commit 其实还在，不能报成 push_conflict（那是在说「已经撤销」），得按推送暂停
    处理：ok=True、push_paused=True、标未就绪、等管理员 repair。"""
    other = clone_of()
    theirs = (other / API).read_text(encoding="utf-8") + "\n维护者加的一句\n"
    _race_once(monkeypatch, other, API, theirs)
    real_git_run = engine.git_run

    class _Fake:
        returncode = 1
        stdout = ""
        stderr = "模拟 reset 失败"

    def flaky(root, *args, **kwargs):
        if "reset" in args and "--hard" in args:
            return _Fake()
        return real_git_run(root, *args, **kwargs)

    monkeypatch.setattr(engine, "git_run", flaky)
    landed = _land(kb)
    assert landed.ok and landed.pushed is False, landed.as_dict()
    assert landed.code != "push_conflict"
    assert landed.push_paused is True
    assert landed.reason.startswith("推送暂停：")
    assert "撤销本地这次提交失败（模拟 reset 失败）" in landed.reason
    assert readiness.cached(kb.conn).ready is False
    assert "客户接口" in (kb.repo / API).read_text(encoding="utf-8"), "reset 没做成，本地提交还在"
    assert not recent(kb.conn, action="kb_write_undone")


def test_push_target_follows_the_branchs_own_merge_ref_not_a_same_named_one(kb, tmp_path):
    """推送目标要跟着 ``branch.<b>.merge`` 走，不是「远端有同名分支就推那个」——本地
    分支叫 main，上游却跟踪着 server 的 master：落库要推去 master，server 上不该冒出一个
    main（``git push <remote> HEAD`` 不给目的地时会按 push.default 推一个同名分支，正是
    这个旧行为要改掉）。"""
    server = tmp_path / "server.git"
    git(tmp_path, "init", "--bare", "-q", "-b", "master", str(server))
    git(kb.repo, "remote", "add", "srv", str(server))
    git(kb.repo, "push", "-q", "srv", "main:refs/heads/master")
    git(kb.repo, "fetch", "-q", "srv")
    git(kb.repo, "branch", "--set-upstream-to=srv/master", "main")
    landed = _land(kb)
    assert landed.ok and landed.pushed, landed.as_dict()
    assert git(server, "rev-parse", "master").strip() == landed.commit == head_sha(kb.repo)
    refs = git(server, "for-each-ref", "--format=%(refname)", "refs/heads").split()
    assert refs == ["refs/heads/master"], "server 上不该冒出一个 main"


def test_an_unpushed_human_commit_already_there_before_landing_blocks_any_rebase_on_a_race(kb, clone_of, monkeypatch):
    """落库之前，工作副本里已经躺着一个不是机器人做的未推送提交——就算随后真的撞上
    推送竞争，也不能把它一起 rebase 过去；得停下等 repair，不是报个网络失败就算了。"""
    mine = commit_file(kb.repo, "llm/services/notes.md", "# 手工提交\n", "维护者在线上副本里手工提交")
    other = clone_of()
    _race_once(monkeypatch, other, "llm/services/crm-other.md", "---\nupdated: 2026-10-01\n---\n\n# 别的\n")
    landed = _land(kb)
    assert landed.ok and landed.pushed is False
    assert landed.reason.startswith("推送暂停：")
    assert landed.push_paused is True
    assert "push_paused" not in landed.as_dict()
    assert git(kb.repo, "rev-parse", "HEAD~1").strip() == mine


def test_a_bot_commit_already_shared_via_a_mirror_remote_is_never_rebased(kb, clone_of, monkeypatch):
    """Bot 提交的身份不等于「没共享过」——如果这份工作副本还挂着别的远端（``D:\\kb``
    式镜像），这个提交可能早就从那边快进拿到过，不能当成「站内落库自己做的、还没推出去」
    那种可以安全 rebase 的提交。"""
    mine = commit_file(kb.repo, "llm/services/mirrored.md", "# 镜像过的\n", "站内落库但已经镜像过", as_bot=True)
    mirror = kb.repo.parent / "mirror.git"
    git(kb.repo.parent, "init", "--bare", "-q", str(mirror))
    git(kb.repo, "push", "-q", str(mirror), "HEAD:refs/heads/seen")
    git(kb.repo, "remote", "add", "mirror", str(mirror))
    git(kb.repo, "fetch", "-q", "mirror")
    other = clone_of()
    _race_once(monkeypatch, other, "llm/services/crm-other.md", "---\nupdated: 2026-10-01\n---\n\n# 别的\n")
    landed = _land(kb)
    assert landed.ok and landed.pushed is False
    assert "repair" in landed.reason
    assert git(kb.repo, "rev-parse", "HEAD~1").strip() == mine


def test_a_bot_authored_merge_commit_in_the_unpushed_range_is_never_rebased(kb, clone_of, monkeypatch):
    """哪怕提交者是 Bot，merge 提交本身就不能 rebase——rebase 一个 merge 相当于把
    它拆开重放，语义完全不对。"""
    git(kb.repo, "checkout", "-q", "-b", "tmp")
    commit_file(kb.repo, "llm/services/branch-a.md", "# 分支 A\n", "分支上的提交", as_bot=True)
    git(kb.repo, "checkout", "-q", "main")
    git(kb.repo, *bot_args(), "merge", "--no-ff", "-q", "-m", "合并", "tmp")
    merge_sha = head_sha(kb.repo)
    other = clone_of()
    _race_once(monkeypatch, other, "llm/services/crm-other.md", "---\nupdated: 2026-10-01\n---\n\n# 别的\n")
    landed = _land(kb)
    assert landed.ok and landed.pushed is False
    assert "repair" in landed.reason
    assert git(kb.repo, "rev-parse", "HEAD~1").strip() == merge_sha


def test_repeated_races_on_non_overlapping_files_exhaust_push_attempts(kb, clone_of, monkeypatch):
    """每次推都被抢先，但抢的从来不是同一批文件——该一直 rebase，直到用完
    PUSH_ATTEMPTS 次，最后老实说「推送一再被抢先」，不是报成别的错误。"""
    other = clone_of()
    real_git_run = engine.git_run
    pushes = {"n": 0}

    def racing(root, *args, **kwargs):
        if args[:1] == ("push",):
            pushes["n"] += 1
            git(other, "fetch", "-q", "origin")
            git(other, "reset", "-q", "--hard", "origin/main")
            commit_file(other, f"llm/services/race-{pushes['n']}.md", f"# race {pushes['n']}\n", "抢先", push=True)
        return real_git_run(root, *args, **kwargs)

    monkeypatch.setattr(engine, "git_run", racing)
    landed = _land(kb)
    assert landed.ok and landed.pushed is False
    assert "推送一再被抢先" in landed.reason
    assert pushes["n"] == engine.PUSH_ATTEMPTS


def test_a_clash_appearing_only_on_the_second_push_attempt_is_still_caught(kb, clone_of, monkeypatch):
    """第一次被抢先的时候没撞车（rebase 成功），第二次被抢先才真的撞上同一篇
    文件——撞车检测要在每一次尝试里都重新做一遍，不能只在第一次检查过。"""
    other = clone_of()
    real_git_run = engine.git_run
    state = {"n": 0}

    def racing(root, *args, **kwargs):
        if args[:1] == ("push",):
            state["n"] += 1
            git(other, "fetch", "-q", "origin")
            git(other, "reset", "-q", "--hard", "origin/main")
            if state["n"] == 1:
                commit_file(other, "llm/services/race-unrelated.md", "# 不相关\n", "第一次抢先", push=True)
            elif state["n"] == 2:
                theirs = (other / API).read_text(encoding="utf-8") + "\n第二次抢先也改了这篇\n"
                commit_file(other, API, theirs, "第二次抢先撞车了", push=True)
        return real_git_run(root, *args, **kwargs)

    monkeypatch.setattr(engine, "git_run", racing)
    landed = _land(kb)
    assert (landed.ok, landed.code) == (False, "push_conflict")
    assert head_sha(kb.repo) == git(kb.origin, "rev-parse", "main").strip()


def test_push_pending_reports_busy_as_unpushed_minus_one(kb):
    """push_pending 在锁被占着的时候等锁超时，要报 unpushed=-1，不是别的数字。"""
    with kb_write_lock(kb.settings.lock_path):
        result = push_pending(kb.conn, kb.settings, lock_timeout=0.2)
    assert result == engine.PushResult(False, -1, BUSY)


# ── fix round 2（复审 / _safe_head / fallback 的 clash 路径） ─────
def test_push_pending_survives_a_sqlite_error_from_sync_locked(kb, monkeypatch):
    """push_pending 里 ``except (sync_mod.NotReady, GitError)`` 接不住
    ``sync_locked`` 内部 reindex / set_meta 抛的纯 SQLite 错误——得放宽成
    ``except Exception``，不然这个异常会直接从 push_pending 漏出去。"""

    def broken(conn, settings):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(sync_mod, "sync_locked", broken)
    result = push_pending(kb.conn, kb.settings)
    assert result.pushed is False


def test_push_pending_survives_quick_check_raising(kb, monkeypatch):
    """``quick_check`` 本身不该抛，但 ``push_pending`` 绝不能把异常漏出去——
    这一步原来完全没有保护。"""

    def boom(root, maint_dir):
        raise RuntimeError("模拟就绪检查炸了")

    monkeypatch.setattr(readiness, "quick_check", boom)
    result = push_pending(kb.conn, kb.settings)
    assert result.pushed is False


def test_push_pending_survives_a_non_git_error_in_the_prep_block(kb, monkeypatch):
    """准备阶段（``_upstream_remote`` / ``_push_refspec`` / ``head_sha``）原来只接
    ``GitError``，宽成 ``except Exception``——纯 Python 异常（不是 git 子进程报错）也不该让
    push_pending 把它漏出去。"""
    commit_file(kb.repo, "llm/services/notes.md", "# 手工提交\n", "推送失败留下的", as_bot=True)

    def boom(root):
        raise RuntimeError("模拟 head_sha 抖了一下（不是 GitError）")

    monkeypatch.setattr(engine, "head_sha", boom)
    result = push_pending(kb.conn, kb.settings)
    assert result.pushed is False
    assert "推送准备阶段" in result.reason


def test_push_pending_survives_a_permission_error_in_quick_check(kb, monkeypatch):
    """quick_check 的 except 处理里原来直接调
    ``readiness.unpushed_count(root)``——那个函数只接 ``GitError``，git 子进程起不来的
    ``PermissionError``（不是 GitError）会从这个「异常处理分支」自己里面又漏出去，把
    本该兜住的 except 顶穿。"""
    from canon.indexing import gitsync

    def boom(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(gitsync.subprocess, "run", boom)
    result = push_pending(kb.conn, kb.settings)
    assert result.pushed is False
    assert result.unpushed == -1, "quick_check 都没过，算不出真实的未推送数，老实说 -1"


def test_push_pending_survives_the_write_lock_failing_to_open(kb, monkeypatch):
    """新 Important 第 3 条：kb_write_lock 自己开不了锁（mkdir / sqlite3.connect 失败）不是
    WriteBusy，原来会从这里漏出去。"""
    from contextlib import contextmanager

    @contextmanager
    def boom(path, *, timeout=engine.LOCK_TIMEOUT):
        raise OSError(13, "Permission denied")
        yield  # pragma: no cover

    monkeypatch.setattr(engine, "kb_write_lock", boom)
    result = push_pending(kb.conn, kb.settings)
    assert result.pushed is False
    assert result.unpushed == -1
    assert "写锁打不开" in result.reason


def test_a_raw_os_error_reading_head_after_the_undo_does_not_crash(kb, clone_of, monkeypatch):
    """_safe_head 复审：``reset --hard`` 撤销成功之后，读 HEAD 这一步如果不是 ``GitError``
    而是一个纯 ``OSError``（比如 git 这个可执行文件一时间起不来、spawn 不出子进程），也不能
    让 land() 把异常炸出来——``_safe_head`` 兜的是「读不到新 HEAD」这件事本身，不是某一种
    特定的异常类型。"""
    other = clone_of()
    theirs = (other / API).read_text(encoding="utf-8") + "\n维护者加的一句\n"
    _race_once(monkeypatch, other, API, theirs)
    real_head_sha = engine.head_sha
    real_git_run = engine.git_run
    state = {"reset": False}

    def watch(root, *args, **kwargs):
        proc = real_git_run(root, *args, **kwargs)
        if args[:2] == ("reset", "--hard") and proc.returncode == 0:
            state["reset"] = True
        return proc

    def flaky_head(root):
        if state["reset"]:
            raise OSError("模拟 git 子进程起不来")
        return real_head_sha(root)

    monkeypatch.setattr(engine, "git_run", watch)
    monkeypatch.setattr(engine, "head_sha", flaky_head)
    landed = _land(kb)
    assert (landed.ok, landed.code) == (False, "push_conflict")


def test_the_fallback_undone_path_reports_the_changesets_touched_paths_as_the_clash(kb, monkeypatch):
    """复审第 3 条：``_land_locked`` 自己那道最后防线（``_push`` 整个抛出来、但 HEAD 已经
    退回 base，说明撤销确实发生了）报 push_conflict 时，``clash``/``conflicts``/
    ``kb_write_undone`` 的 paths 不能是空的——就算不知道到底撞了哪个文件，这次变更集动到
    的文件总归是「撤销」这件事牵连到的那些。"""
    change = _edit_api(kb)
    before = head_sha(kb.repo)

    def fake_push(conn, settings, root, resolved, base):
        git(root, "reset", "--hard", "--quiet", base)
        raise RuntimeError("模拟 _push 自己兜不住、整个抛出来")

    monkeypatch.setattr(engine, "_push", fake_push)
    landed = land(kb.conn, kb.settings, Changeset("改一笔", (change,)), DIRECT, viewer=LISI)
    assert (landed.ok, landed.code) == (False, "push_conflict")
    assert [c["path"] for c in landed.conflicts] == [API]
    (row,) = recent(kb.conn, action="kb_write_undone")
    assert json.loads(row["detail"])["paths"] == [API]
    assert head_sha(kb.repo) == before
