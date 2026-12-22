"""机器人功能生效没有、缺什么。

生效 = 开关开 ∧ 主密钥合法 ∧ 配了模型。传进来的 ``settings`` 应当是叠加了后台设置之后的（模型、开关每次现取）：
开关是系统设置里「机器人问答」那一组的，环境变量 ``CANON_LARK_BOTS_ENABLED`` 只是后台没存过时的初始值。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from canon.core.appconfig import secret_store_ready

if TYPE_CHECKING:
    from canon.core.config import Settings
    from canon.larkbot.store import Bot


@dataclass(frozen=True, slots=True)
class State:
    switch_on: bool
    secret_ready: bool
    llm_ready: bool

    @property
    def runnable(self) -> bool:
        """起不起连接线程：不需要模型（没配模型时连接照常，提问时回「问答暂时不可用」）。"""
        return self.switch_on and self.secret_ready

    @property
    def enabled(self) -> bool:
        """「生效」：能连、也能答。"""
        return self.runnable and self.llm_ready

    @property
    def missing(self) -> tuple[str, ...]:
        return tuple(
            text
            for ok, text in (
                (self.switch_on, "「机器人问答」开关（系统设置里打开）"),
                (self.secret_ready, "主密钥 CANON_SECRET_KEY"),
                (self.llm_ready, "问答模型"),
            )
            if not ok
        )


def state(settings: Settings) -> State:
    return State(
        switch_on=settings.lark_bots_enabled,
        secret_ready=secret_store_ready(settings),
        llm_ready=settings.llm is not None,
    )


def banner(settings: Settings, bots: Sequence[Bot]) -> str:
    """启动日志那一句。只有机器人名，没有任何密钥。"""
    current = state(settings)
    if not current.enabled:
        return f"Lark 机器人：没生效（缺 {'、'.join(current.missing)}）"
    names = [b.name for b in bots if b.enabled]
    return f"Lark 机器人：已生效，启用 {len(names)} 个" + (f"（{'、'.join(names)}）" if names else "")
