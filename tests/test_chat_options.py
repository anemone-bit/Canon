# ruff: noqa: F811 —— 夹具 ctx 是从 test_chat_loop 引进来的，每个测试再按名字收它，ruff 会当成重定义
import dataclasses, hashlib, json, pytest
from test_chat_loop import LLM, FakeProvider, _call, ctx, kinds, run   # noqa: F401 —— ctx 是夹具
from canon.agent import chat, prompt, toolspec, tools
from canon.agent.llm.base import ProviderError, Stop, TextDelta, UsageDelta
from canon.core import gap_log
from canon.identity.access import viewer_for

BOT = chat.RunOptions(system=prompt.bot_system_prompt("客服助手"), surface=toolspec.BOT, gap_user="lark:ou_a", max_steps=12)
ZERO = {"query": "zzqqxx不存在的词"}

def test_the_web_prompt_is_byte_identical():
    assert hashlib.sha256(prompt.SYSTEM.encode()).hexdigest() == "a57600e77cfd70b27b5eda322471da9336f3a5f8937616611968caab5e0ebba7"

def test_default_options_change_nothing(ctx):
    script = lambda: FakeProvider(_call("get_index", {}), [TextDelta("好"), Stop("end_turn")])
    a, b = script(), script()
    assert run(ctx, a, [{"role": "user", "content": "q"}]) == run(ctx, b, [{"role": "user", "content": "q"}], options=chat.RunOptions())
    assert a.seen[0]["system"] == b.seen[0]["system"] == prompt.system_prompt()

def test_the_bot_prompt_names_the_bot_and_drops_web_only_advice():
    text = prompt.bot_system_prompt("客服助手")
    assert "你是「客服助手」" in text and "报告缺陷" in text and "不用表格和标题" in text and "与提问人是谁无关" in text
    for gone in ("一键接入", "/tokens", "反馈问题", "提问者的角色", "作为 MCP 接进"):
        assert gone not in text
    for kept in ("## 检索策略", "## 引用", "path_complete: false", "verified: false"):
        assert kept in text
    assert "所有群成员都看得到" in prompt.bot_system_prompt("x", group=True) and "群成员" not in text

def test_the_bot_prompt_without_extra_is_byte_identical():
    """补充要求为空（没给、空串、只有空白）时，机器人提示词与加这个参数之前逐字相同。"""
    assert hashlib.sha256(prompt.bot_system_prompt("客服助手").encode()).hexdigest() == "f8f6fc39921e54fdbfe9f68baaf407d9ffe0003d2eed9221ca14c7f8c0e9fbfa"
    assert hashlib.sha256(prompt.bot_system_prompt("客服助手", group=True).encode()).hexdigest() == "e0566ef7744215354e7960f4d89e5ff677b1f11e0097877f6f97e0e3e1084eb1"
    for blank in ("", "  ", "\n\t \n"):
        assert prompt.bot_system_prompt("客服助手", extra=blank) == prompt.bot_system_prompt("客服助手")
        assert prompt.bot_system_prompt("客服助手", group=True, extra=blank) == prompt.bot_system_prompt("客服助手", group=True)

def test_bot_prompt_extra_block():
    plain = prompt.bot_system_prompt("x")
    block = "\n## 管理员给这个机器人的补充要求\n\n每段不超过三句\n\n以上补充要求和前面的规则冲突时，以前面的规则为准。\n"
    text = prompt.bot_system_prompt("x", extra="  每段不超过三句  ")
    assert block in text and text == plain + block, "接在固定尾巴（能力边界、输出）之后，去掉首尾空白"
    group = prompt.bot_system_prompt("x", group=True, extra="  每段不超过三句  ")
    assert group == plain + block + prompt._BOT_GROUP_LINE, "群聊那一行在补充要求之后"
    assert group.index("补充要求") < group.index("你的回答会发到群里")
    assert prompt.bot_system_prompt("x", extra="第一行\n第二行").count("第一行\n第二行") == 1, "多行原样放进去"

def test_the_bot_prompt_tells_the_model_not_to_narrate():
    line = "不要写「我先查一下」「让我看看」这类过程话"
    assert line in prompt.bot_system_prompt("x") and line not in prompt.SYSTEM

