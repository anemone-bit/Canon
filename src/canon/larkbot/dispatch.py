"""分流：一条事件 → 入队的任务，或卡片回调当场的应答。

**在事件循环线程里同步跑，所以不碰网络、不碰库、不调模型**——只有内存里的判断（去重、限流、会话、队列）。
回执的 3 秒限制就靠这一条。要回 Lark 一句话，往 ``Runtime.says`` 里放一个 ``Say``，由 worker 去发；
要问模型，往 ``Runtime.asks`` 里放一个 ``Ask``（会话的压缩 ``Compact`` 也进这个队列）。

**``Dispatcher.handle`` 永不抛**：任何异常（畸形事件、意料之外的 bug）都只记一笔类型名、当作没收到。
日志里只有机器人名与事件类型 / 异常的类型名，没有问题的文字（U6）；事件类型是对方给的，不合规矩的写成 ``?``。

私聊直接往下走；**群里**多两道闸，且都只看内存（``Runtime.bot()`` 的快照、``Runtime.chat_allowed()`` 的快照）：
没 @ 本机器人的什么都不说；机器人没开群聊 → 回「只支持私聊」；这个群还没开通 → 入队一个 ``NotePending``（同一个群
10 分钟一次）由 say 线程去记名单、回一句；两道都过了才同私聊走同一条路（提示都挂在那条消息下面，会话按群分）。
卡片按钮里带的 ``g`` 只挑提示语、认会话，不授予任何东西。
"""

from __future__ import annotations

import json
import logging
import queue
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from canon.larkbot import report
from canon.larkbot.cards import HINTS
from canon.larkbot.sessions import key as session_key

if TYPE_CHECKING:
    from canon.larkbot.runtime import Runtime

log = logging.getLogger(__name__)

#: 提问队列的上限（满了回「排队的人有点多」）
ASK_QUEUE = 40
#: 「回一句 / 发表单」队列的上限（满了直接丢）
SAY_QUEUE = 200
#: 一问最多多少个字（去掉 @ 占位符、首尾空白之后）
QUESTION_MAX = 4000
#: 消息的 ``create_time`` 早于现在多少秒就不答（停机期间攒下的重推）
STALE_SECONDS = 600

NEW = ("新会话", "/new", "/reset")
HELP = ("帮助", "/help")
REPORT = ("报告缺陷", "/report")
STOP = ("停止", "/stop")
COMPACT = ("压缩", "/compact")
#: 被动提示：同一个会话同一种提示 10 分钟最多一次。指令的回复（新会话、用法、没开通报告、停止、压缩）每次都回，不在这里
THROTTLED = frozenset({"p2p_only", "chat_pending", "text_only", "too_long", "busy", "rate", "queue_full", "form_failed"})
#: 被动提示里属于「群」的那两种（机器人没开群聊、这个群没开通）：不分谁在问，按群节流。其余的是说给某个人听的
#: （还在查、问太快、太长、只看得懂文字……），群里按（群, 人）节流，A 收到了不影响 B 也收到
GROUP_HINTS = frozenset({"p2p_only", "chat_pending"})

_NEW = frozenset(word.casefold() for word in NEW)
_HELP = frozenset(word.casefold() for word in HELP)
_REPORT = frozenset(word.casefold() for word in REPORT)
_STOP = frozenset(word.casefold() for word in STOP)
_COMPACT = frozenset(word.casefold() for word in COMPACT)

_MESSAGE = "im.message.receive_v1"
_CARD = "card.action.trigger"
_MENU = "application.bot.menu_v6"
#: 写进日志的事件类型只许是这个样子（与 ``wire`` 同一条规矩）
_EVENT_TYPE = re.compile(r"[A-Za-z0-9_.\-]{1,64}")


# ── 队列里的任务 ──
@dataclass(frozen=True, slots=True)
class Ask:
    """一问。``text`` 是问题原文，不进 ``repr``（U6）。``chat_type``：``"p2p"`` | ``"group"``。"""

    bot_id: int
    open_id: str
    union_id: str
    chat_id: str
    chat_type: str
    message_id: str
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Say:
    """回一句。``hint`` 是 ``cards.HINTS`` 的键，``"usage"`` 例外：它不在 ``HINTS`` 里，帮助随机器人的设置变，
    由 ``answer.run_say`` 按这个机器人现拼（``cards.usage_text``）；``chat_id`` 非空发到会话，否则发给 ``open_id``；
    ``reply_to`` 非空 = 用「回复」挂在那条消息下。"""

    bot_id: int
    hint: str
    chat_id: str = ""
    open_id: str = ""
    reply_to: str = ""


