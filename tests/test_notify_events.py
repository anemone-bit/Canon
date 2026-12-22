"""事件词表（任务 1）：流水行 → 通知。纯函数，一行一行钉死。通知只剩通知机器人（群）这一个去处。"""

from __future__ import annotations

import dataclasses

import pytest

from canon.notify import events
from canon.notify.events import GROUP, Target


def test_the_only_channel_is_the_group():
    assert GROUP == "group"
    assert not hasattr(events, "ADMIN") and not hasattr(events, "DM")
    assert not hasattr(Target, "channel") and not hasattr(Target, "recipient"), "没有收件人，也不分通道"


@pytest.mark.parametrize("action", ["submit", "reopen"])
def test_a_new_or_reopened_contribution_is_announced_to_the_group(action):
    assert events.for_contribution_event(action) == [Target(kind="contribution_pending", expect=("pending",))]


def test_audit_vocabulary_row_by_row():
    assert events.PROPOSAL_AUDIT_ACTIONS == ("proposal_submit",)
    assert events.SKILL_AUDIT_ACTIONS == ("skill_submit",)
    assert events.AUDIT_ACTIONS == ("proposal_submit", "skill_submit")
    assert events.for_audit("proposal_submit") == [Target(kind="proposal_pending", expect=("pending",))]
    assert events.for_audit("skill_submit") == [Target(kind="skill_pending", expect=("pending",))]


@pytest.mark.parametrize(
    "action",
    [
        # 贡献事件：处理结果、转待修复、认领到期，原来发私信，现在都不通知
        "adopt", "todo", "fix", "reject", "close", "expire",
        # 贡献事件：别的动作原本就不通知
        "withdraw", "claim", "release", "retriage", "triage_skipped", "triage_failed", "triage_done", "whatever", "",
    ],
)
def test_actions_that_used_to_be_direct_messages_notify_nobody(action):
    assert events.for_contribution_event(action) == []


@pytest.mark.parametrize(
    "action",
    [
        # 提案与技能的审核结果、技能上新 / 撤回：原来发私信，现在都不通知
        "proposal_approve", "proposal_reject", "skill_approve", "skill_reject", "skill_publish", "skill_yank",
        # 别的审计动作
        "proposal_merged", "proposal_push_failed", "direct_apply", "contribution_submit", "export", "login", "",
    ],
)
def test_audit_actions_that_used_to_be_direct_messages_notify_nobody(action):
    assert events.for_audit(action) == []


def test_every_kind_has_a_chinese_label():
    produced = {t.kind for a in ("submit", "reopen") for t in events.for_contribution_event(a)}
    produced |= {t.kind for a in events.AUDIT_ACTIONS for t in events.for_audit(a)}
    later = {"digest", "alert_readiness", "alert_push", "alert_sync"}
    assert (produced | later) == set(events.KIND_LABELS), "词表里没有为已下线的私信留名字"
    assert all(isinstance(v, str) and v for v in events.KIND_LABELS.values())
    assert all(any("一" <= ch <= "鿿" for ch in v) for v in events.KIND_LABELS.values()), "每个都是中文名"


def test_target_is_frozen_and_hashable():
    t = Target(kind="contribution_pending", expect=("pending",))
    assert {t}
    with pytest.raises(dataclasses.FrozenInstanceError):
        t.kind = "x"  # type: ignore[misc]
