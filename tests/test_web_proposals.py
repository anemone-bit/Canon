"""提案的 JSON 端点：人与 agent 走同一条队列；非 admin 只提删除 / 移动且要能写涉及的目录；
审核人 = 涉及目录的另一位写权限者或 admin（admin 可自批）。"""

import pytest

from canon.core.db import connect, init_schema
from canon.identity.access import set_role_write_scopes
from canon.indexing.indexer import Indexer
from canon.writeback import readiness
from canon.writeback.proposals import EDIT_VIA, NEED_WRITER

BODY = {
    "kind": "create",
    "target_zone": "program/apis",
    "target_filename": "crm-WebMade.md",
    "content": (
        "---\nservice: crm\ncontroller: WebController\nevidence: 源码核实\n"
        "updated: 2026-08-28\n---\n\n# 网页提的\n"
    ),
    "rationale": "补一份漏掉的契约",
    "evidence": [{"kind": "source", "value": "src/WebController.cs:1"}],
}
DELETE = {"kind": "delete", "target_basename": "crm-Customer", "rationale": "接口下线了"}


def _conn(live_app):
    c = connect(live_app.db)
    init_schema(c)
    return c


def _grant(live_app, role, rules):
    c = _conn(live_app)
    set_role_write_scopes(c, role, rules)
    c.close()


def _writers(make_account, live_app, *names):
    for name in names:
        make_account(name, ["dev"])
    _grant(live_app, "dev", [("program", True)])


def test_proposing_needs_a_session(live_app):
    assert live_app().post("/api/proposals", json=BODY).status_code == 401


def test_proposable_zones_follow_the_scopes(make_account, login):
    make_account("dev1", ["dev"])
    zones = login("dev1").get("/api/zones").json()["zones"]
    assert "program/apis" in zones


def test_proposable_zones_stop_at_the_wall(make_account, login):
    make_account("petra", ["product"])
    zones = login("petra").get("/api/zones").json()["zones"]
    assert "program/apis" not in zones


# ── 谁能发起 ────────────────────────────────────────────
def test_a_writer_proposes_a_delete_and_it_lands_in_their_queue(make_account, login, live_app):
    _writers(make_account, live_app, "dev1")
    c = login("dev1")
    r = c.post("/api/proposals", json=DELETE)
    assert r.status_code == 201, r.text[:300]
    created = r.json()
    assert (created["status"], created["kind"]) == ("pending", "delete")
    assert created["rewrite_links"] is False and created["contribution_id"] is None
    mine = c.get("/api/proposals").json()["proposals"]
    assert [p["id"] for p in mine] == [created["id"]]
    assert mine[0]["target"] == "crm-Customer"


@pytest.mark.parametrize("kind", ["create", "edit"])
def test_non_admins_are_sent_to_write_kb_or_a_contribution(make_account, login, live_app, kind):
    _writers(make_account, live_app, "dev1")
    body = BODY if kind == "create" else {
        "kind": "edit", "target_basename": "crm-Customer", "content": "# 改\n",
        "rationale": "改一笔", "evidence": BODY["evidence"],
    }
    r = login("dev1").post("/api/proposals", json=body)
    assert r.status_code == 403
    assert r.json()["detail"]["reason"] == EDIT_VIA


def test_a_delete_needs_write_access(make_account, login):
    make_account("dev1", ["dev"])
    r = login("dev1").post("/api/proposals", json=DELETE)
    assert r.status_code == 403 and r.json()["detail"]["reason"] == NEED_WRITER


def test_a_move_needs_both_ends_writable(make_account, login, live_app):
    make_account("dev1", ["dev"])
    _grant(live_app, "dev", [("program/apis", True)])
    c = login("dev1")
    out_of_reach = {"kind": "move", "target_basename": "crm-Customer", "target_zone": "program/pages", "rationale": "挪到页面下"}
    assert c.post("/api/proposals", json=out_of_reach).status_code == 403
    nearby = {
        "kind": "move", "target_basename": "crm-Customer", "target_zone": "program/apis",
        "target_dir": "member", "rationale": "归到 member 下",
    }
    assert c.post("/api/proposals", json=nearby).status_code == 201


