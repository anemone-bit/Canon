"""预处理循环：假 provider 跑四种分诊、草稿校验失败回模型重试、事实改动迹象、
步数与超时、队列与重启恢复。"""

from __future__ import annotations

import dataclasses
import json

import pytest

from conftest import ScriptedProvider, text_turn, tool_turn
from canon.core.config import LlmSettings
from canon.core.version import content_version
from canon.identity.access import set_role_write_scopes, viewer_from_db
from canon.identity.users import create_user
from canon.writeback import contributions as C
from canon.writeback import triage

LLM = LlmSettings(provider="openai", base_url=None, api_key="sk-test", model="fake-model")
API = "program/apis/crm/crm-Customer.md"
OLD = "# crm · CustomerController"
NEW = "# crm · CustomerController（客户接口）"


@pytest.fixture
def kb(wb):
    for name, roles in (("zhangsan", ["qa"]), ("lisi", ["dev"]), ("petra", ["product"]), ("boss", ["admin"])):
        create_user(wb.conn, name, "pw-123456", roles=roles)
    set_role_write_scopes(wb.conn, "dev", [("program", True), ("business_documentation", True)])
    wb.llm = dataclasses.replace(wb.settings, llm=LLM, triage_enabled=True)
    return wb


def _submit(kb, basename="crm-Customer", **kw):
    args = {
        "type": "error",
        "description": "标题只写了 CustomerController，应该带上中文名「客户接口」",
        "basename": basename,
        "quote": OLD,
    }
    args.update(kw)
    return C.submit(kb.conn, kb.llm, viewer_from_db(kb.conn, "zhangsan"), **args)


def _verdict(**kw):
    out = {"route": "verify", "summary": "要对一下源码", "confidence": "medium", "reasoning": "要看 CustomerController.cs"}
    out.update(kw)
    return out


def _text(old=OLD, new=NEW, **kw):
    return _verdict(
        route="text",
        summary="标题缺中文名",
        confidence="high",
        reasoning="纯文字补充",
        located={"basename": "crm-Customer", "section": None, "excerpt": OLD},
        draft={"replacements": [{"old": old, "new": new}]},
        **kw,
    )


def _run(kb, c, *turns, clock=None):
    provider = ScriptedProvider(*turns)
    kwargs = {"clock": clock} if clock else {}
    result = triage.run_triage(kb.conn, kb.llm, C.get(kb.conn, c.id), provider=provider, **kwargs)
    return result, provider


def _errors(report):
    return [r for rep in report for r in rep["results"] if r["ok"] is False and r["level"] == "error"]


# ── 四种分诊 ─────────────────────────────────────────────────────


def test_a_text_route_with_a_good_draft(kb):
    c = _submit(kb)
    result, provider = _run(
        kb,
        c,
        tool_turn("get_doc", {"basename": "crm-Customer", "raw": True}),
        tool_turn("submit_triage", _text(), id="t2"),
    )
    assert result["route"] == "text" and result["confidence"] == "high"
    assert result["draft"] == {"replacements": [{"old": OLD, "new": NEW}]}
    assert result["base_version"] == content_version((kb.repo / API).read_bytes())
    assert result["located"] == {"basename": "crm-Customer", "section": None, "excerpt": OLD}
    assert result["gate_report"] and _errors(result["gate_report"]) == []
    assert result["warnings"] == [], "只补了中文，没有新标识符 / 数字"
    assert "crm-Customer" in result["refs"]
    assert (result["model"], result["steps"], result["error"]) == ("fake-model", 2, None)
    assert result["usage"] == {"prompt_tokens": 200, "completion_tokens": 40}
    assert provider.calls == 2


def test_a_verify_route_drops_any_draft(kb):
    result, _ = _run(kb, _submit(kb), tool_turn("submit_triage", _verdict(draft={"replacements": [{"old": OLD, "new": NEW}]})))
    assert result["route"] == "verify" and result["draft"] is None
    assert result["warnings"] == ["分诊不是 text，草稿已丢弃"]


def test_reject_suggested_cites_its_evidence(kb):
    result, _ = _run(
        kb,
        _submit(kb),
        tool_turn(
            "submit_triage",
            _verdict(route="reject_suggested", reasoning="库表里就是这么叫的，见 [[crm-库表结构#表结构]]"),
        ),
    )
    assert result["route"] == "reject_suggested"
    assert "crm-库表结构" in result["refs"], "理由里引用的文档要记下来，展示时按查看人过滤"


