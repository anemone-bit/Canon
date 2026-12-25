"""投递：把待发队列里到点的行发出去。每一轮（worker 一个 tick）：

1. 通知没生效（``notify.enabled``）→ 什么都不做。停过一阵再开，积压的摘要与告警已经过期，标 skipped 不发（``_stale``）；
2. 取到点的至多 50 行。其中**群里的待审**（``contribution_pending`` / ``proposal_pending``）先逐条复核，
   还剩 ``MERGE_FROM`` 条及以上就合成一条「N 条新的待审」发出（这批行同成同败），不够就逐条发；
3. 其余行逐条：渲染（同时复核）→ **先占 60 秒租约**（``outbox.lease``）→ 发 → **立刻**标记。先发后标，崩在中间
   不会丢；租约让「发成功了但记 ``sent`` 写失败」最坏只在 60 秒后重发一次，不是每个 tick 一次。
   租约写不进去（库被锁）就**不发**，留给下一轮，这一轮就此收手；
4. 每次真实发送计 1，发满 ``PER_TICK`` 次、或累计耗时超过 ``BUDGET_SECONDS`` 就停——剩下的留给下一轮，
   不许饿死 worker 里别的活（预处理、推送重试）。

只有通知机器人（``group``）这一个通道。

**记进 ``notification.error`` 的只有 ``str(LarkError)``（Lark 的 code + msg，或异常类型名），绝不带地址与密钥。**
"""

from __future__ import annotations

import datetime
import logging
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

from canon.core.audit import now_iso
from canon.notify import enabled, lark, outbox, render
from canon.notify.collect import MAX_AGE_HOURS, SKIP_CHANGED
from canon.notify.events import GROUP
from canon.notify.lark import LarkError, Transport

#: 一轮最多真实发送几次
PER_TICK = 3
#: 一轮投递的总耗时上限（秒）
BUDGET_SECONDS = 15.0
#: 群里待发的待审达到这个条数就合并成一张卡片
MERGE_FROM = 3
#: 一轮最多从队列里取多少行
FETCH = 50

#: 可以合并的待审通知
_REVIEW_KINDS = ("contribution_pending", "proposal_pending")

SKIP_NO_GROUP = "通知机器人没配"
SKIP_STALE = "已过期"
#: 测试消息发不出去的原因（没配）；告诉人去哪配：后台「系统设置」配通知机器人
_NOT_CONFIGURED = f"{SKIP_NO_GROUP}（在「系统设置」里配通知机器人）"

log = logging.getLogger("canon.notify")


def _hook(lark_settings: Any) -> tuple[str, str] | None:
    """通知机器人的 webhook：``(地址, 签名密钥)``；没配 → None。"""
    return (lark_settings.webhook, lark_settings.webhook_secret) if lark_settings.has_group else None


def _unroutable(lark_settings: Any, channel: str) -> str | None:
    """这一行现在发不出去的原因（没配）；能发返回 None。配置可能在入队之后变了。"""
    if channel == GROUP:
        return None if _hook(lark_settings) is not None else SKIP_NO_GROUP
    return f"不认识的通道：{channel}"


def _stale(row: outbox.Notification, now: datetime.datetime | None) -> bool:
    """摘要或告警，到点之后过了 ``MAX_AGE_HOURS`` 还没发出去：中间通知停过一阵，再发会被当成现在的事。

    待审的不看时间，渲染时按当前状态复核。从 ``next_try_at`` 算、不从 ``created_at`` 算：人用 ``retry`` 点名重发的，
    到点时刻是刚才，照发。
    """
    if row.kind != "digest" and not row.kind.startswith("alert_"):
        return False
    overdue = outbox.now_cst(now) - datetime.datetime.fromisoformat(row.next_try_at)
    return overdue > datetime.timedelta(hours=MAX_AGE_HOURS)


@dataclass(frozen=True, slots=True)
class _Ready:
    """渲染好、可以发的一行。"""

    row: outbox.Notification
    card: dict[str, Any]