def test_you_cannot_delete_something_you_cannot_see(make_account, login):
    make_account("petra", ["product"])
    r = login("petra").post("/api/proposals", json={**DELETE, "rationale": "删了吧"})
    assert r.status_code == 422
    assert "不存在" in r.json()["detail"]["reason"]


def test_a_rejected_submission_says_why(make_account, login):
    make_account("boss", ["admin"])
    r = login("boss").post("/api/proposals", json={**BODY, "evidence": []})
    assert r.status_code == 422
    assert "无依据" in r.json()["detail"]["reason"]


def test_gate_failures_come_back_with_the_gate_report(make_account, login):
    make_account("boss", ["admin"])
    r = login("boss").post("/api/proposals", json={**BODY, "target_filename": "crm-Thing-v2.md"})
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert "版本号" in detail["reason"]
    assert any(g["gate"] == "unique_filename" or not g["ok"] for g in detail["gate_report"])


def test_a_move_can_ask_to_rewrite_links(make_account, login):
    make_account("boss", ["admin"])
    c = login("boss")
    r = c.post(
        "/api/proposals",
        json={
            "kind": "move", "target_basename": "crm-Customer", "target_zone": "program/apis",
            "target_dir": "member", "rationale": "归到 member 下", "rewrite_links": True,
        },
    )
    assert r.status_code == 201 and r.json()["rewrite_links"] is True
    r = c.post("/api/proposals", json={**DELETE, "rewrite_links": True})
    assert r.status_code == 422 and "只有移动" in r.json()["detail"]["reason"]


# ── 谁能审 ──────────────────────────────────────────────
@pytest.mark.parametrize("role", ["dev", "qa", "product", "ops"])
def test_review_actions_need_write_access_to_the_directory(make_account, login, role):
    make_account("boss", ["admin"])
    pid = login("boss").post("/api/proposals", json=DELETE).json()["id"]
    make_account("u", [role])
    c = login("u")
    assert c.post(f"/api/proposals/{pid}/approve", json={"note": ""}).status_code == 404
    assert c.post(f"/api/proposals/{pid}/reject", json={"note": "x"}).status_code == 404


def test_another_writer_reviews_a_delete(make_account, login, live_app):
    _writers(make_account, live_app, "dev1", "dev2")
    pid = login("dev1").post("/api/proposals", json=DELETE).json()["id"]
    r = login("dev2").post(f"/api/proposals/{pid}/approve", json={"note": "确实下线了"})
    assert r.status_code == 200
    out = r.json()
    assert out["reviewed_by"] == "dev2" and out["status"] != "pending"
    assert out["publish_error"], "夹具库不是 git 仓库，落库失败要带回原因"


def test_nobody_reviews_their_own_proposal_except_an_admin(make_account, login, live_app):
    _writers(make_account, live_app, "dev1")
    make_account("boss", ["admin"])
    pid = login("dev1").post("/api/proposals", json=DELETE).json()["id"]
    assert login("dev1").post(f"/api/proposals/{pid}/approve", json={"note": ""}).status_code == 404
    own = login("boss").post("/api/proposals", json=DELETE).json()["id"]
    assert login("boss").post(f"/api/proposals/{own}/reject", json={"note": "我自己撤了"}).status_code == 200


def test_the_review_scope_lists_what_i_can_review(make_account, login, live_app):
    _writers(make_account, live_app, "dev1", "dev2")
    make_account("petra", ["product"])
    pid = login("dev1").post("/api/proposals", json=DELETE).json()["id"]
    body = login("dev2").get("/api/proposals", params={"scope": "review"}).json()
    assert body["scope"] == "review" and [p["id"] for p in body["proposals"]] == [pid]
    assert login("dev1").get("/api/proposals", params={"scope": "review"}).json()["proposals"] == []
    assert login("petra").get("/api/proposals", params={"scope": "review"}).json()["proposals"] == []
    assert login("dev2").get("/api/session").json()["counts"]["review"] == 1, "角标也数我能审的提案"


