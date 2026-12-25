"""提案落库（迁上落库引擎后）：冲突按版本判、署名行、push 失败不丢。"""

import dataclasses
import json

import pytest

from conftest import commit_file, git, parse_trailers
from canon.core.audit import recent
from canon.core.version import content_version
from canon.identity.access import viewer_for
from canon.identity.users import create_user
from canon.indexing.gitsync import GitError, head_sha
from canon.indexing.indexer import Indexer
from canon.writeback import engine, proposals, readiness, refusals
from canon.writeback import publish as publish_mod
from canon.writeback.proposals import Rejected, approve, get, mark_conflict, mark_merged, reject, submit
from canon.writeback.publish import (
    Conflict,
    PublishFailed,
    PushFailed,
    find_landed_commit,
    publish,
    publish_or_reason,
    publish_or_refusal,
    retry_push,
)
from canon.writeback.repair import repair

ADMIN = viewer_for("boss", ["admin"], write_allowed=True)
ADMIN_RO = viewer_for("boss", ["admin"])
DEV = viewer_for("dev1", ["dev"])
GOOD_FM = "---\nservice: crm\ncontroller: NewController\nevidence: 源码核实\nupdated: 2026-08-28\n---\n"
EVID = [{"kind": "source", "value": "src/Controllers/NewController.cs:42", "note": "入口"}]
DB_BODY = (
    "---\ndb: crm_db\nservice: crm\nrepo_env: demo-db\n"
    "baseline_date: 2026-08-28\nevidence: 实库提取(自动)\nupdated: 2026-08-28\n---\n"
    "\n# crm 库表结构\n\n改过的正文。\n"
)
DB = "program/databases/crm-库表结构.md"


@pytest.fixture
def kb(wb):
    """一个带 bare 远端的临时知识库，索引已建好；提案人与审核人都有账号（署名要显示名）。"""
    create_user(wb.conn, "boss", "pw-123456", roles=["admin"], display_name="老板")
    create_user(wb.conn, "dev1", "pw-123456", roles=["dev"], display_name="开发一")
    return wb


def _pending(conn, **kw):
    args = dict(
        kind="create",
        target_zone="program/apis",
        target_filename="crm-NewThing.md",
        content=GOOD_FM + "\n# 新东西\n",
        rationale="补一份漏掉的契约",
        evidence_refs=EVID,
    )
    args.update(kw)
    return submit(conn, DEV, **args)


def _approved(conn, **kw):
    return approve(conn, ADMIN, _pending(conn, **kw).id, "看过了")


def _approved_kind(conn, **kw):
    p = submit(conn, ADMIN, **kw)
    return approve(conn, ADMIN, p.id, "看过了")


def _edit_db(conn):
    return _approved(
        conn, kind="edit", target_basename="crm-库表结构", target_zone=None, target_filename=None, content=DB_BODY
    )


def _remote(kb):
    return git(kb.origin, "rev-parse", "main").strip()


def test_publish_writes_commits_and_pushes(kb):
    p = _approved(kb.conn)
    sha = publish(kb.conn, kb.settings, p, ADMIN)
    assert (kb.repo / "program/apis/crm-NewThing.md").read_text(encoding="utf-8").endswith("新东西\n")
    assert get(kb.conn, p.id).status == "merged"
    assert get(kb.conn, p.id).commit_sha == sha
    assert _remote(kb) == sha


def test_the_commit_is_signed_with_trailers(kb):
    p = _approved(kb.conn)
    publish(kb.conn, kb.settings, p, ADMIN)
    msg = git(kb.repo, "log", "-1", "--format=%B")
    assert msg.startswith(f"kb: 新增 crm-NewThing.md（提案 #{p.id}）")
    assert "理由：\n补一份漏掉的契约" in msg
    assert "依据：\n  - source: src/Controllers/NewController.cs:42（入口）" in msg
    t = parse_trailers(msg)
    assert t["Change-Type"] == ["proposal"]
    assert t["Proposal"] == [str(p.id)]
    assert t["Proposed-by"] == ["开发一 <dev1@canon.local>"]
    assert t["Reviewed-by"] == ["老板 <boss@canon.local>"]
    assert "Agent" not in t, "人工提案不带 Agent"


def test_agent_proposals_name_the_agent(kb):
    p = _approved(kb.conn, author_kind="agent", agent_name="my-code")
    publish(kb.conn, kb.settings, p, ADMIN)
    assert parse_trailers(git(kb.repo, "log", "-1", "--format=%B"))["Agent"] == ["my-code"]


def test_the_proposer_is_the_author_and_the_bot_commits(kb):
    publish(kb.conn, kb.settings, _approved(kb.conn), ADMIN)
    who = git(kb.repo, "log", "-1", "--format=%an <%ae>|%cn <%ce>").strip()
    assert who == "开发一 <dev1@canon.local>|Canon Bot <canon-bot@localhost>"


def test_an_admin_direct_apply_is_signed_as_admin(kb):
    p = _approved_kind(
        kb.conn,
        kind="create",
        target_zone="program/apis",
        target_filename="crm-Direct.md",
        content=GOOD_FM + "\n# 直改\n",
        rationale="管理员直接改",
        evidence_refs=EVID,
    )
    publish(kb.conn, kb.settings, p, ADMIN, change_type="admin")
    t = parse_trailers(git(kb.repo, "log", "-1", "--format=%B"))
    assert t["Change-Type"] == ["admin"]
    assert t["Edited-by"] == ["老板 <boss@canon.local>"]
    assert t["Proposal"] == [str(p.id)]
    assert git(kb.repo, "log", "-1", "--format=%an").strip() == "老板"


def test_editing_an_existing_document_lands_at_its_real_path(kb):
    publish(kb.conn, kb.settings, _edit_db(kb.conn), ADMIN)
    assert "改过的正文" in (kb.repo / DB).read_text(encoding="utf-8")


def test_submission_records_the_target_version(kb):
    assert _edit_db(kb.conn).base_version == content_version((kb.repo / DB).read_bytes())
    assert _approved(kb.conn, target_filename="crm-Other.md").base_version is None, "新建没有基础版本"


def test_a_changed_target_is_a_conflict_and_nothing_is_written(kb):
    """绝不自动三方合并——语义冲突机器判不了。"""
    p = _edit_db(kb.conn)
    target = kb.repo / DB
    commit_file(kb.repo, DB, target.read_text(encoding="utf-8") + "\n别人先改了。\n", "别人的改动")
    before = target.read_bytes()
    with pytest.raises(Conflict):
        publish(kb.conn, kb.settings, p, ADMIN)
    assert get(kb.conn, p.id).status == "conflict"
    assert "请基于最新版重提" in get(kb.conn, p.id).review_note
    assert target.read_bytes() == before, "冲突时一个字节都不许写"