def test_duplicate_points_at_another_open_contribution(kb):
    first = _submit(kb)
    second = _submit(kb, description="标题少了中文名")
    result, provider = _run(kb, second, tool_turn("submit_triage", _verdict(route="duplicate", duplicate_of=first.id)))
    assert (result["route"], result["duplicate_of"]) == ("duplicate", first.id)
    brief = provider.seen[0]["messages"][0].content
    assert f"#{first.id}" in brief, "这篇的未关闭贡献直接放进提示词，不另给工具"


# ── 不合格就回给模型改，最多两次 ─────────────────────────────────


def test_a_wrong_duplicate_goes_back_to_the_model(kb):
    first = _submit(kb)
    second = _submit(kb)
    result, provider = _run(
        kb,
        second,
        tool_turn("submit_triage", _verdict(route="duplicate", duplicate_of=9999)),
        tool_turn("submit_triage", _verdict(route="duplicate", duplicate_of=first.id), id="t2"),
    )
    assert result["duplicate_of"] == first.id
    feedback = provider.seen[1]["messages"][-1]
    assert feedback.role == "tool" and "duplicate_of" in feedback.content


def test_a_draft_that_does_not_match_goes_back_to_the_model(kb):
    result, provider = _run(
        kb,
        _submit(kb),
        tool_turn("submit_triage", _text(old="根本没有这一句")),
        tool_turn("submit_triage", _text(), id="t2"),
    )
    assert result["draft"] == {"replacements": [{"old": OLD, "new": NEW}]}
    assert "出现了 0 次" in provider.seen[1]["messages"][-1].content


def test_a_draft_that_keeps_failing_is_dropped_after_two_corrections(kb):
    bad = _text(old="根本没有这一句")
    result, provider = _run(
        kb,
        _submit(kb),
        tool_turn("submit_triage", bad),
        tool_turn("submit_triage", bad, id="t2"),
        tool_turn("submit_triage", bad, id="t3"),
    )
    assert provider.calls == 3, "第三次交上来就收尾，不再回给模型"
    assert result["route"] == "text" and result["draft"] is None
    assert any("已丢弃" in w for w in result["warnings"])


def test_a_draft_must_not_touch_frontmatter(kb):
    bad = _text(old="updated: 2026-08-27", new="updated: 2026-10-01")
    result, provider = _run(
        kb,
        _submit(kb),
        tool_turn("submit_triage", bad),
        tool_turn("submit_triage", _text(), id="t2"),
    )
    assert "frontmatter" in provider.seen[1]["messages"][-1].content
    assert result["draft"] == {"replacements": [{"old": OLD, "new": NEW}]}


def test_a_draft_that_breaks_a_gate_keeps_its_red_crosses(kb):
    broken = _text(new=OLD + " 见 [[根本不存在的文档]]")
    result, provider = _run(
        kb,
        _submit(kb),
        tool_turn("submit_triage", broken),
        tool_turn("submit_triage", broken, id="t2"),
        tool_turn("submit_triage", broken, id="t3"),
    )
    assert "闸门" in provider.seen[1]["messages"][-1].content
    assert result["draft"] is not None, "只剩闸门没过：草稿留着，审核人看红叉"
    assert [e["gate"] for e in _errors(result["gate_report"])] == ["links_resolve"]
    assert any("闸门" in w for w in result["warnings"])


def test_an_unknown_route_that_never_gets_fixed_fails(kb):
    bad = _verdict(route="looks_fine")
    with pytest.raises(triage.TriageFailed) as exc:
        _run(kb, _submit(kb), *[tool_turn("submit_triage", bad, id=f"t{i}") for i in range(3)])
    assert "route" in str(exc.value)


def test_text_needs_a_target_document(kb):
    c = _submit(kb, type="missing", basename=None, quote=None, directory="program/apis/crm")
    result, provider = _run(
        kb,
        c,
        tool_turn("submit_triage", _verdict(route="text", draft={"replacements": [{"old": "a", "new": "b"}]})),
        tool_turn("submit_triage", _verdict(route="verify", suggested_location={"directory": "program/apis/crm", "filename": "crm-Order.md"}), id="t2"),
    )
    assert "没有目标文档" in provider.seen[1]["messages"][-1].content
    assert result["suggested_location"] == {"directory": "program/apis/crm", "filename": "crm-Order.md"}
    assert result["located"] is None and result["base_version"] is None


def test_an_excerpt_that_is_not_in_the_document_lowers_the_confidence(kb):
    result, _ = _run(
        kb,
        _submit(kb),
        tool_turn(
            "submit_triage",
            _verdict(confidence="high", located={"basename": "crm-Customer", "excerpt": "文档里没有这句"}),
        ),
    )
    assert result["confidence"] == "low"
    assert any("逐字找不到" in w for w in result["warnings"])
    assert result["located"]["excerpt"] == "", "不是逐字摘自目标文档的片段不展示"