def test_scope_all_is_silently_ignored_for_non_admins(make_account, login, live_app):
    _writers(make_account, live_app, "dev1", "other")
    login("dev1").post("/api/proposals", json=DELETE)
    login("other").post("/api/proposals", json={**DELETE, "rationale": "我也觉得该删"})
    body = login("dev1").get("/api/proposals", params={"scope": "all"}).json()
    assert body["scope"] == "mine"
    assert {p["author"] for p in body["proposals"]} == {"dev1"}


def test_admin_sees_everything_with_diff_gates_and_evidence(make_account, login):
    make_account("boss", ["admin"])
    login("boss").post("/api/proposals", json=BODY)
    body = login("boss").get("/api/proposals", params={"scope": "all"}).json()
    assert body["scope"] == "all"
    (p,) = body["proposals"]
    assert "+# 网页提的" in p["diff"], "审核台必须拿得到 diff"
    assert any(g["gate"] == "unique_filename" for g in p["gate_report"]), "闸门要摆出来"
    assert p["evidence_refs"][0]["value"] == "src/WebController.cs:1"


def test_humans_and_agents_share_one_queue(live_app, make_account, login):
    from canon.agent.tools import propose_edit
    from canon.identity.access import viewer_from_db

    make_account("boss", ["admin"])
    login("boss").post("/api/proposals", json=BODY)
    conn = _conn(live_app)
    out = propose_edit(
        conn,
        viewer_from_db(conn, "boss"),
        kind="create",
        zone="program/apis",
        filename="crm-AgentMade.md",
        content=(
            "---\nservice: crm\ncontroller: AgentController\nevidence: 源码核实\n"
            "updated: 2026-08-28\n---\n\n# agent 提的\n"
        ),
        rationale="源码里有，库里漏了",
        evidence=[{"kind": "commit", "value": "69ed336"}],
        agent_name="my-code",
    )
    conn.close()
    assert out["accepted"] is True
    everything = login("boss").get("/api/proposals", params={"scope": "all"}).json()["proposals"]
    assert {p["target"] for p in everything} == {"crm-WebMade.md", "crm-AgentMade.md"}
    agent = next(p for p in everything if p["target"] == "crm-AgentMade.md")
    assert agent["author_kind"] == "agent" and agent["agent_name"] == "my-code"


def test_reading_one_proposal_is_for_the_author_the_writers_and_admin(make_account, login, live_app):
    _writers(make_account, live_app, "dev1", "dev2")
    make_account("qa1", ["qa"])
    make_account("boss", ["admin"])
    pid = login("dev1").post("/api/proposals", json=DELETE).json()["id"]
    assert login("dev1").get(f"/api/proposals/{pid}").status_code == 200
    assert login("dev2").get(f"/api/proposals/{pid}").status_code == 200, "涉及目录的写权限者要能打开来审"
    assert login("boss").get(f"/api/proposals/{pid}").status_code == 200
    assert login("qa1").get(f"/api/proposals/{pid}").status_code == 404


