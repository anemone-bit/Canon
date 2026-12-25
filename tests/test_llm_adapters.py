"""两个适配器的归一化。

不打真网络：喂录好的流式片段，断言出来的是那四种 `Delta`。

这里真正盯的是**分片归属**——OpenAI 兼容那条协议里，工具调用的第一片带 id 与
name，后续片只带 index，id 是空的。兼容端点在这件事上参差不齐，两种都得接住。
"""

from __future__ import annotations

import contextlib
import http.server
import socket
import socketserver
import threading
import time
from types import SimpleNamespace as NS

import pytest

# 两个 SDK 是可选 extra。没装就跳过——一个没配模型的部署是完整可用的
# 阅读端，它的测试套也该是绿的，不该因为少装一个 extra 就红一片。
pytest.importorskip("openai", reason="需要 uv sync --extra llm")
pytest.importorskip("anthropic", reason="需要 uv sync --extra llm")

from canon.agent import toolspec  # noqa: E402
from canon.agent.llm.anthropic import AnthropicProvider  # noqa: E402
from canon.agent.llm.base import (  # noqa: E402
    Message,
    ProviderError,
    Stop,
    TextDelta,
    ToolCall,
    ToolCallArgsDelta,
    ToolCallStart,
    UsageDelta,
)
from canon.agent.llm import openai_compat as oc  # noqa: E402
from canon.agent.llm.openai_compat import OpenAICompatProvider  # noqa: E402
from canon.core.config import LlmSettings  # noqa: E402

OPENAI = LlmSettings(
    provider="openai", base_url="https://api.deepseek.com", api_key="sk-x", model="deepseek-chat"
)
CLAUDE = LlmSettings(provider="anthropic", base_url=None, api_key="sk-x", model="claude-opus-5")


def _chunk(*, text=None, calls=None, finish=None):
    delta = NS(content=text, tool_calls=calls)
    return NS(choices=[NS(delta=delta, finish_reason=finish)])


def _call(index, *, id=None, name=None, args=None):
    return NS(index=index, id=id, function=NS(name=name, arguments=args))


def _openai(chunks):
    p = OpenAICompatProvider(OPENAI)
    p._client = NS(chat=NS(completions=NS(create=lambda **kw: iter(chunks))))
    return p


# ── OpenAI 兼容 ─────────────────────────────────────────────


def test_text_stream_normalizes_to_text_deltas():
    out = list(_openai([_chunk(text="库表"), _chunk(text="结构"), _chunk(finish="stop")]).stream(
        system="s", messages=[Message("user", "问")], tools=()
    ))
    assert out == [TextDelta("库表"), TextDelta("结构"), Stop("end_turn")]


def test_tool_args_arrive_in_fragments_and_keep_their_id():
    """后续分片只有 index，没有 id——必须按 index 找回第一片给的那个 id。"""
    chunks = [
        _chunk(calls=[_call(0, id="call_abc", name="get_doc", args='{"base')]),
        _chunk(calls=[_call(0, args='name": "crm')]),
        _chunk(calls=[_call(0, args='-库表结构"}')]),
        _chunk(finish="tool_calls"),
    ]
    out = list(_openai(chunks).stream(system="s", messages=[Message("user", "问")], tools=()))
    assert out[0] == ToolCallStart(id="call_abc", name="get_doc")
    assert [d.id for d in out[1:4]] == ["call_abc"] * 3
    assert "".join(d.fragment for d in out[1:4]) == '{"basename": "crm-库表结构"}'
    assert out[-1] == Stop("tool_use")


def test_an_endpoint_that_omits_the_id_entirely_still_works():
    """有的兼容端点连第一片都不给 id。按 index 造一个，本轮内部用得上就够。"""
    chunks = [
        _chunk(calls=[_call(0, name="get_index", args="{}")]),
        _chunk(finish="tool_calls"),
    ]
    out = list(_openai(chunks).stream(system="s", messages=[Message("user", "问")], tools=()))
    assert out[0] == ToolCallStart(id="call_0", name="get_index")
    assert out[1] == ToolCallArgsDelta(id="call_0", fragment="{}")


