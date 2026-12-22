"""长连接探针：``python -m canon.larkbot.probe [--seconds 180] [--dump DIR] [--no-ack] [--card | --stream]``。

拿一个测试应用实连一次，看取地址、握手、心跳、收事件、回执是不是都通；上线前在部署环境里
跑一次验出网也用它。``--card``：收到第一条私聊后发卡片、原地改、再回一张表单卡，卡片回调的回执里
带 toast 与换卡。``--stream``：流式卡片（CardKit 卡片实体）实测——收到第一条私聊后发四张卡
（流式推进度与正文、几种收尾办法、IM PATCH 能不能改、重答时怎么清正文），收到第一条群消息后在群里回一张；见 ``StreamDemo``。
凭据**只从环境变量读**：

    LARK_PROBE_PLATFORM   lark（国际版，默认）/ feishu
    LARK_PROBE_APP_ID     应用的 App ID
    LARK_PROBE_APP_SECRET 应用的 App Secret

打印里没有 Secret，连接地址只打主机名（查询串里有连接凭证）；事件只打帧头与 ``event_type``，
不打消息内容。``--dump`` 把每个事件的 payload 原样写成 ``DIR/<序号>-<event_type>.json``——
目录放在仓库外，里面是真实的消息与身份，用完删。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from canon.core.appconfig import PLATFORMS
from canon.larkbot import cards, frames
from canon.larkbot.api import BotClient
from canon.larkbot.cards import BODY_ID, PROGRESS_ID, STREAMING_CONFIG
from canon.notify import lark

DEFAULT_PING_SECONDS = 120
#: 文件名里不许有的字符（Windows 最严）
_BAD_NAME_CHARS = str.maketrans({c: "_" for c in '<>:"/\\|?*'})

#: 卡片回调要拿回执换上的那张卡（一行字）
ONE_LINE_CARD: dict[str, Any] = {
    "schema": "2.0",
    "config": {"update_multi": True},
    "body": {"elements": [{"tag": "markdown", "content": "探针：已收到，这张卡是回执里换上的"}]},
}


def _say(*parts: Any) -> None:
    print(*parts, flush=True)


def fetch_endpoint(
    platform: str, app_id: str, secret: str, *, request: lark.Request | None = None
) -> tuple[str, dict[str, int]]:
    """取长连接地址：回 ``(连接地址, ClientConfig)``；Lark 不认 → ``LarkError``（带 code）。"""
    return BotClient(PLATFORMS[platform], app_id, secret, request=request).ws_endpoint()


def _parse(payload: bytes) -> tuple[str, dict[str, Any]]:
    """``(event_type, 解开的对象)``；解不开时类型是一句说明，对象是空的。"""
    try:
        obj = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return "(不是 JSON)", {}
    if not isinstance(obj, dict):
        return "(不是对象)", {}
    header = obj.get("header")
    if isinstance(header, dict) and header.get("event_type"):
        return str(header["event_type"]), obj
    event = obj.get("event")
    if isinstance(event, dict) and event.get("type"):  # 1.0 结构的事件
        return str(event["type"]), obj
    return str(obj.get("type") or "(没有 event_type)"), obj


def answer_card(text: str, *, shared: bool) -> dict[str, Any]:
    """「回答」样子的 JSON 2.0 卡：标题、一段带本站样式链接的 markdown、两个带回调 value 的按钮。"""
    card: dict[str, Any] = {
        "schema": "2.0",
        "header": {"title": {"tag": "plain_text", "content": "探针：回答卡"}, "template": "blue"},
        "body": {
            "elements": [
                {
                    "tag": "markdown",
                    "content": f"{text}\n\n**出处**：[退款审核流程](https://example.com/doc/%E9%80%80%E6%AC%BE%E5%AE%A1%E6%A0%B8#流程)",
                },
                {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "columns": [
                        {"tag": "column", "width": "auto", "elements": [_button("新会话", {"a": "new"}, "default")]},
                        {"tag": "column", "width": "auto", "elements": [_button("报告缺陷", {"a": "report"}, "default")]},
                    ],
                },
            ]
        },
    }
    if shared:
        card["config"] = {"update_multi": True}
    return card


def form_card() -> dict[str, Any]:
    """表单卡：一个下拉、一个带默认值的多行输入框、一个提交按钮。"""
    return {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": {"title": {"tag": "plain_text", "content": "探针：报告缺陷"}, "template": "orange"},
        "body": {
            "elements": [
                {
                    "tag": "form",
                    "name": "report_form",
                    "elements": [
                        {
                            "tag": "select_static",
                            "name": "kind",
                            "placeholder": {"tag": "plain_text", "content": "哪里不对"},
                            "options": [
                                {"text": {"tag": "plain_text", "content": "答错了"}, "value": "wrong"},
                                {"text": {"tag": "plain_text", "content": "库里没有"}, "value": "missing"},
                            ],
                        },
                        {
                            "tag": "input",
                            "name": "detail",
                            "input_type": "multiline_text",
                            "rows": 4,
                            "max_length": 1000,
                            "default_value": "这是默认填好的一段话，可以改",
                            "placeholder": {"tag": "plain_text", "content": "补充说明"},
                        },
                        {
                            "tag": "button",
                            "name": "submit",
                            "text": {"tag": "plain_text", "content": "提交"},
                            "type": "primary",
                            "form_action_type": "submit",
                            "behaviors": [{"type": "callback", "value": {"a": "report_submit"}}],
                        },
                    ],
                }
            ]
        },
    }


def _button(text: str, value: dict[str, str], kind: str) -> dict[str, Any]:
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": text},
        "type": kind,
        "behaviors": [{"type": "callback", "value": value}],
    }


class CardDemo:
    """``--card``：收到第一条私聊 → ①bot_info ②发一张**不带** update_multi 的回答卡、2 秒后原地改（看要不要
    update_multi）；改不了就再发一张带的、再改 ③回复一张表单卡。卡片回调 → 回执里带 toast 与换卡。

    Lark 的接口是同步的（urllib），放进线程里跑，收帧循环不被卡住（回执有 3 秒的限）。
    """

    def __init__(self, client: BotClient, *, delay: float = 2.0) -> None:
        self.client = client
        self.delay = delay
        self.started = False
        self.tasks: set[asyncio.Task[None]] = set()

    def on_payload(self, event_type: str, obj: dict[str, Any]) -> dict[str, Any] | None:
        """收到一个事件：回执里要带的 ``data``（没有就 ``None``）。"""
        if event_type == "card.action.trigger":
            return {"toast": {"type": "info", "content": "收到"}, "card": {"type": "raw", "data": ONE_LINE_CARD}}
        if event_type == "im.message.receive_v1" and not self.started:
            event = obj.get("event")
            msg = event.get("message") if isinstance(event, dict) else None
            if isinstance(msg, dict) and msg.get("chat_type") == "p2p" and msg.get("chat_id"):
                self.started = True
                task = asyncio.get_running_loop().create_task(self.run(str(msg["chat_id"]), str(msg.get("message_id") or "")))
                self.tasks.add(task)
                task.add_done_callback(self.tasks.discard)
        return None

    async def run(self, chat_id: str, message_id: str) -> None:
        c = self.client
        step = "bot_info"
        try:
            info = await asyncio.to_thread(c.bot_info)
            _say(f"[卡片] bot_info：open_id={info['open_id']} name={info['name']}")
            for shared in (False, True):
                step = f"发回答卡（update_multi={'有' if shared else '无'}）"
                mid = await asyncio.to_thread(c.send, chat_id, "chat_id", "interactive", answer_card("第一版正文", shared=shared))
                _say(f"[卡片] {step}：message_id={mid}")
                await asyncio.sleep(self.delay)
                step = f"原地更新（update_multi={'有' if shared else '无'}）"
                try:
                    await asyncio.to_thread(c.update_card, mid, answer_card(f"第二版正文：{self.delay:g} 秒后原地换的", shared=shared))
                except lark.LarkError as exc:
                    _say(f"[卡片] {step} 失败：code={exc.code}；{exc}")
                    continue
                _say(f"[卡片] {step} 成功")
                break
            step = "回复表单卡"
            fid = await asyncio.to_thread(c.reply, message_id, "interactive", form_card())
            _say(f"[卡片] {step}：message_id={fid}。去点按钮、填表单提交")
        except lark.LarkError as exc:
            _say(f"[卡片] {step} 失败：code={exc.code}；{exc}")
        except Exception as exc:  # noqa: BLE001 —— 探针：只报类型名，不报文本（文本里可能带地址）
            _say(f"[卡片] {step} 出错：{type(exc).__name__}")


# ── --stream：流式卡片（CardKit）实测 ──────────────────────────────────────

STREAM_TEXT = (
    "llm 目录放的是和大模型接入相关的文档，主要有三类：一是各家模型的接入说明，二是提示词的写法约定，"
    "三是调用限额与计费的口径。需要哪一类可以接着问。"
)
#: 可能被客户端自己认成链接的几种写法；推上去之前过真的 ``cards.sanitize``（本站 = example.com）
LINK_SAMPLES = "\n".join(
    [
        "下面每行是一种写法，看哪些能点（按设计只有第 9 行能点）：",
        "",
        "1. 裸域名：www.evil.com",
        "2. 反斜杠：https:\\\\evil.com",
        "3. 混合斜杠：https:/\\evil.com",
        "4. 无斜杠：https:evil.com",
        "5. 引用式定义：[r]: https://evil.com/ref 以及 [点这里][r]",
        "6. 普通外链：https://evil.com/plain",
        "7. Markdown 外链：[外链](https://evil.com/md)",
        "8. 邮箱：someone@evil.com",
        "9. 本站链接：[本站文档](https://example.com/doc/x)",
    ]
)
STREAM_OFF = {"config": {"streaming_mode": False}}


def live_card(name: str, progress: str, body: str) -> dict[str, Any]:
    """流式期间的卡：进度行与正文区两个 markdown 元素，各带 ``element_id``；``streaming_mode`` 开着。"""
    return {
        "schema": "2.0",
        "config": {"streaming_mode": True, "update_multi": True, "streaming_config": STREAMING_CONFIG},
        "header": {"title": {"tag": "plain_text", "content": f"探针：流式卡 {name}"}, "template": "blue"},
        "body": {
            "elements": [
                {"tag": "markdown", "content": progress, "element_id": PROGRESS_ID},
                {"tag": "markdown", "content": body, "element_id": BODY_ID},
            ]
        },
    }


def final_card(text: str) -> dict[str, Any]:
    """收尾时整张换上去的卡：「回答」样子（带两个按钮），``streaming_mode`` 关。"""
    card = answer_card(text, shared=True)
    card["config"] = {"update_multi": True, "streaming_mode": False}
    return card


def by_card_id(card_id: str) -> dict[str, Any]:
    """用卡片实体发消息时的 content。"""
    return {"type": "card", "data": {"card_id": card_id}}


class StreamDemo:
    """``--stream``：收到第一条私聊 → 依次发 A、B、C、D 四张卡；收到第一条群消息 → 在群里回一张。

    - A：建卡（正文区先试空串，被拒就换一个空格）→ 用 card_id 发 → 进度行推两次 → 正文前缀递增推 6 次 →
      推一段非前缀的全文 → 推链接样本后停 ``pause`` 秒（流式期间看能不能点）→ 一步收尾（整卡替换；不行就两步）；
    - B：流式开着时用 IM 的 PATCH 换卡 → 关流式 → 再用 IM 的 PATCH 换卡（退路走不走得通）；
    - C：两步收尾，中间在关流式之后再推一次正文；
    - D：重答要用的「清正文、接着流式」——推空串、流式开着时整卡替换、替换之后再推；
    - 群：用 card_id **回复**那条消息 → 推三次 → 收尾；
    - 卡片回调：看 ``open_message_id`` 是不是这次发出去的某一张；回执只带 toast。

    每一步记进 ``results``（``{"step", "ok", "code"}``），跑完打印汇总。打印里只有步骤名、Lark 的 code 与 msg、
    id 的后 6 位；消息内容不打。Lark 的接口是同步的，放进线程里跑。
    """

    def __init__(self, client: BotClient, *, delay: float = 0.5, pause: float = 30.0) -> None:
        self.client = client
        self.delay = delay
        self.pause = pause
        self.p2p_started = False
        self.group_started = False
        self.tasks: set[asyncio.Task[None]] = set()
        self.results: list[dict[str, Any]] = []
        #: 这次发出去的卡：message_id → 名字
        self.sent: dict[str, str] = {}

    def on_payload(self, event_type: str, obj: dict[str, Any]) -> dict[str, Any] | None:
        event = obj.get("event")
        event = event if isinstance(event, dict) else {}
        if event_type == "card.action.trigger":
            context = event.get("context") if isinstance(event.get("context"), dict) else {}
            action = event.get("action") if isinstance(event.get("action"), dict) else {}
            mid = str(context.get("open_message_id") or "")
            name = self.sent.get(mid)
            _say(
                f"[流式] 回调：value={action.get('value')!r} open_message_id=…{mid[-6:]}，"
                + (f"是卡 {name}" if name else "对不上这次发出去的任何一张")
            )
            self.results.append({"step": f"回调（{name or '对不上'}）", "ok": name is not None, "code": 0})
            return {"toast": {"type": "info", "content": "收到"}}
        if event_type != "im.message.receive_v1":
            return None
        msg = event.get("message")
        if not isinstance(msg, dict) or not msg.get("chat_id"):
            return None
        if msg.get("chat_type") == "p2p" and not self.p2p_started:
            self.p2p_started = True
            self._spawn(self.run_p2p(str(msg["chat_id"])))
        elif msg.get("chat_type") == "group" and not self.group_started and msg.get("message_id"):
            self.group_started = True
            self._spawn(self.run_group(str(msg["message_id"])))
        return None

    def _spawn(self, coro: Any) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _try(self, step: str, fn: Callable[..., Any], *args: Any) -> tuple[bool, Any]:
        """跑一步、记一笔。``(成没成, 返回值)``；不抛。"""
        try:
            out = await asyncio.to_thread(fn, *args)
        except lark.LarkError as exc:
            _say(f"[流式] {step} 失败：code={exc.code}；{exc}")
            self.results.append({"step": step, "ok": False, "code": exc.code})
            return False, None
        except Exception as exc:  # noqa: BLE001 —— 探针：只报类型名，不报文本（文本里可能带地址）
            _say(f"[流式] {step} 出错：{type(exc).__name__}")
            self.results.append({"step": step, "ok": False, "code": None})
            return False, None
        _say(f"[流式] {step} 成功")
        self.results.append({"step": step, "ok": True, "code": 0})
        return True, out

    async def _open(self, name: str, send: Callable[[dict[str, Any]], str], how: str) -> tuple[str, str] | None:
        """建卡并发出去：``(card_id, message_id)``；哪一步不成回 ``None``。"""
        c = self.client
        ok, card_id = await self._try(f"{name} 建卡（正文区空串）", c.create_card, live_card(name, "正在查知识库…", ""))
        if not ok:
            ok, card_id = await self._try(f"{name} 建卡（正文区一个空格）", c.create_card, live_card(name, "正在查知识库…", " "))
            if not ok:
                return None
        ok, mid = await self._try(f"{name} 用 card_id {how}", send, by_card_id(card_id))
        if not ok:
            return None
        self.sent[mid] = name
        _say(f"[流式] {name}：message_id=…{mid[-6:]}")
        return card_id, mid

    async def _close(self, name: str, card_id: str, seq: Any, text: str) -> None:
        """一步收尾（整卡替换，卡里 ``streaming_mode`` 关）；不行就两步（先关流式，再整卡替换）。"""
        c = self.client
        ok, _ = await self._try(f"{name} 一步收尾（整卡替换，streaming_mode 关）", c.replace_card, card_id, final_card(text), next(seq))
        if not ok:
            await self._try(f"{name} 两步收尾：关流式", c.card_settings, card_id, STREAM_OFF, next(seq))
            await self._try(f"{name} 两步收尾：整卡替换", c.replace_card, card_id, final_card(text), next(seq))

    async def run_p2p(self, chat_id: str) -> None:
        def send(content: dict[str, Any]) -> str:
            return self.client.send(chat_id, "chat_id", "interactive", content)

        await self.card_a(send)
        await self.card_b(send)
        await self.card_c(send)
        await self.card_d(send)
        self.summary("私聊")

    async def card_a(self, send: Callable[[dict[str, Any]], str]) -> None:
        c = self.client
        opened = await self._open("A", send, "发私聊")
        if opened is None:
            return
        card_id, _mid = opened
        seq = _counter()
        await asyncio.sleep(self.delay)
        for text in ("正在查知识库… 检索 1 次", "正在写回答…（检索 2 次 · 读了 1 篇）"):
            await self._try("A 推进度行", c.stream_text, card_id, PROGRESS_ID, text, next(seq))
            await asyncio.sleep(self.delay)
        for i in range(1, 7):
            part = STREAM_TEXT[: len(STREAM_TEXT) * i // 6]
            await self._try(f"A 推正文（前缀递增 {i}/6）", c.stream_text, card_id, BODY_ID, part, next(seq))
            await asyncio.sleep(self.delay)
        await self._try("A 推正文（非前缀的全文）", c.stream_text, card_id, BODY_ID, "（改写过开头）" + STREAM_TEXT[10:], next(seq))
        await asyncio.sleep(self.delay * 4)
        links = cards.sanitize(LINK_SAMPLES, site="https://example.com")
        await self._try("A 推正文（链接样本，已净化）", c.stream_text, card_id, BODY_ID, links, next(seq))
        _say(f"[流式] A：停 {self.pause:g} 秒——现在看流式期间哪些能点、聊天列表上显示什么")
        await asyncio.sleep(self.pause)
        await self._close("A", card_id, seq, "A：一步收尾换上的回答卡\n\n" + links)

    async def card_b(self, send: Callable[[dict[str, Any]], str]) -> None:
        c = self.client
        opened = await self._open("B", send, "发私聊")
        if opened is None:
            return
        card_id, mid = opened
        seq = _counter()
        await self._try("B 推正文", c.stream_text, card_id, BODY_ID, "B：这一行是流式推上去的", next(seq))
        await asyncio.sleep(self.delay * 2)
        await self._try("B 流式开着时用 IM PATCH 换卡", c.update_card, mid, answer_card("B：流式开着时 IM PATCH 换上的", shared=True))
        await asyncio.sleep(self.delay * 2)
        await self._try("B 关流式", c.card_settings, card_id, STREAM_OFF, next(seq))
        await self._try("B 关流式后用 IM PATCH 换卡", c.update_card, mid, answer_card("B：关流式后 IM PATCH 换上的", shared=True))

    async def card_c(self, send: Callable[[dict[str, Any]], str]) -> None:
        c = self.client
        opened = await self._open("C", send, "发私聊")
        if opened is None:
            return
        card_id, _mid = opened
        seq = _counter()
        await self._try("C 推正文", c.stream_text, card_id, BODY_ID, "C：这一行是流式推上去的", next(seq))
        await asyncio.sleep(self.delay * 2)
        await self._try("C 两步收尾：关流式", c.card_settings, card_id, STREAM_OFF, next(seq))
        await self._try("C 关流式后再推正文", c.stream_text, card_id, BODY_ID, "C：关流式之后推的这一行", next(seq))
        await asyncio.sleep(self.delay * 2)
        await self._try("C 两步收尾：整卡替换", c.replace_card, card_id, final_card("C：两步收尾换上的回答卡"), next(seq))

    async def card_d(self, send: Callable[[dict[str, Any]], str]) -> None:
        """重答时要「把正文清空、接着流式」：量两种清法——推空串、流式开着时整卡替换——以及替换之后还能不能接着推。"""
        c = self.client
        opened = await self._open("D", send, "发私聊")
        if opened is None:
            return
        card_id, _mid = opened
        seq = _counter()
        await self._try("D 推正文", c.stream_text, card_id, BODY_ID, "D：第一遍写的这一段，等下要清掉", next(seq))
        await asyncio.sleep(self.delay * 2)
        await self._try("D 推空串清正文", c.stream_text, card_id, BODY_ID, "", next(seq))
        await asyncio.sleep(self.delay * 2)
        again = live_card("D", "对话太长，正在按新会话重答…", "")
        await self._try("D 流式开着时整卡替换（清正文）", c.replace_card, card_id, again, next(seq))
        await asyncio.sleep(self.delay * 2)
        await self._try("D 整卡替换后接着推正文", c.stream_text, card_id, BODY_ID, "D：重答写的这一段", next(seq))
        await asyncio.sleep(self.delay * 2)
        await self._close("D", card_id, seq, "D：收尾换上的回答卡")

    async def run_group(self, message_id: str) -> None:
        c = self.client

        def reply(content: dict[str, Any]) -> str:
            return c.reply(message_id, "interactive", content)

        opened = await self._open("群", reply, "回复群里那条")
        if opened is not None:
            card_id, _mid = opened
            seq = _counter()
            for i in range(1, 4):
                part = STREAM_TEXT[: len(STREAM_TEXT) * i // 3]
                await self._try(f"群 推正文（{i}/3）", c.stream_text, card_id, BODY_ID, part, next(seq))
                await asyncio.sleep(self.delay)
            await self._close("群", card_id, seq, "群：收尾换上的回答卡")
        self.summary("群")

    def summary(self, which: str) -> None:
        _say(f"[流式] {which}这一轮跑完。结果汇总（step / ok / code）：")
        _say(json.dumps(self.results, ensure_ascii=False))


def _counter() -> Any:
    """一张卡的 sequence：从 1 起逐次加一。"""
    n = 0
    while True:
        n += 1
        yield n


async def _pinger(ws: Any, service_id: int, interval: Callable[[], int], counts: dict[str, int]) -> None:
    while True:
        await ws.send(frames.encode(frames.ping(service_id)))
        counts["ping"] += 1
        _say(f"[心跳] 发出第 {counts['ping']} 次 ping")
        await asyncio.sleep(interval())


def _seconds(value: Any) -> int | None:
    """心跳间隔：正整数才认，其余 ``None``。"""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


async def listen(
    url: str,
    config: Mapping[str, Any],
    *,
    seconds: float,
    dump: Path | None,
    ack: bool,
    on_payload: Callable[[str, dict[str, Any]], dict[str, Any] | None] | None = None,
) -> int:
    """连上并收 ``seconds`` 秒：回退出码（0 通；2 握手被拒；3 连不上或中途断了）。

    ``on_payload(event_type, 解开的事件)`` 回的 dict 放进回执的 ``data``（``--card`` 用）。
    """
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed, InvalidStatus

    query = parse_qs(urlparse(url).query)
    service_id = int((query.get("service_id") or ["0"])[0] or 0)
    ping_every = [_seconds(config.get("PingInterval")) or DEFAULT_PING_SECONDS]
    try:
        ws = await connect(url, open_timeout=15)  # 不给 proxy：websockets 15+ 默认按 HTTPS_PROXY 等环境变量走代理
    except InvalidStatus as exc:
        h = exc.response.headers
        _say(
            f"[握手被拒] HTTP {exc.response.status_code}；handshake-status={h.get('handshake-status')!r} "
            f"handshake-msg={h.get('handshake-msg')!r} handshake-autherrcode={h.get('handshake-autherrcode')!r}"
        )
        return 2
    except Exception as exc:  # noqa: BLE001 —— 探针：报类型名，不报文本（文本里可能带地址）
        _say(f"[连不上] {type(exc).__name__}")
        return 3

    _say(f"[已连上] service_id={service_id}，心跳间隔 {ping_every[0]} 秒")
    counts = {"ping": 0, "pong": 0, "event": 0}
    reasm = frames.Reassembler()
    if dump is not None:
        dump.mkdir(parents=True, exist_ok=True)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    code = 0
    async with ws:
        pinger = asyncio.create_task(_pinger(ws, service_id, lambda: ping_every[0], counts))
        try:
            while (remaining := deadline - loop.time()) > 0:
                try:
                    raw = await asyncio.wait_for(ws.recv(), remaining)
                except TimeoutError:
                    break
                except ConnectionClosed as exc:
                    _say(f"[连接断了] code={exc.rcvd.code if exc.rcvd else None}")
                    code = 3
                    break
                if isinstance(raw, str):
                    _say("[收到文本帧，不认识，跳过]")
                    continue
                try:
                    frame = frames.decode(raw)
                except frames.FrameError as exc:
                    _say(f"[帧解不开] {exc}")
                    continue
                kind = frame.header("type")
                if frame.method == frames.CONTROL:
                    if kind == "pong":
                        counts["pong"] += 1
                        _say(f"[心跳] 收到第 {counts['pong']} 次 pong，payload={frame.payload.decode('utf-8', 'replace')}")
                        try:
                            conf = json.loads(frame.payload) if frame.payload else {}
                        except ValueError:
                            conf = {}
                        if isinstance(conf, dict) and (every := _seconds(conf.get("PingInterval"))):
                            ping_every[0] = every
                    else:
                        _say(f"[控制帧] type={kind!r}")
                    continue
                started = time.monotonic()
                try:
                    payload = reasm.feed(frame)
                except frames.FrameError as exc:
                    _say(f"[分片不对] {exc}")
                    continue
                if payload is None:
                    _say(f"[分片] message_id={frame.header('message_id')} seq={frame.header('seq')}/{frame.header('sum')}")
                    continue
                counts["event"] += 1
                event_type, obj = _parse(payload)
                _say(
                    f"[数据帧 #{counts['event']}] method={frame.method} 帧头={dict(frame.headers)} "
                    f"event_type={event_type} 字节={len(payload)}"
                )
                if dump is not None:
                    name = f"{counts['event']:03d}-{event_type.translate(_BAD_NAME_CHARS)}.json"
                    (dump / name).write_bytes(payload)
                data = on_payload(event_type, obj) if on_payload is not None else None
                if ack:
                    elapsed = int((time.monotonic() - started) * 1000)
                    await ws.send(frames.encode(frames.ack(frame, data=data, elapsed_ms=elapsed)))
                    _say(f"  已回执 200{'（带 data）' if data is not None else ''}")
                else:
                    _say("  --no-ack：没回执")
        finally:
            pinger.cancel()
            await asyncio.gather(pinger, return_exceptions=True)
    _say(f"[结束] ping {counts['ping']} 次、pong {counts['pong']} 次、事件 {counts['event']} 个")
    return code


def main(
    argv: list[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    request: lark.Request | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m canon.larkbot.probe", description="Lark / 飞书长连接探针")
    parser.add_argument("--seconds", type=float, default=180.0, help="连上之后收多少秒（默认 180）")
    parser.add_argument("--dump", type=Path, default=None, help="把每个事件的 payload 原样写进这个目录（放仓库外）")
    parser.add_argument("--no-ack", action="store_true", help="收到事件不回执（看 Lark 怎么重推）")
    parser.add_argument("--card", action="store_true", help="收到第一条私聊后发卡片、原地改、回一张表单卡")
    parser.add_argument("--stream", action="store_true", help="流式卡片实测：私聊发四张卡，群里回一张")
    parser.add_argument("--pause", type=float, default=30.0, help="--stream：推完链接样本后停多少秒再收尾（默认 30）")
    args = parser.parse_args(argv)

    env = os.environ if env is None else env
    platform = (env.get("LARK_PROBE_PLATFORM") or "lark").strip().lower()
    app_id = (env.get("LARK_PROBE_APP_ID") or "").strip()
    secret = (env.get("LARK_PROBE_APP_SECRET") or "").strip()
    if platform not in PLATFORMS:
        _say(f"LARK_PROBE_PLATFORM 只能是 {' / '.join(PLATFORMS)}")
        return 1
    if not app_id or not secret:
        _say("缺凭据：要设环境变量 LARK_PROBE_APP_ID 与 LARK_PROBE_APP_SECRET")
        return 1

    proxied = any(env.get(k) for k in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"))
    _say(f"[平台] {platform}（{PLATFORMS[platform]}）App ID={app_id}；环境里{'有' if proxied else '没有'}代理设置")
    try:
        url, config = fetch_endpoint(platform, app_id, secret, request=request)
    except lark.LarkError as exc:
        _say(f"[取地址失败] code={exc.code}；{exc}")
        return 1
    _say(f"[取地址] code=0；连接主机={urlparse(url).hostname}；ClientConfig={json.dumps(config, ensure_ascii=False)}")
    demo: CardDemo | StreamDemo | None = None
    if args.stream:
        demo = StreamDemo(BotClient(PLATFORMS[platform], app_id, secret, request=request), pause=args.pause)
    elif args.card:
        demo = CardDemo(BotClient(PLATFORMS[platform], app_id, secret, request=request))
    return asyncio.run(
        listen(
            url,
            config,
            seconds=args.seconds,
            dump=args.dump,
            ack=not args.no_ack,
            on_payload=demo.on_payload if demo is not None else None,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