def test_a_move_shows_the_text_only_to_those_who_can_see_the_source(make_account, login, live_app):
    """能写目标目录就打得开这条移动；但看不到源目录的人，只该看到从哪挪到哪。"""
    source = "program/apis/crm/crm-Customer.md"
    (live_app.settings.kb_root / source).write_text(
        "---\nservice: crm\ncontroller: CustomerController\nevidence: 源码核实\nstatus: 已上线\nupdated: 2026-08-28\n---\n\n"
        "# 客户\n\n机密一行：价格是 42\n\n[库表](../../databases/crm-库表结构.md)\n",
        encoding="utf-8",
    )
    conn = _conn(live_app)
    Indexer(conn).full_rebuild(live_app.settings.kb_root, commit_sha="deadbeef")
    conn.close()
    make_account("boss", ["admin"])
    make_account("petra", ["product"])
    _grant(live_app, "product", [("requirements", True)])
    move = {"kind": "move", "target_basename": "crm-Customer", "target_zone": "requirements", "rationale": "归到需求"}
    r = login("boss").post("/api/proposals", json=move)
    assert r.status_code == 201, r.text[:300]
    assert "机密一行" in r.json()["diff"] and "+[库表](../program/databases/" in r.json()["diff"]

    petra = login("petra")
    assert petra.get("/api/doc/crm-Customer").status_code == 404
    seen = petra.get(f"/api/proposals/{r.json()['id']}")
    assert seen.status_code == 200, "目标目录的写权限者照旧打得开"
    assert seen.json()["diff"] == f"rename from {source}\nrename to requirements/crm-Customer.md\n"


def test_rejecting_records_the_reason(make_account, login, live_app):
    _writers(make_account, live_app, "dev1")
    make_account("boss", ["admin"])
    pid = login("dev1").post("/api/proposals", json=DELETE).json()["id"]
    r = login("boss").post(f"/api/proposals/{pid}/reject", json={"note": "依据不足"})
    assert r.status_code == 200
    assert r.json()["status"] == "rejected"
    assert r.json()["review_note"] == "依据不足"


def test_rejecting_without_a_reason_is_refused(make_account, login, live_app):
    _writers(make_account, live_app, "dev1")
    make_account("boss", ["admin"])
    pid = login("dev1").post("/api/proposals", json=DELETE).json()["id"]
    r = login("boss").post(f"/api/proposals/{pid}/reject", json={"note": "  "})
    assert r.status_code == 422


def test_approving_a_missing_proposal_is_404(make_account, login):
    make_account("boss", ["admin"])
    assert login("boss").post("/api/proposals/9999/approve", json={"note": ""}).status_code == 404


REVIEW_ENDPOINTS = [("approve", {"note": ""}), ("reject", {"note": "先不删"}), ("reject", {"note": " "}), ("retry", None)]


def _footprint(live_app, pid):
    c = _conn(live_app)
    try:
        row = tuple(c.execute("SELECT * FROM proposal WHERE id = ?", (pid,)).fetchone())
        return row, c.execute("SELECT count(*) FROM audit").fetchone()[0]
    finally:
        c.close()


@pytest.mark.parametrize("who", ["boss", "dev2"])
@pytest.mark.parametrize("action,body", REVIEW_ENDPOINTS)
def test_a_read_only_token_cannot_review_a_proposal(live_app, make_account, login, who, action, body):
    """审核即写。

    审得了的人（另一位写权限者 / admin）拿只读 token 通过、拒绝、重推，一律 403 READ_ONLY_REVIEW，
    提案的状态、审核人、审计一个字节都不动；理由为空也先报只读。重推仍只给 admin（别人 404）。
    """
    from canon.identity.auth import issue_api_token
    from canon.writeback.contributions import READ_ONLY_REVIEW

    _writers(make_account, live_app, "dev1", "dev2")
    make_account("boss", ["admin"])
    pid = login("dev1").post("/api/proposals", json=DELETE).json()["id"]
    if action == "retry":
        # 先用网页会话通过：夹具库不是 git 仓库，落不了盘，停在可重推
        assert login("boss").post(f"/api/proposals/{pid}/approve", json={"note": ""}).json()["status"] == "approved_pending_push"
    conn = _conn(live_app)
    token = issue_api_token(conn, who, f"{who}-ro")
    conn.close()
    before = _footprint(live_app, pid)
    r = live_app().post(f"/api/proposals/{pid}/{action}", json=body, headers={"Authorization": f"Bearer {token}"})
    if action == "retry" and who != "boss":
        assert r.status_code == 404, "重推仍只给 admin"
    else:
        assert r.status_code == 403, (action, r.status_code, r.text[:200])
        assert r.json()["detail"]["reason"] == READ_ONLY_REVIEW
    assert _footprint(live_app, pid) == before


