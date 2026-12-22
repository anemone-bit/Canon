"""OpenAI 兼容端点：DeepSeek / Qwen / vLLM / 各种网关。

默认走这条。用官方 `openai` SDK 而不是自己拿 httpx 拼 wire 协议——流式增量里
tool 参数是分片到达的 JSON 字符串，拼接与容错自己写最容易出难查的 bug。

即便如此，**分片的归属**仍然得自己处理，这是这个协议里唯一的坑：
第一片带 `id` 与 `function.name`，后续片**只带 `index`**，`id` 是空的。
所以以 `index` 为键记住 id，后续片按 index 找回去。兼容端点在这件事上参差不齐
（有的每片都给 id，有的连 index 都省），两种都得能接住。
"""

from __future__ import annotations

import time
from collections.abc import Iterator, Sequence
from typing import Any

from canon.agent.llm.base import (
    CUT_MESSAGE,
    Delta,
    Message,
    ProviderError,
    RequestCap,
    Stop,
    TextDelta,
    ToolCallArgsDelta,
    ToolCallStart,
    UsageDelta,
    missing_sdk,
    provider_error,
)
from canon.core.config import LlmSettings

#: 进程内记住「哪些端点不认 stream_options」，不再每请求都白撞一次 400。
#: 按端点记（键是去掉末尾斜杠的 base_url）：后台能改接入地址之后，甲端点不认不该连累乙端点。
#: 拿不到 usage 只是没了校准样本，不影响对话。
_NO_STREAM_OPTIONS: set[str] = set()

#: 兼容端点回的 finish_reason → 我们那三种
_STOP = {
    "stop": "end_turn",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "length": "length",
    "content_filter": "end_turn",
}


class OpenAICompatProvider:
    def __init__(
        self, settings: LlmSettings, *, timeout: float = 120.0, max_retries: int = 2
    ) -> None:
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover —— 缺可选依赖
            raise missing_sdk("openai", "llm") from exc
        self._settings = settings
        self._client = OpenAI(
            api_key=settings.api_key,
            base_url=settings.base_url,
            # 工具循环里一轮可能跑很久，但单次请求不该无限等；重试交给 SDK。
            # 默认值给聊天与预处理用；管理页的「测试」传短超时、不重试。
            timeout=timeout,
            max_retries=max_retries,
        )

    def stream(
        self,
        *,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[Any],
        timeout: float | None = None,
    ) -> Iterator[Delta]:
        payload = [{"role": "system", "content": system}, *(_wire(m) for m in messages)]
        kwargs: dict[str, Any] = {
            "model": self._settings.model,
            "messages": payload,
            "stream": True,
        }
        if tools:
            kwargs["tools"] = [t.as_openai() for t in tools]
        if timeout is not None:
            kwargs["timeout"] = timeout  # 这一次请求的超时；没给就是构造时的那个
        key = self._settings.api_key
        started = time.monotonic()
        # 先在 except 里造好、出了 except 再抛：这样 __cause__ 与 __context__ 都是空的，
        # 上游异常（可能带着密钥回显）不会跟着异常链进日志。
        err: ProviderError | None = None
        try:
            chunks = self._create(kwargs)
        except Exception as exc:  # noqa: BLE001 —— 一切都翻成 ProviderError
            err = provider_error("模型请求失败", exc, api_key=key)
        if err is not None:
            raise err from None

        ids: dict[int, str] = {}
        stopped = False
        # 给了 timeout 就同时是总时长上限（SDK 的超时只管每次读，keep-alive 会把它刷新）；
        # 建连、发请求已经花掉的时间算在里面。
        cap = RequestCap(None if timeout is None else timeout - (time.monotonic() - started))
        with cap.watching(chunks):
            try:
                for chunk in chunks:
                    usage = getattr(chunk, "usage", None)
                    if usage is not None:
                        prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
                        completion = int(getattr(usage, "completion_tokens", 0) or 0)
                        if prompt or completion:
                            yield UsageDelta(prompt, completion)
                    for delta in _deltas(chunk, ids):
                        if isinstance(delta, Stop):
                            stopped = True
                        yield delta
            except ProviderError:
                raise
            except Exception as exc:  # noqa: BLE001
                err = provider_error("模型流中断", exc, api_key=key)
        if cap.fired:
            # 是我们掐的：读的那头报什么错（或悄悄读完了）都不重要。已经收到 Stop 的话这一轮是完整的，
            # 被掐掉的只是随后的用量片，别把完整的回答改成错误。
            err = None if stopped else ProviderError(CUT_MESSAGE, kind="timeout")
        if err is not None:
            raise err from None
        if not stopped:
            # 有的兼容端点最后一片不给 finish_reason。循环需要一个明确的收尾，
            # 否则它分不清「说完了」和「流断了」——给一个 end_turn 兜住。
            yield Stop("end_turn")

    def _create(self, kwargs: dict[str, Any]) -> Any:
        """带 stream_options 发请求；端点不认就去掉重发一次。

        include_usage 不开，流式协议根本不回 usage——校准就没有样本。
        不认 stream_options 的端点（部分网关 / 旧 vLLM）会 400，报错文本里
        带着参数名；探测到就进程内降级，代价是这一端点永远没有校准样本。
        降级只记在这个端点上，别的端点照常带。
        """
        endpoint = (self._settings.base_url or "").rstrip("/")
        if endpoint not in _NO_STREAM_OPTIONS:
            kwargs = {**kwargs, "stream_options": {"include_usage": True}}
        try:
            return self._client.chat.completions.create(**kwargs)
        except Exception as exc:  # noqa: BLE001 —— 文本嗅探靠它
            if endpoint in _NO_STREAM_OPTIONS or "stream_options" not in str(exc):
                raise
            _NO_STREAM_OPTIONS.add(endpoint)
            kwargs.pop("stream_options", None)
            return self._client.chat.completions.create(**kwargs)