def test_a_legacy_row_without_a_version_falls_back_to_the_base_commit(kb):
    p = _edit_db(kb.conn)
    kb.conn.execute("UPDATE proposal SET base_version = NULL WHERE id = ?", (p.id,))
    commit_file(kb.repo, DB, (kb.repo / DB).read_text(encoding="utf-8") + "\n别人改了\n", "别人的改动")
    with pytest.raises(Conflict):
        publish(kb.conn, kb.settings, get(kb.conn, p.id), ADMIN)
    assert get(kb.conn, p.id).status == "conflict"


def test_creating_where_someone_already_committed_a_file_is_a_conflict(kb):
    p = _approved(kb.conn)
    commit_file(kb.repo, "program/apis/crm-NewThing.md", "# 别人先建了\n", "别人先建")
    with pytest.raises(Conflict):
        publish(kb.conn, kb.settings, p, ADMIN)
    assert get(kb.conn, p.id).status == "conflict"


def test_untracked_junk_in_the_working_copy_stops_publishing(kb):
    p = _approved(kb.conn)
    (kb.repo / "program/apis/crm-NewThing.md").write_text("# 有人直接放了个文件\n", encoding="utf-8")
    with pytest.raises(PublishFailed) as exc:
        publish(kb.conn, kb.settings, p, ADMIN)
    assert "工作树不干净" in str(exc.value)
    assert get(kb.conn, p.id).status == "approved_pending_push", "不是提案的错：状态不动，修好可重试"


def test_a_read_only_lander_cannot_publish(kb):
    p = _approved(kb.conn)
    with pytest.raises(PublishFailed) as exc:
        publish(kb.conn, kb.settings, p, ADMIN_RO)
    assert "只读" in str(exc.value)
    assert get(kb.conn, p.id).status == "approved_pending_push"
    assert not (kb.repo / "program/apis/crm-NewThing.md").exists()


def test_a_gate_that_fails_at_publish_time_marks_a_conflict(kb):
    """提交时链着的文档在审核期间被删了：落库那一刻闸门 4 不过。"""
    p = _approved(kb.conn, content=GOOD_FM + "\n见 [[crm-管理端界面地图]]\n")
    git(kb.repo, "rm", "-q", "program/pages/crm-管理端界面地图.md")
    git(kb.repo, "commit", "-qm", "别人删了")
    with pytest.raises(Conflict):
        publish(kb.conn, kb.settings, p, ADMIN)
    got = get(kb.conn, p.id)
    assert got.status == "conflict" and "闸门" in got.review_note


def test_push_failure_keeps_the_proposal_retryable(kb, tmp_path):
    """push 失败，提案保持「已通过待推送」，可重试，不丢。"""
    git(kb.repo, "remote", "set-url", "origin", str(tmp_path / "no-such-remote"))
    p = _approved(kb.conn)
    with pytest.raises(PushFailed) as exc:
        publish(kb.conn, kb.settings, p, ADMIN)
    assert get(kb.conn, p.id).status == "approved_pending_push"
    assert exc.value.commit_sha and get(kb.conn, p.id).commit_sha == exc.value.commit_sha
    assert any(r["action"] == "proposal_push_failed" for r in recent(kb.conn))

    git(kb.repo, "remote", "set-url", "origin", str(kb.origin))
    sha = retry_push(kb.conn, kb.settings, get(kb.conn, p.id), ADMIN)
    assert get(kb.conn, p.id).status == "merged"
    assert _remote(kb) == sha


def test_retrying_a_proposal_that_never_committed_publishes_it(kb):
    p = _approved(kb.conn)
    (kb.repo / "README.md").write_text("脏了\n", encoding="utf-8")
    with pytest.raises(PublishFailed):
        publish(kb.conn, kb.settings, p, ADMIN)
    git(kb.repo, "checkout", "--", "README.md")
    sha = retry_push(kb.conn, kb.settings, get(kb.conn, p.id), ADMIN)
    assert get(kb.conn, p.id).status == "merged" and _remote(kb) == sha


def test_retrying_after_the_commit_was_discarded_lands_it_again(kb, tmp_path):
    """记下的 commit 被 repair --discard-unpushed 丢了：不能凭旧 sha 标 merged，要整条再落。"""
    git(kb.repo, "remote", "set-url", "origin", str(tmp_path / "no-such-remote"))
    p = _approved(kb.conn)
    with pytest.raises(PushFailed):
        publish(kb.conn, kb.settings, p, ADMIN)
    git(kb.repo, "remote", "set-url", "origin", str(kb.origin))
    assert repair(kb.conn, kb.settings, discard_unpushed=True).ready
    assert not (kb.repo / "program/apis/crm-NewThing.md").exists(), "那次提交真的丢了"

    # 再落出来的提交可能和丢掉的那个逐字节相同（同一秒、同一父提交），所以不比 sha，比远端
    sha = retry_push(kb.conn, kb.settings, get(kb.conn, p.id), ADMIN)
    assert _remote(kb) == sha, "旧代码会凭丢掉的 sha 标 merged，远端却什么都没有"
    got = get(kb.conn, p.id)
    assert (got.status, got.commit_sha) == ("merged", sha)
    assert (kb.repo / "program/apis/crm-NewThing.md").is_file()
    assert recent(kb.conn, action="proposal_commit_lost")


def _overridden(conn, filename, content):
    """admin 提交时覆盖了闸门（缺 frontmatter）的提案。"""
    p = submit(
        conn,
        ADMIN,
        kind="create",
        target_zone="program/apis",
        target_filename=filename,
        content=content,
        rationale="先落再补",
        evidence_refs=EVID,
        override_gates=True,
    )
    return approve(conn, ADMIN, p.id, "看过了")


def test_publish_only_overrides_the_gates_overridden_at_submission(kb):
    """提交时覆盖过 frontmatter_fields，落库时只放行它；落库那一刻新冒出来的 error 照样拦。"""
    ok = _overridden(kb.conn, "crm-Bare.md", "# 没有 frontmatter\n")
    publish(kb.conn, kb.settings, ok, ADMIN, push=False)
    assert parse_trailers(git(kb.repo, "log", "-1", "--format=%B"))["Gates-Overridden"] == ["frontmatter_fields"]

    late = _overridden(kb.conn, "crm-Bare2.md", "# 没有 frontmatter\n\n见 [[crm-管理端界面地图]]\n")
    git(kb.repo, "rm", "-q", "program/pages/crm-管理端界面地图.md")
    git(kb.repo, "commit", "-qm", "别人删了")
    with pytest.raises(Conflict):
        publish(kb.conn, kb.settings, late, ADMIN, push=False)
    got = get(kb.conn, late.id)
    assert got.status == "conflict" and "闸门" in got.review_note
    assert not (kb.repo / "program/apis/crm-Bare2.md").exists()