def test_a_read_only_token_still_sees_what_it_could_review(live_app, make_account, login):
    from canon.identity.auth import issue_api_token

    _writers(make_account, live_app, "dev1", "dev2")
    pid = login("dev1").post("/api/proposals", json=DELETE).json()["id"]
    conn = _conn(live_app)
    token = issue_api_token(conn, "dev2", "dev2-ro")
    conn.close()
    ro = live_app()
    ro.headers["Authorization"] = f"Bearer {token}"
    assert [p["id"] for p in ro.get("/api/proposals", params={"scope": "review"}).json()["proposals"]] == [pid]
    assert ro.get(f"/api/proposals/{pid}").status_code == 200


# ── 落点选择器 ────────────────────────────────────────────────


def test_the_zone_endpoint_carries_the_existing_directories(make_account, login):
    """只让人选 zone，新文档就只能落在几乎没人放东西的那一层。"""
    make_account("dev1", ["dev"])
    body = login("dev1").get("/api/zones").json()
    assert set(body["zone_dirs"]) == set(body["zones"])
    assert body["zone_roots"]["program/apis"] == "program/apis"
    assert "crm" in body["zone_dirs"]["program/apis"]


def test_the_directory_list_stops_at_the_wall(make_account, login):
    """这份列表会发到浏览器里，不能带出看不到的 zone 的目录。"""
    make_account("petra", ["product"])
    body = login("petra").get("/api/zones").json()
    assert "program/apis" not in body["zone_dirs"]
    assert all(z in body["zones"] for z in body["zone_dirs"])


def test_submitting_with_a_directory(make_account, login):
    make_account("boss", ["admin"])
    r = login("boss").post("/api/proposals", json={**BODY, "target_dir": "member/profile"})
    assert r.status_code == 201
    assert r.json()["target_path"] == "program/apis/member/profile/crm-WebMade.md"


def test_a_directory_cannot_climb_out_of_its_zone_over_http(make_account, login):
    make_account("boss", ["admin"])
    r = login("boss").post("/api/proposals", json={**BODY, "target_dir": "../../sensitive"})
    assert r.status_code == 422


# ── 管理员直接落库 ────────────────────────────────────────────


def test_apply_is_admin_only(make_account, login):
    """apply / override 是管理动作，不是提案参数。"""
    make_account("dev1", ["dev"])
    c = login("dev1")
    assert c.post("/api/proposals", json={**BODY, "apply": True}).status_code == 403
    assert c.post("/api/proposals", json={**BODY, "override_gates": True}).status_code == 403


def test_admin_switches_need_a_writable_identity(live_app, make_account, login):
    """只读 token 不能做任何管理改动——admin 拿只读 token 直接落库、覆盖闸门、重推，一律 403。"""
    from canon.identity.auth import issue_api_token

    make_account("boss", ["admin"])
    pid = login("boss").post("/api/proposals", json={**BODY, "apply": True}).json()["id"]
    conn = _conn(live_app)
    token = issue_api_token(conn, "boss", "ro")
    conn.close()
    bearer = {"Authorization": f"Bearer {token}"}
    for switch in ("apply", "override_gates"):
        r = live_app().post("/api/proposals", json={**BODY, "target_filename": "crm-Other.md", switch: True}, headers=bearer)
        assert r.status_code == 403 and "只读" in r.json()["detail"]["reason"]
    r = live_app().post(f"/api/proposals/{pid}/retry", headers=bearer)
    assert r.status_code == 403 and "只读" in r.json()["detail"]["reason"]