# ── 事实改动迹象 ─────────────────────────────────────────────────


def test_new_identifiers_and_numbers_are_flagged(kb):
    result, _ = _run(
        kb,
        _submit(kb),
        tool_turn(
            "submit_triage",
            _text(old="## POST /customer/list — CustomerList", new="## POST /customer/list — CustomerListV2 限 18 条"),
        ),
    )
    (warning,) = result["warnings"]
    assert "CustomerListV2" in warning and "18" in warning and "事实性改动" in warning


def test_identifiers_the_contributor_wrote_are_not_flagged():
    old = "状态枚举：NEW、PAID\n"
    new = "状态枚举：NEW、PAID、REFUNDED\n"
    assert triage.fact_change_warnings(old, new, ["少了 REFUNDED 这个值"]) == []
    (warning,) = triage.fact_change_warnings(old, new, ["少了一个值"])
    assert "REFUNDED" in warning


def test_chinese_glued_to_an_identifier_is_not_a_new_identifier():
    """re.ASCII：「OrderStatus值」里的标识符还是 OrderStatus。"""
    assert triage.fact_change_warnings("见 OrderStatus\n", "见 OrderStatus值\n", []) == []


# ── 预算：步数、墙钟、只说话 ─────────────────────────────────────


def test_too_many_steps_fail(kb):
    turns = [tool_turn("get_index", {}, id=f"t{i}") for i in range(triage.MAX_STEPS + 1)]
    with pytest.raises(triage.TriageFailed) as exc:
        _run(kb, _submit(kb), *turns)
    assert "12 步" in str(exc.value)


def test_the_wall_clock_is_enforced(kb):
    ticks = iter([0.0, 0.0, 200.0, 200.0, 200.0, 200.0])
    with pytest.raises(triage.TriageFailed) as exc:
        _run(kb, _submit(kb), tool_turn("get_index", {}), tool_turn("get_index", {}, id="t2"), clock=lambda: next(ticks))
    assert "超时" in str(exc.value)


def test_a_model_that_only_talks_is_nudged_once(kb):
    result, provider = _run(
        kb, _submit(kb), text_turn("我觉得是错字"), tool_turn("submit_triage", _verdict())
    )
    assert result["route"] == "verify"
    nudge = provider.seen[1]["messages"][-1]
    assert nudge.role == "user" and nudge.content == triage.NUDGE
    with pytest.raises(triage.TriageFailed) as exc:
        _run(kb, _submit(kb), text_turn("嗯"), text_turn("嗯嗯"))
    assert "submit_triage" in str(exc.value)


# ── 模型看到了什么 ───────────────────────────────────────────────


def test_the_agent_gets_the_read_tools_and_submit_triage_only(kb):
    _, provider = _run(kb, _submit(kb), tool_turn("submit_triage", _verdict()))
    assert set(provider.seen[0]["tools"]) == triage.READ_TOOLS | {"submit_triage"}
    assert provider.seen[0]["system"] == triage.TRIAGE_PROMPT


def test_the_brief_carries_the_contribution_and_the_full_text(kb):
    _, provider = _run(kb, _submit(kb, suggestion="写成「客户接口」"), tool_turn("submit_triage", _verdict()))
    brief = provider.seen[0]["messages"][0].content
    assert "应该带上中文名" in brief and "写成「客户接口」" in brief
    assert OLD in brief and "## service CrmSrv" in brief, "目标文档不大，全文直接给"
    assert content_version((kb.repo / API).read_bytes()) in brief


def test_a_tool_call_the_agent_makes_stays_inside_the_narrowed_view(kb):
    set_role_write_scopes(kb.conn, "product", [("program/pages", True)])
    c = _submit(kb, basename="crm-管理端界面地图", quote=None)
    result, provider = _run(
        kb,
        c,
        tool_turn("get_doc", {"basename": "crm-库表结构"}),
        tool_turn("submit_triage", _verdict(), id="t2"),
    )
    answer = json.loads(provider.seen[1]["messages"][-1].content)
    assert answer == {"found": False, "detail": "不存在，或不在你的可见范围内"}
    assert "crm-库表结构" not in result["refs"]


def test_unknown_tools_get_a_readable_refusal(kb):
    _, provider = _run(kb, _submit(kb), tool_turn("write_kb", {"message": "x", "changes": []}), tool_turn("submit_triage", _verdict(), id="t2"))
    assert json.loads(provider.seen[1]["messages"][-1].content)["ok"] is False


# ── 队列 ─────────────────────────────────────────────────────────


def test_an_empty_queue_does_nothing(kb):
    assert triage.process_one(kb.conn, kb.llm, provider=ScriptedProvider()) is None


