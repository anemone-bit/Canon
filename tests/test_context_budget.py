"""上下文预算的纯函数面：预估、桩、预算执行、溢出判定、校准。


不碰数据库、不碰 provider——那些在 test_chat_loop / test_llm_adapters 里。
"""

from __future__ import annotations

import json

from canon.agent.context_budget import (
    DEFAULT_KEEP_RECENT_TOKENS,
    Calibration,
    enforce_budget,
    estimate_message,
    estimate_messages,
    estimate_tokens,
    is_overflow_error,
    is_stub,
    stub_body,
)
from canon.agent.llm.base import Message, ToolCall


# ── 预估 ───────────────────────────────────────────────


def test_estimate_tokens_counts_cjk_conservatively():
    assert estimate_tokens("") == 0
    # 中文按一字一 token：DeepSeek/Qwen 实际约 0.6–0.7，取 1.0 宁早压不晚压
    assert estimate_tokens("四个汉字") == 4
    assert estimate_tokens("abcdefgh") == 2  # ASCII 通行近似 4 字符/token
    assert estimate_tokens("汉字abcd") == 3  # 2 汉字 + 1


def test_estimate_message_counts_content_and_tool_call_args():
    small = estimate_message(Message("user", "问"))
    bigger = estimate_message(
        Message(
            "assistant",
            "问",
            (ToolCall("a", "get_doc", {"basename": "x" * 60}),),
        )
    )
    assert bigger > small


def test_estimate_messages_is_a_plain_sum():
    msgs = [Message("user", "问"), Message("assistant", "答")]
    assert estimate_messages(msgs) == estimate_message(msgs[0]) + estimate_message(msgs[1])


# ── 桩 ─────────────────────────────────────────────────


def test_stub_body_is_self_describing_and_marked():
    body = stub_body("get_doc", {"basename": "crm-库表结构"}, was_chars=4321)
    d = json.loads(body)
    assert d["compressed"] is True
    assert d["tool"] == "get_doc"
    assert d["args"] == {"basename": "crm-库表结构"}
    assert d["was_chars"] == 4321
    assert "重新调用" in d["note"]
    assert is_stub(body)
    assert not is_stub('{"docs": 9}')
    assert not is_stub("不是 json 的正文")


def test_stub_body_leaves_unknown_fields_out_honestly():
    d = json.loads(stub_body("search_kb", {"query": "免息"}))
    assert "was_chars" not in d and "saw" not in d  # 记不全的键不出现,不是假装为 0


# ── enforce_budget ─────────────────────────────────────


def _tool_thread(old_text: str, new_text: str) -> list[Message]:
    return [
        Message("user", "问一下表结构"),
        Message("assistant", "", (ToolCall("t1", "get_doc", {"basename": "老"}),)),
        Message("tool", old_text, tool_call_id="t1", name="get_doc"),
        Message("assistant", "", (ToolCall("t2", "get_doc", {"basename": "新"}),)),
        Message("tool", new_text, tool_call_id="t2", name="get_doc"),
        Message("assistant", "答"),
    ]


def test_enforce_budget_stubs_oldest_tool_results_first():
    msgs = _tool_thread("旧结果" * 600, "新结果" * 600)
    assert estimate_messages(msgs) > 2000
    n = enforce_budget(msgs, threshold=2000, keep_recent=0)
    assert n == 1, "压最老一条(1800)就该回到阈值内"
    assert is_stub(msgs[2].content)
    assert not is_stub(msgs[4].content), "够低了就停,新的原样保留"
    # 桩里带着指针：模型知道该重新调用什么
    assert json.loads(msgs[2].content)["args"] == {"basename": "老"}
    assert estimate_messages(msgs) <= 2000


def test_enforce_budget_keeps_the_recent_window_verbatim():
    msgs = [Message("tool", "结果" * 400, tool_call_id="t1", name="get_doc")]
    n = enforce_budget(msgs, threshold=10, keep_recent=10_000)
    assert n == 0, "整条都在保底窗口内：没有可压的,返回 0 而不是硬压"
    assert not is_stub(msgs[0].content)