def test_only_approved_proposals_can_be_published(kb):
    p = submit(
        kb.conn,
        DEV,
        kind="create",
        target_zone="program/apis",
        target_filename="crm-Pending.md",
        content=GOOD_FM + "\n# x\n",
        rationale="r",
        evidence_refs=EVID,
    )
    with pytest.raises(ValueError, match="已通过待推送"):
        publish(kb.conn, kb.settings, p, ADMIN)


def test_publish_without_push_still_merges(kb):
    sha = publish(kb.conn, kb.settings, _approved(kb.conn), ADMIN, push=False)
    assert head_sha(kb.repo) == sha
    assert _remote(kb) != sha


def test_merge_is_audited(kb):
    publish(kb.conn, kb.settings, _approved(kb.conn), ADMIN)
    assert len([r for r in recent(kb.conn) if r["action"] == "proposal_merged"]) == 1
    assert len(recent(kb.conn, action="kb_write")) == 1, "引擎那一条也在"


# ── Landed.commit 是 None：按署名找回 sha ────────────
def _wrap_land_nulling_commit(monkeypatch):
    """包一层真的 land：提交 / push 都照常发生，只是回来的 Landed.commit 被抹成 None——
    模拟 engine._safe_head 在 commit 之后读不到新 HEAD 的那种情况。"""
    real_land = engine.land

    def wrapped(*a, **kw):
        landed = real_land(*a, **kw)
        return dataclasses.replace(landed, commit=None) if landed.ok else landed

    monkeypatch.setattr(engine, "land", wrapped)


def test_a_missing_landed_commit_is_recovered_by_trailer(kb, monkeypatch):
    """(a) Landed.commit 是 None，但真提交已经落了：按 Proposal 署名把 sha 找回来，标 merged。"""
    _wrap_land_nulling_commit(monkeypatch)
    p = _approved(kb.conn)
    sha = publish(kb.conn, kb.settings, p, ADMIN)
    assert sha, "必须找回一个真的 sha，不是空字符串"
    assert get(kb.conn, p.id).status == "merged"
    assert get(kb.conn, p.id).commit_sha == sha
    assert _remote(kb) == sha
    found = engine.find_commit_with_trailer(kb.repo, "Proposal", p.id)
    assert found == sha, "这个 sha 必须是真能用署名查到的那个提交"


def test_when_the_trailer_cannot_be_found_either_publish_fails_without_a_sha(kb, monkeypatch):
    """(b) Landed.commit 是 None，且按署名也找不到（模拟）：publish 报错，状态不动、commit_sha 为空。

    这里 push 其实是成功的（真实的 land 没有被动过手脚，只有 ``.commit`` 被抹掉）——
    消息和审计动作都不能说成「没推上去」，得说「已经落库并推送成功，只是暂时核实不到提交号」。
    """
    _wrap_land_nulling_commit(monkeypatch)
    monkeypatch.setattr(engine, "find_commit_with_trailer", lambda *a, **kw: None)
    p = _approved(kb.conn)
    with pytest.raises(PushFailed) as exc:
        publish(kb.conn, kb.settings, p, ADMIN)
    assert "已落库" in str(exc.value) and "推送成功" in str(exc.value)
    assert "没推上去" not in str(exc.value)
    assert exc.value.commit_sha == ""
    got = get(kb.conn, p.id)
    assert got.status == "approved_pending_push"
    assert not got.commit_sha
    assert any(r["action"] == "proposal_sha_unknown" for r in recent(kb.conn))
    assert not any(r["action"] == "proposal_push_failed" for r in recent(kb.conn))


def test_when_sha_is_unknown_and_the_push_genuinely_failed_the_reason_is_included(kb, tmp_path, monkeypatch):
    """这次是真的没推上去（远端坏了），sha 也读不到——这种才叫 proposal_push_failed，
    消息里要把 landed.reason（真正的推送失败原因）带出来，不能是一句空话。"""
    git(kb.repo, "remote", "set-url", "origin", str(tmp_path / "no-such-remote"))
    _wrap_land_nulling_commit(monkeypatch)
    monkeypatch.setattr(engine, "find_commit_with_trailer", lambda *a, **kw: None)
    p = _approved(kb.conn)
    with pytest.raises(PushFailed) as exc:
        publish(kb.conn, kb.settings, p, ADMIN)
    assert "推送失败" in str(exc.value), str(exc.value)
    assert any(r["action"] == "proposal_push_failed" for r in recent(kb.conn))
    assert not any(r["action"] == "proposal_sha_unknown" for r in recent(kb.conn))
    got = get(kb.conn, p.id)
    assert got.status == "approved_pending_push"
    assert not got.commit_sha


def test_publish_when_the_trailer_lookup_itself_fails_is_a_push_failure_not_a_landing(kb, monkeypatch):
    """Landed.commit 是 None，按署名查的时候 git 本身出错（不是「没有」，是「问不出来」）
    ——必须是 PushFailed、状态不动，不能被当成「没找到」去标别的东西。"""
    _wrap_land_nulling_commit(monkeypatch)

    def boom(*a, **kw):
        raise engine.GitError("模拟 git 挂了")

    monkeypatch.setattr(engine, "find_commit_with_trailer", boom)
    p = _approved(kb.conn)
    with pytest.raises(PushFailed) as exc:
        publish(kb.conn, kb.settings, p, ADMIN)
    assert "git 出错" in str(exc.value)
    got = get(kb.conn, p.id)
    assert got.status == "approved_pending_push"
    assert not got.commit_sha


