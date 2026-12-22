"""Anthropic Messages API 适配器。

与 OpenAI 兼容那条的三处形状差异，都在这里被抹平：

1. **system 是顶层参数**，不是 messages 里的一条；
2. 工具结果是 user 消息里的 ``tool_result`` 块，不是独立的 ``role: "tool"``；
3. 流式事件是有类型的（``content_block_start`` / ``_delta`` / ``message_delta``），
   工具 id 在 block start 上给全，不像兼容端点那样要按 index 拼——所以这里按
   block index 记一下就够，没有 id 缺失的问题。
"""

from __future__ import annotations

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
    missing_sdk,
    provider_error,
)
from canon.core.config import LlmSettings

_STOP = {
    "end_turn": "end_turn",
    "stop_sequence": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "length",
    "refusal": "end_turn",
}

MAX_TOKENS = 16000


class AnthropicProvider:
    def __init__(
        self, settings: LlmSettings, *, timeout: float = 120.0, max_retries: int = 2
    ) -> None:
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover —— 缺可选依赖
            raise missing_sdk("anthropic", "llm") from exc
        self._settings = settings
        kwargs: dict[str, Any] = {
            "api_key": settings.api_key,
            "timeout": timeout,
            "max_retries": max_retries,
        }
        if settings.base_url:
            kwargs["base_url"] = settings.base_url
        self._client = anthropic.Anthropic(**kwargs)

    def stream(
        self,
        *,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[Any],
        timeout: float | None = None,
    ) -> Iterator[Delta]:
        kwargs: dict[str, Any] = {
            "model": self._settings.model,
            "max_tokens": MAX_TOKENS,
            "system": system,
            "messages": _wire(messages),
        }
        if tools:
            kwargs["tools"] = [t.as_anthropic() for t in tools]
        if timeout is not None:
            kwargs["timeout"] = timeout  # 这一次请求的超时；没给就是构造时的那个
        blocks: dict[int, str] = {}
        stopped = False
        # 先在 except 里造好、出了 except 再抛：__cause__ 与 __context__ 都是空的，
        # 上游异常（可能带着密钥回显）不会跟着异常链进日志。
        err: ProviderError | None = None
        # 给了 timeout 就同时是总时长上限（SDK 的超时只管每次读，慢吞吞的流会把它刷新）。
        cap = RequestCap(timeout)
        try:
            with self._client.messages.stream(**kwargs) as stream:
                with cap.watching(stream):
                    for event in stream:
                        for delta in _deltas(event, blocks):
                            if isinstance(delta, Stop):
                                stopped = True
                            yield delta
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001 —— 一切都翻成 ProviderError
            err = provider_error("模型请求失败", exc, api_key=self._settings.api_key)
        if cap.fired:
            # 是我们掐的：读的那头报什么错都不重要。已经收到 Stop 的话这一轮是完整的，别改成错误。
            err = None if stopped else ProviderError(CUT_MESSAGE, kind="timeout")
        if err is not None:
            raise err from None
        if not stopped:
            yield Stop("end_turn")


def _deltas(event: Any, blocks: dict[int, str]) -> Iterator[Delta]:
    kind = getattr(event, "type", "")
    if kind == "content_block_start":
        block = getattr(event, "content_block", None)
        if getattr(block, "type", "") == "tool_use":
            index = int(getattr(event, "index", 0))
            blocks[index] = block.id
            yield ToolCallStart(id=block.id, name=block.name)
        return
    if kind == "content_block_delta":
        delta = getattr(event, "delta", None)
        dtype = getattr(delta, "type", "")
        if dtype == "text_delta":
            text = getattr(delta, "text", "")
            if text:
                yield TextDelta(text)
        elif dtype == "input_json_delta":
            fragment = getattr(delta, "partial_json", "")
            if fragment:
                index = int(getattr(event, "index", 0))
                yield ToolCallArgsDelta(id=blocks.get(index, f"call_{index}"), fragment=fragment)
        return
    if kind == "message_delta":
        reason = getattr(getattr(event, "delta", None), "stop_reason", None)
        if reason:
            yield Stop(_STOP.get(reason, "end_turn"))


def _wire(messages: Sequence[Message]) -> list[dict[str, Any]]:
    """归一化消息 → Anthropic 的块结构。

    连续的 ``tool`` 结果要合进**同一条 user 消息**：拆成多条会悄悄教模型别再并行
    调工具，下一轮它就开始一个一个来了。
    """
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "tool":
            block = {"type": "tool_result", "tool_use_id": m.tool_call_id, "content": m.content}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
            continue
        if m.role == "assistant" and m.tool_calls:
            content: list[dict[str, Any]] = []
            if m.content:
                content.append({"type": "text", "text": m.content})
            content.extend(
                {"type": "tool_use", "id": c.id, "name": c.name, "input": c.args}
                for c in m.tool_calls
            )
            out.append({"role": "assistant", "content": content})
            continue
        out.append({"role": m.role, "content": m.content})
    return out