def test_two_parallel_tool_calls_do_not_get_their_fragments_crossed():
    chunks = [
        _chunk(calls=[_call(0, id="a", name="find_api", args='{"ser')]),
        _chunk(calls=[_call(1, id="b", name="find_table", args='{"tab')]),
        _chunk(calls=[_call(0, args='vice": "crm"}')]),
        _chunk(calls=[_call(1, args='le": "order"}')]),
        _chunk(finish="tool_calls"),
    ]
    out = list(_openai(chunks).stream(system="s", messages=[Message("user", "问")], tools=()))
    a = "".join(d.fragment for d in out if isinstance(d, ToolCallArgsDelta) and d.id == "a")
    b = "".join(d.fragment for d in out if isinstance(d, ToolCallArgsDelta) and d.id == "b")
    assert a == '{"service": "crm"}'
    assert b == '{"table": "order"}'


def test_a_stream_without_finish_reason_still_gets_a_stop():
    """循环要能分清「说完了」和「流断了」，所以收尾必须有。"""
    out = list(_openai([_chunk(text="嗯")]).stream(
        system="s", messages=[Message("user", "问")], tools=()
    ))
    assert out[-1] == Stop("end_turn")


def test_request_failure_becomes_a_provider_error():
    p = OpenAICompatProvider(OPENAI)

    def boom(**_):
        raise ConnectionError("网关 502")

    p._client = NS(chat=NS(completions=NS(create=boom)))
    with pytest.raises(ProviderError, match="模型请求失败"):
        list(p.stream(system="s", messages=[Message("user", "问")], tools=()))


# ── usage 捕获与 stream_options 兼容 ──────────────────
def _usage_chunk(prompt: int, completion: int):
    """include_usage 开着时,兼容端点在末尾发的那个空 choices 片。"""
    return NS(choices=[], usage=NS(prompt_tokens=prompt, completion_tokens=completion))


def test_usage_arrives_as_a_delta_after_the_stop():
    out = list(
        _openai([_chunk(text="好"), _chunk(finish="stop"), _usage_chunk(120, 8)]).stream(
            system="s", messages=[Message("user", "问")], tools=()
        )
    )
    assert out == [TextDelta("好"), Stop("end_turn"), UsageDelta(120, 8)]


def test_stream_options_is_requested_and_dropped_after_rejection(monkeypatch):
    """有的兼容端点不认 stream_options(400)。探测到就去掉重发,进程内记住不再带。"""
    monkeypatch.setattr(oc, "_NO_STREAM_OPTIONS", set())
    try:
        attempts: list[object] = []

        def create(**kw):
            attempts.append(kw.get("stream_options"))
            if "stream_options" in kw:
                raise RuntimeError("Unrecognized request argument: stream_options")
            return iter([_chunk(finish="stop")])

        p = OpenAICompatProvider(OPENAI)
        p._client = NS(chat=NS(completions=NS(create=create)))
        out = list(p.stream(system="s", messages=[Message("user", "问")], tools=()))
        assert attempts == [{"include_usage": True}, None]
        assert out[-1] == Stop("end_turn")

        # 进程内降级：下一个实例不再带 stream_options（少了一次注定失败的请求）
        p2 = OpenAICompatProvider(OPENAI)
        p2._client = NS(chat=NS(completions=NS(create=create)))
        list(p2.stream(system="s", messages=[Message("user", "问")], tools=()))
        assert attempts[-1] is None and len(attempts) == 3
    finally:
        monkeypatch.setattr(oc, "_NO_STREAM_OPTIONS", set())


def test_mid_stream_failure_becomes_a_provider_error():
    def chunks():
        yield _chunk(text="开头")
        raise TimeoutError("读超时")

    p = OpenAICompatProvider(OPENAI)
    p._client = NS(chat=NS(completions=NS(create=lambda **kw: chunks())))
    with pytest.raises(ProviderError, match="模型流中断"):
        list(p.stream(system="s", messages=[Message("user", "问")], tools=()))


def test_tool_results_go_out_as_role_tool():
    p = _openai([_chunk(finish="stop")])
    seen = {}
    p._client = NS(chat=NS(completions=NS(create=lambda **kw: seen.update(kw) or iter([]))))
    list(
        p.stream(
            system="系统提示",
            messages=[
                Message("user", "问"),
                Message("assistant", "", (ToolCall("a", "get_index", {}),)),
                Message("tool", '{"docs": 748}', tool_call_id="a", name="get_index"),
            ],
            tools=toolspec.specs("chat"),
        )
    )
    assert seen["messages"][0] == {"role": "system", "content": "系统提示"}
    assert seen["messages"][2]["tool_calls"][0]["function"]["name"] == "get_index"
    assert seen["messages"][3] == {
        "role": "tool",
        "tool_call_id": "a",
        "content": '{"docs": 748}',
    }
    assert len(seen["tools"]) == 8


