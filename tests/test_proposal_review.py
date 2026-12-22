"""提案的发起人与审核人。

非 admin 只能提删除 / 移动，且要能写源目录（移动还要能写目标目录）；审核人 = 涉及目录的另一位写权限者，
或 admin（可自批）。这里在库内一层把规则钉死，HTTP 那一层见 test_web_proposals.py。
"""

from __future__ import annotations

import pytest

from canon.agent import tools
from canon.identity.access import viewer_for
from canon.writeback import proposals as P
from canon.writeback.counts import counts_for

PROGRAM = {"dev": (("program", True),)}
LISI = viewer_for("lisi", ["dev"], write_allowed=True, write_rules=PROGRAM)
WANGWU = viewer_for("wangwu", ["dev"], write_allowed=True, write_rules=PROGRAM)
APIS_ONLY = viewer_for("zhao", ["dev"], write_allowed=True, write_rules={"dev": (("program/apis", True),)})
QIAN = viewer_for("qian", ["qa"], write_allowed=True)
PETRA = viewer_for("petra", ["product"], write_allowed=True)
BOSS = viewer_for("boss", ["admin"], write_allowed=True)
GOOD_FM = "---\nservice: crm\ncontroller: NewController\nevidence: 源码核实\nupdated: 2026-08-28\n---\n"
EVID = [{"kind": "source", "value": "src/NewController.cs:1"}]


def _delete(conn, viewer=LISI, **kw):
    return P.submit(conn, viewer, kind="delete", target_basename="crm-Customer", rationale="接口下线了", **kw)


def _move(conn, viewer=LISI, **kw):
    return P.submit(conn, viewer, kind="move", target_basename="crm-Customer", rationale="归到别处", **kw)


# ── 谁能发起 ─────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["edit", "create"])
def test_non_admins_are_sent_to_write_kb_or_a_contribution(indexed_mini, kind):
    conn, _ = indexed_mini
    with pytest.raises(P.NotAllowed) as exc:
        P.check_initiator(conn, LISI, kind=kind, target_basename="crm-Customer", target_zone="program/apis")
    assert str(exc.value) == P.EDIT_VIA and exc.value.kind == "wrong_tool"
    P.check_initiator(conn, BOSS, kind=kind, target_basename="crm-Customer", target_zone="program/apis")