def test_retry_push_on_a_committed_but_untracked_proposal_does_not_re_land(kb, monkeypatch):
    """(c) commit 真的在历史里，但提案的 commit_sha 是空的（例如上一个测试那种局面）：
    retry_push 必须先按署名认出它、补上 commit_sha，再走“已 commit”那条路——绝不重新落一次。"""
    _wrap_land_nulling_commit(monkeypatch)
    monkeypatch.setattr(engine, "find_commit_with_trailer", lambda *a, **kw: None)
    p = _approved(kb.conn)
    with pytest.raises(PushFailed):
        publish(kb.conn, kb.settings, p, ADMIN)
    assert not get(kb.conn, p.id).commit_sha

    monkeypatch.undo()  # 恢复真的 land / find_commit_with_trailer——commit 其实已经在历史里了

    sha = retry_push(kb.conn, kb.settings, get(kb.conn, p.id), ADMIN)
    got = get(kb.conn, p.id)
    assert (got.status, got.commit_sha) == ("merged", sha)
    assert _remote(kb) == sha
    recovered = recent(kb.conn, action="proposal_commit_recovered")
    assert recovered and sha in recovered[0]["detail"], "按署名找回 commit 这一步要留痕"

    # 数一遍历史里有真 trailer（不是正文里凑巧一行字）``Proposal: <id>`` 的提交，和
    # engine.find_commit_with_trailer 用同一种解析方式——不许重新落一次。
    log = git(
        kb.repo,
        "log",
        "--format=%H%x1f%(trailers:key=Proposal,valueonly,unfold,separator=%x1f)",
        "HEAD",
    )
    hits = []
    for line in log.splitlines():
        h, _, rest = line.partition("\x1f")
        values = [v.strip() for v in rest.split("\x1f") if v.strip()]
        if str(p.id) in values:
            hits.append(h)
    assert len(hits) == 1, f"不许重新落一次，应当只有一个带这个 Proposal 署名的提交，实际：{hits}"


def test_retry_push_does_not_mistake_an_older_commit_with_the_same_number_for_its_own(kb):
    """换了索引库，提案编号从头来过：历史里同号、又动过同一篇的旧提交，不是这一条落的，重推要真的落一次。"""
    old = publish(kb.conn, kb.settings, _edit_db(kb.conn), ADMIN)
    kb.conn.execute("DELETE FROM proposal")
    kb.conn.execute("DELETE FROM sqlite_sequence WHERE name = 'proposal'")
    p = _approved_kind(
        kb.conn,
        kind="edit",
        target_basename="crm-库表结构",
        content=DB_BODY + "\n又补一句。\n",
        rationale="再补一句",
        evidence_refs=EVID,
    )
    assert p.id == 1 and not p.commit_sha, "编号要真的撞上"

    sha = retry_push(kb.conn, kb.settings, p, ADMIN)
    assert sha != old and "又补一句" in (kb.repo / DB).read_text(encoding="utf-8")
    assert (get(kb.conn, p.id).status, _remote(kb)) == ("merged", sha)


def test_retry_push_when_the_trailer_lookup_itself_fails_does_not_clear_or_re_land(kb, monkeypatch):
    """已经 commit 过、正在确认有没有推上去那一步，按署名查历史的时候 git 本身出错——
    「问不出来」不是「没有」：不能 clear_commit，更不能趁机重新落一次，必须是 PushFailed
    且状态原样不动。"""
    git(kb.repo, "remote", "set-url", "origin", str(kb.repo / "no-such-remote"))
    p = _approved(kb.conn)
    with pytest.raises(PushFailed):
        publish(kb.conn, kb.settings, p, ADMIN)
    stuck = get(kb.conn, p.id)
    assert stuck.status == "approved_pending_push" and stuck.commit_sha

    git(kb.repo, "remote", "set-url", "origin", str(kb.origin))  # push_pending 这次真能推上去

    def boom(*a, **kw):
        raise engine.GitError("模拟 git 挂了")

    monkeypatch.setattr(engine, "find_commit_with_trailer", boom)
    with pytest.raises(PushFailed):
        retry_push(kb.conn, kb.settings, get(kb.conn, p.id), ADMIN)
    got = get(kb.conn, p.id)
    assert got.status == "approved_pending_push"
    assert got.commit_sha == stuck.commit_sha, "问不出来不能被当成丢了，commit_sha 不许被清掉"

    # 还是只有那一个提交——没有因为这次失败的重推就多落一份
    log = git(
        kb.repo,
        "log",
        "--format=%H%x1f%(trailers:key=Proposal,valueonly,unfold,separator=%x1f)",
        "HEAD",
    )
    hits = [
        line.partition("\x1f")[0]
        for line in log.splitlines()
        if str(p.id) in [v.strip() for v in line.partition("\x1f")[2].split("\x1f") if v.strip()]
    ]
    assert len(hits) == 1, f"不许重新落一次，实际：{hits}"


def test_concurrent_mark_conflict_cannot_unmerge_an_already_merged_proposal(kb):
    """两次并发的 publish 竞争同一条提案——后到的那次判定成冲突，不能把先到的那次
    已经落定的 merged 状态又改回去。"""
    p = _approved(kb.conn)
    mark_merged(kb.conn, p.id, "deadbeefdeadbeef")
    mark_conflict(kb.conn, p.id, "racing publish 判定的冲突")
    got = get(kb.conn, p.id)
    assert got.status == "merged"
    assert got.commit_sha == "deadbeefdeadbeef"


def _meanwhile(monkeypatch, act):
    """在一次审核读完状态、还没落笔的那一刻，让另一个人先办完 ``act``。"""
    real = proposals._require_writable

    def interleave(viewer):
        monkeypatch.setattr(proposals, "_require_writable", real)
        act()
        real(viewer)

    monkeypatch.setattr(proposals, "_require_writable", interleave)


def _reviews(kb, pid):
    return [r["action"] for r in recent(kb.conn) if r["action"] in ("proposal_approve", "proposal_reject")
            and json.loads(r["detail"])["id"] == pid]


def test_a_rejection_a_moment_late_cannot_overwrite_what_already_landed(kb, monkeypatch):
    """甲点拒绝、乙点批准只差一瞬，乙的先落库了：甲要被告知，不能把记录改成「已拒绝」。"""
    p = _pending(kb.conn)
    _meanwhile(monkeypatch, lambda: publish(kb.conn, kb.settings, approve(kb.conn, ADMIN, p.id, "好"), ADMIN))
    with pytest.raises(ValueError, match="merged") as exc:
        reject(kb.conn, ADMIN, p.id, "先留着")
    assert exc.value.kind == "wrong_status"
    got = get(kb.conn, p.id)
    assert (got.status, got.review_note) == ("merged", "好")
    assert _reviews(kb, p.id) == ["proposal_approve"], "没生效的审核不留「已拒绝」的痕迹"


def test_a_commit_made_meanwhile_cannot_be_rejected(kb, monkeypatch):
    """状态还是「待推送」，但内容这一刻已经 commit 了：照样拒绝不了。"""
    p = _approved(kb.conn)
    _meanwhile(monkeypatch, lambda: proposals.mark_committed(kb.conn, p.id, "deadbeefdeadbeef"))
    with pytest.raises(ValueError) as exc:
        reject(kb.conn, ADMIN, p.id, "先留着")
    assert exc.value.kind == "wrong_status"
    assert get(kb.conn, p.id).status == "approved_pending_push"


