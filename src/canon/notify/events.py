"""事件词表：哪种流水行 → 哪种通知。纯函数，不碰库，可穷举测试。

通知只有一个去处：通知机器人（一个群）。三种「有东西等人处理」的事件发进群：

| 流水行 | kind | 复核：对象当前状态必须在 |
|---|---|---|
| 贡献事件 submit / reopen | contribution_pending | pending |
| 审计 proposal_submit | proposal_pending | pending |
| 审计 skill_submit | skill_pending | pending |

其余动作（采纳、驳回、认领、过期、提案与技能的审核结果、技能上新 / 撤回……）不通知。

每日摘要（``digest``）与系统告警（``alert_*``）不来自流水，由 ``digest`` / ``alerts`` 模块直接入队，也发进这个群。
"""

from __future__ import annotations

from dataclasses import dataclass

GROUP = "group"

#: 每种 kind 的中文名（命令行 ``canon notify list`` 与测试用）。后四类不来自流水，由摘要与告警产生。
KIND_LABELS: dict[str, str] = {
    "contribution_pending": "新贡献待审",
    "proposal_pending": "新提案待审",
    "skill_pending": "新技能待审",
    "digest": "每日摘要",
    "alert_readiness": "写回就绪告警",
    "alert_push": "推送失败告警",
    "alert_sync": "定时同步告警",
}

#: 收集器要读的审计动作：提案一个、技能一个（技能的 detail 带 skill / version / version_id）
PROPOSAL_AUDIT_ACTIONS = ("proposal_submit",)
SKILL_AUDIT_ACTIONS = ("skill_submit",)
AUDIT_ACTIONS = PROPOSAL_AUDIT_ACTIONS + SKILL_AUDIT_ACTIONS


@dataclass(frozen=True, slots=True)
class Target:
    kind: str
    #: 复核：对象当前状态必须在这里面，否则标 skipped（刚提交就撤回、管理员直接落库……）
    expect: tuple[str, ...]


def for_contribution_event(action: str) -> list[Target]:
    """一行 ``contribution_event`` 的动作 → 该发的通知。"""
    if action in ("submit", "reopen"):
        return [Target("contribution_pending", ("pending",))]
    return []


def for_audit(action: str) -> list[Target]:
    """一行审计的动作 → 该发的通知。只认 ``AUDIT_ACTIONS``。"""
    if action == "proposal_submit":
        return [Target("proposal_pending", ("pending",))]
    if action == "skill_submit":
        return [Target("skill_pending", ("pending",))]
    return []