def test_admin_apply_goes_straight_through(make_account, login, live_app):
    """「直接」＝不用等，不是绕过 git。走的还是 submit → approve → publish。"""
    make_account("boss", ["admin"])
    r = login("boss").post("/api/proposals", json={**BODY, "apply": True})
    assert r.status_code == 201, r.text[:400]
    out = r.json()
    # 夹具库没有 git remote，落不了盘；但它必须已经离开「等人审」这一步。
    assert out["status"] != "pending"
    assert out["reviewed_by"] == "boss"


def test_direct_apply_is_audited(make_account, login, live_app):
    make_account("boss", ["admin"])
    r = login("boss").post("/api/proposals", json={**BODY, "apply": True})
    assert r.status_code == 201, r.text[:600]
    conn = _conn(live_app)
    actions = [r["action"] for r in conn.execute("SELECT action FROM audit ORDER BY id")]
    conn.close()
    assert "direct_apply" in actions


def test_override_keeps_the_gate_verdict_and_writes_an_audit_row(make_account, login, live_app):
    """覆盖不是「假装闸门过了」。结论原样留在 gate_report 里，且必留痕。"""
    make_account("boss", ["admin"])
    bad = {**BODY, "content": "# 没有 frontmatter\n", "override_gates": True}
    r = login("boss").post("/api/proposals", json=bad)
    assert r.status_code == 201
    report = {g["gate"]: g for g in r.json()["gate_report"]}
    assert report["frontmatter_fields"]["ok"] is False, "闸门结论必须留痕"
    conn = _conn(live_app)
    rows = [r["detail"] for r in conn.execute("SELECT detail FROM audit WHERE action = 'gate_override'")]
    conn.close()
    assert rows and "frontmatter_fields" in rows[0]


def test_without_override_the_same_thing_is_still_refused(make_account, login):
    make_account("boss", ["admin"])
    r = login("boss").post("/api/proposals", json={**BODY, "content": "# 没有 frontmatter\n"})
    assert r.status_code == 422, "admin 不开开关就和别人一样受闸门约束"


# ── 删除 / 移动的 HTTP 面 ─────────────────────────────────────


def test_deleting_over_http_needs_no_evidence(make_account, login):
    make_account("boss", ["admin"])
    r = login("boss").post("/api/proposals", json={**DELETE, "rationale": "下线了"})
    assert r.status_code == 201, r.text[:300]
    assert r.json()["kind"] == "delete"


def test_deleting_a_linked_doc_is_refused_with_the_referrers(make_account, login):
    make_account("boss", ["admin"])
    r = login("boss").post(
        "/api/proposals",
        json={"kind": "delete", "target_basename": "crm-库表结构", "rationale": "不要了"},
    )
    assert r.status_code == 422
    assert "断链" in r.json()["detail"]["reason"]


def test_moving_over_http(make_account, login):
    make_account("boss", ["admin"])
    r = login("boss").post(
        "/api/proposals",
        json={
            "kind": "move",
            "target_basename": "crm-Customer",
            "target_zone": "program/apis",
            "target_dir": "member",
            "rationale": "归到 member 下",
        },
    )
    assert r.status_code == 201, r.text[:300]
    body = r.json()
    assert body["target_path"] == "program/apis/member/crm-Customer.md"
    assert body["diff"].startswith("rename from ")


def test_a_publish_failure_is_reported_not_swallowed(make_account, login):
    """夹具库不是 git 仓库，落库必失败——这时页面上必须看得见原因。

    吞掉它，人只会对着一个「已通过」发呆，也不知道能重推。
    """
    make_account("boss", ["admin"])
    out = login("boss").post("/api/proposals", json={**BODY, "apply": True}).json()
    assert out["publish_error"], "落库失败必须带回原因"
    assert out["status"] == "approved_pending_push", "停在可重推的状态上"