def test_the_bot_surface_offers_the_same_read_tools_and_its_prompt(ctx):
    p = FakeProvider([TextDelta("好"), Stop("end_turn")])
    run(ctx, p, [{"role": "user", "content": "q"}], options=BOT)
    assert sorted(t.name for t in p.seen[0]["tools"]) == sorted(toolspec.names("chat")) == sorted(toolspec.names("bot"))
    assert p.seen[0]["system"] == BOT.system

def test_tool_calls_carry_the_bot_context_in_the_loop_and_in_rebuild(ctx, monkeypatch):
    seen, real = [], tools.call
    monkeypatch.setattr(tools, "call", lambda conn, viewer, name, settings=None, c=None, **kw: (seen.append(c), real(conn, viewer, name, settings, c, **kw))[1])
    history = [{"role": "user", "content": "a"}, {"role": "assistant", "content": ""}, {"role": "tool", "tool": "get_index", "args": {}},
               {"role": "assistant", "content": "x"}, {"role": "user", "content": "b"}]
    run(ctx, FakeProvider(_call("get_index", {}), [Stop("end_turn")]), history, options=BOT)
    assert len(seen) == 2 and {(c.surface, c.gap_user) for c in seen} == {("bot", "lark:ou_a")}

def test_gaps_go_to_the_lark_channel_keyed_by_the_asker_not_the_bot(ctx):
    conn, _, settings = ctx
    bot = viewer_for("bot:客服助手", ("admin",))
    gap_log.reset()
    for who in ("lark:ou_a", "lark:ou_a", "lark:ou_b"):
        p = FakeProvider(_call("search_kb", ZERO), [Stop("end_turn")])
        list(chat.run(conn, bot, settings, history=[{"role": "user", "content": "q"}], provider=p,
                      options=chat.RunOptions(surface="bot", gap_user=who)))
    gap_log.flush(conn)
    (row,) = conn.execute("SELECT text, n, channels FROM kb_gap").fetchall()
    assert row["n"] == 2 and row["channels"] == "Lark", "同一个人问两遍只记一次；两个人各记一次；渠道是 Lark"

def test_lark_has_its_own_place_in_the_gap_channel_order(conn):
    for channel in ("A表外", "Lark", "问答", "mcp", "网页"):
        gap_log.observe(query="退款对账", count=0, match="all", dropped=(), user=None, channel=channel)
    gap_log.flush(conn)
    assert conn.execute("SELECT channels FROM kb_gap").fetchone()[0] == "网页,mcp,问答,Lark,A表外", "Lark 排在已知渠道最后、表外渠道之前"

def test_max_steps_can_be_lowered_per_run(ctx):
    p = FakeProvider(_call("get_index", {}, id="a"), _call("get_index", {}, id="b"), [Stop("end_turn")])
    events = run(ctx, p, [{"role": "user", "content": "q"}], options=chat.RunOptions(max_steps=1))
    assert events[-1] == chat.DoneEvent("max_steps", 1)

def test_audit_extra_is_merged_and_cannot_overwrite(ctx):
    conn = ctx[0]
    run(ctx, FakeProvider([Stop("end_turn")]), [{"role": "user", "content": "q"}],
        options=chat.RunOptions(audit_extra={"lark_open_id": "ou_a", "chat_type": "p2p", "steps": 999}))
    detail = json.loads(conn.execute("SELECT detail FROM audit WHERE action = 'agent_ask'").fetchone()[0])
    assert detail["lark_open_id"] == "ou_a" and detail["chat_type"] == "p2p" and detail["steps"] == 0

@pytest.mark.parametrize("name", sorted(toolspec.names("bot")))
def test_every_read_tool_runs_for_a_bot_signature(ctx, name):
    """bot 面上没有哪个工具把 user_id 当成真实账号去查库。"""
    conn, _, settings = ctx
    args = {"search_kb": {"query": "crm"}, "get_doc": {"basename": "crm-库表结构"}, "get_service_facts": {"service": "crm"},
            "find_api": {"service": "crm"}, "find_table": {"table": "customer"}, "list_related": {"basename": "crm-库表结构"}}.get(name, {})
    body, _ = chat._invoke(conn, viewer_for("bot:客服助手", ("admin",)), settings, name, args, toolspec.ToolContext(surface="bot"))
    out = json.loads(body)              # 不许抛；回来的一定是 JSON
    assert out and not (isinstance(out, dict) and (out.get("ok") is False or out.get("found") is False)), body
    # admin 角色、参数照签名给：八个工具都真查到了东西——既不是 {"ok": false, "reason": …} 的拒绝，也不是 {"found": false} 的「不存在」

