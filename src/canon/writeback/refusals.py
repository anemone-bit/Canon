"""写侧 MCP 工具的拒绝 ``code`` 词表。

接入的客户端按结构化的 ``code`` 分情况处理拒绝，不必去认 ``reason`` 里的中文。六个写侧工具
（``write_kb`` / ``submit_contribution`` / ``propose_edit`` / ``review_contribution`` / ``update_todo`` /
``review_proposal``）返回失败时一律带一个 ``code``，取值只能是 ``CODES`` 里的。

**这是对外契约**：只许加，不许改名或删除。

注意区分两个名字：``ContributionError.code`` 是 HTTP 状态码（整数，Web API 用），
而这里的 ``code`` 是字符串，挂在异常上时叫 ``kind``，两者互不替代。
"""

from __future__ import annotations

from typing import Any, TypeVar

#: 全部 code
CODES: frozenset[str] = frozenset(
    {
        # 全部六个工具都可能回
        "writeback_off",
        "not_ready",
        "unauthenticated",
        "invalid",
        "forbidden",
        "error",
        # 权限与可见范围
        "read_only_token",
        "no_write_grant",
        "not_found",
        "rate_limited",
        # 贡献 / 待修复 / 提案的状态
        "wrong_status",
        "claimed_by_other",
        "not_claimer",
        "not_reviewer",
        "landing_busy",
        "claim_fresh",
        "target_gone",
        "no_draft",
        "stale_draft",
        # 提案
        "wrong_tool",
        "links_blocked",
        "committed_cannot_reject",
        "pending_push",
        "publish_failed",
        # 引擎落库（write_kb 原有，扩到别的工具）
        "rejected",
        "conflict",
        "push_conflict",
        "busy",
        # 技能区（list_skills / skill_package）：站点关了技能区
        "skills_off",
    }
)

_E = TypeVar("_E", bound=BaseException)


def _check(code: str) -> str:
    # 词表之外的 code 是编程错误：让它在测试里就炸，别把 skill 不认识的值发出去
    if code not in CODES:
        raise KeyError(f"未知的拒绝 code：{code!r}（词表见 refusals.CODES）")
    return code


def refuse(code: str, reason: str, *, key: str = "ok", **extra: Any) -> dict[str, Any]:
    """MCP 工具的拒绝返回：``{key: False, "code": code, "reason": reason, **extra}``。

    ``key`` 是各工具自己的成败键（多数是 ``ok``，``propose_edit`` 等用 ``accepted``）。
    """
    return {key: False, "code": _check(code), "reason": reason, **extra}


def tag(exc: _E, code: str) -> _E:
    """给异常实例挂上拒绝 code（``exc.kind``）并原样返回，方便 ``raise tag(PermissionError(..), "x")``。"""
    exc.kind = _check(code)  # type: ignore[attr-defined]
    return exc


def code_of(exc: BaseException, default: str) -> str:
    """异常上的拒绝 code：挂过 ``kind`` 用它，没挂过用 ``default``。"""
    return getattr(exc, "kind", None) or default
