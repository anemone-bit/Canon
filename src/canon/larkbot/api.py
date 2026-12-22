"""机器人用的 Lark 接口：取长连接地址、发 / 回复 / 原地更新消息、卡片实体（流式卡片）、取机器人自己、取人名与群名。

建在 ``notify.lark.AppClient`` 上：token 的缓存与重取沿用它；这里多了 GET / PATCH（``lark.call``）。
错误文本的规矩同 ``notify.lark``：只有 Lark 的 code + msg，或异常的类型名——不带地址、不带 Secret。
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from canon.notify import lark
from canon.notify.lark import TIMEOUT, TOKEN_EXPIRED_CODES, AppClient, LarkError

ENDPOINT_PATH = "/callback/ws/endpoint"
#: 卡片实体（CardKit）：建卡、往一个元素里流式推文本、改设置（关流式）、整卡替换
CARDKIT_PATH = "/open-apis/cardkit/v1/cards"


class BotClient(AppClient):
    """一个机器人（一组 App ID / Secret）的 Lark 客户端。线程安全（token 的锁在父类里）。"""

    def __init__(
        self,
        base_url: str,
        app_id: str,
        app_secret: str,
        *,
        request: lark.Request | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        # 父类只认 Transport（只会 POST）：接成同一个 request，测试只注入一个
        super().__init__(
            base_url,
            app_id,
            app_secret,
            transport=lambda url, h, b, t: (request or lark.urllib_request)("POST", url, h, b, t),
            clock=clock,
        )
        self._request = request

    # ── 不带 token 的 ──

    def ws_endpoint(self) -> tuple[str, dict[str, int]]:
        """取长连接地址：回 ``(连接地址, ClientConfig)``。地址的查询串里有连接凭证，调用方不许打印。"""
        body = lark.encode({"AppID": self._app_id, "AppSecret": self._app_secret})
        data = lark.call(self._request, "POST", self._base + ENDPOINT_PATH, {**lark._JSON_HEADERS, "locale": "zh"}, body, TIMEOUT)
        inner = data.get("data")
        url = inner.get("URL") if isinstance(inner, dict) else None
        if not isinstance(url, str) or not url:
            raise LarkError("Lark 没有给出连接地址")
        raw = inner.get("ClientConfig")
        config = {
            k: v for k, v in (raw.items() if isinstance(raw, dict) else ()) if isinstance(v, int) and not isinstance(v, bool)
        }
        return url, config

    # ── 带 token 的：token 失效就丢缓存重取，只重试一次 ──

    def _authed(
        self, method: str, path: str, payload: dict[str, Any] | None = None, *, timeout: float = TIMEOUT
    ) -> dict[str, Any]:
        body = None if payload is None else lark.encode(payload)
        try:
            return self._once(method, path, body, timeout)
        except LarkError as exc:
            if exc.code not in TOKEN_EXPIRED_CODES:
                raise
        self._forget_token()
        return self._once(method, path, body, timeout)

    def _once(self, method: str, path: str, body: bytes | None, timeout: float = TIMEOUT) -> dict[str, Any]:
        headers = {**lark._JSON_HEADERS, "Authorization": f"Bearer {self.token()}"}
        return lark.call(self._request, method, self._base + path, headers, body, timeout)

    def bot_info(self) -> dict[str, str]:
        """机器人自己：``{"open_id", "name"}``。"""
        bot = self._authed("GET", "/open-apis/bot/v3/info").get("bot")
        open_id = bot.get("open_id") if isinstance(bot, dict) else None
        if not isinstance(open_id, str) or not open_id:
            raise LarkError("Lark 没有给出机器人的 open_id")
        return {"open_id": open_id, "name": str(bot.get("app_name") or "")}

    def send(self, receive_id: str, id_type: str, msg_type: str, content: dict[str, Any], *, uuid: str = "") -> str:
        """发一条新消息（``id_type``：``chat_id`` / ``open_id``），回 message_id。"""
        body = _message_body(msg_type, content, uuid)
        body["receive_id"] = receive_id
        return _message_id(self._authed("POST", f"/open-apis/im/v1/messages?receive_id_type={quote(id_type)}", body))

    def reply(self, message_id: str, msg_type: str, content: dict[str, Any], *, uuid: str = "") -> str:
        """回复某条消息（挂在它下面），回新消息的 message_id。"""
        body = _message_body(msg_type, content, uuid)
        return _message_id(self._authed("POST", f"/open-apis/im/v1/messages/{_seg(message_id)}/reply", body))

    def update_card(self, message_id: str, card: dict[str, Any], *, timeout: float = TIMEOUT) -> None:
        """把一张已发出的卡片原地换成 ``card``。"""
        self._authed("PATCH", f"/open-apis/im/v1/messages/{_seg(message_id)}", {"content": _dumps(card)}, timeout=timeout)

    # ── 卡片实体（CardKit）：流式卡片用。用 card_id 发消息不另设方法——
    #    ``send`` / ``reply`` 的 content 给 ``{"type": "card", "data": {"card_id": …}}`` ──

    def create_card(self, card: dict[str, Any]) -> str:
        """建一个卡片实体（卡片 JSON 2.0），回它的 card_id。一个实体只能发一次。"""
        data = self._authed("POST", CARDKIT_PATH, {"type": "card_json", "data": _dumps(card)}).get("data")
        card_id = data.get("card_id") if isinstance(data, dict) else None
        if not isinstance(card_id, str) or not card_id:
            raise LarkError("Lark 没有给出 card_id")
        return card_id

    def stream_text(self, card_id: str, element_id: str, text: str, sequence: int, *, timeout: float = TIMEOUT) -> None:
        """把卡上一个元素的文本换成 ``text``（**全文**，不是增量）。新文本以旧文本开头时客户端接着打字，否则整段换掉。

        ``sequence``：同一张卡的每次操作都要比上一次大。
        """
        path = f"{CARDKIT_PATH}/{_seg(card_id)}/elements/{_seg(element_id)}/content"
        self._authed("PUT", path, {"content": text, "sequence": sequence}, timeout=timeout)

    def card_settings(self, card_id: str, settings: dict[str, Any], sequence: int, *, timeout: float = TIMEOUT) -> None:
        """改卡片实体的设置；关流式是 ``{"config": {"streaming_mode": False}}``。"""
        path = f"{CARDKIT_PATH}/{_seg(card_id)}/settings"
        self._authed("PATCH", path, {"settings": _dumps(settings), "sequence": sequence}, timeout=timeout)

    def replace_card(self, card_id: str, card: dict[str, Any], sequence: int, *, timeout: float = TIMEOUT) -> None:
        """把卡片实体整张换成 ``card``。"""
        body = {"card": {"type": "card_json", "data": _dumps(card)}, "sequence": sequence}
        self._authed("PUT", f"{CARDKIT_PATH}/{_seg(card_id)}", body, timeout=timeout)

    def user_name(self, open_id: str) -> str:
        """这个人的姓名；取不到（没权限、不在可见范围、没有名字）抛 ``LarkError``。"""
        data = self._authed("GET", f"/open-apis/contact/v3/users/{_seg(open_id)}?user_id_type=open_id").get("data")
        user = data.get("user") if isinstance(data, dict) else None
        name = user.get("name") if isinstance(user, dict) else None
        if not isinstance(name, str) or not name:
            raise LarkError("Lark 没有给出姓名")
        return name

    def chat_name(self, chat_id: str) -> str:
        """群名；取不到抛 ``LarkError``。"""
        data = self._authed("GET", f"/open-apis/im/v1/chats/{_seg(chat_id)}").get("data")
        name = data.get("name") if isinstance(data, dict) else None
        if not isinstance(name, str) or not name:
            raise LarkError("Lark 没有给出群名")
        return name


def _dumps(obj: dict[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False)


def _seg(value: str) -> str:
    """拼进路径的一段（message_id / open_id / chat_id 来自事件，不让它带出 ``/`` 或 ``?``）。"""
    return quote(value, safe="")


def _message_body(msg_type: str, content: dict[str, Any], uuid: str) -> dict[str, Any]:
    body: dict[str, Any] = {"msg_type": msg_type, "content": _dumps(content)}  # content 是 JSON 字符串，不是对象
    if uuid:
        body["uuid"] = uuid
    return body


def _message_id(reply: dict[str, Any]) -> str:
    data = reply.get("data")
    mid = data.get("message_id") if isinstance(data, dict) else None
    if not isinstance(mid, str) or not mid:
        raise LarkError("Lark 没有给出 message_id")
    return mid