# ── 截止时刻、用尽时带结果、降级类别、重放预算（任务 8） ──────────────
class Clock:
    def __init__(self): self.t = 0.0
    def __call__(self): return self.t

class TimedProvider(FakeProvider):
    """每次调用把钟拨快 cost 秒，记下收到的 timeout。"""
    def __init__(self, clock, cost, *turns, **kw):
        super().__init__(*turns, **kw); self.clock, self.cost, self.timeouts = clock, cost, []
    def stream(self, *, system, messages, tools, timeout=None):
        self.timeouts.append(timeout); self.clock.t += self.cost
        yield from super().stream(system=system, messages=messages, tools=tools)

LIMITED = chat.RunOptions(deadline=90.0, fallback_on_limit=True)
SEARCH = _call("search_kb", {"query": "crm"})

def test_the_deadline_cuts_the_run_short_and_hands_back_what_was_found(ctx):
    clock = Clock()                       # 每次调模型花 50 秒：第一次调完 50，第二次的第一个增量到手时已经 100 ≥ 90
    p = TimedProvider(clock, 50.0, SEARCH, _call("get_index", {}, id="b"), [TextDelta("晚了"), Stop("end_turn")])
    events = list(chat.run(*ctx, history=[{"role": "user", "content": "q"}], provider=p, options=LIMITED, clock=clock))
    (fb,) = kinds(events, chat.FallbackEvent)
    assert p.calls == 2 and p.timeouts == [90.0, 40.0], "第二次请求只给剩下的 40 秒；第三次不发"
    assert fb.kind == "deadline" and fb.reason == "超过时限" and fb.results and events[-1] == chat.DoneEvent("deadline", 1)
    assert [e.name for e in kinds(events, chat.ToolEvent) if e.state == "start"] == ["search_kb"], "到点之后第二个工具不执行"

def test_a_slow_tool_is_not_followed_by_another(ctx, monkeypatch):
    clock = Clock(); real = chat._invoke
    def slow(*a, **kw):
        clock.t += 100.0
        return real(*a, **kw)
    monkeypatch.setattr(chat, "_invoke", slow)
    two = [*_call("search_kb", {"query": "crm"}, id="a")[:-1], *_call("get_index", {}, id="b")]     # 一次回两个调用
    events = list(chat.run(*ctx, history=[{"role": "user", "content": "q"}], provider=TimedProvider(clock, 0.0, two), options=LIMITED, clock=clock))
    assert [e.name for e in kinds(events, chat.ToolEvent) if e.state == "start"] == ["search_kb"] and events[-1] == chat.DoneEvent("deadline", 1)

def test_text_written_before_the_deadline_is_kept(ctx):
    clock = Clock()
    class Trickle(TimedProvider):
        def stream(self, **kw):
            for piece in ("甲", "乙", "丙"):
                self.clock.t += 40.0
                yield TextDelta(piece)
            yield Stop("end_turn")
    events = list(chat.run(*ctx, history=[{"role": "user", "content": "q"}], provider=Trickle(clock, 0), options=LIMITED, clock=clock))
    assert [e.delta for e in kinds(events, chat.TextEvent)] == ["甲", "乙", "丙"] and events[-1].stop == "deadline"
    # 40、80 都没到点；第三个增量到手时是 120 ≥ 90：这个增量照留，然后停，不再等 Stop

@pytest.mark.parametrize("deadline,timeout", [(500.0, 120.0), (0.5, 1.0)])
def test_the_request_timeout_is_capped_and_floored(ctx, deadline, timeout):
    clock = Clock(); p = TimedProvider(clock, 0.0, [Stop("end_turn")])
    list(chat.run(*ctx, history=[{"role": "user", "content": "q"}], provider=p, options=chat.RunOptions(deadline=deadline), clock=clock))
    assert p.timeouts == [timeout]

def test_without_a_deadline_stream_gets_no_timeout_keyword(ctx):
    events = run(ctx, FakeProvider([Stop("end_turn")]), [{"role": "user", "content": "q"}], options=chat.RunOptions(max_steps=3))   # FakeProvider.stream 没有 timeout 参数：传了就 TypeError
    assert events[-1] == chat.DoneEvent("end_turn", 0) and not kinds(events, chat.FallbackEvent), "正常跑完，不是被异常带进降级"

