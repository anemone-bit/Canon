"""MCP 上的贡献与审核工具：真 git + bare 远端 + 真 MCP 端点。"""

from __future__ import annotations

import dataclasses
import json
import sqlite3

import pytest

from conftest import git, mcp_call, parse_trailers
from canon.core import audit
from canon.core.config import WRITEBACK_OFF, LlmSettings, Settings
from canon.core.db import connect, init_schema
from canon.core.version import content_version
from canon.identity.access import viewer_from_db
from canon.identity.auth import issue_api_token
from canon.indexing.gitsync import head_sha
from canon.writeback import contributions as C
from canon.writeback import engine, proposals, readiness, tooling
from canon.writeback.proposals import EDIT_VIA

API = "program/apis/crm/crm-Customer.md"
OLD = "# crm · CustomerController"
NEW = "# crm · CustomerController（客户接口）"
SITE = "https://kb.example.com"
UA = "claude-code/2.0.31 (darwin)"
RULES = {"dev": [("program", True), ("business_documentation", True)]}
LLM = LlmSettings(provider="openai", base_url=None, api_key="sk-test", model="fake-model")


def _db(make):
    conn = connect(make.db)
    init_schema(conn)
    return conn


@pytest.fixture
def mcp(wb_live):
    tokens = {
        "zhangsan": wb_live.account("zhangsan", ["qa"], display_name="张三"),
        "lisi": wb_live.account("lisi", ["dev"], display_name="李四", write_rules=RULES, can_write=True),
        "wangwu": wb_live.account("wangwu", ["dev"], display_name="王五", can_write=True),
        "boss_ro": wb_live.account("boss", ["admin"], display_name="老板"),  # account() 默认签只读 token
    }
    conn = _db(wb_live)
    tokens["lisi_ro"] = issue_api_token(conn, "lisi", "lisi-ro")
    conn.close()
    wb_live.tokens = tokens
    wb_live.client = wb_live(public_url=SITE)
    return wb_live


def call(mcp, who, name, args=None, client=None):
    return mcp_call(client or mcp.client, mcp.tokens[who], name, args or {}, user_agent=UA)


def _contribute(mcp, who="zhangsan", **kw):
    args = {"type": "error", "description": "标题少了中文名", "basename": "crm-Customer", "quote": OLD}
    args.update(kw)
    out = call(mcp, who, "submit_contribution", args)
    assert out["accepted"] is True, out
    return out["id"]


def _draft(mcp, cid):
    conn = _db(mcp)
    result = {
        "route": "text", "summary": "标题缺中文名", "located": None, "reasoning": "纯文字",
        "duplicate_of": None, "draft": {"replacements": [{"old": OLD, "new": NEW}]},
        "suggested_location": None, "confidence": "high",
        "base_version": content_version((mcp.repo / API).read_bytes()),
        "gate_report": [], "warnings": [], "refs": ["crm-Customer"], "model": "fake-model",
        "steps": 2, "usage": {"prompt_tokens": 1, "completion_tokens": 1}, "error": None,
    }
    conn.execute(
        "UPDATE contribution SET triage_status = 'done', triage_result = ? WHERE id = ?",
        (json.dumps(result, ensure_ascii=False), cid),
    )
    conn.close()


def _row(mcp, cid):
    conn = _db(mcp)
    try:
        return C.get(conn, cid)
    finally:
        conn.close()


def _trailers(mcp):
    return parse_trailers(git(mcp.repo, "log", "-1", "--format=%B"))


# ── 提贡献 ───────────────────────────────────────────────────────


def test_a_read_only_token_can_submit_a_contribution(mcp):
    out = call(mcp, "zhangsan", "submit_contribution", {"type": "error", "description": "标题少了中文名", "basename": "crm-Customer"})
    assert out["accepted"] is True
    assert out["url"] == f"{SITE}/contributions/{out['id']}"
    assert (out["status"], out["triage"], out["open_on_same_doc"]) == ("pending", "skipped", [])
    row = _row(mcp, out["id"])
    assert (row.channel, row.agent_name) == ("mcp", "claude-code/2.0.31 (token: zhangsan-laptop)")
    again = call(mcp, "zhangsan", "submit_contribution", {"type": "other", "description": "还有一处", "basename": "crm-Customer"})
    assert [o["id"] for o in again["open_on_same_doc"]] == [out["id"]]


def test_submission_refusals_are_readable(mcp, monkeypatch):
    out = call(mcp, "zhangsan", "submit_contribution", {"type": "error", "description": "x", "basename": "根本没有这篇"})
    assert out == {"accepted": False, "code": "not_found", "reason": "根本没有这篇 不存在，或不在你的可见范围内"}
    blank = call(mcp, "zhangsan", "submit_contribution", {"type": "error", "description": "  ", "basename": "crm-Customer"})
    assert blank["accepted"] is False and blank["code"] == "invalid" and "description 必填" in blank["reason"]
    no_doc = call(mcp, "zhangsan", "submit_contribution", {"type": "error", "description": "x"})
    assert no_doc["accepted"] is False and no_doc["code"] == "invalid"
    monkeypatch.setattr(C, "DAILY_LIMIT", 1)
    _contribute(mcp)
    limited = call(mcp, "zhangsan", "submit_contribution", {"type": "error", "description": "再来一条", "basename": "crm-Customer"})
    assert limited["accepted"] is False and limited["code"] == "rate_limited" and "每人每天最多" in limited["reason"]