# ── publish_error 按身份遮罩 ──
def test_publish_quietly_masks_push_failure_paths_for_non_admin_reviewers(make_account, login, live_app, monkeypatch):
    from canon.identity.access import viewer_for
    from canon.writeback import proposals as store
    from canon.writeback import publish as publish_mod
    from canon.writeback.publish import PushFailed

    make_account("boss", ["admin"])
    make_account("dev1", ["dev"])
    pid = login("boss").post("/api/proposals", json=BODY).json()["id"]
    conn = _conn(live_app)
    p = store.get(conn, pid)

    def boom(*a, **kw):
        raise PushFailed("推送失败（fatal: unable to access 'C:\\srv\\canon.git/'）", "deadbeef")

    monkeypatch.setattr(publish_mod, "publish", boom)
    from canon.web.api import proposals as proposals_api

    admin_msg = proposals_api._publish_quietly(conn, p, live_app.settings, viewer_for("boss", ["admin"]))
    nonadmin_msg = proposals_api._publish_quietly(
        conn, p, live_app.settings, viewer_for("dev1", ["dev"], write_allowed=True)
    )
    conn.close()

    assert "C:\\srv\\canon.git" in admin_msg, "admin 该看到原文"
    assert "C:\\srv\\canon.git" not in nonadmin_msg, "非 admin 不该看到工作副本的本地路径"
    # PushFailed 时内容其实已经落库了，不能说成「落库暂时失败」
    # （GENERIC_PUBLISH_FAILURE_REASON）——那和已经发生的事实矛盾。
    assert nonadmin_msg == f"{readiness.GENERIC_PUSH_RETRY_REASON}（可以重推）"
    assert "落库暂时失败" not in nonadmin_msg


def test_retry_endpoint_masks_push_failure_paths_for_non_admin_reviewers(make_account, login, live_app, monkeypatch):
    """同一条遮罩规则也要盖住 /retry：重推现在也开给非 admin 写权限者，这条路真实可达。"""
    from fastapi import HTTPException

    from canon.identity.access import viewer_for
    from canon.web.api import proposals as proposals_api
    from canon.writeback.publish import PushFailed

    make_account("boss", ["admin"])
    make_account("dev1", ["dev"])
    pid = login("boss").post("/api/proposals", json=DELETE).json()["id"]
    assert (
        login("boss").post(f"/api/proposals/{pid}/approve", json={"note": ""}).json()["status"]
        == "approved_pending_push"
    )
    conn = _conn(live_app)

    def boom(*a, **kw):
        raise PushFailed("推送失败（fatal: unable to access 'C:\\srv\\canon.git/'）", "deadbeef")

    monkeypatch.setattr(proposals_api, "retry_push", boom)

    with pytest.raises(HTTPException) as admin_exc:
        proposals_api.retry(conn, viewer_for("boss", ["admin"], write_allowed=True), live_app.settings, pid)
    assert "C:\\srv\\canon.git" in admin_exc.value.detail

    with pytest.raises(HTTPException) as nonadmin_exc:
        proposals_api.retry(conn, viewer_for("dev1", ["dev"], write_allowed=True), live_app.settings, pid)
    assert "C:\\srv\\canon.git" not in nonadmin_exc.value.detail
    assert nonadmin_exc.value.detail == f"{readiness.GENERIC_PUSH_RETRY_REASON}（可以重推）"
    assert "落库暂时失败" not in nonadmin_exc.value.detail
    conn.close()


# ── PushFailed 已经落库、PublishFailed 按是否带内部细节分流 ──