# ── Anthropic ───────────────────────────────────────────────


class _Stream:
    def __init__(self, events):
        self._events = events

    def __enter__(self):
        return iter(self._events)

    def __exit__(self, *_):
        return False


def _claude(events):
    p = AnthropicProvider(CLAUDE)
    p._client = NS(messages=NS(stream=lambda **kw: _Stream(events)))
    return p


def test_anthropic_text_and_tool_blocks_normalize_the_same_way():
    events = [
        NS(type="content_block_delta", index=0, delta=NS(type="text_delta", text="先查")),
        NS(
            type="content_block_start",
            index=1,
            content_block=NS(type="tool_use", id="toolu_1", name="find_table"),
        ),
        NS(
            type="content_block_delta",
            index=1,
            delta=NS(type="input_json_delta", partial_json='{"table"'),
        ),
        NS(
            type="content_block_delta",
            index=1,
            delta=NS(type="input_json_delta", partial_json=': "order"}'),
        ),
        NS(type="message_delta", delta=NS(stop_reason="tool_use")),
    ]
    out = list(_claude(events).stream(system="s", messages=[Message("user", "问")], tools=()))
    assert out[0] == TextDelta("先查")
    assert out[1] == ToolCallStart(id="toolu_1", name="find_table")
    assert "".join(d.fragment for d in out[2:4]) == '{"table": "order"}'
    assert out[-1] == Stop("tool_use")


def test_consecutive_tool_results_merge_into_one_user_message():
    """拆成多条会悄悄教模型别再并行调工具。"""
    p = _claude([])
    seen = {}
    p._client = NS(messages=NS(stream=lambda **kw: seen.update(kw) or _Stream([])))
    list(
        p.stream(
            system="系统提示",
            messages=[
                Message("user", "问"),
                Message(
                    "assistant",
                    "",
                    (ToolCall("a", "find_api", {}), ToolCall("b", "find_table", {})),
                ),
                Message("tool", "{}", tool_call_id="a"),
                Message("tool", "{}", tool_call_id="b"),
            ],
            tools=(),
        )
    )
    assert seen["system"] == "系统提示"
    wire = seen["messages"]
    assert len(wire) == 3
    assert wire[1]["content"][0]["type"] == "tool_use"
    assert [b["tool_use_id"] for b in wire[2]["content"]] == ["a", "b"]


def test_anthropic_max_tokens_maps_to_length():
    events = [NS(type="message_delta", delta=NS(stop_reason="max_tokens"))]
    out = list(_claude(events).stream(system="s", messages=[Message("user", "问")], tools=()))
    assert out == [Stop("length")]


def test_anthropic_failure_becomes_a_provider_error():
    p = AnthropicProvider(CLAUDE)

    def boom(**_):
        raise ConnectionError("连不上")

    p._client = NS(messages=NS(stream=boom))
    with pytest.raises(ProviderError):
        list(p.stream(system="s", messages=[Message("user", "问")], tools=()))


# ── 报错脱敏与归类（系统设置搬到后台） ─────────────────
#
# 现有的 _openai(chunks) / _claude(events) 喂的是录好的流片段；下面这两个喂的是「调用时的行为」
# （抛什么、记什么），所以另起名字，不动现有用例。

KEY = "sk-ADAPTERSENTINEL0001"


def _oa(create, *, base_url=None):
    p = OpenAICompatProvider(LlmSettings(provider="openai", base_url=base_url, api_key=KEY, model="m"))
    p._client = NS(chat=NS(completions=NS(create=create)))
    return p


def _an(stream):
    p = AnthropicProvider(LlmSettings(provider="anthropic", base_url=None, api_key=KEY, model="m"))
    p._client = NS(messages=NS(stream=stream))
    return p


class Upstream(Exception):
    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class FakeTimeoutError(Exception): ...


class FakeAPIConnectionError(Exception): ...


def _raise(exc):
    def boom(**kw):
        raise exc

    return boom


def _fail(make, exc):
    with pytest.raises(ProviderError) as err:
        list(make(_raise(exc)).stream(system="s", messages=[Message("user", "hi")], tools=[]))
    return err.value


@pytest.mark.parametrize("make", [_oa, _an])
def test_the_api_key_is_cut_out_of_the_error_and_the_cause_is_dropped(make):
    err = _fail(make, RuntimeError(f"upstream said: bad key {KEY} for org x"))
    assert KEY not in str(err) and "for org x" in str(err) and err.__cause__ is None and err.kind == "other"
    # from None 只藏了异常链的显示；上游异常若还挂在 __context__ 上，原文照样躺在内存里
    assert err.__context__ is None