def test_only_one_of_two_simultaneous_approvals_goes_through(kb, monkeypatch):
    """两个都通过的话会各落一次库。"""
    p = _pending(kb.conn)
    _meanwhile(monkeypatch, lambda: approve(kb.conn, ADMIN, p.id, "先到的"))
    with pytest.raises(ValueError) as exc:
        approve(kb.conn, ADMIN, p.id, "后到的")
    assert exc.value.kind == "wrong_status"
    assert get(kb.conn, p.id).review_note == "先到的" and _reviews(kb, p.id) == ["proposal_approve"]


def test_admin_override_still_refuses_the_sensitive_zone(kb):
    """admin 提交时覆盖闸门（override_gates=True），绝不能盖过 path_allowed——
    sensitive/ 这道硬墙任何人都不能覆盖，当场拒收，什么都不排队。"""
    with pytest.raises(Rejected):
        submit(
            kb.conn,
            ADMIN,
            kind="create",
            target_zone="sensitive",
            target_filename="crm-Leak.md",
            content="# 不该入库\n",
            rationale="试一下硬墙",
            evidence_refs=EVID,
            override_gates=True,
        )
    assert kb.conn.execute("SELECT count(*) FROM proposal").fetchone()[0] == 0


def test_an_admin_direct_apply_retried_keeps_change_type_admin(kb):
    """管理员直改（``_apply_now`` 的等价物：approve 时记 change_type="admin"）第一次
    落库失败，重推必须还是 Change-Type: admin + Edited-by，不能滑回默认的 proposal。"""
    p = submit(
        kb.conn,
        ADMIN,
        kind="create",
        target_zone="program/apis",
        target_filename="crm-AdminDirect.md",
        content=GOOD_FM + "\n# 管理员直改\n",
        rationale="管理员直接改",
        evidence_refs=EVID,
    )
    p = approve(kb.conn, ADMIN, p.id, "管理员直接操作", change_type="admin")
    assert get(kb.conn, p.id).change_type == "admin"

    target = kb.repo / "program/apis/crm-AdminDirect.md"
    target.write_text("# 有人抢先放了个文件\n", encoding="utf-8")
    with pytest.raises(PublishFailed):
        publish(kb.conn, kb.settings, p, ADMIN, change_type="admin")
    assert get(kb.conn, p.id).status == "approved_pending_push"
    target.unlink()

    sha = retry_push(kb.conn, kb.settings, get(kb.conn, p.id), ADMIN)
    assert get(kb.conn, p.id).status == "merged"
    t = parse_trailers(git(kb.repo, "log", "-1", "--format=%B"))
    assert t["Change-Type"] == ["admin"]
    assert t["Edited-by"] == ["老板 <boss@canon.local>"]
    assert sha and _remote(kb) == sha


def test_a_legacy_row_without_a_version_catches_an_unfetched_remote_edit(kb, clone_of):
    """旧行没有 base_version，远端已经被另一个工作副本推了一笔，本地还没 fetch——本地
    git log 看不出任何变动，旧代码会据此判定「没变」，引擎也就跳过版本比对，直接拿同步后的
    内容覆盖。必须在锁内、写前同步之后，拿 base_commit 那一版重算的版本号去比对实际内容。
    """
    p = _edit_db(kb.conn)
    kb.conn.execute("UPDATE proposal SET base_version = NULL WHERE id = ?", (p.id,))

    other = clone_of("maintainer")
    remote_text = (other / DB).read_text(encoding="utf-8") + "\n维护者在别的工作副本改的。\n"
    commit_file(other, DB, remote_text, "维护者直接推的改动", push=True)
    remote_head = git(other, "rev-parse", "HEAD").strip()

    # kb.repo 本地完全不知道这件事——从没 fetch 过，changed_since_base 在这里注定看不出来。
    with pytest.raises(Conflict):
        publish(kb.conn, kb.settings, get(kb.conn, p.id), ADMIN)
    got = get(kb.conn, p.id)
    assert got.status == "conflict"
    # 引擎的写前同步已经把远端那笔拉下来了：工作副本现在就是维护者推的那个内容，一个新
    # commit 都没有——不是被我们的提案覆盖了，也不是停在旧内容上凭空报错。
    assert (kb.repo / DB).read_text(encoding="utf-8") == remote_text
    assert head_sha(kb.repo) == remote_head


# ── fix round 2：剩余 / ────────────────


def test_a_chinese_filename_proposal_recovers_correctly_on_retry(kb, tmp_path):
    """git 默认的 core.quotepath 把非 ASCII 文件名转义成八进制转义串，核对「commit
    有没有真的动过这个文件」如果不加 -z / core.quotepath=false 就永远匹配不上——中文文件名
    的提案一重推就被误判成「提交丢了」，白白再落一次（还可能因为同步到了远端的新状态而
    冲突）。"""
    git(kb.repo, "remote", "set-url", "origin", str(tmp_path / "no-such-remote"))
    p = _edit_db(kb.conn)
    with pytest.raises(PushFailed):
        publish(kb.conn, kb.settings, p, ADMIN)
    stuck = get(kb.conn, p.id)
    assert stuck.commit_sha

    git(kb.repo, "remote", "set-url", "origin", str(kb.origin))
    sha = retry_push(kb.conn, kb.settings, get(kb.conn, p.id), ADMIN)
    got = get(kb.conn, p.id)
    assert (got.status, got.commit_sha) == ("merged", sha)
    assert sha == stuck.commit_sha, "不该因为误判丢了就重新落一次，sha 应该还是原来那个"
    assert _remote(kb) == sha


def test_a_trailer_match_on_a_different_path_is_treated_as_not_found(kb, monkeypatch):
    """按署名查到了一个 sha，但它动的根本不是这条提案该落的那个**精确路径**——
    数据库重建之后 id 复用的典型局面：同一个文件名，这次该落的目录不一样。如果只按
    basename/stem 比对（round 1 的做法），会被同名文件的旧提交骗过去；create / move 必须
    核对精确落点才拦得住。"""
    other = _approved_kind(
        kb.conn,
        kind="create",
        target_zone="program/apis",
        target_dir="member",
        target_filename="crm-Reused.md",
        content=GOOD_FM + "\n# 另一边\n",
        rationale="占个位置",
        evidence_refs=EVID,
    )
    other_sha = publish(kb.conn, kb.settings, other, ADMIN, push=False)

    # 腾出这个 basename（模拟它后来被删掉/搬走了），好让同名文件能在别的目录重新提交——
    # unique_filename 闸门只看 doc 索引，不看 git 历史。
    kb.conn.execute("DELETE FROM doc WHERE basename = 'crm-Reused'")

    p = submit(
        kb.conn,
        DEV,
        kind="create",
        target_zone="program/apis",
        target_filename="crm-Reused.md",
        content=GOOD_FM + "\n# 另一个位置\n",
        rationale="另一次提交",
        evidence_refs=EVID,
    )
    assert p.target_path == "program/apis/crm-Reused.md", "顶层，不是 member/ 下那个"
    monkeypatch.setattr(engine, "find_commit_with_trailer", lambda *a, **kw: other_sha)
    assert find_landed_commit(kb.conn, kb.settings, p) is None