def test_deleting_needs_write_access_to_the_source_directory(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(P.NotAllowed) as exc:
        P.check_initiator(conn, QIAN, kind="delete", target_basename="crm-Customer")
    assert str(exc.value) == P.NEED_WRITER and exc.value.kind == "no_write_grant"
    P.check_initiator(conn, LISI, kind="delete", target_basename="crm-Customer")


def test_moving_needs_both_ends_writable(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(P.NotAllowed) as source_side:
        P.check_initiator(conn, APIS_ONLY, kind="move", target_basename="crm-Customer", target_zone="program/pages")
    assert source_side.value.kind == "no_write_grant"
    P.check_initiator(conn, APIS_ONLY, kind="move", target_basename="crm-Customer", target_zone="program/apis", target_dir="member")
    with pytest.raises(P.NotAllowed) as target_side:
        P.check_initiator(conn, LISI, kind="move", target_basename="crm-Customer", target_zone="requirements", target_dir="PRD")
    assert target_side.value.kind == "no_write_grant"
    P.check_initiator(conn, BOSS, kind="move", target_basename="crm-Customer", target_zone="requirements", target_dir="PRD")


def test_an_invisible_document_is_left_for_submit_to_report(indexed_mini):
    """看不见的文档：发起人检查一个字都不说（说「你没有写权限」就等于告诉他有这篇）。"""
    conn, _ = indexed_mini
    P.check_initiator(conn, PETRA, kind="delete", target_basename="crm-Customer")
    with pytest.raises(P.Rejected) as exc:
        _delete(conn, PETRA)
    assert "不存在" in str(exc.value)


def test_rewrite_links_only_goes_with_a_move(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(P.Rejected) as exc:
        _delete(conn, rewrite_links=True)
    assert "只有移动" in str(exc.value)


def test_the_two_new_columns_are_written(indexed_mini):
    conn, _ = indexed_mini
    conn.execute(
        "INSERT INTO contribution (created_at, updated_at, author, channel, type, target_basename, target_dir, description) "
        "VALUES ('t', 't', 'zhangsan', 'web', 'other', 'crm-Customer', 'program/apis/crm', '这个接口下线了')"
    )
    cid = conn.execute("SELECT id FROM contribution").fetchone()[0]
    p = _move(conn, target_zone="program/apis", target_dir="member", rewrite_links=True, contribution_id=cid)
    got = P.get(conn, p.id)
    assert (got.rewrite_links, got.contribution_id) == (True, cid)
    assert got.as_dict()["rewrite_links"] is True and got.as_dict()["contribution_id"] == cid
    with pytest.raises(P.Rejected) as exc:
        _delete(conn, contribution_id=9999)
    assert "关联的贡献不存在" in str(exc.value)


# ── 谁能审 ───────────────────────────────────────────────────────


def test_a_delete_is_reviewed_by_another_writer_or_an_admin(indexed_mini):
    conn, _ = indexed_mini
    p = _delete(conn)
    assert P.can_review(conn, WANGWU, p) is True
    assert P.can_review(conn, LISI, p) is False, "不能审自己发起的"
    assert P.can_review(conn, QIAN, p) is False
    assert P.can_review(conn, BOSS, p) is True
    own = _delete(conn, BOSS)
    assert P.can_review(conn, BOSS, own) is True, "admin 可自批"


def test_a_move_review_needs_both_ends(indexed_mini):
    conn, _ = indexed_mini
    p = _move(conn, target_zone="program/pages")
    assert P.can_review(conn, WANGWU, p) is True
    assert P.can_review(conn, APIS_ONLY, p) is False, "目标目录写不了就审不了"


def test_edit_and_create_proposals_are_for_admins_only(indexed_mini):
    conn, _ = indexed_mini
    p = P.submit(
        conn, LISI, kind="create", target_zone="program/apis", target_filename="crm-New.md",
        content=GOOD_FM + "\n# 新\n", rationale="补", evidence_refs=EVID,
    )
    assert P.can_review(conn, WANGWU, p) is False
    assert P.can_review(conn, BOSS, p) is True


@pytest.mark.parametrize("reviewer", ["wangwu", "boss"])
@pytest.mark.parametrize("action", ["approve", "reject", "reject_without_note"])
def test_a_read_only_reviewer_changes_nothing(indexed_mini, reviewer, action):
    """审核即写。审得了的人拿只读 token → ReadOnlyReview，状态与审计都不动。"""
    from canon.writeback.contributions import READ_ONLY_REVIEW

    conn, _ = indexed_mini

    def audits():
        return conn.execute("SELECT count(*) FROM audit").fetchone()[0]

    p = _delete(conn)
    ro = viewer_for(reviewer, ["dev"] if reviewer == "wangwu" else ["admin"], write_rules=PROGRAM)
    assert P.can_review(conn, ro, p) is True, "审核权本身不看这一次的凭据（列表、角标照常）"
    before = (P.get(conn, p.id), audits())
    with pytest.raises(P.ReadOnlyReview) as exc:
        if action == "approve":
            P.approve(conn, ro, p.id, "确实下线了")
        else:
            P.reject(conn, ro, p.id, "先不删" if action == "reject" else " ")
    assert str(exc.value) == READ_ONLY_REVIEW and isinstance(exc.value, PermissionError)
    assert (P.get(conn, p.id), audits()) == before


def test_approve_and_reject_follow_the_rule(indexed_mini):
    conn, _ = indexed_mini
    p = _delete(conn)
    with pytest.raises(PermissionError) as by_approve:
        P.approve(conn, LISI, p.id)
    with pytest.raises(PermissionError) as by_reject:
        P.reject(conn, QIAN, p.id, "不行")
    assert by_approve.value.kind == by_reject.value.kind == "not_reviewer"
    with pytest.raises(ValueError):
        P.reject(conn, WANGWU, p.id, "  ")
    assert P.approve(conn, WANGWU, p.id, "确实下线了").status == "approved_pending_push"
    with pytest.raises(KeyError):
        P.approve(conn, WANGWU, 9999)


def test_the_review_list_is_what_i_can_review(indexed_mini):
    conn, _ = indexed_mini
    p = _delete(conn)
    assert [x.id for x in P.list_reviewable(conn, WANGWU)] == [p.id]
    assert P.list_reviewable(conn, LISI) == []
    assert [x.id for x in P.list_reviewable(conn, BOSS)] == [p.id]
    assert P.list_reviewable(conn, QIAN) == []
    P.approve(conn, WANGWU, p.id)
    assert P.list_reviewable(conn, BOSS) == [], "只列待审的"


def test_who_can_open_a_proposal(indexed_mini):
    conn, _ = indexed_mini
    p = _delete(conn)
    assert P.can_see(conn, LISI, p) and P.can_see(conn, WANGWU, p) and P.can_see(conn, BOSS, p)
    assert not P.can_see(conn, QIAN, p)
    assert not P.can_see(conn, PETRA, p)


def test_the_review_badge_counts_proposals_i_can_review(indexed_mini):
    conn, _ = indexed_mini
    _delete(conn)
    assert counts_for(conn, WANGWU)["review"] == 1
    assert counts_for(conn, LISI)["review"] == 0
    assert counts_for(conn, BOSS)["review"] == 1


# ── propose_edit（MCP / REST） ────────────────────────────────────
def test_propose_edit_redirects_non_admin_edits(indexed_mini):
    conn, _ = indexed_mini
    out = tools.propose_edit(
        conn, LISI, kind="edit", basename="crm-Customer", content="# 改\n", rationale="r", evidence=EVID
    )
    assert out == {"accepted": False, "code": "wrong_tool", "reason": P.EDIT_VIA}, "原样，另加 code"
    out = tools.propose_edit(conn, QIAN, kind="delete", basename="crm-Customer", rationale="下线了")
    assert out == {"accepted": False, "code": "no_write_grant", "reason": P.NEED_WRITER}


def test_propose_edit_takes_a_directory_and_rewrite_links(indexed_mini):
    conn, _ = indexed_mini
    out = tools.propose_edit(
        conn, LISI, kind="move", basename="crm-Customer", zone="program/apis", directory="member",
        rationale="归到 member 下", rewrite_links=True,
    )
    assert out["accepted"] is True, out
    p = P.get(conn, out["proposal_id"])
    assert p.target_path == "program/apis/member/crm-Customer.md" and p.rewrite_links is True
    assert "另一位写权限者" in out["hint"]