@pytest.mark.parametrize("make", [_oa, _an])
@pytest.mark.parametrize("status", [401, 403])
def test_auth_failures_get_a_fixed_sentence_with_no_upstream_text(make, status):
    err = _fail(make, Upstream("Incorrect API key provided: sk-AD****0001. Find yours at …", status))
    assert str(err) == f"模型请求失败：模型服务拒绝了密钥（HTTP {status}）" and (err.kind, err.status) == ("auth", status)


@pytest.mark.parametrize(
    "exc,kind,status",
    [
        (Upstream("The model `gpt-x` does not exist", 404), "rejected", 404),
        (Upstream("Rate limit reached", 429), "rejected", 429),
        (Upstream("upstream exploded", 500), "other", 500),
        (FakeTimeoutError("Request timed out."), "timeout", None),
        (FakeAPIConnectionError("Connection error."), "unreachable", None),
    ],
)
def test_other_failures_keep_the_upstream_text_and_are_classified(exc, kind, status):
    err = _fail(_oa, exc)
    assert str(exc) in str(err) and (err.kind, err.status) == (kind, status)


def test_a_timeout_is_a_timeout_even_when_its_parent_class_is_a_connection_error():
    """openai 的 APITimeoutError 继承自 APIConnectionError：要先判超时，不能被当成「连不上」。"""

    class APIConnectionError(Exception): ...

    class APITimeoutError(APIConnectionError): ...

    assert _fail(_oa, APITimeoutError("Request timed out.")).kind == "timeout"


def test_a_mid_stream_failure_is_scrubbed_too():
    def chunks():
        yield from ()
        raise RuntimeError(f"socket closed while sending {KEY}")

    with pytest.raises(ProviderError) as err:
        list(_oa(lambda **kw: chunks()).stream(system="s", messages=[Message("user", "hi")], tools=[]))
    assert KEY not in str(err.value) and str(err.value).startswith("模型流中断：")
    assert err.value.__cause__ is None and err.value.__context__ is None


def test_the_old_one_sentence_form_still_works():
    err = ProviderError("一句话")
    assert (str(err), err.kind, err.status) == ("一句话", "other", None)


def test_stream_options_fallback_is_remembered_per_endpoint(monkeypatch):
    """第 14 条。端点甲不认 stream_options，不能连累端点乙拿不到 usage。"""
    monkeypatch.setattr(oc, "_NO_STREAM_OPTIONS", set())
    sent = {"a": [], "b": []}

    def endpoint(name, rejects):
        def create(**kw):
            sent[name].append("stream_options" in kw)
            if rejects and "stream_options" in kw:
                raise RuntimeError("Unrecognized request argument: stream_options")
            return iter([])

        return create

    def run(name, base_url, rejects):
        p = _oa(endpoint(name, rejects), base_url=base_url)
        list(p.stream(system="s", messages=[Message("user", "hi")], tools=[]))

    run("a", "https://a.example/v1", True)
    run("a", "https://a.example/v1/", True)
    run("b", "https://b.example/v1", False)
    assert sent == {"a": [True, False, False], "b": [True]}


def test_timeout_and_retries_are_adjustable_and_default_to_the_old_values():
    for cls, cfg in ((OpenAICompatProvider, OPENAI), (AnthropicProvider, CLAUDE)):
        default, short = cls(cfg), cls(cfg, timeout=15.0, max_retries=0)
        assert (default._client.timeout, default._client.max_retries) == (120.0, 2)
        assert (short._client.timeout, short._client.max_retries) == (15.0, 0)


def test_provider_for_passes_timeout_and_retries_and_names_an_unknown_provider():
    from canon.agent.llm.base import provider_for

    p = provider_for(OPENAI, timeout=15.0, max_retries=0)
    assert (p._client.timeout, p._client.max_retries) == (15.0, 0)
    with pytest.raises(ProviderError, match="不认识的接入方式 'gemini'；可选：openai"):
        provider_for(LlmSettings(provider="gemini", base_url=None, api_key="k", model="m"))