def test_retry_push_when_the_touch_check_itself_fails_does_not_clear_or_re_land(kb, monkeypatch):
    """trailer 本身能查到，但核对「有没有真的动过这条提案的东西」这一步 git 出错
    ——同样是「问不出来」，不是「没有」：必须是 PushFailed、commit_sha 不变、不许重新落
    一次。"""
    git(kb.repo, "remote", "set-url", "origin", str(kb.repo / "no-such-remote"))
    p = _approved(kb.conn)
    with pytest.raises(PushFailed):
        publish(kb.conn, kb.settings, p, ADMIN)
    stuck = get(kb.conn, p.id)
    assert stuck.commit_sha

    git(kb.repo, "remote", "set-url", "origin", str(kb.origin))

    def boom(*a, **kw):
        raise GitError("模拟核对这一步 git 挂了")

    monkeypatch.setattr(publish_mod, "_touched_paths", boom)
    with pytest.raises(PushFailed):
        retry_push(kb.conn, kb.settings, get(kb.conn, p.id), ADMIN)
    got = get(kb.conn, p.id)
    assert got.status == "approved_pending_push"
    assert got.commit_sha == stuck.commit_sha, "问不出来不能被当成丢了，commit_sha 不许被清掉"

    log = git(
        kb.repo,
        "log",
        "--format=%H%x1f%(trailers:key=Proposal,valueonly,unfold,separator=%x1f)",
        "HEAD",
    )
    hits = [
        line.partition("\x1f")[0]
        for line in log.splitlines()
        if str(p.id) in [v.strip() for v in line.partition("\x1f")[2].split("\x1f") if v.strip()]
    ]
    assert len(hits) == 1, f"不许重新落一次，实际：{hits}"


def test_a_reject_racing_with_in_flight_landing_still_lands_as_merged(kb, monkeypatch):
    """刻意认下这个结果——落库进行到一半时提案被
    拒了，落库完成之后终态必须是 merged（内容真的在 git 里、也推上去了），不能停在
    rejected 那个谎称「没发生」的状态上。"""
    p = _approved(kb.conn)
    real_land = engine.land

    def wrapped(*a, **kw):
        # 模拟「落库进行到一半时被拒」：在真正落库之前把状态改成 rejected。
        reject(kb.conn, ADMIN, p.id, "有人正好在这时候拒了")
        return real_land(*a, **kw)

    monkeypatch.setattr(engine, "land", wrapped)
    sha = publish(kb.conn, kb.settings, p, ADMIN)
    got = get(kb.conn, p.id)
    assert got.status == "merged"
    assert got.commit_sha == sha


def test_a_late_conflict_cannot_unmerge_an_already_merged_proposal_and_it_is_audited(kb, monkeypatch):
    """两次并发的 publish 竞争同一条提案——先到的那次已经真落库成功、标成
    merged；后到的那次（走的是 publish 这条「publish-path」）判定成冲突，不能把 merged
    改回去，而且这次「没真的生效」要留痕（不能装作什么都没发生）。"""
    p = _approved(kb.conn)

    def wrapped(*a, **kw):
        # 模拟「另一次 publish 已经抢先把它落库、标成 merged 了」。
        already = mark_merged(kb.conn, p.id, "deadbeefdeadbeef")
        assert already.status == "merged"
        return engine.Landed(ok=False, code="conflict", reason="模拟撞车")

    monkeypatch.setattr(engine, "land", wrapped)
    with pytest.raises(Conflict):
        publish(kb.conn, kb.settings, p, ADMIN)
    got = get(kb.conn, p.id)
    assert got.status == "merged"
    assert got.commit_sha == "deadbeefdeadbeef"
    skipped = recent(kb.conn, action="proposal_state_skipped")
    assert skipped, "没真的生效这件事必须留痕"
    assert "conflict" in skipped[0]["detail"] and "merged" in skipped[0]["detail"]


def test_an_unchanged_legacy_row_with_autocrlf_lands(kb):
    """旧行按 ``git show`` 的原始（未经 smudge 过滤器处理）字节算版本号，``core.
    autocrlf=true`` 的工作副本里会跟磁盘上 checkout 出来的 CRLF 字节对不上，把一笔其实没变
    的内容误判成冲突。必须用 ``git cat-file --filters``，吐出来的字节才跟工作树一致。

    构造手法：先用 LF 显式写一份内容并提交（这时 autocrlf 还关着，原样入库——不依赖
    mini_kb 夹具本身在这台机器上检出成什么样子，那个受本机系统级 autocrlf 影响，不可控）；
    再开 autocrlf、强制重新 checkout，磁盘上的字节才会变成 CRLF，而仓库里存的 blob
    还是当初那份 LF——这正是「仓库存的和检出的不一致」的真实样子。
    """
    target = kb.repo / DB
    target.write_bytes(DB_BODY.encode("utf-8"))
    git(kb.repo, "add", "--", DB)
    git(kb.repo, "commit", "-qm", "基准内容（LF 入库）")
    Indexer(kb.conn).full_rebuild(kb.repo, commit_sha=head_sha(kb.repo))

    git(kb.repo, "config", "core.autocrlf", "true")
    target.unlink()
    git(kb.repo, "checkout", "--", DB)
    assert b"\r\n" in target.read_bytes(), "没检出成 CRLF，这个测试没测到东西"

    new_body = DB_BODY.replace("改过的正文", "又改了一遍")
    p = _approved(
        kb.conn, kind="edit", target_basename="crm-库表结构", target_zone=None, target_filename=None,
        content=new_body,
    )
    kb.conn.execute("UPDATE proposal SET base_version = NULL WHERE id = ?", (p.id,))

    sha = publish(kb.conn, kb.settings, get(kb.conn, p.id), ADMIN)
    assert get(kb.conn, p.id).status == "merged"
    assert "又改了一遍" in target.read_text(encoding="utf-8")
    assert sha