def test_the_description_does_not_go_into_the_audit(mcp):
    _contribute(mcp, description="很长的一段说明" * 10)
    conn = _db(mcp)
    detail = conn.execute("SELECT detail FROM audit WHERE action = 'mcp_tool' ORDER BY id DESC").fetchone()["detail"]
    conn.close()
    assert "很长的一段说明" not in detail and "<70 字符>" in detail


# ── 队列与详情 ───────────────────────────────────────────────────


def test_list_queue_mixes_contributions_and_proposals(mcp):
    cid = _contribute(mcp)
    proposed = call(mcp, "wangwu", "propose_edit", {"kind": "delete", "basename": "crm-Customer", "content": "", "rationale": "接口下线了"})
    assert proposed["accepted"] is True, proposed
    review = call(mcp, "lisi", "list_queue", {"view": "review"})
    assert review["view"] == "review"
    kinds = {(i["kind"], i["id"]) for i in review["items"]}
    assert kinds == {("contribution", cid), ("proposal", proposed["proposal_id"])}
    item = next(i for i in review["items"] if i["kind"] == "proposal")
    assert set(item) == {"kind", "id", "type", "target", "dir", "summary", "status", "author", "created_at", "claimed_by", "triage"}
    assert (item["type"], item["target"], item["dir"]) == ("delete", "crm-Customer", "program/apis/crm")
    mine = call(mcp, "zhangsan", "list_queue", {"view": "mine"})
    assert [i["id"] for i in mine["items"]] == [cid] and mine["items"][0]["author_seen"] is True
    bad_view = call(mcp, "lisi", "list_queue", {"view": "everything"})
    assert bad_view["ok"] is False and bad_view["code"] == "invalid"


def test_get_contribution_only_offers_what_mcp_can_do(mcp):
    client = mcp(public_url=SITE, llm=LLM, triage_enabled=True)
    cid = _contribute(mcp)
    out = call(mcp, "lisi", "get_contribution", {"id": cid}, client=client)
    assert out["id"] == cid and out["actions"] == ["adopt", "todo", "reject"], "没有重新预处理"
    assert "events" in out and "draft_stale" in out
    assert call(mcp, "lisi", "get_contribution", {"id": 9999})["found"] is False


# ── 审贡献 ───────────────────────────────────────────────────────


def test_review_contribution_adopts_the_draft_and_signs_it(mcp):
    cid = _contribute(mcp)
    _draft(mcp, cid)
    out = call(mcp, "lisi", "review_contribution", {"id": cid, "action": "adopt"})
    assert out["ok"] is True and out["contribution"] == {"id": cid, "status": "landed"}, out
    assert out["files"][0]["url"] == f"{SITE}/doc/crm-Customer"
    t = _trailers(mcp)
    assert t["Agent"] == ["canon-triage (fake-model)"] and t["Reviewed-by"] == ["李四 <lisi@canon.local>"]


def test_review_contribution_sends_to_todo_and_can_claim(mcp):
    cid = _contribute(mcp)
    out = call(mcp, "lisi", "review_contribution", {"id": cid, "action": "todo", "note": "对一下源码", "claim": True})
    assert out == {"ok": True, "id": cid, "status": "todo", "claimed_by": "lisi"}


def test_review_contribution_refusals(mcp):
    cid = _contribute(mcp)
    ro = call(mcp, "lisi_ro", "review_contribution", {"id": cid, "action": "reject", "note": "x"})
    assert ro["ok"] is False and "只读" in ro["reason"] and ro["code"] == "read_only_token"
    claim_misuse = call(mcp, "lisi", "review_contribution", {"id": cid, "action": "adopt", "claim": True})
    assert "claim 只和" in claim_misuse["reason"] and claim_misuse["code"] == "invalid"
    no_note = call(mcp, "lisi", "review_contribution", {"id": cid, "action": "reject"})
    assert no_note["ok"] is False and no_note["code"] == "invalid", "驳回要写 note"
    no_draft = call(mcp, "lisi", "review_contribution", {"id": cid, "action": "adopt"})
    assert no_draft["ok"] is False and "没有可用的草稿" in no_draft["reason"] and no_draft["code"] == "no_draft"
    unknown = call(mcp, "lisi", "review_contribution", {"id": cid, "action": "edit"})
    assert unknown["ok"] is False and unknown["code"] == "invalid"
    assert call(mcp, "lisi", "review_contribution", {"id": 9999, "action": "todo"})["found"] is False
    # 已经处理过的再审一次：状态不对
    assert call(mcp, "lisi", "review_contribution", {"id": cid, "action": "reject", "note": "库里是对的"})["ok"] is True
    again = call(mcp, "wangwu", "review_contribution", {"id": cid, "action": "reject", "note": "我也这么看"})
    assert again["ok"] is False and again["code"] == "wrong_status"