def test_publish_quietly_does_not_mask_an_identity_refusal(make_account, login, live_app):
    """PublishFailed 因为身份/权限拒绝（没有 .landed、不是从 GitError 链出来
    的）是内容层面的话——admin 和非 admin 都该看到同一句，不遮。"""
    from canon.identity.access import viewer_for
    from canon.web.api import proposals as proposals_api
    from canon.writeback import proposals as store

    make_account("boss", ["admin"])
    make_account("dev1", ["dev"])
    make_account("petra", ["product"])
    pid = login("boss").post("/api/proposals", json=BODY).json()["id"]
    conn = _conn(live_app)
    store.approve(conn, viewer_for("boss", ["admin"], write_allowed=True), pid, "看过了")
    p = store.get(conn, pid)
    # petra（product 角色，没有写规则）对这个目标目录没有写权限 → publish() 在身份检查
    # 那一步就直接拒绝，根本没碰到 engine.land。
    narrow = viewer_for("petra", ["product"], write_allowed=True)
    msg = proposals_api._publish_quietly(conn, p, live_app.settings, narrow)
    conn.close()
    assert msg is not None and "只读 token，或没有这个目录的写权限" in msg


def test_publish_quietly_masks_a_landed_not_ready_publish_failure(make_account, login, live_app, monkeypatch):
    """PublishFailed 带着 engine.land 的 not_ready/error 结果（``.landed``
    非空）——这条才要遮；admin 仍看原文。"""
    from canon.identity.access import viewer_for
    from canon.web.api import proposals as proposals_api
    from canon.writeback import engine
    from canon.writeback import proposals as store
    from canon.writeback import publish as publish_mod
    from canon.writeback.publish import PublishFailed

    make_account("boss", ["admin"])
    make_account("dev1", ["dev"])
    pid = login("boss").post("/api/proposals", json=BODY).json()["id"]
    conn = _conn(live_app)
    p = store.get(conn, pid)
    fake_landed = engine.Landed(ok=False, code="not_ready", reason="工作副本 C:\\srv\\canon 不是 git 仓库的根")

    def boom(*a, **kw):
        raise PublishFailed(fake_landed.reason, fake_landed)

    monkeypatch.setattr(publish_mod, "publish", boom)
    admin_msg = proposals_api._publish_quietly(conn, p, live_app.settings, viewer_for("boss", ["admin"]))
    nonadmin_msg = proposals_api._publish_quietly(
        conn, p, live_app.settings, viewer_for("dev1", ["dev"], write_allowed=True)
    )
    conn.close()
    assert "C:\\srv\\canon" in admin_msg
    assert "C:\\srv\\canon" not in nonadmin_msg
    assert nonadmin_msg == readiness.GENERIC_PUBLISH_FAILURE_REASON


def test_retry_endpoint_passes_through_conflict_and_value_error_unmasked(make_account, login, live_app, monkeypatch):
    """Conflict / ValueError 说的是状态本身（落点冲突、当前状态不对），
    不是系统内部细节——retry 的兜底 except 不该把它们遮住，哪怕是非 admin。"""
    from fastapi import HTTPException

    from canon.identity.access import viewer_for
    from canon.web.api import proposals as proposals_api
    from canon.writeback.publish import Conflict

    make_account("boss", ["admin"])
    make_account("dev1", ["dev"])
    pid = login("boss").post("/api/proposals", json=DELETE).json()["id"]
    conn = _conn(live_app)
    nonadmin = viewer_for("dev1", ["dev"], write_allowed=True)

    def boom_conflict(*a, **kw):
        raise Conflict("目标文档在提案之后已被改动，请基于最新版重提")

    monkeypatch.setattr(proposals_api, "retry_push", boom_conflict)
    with pytest.raises(HTTPException) as exc:
        proposals_api.retry(conn, nonadmin, live_app.settings, pid)
    assert exc.value.detail == "目标文档在提案之后已被改动，请基于最新版重提"

    def boom_value_error(*a, **kw):
        raise ValueError("当前状态是 pending，无需重推")

    monkeypatch.setattr(proposals_api, "retry_push", boom_value_error)
    with pytest.raises(HTTPException) as exc2:
        proposals_api.retry(conn, nonadmin, live_app.settings, pid)
    assert exc2.value.detail == "当前状态是 pending，无需重推"