def test_a_legacy_row_whose_side_branch_base_deleted_the_file_is_a_conflict(kb):
    """``base_commit`` 落在一个侧支上——那个侧支把目标文件删了，不是 HEAD
    的祖先。``changed_since_base`` 的本地预检（``base_commit..HEAD``）在这种方向上看不出
    任何变动（侧支是 HEAD 的后代，不是祖先），只能靠 ``_legacy_base_version`` 去判。round 2
    靠字符串匹配 git 的报错文案猜「是不是没有这个路径」，没盖住 git 对「路径在 HEAD 有、在
    这个具体 base 没有」的另一种报法（``exists on disk, but not in '<base>'``），于是被当成
    「问不出来」的临时故障（``PublishFailed``），而不是「这个路径在 base 压根不存在」的
    ``Conflict``。跑两遍，确认不是偶然碰对。
    """
    git(kb.repo, "checkout", "-q", "-b", "side")
    git(kb.repo, "rm", "-q", DB)
    git(kb.repo, "commit", "-qm", "侧支：删掉它")
    side_sha = head_sha(kb.repo)
    git(kb.repo, "checkout", "-q", "main")
    assert (kb.repo / DB).is_file(), "切回 main 之后文件应该还在"

    for attempt in range(2):
        p = _edit_db(kb.conn)
        kb.conn.execute(
            "UPDATE proposal SET base_version = NULL, base_commit = ? WHERE id = ?",
            (side_sha, p.id),
        )
        with pytest.raises(Conflict):
            publish(kb.conn, kb.settings, get(kb.conn, p.id), ADMIN)
        assert get(kb.conn, p.id).status == "conflict", f"第 {attempt + 1} 次"


def test_a_completely_bogus_base_commit_is_still_a_conflict(kb):
    """``base_commit`` 压根不是一个合法的 git 对象——不管是被
    ``changed_since_base`` 的异常兜底逮住，还是落到 ``_legacy_base_version`` 这边，结论都
    必须是 Conflict，不能是 PublishFailed。"""
    p = _edit_db(kb.conn)
    kb.conn.execute(
        "UPDATE proposal SET base_version = NULL, base_commit = ? WHERE id = ?",
        ("0" * 40, p.id),
    )
    with pytest.raises(Conflict):
        publish(kb.conn, kb.settings, get(kb.conn, p.id), ADMIN)
    assert get(kb.conn, p.id).status == "conflict"


def test_a_transient_failure_reading_the_legacy_baseline_is_not_a_permanent_conflict(kb, monkeypatch):
    """读旧行基准版本时 git 本身出了别的故障（不是「那时候没有这个文件」）——不能判成
    永久冲突，这只是暂时读不出来，状态不动，可以重试。"""

    def boom(root, rev, path):
        raise GitError("模拟磁盘满了")

    monkeypatch.setattr(publish_mod, "_git_filtered_bytes", boom)
    p = _edit_db(kb.conn)
    kb.conn.execute("UPDATE proposal SET base_version = NULL WHERE id = ?", (p.id,))
    with pytest.raises(PublishFailed):
        publish(kb.conn, kb.settings, get(kb.conn, p.id), ADMIN)
    got = get(kb.conn, p.id)
    assert got.status == "approved_pending_push"


def test_retrying_an_admin_direct_apply_credits_the_original_applier_not_the_retrier(kb):
    """另一个 admin 帮着重推直改的提案，署名必须还是原来做直改的那个人
    （``reviewed_by``），不能变成帮着重推的这个人。"""
    create_user(kb.conn, "admin2", "pw-123456", roles=["admin"], display_name="管理员二")
    admin2 = viewer_for("admin2", ["admin"], write_allowed=True)

    p = submit(
        kb.conn,
        ADMIN,
        kind="create",
        target_zone="program/apis",
        target_filename="crm-AdminDirect2.md",
        content=GOOD_FM + "\n# 另一人重推\n",
        rationale="管理员直接改",
        evidence_refs=EVID,
    )
    p = approve(kb.conn, ADMIN, p.id, "管理员直接操作", change_type="admin")  # ADMIN = boss

    target = kb.repo / "program/apis/crm-AdminDirect2.md"
    target.write_text("# 有人抢先放了个文件\n", encoding="utf-8")
    with pytest.raises(PublishFailed):
        publish(kb.conn, kb.settings, p, ADMIN, change_type="admin")
    target.unlink()

    sha = retry_push(kb.conn, kb.settings, get(kb.conn, p.id), admin2)  # 另一个 admin 重推
    assert get(kb.conn, p.id).status == "merged"
    t = parse_trailers(git(kb.repo, "log", "-1", "--format=%B"))
    assert t["Change-Type"] == ["admin"]
    assert t["Edited-by"] == ["老板 <boss@canon.local>"], "必须是原来直改的那个人，不是重推的 admin2"
    who = git(kb.repo, "log", "-1", "--format=%an").strip()
    assert who == "老板"
    assert sha and _remote(kb) == sha


# ── 删除 / 移动 / 落点 ────────────────────────────────────────


def test_create_lands_in_the_requested_subdirectory(kb):
    p = _approved_kind(
        kb.conn,
        kind="create",
        target_zone="program/apis",
        target_dir="member/profile",
        target_filename="crm-Deep.md",
        content=GOOD_FM + "\n# 深一点\n",
        rationale="放到同类文档旁边",
        evidence_refs=EVID,
    )
    publish(kb.conn, kb.settings, p, ADMIN, push=False)
    assert (kb.repo / "program/apis/member/profile/crm-Deep.md").is_file()


def test_delete_removes_the_file_and_commits_it(kb):
    target = kb.repo / "program/apis/crm/crm-Customer.md"
    assert target.is_file()
    p = _approved_kind(kb.conn, kind="delete", target_basename="crm-Customer", rationale="接口下线了")
    publish(kb.conn, kb.settings, p, ADMIN, push=False)
    assert not target.exists(), "文件必须真的没了"
    assert get(kb.conn, p.id).status == "merged"
    log = git(kb.repo, "log", "-1", "--name-status", "--format=%s")
    assert "删除 crm-Customer.md" in log
    assert log.strip().splitlines()[-1].startswith("D\t"), "git 里要记成删除"


def test_move_is_recorded_as_a_rename_not_a_delete_plus_add(kb):
    """让 git 自己认出重命名，历史才连得上（git log --follow 能追过去）。"""
    p = _approved_kind(
        kb.conn,
        kind="move",
        target_basename="crm-Customer",
        target_zone="program/apis",
        target_dir="member",
        rationale="归到 member 下",
    )
    publish(kb.conn, kb.settings, p, ADMIN, push=False)
    assert not (kb.repo / "program/apis/crm/crm-Customer.md").exists()
    assert (kb.repo / "program/apis/member/crm-Customer.md").is_file()
    log = git(kb.repo, "log", "-1", "--name-status", "-M", "--format=%s")
    assert "移动 crm-Customer.md" in log
    assert "\nR" in log, f"应当被 git 认成 rename，实际：\n{log}"


