import pytest

from canon.identity.access import viewer_for
from canon.core.audit import recent
from canon.writeback import refusals
from canon.writeback.gates import GATES
from canon.writeback.proposals import (
    Rejected,
    approve,
    diff_for,
    get,
    list_proposals,
    normalize_evidence,
    reject,
    submit,
)

ADMIN = viewer_for("boss", ["admin"], write_allowed=True)  # 审核即写：只读 token 审不了
DEV = viewer_for("dev1", ["dev"])
PRODUCT = viewer_for("petra", ["product"])

GOOD_FM = "---\nservice: crm\ncontroller: NewController\nevidence: 源码核实\nupdated: 2026-08-28\n---\n"
SOURCE_EVIDENCE = [{"kind": "source", "value": "src/Controllers/NewController.cs:42"}]


def _submit(conn, viewer=DEV, **kw):
    args = dict(
        kind="create",
        target_zone="program/apis",
        target_filename="crm-NewThing.md",
        content=GOOD_FM + "\n# 新东西\n",
        rationale="补一份漏掉的契约",
        evidence_refs=SOURCE_EVIDENCE,
    )
    args.update(kw)
    return submit(conn, viewer, **args)


# ── 提交 ────────────────────────────────────────────────────────


def test_submit_lands_a_pending_proposal(indexed_mini):
    conn, _ = indexed_mini
    p = _submit(conn)
    assert p.status == "pending"
    assert p.author == "dev1"
    assert p.author_kind == "human"
    assert p.base_commit == "deadbeef"
    assert len(p.gate_report) == len(GATES) == 8
    assert get(conn, p.id).id == p.id


