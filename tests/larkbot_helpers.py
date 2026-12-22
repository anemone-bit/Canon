"""机器人测试共用的帮手（不是测试文件）：假 Lark、测试用的 Secret……各任务往里加。

``tests/`` 不是包，测试里 ``from larkbot_helpers import …``。
"""

from __future__ import annotations

import asyncio
import http as http_status
import json
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import urlsplit

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from canon.core import appconfig, secretbox
from canon.core.config import LlmSettings, Settings
from canon.identity import access
from canon.larkbot import frames, store

RAW_KEY = secretbox.generate_key()
SECRET = "APPSECRETSENTINEL0001"
Q = "QSENTINEL7781 退款审核的流程是什么"          # 带特征串的问题：断言日志、异常、repr 里没有它
LLM = LlmSettings(provider="openai", base_url=None, api_key="sk-LLMSENTINEL0001", model="m")

_TOKEN_PATH = "/open-apis/auth/v3/tenant_access_token/internal"


class FakeLarkHttp:
    """``notify.lark.Request`` 的假实现：一个实例 = 一个假 Lark。不碰网络。

    - ``raw``：收到的每个请求 ``(方法, 路径含查询串, 请求体 JSON)``，取 token 的也在里面（失败的也记）；
      没有请求体（GET）记 ``{}``，不是 ``None``；
      ``calls``：同样的记录，但不含取 token 的（失败的请求也记）；
      ``auth``：``calls`` 里每个请求的 ``Authorization`` 头原值（没带是 ``""``），与 ``calls`` 一一对应、同一个顺序；
      ``token_requests``：取 token 的请求数，失败的也数；
    - ``fail(路径片段, code)``：路径（含查询串）里含这个片段的请求——**子串匹配**，取 token 的路径也算
      （``fail("tenant_access_token", 10014)`` 让取 token 就被拒）——接下来 ``times`` 次回这个 code；``heal()`` 全清；
      先数 ``token_requests``、记 ``raw`` / ``calls`` / ``auth``，再看注入的失败，最后才路由；
    - ``explode``：给了就每次调用都抛它（模拟网络层出错）；抛在记录**之前**，``raw`` / ``calls`` / ``token_requests`` 都不动；
    - ``ws_url``：``/callback/ws/endpoint`` 回的地址；设成 ``""`` = 回复里没有 ``URL``；
    - ``sent()``：发成功的消息，按先后 ``{"via", "id", "to", "msg_type", "content", "uuid"}``——
      ``via`` 是 ``send`` / ``reply`` / ``patch``；``id`` 是这条消息的 message_id（patch 是被改的那条）；
      ``to``：send 是 receive_id，reply 是被回复的 message_id，patch 是 ``""``；``content`` 已解析成对象。

    - ``cardkit``：这个假应用能不能用卡片实体（流式卡片）。**默认 ``False``**——建卡回 ``99991672``（没开权限），机器人就走
      「分段刷新」那条路，任务 1–19 的用例都跑在这条路上、不用改；测流式卡片的用例自己设 ``http.cardkit = True``；
    - ``cards``：卡片实体，``card_id → {"card": 当前整卡, "elements": {element_id: 文本}, "seq": 最近的 sequence,
      "streaming": 流式开着没有}``。``elements`` 只收带 ``element_id`` 的元素。照 ``fixtures/larkbot/cardkit_shapes.json`` 的实测：
      sequence 不比上一次大回 ``300317``；往元素里推空串回 ``99992402``；流式关着时推回 ``300309``；整卡替换按新卡的
      ``config.streaming_mode`` 定流式开没开；不认识的 card_id / element_id 回错。失败的请求不动 ``seq``。
      用 card_id 发的消息在 ``sent()`` 里 ``content`` 是 ``{"type": "card", "data": {"card_id"}}``。

    - ``stall(路径片段)``：之后路径（含查询串）里含这个片段的请求，记进 ``calls`` 之后、注入的失败与路由之前**卡住**——
      卡在假 Lark 的锁外面，别的请求照常——直到返回的那个 ``threading.Event`` 被 ``set()``（``set()`` 之后的同类请求不再卡）；
      最多卡 5 秒就自己放行。同一个片段可以先后 ``stall`` 多次：只认还没 ``set()`` 的那一道。用来模拟 Lark 不回；

    线程安全：``__call__`` 的全部状态变更（raw / calls / auth / token_requests / 注入的失败 / sent / message_id 计数）
    在同一把锁里，多个线程同时发消息，message_id 不会重复。读这些列表请在线程都结束之后。
    """

    bot_open_id = "ou_bot_self"
    bot_name = "客服助手"

    def __init__(self) -> None:
        self.raw: list[tuple[str, str, dict[str, Any]]] = []
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.auth: list[str] = []
        self.names: dict[str, str] = {}
        self.chats: dict[str, str] = {}
        self.token_requests = 0
        self.explode: BaseException | None = None
        self.ws_url = "ws://127.0.0.1:1/x?device_id=d&service_id=33554678"
        self._fails: list[list[Any]] = []          # [路径片段, code, msg, 剩余次数]
        self._stalls: list[tuple[str, threading.Event]] = []
        self._sent: list[dict[str, Any]] = []
        self._next_mid = 0
        self.cardkit = False
        self.cards: dict[str, dict[str, Any]] = {}
        self._next_card = 0
        self._lock = threading.Lock()

    # ── 注入 ──
    def fail(self, path_part: str, code: int, msg: str = "x", *, times: int = 1) -> None:
        with self._lock:
            self._fails.append([path_part, code, msg, times])

    def stall(self, path_part: str) -> threading.Event:
        gate = threading.Event()
        with self._lock:
            self._stalls.append((path_part, gate))
        return gate

    def heal(self) -> None:
        with self._lock:
            self._fails.clear()

    def sent(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._sent)

    # ── 请求 ──
    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> tuple[int, bytes]:
        if self.explode is not None:               # 先于记录：网络层都没通，什么也记不到
            raise self.explode
        parts = urlsplit(url)
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        data: dict[str, Any] = json.loads(body) if body else {}
        is_token = parts.path == _TOKEN_PATH
        with self._lock:
            self.raw.append((method, path, data))
            if is_token:
                self.token_requests += 1           # 失败的取 token 也数
            else:
                self.calls.append((method, path, data))
                self.auth.append(next((v for k, v in headers.items() if k.lower() == "authorization"), ""))
            gate = next((g for part, g in self._stalls if part in path and not g.is_set()), None)
            if gate is None:
                return self._answer(is_token, method, path, parts.path, data)
        gate.wait(5)                               # 卡在锁外面：别的请求照常；最多 5 秒自己放行
        with self._lock:
            return self._answer(is_token, method, path, parts.path, data)

    def _answer(self, is_token: bool, method: str, path: str, route: str, data: dict[str, Any]) -> tuple[int, bytes]:
        for f in self._fails:                      # 注入的失败对所有路径生效，取 token 的也是
            if f[0] in path and f[3] > 0:
                f[3] -= 1
                return self._reply({"code": f[1], "msg": f[2]})
        if is_token:
            return self._ok({"tenant_access_token": f"t-{self.token_requests}", "expire": 7200})
        return self._route(method, route, data)

    def _route(self, method: str, path: str, data: dict[str, Any]) -> tuple[int, bytes]:
        segs = path.strip("/").split("/")
        if path == "/callback/ws/endpoint":
            inner: dict[str, Any] = {"ClientConfig": {
                "PingInterval": 120, "ReconnectCount": -1, "ReconnectInterval": 120, "ReconnectNonce": 30}}
            if self.ws_url:                        # ws_url = "" → 回复里没有 URL
                inner["URL"] = self.ws_url
            return self._ok({"data": inner})
        if path == "/open-apis/bot/v3/info":
            return self._ok({"bot": {"open_id": self.bot_open_id, "app_name": self.bot_name, "activate_status": 2}})
        if segs[:3] == ["open-apis", "contact", "v3"] and len(segs) == 5:
            name = self.names.get(segs[4])
            if name is None:
                return self._reply({"code": 41050, "msg": "no user authority error"})
            return self._ok({"data": {"user": {"open_id": segs[4], "name": name}}})
        if segs[:4] == ["open-apis", "im", "v1", "chats"] and len(segs) == 5:
            name = self.chats.get(segs[4])
            if name is None:
                return self._reply({"code": 232011, "msg": "chat not found"})
            return self._ok({"data": {"chat_id": segs[4], "name": name}})
        if segs[:4] == ["open-apis", "im", "v1", "messages"]:
            content = json.loads(data["content"]) if isinstance(data.get("content"), str) else None
            if method == "POST" and len(segs) == 4:
                return self._new_message("send", data.get("receive_id", ""), data, content)
            if method == "POST" and len(segs) == 6 and segs[5] == "reply":
                return self._new_message("reply", segs[4], data, content)
            if method == "PATCH" and len(segs) == 5:
                self._sent.append({"via": "patch", "id": segs[4], "to": "", "msg_type": "interactive",
                                   "content": content, "uuid": ""})
                return self._ok({})
        if segs[:4] == ["open-apis", "cardkit", "v1", "cards"]:
            return self._cardkit(method, segs[4:], data)
        return self._reply({"code": 99999, "msg": f"假 Lark 不认识 {method} {path}"}, status=404)

    def _cardkit(self, method: str, rest: list[str], data: dict[str, Any]) -> tuple[int, bytes]:
        if not self.cardkit:
            return self._reply({"code": 99991672, "msg": "Access denied. One of the following scopes is required: [cardkit:card:write]"})
        if method == "POST" and not rest:
            card = json.loads(data["data"])
            self._next_card += 1
            card_id = f"card_{self._next_card}"
            self.cards[card_id] = self._entity(card, 0)
            return self._ok({"data": {"card_id": card_id}})
        entity = self.cards.get(rest[0]) if rest else None
        if entity is None:
            return self._reply({"code": 300301, "msg": "card not found"})
        seq = data.get("sequence")
        if not isinstance(seq, int) or isinstance(seq, bool) or seq <= entity["seq"]:
            return self._reply({"code": 300317, "msg": "sequence number compare failed"})
        if method == "PUT" and len(rest) == 4 and rest[1] == "elements" and rest[3] == "content":
            if rest[2] not in entity["elements"]:
                return self._reply({"code": 300313, "msg": "element not found"})
            if not data.get("content"):
                return self._reply({"code": 99992402, "msg": "field validation failed"})
            if not entity["streaming"]:
                return self._reply({"code": 300309, "msg": "ErrMsg: streaming mode is closed; "})
            entity["elements"][rest[2]] = data["content"]
        elif method == "PATCH" and rest[1:] == ["settings"]:
            config = json.loads(data["settings"]).get("config") or {}
            if "streaming_mode" in config:
                entity["streaming"] = bool(config["streaming_mode"])
        elif method == "PUT" and len(rest) == 1:
            self.cards[rest[0]] = entity = self._entity(json.loads(data["card"]["data"]), seq)
        else:
            return self._reply({"code": 99999, "msg": "假 Lark 不认识这个 CardKit 请求"}, status=404)
        entity["seq"] = seq
        return self._ok({})

    @staticmethod
    def _entity(card: dict[str, Any], seq: int) -> dict[str, Any]:
        body = card.get("body") if isinstance(card.get("body"), dict) else {}
        elements = {e["element_id"]: e.get("content", "") for e in body.get("elements") or [] if isinstance(e, dict) and e.get("element_id")}
        config = card.get("config") if isinstance(card.get("config"), dict) else {}
        return {"card": card, "elements": elements, "seq": seq, "streaming": bool(config.get("streaming_mode"))}

    def _new_message(self, via: str, to: str, data: dict[str, Any], content: Any) -> tuple[int, bytes]:
        self._next_mid += 1
        mid = f"om_r{self._next_mid}"
        self._sent.append({"via": via, "id": mid, "to": to, "msg_type": data.get("msg_type", ""),
                           "content": content, "uuid": data.get("uuid", "")})
        return self._ok({"data": {"message_id": mid}})

    @staticmethod
    def _ok(extra: dict[str, Any]) -> tuple[int, bytes]:
        return 200, json.dumps({"code": 0, "msg": "success", **extra}, ensure_ascii=False).encode("utf-8")

    @staticmethod
    def _reply(obj: dict[str, Any], status: int = 400) -> tuple[int, bytes]:
        return status, json.dumps(obj, ensure_ascii=False).encode("utf-8")