def test_renaming_while_moving_changes_the_filename_too(kb):
    p = _approved_kind(
        kb.conn,
        kind="move",
        target_basename="crm-Customer",
        target_zone="program/apis",
        target_dir="member",
        target_filename="crm-CustomerProfile.md",
        rationale="名字更贴切",
    )
    publish(kb.conn, kb.settings, p, ADMIN, push=False)
    assert (kb.repo / "program/apis/member/crm-CustomerProfile.md").is_file()


def test_moving_onto_an_existing_file_is_a_conflict_and_writes_nothing(kb):
    """目标位置已经有东西（别人刚提交的），宁可标冲突也不覆盖。"""
    p = _approved_kind(
        kb.conn,
        kind="move",
        target_basename="crm-Customer",
        target_zone="program/apis",
        target_dir="member",
        rationale="搬过去",
    )
    commit_file(kb.repo, "program/apis/member/crm-Customer.md", "别人的内容\n", "别人放的")
    occupied = kb.repo / "program/apis/member/crm-Customer.md"
    with pytest.raises(Conflict):
        publish(kb.conn, kb.settings, p, ADMIN, push=False)
    assert occupied.read_text(encoding="utf-8") == "别人的内容\n", "一个字节都不许写"
    assert (kb.repo / "program/apis/crm/crm-Customer.md").is_file(), "源文件也不许动"
    assert get(kb.conn, p.id).status == "conflict"


def test_deleting_something_changed_since_the_base_is_a_conflict(kb):
    p = _approved_kind(kb.conn, kind="delete", target_basename="crm-Customer", rationale="下线")
    target = kb.repo / "program/apis/crm/crm-Customer.md"
    commit_file(
        kb.repo, "program/apis/crm/crm-Customer.md", target.read_text(encoding="utf-8") + "\n别人后来加的\n", "别人改了一笔"
    )
    with pytest.raises(Conflict):
        publish(kb.conn, kb.settings, p, ADMIN, push=False)
    assert target.is_file(), "冲突时文件不许被删"
    assert get(kb.conn, p.id).status == "conflict"


def test_a_proposal_already_committed_but_not_pushed_cannot_be_rejected(kb, tmp_path):
    """commit 已在线上副本里等重推——拒绝撤不掉它（worker 照样推上去），所以不许拒绝。"""
    from canon.writeback.proposals import COMMITTED_CANNOT_REJECT

    git(kb.repo, "remote", "set-url", "origin", str(tmp_path / "no-such-remote"))
    p = _approved(kb.conn)
    with pytest.raises(PushFailed):
        publish(kb.conn, kb.settings, p, ADMIN)
    with pytest.raises(ValueError) as exc:
        reject(kb.conn, ADMIN, p.id, "算了")
    assert str(exc.value) == COMMITTED_CANNOT_REJECT
    assert refusals.code_of(exc.value, "") == "committed_cannot_reject"
    got = get(kb.conn, p.id)
    assert (got.status, bool(got.commit_sha)) == ("approved_pending_push", True)


def test_publish_or_refusal_maps_failures_to_codes(kb, tmp_path, monkeypatch):
    """落库失败不抛，按异常类型给 ``(code, reason)``；``publish_or_reason`` 给 Web 的仍是那句 reason。"""
    # 成功：None（两个入口一致）
    ok = _approved(kb.conn)
    assert publish_or_refusal(kb.conn, kb.settings, ok, ADMIN) is None
    assert get(kb.conn, ok.id).status == "merged"

    # Conflict → conflict：目标在提案之后被改动
    p = _edit_db(kb.conn)
    commit_file(kb.repo, DB, (kb.repo / DB).read_text(encoding="utf-8") + "\n别人先改了。\n", "别人的改动")
    code, reason = publish_or_refusal(kb.conn, kb.settings, p, ADMIN)
    assert code == "conflict" and "请基于最新版重提" in reason, (code, reason)
    assert get(kb.conn, p.id).status == "conflict"

    # PushFailed → pending_push：commit 在，推不上去
    git(kb.repo, "remote", "set-url", "origin", str(tmp_path / "no-such-remote"))
    q = _approved(kb.conn, target_filename="crm-AnotherThing.md")
    code, reason = publish_or_refusal(kb.conn, kb.settings, q, ADMIN)
    assert code == "pending_push" and "可以重推" in reason, (code, reason)
    assert get(kb.conn, q.id).status == "approved_pending_push"
    git(kb.repo, "remote", "set-url", "origin", str(kb.origin))

    # PublishFailed → publish_failed：这一次的身份是只读 token
    r = _approved(kb.conn, target_filename="crm-ThirdThing.md")
    code, reason = publish_or_refusal(kb.conn, kb.settings, r, ADMIN_RO)
    assert code == "publish_failed" and "只读" in reason, (code, reason)
    assert get(kb.conn, r.id).status == "approved_pending_push"

    # GitError → error（比如读基线时 git 出错）
    def boom(*a, **kw):
        raise GitError("git 炸了：/srv/kb/内部路径")

    monkeypatch.setattr(publish_mod, "publish", boom)
    code, reason = publish_or_refusal(kb.conn, kb.settings, r, ADMIN)
    assert code == "error" and "git 炸了" in reason, "admin 看得到原话"
    code, reason = publish_or_refusal(kb.conn, kb.settings, r, DEV)
    assert code == "error" and reason == readiness.GENERIC_PUBLISH_FAILURE_REASON, "非 admin 照旧被遮"


def test_publish_or_reason_is_still_the_reason_half(kb):
    """Web 侧继续用的 ``publish_or_reason``：成功 None，失败就是 ``publish_or_refusal`` 的 reason。"""
    p = _approved(kb.conn)
    assert publish_or_reason(kb.conn, kb.settings, p, ADMIN) is None
    # 只读身份落库：状态不动，两次的原因一字不差（用两条提案分别问，免得第一次的落库状态影响第二次）
    a = _approved(kb.conn, target_filename="crm-AnotherThing.md")
    b = _approved(kb.conn, target_filename="crm-ThirdThing.md")
    reason = publish_or_reason(kb.conn, kb.settings, a, ADMIN_RO)
    refusal = publish_or_refusal(kb.conn, kb.settings, b, ADMIN_RO)
    assert isinstance(reason, str) and "只读" in reason
    assert refusal == ("publish_failed", reason)