@pytest.mark.parametrize("action,extra", [("todo", {}), ("reject", {"note": "算了"}), ("adopt", {})])
def test_a_writer_cannot_review_their_own_contribution_over_mcp(mcp, action, extra):
    """有写权限的提交人在 MCP 上也审不了自己提的。"""
    cid = _contribute(mcp, who="lisi")
    _draft(mcp, cid)
    out = call(mcp, "lisi", "review_contribution", {"id": cid, "action": action, **extra})
    assert out["ok"] is False and "不能审" in out["reason"] and out["code"] == "not_reviewer", out
    assert call(mcp, "lisi", "get_contribution", {"id": cid})["actions"] == [], "撤回只在网页上，MCP 上一个动作都没有"
    assert _row(mcp, cid).status == "pending"


@pytest.mark.parametrize("engine_code", ["conflict", "busy", "rejected", "not_ready", "push_conflict", "error"])
def test_adopt_landing_failure_keeps_the_engine_code(mcp, monkeypatch, engine_code):
    """Review Focus 1：LandingFailed 的 payload 带引擎 code，出口不能被 ContributionError.kind 盖掉。"""
    from canon.writeback import engine

    cid = _contribute(mcp)
    _draft(mcp, cid)
    monkeypatch.setattr(
        engine, "land", lambda *a, **kw: engine.Landed(ok=False, code=engine_code, reason="引擎说不行")
    )
    out = call(mcp, "lisi", "review_contribution", {"id": cid, "action": "adopt"})
    assert out["ok"] is False and out["code"] == engine_code, out
    assert _row(mcp, cid).status == "pending" and _row(mcp, cid).claimed_by is None, "落库没成，占位还回去了"


# ── 待修复 ───────────────────────────────────────────────────────


def test_update_todo_claim_release_close(mcp):
    cid = _contribute(mcp)
    call(mcp, "lisi", "review_contribution", {"id": cid, "action": "todo"})
    assert call(mcp, "wangwu", "update_todo", {"id": cid, "action": "claim"})["claimed_by"] == "wangwu"
    taken = call(mcp, "lisi", "update_todo", {"id": cid, "action": "claim"})
    assert taken["ok"] is False and "已被 wangwu 认领" in taken["reason"] and taken["code"] == "claimed_by_other"
    stranger = call(mcp, "lisi", "update_todo", {"id": cid, "action": "release"})
    assert stranger["ok"] is False and stranger["code"] == "not_claimer"
    assert call(mcp, "wangwu", "update_todo", {"id": cid, "action": "release", "note": "卡在没有源码"})["claimed_by"] is None
    nobody = call(mcp, "lisi", "update_todo", {"id": cid, "action": "release"})
    assert nobody["ok"] is False and "还没人认领" in nobody["reason"] and nobody["code"] == "wrong_status"
    no_note = call(mcp, "lisi", "update_todo", {"id": cid, "action": "close"})
    assert no_note["ok"] is False and no_note["code"] == "invalid", "判定无需修改要写 note"
    unknown = call(mcp, "lisi", "update_todo", {"id": cid, "action": "finish"})
    assert unknown["ok"] is False and unknown["code"] == "invalid"
    closed = call(mcp, "lisi", "update_todo", {"id": cid, "action": "close", "note": "核实后库里是对的"})
    assert closed["status"] == "rejected"
    late = call(mcp, "wangwu", "update_todo", {"id": cid, "action": "claim"})
    assert late["ok"] is False and late["code"] == "wrong_status", "已经判定完的不能再认领"


def test_write_kb_with_a_todo_id_fixes_the_contribution(mcp):
    cid = _contribute(mcp)
    call(mcp, "lisi", "review_contribution", {"id": cid, "action": "todo", "claim": True})
    doc = call(mcp, "lisi", "get_doc", {"basename": "crm-Customer"})
    out = call(
        mcp,
        "lisi",
        "write_kb",
        {
            "message": "补上 crm-Customer 标题里的中文名",
            "changes": [{"op": "edit", "basename": "crm-Customer", "base_version": doc["version"], "replacements": [{"old": OLD, "new": NEW}]}],
            "sources": [{"kind": "source", "value": "acme.crm@3f9c21a CustomerController.cs:1"}],
            "todo_id": cid,
        },
    )
    assert out["ok"] is True and out["todo"] == {"id": cid, "status": "fixed"}, out
    t = _trailers(mcp)
    assert t["Change-Type"] == ["contribution"] and t["Contribution"] == [str(cid)]
    assert t["Reported-by"] == ["张三 <zhangsan@canon.local>"] and t["Reviewed-by"] == ["李四 <lisi@canon.local>"]
    assert t["Edited-by"] == ["李四 <lisi@canon.local>"]
    assert t["Agent"] == ["claude-code/2.0.31 (token: lisi-laptop)"]
    assert _row(mcp, cid).status == "fixed"