# ── 任务 3 起：造 Settings、角色、机器人 ──


def base(tmp_path, **kw) -> Settings:
    """机器人功能全开的 Settings：库文件与 conftest 的 ``conn`` 夹具是同一个（``tmp_path / "index.db"``）。"""
    return Settings(**{
        "kb_root": tmp_path, "db_path": tmp_path / "index.db", "secret_key": RAW_KEY, "lark_bots_enabled": True,
        "llm": LLM, "public_url": "https://kb.example.com", "writeback_enabled": True, **kw})


def ensure_role(conn, name: str, allow: Sequence[str]) -> None:
    """建角色并写可见范围；角色已在（含内置的 dev 等）就把它的规则整组换成 ``allow``。"""
    if conn.execute("SELECT 1 FROM role WHERE name = ?", (name,)).fetchone() is None:
        access.create_role(conn, name, created_by="t")
    access.set_role_scopes(conn, name, [(prefix, True) for prefix in allow])


def make_bot(conn, base, name="客服助手", *, roles=("support",), app_id="cli_test0001", **kw) -> store.Bot:
    """建一个机器人；``kw`` 能覆盖 platform / app_secret / actor 等任何 ``create_bot`` 的参数。"""
    fields = {"name": name, "platform": "lark", "app_id": app_id, "app_secret": SECRET, "roles": roles, "actor": "t", **kw}
    return store.create_bot(conn, base, **fields)