class _Round:
    """一轮投递的状态：连接、配置、传输、时间、计数。"""

    def __init__(self, conn: sqlite3.Connection, settings: Any, transport: Transport | None, now, out: dict[str, int]):
        self.conn, self.settings, self.transport, self.now, self.out = conn, settings, transport, now, out
        self.lark = settings.lark
        #: 库写不动了（占租约或记「已发」失败）：这一轮不再往下发，免得每一条都卡一个 busy timeout
        self.stalled = False

    # ── 一行的归宿 ──────────────────────────────────────────────

    def skip(self, row: outbox.Notification, reason: str) -> None:
        outbox.mark_skipped(self.conn, row.id, reason)
        self.out["skipped"] += 1

    def fail(self, row: outbox.Notification, text: str) -> None:
        outbox.mark_error(self.conn, row.id, text, now=self.now)
        self.out["retry"] += 1

    def crashed(self, row: outbox.Notification, exc: Exception) -> None:
        """意外异常（不是 ``LarkError``）：记日志、只把类型名记进队列，继续下一条。"""
        log.exception("通知 #%s 出了意外：%s", row.id, type(exc).__name__)
        self.fail(row, type(exc).__name__)

    def lease(self, rows: list[outbox.Notification]) -> bool:
        """发之前占租约。写失败返回 False——**不发**，这些行原样留在队列里等下一轮。"""
        try:
            outbox.lease(self.conn, [r.id for r in rows], now=self.now)
        except sqlite3.Error as exc:
            log.warning("通知：占租约失败（%s），这一轮不发", type(exc).__name__)
            self.stalled = True
            return False
        return True

    def sent(self, row: outbox.Notification) -> bool:
        """记「已发」。写失败不抛：消息已经发出去了，租约会让这行 60 秒后才再被取到；返回 False 让调用方收手。"""
        try:
            outbox.mark_sent(self.conn, row.id, now=self.now)
        except sqlite3.Error as exc:
            log.warning("通知 #%s 已发出，但记「已发」失败（%s）：租约到期后会再发一次", row.id, type(exc).__name__)
            self.stalled = True
            return False
        return True

    # ── 复核与渲染 ──────────────────────────────────────────────

    def prepare(self, row: outbox.Notification) -> _Ready | None:
        """通道还在、没过期、渲染得出 → 可以发的 ``_Ready``；否则这一行已被标掉，返回 None。"""
        problem = _unroutable(self.lark, row.channel)
        if problem is None and _stale(row, self.now):
            problem = SKIP_STALE
        if problem:
            self.skip(row, problem)
            return None
        try:
            card = render.render(self.conn, self.settings, row)
        except Exception as exc:  # noqa: BLE001 —— 一行渲染出意外不连累别的行
            self.crashed(row, exc)
            return None
        if card is None:
            self.skip(row, SKIP_CHANGED)
            return None
        return _Ready(row, card)

    # ── 发 ──────────────────────────────────────────────────────

    def _transmit(self, card: dict[str, Any]) -> None:
        url, secret = _hook(self.lark)  # prepare 已确认配了
        lark.send_webhook(url, card, secret=secret, transport=self.transport)

    def send_one(self, ready: _Ready) -> bool:
        """发一行。返回 True（真实发过一次请求，占一个名额与预算）；租约没占上、没发请求 → False。"""
        if not self.lease([ready.row]):
            return False
        try:
            self._transmit(ready.card)
        except LarkError as exc:
            self.fail(ready.row, str(exc))
        except Exception as exc:  # noqa: BLE001
            self.crashed(ready.row, exc)
        else:
            self.out["sent"] += 1  # 消息已经出去了，记没记上另说
            self.sent(ready.row)
        return True

    def deliver_row(self, row: outbox.Notification) -> bool:
        """复核 + 渲染 + 发一行。复核没过 / 没配 → 已标掉、没发请求，返回 False（不占名额也不占预算）。"""
        ready = self.prepare(row)
        return ready is not None and self.send_one(ready)

    def send_batch(self, batch: list[_Ready]) -> bool:
        """合成一条「N 条新的待审」发出；成功全标 sent，失败各自 ``mark_error``（同成同败）。"""
        rows = [r.row for r in batch]
        if not self.lease(rows):
            return False
        try:
            card = render.render_batch(self.settings, rows)
            url, secret = _hook(self.lark)
            lark.send_webhook(url, card, secret=secret, transport=self.transport)
        except LarkError as exc:
            for row in rows:
                self.fail(row, str(exc))
        except Exception as exc:  # noqa: BLE001
            log.exception("通知合并卡片出了意外：%s", type(exc).__name__)
            for row in rows:
                self.fail(row, type(exc).__name__)
        else:
            self.out["sent"] += len(rows)
            for row in rows:
                if not self.sent(row):  # 库写不动了：余下的不再逐条去试，它们都占着租约
                    break
        return True


