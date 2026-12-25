"""站内 agent 的循环。

一律用假 provider——喂一串写死的 `Delta`，不打真网络。循环本来就产出事件、
不碰 HTTP，所以这里测的就是它全部的行为。
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from canon.agent import chat
from canon.agent.llm.base import (
    ProviderError,
    Stop,
    TextDelta,
    ToolCallArgsDelta,
    ToolCallStart,
)
from canon.core.config import LlmSettings, Settings
from canon.identity.access import viewer_for
from canon.indexing.indexer import Indexer

LLM = LlmSettings(provider="openai", base_url=None, api_key="sk-x", model="m", max_steps=25)


class FakeProvider:
    """按剧本一轮一轮地回。第 N 次 stream 吐第 N 幕。"""

    def __init__(self, *turns, explode_on=None, explode_msg="网关 502"):
        self.turns = list(turns)
        self.explode_on = explode_on
        self.explode_msg = explode_msg
        self.calls = 0
        self.seen: list[dict] = []

    def stream(self, *, system, messages, tools):
        self.seen.append({"system": system, "messages": list(messages), "tools": list(tools)})
        turn = self.calls
        self.calls += 1
        if self.explode_on is not None and (
            turn == self.explode_on
            if isinstance(self.explode_on, int)
            else turn in self.explode_on
        ):
            raise ProviderError(self.explode_msg)
        script = self.turns[turn] if turn < len(self.turns) else [Stop("end_turn")]
        yield from script


def _call(name, args, *, id="c1"):
    return [
        ToolCallStart(id=id, name=name),
        ToolCallArgsDelta(id=id, fragment=json.dumps(args, ensure_ascii=False)),
        Stop("tool_use"),
    ]


@pytest.fixture
def ctx(tmp_path, mini_kb):
    conn = __import__("canon.core.db", fromlist=["x"]).connect(tmp_path / "chat.db")
    __import__("canon.core.db", fromlist=["x"]).init_schema(conn)
    Indexer(conn).full_rebuild(mini_kb, commit_sha="deadbeef")
    settings = Settings(
        kb_root=mini_kb, db_path=tmp_path / "chat.db", llm=LLM
    )
    viewer = viewer_for("henry", ("admin",))
    yield conn, viewer, settings
    conn.close()


def run(ctx, provider, history, **kw):
    conn, viewer, settings = ctx
    return list(chat.run(conn, viewer, settings, history=history, provider=provider, **kw))


def kinds(events, cls):
    return [e for e in events if isinstance(e, cls)]


# ── 基本循环 ────────────────────────────────────────────────


def test_a_plain_answer_streams_text_then_stops(ctx):
    p = FakeProvider([TextDelta("这个库"), TextDelta("有 9 篇"), Stop("end_turn")])
    events = run(ctx, p, [{"role": "user", "content": "库里有什么"}])
    assert [e.delta for e in kinds(events, chat.TextEvent)] == ["这个库", "有 9 篇"]
    assert events[-1] == chat.DoneEvent("end_turn", 0)


def test_a_tool_call_runs_and_feeds_the_result_back(ctx):
    p = FakeProvider(
        _call("get_index", {}),
        [TextDelta("库里 9 篇"), Stop("end_turn")],
    )
    events = run(ctx, p, [{"role": "user", "content": "多少篇"}])
    states = [(e.name, e.state) for e in kinds(events, chat.ToolEvent)]
    assert states == [("get_index", "start"), ("get_index", "ok")]
    assert events[-1] == chat.DoneEvent("end_turn", 1)

    # 第二轮里模型确实看到了工具结果
    second = p.seen[1]["messages"]
    assert second[-1].role == "tool"
    assert '"docs"' in second[-1].content


def test_a_chat_tool_call_carries_the_chat_surface_context(ctx, monkeypatch):
    """站内 agent 跑工具也要走 ``tools.call`` 的第二道面校验（复审 round 1 minor 1）：
    ``_invoke`` 必须带 ``ToolContext(surface=toolspec.CHAT)``，不能像以前那样不传 ctx。
    """
    from canon.agent import tools as tools_mod
    from canon.agent import toolspec

    conn, viewer, settings = ctx
    captured: dict[str, object] = {}
    original = tools_mod.call

    def spy(conn_, viewer_, name_, settings_=None, ctx_=None, **kwargs):
        captured["ctx"] = ctx_
        return original(conn_, viewer_, name_, settings_, ctx_, **kwargs)

    monkeypatch.setattr(tools_mod, "call", spy)
    chat._invoke(conn, viewer, settings, "get_index", {})
    assert captured["ctx"] == toolspec.ToolContext(surface=toolspec.CHAT)


def test_tool_args_are_parsed_only_after_all_fragments_arrive(ctx):
    p = FakeProvider(
        [
            ToolCallStart(id="c1", name="get_doc"),
            ToolCallArgsDelta(id="c1", fragment='{"basen'),
            ToolCallArgsDelta(id="c1", fragment='ame": "crm-库表结构"}'),
            Stop("tool_use"),
        ],
        [TextDelta("好"), Stop("end_turn")],
    )
    events = run(ctx, p, [{"role": "user", "content": "看看"}])
    start = kinds(events, chat.ToolEvent)[0]
    assert start.args == {"basename": "crm-库表结构"}


def test_a_tool_that_refuses_becomes_a_readable_error_not_an_exception(ctx):
    """：模型要能自己改对，所以拒绝是结果不是异常。"""
    p = FakeProvider(
        _call("get_doc", {"basename": "crm-库表结构", "nonsense": 1}),
        [TextDelta("换个参数"), Stop("end_turn")],
    )
    events = run(ctx, p, [{"role": "user", "content": "看看"}])
    err = [e for e in kinds(events, chat.ToolEvent) if e.state == "error"]
    assert len(err) == 1
    assert "参数不对" in err[0].detail
    assert events[-1].stop == "end_turn"


def test_a_model_still_asking_for_a_removed_private_tool_is_told_it_is_gone(ctx):
    """私有区移除后，模型（或它记住的旧会话）还可能点名 write_private_file。
    它拿到的是一条可读的「没有这个工具」，循环照常走完，不抛异常。"""
    p = FakeProvider(
        _call("write_private_file", {"filename": "笔记.md", "content": "x"}),
        [TextDelta("那我直接回答"), Stop("end_turn")],
    )
    events = run(ctx, p, [{"role": "user", "content": "记一下"}])
    err = [e for e in kinds(events, chat.ToolEvent) if e.state == "error"]
    assert len(err) == 1
    assert "没有名为 write_private_file 的工具" in err[0].detail
    assert events[-1] == chat.DoneEvent("end_turn", 1)


def test_an_invisible_doc_reads_as_not_found_not_as_forbidden(ctx):
    conn, _, settings = ctx
    p = FakeProvider(
        _call("get_doc", {"basename": "不存在的文档"}),
        [TextDelta("检索不到"), Stop("end_turn")],
    )
    list(
        chat.run(
            conn,
            viewer_for("petra", ("product",)),
            settings,
            history=[{"role": "user", "content": "看看"}],
            provider=p,
        )
    )
    tool_result = p.seen[1]["messages"][-1].content
    assert json.loads(tool_result)["found"] is False


def test_the_step_cap_stops_the_loop_and_says_so(ctx):
    conn, viewer, settings = ctx
    capped = Settings(
        kb_root=settings.kb_root,
        db_path=settings.db_path,
        llm=LlmSettings(provider="openai", base_url=None, api_key="k", model="m", max_steps=2),
    )
    p = FakeProvider(*[_call("get_index", {}, id=f"c{i}") for i in range(6)])
    events = list(
        chat.run(conn, viewer, capped, history=[{"role": "user", "content": "转圈"}], provider=p)
    )
    assert events[-1] == chat.DoneEvent("max_steps", 2)
    assert len(kinds(events, chat.ToolEvent)) == 4  # 2 步 × (start + ok)


def test_provider_failure_degrades_to_the_search_results_it_already_had(ctx):
    """不白屏。"""
    p = FakeProvider(
        _call("search_kb", {"query": "crm"}),
        explode_on=1,
    )
    events = run(ctx, p, [{"role": "user", "content": "查 crm"}])
    fallback = kinds(events, chat.FallbackEvent)
    assert len(fallback) == 1
    assert "502" in fallback[0].reason
    assert fallback[0].results, "降级时该把已经检索到的结果给出来"
    assert events[-1] == chat.DoneEvent("error", 1)


def test_a_rejected_key_reaches_the_asker_as_the_fixed_sentence(ctx):
    """上游 401 回显了密钥片段：问答者看到的只能是适配器那句固定的话。"""
    pytest.importorskip("openai", reason="需要 uv sync --extra llm")
    from types import SimpleNamespace as NS

    from canon.agent.llm.openai_compat import OpenAICompatProvider

    class Upstream(Exception):
        status_code = 401

    def create(**kw):
        raise Upstream("Incorrect API key provided: sk-AD****0001")

    provider = OpenAICompatProvider(LLM)
    provider._client = NS(chat=NS(completions=NS(create=create)))
    events = run(ctx, provider, [{"role": "user", "content": "查 crm"}])
    (fallback,) = kinds(events, chat.FallbackEvent)
    assert fallback.reason == "模型请求失败：模型服务拒绝了密钥（HTTP 401）" and "0001" not in fallback.reason


def test_the_doc_context_reaches_the_system_prompt_without_the_body(ctx):
    p = FakeProvider([TextDelta("好"), Stop("end_turn")])
    run(ctx, p, [{"role": "user", "content": "这个怎么用"}], doc_context="crm-库表结构")
    system = p.seen[0]["system"]
    assert "crm-库表结构" in system
    assert "order_main" not in system, "只给篇名，不预先灌正文"


def test_only_the_eight_chat_tools_are_offered_to_the_model(ctx):
    p = FakeProvider([TextDelta("好"), Stop("end_turn")])
    run(ctx, p, [{"role": "user", "content": "在吗"}])
    offered = {t.name for t in p.seen[0]["tools"]}
    assert "propose_edit" not in offered
    assert len(offered) == 8


# ── 引用白名单 ────────────────────────────────────────
def test_a_citation_that_matches_this_turn_gets_a_card(ctx):
    p = FakeProvider(
        _call("get_doc", {"basename": "crm-库表结构"}),
        [TextDelta("订单表见 [[crm-库表结构]]。"), Stop("end_turn")],
    )
    events = run(ctx, p, [{"role": "user", "content": "订单表"}])
    cites = kinds(events, chat.CitationEvent)
    assert [c.basename for c in cites] == ["crm-库表结构"]
    assert cites[0].provenance["path"].endswith("crm-库表结构.md")
    assert not kinds(events, chat.UnsourcedEvent)


def test_an_invented_basename_is_flagged_not_rendered(ctx):
    """模型会编造看起来很像的 basename。让它变成刺眼的黄条，不是坏链接。"""
    p = FakeProvider([TextDelta("见 [[crm-订单中心库表]]。"), Stop("end_turn")])
    events = run(ctx, p, [{"role": "user", "content": "订单表"}])
    assert not kinds(events, chat.CitationEvent)
    assert kinds(events, chat.UnsourcedEvent)[0].markers == ("[[crm-订单中心库表]]",)


def test_citations_dedupe_and_keep_sections(ctx):
    p = FakeProvider(
        _call("get_doc", {"basename": "crm-库表结构"}),
        [TextDelta("[[crm-库表结构#表]] 又见 [[crm-库表结构#表]] 与 [[crm-库表结构]]"), Stop("end_turn")],
    )
    events = run(ctx, p, [{"role": "user", "content": "表"}])
    cites = kinds(events, chat.CitationEvent)
    assert [(c.basename, c.section) for c in cites] == [
        ("crm-库表结构", "表"),
        ("crm-库表结构", None),
    ]


# ── 留痕 ────────────────────────────────────────────────────


@pytest.mark.parametrize("explode_on, stop", [(None, "end_turn"), (0, "error")])
def test_a_finished_answer_still_ends_when_its_audit_row_cannot_be_written(ctx, monkeypatch, explode_on, stop):
    """库正忙、审计写不进去：字已经全发出去了，结束事件照样要到，不然浏览器当成断网。"""
    import sqlite3

    from canon.core import audit

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(audit, "record", locked)
    provider = FakeProvider([TextDelta("好"), Stop("end_turn")], explode_on=explode_on)
    events = run(ctx, provider, [{"role": "user", "content": "问"}])
    assert events[-1] == chat.DoneEvent(stop, 0)


def test_the_audit_records_who_read_what_but_never_the_conversation(ctx):
    conn, _, _ = ctx
    p = FakeProvider(
        _call("get_doc", {"basename": "crm-库表结构"}),
        [TextDelta("订单表在这里，密码是 hunter2"), Stop("end_turn")],
    )
    run(ctx, p, [{"role": "user", "content": "订单表的密码字段"}])
    row = conn.execute("SELECT * FROM audit WHERE action='agent_ask'").fetchone()
    detail = json.loads(row["detail"])
    assert row["actor"] == "henry"
    assert detail["steps"] == 1
    assert detail["tools"] == ["get_doc"]
    assert "crm-库表结构" in detail["docs"]
    blob = row["detail"]
    assert "hunter2" not in blob
    assert "密码字段" not in blob


# ── 上下文预算 ────────────────────────────────────
from canon.agent.llm.base import UsageDelta  # noqa: E402

OVERFLOW_MSG = "Error code: 400 - This model's maximum context length is 65536 tokens"


def _budget_settings(settings, **llm_kw):
    base = {"provider": "openai", "base_url": None, "api_key": "k", "model": "m"}
    base.update(llm_kw)
    return Settings(
        kb_root=settings.kb_root,
        db_path=settings.db_path,
        llm=LlmSettings(**base),
    )


def _hist_with_tools(n: int) -> list[dict]:
    """浏览器送来的历史：n 个 get_doc 指针条目夹在对话里。"""
    h = [{"role": "user", "content": "看几篇"}]
    for i in range(n):
        h.append({"role": "assistant", "content": ""})
        h.append(
            {
                "role": "tool",
                "tool": "get_doc",
                "tool_call_id": f"t{i}",
                "args": {"basename": "crm-库表结构"},
            }
        )
    h.append({"role": "user", "content": "再看看"})
    return h


def _fixed_spy(monkeypatch, text: str):
    """把 _invoke 换成固定体积的结果——预算行为才可精确断言。"""
    ran: list[str] = []
    real = chat._invoke

    def spy(conn, viewer, settings, name, args, ctx=None):
        ran.append(name)
        return text, None

    monkeypatch.setattr(chat, "_invoke", spy)
    return ran, real


BIG = "很长的结果" * 1000  # CJK，一字一 token：≈ 5000


def test_history_beyond_the_budget_is_stubbed_not_replayed(ctx, monkeypatch):
    """预算外的历史工具不重跑、直接产桩——同时省 CPU 与上下文。"""
    conn, viewer, settings = ctx
    ran, _ = _fixed_spy(monkeypatch, BIG)
    budget = _budget_settings(settings, context_tokens=50_000, keep_recent_tokens=5000)
    p = FakeProvider([TextDelta("好"), Stop("end_turn")])
    events = list(
        chat.run(conn, viewer, budget, history=_hist_with_tools(3), provider=p)
    )
    # 预算 5000：最新一条重放后预算用满，更老的两条直接产桩、不执行
    assert len(ran) == 1
    compacts = kinds(events, chat.CompactEvent)
    assert compacts and compacts[0].stubbed == 2
    wire = p.seen[0]["messages"]
    tools = [m for m in wire if m.role == "tool"]
    assert json.loads(tools[0].content)["compressed"] is True
    assert tools[0].name == "get_doc"  # 桩还带着指针
    assert tools[2].content == BIG


def test_budget_off_replays_the_whole_history(ctx, monkeypatch):
    """窗口没配（默认）：行为与今天逐字节一致——全部重放，没有压缩事件。"""
    conn, viewer, settings = ctx
    ran, _ = _fixed_spy(monkeypatch, BIG)
    p = FakeProvider([TextDelta("好"), Stop("end_turn")])
    events = list(
        chat.run(conn, viewer, settings, history=_hist_with_tools(3), provider=p)
    )
    assert len(ran) == 3
    assert not kinds(events, chat.CompactEvent)
    wire = p.seen[0]["messages"]
    assert all(m.content == BIG for m in wire if m.role == "tool")


def test_in_loop_growth_is_compacted_before_the_next_request(ctx, monkeypatch):
    conn, viewer, settings = ctx
    _fixed_spy(monkeypatch, BIG)
    budget = _budget_settings(settings, context_tokens=10_000, keep_recent_tokens=200)
    p = FakeProvider(
        _call("get_doc", {"basename": "crm-库表结构"}),
        [TextDelta("拿到了"), Stop("end_turn")],
    )
    events = list(
        chat.run(conn, viewer, budget, history=[{"role": "user", "content": "看"}], provider=p)
    )
    compacts = kinds(events, chat.CompactEvent)
    assert compacts and compacts[0].stubbed >= 1
    wire = p.seen[1]["messages"]
    assert json.loads(wire[-1].content)["compressed"] is True


def test_a_length_stop_with_no_output_is_no_longer_silent(ctx):
    """撞窗的真实表现常常是「length 且无输出」——它得变成显式降级,不是空答案。"""
    conn, viewer, settings = ctx
    p = FakeProvider([Stop("length")])
    events = run(ctx, p, [{"role": "user", "content": "问"}])
    assert not kinds(events, chat.TextEvent)
    fallback = kinds(events, chat.FallbackEvent)
    assert fallback and "上下文" in fallback[0].reason
    assert "系统设置 → 问答模型 → 高级" in fallback[0].reason and "CANON_" not in fallback[0].reason
    assert events[-1] == chat.DoneEvent("error", 0)


def test_no_model_configured_points_at_the_system_settings_page(ctx):
    conn, viewer, settings = ctx
    with pytest.raises(ProviderError) as exc:
        list(chat.run(conn, viewer, dataclasses.replace(settings, llm=None), history=[{"role": "user", "content": "问"}]))
    assert "请管理员在「系统设置」里填 API key 与模型名" in str(exc.value)


def test_an_overflow_error_compacts_once_and_recovers(ctx, monkeypatch):
    conn, viewer, settings = ctx
    _fixed_spy(monkeypatch, BIG)
    budget = _budget_settings(settings, context_tokens=100_000, keep_recent_tokens=20_000)
    p = FakeProvider(
        [TextDelta("好"), Stop("end_turn")],
        explode_on=0,
        explode_msg=OVERFLOW_MSG,
    )
    events = list(
        chat.run(conn, viewer, budget, history=_hist_with_tools(3), provider=p)
    )
    assert p.calls == 2, "压一次、重试一次"
    assert not kinds(events, chat.FallbackEvent)
    assert kinds(events, chat.CompactEvent)
    assert events[-1] == chat.DoneEvent("end_turn", 0)
    # 重试时上下文确实变小了
    assert len(p.seen[1]["messages"]) == len(p.seen[0]["messages"])


def test_a_second_overflow_gives_up_instead_of_burning_steps(ctx, monkeypatch):
    conn, viewer, settings = ctx
    _fixed_spy(monkeypatch, BIG)
    budget = _budget_settings(settings, context_tokens=100_000, keep_recent_tokens=20_000)
    p = FakeProvider(
        [TextDelta("好"), Stop("end_turn")],
        explode_on={0, 1},  # 恢复的重试也炸
        explode_msg=OVERFLOW_MSG,
    )
    events = list(
        chat.run(conn, viewer, budget, history=_hist_with_tools(3), provider=p)
    )
    assert p.calls == 2, "一轮只许压一次再重试"
    assert kinds(events, chat.FallbackEvent)
    assert events[-1] == chat.DoneEvent("error", 0)


def test_throttling_is_not_treated_as_overflow(ctx, monkeypatch):
    conn, viewer, settings = ctx
    _fixed_spy(monkeypatch, BIG)
    budget = _budget_settings(settings, context_tokens=100_000, keep_recent_tokens=20_000)
    p = FakeProvider(
        [TextDelta("好"), Stop("end_turn")],
        explode_on=0,
        explode_msg="ThrottlingException: Too many tokens, please wait before trying again",
    )
    events = list(
        chat.run(conn, viewer, budget, history=_hist_with_tools(3), provider=p)
    )
    assert p.calls == 1, "限流不是溢出:不压历史,直接走既有降级"
    assert kinds(events, chat.FallbackEvent)


def test_usage_deltas_flow_through_without_disturbing_the_loop(ctx):
    p = FakeProvider([TextDelta("好"), UsageDelta(120, 8), Stop("end_turn")])
    events = run(ctx, p, [{"role": "user", "content": "问"}])
    assert [e.delta for e in kinds(events, chat.TextEvent)] == ["好"]
    assert events[-1] == chat.DoneEvent("end_turn", 0)


def test_compaction_never_breaks_the_citation_whitelist(ctx):
    """压缩只换 messages 里的正文;harvest 只增不减（核心边界）。"""
    conn, viewer, settings = ctx
    real = chat._invoke

    def spy(c, v, s, name, args, ctx=None):
        body, result = real(c, v, s, name, args, ctx)
        if name == "get_doc" and result is not None:
            # 把正文撑大,逼预算动手;result 原样给 harvest
            return "很长的结果" * 3000 + body, result
        return body, result

    chat._invoke = spy
    try:
        budget = _budget_settings(settings, context_tokens=20_000, keep_recent_tokens=100)
        p = FakeProvider(
            _call("get_doc", {"basename": "crm-库表结构"}),
            [TextDelta("见 [[crm-库表结构]]"), Stop("end_turn")],
        )
        events = list(
            chat.run(
                conn, viewer, budget, history=[{"role": "user", "content": "看"}], provider=p
            )
        )
    finally:
        chat._invoke = real
    cites = kinds(events, chat.CitationEvent)
    assert [c.basename for c in cites] == ["crm-库表结构"], "压缩后引用仍要合法"
    assert not kinds(events, chat.UnsourcedEvent)
    assert kinds(events, chat.CompactEvent), "这个剧本必须真的压了,否则断言空转"