def save_bots(conn, base, **changes) -> None:
    """在后台存「机器人问答」这一组（与设置接口同一条路：``plan_save`` + ``save``）；没给的字段照当下生效的值。"""
    values = {**appconfig.view(conn, base, "bots").values, **changes}
    appconfig.save(conn, base, appconfig.plan_save(conn, base, "bots", values, None), actor="t")


# ── 任务 6 起：假 Lark 的长连接一侧 ──


def wait_until(predicate: Callable[[], Any], timeout: float = 3.0, what: str = "条件") -> None:
    """轮询到 ``predicate()`` 为真；超时让测试失败（不是挂住）。"""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError(f"{timeout} 秒内没等到：{what}")
        time.sleep(0.005)


#: 飞书上实测的 ClientConfig（每个 pong 的 payload 也是它）
MEASURED_CONFIG = {"ReconnectCount": -1, "ReconnectInterval": 90, "ReconnectNonce": 25, "PingInterval": 90}
#: 连接地址的查询串里带着的「连接凭证」：任何日志都不许出现它们
WS_QUERY = "device_id=D1&service_id=33554678&access_key=AKSENTINEL&ticket=TICKETSENTINEL"


class FakeLarkWs:
    """假 Lark 的长连接一侧：在 ``127.0.0.1`` 的随机端口上起一个真的 ``websockets`` 服务端（自己的线程与事件循环），
    并把 ``http.ws_url`` 指向自己。不碰外网。

    - ``wait_connected(n)`` / ``wait_closed(n)``：累计握手成功 / 断开的连接数到 ``n``（超时让测试失败）；``connections`` / ``closed`` 是这两个数；
    - ``push(event, fragments=1)``：把事件 JSON 当数据帧发给当前那条连接（切成 ``fragments`` 片），等回执，回执 payload 解出来的对象；
      ``push_payload(bytes)`` 同上但 payload 随意（不是 JSON 也行）；``push_raw(bytes)``：原样发一条二进制消息（造乱码帧）；
      ``acks``：收到的回执帧（含帧头）；
    - ``pings``：收到的心跳数；每个 ping 回一个 pong，payload 是 ``pong_config`` 的 JSON（``pong_raw`` 给了就原样发它）；
    - ``drop()``：服务端把当前连接断了；``reject_handshake(status, auth_code)``：之后的握手都被拒（带 ``handshake-*`` 头），``None`` 解除；
    - ``close()``：关服务端、收线程。
    """

    def __init__(self, http: FakeLarkHttp) -> None:
        self.http = http
        self.pong_config: dict[str, Any] = dict(MEASURED_CONFIG)
        self.pong_raw: bytes | None = None
        self.pings = 0
        self.connections = 0
        self.closed = 0
        self.acks: list[frames.Frame] = []
        self.port = 0
        self._reject: tuple[int, int | None] | None = None
        self._cond = threading.Condition()
        self._waiting: dict[str, asyncio.Future[frames.Frame]] = {}
        self._current: Any = None
        self._seq = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stopped: asyncio.Event | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._serve()), name="fake-lark-ws", daemon=True)
        self._thread.start()
        if not self._ready.wait(5):
            raise RuntimeError("假 Lark 的 WebSocket 没起来")
        http.ws_url = f"ws://127.0.0.1:{self.port}/ws/v2?{WS_QUERY}"

    # ── 服务端（在自己的循环里） ──
    async def _serve(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stopped = asyncio.Event()
        async with serve(self._handle, "127.0.0.1", 0, process_request=self._process_request, ping_interval=None) as server:
            self.port = server.sockets[0].getsockname()[1]
            self._ready.set()
            await self._stopped.wait()

    def _process_request(self, connection: Any, request: Any) -> Any:
        if self._reject is None:
            return None
        status, auth_code = self._reject
        response = connection.respond(
            http_status.HTTPStatus.FORBIDDEN if status == 403 else http_status.HTTPStatus.UNAUTHORIZED, "rejected\n")
        response.headers["handshake-status"] = str(status)
        response.headers["handshake-msg"] = "rejected"
        if auth_code is not None:
            response.headers["handshake-autherrcode"] = str(auth_code)
        return response

    async def _handle(self, ws: Any) -> None:
        with self._cond:
            self.connections += 1
            self._current = ws
            self._cond.notify_all()
        try:
            async for raw in ws:
                if isinstance(raw, str):
                    continue
                try:
                    frame = frames.decode(raw)
                except frames.FrameError:
                    continue
                if frame.method == frames.CONTROL and frame.header("type") == "ping":
                    with self._cond:
                        self.pings += 1
                        self._cond.notify_all()
                    payload = self.pong_raw if self.pong_raw is not None else json.dumps(self.pong_config).encode()
                    pong = frames.Frame(service=frame.service, method=frames.CONTROL, headers=(("type", "pong"),), payload=payload)
                    await ws.send(frames.encode(pong))
                elif frame.method == frames.DATA:
                    self.acks.append(frame)
                    waiter = self._waiting.pop(frame.header("message_id"), None)
                    if waiter is not None and not waiter.done():
                        waiter.set_result(frame)
        except ConnectionClosed:
            pass
        finally:
            with self._cond:
                if self._current is ws:
                    self._current = None
                self.closed += 1
                self._cond.notify_all()

    async def _push(self, payload: bytes, fragments: int, timeout: float) -> dict[str, Any]:
        ws = self._current
        if ws is None:
            raise AssertionError("没有连着的客户端，推不了")
        self._seq += 1
        mid = f"msg-{self._seq}"
        waiter: asyncio.Future[frames.Frame] = asyncio.get_running_loop().create_future()
        self._waiting[mid] = waiter
        size = max(1, -(-len(payload) // max(1, fragments)))
        chunks = [payload[i : i + size] for i in range(0, len(payload), size)] or [b""]
        try:
            for i, chunk in enumerate(chunks):
                headers = (("type", "event"), ("message_id", mid), ("sum", str(len(chunks))), ("seq", str(i)), ("trace_id", "trace-1"))
                await ws.send(frames.encode(frames.Frame(
                    seq_id=self._seq, service=33554678, method=frames.DATA, headers=headers, payload=chunk)))
            try:
                ack = await asyncio.wait_for(waiter, timeout)
            except TimeoutError:
                raise AssertionError(f"{timeout} 秒内没收到回执（message_id={mid}）") from None
        finally:
            self._waiting.pop(mid, None)
        return json.loads(ack.payload)

    # ── 测试线程调的 ──

    def _call(self, coro: Any, timeout: float) -> Any:
        assert self._loop is not None
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    def _wait(self, predicate: Callable[[], bool], timeout: float, what: str) -> None:
        with self._cond:
            if not self._cond.wait_for(predicate, timeout):
                raise AssertionError(f"{timeout} 秒内没等到：{what}")

    def wait_connected(self, n: int = 1, timeout: float = 3.0) -> None:
        self._wait(lambda: self.connections >= n, timeout, f"第 {n} 条连接")

    def wait_closed(self, n: int = 1, timeout: float = 3.0) -> None:
        self._wait(lambda: self.closed >= n, timeout, f"第 {n} 条连接断开")

    def wait_pings(self, n: int, timeout: float = 3.0) -> None:
        self._wait(lambda: self.pings >= n, timeout, f"收到第 {n} 个心跳")

    @property
    def open_count(self) -> int:
        return self.connections - self.closed

    def push(self, event: dict[str, Any], *, fragments: int = 1, timeout: float = 3.0) -> dict[str, Any]:
        return self.push_payload(json.dumps(event, ensure_ascii=False).encode("utf-8"), fragments=fragments, timeout=timeout)

    def push_payload(self, payload: bytes, *, fragments: int = 1, timeout: float = 3.0) -> dict[str, Any]:
        return self._call(self._push(payload, fragments, timeout), timeout + 1)

    def push_raw(self, data: bytes) -> None:
        async def send() -> None:
            if self._current is None:
                raise AssertionError("没有连着的客户端，推不了")
            await self._current.send(data)

        self._call(send(), 3)

    def drop(self) -> None:
        async def close() -> None:
            if self._current is not None:
                await self._current.close(1011, "drop")

        self._call(close(), 3)

    def reject_handshake(self, status: int | None, auth_code: int | None = None) -> None:
        self._reject = None if status is None else (status, auth_code)

    def close(self) -> None:
        if self._loop is not None and self._stopped is not None and self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._stopped.set)
            self._thread.join(5)


# ── 任务 11 起：造事件（形状照 tests/fixtures/larkbot/event_*.json，那是飞书上实测的） ──


def message_event(text=Q, *, open_id="ou_alice", union_id="on_alice", chat_type="p2p", chat_id="oc_p2p_alice", message_id="om_1",
                  message_type="text", content=None, mentions=(), tenant="t1", sender_tenant="t1", sender_type="user",
                  create_ms=None) -> dict:
    """一条 ``im.message.receive_v1``。``content`` 给对象（dict），这里编成 JSON **字符串**放进 ``message.content``——
    真实事件里它就是字符串；没给就是 ``{"text": text}``。``create_ms`` 毫秒；没给 = 现在。"""
    ms = str(int(time.time() * 1000) if create_ms is None else create_ms)
    message: dict[str, Any] = {
        "chat_id": chat_id, "chat_type": chat_type,
        "content": json.dumps({"text": text} if content is None else content, ensure_ascii=False),
        "create_time": ms, "message_id": message_id, "message_type": message_type, "update_time": ms}
    if mentions:                                   # 真实事件里没人被 @ 时就没有这个键
        message["mentions"] = list(mentions)
    return {
        "schema": "2.0",
        "header": {"event_id": f"evt_{message_id}", "token": "", "create_time": ms, "event_type": "im.message.receive_v1",
                   "tenant_key": tenant, "app_id": "cli_test_app_0001"},
        "event": {"message": message,
                  "sender": {"is_agent": False, "sender_id": {"open_id": open_id, "union_id": union_id, "user_id": None},
                             "sender_type": sender_type, "tenant_key": sender_tenant}}}


def card_event(action: str, *, open_id="ou_alice", message_id="om_card1", chat_id="oc_p2p_alice", form=None, event_id="ev_1") -> dict:
    """一条 ``card.action.trigger``：按钮（``value`` 只有 ``{"a": action}``）；给了 ``form`` 就是表单提交（多 ``form_value``）。"""
    act: dict[str, Any] = {"value": {"a": action}, "tag": "button"}
    if form is not None:
        act.update({"timezone": "Asia/Shanghai", "form_value": dict(form), "name": "submit"})
    return {
        "schema": "2.0",
        "header": {"event_id": event_id, "token": "verification_token_test", "create_time": str(int(time.time() * 1_000_000)),
                   "event_type": "card.action.trigger", "tenant_key": "t1", "app_id": "cli_test_app_0001"},
        "event": {"operator": {"tenant_key": "t1", "open_id": open_id, "union_id": "on_" + open_id.removeprefix("ou_")},
                  "token": "c-callbacktokentest0001", "action": act, "host": "im_message",
                  "context": {"open_message_id": message_id, "open_chat_id": chat_id}}}


def menu_event(key: str, *, open_id="ou_alice", event_id="ev_m1") -> dict:
    """一条 ``application.bot.menu_v6``（没有 chat_id：菜单只在私聊里，事件里只有操作人）。"""
    return {
        "schema": "2.0",
        "header": {"event_id": event_id, "token": "", "create_time": str(int(time.time() * 1000)),
                   "event_type": "application.bot.menu_v6", "tenant_key": "t1", "app_id": "cli_test_app_0001"},
        "event": {"event_key": key, "timestamp": int(time.time() * 1000),
                  "operator": {"operator_name": "", "operator_id": {"open_id": open_id, "union_id": "on_" + open_id.removeprefix("ou_"),
                                                                    "user_id": None}}}}