def test_a_fix_may_land_on_another_document_and_that_is_recorded(mcp):
    cid = _contribute(mcp)
    call(mcp, "lisi", "review_contribution", {"id": cid, "action": "todo"})
    doc = call(mcp, "lisi", "get_doc", {"basename": "crm-业务与数据流转"})
    out = call(
        mcp,
        "lisi",
        "write_kb",
        {
            "message": "在业务文档里补一句客户接口的叫法",
            "changes": [{"op": "edit", "basename": "crm-业务与数据流转", "base_version": doc["version"], "replacements": [{"old": "- 这一节是未核实断言。", "new": "- 这一节是未核实断言。\n- 客户接口即 CustomerController。"}]}],
            "todo_id": cid,
        },
    )
    assert out["ok"] is True and out["todo"]["status"] == "fixed", out
    conn = _db(mcp)
    last = C.events(conn, cid)[-1]
    conn.close()
    assert last["action"] == "fix" and last["detail"]["touched_target"] is False
    assert [e for e in C.events(_db(mcp), cid) if e["action"] == "claim"][-1]["detail"] == {"auto": True}, "未认领时修复即自动认领"


@pytest.mark.parametrize("case", ["claimed_by_someone_else", "not_in_the_pool", "missing"])
def test_write_kb_todo_id_refusals(mcp, case):
    cid = _contribute(mcp)
    if case == "claimed_by_someone_else":
        call(mcp, "lisi", "review_contribution", {"id": cid, "action": "todo"})
        call(mcp, "wangwu", "update_todo", {"id": cid, "action": "claim"})
        word, code = "已被 wangwu 认领", "claimed_by_other"
    elif case == "not_in_the_pool":
        word, code = "不在待修复池里", "wrong_status"
    else:
        cid, word, code = 9999, "不存在", "not_found"
    doc = call(mcp, "lisi", "get_doc", {"basename": "crm-Customer"})
    out = call(
        mcp,
        "lisi",
        "write_kb",
        {"message": "修", "changes": [{"op": "edit", "basename": "crm-Customer", "base_version": doc["version"], "replacements": [{"old": OLD, "new": NEW}]}], "todo_id": cid},
    )
    assert out["ok"] is False and word in out["reason"]
    assert out["code"] == code
    assert git(mcp.repo, "log", "-1", "--format=%s").strip() == "init", "一个字节都没写"


# ── 工具函数本身：MCP 的参数校验（pydantic）在前，走不到的分支在这里直接测 ─────


def test_write_guard_gives_a_code_and_checks_the_read_only_token_first(mcp, monkeypatch):
    """Review Focus 2：只读 token 先于一切（写回关着、没就绪）得到 read_only_token。"""
    conn = _db(mcp)
    on = Settings(kb_root=mcp.repo, db_path=mcp.db, writeback_enabled=True)
    off = Settings(kb_root=mcp.repo, db_path=mcp.db, writeback_enabled=False)
    writer = viewer_from_db(conn, "lisi", write_allowed=True)
    read_only = viewer_from_db(conn, "lisi", write_allowed=False)
    anonymous = dataclasses.replace(writer, user_id=None)

    assert tooling.write_guard(conn, on, writer) is None
    assert tooling.write_guard(conn, None, writer)[0] == "error"
    assert tooling.write_guard(conn, on, anonymous)[0] == "unauthenticated"
    assert tooling.write_guard(conn, on, read_only) == ("read_only_token", C.READ_ONLY_REVIEW)
    off_code, off_reason = tooling.write_guard(conn, off, writer)
    assert off_code == "writeback_off" and off_reason, "原因文案按身份遮蔽，这里只认 code"
    assert tooling.write_guard(conn, off, read_only)[0] == "read_only_token", "只读排在写回开关之前"

    monkeypatch.setattr(readiness, "state", lambda *a, **kw: {"enabled": True, "ready": False, "reason": "工作副本不在"})
    code, reason = tooling.write_guard(conn, on, writer)
    assert (code, reason) == ("not_ready", "写回未就绪：工作副本不在")
    assert tooling.write_guard(conn, on, read_only)[0] == "read_only_token", "只读排在就绪检查之前"


def test_tools_refuse_a_missing_configuration_and_a_bad_id_with_a_code(mcp):
    conn = _db(mcp)
    on = Settings(kb_root=mcp.repo, db_path=mcp.db, writeback_enabled=True)
    writer = viewer_from_db(conn, "lisi", write_allowed=True)
    out = tooling.submit_contribution(conn, None, writer, type="error", description="x", basename="crm-Customer")
    assert out == {"accepted": False, "code": "error", "reason": "服务端没有给出配置"}
    for name, args in (
        ("get_contribution", {}),
        ("review_contribution", {"action": "todo"}),
        ("update_todo", {"action": "claim"}),
        ("review_proposal", {"action": "approve"}),
    ):
        out = getattr(tooling, name)(conn, on, writer, id="abc", **args)
        assert out["ok"] is False and out["code"] == "invalid", (name, out)
    for name, args in (("review_contribution", {"action": "todo"}), ("update_todo", {"action": "claim"}), ("review_proposal", {"action": "approve"})):
        out = getattr(tooling, name)(conn, None, writer, id=1, **args)
        assert out["ok"] is False and out["code"] == "error", (name, out)


