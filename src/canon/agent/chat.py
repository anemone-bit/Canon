"""站内 agent 的 tool-use 循环。

**产出事件，不碰 HTTP。** `web/api/agent.py` 只负责把这些事件序列化成 SSE，
所以整个循环能在没有 HTTP 的情况下测——假 provider 喂一串 `Delta` 进来就行。

三件事在这里发生，且只在这里发生：

1. **重建上下文**（`rebuild`）。客户端送来的历史里，工具结果一律**只当指针看**，
   正文丢弃、用当下的 `Viewer` 重跑一遍。这是本设计的安全边界。
2. **跑循环**。有 tool_call 就执行、追加、继续；没有就停。25 步兜底。
3. **对引用**（`citations`）。模型标的 `[[basename#小节]]` 要能在本轮真实的检索
   记录里找到，找不到的降级。
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from canon.agent import tools, toolspec
from canon.agent.context_budget import (
    DEFAULT_KEEP_RECENT_TOKENS,
    KEEP_RECENT_QUOTA,
    REPLY_RESERVE_TOKENS,
    Calibration,
    enforce_budget,
    estimate_messages,
    estimate_tokens,
    is_overflow_error,
    stub_body,
)
from canon.agent.llm.base import (
    LLMProvider,
    Message,
    ProviderError,
    Stop,
    TextDelta,
    ToolCall,
    ToolCallArgsDelta,
    ToolCallStart,
    UsageDelta,
    provider_for,
)
from canon.agent.prompt import system_prompt
from canon.core import audit
from canon.core.config import Settings
from canon.identity.access import Viewer

#: 站内 agent 能调的工具。**这里不做第二次判断**——名单来自 toolspec 那张表，
#: 本模块只是用它，不重新定义它。
#:
#: 它们全是只读的，所以重建历史时每个指针都可以放心重跑。
#:
#: 这个常量只是网页那一面的名单，别处还在引；``rebuild`` / ``_invoke`` 真正用的是
#: ``toolspec.names(ctx.surface)``——Lark 机器人那一面（``toolspec.BOT``）要走同一个循环。
CHAT_TOOLS: frozenset[str] = frozenset(toolspec.names("chat"))

#: `[[basename]]` 或 `[[basename#小节标题]]`
CITE = re.compile(r"\[\[([^\[\]|#]+?)(?:#([^\[\]]+))?\]\]")

MAX_TOOL_RESULT_CHARS = 60_000

#: 循环触顶（步数用尽 / 超过时限）时，调用方要了 ``fallback_on_limit`` 就发的降级里写的那句固定的话。
LIMIT_REASONS = {"max_steps": "检索步数用尽", "deadline": "超过时限"}

#: 给了截止时刻时，每次模型请求的超时 = 剩余时间夹在这两个数之间（秒）。
MAX_REQUEST_SECONDS = 120.0
MIN_REQUEST_SECONDS = 1.0


# ── 事件 ────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class TextEvent:
    delta: str


@dataclass(frozen=True, slots=True)
class ToolEvent:
    name: str
    args: dict[str, Any]
    state: str  # start | ok | error
    detail: str = ""


@dataclass(frozen=True, slots=True)
class CitationEvent:
    basename: str
    section: str | None
    provenance: dict[str, Any]


@dataclass(frozen=True, slots=True)
class UnsourcedEvent:
    """模型标了出处，但本轮压根没检索到那篇。前端挂黄条。"""

    markers: tuple[str, ...]


class ContextOverflow(ProviderError):
    """上下文窗口已满，压不动也重试过了。是 ``ProviderError`` 的一种：旧的捕获照常抓得到它，
    只是降级时 ``FallbackEvent.kind`` 能分出这是「overflow」而不是别的模型故障。"""


@dataclass(frozen=True, slots=True)
class FallbackEvent:
    """降级：把已经检索到的东西给出来，别白屏。

    ``kind`` 说是为什么降的：``provider``（模型出错，默认）/ ``overflow``（上下文窗口已满）/
    ``max_steps``（检索步数用尽）/ ``deadline``（超过时限）。后两种只在调用方要了
    ``fallback_on_limit`` 时才发。
    """

    reason: str
    results: tuple[dict[str, Any], ...]
    kind: str = "provider"


@dataclass(frozen=True, slots=True)
class CompactEvent:
    """上下文预算把早期工具结果压成了指针桩。降级要说出来。"""

    stubbed: int
    est_before: int
    est_after: int


@dataclass(frozen=True, slots=True)
class DoneEvent:
    stop: str  # end_turn | max_steps | deadline（只有传了截止时刻才会有） | error
    steps: int


Event = (
    TextEvent
    | ToolEvent
    | CitationEvent
    | UnsourcedEvent
    | FallbackEvent
    | CompactEvent
    | DoneEvent
)


# ── 本轮的检索记录 ──────────────────────────────────────────


@dataclass
class Harvest:
    """这一轮真的取到过什么。引用白名单与降级结果都从它来。"""

    provenance: dict[str, dict[str, Any]] = field(default_factory=dict)
    sections: dict[str, set[str]] = field(default_factory=dict)
    search_hits: list[dict[str, Any]] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)

    def absorb(self, name: str, result: Any) -> None:
        self.tools_used.append(name)
        for basename, section, prov in _walk(result):
            if prov and basename not in self.provenance:
                self.provenance[basename] = prov
            if section:
                self.sections.setdefault(basename, set()).add(section)
            else:
                self.sections.setdefault(basename, set())
        if name == "search_kb" and isinstance(result, dict):
            for hit in result.get("results") or []:
                if isinstance(hit, dict):
                    self.search_hits.append(hit)


def _walk(node: Any) -> Iterator[tuple[str, str | None, dict[str, Any] | None]]:
    """从任意工具返回里捞出 (basename, section, provenance)。

    刻意写成通用遍历而不是逐个工具写解析：新加一个返回文档的工具时，引用白名单
    自动跟上，不需要有人记得来这里加一条 elif。
    """
    if isinstance(node, dict):
        basename = node.get("basename")
        if isinstance(basename, str) and basename:
            prov = node.get("provenance")
            section = node.get("section")
            yield basename, section if isinstance(section, str) else None, (
                prov if isinstance(prov, dict) else None
            )
        for value in node.values():
            if isinstance(value, (dict, list)):
                yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


# ── 重建上下文：客户端送来的历史不被信任 ────────────
def rebuild(
    conn: sqlite3.Connection,
    viewer: Viewer,
    settings: Settings,
    history: Sequence[dict[str, Any]],
    keep_recent_tokens: int | None = None,
    *,
    ctx: toolspec.ToolContext | None = None,
) -> tuple[list[Message], int]:
    """把浏览器缓存里的那串东西变成可以喂给模型的消息。

    分两种待遇：

    - `user` / `assistant` 的**文本照收**。那本来就是这个人自己的对话；伪造它也
      只是在跟自己的 agent 说话，拿不到任何多余的数据——所有数据仍然只能经作用域
      内的工具取。
    - `tool` 条目**只收指针**（工具名 + 参数），正文一律丢弃，用当下的 `Viewer`
      重跑。角色被调小之后，旧缓存里那些内容就再也回不来了：不是靠清缓存，
      是靠它压根不带正文回来。

    配对由这里保证，不由客户端保证：assistant 的 `tool_calls` 是**从后面真正保留
    下来的 tool 条目反推**的。客户端塞一个没有结果的调用、或一个没有调用的结果，
    都不会变成畸形的请求。

    预算：``keep_recent_tokens`` 给了就从**最新往前**重放，预算用满的
    更早条目不再重跑、直接产桩——同时省 CPU（重放是 DB 查询）与上下文。
    ``None`` = 不限，重放全部，行为与没有这个功能时一致。返回
    (消息列表, 产桩条数)。

    ``ctx`` 给了就按它的面认工具、并原样交给每一次重放；``None`` = 网页问答那一面。
    """
    ctx = ctx or toolspec.ToolContext(surface=toolspec.CHAT)
    allowed = frozenset(toolspec.names(ctx.surface))
    out: list[Message] = []
    i = 0
    n = len(history)
    # 先扫一遍工具指针（与下面转发循环同口径），从最新往回决定谁值得重跑。
    pointers: list[tuple[int, str, dict[str, Any]]] = []
    for j, item in enumerate(history):
        if not isinstance(item, dict) or item.get("role") != "tool":
            continue
        name = str(item.get("tool") or item.get("name") or "")
        if name not in allowed:
            continue
        args = item.get("args")
        pointers.append((j, name, args if isinstance(args, dict) else {}))
    bodies: dict[int, str] = {}
    acc = 0
    for j, name, args in reversed(pointers):
        if keep_recent_tokens is not None and acc >= keep_recent_tokens:
            break
        body, _ = _invoke(conn, viewer, settings, name, args, ctx)
        bodies[j] = body
        acc += estimate_tokens(body)
    stubbed = 0
    while i < n:
        item = history[i] if isinstance(history[i], dict) else {}
        role = str(item.get("role") or "")
        if role == "user":
            text = _text(item)
            if text:
                out.append(Message("user", text))
            i += 1
            continue
        if role != "assistant":
            # 孤儿 tool 条目（前面没有 assistant）——丢掉。它没有对应的调用，
            # 拼进去只会让请求畸形。
            i += 1
            continue

        text = _text(item)
        i += 1
        calls: list[ToolCall] = []
        results: list[Message] = []
        while i < n and isinstance(history[i], dict) and history[i].get("role") == "tool":
            entry = history[i]
            i += 1
            name = str(entry.get("tool") or entry.get("name") or "")
            if name not in allowed:
                # 客户端塞了一个站内 agent 根本没有的工具（比如 propose_edit）。
                # 丢掉——重跑它等于让浏览器
                # 替 agent 发起一次它没权限做的动作，而后者已经连这个工具都没有了。
                continue
            args = entry.get("args")
            args = args if isinstance(args, dict) else {}
            call_id = str(entry.get("tool_call_id") or f"h{len(calls)}_{i}")
            if i - 1 in bodies:
                body = bodies[i - 1]
            elif keep_recent_tokens is not None:
                body = stub_body(name, args)
                stubbed += 1
            else:  # pragma: no cover —— 指针循环里没重放到却也没预算,理论不可达
                body, _ = _invoke(conn, viewer, settings, name, args, ctx)
            calls.append(ToolCall(id=call_id, name=name, args=args))
            results.append(Message("tool", body, tool_call_id=call_id, name=name))

        if text or calls:
            out.append(Message("assistant", text, tuple(calls)))
            out.extend(results)
    return out, stubbed


def _text(item: dict[str, Any]) -> str:
    value = item.get("content")
    return value.strip() if isinstance(value, str) else ""


# ── 执行一个工具 ────────────────────────────────────────────


def _invoke(
    conn: sqlite3.Connection,
    viewer: Viewer,
    settings: Settings,
    name: str,
    args: dict[str, Any],
    ctx: toolspec.ToolContext | None = None,
) -> tuple[str, Any]:
    """跑一个工具，返回 (给模型看的字符串, 原始结果)。

    拒绝要变成**可读的结果**而不是异常：异常那条路模型只知道「失败了」，
    通常会原样重试；一句「这里只收文本」它自己就能改对。

    ``ctx`` 为 ``None`` = 网页问答那一面（``ToolContext(surface=CHAT)``）；机器人那一面由
    ``run`` 带着自己的 ctx 进来。能调哪些工具按 ``ctx.surface`` 认，``tools.call`` 里还有第二道。
    """
    ctx = ctx or toolspec.ToolContext(surface=toolspec.CHAT)
    if name not in toolspec.names(ctx.surface):
        return json.dumps({"ok": False, "reason": f"没有名为 {name} 的工具"}, ensure_ascii=False), None
    try:
        result = tools.call(conn, viewer, name, settings, ctx, **args)
    except (ValueError, PermissionError) as exc:
        return json.dumps({"ok": False, "reason": str(exc)}, ensure_ascii=False), None
    except TypeError as exc:
        return json.dumps({"ok": False, "reason": f"参数不对：{exc}"}, ensure_ascii=False), None
    if result is None:
        return (
            json.dumps({"found": False, "detail": "不存在，或不在你的可见范围内"}, ensure_ascii=False),
            None,
        )
    body = json.dumps(result, ensure_ascii=False, default=str)
    if len(body) > MAX_TOOL_RESULT_CHARS:
        # 上下文预算的最后一道闸。真撞上说明模型没按小节取，把话直说，
        # 它下一步通常就会改成带 section。
        body = body[:MAX_TOOL_RESULT_CHARS] + (
            '…"}\n[结果过长已截断。用 get_doc(basename, section=…) 按小节取，别整篇拿。]'
        )
    return body, result


# ── 循环 ────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class RunOptions:
    """`run` 的可选项。**全是默认值 = 今天的网页问答**，一个字节都不变；Lark 机器人传自己的。

    - ``system``：系统提示词；``None`` = ``prompt.system_prompt(doc_context)``；
    - ``surface``：工具面；决定给模型哪些工具、``tools.call`` 的第二道校验、知识缺口记到哪个渠道；
    - ``gap_user``：知识缺口去重用的键（机器人按「谁在问」去重，不按机器人自己）；``None`` = 用 ``viewer.user_id``；
    - ``max_steps``：工具调用步数上限；``None`` = 模型配置里的（没配模型时 25）；
    - ``audit_extra``：并进 ``agent_ask`` 审计 detail 的几个键；与现有键同名的**不覆盖**；
      **按引用保存，收场写审计时才读**——调用方可能在途中往里补键（机器人喊停后补 ``halted``），别提前拷贝；
    - ``deadline``：整问的截止时刻，是 ``clock()`` 的一个读数；``None`` = 不限。到点的三处检查见 ``run``；
    - ``fallback_on_limit``：步数用尽或到了截止时刻时，另发一个带本轮检索命中的 ``FallbackEvent``，不是空手收场；
    - ``replay_budget``：重放历史工具结果的体积预算（token 估算）。**只在没配上下文窗口时才用**——配了窗口就仍按
      窗口算出来的那个；``None`` = 全部重放（今天的行为）。
    """

    system: str | None = field(default=None, repr=False)  # 机器人的系统提示词里有管理员写的补充提示词：不进 repr
    surface: str = toolspec.CHAT
    gap_user: str | None = None
    max_steps: int | None = None
    audit_extra: Mapping[str, Any] | None = None
    deadline: float | None = None
    fallback_on_limit: bool = False
    replay_budget: int | None = None


def run(
    conn: sqlite3.Connection,
    viewer: Viewer,
    settings: Settings,
    *,
    history: Sequence[dict[str, Any]],
    doc_context: str | None = None,
    provider: LLMProvider | None = None,
    options: RunOptions | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Iterator[Event]:
    """跑一轮问答。事件按发生顺序吐出来，最后一条一定是 `DoneEvent`。

    ``options`` 不传 = 网页问答。``clock`` 是给截止时刻用的内存时钟（可注入）。

    给了 ``options.deadline`` 就在三处检查 ``clock() >= deadline``：每次调模型之前、流里每收到一个增量之后、
    每执行一个工具之前。到点 → ``DoneEvent.stop == "deadline"``，已经写出来的文字照留，不再往下走。
    """
    opts = options or RunOptions()
    if provider is None:
        if settings.llm is None:
            raise ProviderError(
                "没有配置模型：请管理员在「系统设置」里填 API key 与模型名（或设 CANON_LLM_API_KEY 与 CANON_LLM_MODEL）。"
                "阅读端与检索不受影响，只是问答发不出去。"
            )
        provider = provider_for(settings.llm)

    llm = settings.llm
    max_steps = opts.max_steps if opts.max_steps is not None else (llm.max_steps if llm else 25)
    # 这一问的工具上下文：面与缺口去重键。rebuild 的重放与循环里的每一次调用都带它。
    tool_ctx = toolspec.ToolContext(surface=opts.surface, gap_user=opts.gap_user)
    # 上下文预算。窗口没配（0）= 关：每条路径行为与今天一致。
    budget_on = bool(llm and llm.context_tokens > 0)
    if budget_on:
        assert llm is not None  # 给类型检查看的
        threshold = llm.context_tokens - REPLY_RESERVE_TOKENS
        usable = max(threshold, 1)
        keep_recent = max(
            1, min(llm.keep_recent_tokens or DEFAULT_KEEP_RECENT_TOKENS, usable // KEEP_RECENT_QUOTA)
        )
    else:
        threshold, keep_recent = 0, None
    # 重放历史的体积预算：窗口配了就用上面算出来的；没配才轮到调用方给的（None = 全部重放）。
    replay = keep_recent if budget_on else opts.replay_budget
    deadline = opts.deadline
    calibration = Calibration()

    def est(msgs: list[Message]) -> int:
        return int(estimate_messages(msgs) * calibration.scale)

    messages, rebuilt_stubs = rebuild(
        conn, viewer, settings, history, keep_recent_tokens=replay, ctx=tool_ctx
    )
    if rebuilt_stubs:
        # est_before=0：预算外的正文压根没重放、没进过内存,压前体积不可知。
        yield CompactEvent(rebuilt_stubs, 0, est(messages))
    system = opts.system if opts.system is not None else system_prompt(doc_context)
    specs = toolspec.specs(opts.surface)
    harvest = Harvest()
    answer: list[str] = []
    steps = 0
    stop = "end_turn"
    overflow_recovered = False
    prev_usage_len = len(messages)

    try:
        while True:
            if budget_on and est(messages) > threshold:
                before = est(messages)
                n = enforce_budget(
                    messages,
                    threshold=threshold,
                    keep_recent=keep_recent,
                    scale=calibration.scale,
                )
                if n:
                    yield CompactEvent(n, before, est(messages))
            # 一轮模型调用。溢出（报错或 length 空转）恢复:压一次、重试一次。
            turn = yield from _one_turn(provider, system, messages, specs, deadline=deadline, clock=clock)
            if turn is None and budget_on and not overflow_recovered:
                overflow_recovered = True
                before = est(messages)
                n = enforce_budget(
                    messages,
                    threshold=threshold,
                    keep_recent=max((keep_recent or 0) // 2, 1),
                    scale=calibration.scale,
                    force=True,
                )
                if n == 0:
                    raise ContextOverflow("上下文窗口已满，且没有可压缩的早期工具结果")
                yield CompactEvent(n, before, est(messages))
                turn = yield from _one_turn(
                    provider, system, messages, specs, deadline=deadline, clock=clock
                )
            if turn is None:
                # 没开预算（或已恢复过一次）仍撞:不再重试,显式降级,别静默空转。
                raise ContextOverflow(
                    "上下文窗口已满（模型以 length 结束且没有任何输出）。"
                    "管理员可以在「系统设置 → 问答模型 → 高级」里填上下文窗口，开启自动压缩。"
                )
            text, calls, reason, usage = turn
            if usage is not None and usage.prompt_tokens:
                appended = estimate_messages(messages[prev_usage_len:])
                calibration.observe(usage.prompt_tokens, appended)
            prev_usage_len = len(messages)
            if text:
                answer.append(text)
            if reason == "deadline":
                # 调模型之前就到点了，或流到一半到点了：已经写出来的文字留着，没拼完的工具调用不要。
                stop = "deadline"
                break
            if not calls or reason != "tool_use":
                stop = "end_turn"
                break
            if steps + len(calls) > max_steps:
                calls = calls[: max(0, max_steps - steps)]
                stop = "max_steps"
            messages.append(Message("assistant", text, tuple(calls)))
            for call in calls:
                if deadline is not None and clock() >= deadline:
                    stop = "deadline"  # 到点了：这个以及后面的工具都不执行
                    break
                steps += 1
                yield ToolEvent(call.name, call.args, "start")
                body, result = _invoke(conn, viewer, settings, call.name, call.args, tool_ctx)
                ok = not _is_error(body)
                harvest.absorb(call.name, result)
                yield ToolEvent(call.name, call.args, "ok" if ok else "error", "" if ok else body)
                messages.append(Message("tool", body, tool_call_id=call.id, name=call.name))
            if stop in LIMIT_REASONS:
                break
    except ProviderError as exc:
        # 不白屏：把已经检索到的东西给出来，并说清这是降级。
        kind = "overflow" if isinstance(exc, ContextOverflow) else "provider"
        yield FallbackEvent(reason=str(exc), results=tuple(harvest.search_hits[:20]), kind=kind)
        _audit(conn, viewer, harvest, steps, "error", opts.audit_extra)
        yield DoneEvent("error", steps)
        return

    yield from _citations("".join(answer), harvest)
    if stop in LIMIT_REASONS and opts.fallback_on_limit:
        # 触顶（步数用尽 / 超过时限）：已经写出来的文字照留，另发一个带着本轮检索命中的降级。
        yield FallbackEvent(
            reason=LIMIT_REASONS[stop], results=tuple(harvest.search_hits[:20]), kind=stop
        )
    _audit(conn, viewer, harvest, steps, stop, opts.audit_extra)
    yield DoneEvent(stop, steps)


def _one_turn(
    provider: LLMProvider,
    system: str,
    messages: list[Message],
    specs: Sequence[toolspec.ToolSpec],
    *,
    deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Iterator[Any]:
    """一次模型调用。边流边吐 `TextEvent`，收尾时把工具调用拼完整。

    参数是分片到达的 JSON 字符串，**拼完才解析**——这也是为什么循环拿到的是
    `ToolCallArgsDelta` 而不是解析好的对象：解析一次就够，中途解析只会到处是
    半截 JSON。

    生成器一路 yield 事件，最终 ``return`` 出 ``(text, calls, reason, usage)``；
    **None 表示撞了上下文窗口**——ProviderError 里认得出的溢出，或 `length`
    且无文本无调用（那是撞窗的静默形态，之前它被当成正常 end_turn 空转
    收场）。调用方负责压缩恢复，这里不压。

    ``deadline`` 给了（``clock()`` 的一个读数）就多两件事：请求发出之前已经到点 = 不发，直接返回；
    给 ``provider.stream`` 传 ``timeout=``（剩余时间夹在 ``MIN_REQUEST_SECONDS`` 与 ``MAX_REQUEST_SECONDS``
    之间；它同时是这一次请求的**总时长上限**：模型端只发 keep-alive、一个增量都不给时，循环拿不到控制权，
    由适配器的计时器到点把流掐断，抛 ``ProviderError``，下面按「出错时已经到点」接住）；
    流里每收到一个增量，处理完就再看一眼，到点就不等了（收到 ``Stop`` 之后不再看：这一轮已经完整）。
    出了 ``ProviderError`` 而此刻已经到点，也按到点算（请求的超时就是剩余时间，读超时正好落在截止时刻上），
    不当模型故障。几种到点都返回 ``reason == "deadline"``，已经吐出去的文字在 ``text`` 里，没拼完的工具调用不要
    （``calls`` 为空）。没给就一个字都不多传——不会带 ``timeout`` 关键字（现有的假 provider 没有这个参数）。
    """
    text: list[str] = []
    order: list[str] = []
    names: dict[str, str] = {}
    fragments: dict[str, list[str]] = {}
    reason = "end_turn"
    usage: UsageDelta | None = None

    def due() -> bool:
        return deadline is not None and clock() >= deadline

    def consume() -> Any:
        nonlocal reason, usage
        stopped = False
        extra: dict[str, Any] = {}
        if deadline is not None:
            extra["timeout"] = min(MAX_REQUEST_SECONDS, max(MIN_REQUEST_SECONDS, deadline - clock()))
        for delta in provider.stream(system=system, messages=messages, tools=specs, **extra):
            if isinstance(delta, TextDelta):
                text.append(delta.text)
                yield TextEvent(delta.text)
            elif isinstance(delta, ToolCallStart):
                if delta.id not in names:
                    order.append(delta.id)
                names[delta.id] = delta.name
                fragments.setdefault(delta.id, [])
            elif isinstance(delta, ToolCallArgsDelta):
                if delta.id not in names:
                    # 参数先于 start 到达：极少见，但接住比崩了强。
                    order.append(delta.id)
                    names[delta.id] = ""
                fragments.setdefault(delta.id, []).append(delta.fragment)
            elif isinstance(delta, UsageDelta):
                usage = delta
            elif isinstance(delta, Stop):
                reason = delta.reason
                stopped = True
            if not stopped and due():
                # 这个增量已经处理（文字已吐出去）；不再等后面的，流随之被关掉。
                # 收到 Stop 就不查了：这一轮已经完整（OpenAI 的用量在 Stop 之后单独一片），
                # 往后到点由「每个工具之前」与「每次调模型之前」两处接着管。
                return ("".join(text), [], "deadline", usage)
        calls = []
        for call_id in order:
            name = names.get(call_id) or ""
            if not name:
                continue
            calls.append(ToolCall(id=call_id, name=name, args=_args("".join(fragments.get(call_id, [])))))
        return (
            "".join(text),
            calls,
            ("tool_use" if calls and reason != "length" else reason),
            usage,
        )

    if due():
        return ("", [], "deadline", None)  # 还没发请求就到点了：不发
    try:
        turn = yield from consume()
    except ProviderError as exc:
        if due():
            # 出错时已经到点：请求的超时就等于剩余时间，模型一停住，读超时差不多正好落在截止时刻上。
            # 这是「到点」不是「模型故障」：已经写出来的文字与前面检索到的命中都要带着走。
            return ("".join(text), [], "deadline", usage)
        if is_overflow_error(str(exc)):
            return None
        raise
    if turn[2] == "length" and not turn[0] and not turn[1]:
        # length 且无文本无调用：撞窗的静默形态。之前它被当成正常
        # end_turn 空转收场——一个字没答,安静结束。
        return None
    return turn


def _args(raw: str) -> dict[str, Any]:
    raw = raw.strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _is_error(body: str) -> bool:
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return False
    return isinstance(parsed, dict) and (parsed.get("ok") is False or parsed.get("found") is False)


# ── 引用白名单 ────────────────────────────────────────
def _citations(answer: str, harvest: Harvest) -> Iterator[Event]:
    """模型标的出处 → 对本轮真实检索记录。对不上的降级，不隐藏。"""
    seen: set[tuple[str, str | None]] = set()
    unsourced: list[str] = []
    for match in CITE.finditer(answer):
        basename = match.group(1).strip()
        section = (match.group(2) or "").strip() or None
        if basename not in harvest.provenance:
            marker = match.group(0)
            if marker not in unsourced:
                unsourced.append(marker)
            continue
        key = (basename, section)
        if key in seen:
            continue
        seen.add(key)
        yield CitationEvent(basename, section, harvest.provenance[basename])
    if unsourced:
        yield UnsourcedEvent(tuple(unsourced))


def _audit(
    conn: sqlite3.Connection,
    viewer: Viewer,
    harvest: Harvest,
    steps: int,
    stop: str,
    extra: Mapping[str, Any] | None = None,
) -> None:
    """留痕：谁在什么时候通过 agent 读了这个库。

    **没有问题正文，也没有回答正文**——会话是用户的私人草稿，审计回答的是另一个
    问题。命中的 basename 留着，因为「谁读过哪篇」正是这条审计存在的意义。

    ``extra`` 是调用方要并进 detail 的几个键（机器人带 open_id、会话类型）；与上面这几个键同名的
    **不覆盖**——这几个键是循环自己的事实，调用方改不了。
    """
    detail: dict[str, Any] = {
        "steps": steps,
        "stop": stop,
        "tools": sorted(set(harvest.tools_used)),
        "docs": sorted(harvest.provenance)[:50],
    }
    for key, value in (extra or {}).items():
        detail.setdefault(key, value)
    audit.record(
        conn,
        actor=viewer.user_id or "?",
        action="agent_ask",
        detail=detail,
    )