def test_running_out_of_steps_hands_back_the_search_hits_only_when_asked(ctx):
    script = lambda: FakeProvider(SEARCH, _call("get_index", {}, id="b"), [Stop("end_turn")])
    plain = run(ctx, script(), [{"role": "user", "content": "q"}], options=chat.RunOptions(max_steps=1))
    asked = run(ctx, script(), [{"role": "user", "content": "q"}], options=chat.RunOptions(max_steps=1, fallback_on_limit=True))
    assert not kinds(plain, chat.FallbackEvent)
    (fb,) = kinds(asked, chat.FallbackEvent)
    assert (fb.kind, fb.reason) == ("max_steps", "检索步数用尽") and fb.results and asked[-1] == chat.DoneEvent("max_steps", 1)

@pytest.mark.parametrize("context_tokens,msg,kind", [(0, "网关 502", "provider"), (0, "maximum context length is 8192", "overflow"),
                                                      (200_000, "maximum context length is 8192", "overflow")])
def test_fallback_kinds(ctx, context_tokens, msg, kind):
    conn, viewer, settings = ctx
    settings = dataclasses.replace(settings, llm=dataclasses.replace(LLM, context_tokens=context_tokens))
    p = FakeProvider(explode_on=(0, 1), explode_msg=msg)
    events = list(chat.run(conn, viewer, settings, history=[{"role": "user", "content": "q"}], provider=p))
    assert kinds(events, chat.FallbackEvent)[0].kind == kind
    assert dataclasses.asdict(chat.FallbackEvent("x", ())) == {"reason": "x", "results": (), "kind": "provider"}

@pytest.mark.parametrize("llm_kw,replay,ran,stubbed", [
    ({}, None, 3, 0),                               # 窗口没配、不给预算：全部重放（今天的行为）
    ({}, 1, 1, 2),                                  # 窗口没配、给了预算：只重放最新的一个，另两个是桩
    ({"context_tokens": 200_000}, 1, 3, 0),         # 窗口配了：这个参数不起作用，仍按现有算法
])
def test_the_replay_budget_bounds_history_only_when_the_window_is_not_configured(ctx, monkeypatch, llm_kw, replay, ran, stubbed):
    from test_chat_loop import BIG, _budget_settings, _fixed_spy, _hist_with_tools
    conn, viewer, settings = ctx
    seen, _ = _fixed_spy(monkeypatch, BIG)
    events = list(chat.run(conn, viewer, _budget_settings(settings, **llm_kw), history=_hist_with_tools(3),
                           provider=FakeProvider([TextDelta("好"), Stop("end_turn")]), options=chat.RunOptions(replay_budget=replay)))
    assert len(seen) == ran and sum(e.stubbed for e in kinds(events, chat.CompactEvent)) == stubbed

# ── 修复轮 1：流断在截止时刻、Stop 之后踩线、调模型之前的检查 ────────

class Stalls(TimedProvider):
    """第一次照 first 回；之后每次先吐半句、把钟拨快 advance 秒，再抛一个读超时（模型停住、请求超时到点的样子）。"""
    def __init__(self, clock, advance, first):
        super().__init__(clock, 0.0, first); self.advance = advance
    def stream(self, *, system, messages, tools, timeout=None):
        if self.calls == 0:
            yield from super().stream(system=system, messages=messages, tools=tools, timeout=timeout)
            return
        self.calls += 1; self.timeouts.append(timeout)
        yield TextDelta("半句")
        self.clock.t += self.advance
        raise ProviderError("模型流中断：Request timed out", kind="timeout")

@pytest.mark.parametrize("advance,kind,stop", [(100.0, "deadline", "deadline"),      # 钟过了 90：按到点处理
                                               (10.0, "provider", "error")])         # 还没到点：照旧是模型故障
def test_a_stream_error_after_the_deadline_counts_as_the_deadline(ctx, advance, kind, stop):
    clock = Clock(); p = Stalls(clock, advance, SEARCH)
    events = list(chat.run(*ctx, history=[{"role": "user", "content": "q"}], provider=p, options=LIMITED, clock=clock))
    (fb,) = kinds(events, chat.FallbackEvent)
    assert p.calls == 2 and [e.delta for e in kinds(events, chat.TextEvent)] == ["半句"], "已经写出来的文字照留"
    assert fb.kind == kind and fb.results, "前一轮 search_kb 的命中带着"
    assert (fb.reason == "超过时限") == (kind == "deadline") and events[-1] == chat.DoneEvent(stop, 1)

