"""Lark 通知。

通知是事件流水的**读者**，不是写路径的一部分：贡献、提案、落库的代码一行不改，``collect`` 按游标去读
``contribution_event`` 与 ``audit`` 里新增的行，复核当前状态后写进 ``notification`` 表（待发队列）。

只依赖 core / identity / writeback 的读函数，与 ``writeback`` 平级。这个文件刻意不 import 子模块——
``canon.notify.collect`` 要 ``from canon.notify import enabled``，子模块再被这里拉进来就成了环。
"""

from __future__ import annotations

from typing import Any

#: ``enabled`` 第二项里可能出现的取值，**固定**：启动自检的提示与写回总览里的 ``notify.missing`` 都照这几个词说话
MISSING_WRITEBACK = "写回未开启"
MISSING_PUBLIC_URL = "CANON_PUBLIC_URL"
MISSING_LARK = "Lark 通道"


def enabled(settings: Any) -> tuple[bool, list[str]]:
    """通知生效 = 写回开着 ∧ 配了 ``CANON_PUBLIC_URL`` ∧ 配了通知机器人（Lark 群 webhook）。

    返回 ``(生效?, 缺的东西)``，缺的按上面三项的顺序列。``settings`` 可以是 None 或不完整的对象
    （调用方各有各的 settings 形状），用 ``getattr`` 取，缺的一律当没有。

    - 写回没开：通知只覆盖写回事件，worker 也只在写回开着时才起；
    - 没有对外地址：worker 手里没有请求可推断地址，发出去的消息没有链接，价值很低。
    """
    missing: list[str] = []
    if not getattr(settings, "writeback_enabled", False):
        missing.append(MISSING_WRITEBACK)
    if not getattr(settings, "public_url", ""):
        missing.append(MISSING_PUBLIC_URL)
    if getattr(settings, "lark", None) is None:
        missing.append(MISSING_LARK)
    return (not missing, missing)
