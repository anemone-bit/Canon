"""试一次模型配置（系统设置搬到后台，任务 5）：管理页的「测试」按钮背后。

发一个最小的请求——系统提示词「只回复 ok。」、一条用户消息「ping」、不带工具——
收到任何一个增量就算通，立刻停止读流（不为一个测试多花 token 与时间）。
失败不抛：归类好的 ``ProviderError`` 变成 ``ProbeResult``，调用方按 ``kind`` 给提示。
报错文本已经在适配器层脱敏，这里原样带出去。
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from canon.agent.llm.base import LLMProvider, Message, ProviderError, provider_for
from canon.core.config import LlmSettings


@dataclass(frozen=True, slots=True)
class ProbeResult:
    ok: bool
    kind: str | None = None  # 失败时：auth / rejected / unreachable / timeout / other
    status: int | None = None  # 上游的 HTTP 状态码（有就带）
    reason: str = ""  # 失败时的一句话（已脱敏）
    ms: int = 0
    model: str = ""  # 成功时：试的是哪个模型


def probe(
    llm: LlmSettings, *, provider: LLMProvider | None = None, timeout: float = 15.0
) -> ProbeResult:
    """用 ``llm`` 发一次最小请求。``provider`` 给了就用它（测试注入），否则现建一个：
    短超时、不重试——「测试」要在 ``timeout`` 秒内有个结论，不能让 SDK 悄悄重试几轮。"""
    started = time.monotonic()

    def elapsed() -> int:
        return int((time.monotonic() - started) * 1000)

    try:
        if provider is None:
            provider = provider_for(llm, timeout=timeout, max_retries=0)
        stream = provider.stream(
            system="只回复 ok。", messages=[Message("user", "ping")], tools=[]
        )
        try:
            next(stream, None)  # 第一个增量到了就够；没有增量也不算错（请求本身成功了）
        finally:
            close = getattr(stream, "close", None)
            if close is not None:
                close()  # 关掉生成器：适配器里的 with / 连接随之释放
    except ProviderError as exc:
        return ProbeResult(False, exc.kind, exc.status, str(exc), elapsed())
    return ProbeResult(True, ms=elapsed(), model=llm.model)