def test_processing_one_stores_the_result(kb):
    c = _submit(kb)
    done = triage.process_one(kb.conn, kb.llm, provider=ScriptedProvider(tool_turn("submit_triage", _text())))
    assert done == c.id
    got = C.get(kb.conn, c.id)
    assert (got.triage_status, got.triage_attempts) == ("done", 1)
    assert got.triage_result["route"] == "text"
    last = C.events(kb.conn, c.id)[-1]
    assert (last["actor"], last["action"], last["detail"]) == ("canon-triage", "triage_done", {"route": "text", "confidence": "high"})
    assert got.author_seen is True, "预处理完成不是状态变化"


def test_without_a_model_queued_ones_are_skipped(kb):
    c = _submit(kb)
    assert triage.process_one(kb.conn, kb.settings) == c.id
    assert C.get(kb.conn, c.id).triage_status == "skipped"
    assert C.events(kb.conn, c.id)[-1]["action"] == "triage_skipped"


def test_switching_triage_off_skips_the_queued_ones(kb):
    """排队之后把 CANON_TRIAGE_ENABLED 关了：模型还配着（问答在用），也不再跑。"""
    c = _submit(kb)
    off = dataclasses.replace(kb.llm, triage_enabled=False)
    assert triage.process_one(kb.conn, off) == c.id
    assert C.get(kb.conn, c.id).triage_status == "skipped"
    assert C.events(kb.conn, c.id)[-1]["action"] == "triage_skipped"


def test_a_failing_model_is_retried_three_times_then_marked_failed(kb):
    c = _submit(kb)
    broken = ScriptedProvider(explode="网关 502")
    triage.process_one(kb.conn, kb.llm, provider=broken)
    first = C.get(kb.conn, c.id)
    assert (first.triage_status, first.triage_attempts) == ("queued", 1)
    assert first.triage_result["error"] == "网关 502"
    triage.process_one(kb.conn, kb.llm, provider=broken)
    triage.process_one(kb.conn, kb.llm, provider=broken)
    last = C.get(kb.conn, c.id)
    assert (last.triage_status, last.triage_attempts) == ("failed", 3)
    assert C.events(kb.conn, c.id)[-1]["action"] == "triage_failed"
    assert triage.process_one(kb.conn, kb.llm, provider=broken) is None, "失败的不再排队"


def test_a_rejected_key_is_stored_on_the_contribution_as_the_fixed_sentence(kb):
    """上游 401 回显了密钥片段：存进投稿的预处理结果里的只能是适配器那句固定的话。"""
    pytest.importorskip("openai", reason="需要 uv sync --extra llm")
    from types import SimpleNamespace as NS

    from canon.agent.llm.openai_compat import OpenAICompatProvider

    class Upstream(Exception):
        status_code = 401

    def create(**kw):
        raise Upstream("Incorrect API key provided: sk-AD****0001")

    rejecting_provider = OpenAICompatProvider(LLM)
    rejecting_provider._client = NS(chat=NS(completions=NS(create=create)))
    c = _submit(kb)
    triage.process_one(kb.conn, kb.llm, provider=rejecting_provider)
    stored = kb.conn.execute("SELECT triage_result FROM contribution WHERE id = ?", (c.id,)).fetchone()[0]
    assert "模型服务拒绝了密钥（HTTP 401）" in stored and "0001" not in stored and "sk-AD" not in stored


def test_withdrawn_ones_are_not_picked(kb):
    c = _submit(kb)
    C.withdraw(kb.conn, viewer_from_db(kb.conn, "zhangsan"), c.id)
    assert triage.process_one(kb.conn, kb.llm, provider=ScriptedProvider()) is None


def test_one_at_a_time_in_submission_order(kb):
    a = _submit(kb)
    b = _submit(kb)
    assert triage.process_one(kb.conn, kb.llm, provider=ScriptedProvider(tool_turn("submit_triage", _verdict()))) == a.id
    assert C.get(kb.conn, b.id).triage_status == "queued"


def test_restart_recovery(kb):
    a = _submit(kb)
    b = _submit(kb)
    kb.conn.execute("UPDATE contribution SET triage_status = 'running', triage_attempts = 1 WHERE id = ?", (a.id,))
    kb.conn.execute("UPDATE contribution SET triage_status = 'running', triage_attempts = 3 WHERE id = ?", (b.id,))
    assert triage.recover(kb.conn) == 2
    assert C.get(kb.conn, a.id).triage_status == "queued"
    stuck = C.get(kb.conn, b.id)
    assert stuck.triage_status == "failed" and "重启" in stuck.triage_result["error"]
    assert C.events(kb.conn, b.id)[-1]["action"] == "triage_failed"