@dataclass(frozen=True, slots=True)
class OpenForm:
    """发报告表单。``card_message_id`` 为 ``""`` = 针对最近一次回答。"""

    bot_id: int
    open_id: str
    chat_id: str
    chat_type: str
    card_message_id: str = ""


@dataclass(frozen=True, slots=True)
class FillNames:
    """补取一个机器人名下还空着的名字：没有姓名的使用者的姓名，再加群名还空着的群的群名（``answer.fill_names``，say 线程里做；两样每轮各最多 ``store.NAME_FILL_BATCH`` 个）。"""

    bot_id: int


@dataclass(frozen=True, slots=True)
class NotePending:
    """群里有人 @ 了机器人、这个群还没开通：记一行 ``pending``，再在那条消息下回一句「还没开通」。"""

    bot_id: int
    chat_id: str
    open_id: str
    reply_to: str


@dataclass(frozen=True, slots=True)
class Compact:
    """把一个会话较早的几轮压成摘要（``compact.run_compact``）。和提问走同一个队列，但不经过限流器。

    ``scope`` 是会话键里的群（私聊是 ``""``）；``manual`` = 使用者自己要压的，做完回一句（自动的不出声）；
    ``chat_id`` / ``reply_to`` 是手动时回话发到哪（``chat_id`` 空 = 按 ``open_id`` 发；``reply_to`` 非空 = 挂在那条消息下）。"""

    bot_id: int
    open_id: str
    scope: str = ""
    manual: bool = False
    chat_id: str = ""
    reply_to: str = ""


# ── 取字段的小工具：对方给的东西什么形状都可能 ──


def _str(value: Any) -> str:
    """非空字符串原样给，别的一律当没有。"""
    return value if isinstance(value, str) and value else ""


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _is_group_flag(value: Any) -> bool:
    """回答卡按钮 value 里的 ``g``：群里的卡带 ``1``（别的写法 ``True`` / ``"1"`` / ``"true"`` 也认）。"""
    return value in (True, 1, "1", "true")