def test_a_usage_chunk_after_stop_cannot_turn_a_finished_answer_into_a_deadline(ctx):
    clock = Clock()
    class UsageAfterStop(TimedProvider):
        def stream(self, **kw):
            yield TextDelta("好"); yield Stop("end_turn")
            self.clock.t += 100.0                    # Stop 到手之后、用量到手之前过了截止时刻（OpenAI 的用量在末尾单独一片）
            yield UsageDelta(10, 5)
    events = list(chat.run(*ctx, history=[{"role": "user", "content": "q"}], provider=UsageAfterStop(clock, 0), options=LIMITED, clock=clock))
    assert events[-1] == chat.DoneEvent("end_turn", 0) and not kinds(events, chat.FallbackEvent)

def test_the_deadline_is_checked_before_each_model_call(ctx, monkeypatch):
    clock = Clock(); real = chat._invoke
    def slow(*a, **kw):
        clock.t += 100.0
        return real(*a, **kw)
    monkeypatch.setattr(chat, "_invoke", slow)
    p = TimedProvider(clock, 0.0, SEARCH)            # 只有一个工具；它跑完就过了截止时刻，下一次调模型不该发出去
    events = list(chat.run(*ctx, history=[{"role": "user", "content": "q"}], provider=p, options=LIMITED, clock=clock))
    assert p.calls == 1 and events[-1] == chat.DoneEvent("deadline", 1)

# ── 终审 F1：模型端一直发 keep-alive 也不能把一问拖过截止时刻 ────────

def test_a_model_that_holds_the_connection_but_never_speaks_cannot_hold_the_run_past_the_deadline(ctx, monkeypatch):
    """真的 OpenAI 适配器 + 一个不吐增量、不结束的假 SDK 流（只有被 close() 才断）。读超时被 keep-alive 不断刷新时，
    SDK 自己的超时不会来救；适配器的计时器到点掐流，循环按到点降级、带上前一轮检索到的命中。"""
    pytest.importorskip("openai")
    import threading, time
    from types import SimpleNamespace as NS
    from canon.agent.llm.openai_compat import OpenAICompatProvider
    monkeypatch.setattr(chat, "MIN_REQUEST_SECONDS", 0.05)

    class Hung:
        closed = threading.Event()
        def __iter__(self): return self
        def __next__(self):
            if self.closed.wait(3.0): raise ConnectionError("read on a closed socket")
            raise AssertionError("nobody closed the stream")       # 保险：没人掐就别无限挂
        def close(self): self.closed.set()

    class Fine:
        def __init__(self, chunks): self._it = iter(chunks)
        def __iter__(self): return self
        def __next__(self): return next(self._it)
        def close(self): pass

    def chunk(calls=None, finish=None):
        return NS(choices=[NS(delta=NS(content=None, tool_calls=calls), finish_reason=finish)])
    first = [chunk([NS(index=0, id="a", function=NS(name="search_kb", arguments='{"query": "crm"}'))]), chunk(finish="tool_calls")]
    streams = [Fine(first), Hung()]
    p = OpenAICompatProvider(LLM)
    p._client = NS(chat=NS(completions=NS(create=lambda **kw: streams.pop(0))))
    before = threading.active_count()
    t0 = time.monotonic()
    events = list(chat.run(*ctx, history=[{"role": "user", "content": "q"}], provider=p,
                           options=chat.RunOptions(deadline=time.monotonic() + 0.4, fallback_on_limit=True)))
    (fb,) = kinds(events, chat.FallbackEvent)
    assert time.monotonic() - t0 < 1.5, "到点之后很快结束，不是等保险的 3 秒"
    assert fb.kind == "deadline" and fb.reason == "超过时限" and fb.results and events[-1] == chat.DoneEvent("deadline", 1)
    assert threading.active_count() == before, "计时器线程收干净了"


def test_the_system_prompt_stays_out_of_repr():
    """机器人的系统提示词里有管理员写的补充提示词：不进 repr（日志、断言失败信息里都不露）。"""
    options = chat.RunOptions(system="SENTINEL-EXTRA-PROMPT", surface=toolspec.BOT, gap_user="lark:ou_a", max_steps=3)
    assert "SENTINEL" not in repr(options) and "SENTINEL" not in str(options)
    assert options.system == "SENTINEL-EXTRA-PROMPT" and chat.RunOptions().system is None