def test_rationale_is_mandatory(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(Rejected, match="rationale") as exc:
        _submit(conn, rationale="   ")
    assert refusals.code_of(exc.value, "invalid") == "invalid", "没挂 kind 的 Rejected 就是默认的 invalid"
    assert not hasattr(exc.value, "kind")


def test_no_evidence_is_refused_outright(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(Rejected, match="无依据直接拒收"):
        _submit(conn, evidence_refs=[])


def test_humans_may_give_a_prose_reason(indexed_mini):
    conn, _ = indexed_mini
    p = _submit(conn, evidence_refs=["我看到的就是这样"])
    assert p.evidence_refs == [{"kind": "note", "value": "我看到的就是这样", "note": ""}]


def test_agents_need_a_verifiable_reference(indexed_mini):
    """agent 最易犯的错是把推测写成事实。"""
    conn, _ = indexed_mini
    with pytest.raises(Rejected, match="可验证的依据"):
        _submit(conn, author_kind="agent", agent_name="my-code", evidence_refs=["我觉得是这样"])

    ok = _submit(conn, author_kind="agent", agent_name="my-code", evidence_refs=SOURCE_EVIDENCE)
    assert ok.author_kind == "agent"
    assert ok.agent_name == "my-code"


@pytest.mark.parametrize(
    "kind_value", [{"kind": "commit", "value": "69ed336"}, {"kind": "db", "value": "select 1"}]
)
def test_commit_and_db_also_count_as_verifiable(indexed_mini, kind_value):
    conn, _ = indexed_mini
    assert _submit(conn, author_kind="agent", evidence_refs=[kind_value]).status == "pending"


def test_failing_a_hard_gate_means_no_queue_entry(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(Rejected) as exc:
        _submit(conn, target_filename="crm-新东西-v2.md")
    assert "版本号" in str(exc.value)
    assert any(not g["ok"] for g in exc.value.gate_report)
    assert refusals.code_of(exc.value, "") == "rejected"
    assert list_proposals(conn) == [], "闸门没过的提案不许入队"


def test_a_warning_does_not_block_submission(indexed_mini):
    conn, _ = indexed_mini
    p = _submit(
        conn,
        kind="edit",
        target_basename="crm-业务与数据流转",
        target_zone=None,
        target_filename=None,
        content=GOOD_FM + "\n# 改了\n",
    )
    assert p.status == "pending"
    paired = next(g for g in p.gate_report if g["gate"] == "paired_changes")
    assert paired["ok"] is False and paired["level"] == "warn"


def test_the_hard_wall_extends_to_writing(indexed_mini):
    """看不到的地方不能往里提案。"""
    conn, _ = indexed_mini
    with pytest.raises(Rejected, match="看不到的目录") as landing:
        _submit(conn, viewer=PRODUCT, target_zone="program/apis")
    assert refusals.code_of(landing.value, "") == "not_found"
    with pytest.raises(Rejected, match="不在你的可见范围内") as target:
        _submit(
            conn,
            viewer=PRODUCT,
            kind="edit",
            target_basename="crm-库表结构",
            target_zone=None,
            target_filename=None,
        )
    assert refusals.code_of(target.value, "") == "not_found"


def test_anonymous_cannot_propose(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(Rejected, match="署名") as exc:
        _submit(conn, viewer=viewer_for(None, ["admin"]))
    assert refusals.code_of(exc.value, "") == "unauthenticated"


def test_editing_a_nonexistent_document_is_refused(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(Rejected) as exc:
        _submit(
            conn, kind="edit", target_basename="根本没有这篇", target_zone=None, target_filename=None
        )
    assert refusals.code_of(exc.value, "") == "not_found"


def test_filename_gets_the_md_suffix(indexed_mini):
    conn, _ = indexed_mini
    assert _submit(conn, target_filename="crm-NewThing").target_filename == "crm-NewThing.md"


def test_submission_is_audited(indexed_mini):
    conn, _ = indexed_mini
    _submit(conn)
    assert [r["action"] for r in recent(conn, action="proposal_submit")] == ["proposal_submit"]


def test_normalize_evidence_drops_junk():
    assert normalize_evidence(None) == []
    assert normalize_evidence([{"kind": "source", "value": "  "}]) == []
    assert normalize_evidence([{"kind": "weird", "value": "x"}])[0]["kind"] == "note"


# ── 审核 ────────────────────────────────────────────────────────


def test_only_admins_may_review(indexed_mini):
    conn, _ = indexed_mini
    p = _submit(conn)
    with pytest.raises(PermissionError) as by_approve:
        approve(conn, DEV, p.id)
    with pytest.raises(PermissionError) as by_reject:
        reject(conn, DEV, p.id, "不行")
    assert refusals.code_of(by_approve.value, "") == refusals.code_of(by_reject.value, "") == "not_reviewer"


def test_approve_moves_to_pending_push(indexed_mini):
    conn, _ = indexed_mini
    p = approve(conn, ADMIN, _submit(conn).id, "看着没问题")
    assert p.status == "approved_pending_push"
    assert p.reviewed_by == "boss"
    assert p.review_note == "看着没问题"


def test_reject_needs_a_reason(indexed_mini):
    conn, _ = indexed_mini
    p = _submit(conn)
    with pytest.raises(ValueError) as exc:
        reject(conn, ADMIN, p.id, "  ")
    assert refusals.code_of(exc.value, "invalid") == "invalid", "没写理由是默认的 invalid"
    done = reject(conn, ADMIN, p.id, "依据不足")
    assert done.status == "rejected"
    assert done.review_note == "依据不足"


def test_illegal_transitions_are_refused(indexed_mini):
    conn, _ = indexed_mini
    p = approve(conn, ADMIN, _submit(conn).id)
    with pytest.raises(ValueError, match="只有 pending") as approved_twice:
        approve(conn, ADMIN, p.id)
    assert refusals.code_of(approved_twice.value, "") == "wrong_status"

    rejected = reject(conn, ADMIN, _submit(conn, target_filename="crm-Another.md").id, "no")
    with pytest.raises(ValueError) as rejected_twice:
        reject(conn, ADMIN, rejected.id, "again")
    assert refusals.code_of(rejected_twice.value, "") == "wrong_status"


def test_review_actions_are_audited(indexed_mini):
    conn, _ = indexed_mini
    approve(conn, ADMIN, _submit(conn).id)
    reject(conn, ADMIN, _submit(conn, target_filename="crm-Other.md").id, "no")
    actions = {r["action"] for r in recent(conn)}
    assert {"proposal_approve", "proposal_reject"} <= actions


def test_listing_filters(indexed_mini):
    conn, _ = indexed_mini
    a = _submit(conn)
    _submit(conn, viewer=ADMIN, target_filename="crm-Second.md")
    reject(conn, ADMIN, a.id, "no")
    assert [p.id for p in list_proposals(conn, status="pending")] != [a.id]
    assert {p.author for p in list_proposals(conn, author="dev1")} == {"dev1"}


# ── diff ────────────────────────────────────────────────────────


def test_diff_for_a_new_document_is_all_additions(indexed_mini):
    conn, _ = indexed_mini
    d = diff_for(conn, ADMIN, _submit(conn))
    assert "+# 新东西" in d
    assert not [line for line in d.splitlines() if line.startswith("-") and not line.startswith("---")]


def test_diff_for_an_edit_shows_both_sides(indexed_mini):
    conn, _ = indexed_mini
    p = _submit(
        conn,
        kind="edit",
        target_basename="crm-库表结构",
        target_zone=None,
        target_filename=None,
        content=(
            "---\ndb: crm_db\nservice: crm\nrepo_env: demo-db\n"
            "baseline_date: 2026-08-28\nevidence: 实库提取(自动)\nupdated: 2026-08-28\n---\n"
            "\n# crm 库表结构\n\n改过的正文。\n"
        ),
    )
    d = diff_for(conn, ADMIN, p)
    assert "+改过的正文。" in d
    assert any(line.startswith("-") and "回到" in line for line in d.splitlines())