@pytest.mark.parametrize("timeout,expected", [(7.5, {"timeout": 7.5}), (None, {})])
def test_a_per_request_timeout_reaches_the_sdk_call(timeout, expected):
    got = {}
    o = OpenAICompatProvider(OPENAI)
    o._client = NS(chat=NS(completions=NS(create=lambda **kw: (got.update(openai=kw), iter([_chunk(text="好", finish="stop")]))[1])))
    c = AnthropicProvider(CLAUDE)
    c._client = NS(messages=NS(stream=lambda **kw: (got.update(claude=kw), _Stream([]))[1]))
    for p in (o, c):
        list(p.stream(system="s", messages=[Message("user", "q")], tools=[], timeout=timeout))
    assert len(got) == 2 and all({k: v for k, v in kw.items() if k == "timeout"} == expected for kw in got.values())


# ── 终审 F1：`timeout` 同时是「这一次请求的总时长上限」 ──────────────
#
# SDK 的 timeout 是每次读的超时，模型端一直发 SSE 注释（`: keep-alive`）时被不断刷新，
# 循环又拿不到控制权（SDK 把注释吞了）。所以适配器自己起一个计时器，到点把底下的连接掐断。


class _Hung:
    """读不出东西的流：``__next__`` 一直等，直到有人 ``close()``（真连接被另一个线程掐断时读会报错的样子）。

    ``patience`` 是保险：没人掐就等这么久之后抛 AssertionError，免得红灯时测试整个挂住。
    """

    def __init__(self, first=(), patience=3.0):
        self._first, self.patience, self.closed = list(first), patience, threading.Event()

    def __iter__(self):
        return self

    def __next__(self):
        if self._first:
            return self._first.pop(0)
        if self.closed.wait(self.patience):
            raise ConnectionError("read on a closed socket")
        raise AssertionError("nobody closed the stream")

    def close(self):
        self.closed.set()


class _Done:
    """正常放完就结束的流，带 close()（真流都有）。"""

    def __init__(self, items):
        self._it, self.closed = iter(items), threading.Event()

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._it)

    def close(self):
        self.closed.set()


class _Ctx:
    def __init__(self, stream):
        self._stream = stream

    def __enter__(self):
        return self._stream

    def __exit__(self, *_):
        self._stream.close()
        return False


def _with_stream(kind, stream):
    if kind == "openai":
        p = OpenAICompatProvider(OPENAI)
        p._client = NS(chat=NS(completions=NS(create=lambda **kw: stream)))
    else:
        p = AnthropicProvider(CLAUDE)
        p._client = NS(messages=NS(stream=lambda **kw: _Ctx(stream)))
    return p


def _say(kind, text, *, finish=False):
    if kind == "openai":
        return _chunk(text=text, finish="stop" if finish else None)
    if finish:
        return NS(type="message_delta", delta=NS(stop_reason="end_turn"))
    return NS(type="content_block_delta", index=0, delta=NS(type="text_delta", text=text))


def _ask(p, **kw):
    return p.stream(system="s", messages=[Message("user", "q")], tools=[], **kw)


KINDS = ["openai", "claude"]


@pytest.mark.parametrize("kind", KINDS)
def test_a_stream_that_never_yields_is_cut_at_the_request_timeout(kind):
    hung = _Hung()
    t0 = time.monotonic()
    with pytest.raises(ProviderError, match="时限") as info:
        list(_ask(_with_stream(kind, hung), timeout=0.2))
    assert time.monotonic() - t0 < 1.5 and hung.closed.is_set()
    assert info.value.kind == "timeout" and info.value.__cause__ is None and info.value.__context__ is None


@pytest.mark.parametrize("kind", KINDS)
def test_text_that_arrived_before_the_cut_is_delivered_then_the_error(kind):
    got = []
    with pytest.raises(ProviderError):
        for delta in _ask(_with_stream(kind, _Hung(first=[_say(kind, "半句")])), timeout=0.2):
            got.append(delta)
    assert got == [TextDelta("半句")]


@pytest.mark.parametrize("kind", KINDS)
def test_a_cut_after_the_stop_does_not_spoil_a_finished_answer(kind):
    """Stop 已经到手：这一轮是完整的。随后读用量那一片时被掐断，不能把它改成错误。"""
    hung = _Hung(first=[_say(kind, "好"), _say(kind, "", finish=True)])
    out = list(_ask(_with_stream(kind, hung), timeout=0.2))
    assert out == [TextDelta("好"), Stop("end_turn")] and hung.closed.is_set()


