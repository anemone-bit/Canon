"""agent 的上下文预算。

三件事，全部与 provider、数据库无关——循环（chat.py）只在这里拿工具：

1. **预估**：CJK 一字一 token 的保守估计。预估的职责只是「在差不多
   对的时机触发压缩」，误差由校准吸收。
2. **压缩**：最老的 tool 结果换成指针桩。不做 LLM 摘要——本仓工具
   结果全部确定性可再生（rebuild 本来就是指针重跑），摘要会把可复核的原文
   变成不可复核的转述，而转述进不了引用白名单。
3. **溢出判定与校准**：识别「上下文窗口满」的报错与限流误报；
   从相邻请求的真实 usage 反推预估缩放系数。
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from dataclasses import replace

from canon.agent.llm.base import Message

#: 回答预留：窗口减掉它才是历史可占用的阈值。不暴露配置——要留多少与窗口
#: 大小无关，是回答本身的体量决定的（WeKnora settings.go 的口径）。
REPLY_RESERVE_TOKENS = 8192

#: 压缩后保底保留的近期对话预算。
DEFAULT_KEEP_RECENT_TOKENS = 16_000

#: keep_recent 的上限 = 可用窗口 / 4：压完要离阈值足够远，否则一两条大结果
#: 又触发，白压（WeKnora settings.go Normalize 的论证，照抄）。
KEEP_RECENT_QUOTA = 4

# 每条消息的固定开销（角色名、tool_call_id、wire 包装）。
_PER_MESSAGE_OVERHEAD = 8

_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff]")


# ── 预估 ───────────────────────────────────────────────


def estimate_tokens(text: str) -> int:
    """CJK 一字一 token，其余四字符一 token。

    中文在 DeepSeek / Qwen 的分词下约 0.6–0.7 字/token，按 1.0 算偏保守——
    宁可早压，不可晚压。不引 tiktoken：它是 OpenAI 系词表，对这些模型同样
    不准，还多一个依赖。
    """
    if not text:
        return 0
    cjk = len(_CJK.findall(text))
    return cjk + math.ceil((len(text) - cjk) / 4)


def estimate_message(message: Message) -> int:
    tokens = _PER_MESSAGE_OVERHEAD + estimate_tokens(message.content)
    tokens += estimate_tokens(message.name) + estimate_tokens(message.tool_call_id)
    for call in message.tool_calls:
        tokens += estimate_tokens(call.name)
        tokens += estimate_tokens(json.dumps(call.args, ensure_ascii=False))
        tokens += 4
    return tokens


def estimate_messages(messages: Sequence[Message]) -> int:
    return sum(estimate_message(m) for m in messages)


# ── 桩与预算执行 ───────────────────────────────────────


def stub_body(
    name: str,
    args: dict,
    *,
    was_chars: int | None = None,
    saw: Sequence[str] | None = None,
) -> str:
    """指针桩：不摘要、不转述，只说「这里曾有一个结果、想看请重新调用」。

    ``was_chars`` / ``saw`` 记不全就别出现（诚实缺省），不要假装为 0。
    """
    payload: dict = {
        "compressed": True,
        "tool": name,
        "args": args,
        "note": "早期工具结果已压缩。需要引用或细看请重新调用该工具。",
    }
    if was_chars is not None:
        payload["was_chars"] = was_chars
    if saw is not None:
        payload["saw"] = list(saw)
    return json.dumps(payload, ensure_ascii=False)


def is_stub(content: str) -> bool:
    """这条 tool 正文是不是已经压过——压过的不再动。"""
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return False
    return isinstance(parsed, dict) and parsed.get("compressed") is True


def _args_for(messages: Sequence[Message], index: int) -> dict:
    """从前面 assistant 的 tool_calls 里按 tool_call_id 找回参数。"""
    call_id = messages[index].tool_call_id
    for m in messages[:index]:
        if m.role == "assistant":
            for call in m.tool_calls:
                if call.id == call_id:
                    return call.args
    return {}


def enforce_budget(
    messages: list[Message],
    *,
    threshold: int,
    keep_recent: int,
    scale: float = 1.0,
    force: bool = False,
) -> int:
    """把最老的 tool 结果逐条换成桩，直到预估 ≤ 阈值。返回压了几条。

    - 只动 ``tool`` 消息的 ``content``，不删消息——assistant 的 tool_calls 与
      结果的配对不能动，动了请求就畸形。``user`` / ``assistant`` 文本永不压。
    - 保底窗口（``keep_recent``）内的近期消息不动：整段都在窗口内还超阈值
      时返回 0（没有可压的），调用方停止而不是循环压。
    - ``force=True`` 是溢出修复模式：修复不是策略，跳过「已达标」的
      早退，至少压一条试试——WeKnora 的口径：Enabled 关着也允许修复性压缩。
    """
    if not force and estimate_messages(messages) * scale <= threshold:
        return 0
    # 保底窗口：从尾部往前找「装得下的后缀」（est ≤ keep_recent 的最长后缀），
    # 后缀整体保护；把窗口挤爆的那条自己算窗口外、可压。
    if keep_recent <= 0:
        compress_end = len(messages)  # 零窗口：全部可压
    else:
        compress_end = 0  # 全部都装得下：没有可压的
        acc = 0
        for i in range(len(messages) - 1, -1, -1):
            cost = estimate_message(messages[i])
            if acc + cost > keep_recent:
                compress_end = i + 1
                break
            acc += cost
    stubbed = 0
    for i in range(compress_end):
        if estimate_messages(messages) * scale <= threshold and not force:
            break
        m = messages[i]
        if m.role != "tool" or is_stub(m.content):
            continue
        messages[i] = replace(
            m,
            content=stub_body(
                m.name or "", _args_for(messages, i), was_chars=len(m.content)
            ),
        )
        stubbed += 1
        if force:
            break  # 修复只求「变小一点再试一次」，不是压到达标
    return stubbed


# ── 溢出判定 ───────────────────────────────────────────

# 模式清单改编自 WeKnora compaction/overflow.go 的 OpenAI 兼容家族（有实测来源；MIT，版权声明见
# THIRD_PARTY_NOTICES.md）。不做穷举——识别不了的上限错误走 ProviderError 的普通降级，只是少了自动恢复。
_OVERFLOW_RE = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"prompt is too long",
        r"exceeds the context window",
        r"exceeds (the )?(model'?s )?maximum context length",
        r"maximum context length is \d+",
        r"maximum prompt length is \d+",
        r"reduce the length of the messages",
        r"context[_ ]length[_ ]exceeded",
        r"context window exceeds limit",
        r"input length should be in the range",
        r"too many tokens",
        r"token limit exceeded",
    )
)
# 提到 token 数但其实在说别的：Bedrock 限流文案长得像溢出，
# 误判会一边被限流一边压历史。
_NON_OVERFLOW_RE = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (r"throttling", r"rate limit", r"too many requests", r"service unavailable")
)


def is_overflow_error(text: str) -> bool:
    for p in _NON_OVERFLOW_RE:
        if p.search(text):
            return False
    return any(p.search(text) for p in _OVERFLOW_RE)


# ── 校准 ───────────────────────────────────────────────


class Calibration:
    """从相邻两次请求的真实 usage 反推「一个预估 token 值多少 provider token」。

    相邻请求共享前缀（系统提示、工具表、更早的消息），所以 prompt_tokens 的
    增量 ÷ 被追加消息的预估增量就是纯对话的换算比。样本纪律照 WeKnora
    calibration.go：比例出界是 usage 口径问题不是分词差异，丢弃；累计估计
    不到 256 不应用（几十 token 的样本主要是每条开销，说明不了分词）。
    """

    MIN_RATIO = 0.3
    MAX_RATIO = 3.0
    MIN_SAMPLE_TOKENS = 256
    MIN_SCALE = 0.5
    MAX_SCALE = 2.0

    def __init__(self) -> None:
        self.scale = 1.0
        self._provider = 0.0
        self._estimated = 0.0
        self._prev_prompt = 0

    def observe(self, prompt_tokens: int, appended_est: int) -> float | None:
        """记一档样本，返回更新后的 scale（没更新返回 None）。

        ``prompt_tokens`` 是这次请求的真实值；``appended_est`` 是**上一次有
        usage 的请求以来追加的消息**的预估量（未乘 scale）。
        """
        new_scale = None
        if self._prev_prompt and prompt_tokens > self._prev_prompt and appended_est > 0:
            counted = prompt_tokens - self._prev_prompt
            ratio = counted / appended_est
            if self.MIN_RATIO <= ratio <= self.MAX_RATIO:
                self._provider += counted
                self._estimated += appended_est
                if self._estimated >= self.MIN_SAMPLE_TOKENS:
                    self.scale = min(
                        max(self._provider / self._estimated, self.MIN_SCALE),
                        self.MAX_SCALE,
                    )
                    new_scale = self.scale
        self._prev_prompt = prompt_tokens
        return new_scale