def test_enforce_budget_never_touches_user_or_assistant_text():
    msgs = [Message("user", "长问句" * 300), Message("assistant", "长回答" * 300)]
    assert enforce_budget(msgs, threshold=10, keep_recent=0) == 0
    assert msgs[0].content.startswith("长问句")
    assert msgs[1].content.startswith("长回答")


def test_enforce_budget_keeps_pairing_intact():
    msgs = _tool_thread("旧" * 900, "新" * 100)
    enforce_budget(msgs, threshold=200, keep_recent=0)
    # assistant 的 tool_calls 一字未动,tool 条目仍在原位——请求不会畸形
    assert msgs[1].tool_calls[0] == ToolCall("t1", "get_doc", {"basename": "老"})
    assert msgs[3].tool_calls[0] == ToolCall("t2", "get_doc", {"basename": "新"})
    assert [m.role for m in msgs] == ["user", "assistant", "tool", "assistant", "tool", "assistant"]


def test_enforce_budget_is_idempotent():
    msgs = _tool_thread("旧" * 900, "新" * 900)
    assert enforce_budget(msgs, threshold=200, keep_recent=0) >= 1
    assert enforce_budget(msgs, threshold=200, keep_recent=0) == 0, "已是桩的不再动"


def test_default_keep_recent_is_sane():
    assert DEFAULT_KEEP_RECENT_TOKENS == 16000


# ── 溢出判定 ───────────────────────────────────────────


def test_is_overflow_error_matches_the_compat_family():
    assert is_overflow_error(
        "Error code: 400 - This model's maximum context length is 65536 tokens."
    )
    assert is_overflow_error("request exceeds the context window of the model")
    assert is_overflow_error("context_length_exceeded")
    assert is_overflow_error("prompt is too long: 90000 tokens > 81920 maximum")


def test_throttling_is_not_overflow():
    """Bedrock 的限流文案长得像溢出——误判会一边限流一边压历史。"""
    assert not is_overflow_error(
        "ThrottlingException: Too many tokens, please wait before trying again"
    )
    assert not is_overflow_error("429 rate limit exceeded, too many requests")
    assert not is_overflow_error("网关 502")


# ── 校准 ───────────────────────────────────────────────


def test_calibration_learns_a_scale_from_consecutive_requests():
    c = Calibration()
    assert c.observe(100, 10) is None  # 第一条样本只立基线
    # 每段 provider 涨 100、估计涨 100（比例 1.0）；累计估计到 256 才应用
    assert c.observe(200, 100) is None
    assert c.observe(300, 100) is None  # 累计估计 200，还差一点
    assert c.observe(400, 100) == 1.0  # 累计估计 300 ≥ 256


def test_calibration_tracks_a_real_ratio():
    """DeepSeek/Qwen 对中文约 0.6 token/字——预估 1.0 偏保守,scale 应学到 <1。"""
    c = Calibration()
    c.observe(1000, 0)  # 基线
    assert c.observe(2000, 2000) == 0.5  # provider 涨 1000 / 估计涨 2000


def test_calibration_rejects_implausible_samples():
    """比例超界是 usage 口径问题不是分词差异——丢弃,且不污染累计值。"""
    c = Calibration()
    c.observe(100, 0)
    assert c.observe(10_000, 100) is None  # 比例 99 > 3.0，丢弃（基线仍被推进）
    assert c.observe(10_100, 100) is None  # 比例 1.0，累计估计 100 < 256
    assert c.observe(10_200, 100) is None
    assert c.observe(10_300, 100) == 1.0  # 累计估计 300 ≥ 256，比例一直是 1.0


def test_calibration_clamps_the_scale():
    c = Calibration()
    c.observe(1000, 0)
    # 单段比例 0.3 可信（在 [0.3, 3.0] 内），但学出的 scale 夹到下限 0.5——
    # 不允许把预估放大两倍以上
    assert c.observe(1300, 1000) == 0.5