def _deltas(chunk: Any, ids: dict[int, str]) -> Iterator[Delta]:
    choices = getattr(chunk, "choices", None) or []
    if not choices:
        return
    choice = choices[0]
    delta = getattr(choice, "delta", None)
    if delta is not None:
        text = getattr(delta, "content", None)
        if text:
            yield TextDelta(text)
        for call in getattr(delta, "tool_calls", None) or []:
            yield from _tool_call(call, ids)
    reason = getattr(choice, "finish_reason", None)
    if reason:
        yield Stop(_STOP.get(reason, "end_turn"))


def _tool_call(call: Any, ids: dict[int, str]) -> Iterator[Delta]:
    index = getattr(call, "index", None)
    index = 0 if index is None else int(index)
    fn = getattr(call, "function", None)
    raw_id = getattr(call, "id", None)
    name = getattr(fn, "name", None) if fn is not None else None

    if name:
        # 一个新工具调用开始了。id 缺失就按 index 造一个——它只在这一轮内部
        # 用来把分片归拢到一起，不需要跨请求稳定。
        call_id = raw_id or f"call_{index}"
        ids[index] = call_id
        yield ToolCallStart(id=call_id, name=name)
    elif raw_id and index not in ids:
        ids[index] = raw_id

    args = getattr(fn, "arguments", None) if fn is not None else None
    if args:
        yield ToolCallArgsDelta(id=ids.get(index, raw_id or f"call_{index}"), fragment=args)


def _wire(m: Message) -> dict[str, Any]:
    if m.role == "tool":
        return {"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content}
    if m.role == "assistant" and m.tool_calls:
        import json

        return {
            "role": "assistant",
            "content": m.content or None,
            "tool_calls": [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": json.dumps(c.args, ensure_ascii=False)},
                }
                for c in m.tool_calls
            ],
        }
    return {"role": m.role, "content": m.content}
