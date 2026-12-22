"""模型层。

一个 Protocol 加两个适配器。`chat.py` 看不到任何厂商细节——它只认 `Delta` 那四种。

两个 SDK 都是**可选依赖**（`pip install 'canon[llm]'`）。基础安装仍然是十个
运行期依赖：一个没配模型的部署是完整可用的阅读端，不该为了它多背两棵依赖树。
所以 import 一律推迟到适配器构造的那一刻，缺包时给的是一句「装哪个 extra」，
不是 ImportError 堆栈。
"""

from canon.agent.llm.base import (
    Delta,
    LLMProvider,
    Message,
    ProviderError,
    Stop,
    TextDelta,
    ToolCallArgsDelta,
    ToolCallStart,
    provider_for,
)

__all__ = [
    "Delta",
    "LLMProvider",
    "Message",
    "ProviderError",
    "Stop",
    "TextDelta",
    "ToolCallArgsDelta",
    "ToolCallStart",
    "provider_for",
]