def run(
    conn: sqlite3.Connection,
    settings: Any,
    *,
    transport: Transport | None = None,
    now=None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, int]:
    """投一轮。返回 ``{"sent": 发出去的行数, "retry": 这一轮没发成的行数（含这次失败后进了 failed 的）, "skipped": 标成 skipped 的行数}``。

    ``now`` 是注入的 ``datetime``（None = 此刻的北京时间），``clock`` 量一轮的耗时（测试注入）。
    """
    out = {"sent": 0, "retry": 0, "skipped": 0}
    if not enabled(settings)[0]:
        return out
    due = outbox.due(conn, now=now, limit=FETCH)
    if not due:
        return out
    started = clock()
    rnd = _Round(conn, settings, transport, now, out)

    reviews = [r for r in due if r.channel == GROUP and r.kind in _REVIEW_KINDS]
    others = [r for r in due if not (r.channel == GROUP and r.kind in _REVIEW_KINDS)]

    # 待审先于别的（它们是别人在等的事），先逐条复核；剩下够数就合成一条，不够就逐条发
    ready = [x for x in map(rnd.prepare, reviews) if x is not None]
    tasks: list[Callable[[], bool]] = (
        [partial(rnd.send_batch, ready)] if len(ready) >= MERGE_FROM else [partial(rnd.send_one, r) for r in ready]
    )
    tasks += [partial(rnd.deliver_row, row) for row in others]

    sends = 0
    for task in tasks:
        if not task():
            if rnd.stalled:
                break
            continue
        sends += 1
        if rnd.stalled or sends >= PER_TICK or clock() - started > BUDGET_SECONDS:
            break
    return out


def _test_card(settings: Any, actor: str = "") -> dict[str, Any]:
    lines = ["这是一条测试消息：收到它，说明通知机器人的 Lark 配置可用。", f"时间：{now_iso()}"]
    if actor:  # 测试消息不能匿名：群里的人得看得出是谁发起的
        lines.append(f"由 {actor} 触发")
    return lark.card(
        "测试消息",
        lines,
        url=getattr(settings, "public_url", "") or "",
        button="打开知识库",
        color="turquoise",
    )


def send_test(settings: Any, *, transport: Transport | None = None, actor: str = "") -> None:
    """直接往通知机器人发一条「测试消息」卡片，**不进 ``notification`` 表**。

    没配通知机器人抛 ``ValueError``（中文原因）；Lark 报错 / 连不上抛 ``LarkError``。
    ``actor`` 是触发这次测试的人（用户名；命令行传 ``cli``），写进卡片的「由 … 触发」一行；不给就没有这一行。
    """
    lark_settings = getattr(settings, "lark", None)
    hook = None if lark_settings is None else _hook(lark_settings)
    if hook is None:
        raise ValueError(_NOT_CONFIGURED)
    lark.send_webhook(hook[0], _test_card(settings, actor), secret=hook[1], transport=transport)