# ── 已经做成的事，不因为一行流水写不进去就报失败 ─────────────────


def _locked(*_args, **_kwargs):
    raise sqlite3.OperationalError("database is locked")


def _change(mcp, **extra):
    doc = call(mcp, "lisi", "get_doc", {"basename": "crm-Customer"})
    edit = {"op": "edit", "basename": "crm-Customer", "base_version": doc["version"], "replacements": [{"old": OLD, "new": NEW}]}
    return {"message": "补上标题里的中文名", "changes": [edit], **extra}


def _raw_call(mcp, who, name, args):
    """不经 ``mcp_call``：那边遇到「Error executing tool」会先在解析 JSON 时炸掉，看不出是哪一种失败。"""
    r = mcp.client.post(
        "/mcp/",
        headers={
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {mcp.tokens[who]}",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
    )
    return r.json()["result"]


def test_a_landed_write_kb_is_reported_as_landed_even_when_no_audit_row_can_be_written(mcp, monkeypatch, caplog):
    """报成失败的话，agent 会再写一遍。库正忙写不进审计时，落库照样是落了；少的那一行留在日志里。"""
    args = _change(mcp)
    monkeypatch.setattr(audit, "record", _locked)
    result = _raw_call(mcp, "lisi", "write_kb", args)
    assert result["isError"] is False, result
    out = json.loads(result["content"][0]["text"])
    assert out["ok"] is True and out["commit"] == head_sha(mcp.repo)
    assert NEW in (mcp.repo / API).read_text(encoding="utf-8")
    assert any("审计" in r.getMessage() and "write_kb" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("why", ["locked", "closed_meanwhile"])
def test_a_landed_fix_says_so_when_the_todo_could_not_be_closed(mcp, monkeypatch, why):
    """文档已经改了，只是贡献没收成尾：照实说，不能让人以为要重写。"""
    cid = _contribute(mcp)
    call(mcp, "lisi", "review_contribution", {"id": cid, "action": "todo", "claim": True})
    args = _change(mcp, todo_id=cid)
    if why == "locked":
        monkeypatch.setattr(C, "mark_fixed", _locked)
    else:  # 落库那几秒里别人把它判成了无需修改
        real = engine.land

        def land_then_closed(*a, **kw):
            landed = real(*a, **kw)
            conn = _db(mcp)
            conn.execute("UPDATE contribution SET status = 'rejected' WHERE id = ?", (cid,))
            conn.close()
            return landed

        monkeypatch.setattr(engine, "land", land_then_closed)
    out = call(mcp, "lisi", "write_kb", args)
    assert out["ok"] is True and out["commit"] == head_sha(mcp.repo), out
    assert out["todo"] == {"id": cid, "status": "todo" if why == "locked" else "rejected"}
    assert f"#{cid}" in out["note"] and "已落库" in out["note"], out


def test_an_adopted_draft_that_landed_is_not_reported_as_a_failure(mcp, monkeypatch):
    cid = _contribute(mcp)
    _draft(mcp, cid)
    monkeypatch.setattr(C, "mark_landed", _locked)
    out = call(mcp, "lisi", "review_contribution", {"id": cid, "action": "adopt"})
    assert out["ok"] is True and out["commit"] == head_sha(mcp.repo), out
    assert out["contribution"] == {"id": cid, "status": "pending"} and f"#{cid}" in out["note"]


@pytest.mark.parametrize("lost", ["proposal_merged", "status"])
def test_an_approved_proposal_that_landed_is_not_reported_as_a_crash(mcp, monkeypatch, lost):
    """少一行「已合入」的审计：照样算成。连状态都没记上：说清已经落库，稍后重推会按署名补上。"""
    proposed = call(mcp, "wangwu", "propose_edit", {"kind": "delete", "basename": "crm-Customer", "content": "", "rationale": "接口下线了"})
    pid = proposed["proposal_id"]
    if lost == "status":
        monkeypatch.setattr(proposals, "mark_merged", _locked)
    else:
        real = audit.record
        monkeypatch.setattr(
            audit, "record", lambda *a, **kw: _locked() if kw.get("action") == lost else real(*a, **kw)
        )
    out = call(mcp, "lisi", "review_proposal", {"id": pid, "action": "approve", "note": "下线"})
    assert not (mcp.repo / API).exists()
    if lost == "status":
        assert (out["ok"], out["code"], out["status"]) == (False, "pending_push", "approved_pending_push"), out
        assert "已通过并落库" in out["reason"]
    else:
        assert (out["ok"], out["status"]) == (True, "merged"), out


@pytest.mark.parametrize(
    "tool,table,args",
    [
        ("submit_contribution", "contribution", {"type": "error", "description": "标题少了中文名", "basename": "crm-Customer"}),
        ("propose_edit", "proposal", {"kind": "delete", "basename": "crm-Customer", "content": "", "rationale": "接口下线了"}),
    ],
)
def test_a_submission_is_stored_whole_or_not_at_all(mcp, monkeypatch, tool, table, args):
    """审计写不进去就整条不收：收了却报失败，agent 再提一次就成了两条。"""
    monkeypatch.setattr(audit, "record", _locked)
    assert _raw_call(mcp, "lisi", tool, args)["isError"] is True
    conn = _db(mcp)
    assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    conn.close()


# ── 审提案 ───────────────────────────────────────────────────────


def test_review_proposal_approves_and_lands(mcp):
    proposed = call(mcp, "wangwu", "propose_edit", {"kind": "delete", "basename": "crm-Customer", "content": "", "rationale": "接口下线了"})
    out = call(mcp, "lisi", "review_proposal", {"id": proposed["proposal_id"], "action": "approve", "note": "确实下线了"})
    assert out["ok"] is True and out["status"] == "merged" and out["commit"], out
    assert not (mcp.repo / API).exists()
    t = _trailers(mcp)
    assert t["Change-Type"] == ["proposal"] and t["Reviewed-by"] == ["李四 <lisi@canon.local>"]
    assert t["Proposed-by"] == ["王五 <wangwu@canon.local>"]


def test_review_proposal_refusals(mcp):
    proposed = call(mcp, "wangwu", "propose_edit", {"kind": "delete", "basename": "crm-Customer", "content": "", "rationale": "接口下线了"})
    pid = proposed["proposal_id"]
    own = call(mcp, "wangwu", "review_proposal", {"id": pid, "action": "approve"})
    assert own["ok"] is False and "不能审自己发起的" in own["reason"] and own["code"] == "not_reviewer", own
    own_reject = call(mcp, "wangwu", "review_proposal", {"id": pid, "action": "reject", "note": "算了"})
    assert own_reject["ok"] is False and own_reject["code"] == "not_reviewer", own_reject
    no_note = call(mcp, "lisi", "review_proposal", {"id": pid, "action": "reject"})
    assert no_note["ok"] is False and no_note["code"] == "invalid", "驳回要写 note"
    ro = call(mcp, "lisi_ro", "review_proposal", {"id": pid, "action": "approve"})
    assert ro["ok"] is False and "只读" in ro["reason"] and ro["code"] == "read_only_token", ro
    zhang = call(mcp, "zhangsan", "review_proposal", {"id": pid, "action": "approve"})
    assert zhang["ok"] is False and zhang["code"] == "read_only_token", zhang
    assert call(mcp, "lisi", "review_proposal", {"id": 9999, "action": "approve"})["found"] is False
    bad_action = call(mcp, "lisi", "review_proposal", {"id": pid, "action": "merge"})
    assert bad_action["ok"] is False and bad_action["code"] == "invalid", bad_action


def test_review_proposal_state_refusals_carry_the_precise_code(mcp):
    """approve / reject 抛的异常自己带着 kind：已经 rejected 的不能再通过 / 再拒绝 → wrong_status。"""
    proposed = call(mcp, "wangwu", "propose_edit", {"kind": "delete", "basename": "crm-Customer", "content": "", "rationale": "接口下线了"})
    pid = proposed["proposal_id"]
    done = call(mcp, "lisi", "review_proposal", {"id": pid, "action": "reject", "note": "先留着"})
    assert done == {"ok": True, "id": pid, "status": "rejected"}, done
    again = call(mcp, "lisi", "review_proposal", {"id": pid, "action": "approve", "note": "改主意了"})
    assert again["ok"] is False and again["code"] == "wrong_status" and "只有 pending" in again["reason"], again
    twice = call(mcp, "lisi", "review_proposal", {"id": pid, "action": "reject", "note": "再来一次"})
    assert twice["ok"] is False and twice["code"] == "wrong_status", twice


def test_review_proposal_publish_failures_carry_a_code(mcp):
    """通过了但落库没成：状态与原因照旧，另给 code——冲突 conflict；已 commit 没推上去 pending_push。"""
    from conftest import commit_file

    clash = call(mcp, "wangwu", "propose_edit", {"kind": "delete", "basename": "crm-Customer", "content": "", "rationale": "接口下线了"})
    commit_file(mcp.repo, API, (mcp.repo / API).read_text(encoding="utf-8") + "\n别人先改了。\n", "别人的改动")
    out = call(mcp, "lisi", "review_proposal", {"id": clash["proposal_id"], "action": "approve", "note": "下线"})
    assert out["ok"] is False and out["code"] == "conflict" and out["status"] == "conflict", out
    assert out["reason"] and out["commit"] is None, out
    assert out["id"] == clash["proposal_id"]


def test_review_proposal_a_failed_push_is_pending_push(mcp, monkeypatch):
    from canon.writeback import engine

    real_land = engine.land
    # 真提交、真落库，只是不推：模拟「已 commit 没推上去」（远端写坏会先被 readiness 拦成 not_ready）
    monkeypatch.setattr(engine, "land", lambda *a, **kw: real_land(*a, **{**kw, "push": False}))
    proposed = call(mcp, "wangwu", "propose_edit", {"kind": "delete", "basename": "crm-Customer", "content": "", "rationale": "接口下线了"})
    out = call(mcp, "lisi", "review_proposal", {"id": proposed["proposal_id"], "action": "approve", "note": "下线"})
    assert out["ok"] is False and out["code"] == "pending_push" and out["status"] == "approved_pending_push", out
    assert out["commit"] and out["reason"], "已 commit 的提案带着 commit，可重推"


def test_propose_edit_over_mcp_redirects_non_admin_edits(mcp):
    out = call(mcp, "lisi", "propose_edit", {"kind": "edit", "basename": "crm-Customer", "content": "# x\n", "rationale": "改", "evidence": [{"kind": "source", "value": "a.cs:1"}]})
    assert out == {"accepted": False, "code": "wrong_tool", "reason": EDIT_VIA}


def test_propose_edit_refusal_codes(mcp):
    delete = {"kind": "delete", "basename": "crm-Customer", "content": "", "rationale": "接口下线了"}
    # 没有源目录写权限的人提删除：zhangsan 是 qa，能看 program/apis 但没有写规则
    out = call(mcp, "zhangsan", "propose_edit", delete)
    assert out["accepted"] is False and out["code"] == "no_write_grant" and "写权限者" in out["reason"], out
    # 提不存在 / 看不见的文档
    out = call(mcp, "lisi", "propose_edit", {**delete, "basename": "根本没有这篇"})
    assert out["accepted"] is False and out["code"] == "not_found" and "不在你的可见范围" in out["reason"], out
    assert out["gate_report"] == [] and "改好再提" in out["hint"], "Rejected 出口的 gate_report / hint 照旧"
    # rationale 为空
    out = call(mcp, "lisi", "propose_edit", {**delete, "rationale": "  "})
    assert out["accepted"] is False and out["code"] == "invalid" and "rationale" in out["reason"], out
    # 移动要两头都能写：目标目录 requirements/PRD 不在 lisi 的写规则里
    out = call(mcp, "lisi", "propose_edit", {"kind": "move", "basename": "crm-Customer", "content": "", "rationale": "挪", "zone": "requirements", "directory": "PRD"})
    assert out["accepted"] is False and out["code"] == "no_write_grant", out
    # 提交成功的不带 code
    ok = call(mcp, "wangwu", "propose_edit", delete)
    assert ok["accepted"] is True and "code" not in ok, ok


def test_whoami_now_advertises_contributions_and_review(mcp):
    features = call(mcp, "lisi", "whoami")["server"]["features"]
    assert {"write_kb", "contributions", "review", "refusal_codes"} <= set(features) and "triage" not in features
    with_model = call(mcp, "lisi", "whoami", client=mcp(llm=LLM, triage_enabled=True))["server"]["features"]
    assert "triage" in with_model


# ── 三种状态（只读 / 可写 / 写回关闭） ───────────────────
@pytest.mark.parametrize("state", ["只读", "可写", "写回关闭"])
def test_the_new_tools_in_each_token_state(wb_live, state):
    zhangsan = wb_live.account("zhangsan", ["qa"])
    lisi = wb_live.account("lisi", ["dev"], write_rules=RULES, can_write=(state != "只读"))
    wangwu = wb_live.account("wangwu", ["dev"], can_write=True)
    on = wb_live()
    off = wb_live(writeback_enabled=(state != "写回关闭"))
    cid = mcp_call(on, zhangsan, "submit_contribution", {"type": "error", "description": "x", "basename": "crm-Customer"})["id"]
    pid = mcp_call(on, wangwu, "propose_edit", {"kind": "delete", "basename": "crm-Customer", "content": "", "rationale": "下线"})["proposal_id"]
    calls = {
        "submit_contribution": {"type": "error", "description": "y", "basename": "crm-Customer"},
        "list_queue": {"view": "review"},
        "get_contribution": {"id": cid},
        "review_contribution": {"id": cid, "action": "todo"},
        "update_todo": {"id": cid, "action": "claim"},
        "review_proposal": {"id": pid, "action": "reject", "note": "先不删"},
    }
    for name, args in calls.items():
        out = mcp_call(off, lisi, name, args)
        if state == "写回关闭":
            assert out == {"ok": False, "code": "writeback_off", "reason": WRITEBACK_OFF}, name
        elif name in ("submit_contribution",):
            assert out["accepted"] is True, (name, out)
        elif name in ("list_queue", "get_contribution"):
            assert out.get("ok") is not False, (name, out)
        elif state == "只读":
            assert out["ok"] is False and "只读" in out["reason"] and out["code"] == "read_only_token", (name, out)
        else:
            assert out["ok"] is True, (name, out)


def test_a_bad_argument_value_becomes_an_invalid_refusal(mcp):
    """走 mcp_server 的 ValueError 兜底、能真到那一步的参数问题，回 ok False + code "invalid"。

    brief 里设想的 ``write_kb(changes="…")`` 走不到这条路：MCP SDK 按签名（``changes: list[dict]``、
    ``todo_id: int | None``、``id: int``）先做 pydantic 校验，类型不对在协议层就是 ``isError``、根本
    进不了 ``tooling``——写侧工具没有哪个参数能过了类型校验、又在工具里抛 ``ValueError``。
    真能走到兜底的是 ``docs_for_repo(repo=…)``：``repo: str`` 过得了校验，空白值在工具里抛
    ``ValueError("repo 要给仓库名…")``，不带 kind，兜底落到默认的 ``invalid``。"""
    for repo in ("", "   "):
        out = call(mcp, "lisi", "docs_for_repo", {"repo": repo})
        assert out["ok"] is False and out["code"] == "invalid", out
        assert "repo 要给仓库名" in out["reason"], "reason 文案照旧"


def test_the_fallback_keeps_a_tagged_code_and_defaults_the_rest(mcp, monkeypatch):
    """兜底 catch 的三种来路：异常自己挂了 kind 就用它；PermissionError 没挂默认 forbidden；
    ValueError 没挂默认 invalid。reason 一律是 ``str(exc)``。"""
    from canon.agent import tools
    from canon.writeback import refusals

    cases = [
        (refusals.tag(ValueError("挂了"), "not_found"), "not_found"),
        (refusals.tag(PermissionError("挂了"), "no_write_grant"), "no_write_grant"),
        (PermissionError("没挂"), "forbidden"),
        (ValueError("没挂"), "invalid"),
    ]
    for exc, code in cases:

        def boom(*_a, _exc=exc, **_kw):
            raise _exc

        monkeypatch.setattr(tools, "call", boom)
        out = call(mcp, "lisi", "whoami")
        assert out == {"ok": False, "code": code, "reason": str(exc)}, (exc, out)


# ── 只读 token：审核与待修复的每个动作都是写 ──
#: (前置状态, 工具, 参数)。write_kb 的参数运行时现拼（要当前版本）
MCP_REVIEW_CALLS = [
    ("pending", "review_contribution", {"action": "adopt"}),
    ("pending", "review_contribution", {"action": "todo", "note": "核实"}),
    ("pending", "review_contribution", {"action": "todo", "claim": True}),
    ("pending", "review_contribution", {"action": "reject", "note": "库里是对的"}),
    ("todo", "update_todo", {"action": "claim"}),
    ("claimed", "update_todo", {"action": "release", "note": "放手"}),
    ("todo", "update_todo", {"action": "close", "note": "库里是对的"}),
    ("claimed", "update_todo", {"action": "close", "note": "库里是对的"}),
    ("todo", "write_kb", None),
    ("proposal", "review_proposal", {"action": "approve", "note": "确实下线了"}),
    ("proposal", "review_proposal", {"action": "reject", "note": "先不删"}),
]


def _snapshot(mcp, state, target):
    conn = _db(mcp)
    try:
        table = "proposal" if state == "proposal" else "contribution"
        row = tuple(conn.execute(f"SELECT * FROM {table} WHERE id = ?", (target,)).fetchone())
        events = conn.execute("SELECT count(*) FROM contribution_event").fetchone()[0]
        audits = conn.execute("SELECT count(*) FROM audit WHERE action != 'mcp_tool'").fetchone()[0]
    finally:
        conn.close()
    return row, events, audits, git(mcp.repo, "rev-parse", "HEAD").strip()


@pytest.mark.parametrize("who", ["lisi_ro", "boss_ro"])
@pytest.mark.parametrize("state,tool,args", MCP_REVIEW_CALLS)
def test_every_review_and_todo_action_refuses_a_read_only_token(mcp, who, state, tool, args):
    if state == "proposal":
        target = call(mcp, "wangwu", "propose_edit", {"kind": "delete", "basename": "crm-Customer", "content": "", "rationale": "接口下线了"})["proposal_id"]
    else:
        target = _contribute(mcp)
        _draft(mcp, target)
        if state in ("todo", "claimed"):
            assert call(mcp, "wangwu", "review_contribution", {"id": target, "action": "todo"})["ok"] is True
        if state == "claimed":
            assert call(mcp, "lisi", "update_todo", {"id": target, "action": "claim"})["ok"] is True
    if tool == "write_kb":
        doc = call(mcp, "lisi", "get_doc", {"basename": "crm-Customer"})
        change = {"op": "edit", "basename": "crm-Customer", "base_version": doc["version"], "replacements": [{"old": OLD, "new": NEW}]}
        args = {"message": "补上中文名", "changes": [change], "todo_id": target}
    else:
        args = {"id": target, **args}
    before = _snapshot(mcp, state, target)
    out = call(mcp, who, tool, args)
    assert out["ok"] is False and "只读" in out["reason"], (tool, args, out)
    assert out["code"] == "read_only_token", (tool, args, out)
    assert _snapshot(mcp, state, target) == before, "状态、时间线、审计、工作副本一个字节都不动"
    assert call(mcp, "lisi", tool, args)["ok"] is True, "同一个人换可写 token 就能做"
