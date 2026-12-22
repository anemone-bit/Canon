"""预处理 agent 的硬墙、草稿模型与 submit_triage 工具面。

收窄的口径：可见范围 = 提交人的可见范围 ∩（该目录全部非 admin 写权限者可见范围的交集）。
- zhangsan（qa）：提交人，看得见 . / business_documentation / program / requirements / investigation_reports / llm；
- lisi、wangwu（dev）：program 与 business_documentation 的写权限者；
- petra（product）：只看得见 . / business_documentation / requirements / program/pages；
- boss（admin）。
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from conftest import ScriptedProvider, commit_file, tool_turn
from larkbot_helpers import base, ensure_role, make_bot
from canon.agent import tools, toolspec
from canon.core.config import LlmSettings
from canon.agent.toolspec import ToolContext
from canon.core.version import content_version
from canon.identity.access import set_role_write_scopes, viewer_from_db
from canon.identity.users import create_user, set_status
from canon.larkbot import store
from canon.query.docs import get_doc, visible_dirs
from canon.writeback import contributions as C
from canon.writeback import drafts, triage

API = "program/apis/crm/crm-Customer.md"
LLM = LlmSettings(provider="openai", base_url=None, api_key="sk-test", model="fake-model")


@pytest.fixture
def kb(wb):
    for name, roles in (
        ("zhangsan", ["qa"]),
        ("lisi", ["dev"]),
        ("wangwu", ["dev"]),
        ("petra", ["product"]),
        ("boss", ["admin"]),
    ):
        create_user(wb.conn, name, "pw-123456", roles=roles)
    set_role_write_scopes(wb.conn, "dev", [("program", True), ("business_documentation", True)])
    return wb


def V(kb, name, *, write=True):
    return viewer_from_db(kb.conn, name, write_allowed=write)


def _submit(kb, basename, who="zhangsan", **kw):
    args = {"type": "error", "description": "这里写错了", "basename": basename}
    args.update(kw)
    return C.submit(kb.conn, kb.settings, V(kb, who), **args)


def _store(kb, c, result, status="done"):
    kb.conn.execute(
        "UPDATE contribution SET triage_status = ?, triage_result = ? WHERE id = ?",
        (status, json.dumps(result, ensure_ascii=False), c.id),
    )
    return C.get(kb.conn, c.id)


# ── 收窄的 Viewer ────────────────────────────────────────────────


def test_a_directory_only_admins_can_write_keeps_the_submitters_view(kb):
    """requirements/PRD 没有非 admin 写权限者：交集项不收窄，就是提交人自己的可见范围。"""
    c = _submit(kb, "REQ-1-示例-PRD")
    v = triage.triage_viewer(kb.conn, c)
    assert v.dir_allowlist == visible_dirs(kb.conn, V(kb, "zhangsan"))
    assert v.can_see_dir("program/databases") is True


def test_the_view_is_narrowed_to_every_non_admin_writer_of_the_directory(kb):
    set_role_write_scopes(kb.conn, "product", [("program/pages", True)])
    c = _submit(kb, "crm-管理端界面地图")
    v = triage.triage_viewer(kb.conn, c)
    assert v.dir_allowlist == frozenset(
        {".", "business_documentation/platform/crm", "requirements/PRD", "program/pages"}
    ), "qa ∩ dev ∩ product"
    assert v.user_id == triage.TRIAGE_AGENT
    assert v.write_allowed is False and v.can_write_dir("program/pages") is False, "预处理 agent 恒只读"
    assert get_doc(kb.conn, viewer=v, basename="crm-管理端界面地图") is not None
    assert get_doc(kb.conn, viewer=v, basename="crm-库表结构") is None
    assert get_doc(kb.conn, viewer=v, basename="crm-Customer") is None


def test_the_read_tools_on_the_triage_surface_honour_the_narrowing(kb):
    set_role_write_scopes(kb.conn, "product", [("program/pages", True)])
    v = triage.triage_viewer(kb.conn, _submit(kb, "crm-管理端界面地图"))
    ctx = ToolContext(surface=toolspec.TRIAGE)
    hits = tools.call(kb.conn, v, "search_kb", kb.settings, ctx, query="crm")
    names = {h["basename"] for h in hits["results"]}
    assert names and not names & {"crm-库表结构", "crm-Customer"}
    assert tools.call(kb.conn, v, "get_doc", kb.settings, ctx, basename="crm-库表结构") is None


def test_a_disabled_submitter_gets_no_triage(kb):
    c = _submit(kb, "crm-Customer")
    set_status(kb.conn, "zhangsan", "disabled")
    assert triage.triage_viewer(kb.conn, c) is None


# ── 展示过滤 ─────────────────────────────────────────────────────


RESULT = {
    "route": "text",
    "summary": "界面地图里的菜单名写错了",
    "located": {"basename": "crm-管理端界面地图", "section": None, "excerpt": "CRM 管理端界面地图"},
    "reasoning": "库表里的叫法见 [[crm-库表结构#表结构]]",
    "duplicate_of": None,
    "draft": {"replacements": [{"old": "嵌入一张图", "new": "嵌入一张截图"}]},
    "suggested_location": None,
    "confidence": "high",
    "base_version": "x",
    "gate_report": [],
    "warnings": ["草稿引入了原文与贡献里都没有的标识符 / 数字：X——这通常意味着事实性改动"],
    "refs": ["crm-管理端界面地图", "crm-库表结构"],
    "model": "fake-model",
    "steps": 3,
    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    "error": None,
}


def test_reasoning_is_hidden_when_it_cites_a_document_the_reviewer_cannot_see(kb):
    """角色在预处理之后被收窄、或者理由里引了审核人看不见的文档：只留分诊结论与草稿。"""
    c = _store(kb, _submit(kb, "crm-管理端界面地图"), RESULT)
    for_petra = triage.triage_view_for(kb.conn, V(kb, "petra"), c)
    assert for_petra["reasoning"] is None and for_petra["reasoning_hidden"] is True
    assert (for_petra["route"], for_petra["summary"], for_petra["confidence"]) == (
        "text",
        "界面地图里的菜单名写错了",
        "high",
    ), "分诊结论照给"
    for_lisi = triage.triage_view_for(kb.conn, V(kb, "lisi"), c)
    assert for_lisi["reasoning"] == RESULT["reasoning"] and for_lisi["reasoning_hidden"] is False


def test_the_view_has_exactly_the_contract_fields(kb):
    c = _store(kb, _submit(kb, "crm-管理端界面地图"), RESULT)
    view = triage.triage_view_for(kb.conn, V(kb, "lisi"), c, gate_report=[{"path": "p", "results": []}])
    assert set(view) == {
        "status", "route", "summary", "located", "reasoning", "reasoning_hidden", "duplicate_of",
        "suggested_location", "confidence", "error", "gate_report", "warnings", "model",
    }
    assert view["gate_report"] == [{"path": "p", "results": []}], "闸门结论由调用方按查看人现跑后给"
    assert view["warnings"] == RESULT["warnings"]


def test_a_failed_or_untouched_triage(kb):
    c = _submit(kb, "crm-Customer")
    kb.conn.execute("UPDATE contribution SET triage_status = 'none' WHERE id = ?", (c.id,))
    assert triage.triage_view_for(kb.conn, V(kb, "lisi"), C.get(kb.conn, c.id)) is None
    failed = _store(kb, c, {"error": "预处理超时（120 秒）", "model": "fake-model", "attempts": 3}, status="failed")
    view = triage.triage_view_for(kb.conn, V(kb, "lisi"), failed)
    assert (view["status"], view["route"], view["error"]) == ("failed", None, "预处理超时（120 秒）")


# ── 草稿 ─────────────────────────────────────────────────────────


def _drafted(kb, pairs, *, base=None, route="text"):
    c = _submit(kb, "crm-Customer")
    version = base or content_version((kb.repo / API).read_bytes())
    return _store(
        kb,
        c,
        {**RESULT, "route": route, "draft": {"replacements": [{"old": o, "new": n} for o, n in pairs]},
         "base_version": version},
    )


def test_only_a_finished_text_triage_with_replacements_is_a_draft(kb):
    c = _drafted(kb, [("# crm · CustomerController", "# crm · 客户接口")])
    d = drafts.draft_of(c)
    assert d.replacements == (("# crm · CustomerController", "# crm · 客户接口"),)
    assert d.model == "fake-model"
    assert drafts.draft_of(_drafted(kb, [("a", "b")], route="verify")) is None
    assert drafts.draft_of(_drafted(kb, [])) is None
    assert drafts.draft_of(_submit(kb, "crm-Customer")) is None


def test_a_fresh_draft_has_content_and_a_diff(kb):
    c = _drafted(kb, [("# crm · CustomerController", "# crm · 客户接口")])
    st = drafts.state(kb.settings, c, API)
    assert st.stale is False
    assert "# crm · 客户接口" in st.content and "\r" not in st.content, "草稿全文是 LF"
    assert "-# crm · CustomerController\n" in st.diff and "+# crm · 客户接口\n" in st.diff
    assert st.diff.startswith(f"--- a/{API}\n+++ b/{API}\n")
    assert st.base_version == drafts.draft_of(c).base_version


def test_a_draft_goes_stale_when_the_document_changes(kb):
    c = _drafted(kb, [("# crm · CustomerController", "# crm · 客户接口")])
    text = (kb.repo / API).read_text(encoding="utf-8")
    commit_file(kb.repo, API, text.replace("## service CrmSrv", "## service CrmSrv（改过）"), push=True)
    st = drafts.state(kb.settings, c, API)
    assert st.stale is True and st.content is None, "过期的草稿不许拿去采纳"
    assert st.diff is not None, "替换还套得上就照样给人看"
    gone = drafts.state(kb.settings, c, None)
    assert gone.stale is True and gone.diff is None, "目标文档没了"


def test_no_draft_means_nothing_to_show(kb):
    assert drafts.state(kb.settings, _submit(kb, "crm-Customer"), API) == drafts.NO_DRAFT


def test_the_text_helpers(kb):
    assert drafts.as_text("\ufeff# 标题\r\n正文\r\n".encode("utf-8")) == "# 标题\n正文\n"
    assert drafts.as_text(b"\xff\xfe") is None
    assert drafts.frontmatter_block("---\na: 1\n---\n正文\n") == "---\na: 1\n---\n"
    assert drafts.frontmatter_block("# 没有 frontmatter\n") == ""
    assert drafts.apply("甲乙", (("甲", "丙"),)) == ("丙乙", None)
    assert drafts.apply("甲乙", (("丁", "丙"),))[0] is None
    assert drafts.unified("a", "b", "x.md").endswith("-a\n+b\n"), "末尾没换行也不能把两行粘在一起"


# ── submit_triage 只开在 triage 面 ───────────────────────────────


def test_submit_triage_lives_only_on_the_triage_surface(kb):
    assert toolspec.SURFACES["submit_triage"] == (toolspec.TRIAGE,)
    for surface in (toolspec.MCP, toolspec.CHAT, toolspec.REST):
        assert "submit_triage" not in toolspec.names(surface)
    assert set(toolspec.names(toolspec.TRIAGE)) == triage.READ_TOOLS | {"submit_triage"}
    assert len(triage.READ_TOOLS) == 8


def test_calling_submit_triage_anywhere_else_is_refused(kb):
    viewer = V(kb, "boss")
    out = tools.submit_triage(kb.conn, viewer, route="text", summary="x")
    assert out["ok"] is False and "预处理" in out["reason"]
    with pytest.raises(KeyError):
        tools.call(kb.conn, viewer, "submit_triage", kb.settings, ToolContext(surface=toolspec.MCP), route="x", summary="y")
    inside = tools.call(
        kb.conn, viewer, "submit_triage", kb.settings, ToolContext(surface=toolspec.TRIAGE), route="x", summary="y"
    )
    assert inside["ok"] is True, "triage 面上它什么都不落，结论由预处理循环接住"


# ── 机器人署名的贡献：按机器人的角色预处理 ────────────────────────


def _bot_report(kb, tmp_path):
    """角色只放行 program 的机器人，针对 crm-库表结构（program/databases）提了一条贡献。"""
    ensure_role(kb.conn, "support", ["program"])
    bot = make_bot(kb.conn, base(tmp_path))
    live = dataclasses.replace(kb.settings, llm=LLM, triage_enabled=True)
    c = C.submit(
        kb.conn, live, store.viewer_for(kb.conn, bot), type="error", description="字段少了一个", basename="crm-库表结构",
        bot_id=bot.id, reporter_id="ou_a", reporter_name="张三",
    )
    return bot, live, c


def test_a_bots_report_is_triaged_inside_the_bots_scope(kb, tmp_path):
    bot, live, c = _bot_report(kb, tmp_path)
    view = triage.triage_viewer(kb.conn, c)
    assert view is not None and view.user_id == triage.TRIAGE_AGENT and view.write_allowed is False
    assert view.can_see_dir("program/databases") and not view.can_see_dir("business_documentation/platform/crm")
    verdict = {"route": "verify", "summary": "要对一下源码", "confidence": "medium", "reasoning": "要看库表定义"}
    assert triage.process_one(kb.conn, live, provider=ScriptedProvider(tool_turn("submit_triage", verdict))) == c.id
    got = C.get(kb.conn, c.id)
    assert (got.triage_status, got.triage_attempts) == ("done", 1)


def test_a_bots_view_is_the_bots_even_when_no_user_has_its_name(kb, tmp_path):
    """作者是 ``bot:客服助手``，不是 user 表里的账号：走机器人的角色，不是 ``viewer_from_db(c.author)``。"""
    bot, live, c = _bot_report(kb, tmp_path)
    assert viewer_from_db(kb.conn, c.author) is None
    ensure_role(kb.conn, "support", ["program/databases"])
    narrowed = triage.triage_viewer(kb.conn, C.get(kb.conn, c.id))
    assert narrowed.can_see_dir("program/databases") and not narrowed.can_see_dir("program/pages"), "机器人的角色调小了，预处理跟着调小"


def test_a_deleted_bots_report_is_skipped_not_failed(kb, tmp_path):
    bot, live, c = _bot_report(kb, tmp_path)
    store.delete_bot(kb.conn, bot.id)
    assert triage.triage_viewer(kb.conn, C.get(kb.conn, c.id)) is None
    provider = ScriptedProvider()
    assert triage.process_one(kb.conn, live, provider=provider) == c.id
    got = C.get(kb.conn, c.id)
    assert (got.triage_status, got.triage_attempts) == ("skipped", 0)
    last = C.events(kb.conn, c.id)[-1]
    assert (last["actor"], last["action"], last["detail"]) == (C.SYSTEM, "triage_skipped", {"reason": "bot_gone"})
    assert provider.calls == 0, "不调模型"
    assert triage.process_one(kb.conn, live, provider=provider) is None


def test_a_bot_whose_roles_are_all_gone_is_skipped_too(kb, tmp_path):
    bot, live, c = _bot_report(kb, tmp_path)
    kb.conn.execute("DELETE FROM role WHERE name = 'support'")
    provider = ScriptedProvider()
    assert triage.process_one(kb.conn, live, provider=provider) == c.id
    assert (C.get(kb.conn, c.id).triage_status, C.get(kb.conn, c.id).triage_attempts, provider.calls) == ("skipped", 0, 0)
    assert C.events(kb.conn, c.id)[-1]["detail"] == {"reason": "bot_gone"}
