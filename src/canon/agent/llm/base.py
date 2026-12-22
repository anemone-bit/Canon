"""provider 契约。

``chat.py`` 只认这五种 ``Delta``。两个适配器各自把厂商的流式增量归一到它们，
于是循环里没有一个 `if provider == ...`。

为什么归一化的粒度是「五种」而不是更细：循环真正需要知道的只有五件事——
又来了一段文本、开始了一个工具调用、工具参数又来了一片、这一轮用了多少
token（校准）、这一轮结束了。再细的东西（思考块、厂商私有字段）循环
用不上，放进来只会让两个适配器为了对齐彼此而互相迁就。
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from canon.core.config import LlmSettings


class ProviderError(RuntimeError):
    """模型那边出的任何问题。

    循环捕获它并降级（不白屏，把已经检索到的东西给出来），
    所以适配器里凡是网络、鉴权、限流、协议不认，一律翻成这个。

    ``status`` 是上游的 HTTP 状态码（有就带）；``kind`` 是归类：``auth``（密钥被拒）、
    ``rejected``（别的 4xx：模型名不对、被限流……）、``unreachable``（连不上）、
    ``timeout``（超时）、``other``。管理页的「测试」按它给出不同的提示。
    老写法 ``ProviderError("一句话")`` 照常能用，``kind`` 就是 ``other``。
    """

    def __init__(self, message: str, *, status: int | None = None, kind: str = "other") -> None:
        super().__init__(message)
        self.status = status
        self.kind = kind


def provider_error(prefix: str, exc: BaseException, *, api_key: str) -> ProviderError:
    """把上游抛出的异常翻成 ``ProviderError``，并保证文本里不带密钥。

    上游（尤其是 OpenAI 兼容网关）的报错常把请求里的密钥回显出来，这条文本会一路流到
    降级提示、预处理结果、管理页的测试结果里，所以在适配器这一层就脱敏，下游不必各自记得。
    401 / 403 连上游原文都不要——它回显的可能是密钥的片段（``sk-AD****0001``），
    换成一句固定的话。调用处写 ``raise provider_error(...) from None``，上游异常不进异常链。
    """
    raw = getattr(exc, "status_code", None)
    status = raw if isinstance(raw, int) and not isinstance(raw, bool) else None
    if status in (401, 403):
        return ProviderError(
            f"{prefix}：模型服务拒绝了密钥（HTTP {status}）", status=status, kind="auth"
        )
    text = str(exc)
    if api_key:
        text = text.replace(api_key, "***")
    names = " ".join(c.__name__ for c in type(exc).__mro__)
    if "Timeout" in names:
        kind = "timeout"
    elif "Connection" in names:
        kind = "unreachable"
    elif status is not None and 400 <= status < 500:
        kind = "rejected"
    else:
        kind = "other"
    return ProviderError(f"{prefix}：{text}", status=status, kind=kind)


#: 计时器掐断时抛出的 ``ProviderError`` 的文字。固定一句，不带上游的任何东西。
CUT_MESSAGE = "模型流中断：超过了整问的时限，已掐断连接"


def cut_stream(stream: Any) -> None:
    """把一个正被**另一个线程**读着的流立刻掐断。每一步各自吞异常（掐不掐得断都不能让计时器线程出事）。

    顺序要紧：先 ``shutdown`` 底下的 socket，再 ``close()``。Linux 上光 ``close()`` 叫不醒另一个线程里
    正在 ``poll`` 的读（要等到下一个字节到、或读超时），``shutdown`` 才叫得醒。socket 取自响应的
    ``extensions["network_stream"].get_extra_info("socket")``（httpx / httpcore 的公开扩展）；
    取不到就只做 ``close()``。
    """
    try:
        extensions = getattr(getattr(stream, "response", None), "extensions", None) or {}
        network = extensions.get("network_stream")
        sock = network.get_extra_info("socket") if network is not None else None
        if sock is not None:
            sock.shutdown(socket.SHUT_RDWR)
    except Exception:  # noqa: BLE001 —— 尽力而为
        pass
    try:
        stream.close()
    except Exception:  # noqa: BLE001
        pass


class RequestCap:
    """一次流式请求的**总时长**上限（``stream(timeout=)`` 的另一半）。

    SDK 的 timeout 是每一次**读**的超时：模型端在排队时一直发 SSE 注释（``: keep-alive``，SDK 把它吞了，
    读循环拿不到控制权），读超时就被这些字节不断刷新，一个请求能挂几十分钟。所以另起一个计时器：
    到点把流掐断，正在读的那一头就会报错出来。

    用法：``cap = RequestCap(剩余秒数)``，流建好之后 ``with cap.watching(stream): …读流…``，
    读完（或出错、或调用方不要了）就取消计时器并等它收干净——不留悬空线程。事后看 ``cap.fired``
    分清「是我们掐的」与「别的故障」。``seconds`` 为 ``None``（调用方没给时限）、或流没有 ``close()``
    （没法掐）：什么都不做，不起线程。
    """

    def __init__(self, seconds: float | None) -> None:
        self._seconds = seconds
        self._fired = threading.Event()

    @property
    def fired(self) -> bool:
        return self._fired.is_set()

    def _cut(self, stream: Any) -> None:
        self._fired.set()  # 先立旗，再掐：读的那一头一报错就能看到旗
        cut_stream(stream)

    @contextmanager
    def watching(self, stream: Any) -> Iterator[None]:
        if self._seconds is None or not callable(getattr(stream, "close", None)):
            yield
            return
        timer = threading.Timer(max(self._seconds, 0.0), self._cut, args=(stream,))
        timer.daemon = True
        timer.start()
        try:
            yield
        finally:
            timer.cancel()
            timer.join(2.0)  # 回调正在掐流的话，等它掐完


# ── 归一化后的流式增量 ──────────────────────────────────────


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class ToolCallStart:
    id: str
    name: str


@dataclass(frozen=True, slots=True)
class ToolCallArgsDelta:
    """工具参数是**分片到达的 JSON 字符串**，不是对象。拼接由循环负责。"""

    id: str
    fragment: str


@dataclass(frozen=True, slots=True)
class UsageDelta:
    """这次请求的真实用量。流式协议里通常只有末片带——能拿到就发。

    拿不到的适配器不发就是了：校准只是没有样本，循环照常。
    """

    prompt_tokens: int
    completion_tokens: int


@dataclass(frozen=True, slots=True)
class Stop:
    #: end_turn（说完了）/ tool_use（要调工具）/ length（撞 max_tokens）
    reason: str


Delta = TextDelta | ToolCallStart | ToolCallArgsDelta | UsageDelta | Stop


# ── 归一化后的消息 ──────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Message:
    """provider 无关的一条消息。

    ``role`` 只有三种：``user`` / ``assistant`` / ``tool``。
    ``tool`` 的 ``content`` 是**服务端刚跑出来的**工具结果——它从不来自客户端
    （客户端送来的历史里，tool 条目只有指针，正文一律重取）。
    """

    role: str
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = field(default_factory=tuple)
    tool_call_id: str = ""
    name: str = ""


@runtime_checkable
class LLMProvider(Protocol):
    def stream(
        self,
        *,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[Any],
        timeout: float | None = None,
    ) -> Iterator[Delta]:
        """跑一轮，把归一化后的增量吐出来。失败一律抛 ``ProviderError``。

        ``timeout`` 给了就是**这一次请求**的超时（秒），盖过构造时的那个；``None`` = 用构造时的。
        给了的话它同时是这一次请求的**总时长上限**：到点适配器把流掐断，抛 ``ProviderError(kind="timeout")``
        （见 ``RequestCap``）——不只是每次读的超时，模型端一直发 keep-alive 也拖不过它。
        """
        ...


def provider_for(
    settings: LlmSettings, *, timeout: float = 120.0, max_retries: int = 2
) -> LLMProvider:
    """按配置挑适配器。未知的 provider 名字要报得清楚，别让它变成 404 或超时。

    ``timeout`` / ``max_retries`` 给「测试」用：它要 15 秒内有个结论、不重试。
    """
    name = settings.provider.strip().lower()
    if name in ("openai", "openai_compat", "deepseek", "qwen", "compat"):
        from canon.agent.llm.openai_compat import OpenAICompatProvider

        return OpenAICompatProvider(settings, timeout=timeout, max_retries=max_retries)
    if name == "anthropic":
        from canon.agent.llm.anthropic import AnthropicProvider

        return AnthropicProvider(settings, timeout=timeout, max_retries=max_retries)
    raise ProviderError(
        f"不认识的接入方式 {settings.provider!r}；可选：openai（含 DeepSeek "
        f"等一切 OpenAI 兼容端点）或 anthropic"
    )


def missing_sdk(package: str, extra: str) -> ProviderError:
    return ProviderError(
        f"缺 {package} 包。装上 extra 再起服务：pip install 'canon[{extra}]'"
        f"（或 uv sync --extra {extra}）"
    )