@pytest.mark.parametrize("kind", KINDS)
def test_the_timer_is_cancelled_on_every_way_out(kind):
    # 只数计时器线程：同进程里别的用例留下的线程随时会退出，数总数会误报
    timers = lambda: sum(isinstance(t, threading.Timer) for t in threading.enumerate())
    before = timers()
    done = _Done([_say(kind, "好"), _say(kind, "", finish=True)])
    assert list(_ask(_with_stream(kind, done), timeout=30.0))[-1] == Stop("end_turn")        # 正常放完
    assert timers() == before

    class Boom(_Done):
        def __next__(self):
            raise ConnectionError("网关 502")
    with pytest.raises(ProviderError, match="502"):                                           # 中途抛错
        list(_ask(_with_stream(kind, Boom([])), timeout=30.0))
    assert timers() == before

    gen = _ask(_with_stream(kind, _Done([_say(kind, "甲"), _say(kind, "乙")])), timeout=30.0)  # 调用方不要了
    next(gen)
    gen.close()
    assert timers() == before


@pytest.mark.parametrize("kind", KINDS)
def test_without_a_timeout_no_timer_is_ever_started(kind, monkeypatch):
    def forbidden(*a, **kw):
        raise AssertionError("不给 timeout 就不该起计时器")
    monkeypatch.setattr(threading, "Timer", forbidden)
    done = _Done([_say(kind, "好"), _say(kind, "", finish=True)])
    assert list(_ask(_with_stream(kind, done))) == [TextDelta("好"), Stop("end_turn")]


def test_the_cut_shuts_the_socket_down_before_closing_the_response():
    """Linux 上光 close() 叫不醒另一个线程里正在 poll 的读：先 shutdown 底层 socket，再 close。"""
    order = []

    class Sock:
        def shutdown(self, how):
            order.append(("shutdown", how))

    class Net:
        def get_extra_info(self, name):
            return Sock() if name == "socket" else None

    class Stream(_Hung):
        response = NS(extensions={"network_stream": Net()})

        def close(self):
            order.append(("close",))
            super().close()

    with pytest.raises(ProviderError, match="时限"):
        list(_ask(_with_stream("openai", Stream()), timeout=0.2))
    assert order == [("shutdown", socket.SHUT_RDWR), ("close",)]


@pytest.mark.parametrize("breakage", ["no response", "shutdown raises", "no socket"])
def test_a_stream_that_will_not_shut_down_is_still_closed(breakage):
    class Net:
        def get_extra_info(self, name):
            return None

    class Sock:
        def shutdown(self, how):
            raise OSError("already closed")

    class Net2(Net):
        def get_extra_info(self, name):
            return Sock()

    class Stream(_Hung):
        response = {"no response": None, "shutdown raises": NS(extensions={"network_stream": Net2()}),
                    "no socket": NS(extensions={"network_stream": Net()})}[breakage]

    hung = Stream()
    with pytest.raises(ProviderError, match="时限"):
        list(_ask(_with_stream("openai", hung), timeout=0.2))
    assert hung.closed.is_set()


@contextlib.contextmanager
def _chatty_server(*, beats=30, gap=0.1):
    """真的本机 HTTP 服务：回 200 与 SSE 头，然后每 gap 秒一行 `: keep-alive`，发 beats 次后正常收尾。

    不是 mock：真的 SDK、真的 socket。没有掐断的话，这个请求要 beats*gap 秒才结束，且一个增量都不会给出来。
    """

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("content-length") or 0))
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("transfer-encoding", "chunked")
            self.end_headers()
            try:
                for _ in range(beats):
                    data = b": keep-alive\n\n"
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                    self.wfile.flush()
                    time.sleep(gap)
                self.wfile.write(b"0\r\n\r\n")
            except OSError:
                pass

    class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

        def handle_error(self, *args):
            pass

    server = Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("kind", KINDS)
def test_a_real_sdk_against_a_server_that_only_sends_keep_alives_is_cut(kind):
    with _chatty_server() as url:
        if kind == "openai":
            p = OpenAICompatProvider(
                LlmSettings(provider="openai", base_url=url + "/v1", api_key="sk-x", model="m"), timeout=5.0, max_retries=0
            )
        else:
            p = AnthropicProvider(
                LlmSettings(provider="anthropic", base_url=url, api_key="sk-x", model="m"), timeout=5.0, max_retries=0
            )
        t0 = time.monotonic()
        with pytest.raises(ProviderError, match="时限") as info:
            list(_ask(p, timeout=0.4))
        assert time.monotonic() - t0 < 4.0, "SDK 自己的读超时是 5 秒，注释每 0.1 秒就刷新一次；是我们的计时器掐的"
        assert info.value.kind == "timeout"