def _millis(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _type_of(event: Any) -> str:
    """给日志用的事件类型：合规才原样给，否则 ``?``。不抛。"""
    kind = _dict(_dict(event).get("header")).get("event_type")
    return kind if isinstance(kind, str) and _EVENT_TYPE.fullmatch(kind) else "?"


def _toast(text: str) -> dict[str, Any]:
    return {"toast": {"type": "info", "content": text}}


def post_text(content: dict[str, Any]) -> str:
    """富文本里的文字：标题一行 + 每段里带 ``text`` 的节点依次拼，段间换行（空段留一个空行）。

    读 ``content``（段落的列表），不读 ``content_v2``；代码块节点也带 ``text``，所以代码会一起拼进来。
    没有文字的节点（图片、@ 人）、不是列表的段落、不是字符串的 ``text`` 一律略过；一个字都没有就是 ``""``（或只有空白）。
    """
    lines: list[str] = []
    title = content.get("title")
    if isinstance(title, str) and title.strip():
        lines.append(title)
    paragraphs = content.get("content")
    for paragraph in paragraphs if isinstance(paragraphs, list) else []:
        if not isinstance(paragraph, list):
            continue
        lines.append("".join(node["text"] for node in paragraph if isinstance(node, dict) and isinstance(node.get("text"), str)))
    return "\n".join(lines)


def _content(message: dict[str, Any]) -> dict[str, Any] | None:
    """``message.content``：实测是 JSON **字符串**（给了对象也认）；读不出对象就是 ``None``。"""
    raw = message.get("content")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            return None
    return raw if isinstance(raw, dict) else None


def _text_of(message_type: str, message: dict[str, Any]) -> str | None:
    """文字消息的文字；``None`` = 不是文字（别的类型、读不出来、富文本里一个字都没有）。"""
    if message_type not in ("text", "post"):
        return None
    content = _content(message)
    if content is None:
        return None
    if message_type == "text":
        text = content.get("text")
        return text if isinstance(text, str) else None
    text = post_text(content)
    return text if text.strip() else None


def _mention_keys(message: dict[str, Any]) -> list[str]:
    """``mentions`` 里每个 ``key``（``@_user_1`` 这样的占位符），长的在前：``@_user_10`` 不能被 ``@_user_1`` 先削掉一截。"""
    mentions = message.get("mentions")
    keys = {m["key"] for m in mentions if isinstance(m, dict) and _str(m.get("key"))} if isinstance(mentions, list) else set()
    return sorted(keys, key=len, reverse=True)


def _mentions(message: dict[str, Any], open_id: str) -> bool:
    """``mentions`` 里有没有 ``id.open_id`` 恰好是 ``open_id``（机器人自己）的。残缺的条目略过。"""
    mentions = message.get("mentions")
    return isinstance(mentions, list) and any(
        isinstance(m, dict) and _dict(m.get("id")).get("open_id") == open_id for m in mentions
    )


class Dispatcher:
    def __init__(self, rt: Runtime, *, clock: Callable[[], float] = time.time) -> None:
        self.rt = rt
        self._clock = clock

    def handle(self, bot_id: int, event: dict[str, Any]) -> dict[str, Any] | None:
        """返回值是卡片回调的应答（回执里的 ``data``），别的事件回 ``None``。**永不抛。**"""
        try:
            return self._route(bot_id, event)
        except Exception as exc:  # noqa: BLE001 —— 一条事件的毛病不许传到连接上：回执照常，当没收到
            log.warning("机器人「%s」的事件分流出错：%s（事件 %s）", self._name(bot_id), type(exc).__name__, _type_of(event))
            return None

    def _name(self, bot_id: int) -> str:
        """日志里的机器人名（内存快照，不读库）。写日志的路上不许再出岔子：拿不到就用 id。"""
        try:
            bot = self.rt.bot(bot_id)
            return bot.name if bot is not None else str(bot_id)
        except Exception:  # noqa: BLE001
            return "?"

    def _route(self, bot_id: int, event: dict[str, Any]) -> dict[str, Any] | None:
        header = _dict(event).get("header")
        body = _dict(event).get("event")
        if not isinstance(header, dict) or not isinstance(body, dict):
            log.debug("机器人「%s」收到残缺的事件（%s），不理", self._name(bot_id), _type_of(event))
            return None
        kind = header.get("event_type")
        if kind == _MESSAGE:
            self._message(bot_id, header, body)
        elif kind == _CARD:
            return self._card(bot_id, header, body)
        elif kind == _MENU:
            self._menu(bot_id, header, body)
        else:
            log.debug("机器人「%s」收到不认识的事件类型 %s，不理", self._name(bot_id), _type_of(event))
        return None

    # ── 消息（私聊与群） ──
    def _message(self, bot_id: int, header: dict[str, Any], body: dict[str, Any]) -> None:
        rt = self.rt
        sender, message = body.get("sender"), body.get("message")
        if not isinstance(sender, dict) or not isinstance(message, dict):
            return
        # 1. 只理人发的、同一个租户的：事件头必须写明租户，发送者的租户与它一样（两边都缺也不放过：这道闸是挡外部租户的）
        tenant = _str(header.get("tenant_key"))
        if sender.get("sender_type") != "user" or not tenant or sender.get("tenant_key") != tenant:
            return
        ids = _dict(sender.get("sender_id"))
        open_id, message_id = _str(ids.get("open_id")), _str(message.get("message_id"))
        if not open_id or not message_id:
            return
        # 2. 去重（重推时 message_id 不变）；停机期间攒下的旧消息不答。时间读不出来就不拿它挡人
        if rt.dedupe.seen(bot_id, message_id):
            return
        created = _millis(message.get("create_time"))
        if created is not None and self._clock() - created / 1000 > STALE_SECONDS:
            return
        # 3. 私聊往下走；群里要过两道闸（只看内存），过了之后同一条路，区别只有：提示挂在这条消息下面、会话按群分
        chat_id, message_type, chat_type = _str(message.get("chat_id")), message.get("message_type"), message.get("chat_type")
        if chat_type not in ("p2p", "group") or not chat_id or not isinstance(message_type, str):
            return
        group = chat_type == "group"
        if group and not self._group_gates(bot_id, chat_id, open_id, message_id, message):
            return
        reply_to = message_id if group else ""
        scope = chat_id if group else ""  # 会话键里的群：私聊没有
        # 4. 只看得懂文字（文字、富文本）
        text = _text_of(message_type, message)
        if text is None:
            rt.say(bot_id, "text_only", chat_id=chat_id, reply_to=reply_to, person=open_id)
            return
        # 5. 去 @ 占位符、首尾空白
        for mention in _mention_keys(message):
            text = text.replace(mention, "")
        text = text.strip()
        if not text:
            rt.say(bot_id, "usage", chat_id=chat_id, reply_to=reply_to)
            return
        if len(text) > QUESTION_MAX:
            rt.say(bot_id, "too_long", chat_id=chat_id, reply_to=reply_to, person=open_id)
            return
        # 6. 指令：整条恰好等于，不分大小写
        word = text.casefold()
        if word in _NEW:
            rt.sessions.reset(session_key(bot_id, open_id, scope))  # 群里只清这个群里的，她的私聊会话还在
            rt.say(bot_id, "new_session", chat_id=chat_id, reply_to=reply_to)
            return
        if word in _HELP:
            rt.say(bot_id, "usage", chat_id=chat_id, reply_to=reply_to)
            return
        if word in _REPORT:
            if rt.base.writeback_enabled:
                self._queue_form(OpenForm(bot_id, open_id, chat_id, chat_type))  # 针对最近一次回答，不回话
            else:
                rt.say(bot_id, "no_report", chat_id=chat_id, reply_to=reply_to)
            return
        if word in _STOP:
            # 停的是这个人在途的那一问（不分私聊、群）；只在内存里记一下，答的那边下一个事件就看到
            rt.say(bot_id, self._stop(bot_id, open_id), chat_id=chat_id, reply_to=reply_to)
            return
        if word in _COMPACT:
            self._compact(bot_id, open_id, scope=scope, chat_id=chat_id, reply_to=reply_to)
            return
        # 7. 限流  8. 入队
        job = Ask(bot_id, open_id, _str(ids.get("union_id")), chat_id, chat_type, message_id, text)
        hint = rt.limiter.admit(bot_id, open_id)
        if hint is not None:
            rt.say(bot_id, hint, chat_id=chat_id, reply_to=reply_to, person=open_id)
            return
        try:
            rt.asks.put_nowait(job)
        except queue.Full:
            rt.limiter.leave(bot_id, open_id, refund=True)  # 没排上队：在途与记下的次数都退（只有真放进队列的才算一问）
            rt.say(bot_id, "queue_full", chat_id=chat_id, reply_to=reply_to, person=open_id)
        except Exception:
            rt.limiter.leave(bot_id, open_id, refund=True)  # 同上；在途不能留着，不然这个人从此「还在查」
            raise

    def _stop(self, bot_id: int, open_id: str) -> str:
        """「停止」：给这个人在途的那一问记上「停」，回该说的那句（``stopped`` / ``nothing_to_stop``）。
        没有在途就什么都不记——不留记号，下一问照常答。"""
        return "stopped" if self.rt.limiter.stop(bot_id, open_id) else "nothing_to_stop"

    def _compact(self, bot_id: int, open_id: str, *, scope: str = "", chat_id: str = "", reply_to: str = "") -> None:
        """「压缩」：会话里有上文就往提问队列放一个手动的 ``Compact``（不过限流器，做完由它自己回话）；
        没上文回「不用压缩」，队列满了回「排队的人有点多」。回话的去向与 ``Compact`` 带的一样（``chat_id`` 空 = 按 ``open_id``）。"""
        rt = self.rt
        if not rt.sessions.has_history(session_key(bot_id, open_id, scope)):
            rt.say(bot_id, "compact_none", chat_id=chat_id, open_id=open_id, reply_to=reply_to)
            return
        try:
            rt.asks.put_nowait(Compact(bot_id, open_id, scope=scope, manual=True, chat_id=chat_id, reply_to=reply_to))
        except queue.Full:
            rt.say(bot_id, "queue_full", chat_id=chat_id, open_id=open_id, reply_to=reply_to, person=open_id)

    def _group_gates(self, bot_id: int, chat_id: str, open_id: str, message_id: str, message: dict[str, Any]) -> bool:
        """群里的两道闸，只看内存：``True`` = 往下走。

        - 没 @ 本机器人（``mentions`` 里没有它的 open_id），或还不知道它自己的 open_id（认不出是不是 @ 了自己）→ 什么都不说；
        - 机器人没开群聊 → 回「只支持私聊」（受节流）；
        - 这个群还没开通 → 同一个群 10 分钟最多一次，入队 ``NotePending``，由 say 线程记名单、回一句。
        """
        rt = self.rt
        bot = rt.bot(bot_id)
        if bot is None or not bot.open_id or not _mentions(message, bot.open_id):
            return False
        if not bot.group_enabled:
            rt.say(bot_id, "p2p_only", chat_id=chat_id, reply_to=message_id)
            return False
        if not rt.chat_allowed(bot_id, chat_id):
            if rt.hints.allow(bot_id, chat_id, "chat_pending"):
                try:
                    rt.says.put_nowait(NotePending(bot_id, chat_id, open_id, message_id))
                except queue.Full:
                    log.debug("机器人「%s」的「回一句 / 发表单」队列满了，丢掉一条群待开通记录", self._name(bot_id))
            return False
        return True

    # ── 卡片回调 ──

    def _card(self, bot_id: int, header: dict[str, Any], body: dict[str, Any]) -> dict[str, Any] | None:
        rt = self.rt
        event_id = _str(header.get("event_id"))
        if not event_id or rt.dedupe.seen(bot_id, event_id):
            return None
        open_id = _str(_dict(body.get("operator")).get("open_id"))
        value = _dict(body.get("action")).get("value")
        if not open_id or not isinstance(value, dict):
            return None
        action = value.get("a")  # 按钮带的 value 是客户端送回来的，不可信：只认动作名这一个键
        if action == "new":
            # 与文字指令一致（互不串）：群回答卡（按钮带 ``g``）只清（机器人, 群, 人）这一个键，私聊卡只清私聊键。
            # ``g`` 是客户端送回来的、不可信，但它只在**这个人自己的**两个会话之间挑，篡改不授予任何东西
            chat_id = _str(_dict(body.get("context")).get("open_chat_id"))
            if _is_group_flag(value.get("g")):
                if chat_id:  # 认不出是哪个群就什么都不清，不去动私聊那一个
                    rt.sessions.reset(session_key(bot_id, open_id, chat_id))
            else:
                rt.sessions.reset(session_key(bot_id, open_id))
            return _toast(HINTS["new_session"])
        if action in ("report", "report_submit") and not rt.base.writeback_enabled:
            return _toast(HINTS["no_report"])
        if action == "report":
            return self._report_button(bot_id, open_id, body, value)
        if action == "report_submit":
            # 表单值在 ``action.form_value``（键是组件的 name）；表单卡自己的 message_id 在 ``context.open_message_id``
            form_value = _dict(_dict(body.get("action")).get("form_value"))
            return report.submit(rt, bot_id, open_id, _str(_dict(body.get("context")).get("open_message_id")), form_value)
        return None

    def _report_button(self, bot_id: int, open_id: str, body: dict[str, Any], value: dict[str, Any]) -> dict[str, Any]:
        """回答卡上的「报告缺陷」：发表单入队，当场回一句 toast。``g`` 是按钮自己带的（客户端送回来的，不可信）：
        只用来挑提示语、认会话（群里的会话按群分），不参与任何权限判断。"""
        context = _dict(body.get("context"))
        group = _is_group_flag(value.get("g"))
        job = OpenForm(
            bot_id,
            open_id,
            _str(context.get("open_chat_id")),
            "group" if group else "p2p",
            _str(context.get("open_message_id")),
        )
        if not self._queue_form(job):
            return _toast(HINTS["queue_full"])  # 队列满了：别许诺一张不会来的表单
        return _toast(HINTS["form_sent"] if group else HINTS["form_opened"])

    def _queue_form(self, job: OpenForm) -> bool:
        """把「发表单」放进「回一句 / 发表单」队列；满了丢掉、回 ``False``。只入队：发表单要请求 Lark，不在事件循环线程里做。"""
        try:
            self.rt.says.put_nowait(job)
        except queue.Full:
            log.debug("机器人「%s」的「回一句 / 发表单」队列满了，丢掉一张表单", self._name(job.bot_id))
            return False
        return True

    # ── 机器人菜单 ──

    def _menu(self, bot_id: int, header: dict[str, Any], body: dict[str, Any]) -> None:
        rt = self.rt
        event_id = _str(header.get("event_id"))
        if not event_id or rt.dedupe.seen(bot_id, event_id):
            return
        open_id = _str(_dict(_dict(body.get("operator")).get("operator_id")).get("open_id"))
        if not open_id:
            return
        action = body.get("event_key")
        if action == "new_session":
            rt.sessions.reset(session_key(bot_id, open_id))
            rt.say(bot_id, "new_session", open_id=open_id)  # 菜单事件没有 chat_id：按 open_id 发
        elif action == "report":
            if rt.base.writeback_enabled:
                self._queue_form(OpenForm(bot_id, open_id, "", "p2p"))  # 菜单事件没有 chat_id；针对最近一次回答
            else:
                rt.say(bot_id, "no_report", open_id=open_id)
        elif action == "stop":
            rt.say(bot_id, self._stop(bot_id, open_id), open_id=open_id)
        elif action == "compact":
            self._compact(bot_id, open_id)  # 菜单只在私聊里：压私聊的会话，回话按 open_id 发
        elif action == "help":
            rt.say(bot_id, "usage", open_id=open_id)
