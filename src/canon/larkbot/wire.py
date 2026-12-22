"""长连接：一条连接的一生——取地址 → 连 → 心跳 → 收帧 → 回执 → 断了重连，永不放弃。

这是探针（``probe.py``，开发工具）的生产版，用法同它：不给 ``proxy`` 参数（``websockets`` 默认按 ``HTTPS_PROXY`` 等
环境变量走代理）、握手被拒时从响应头读 ``handshake-status`` / ``handshake-autherrcode``。

**日志里只许有**：机器人名、事件类型、异常的类型名、Lark 的 code。不写事件内容、不写 Secret、不写连接地址
（查询串里有连接凭证）、不写 ``str(异常)``（Lark 的 msg 会回显、网络异常文本会带地址）。事件类型来自对方发来的
JSON，所以只放行形如 ``im.message.receive_v1`` 的短字符串，别的一律写成 ``?``。

不认识或残缺的东西一律不断连接：帧解不开 → 丢；payload 不是 JSON 对象 → 回执 200 后丢；处理函数抛了 → 当它什么都没回。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlparse

from websockets.asyncio.client import connect as default_connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from canon.larkbot import frames
from canon.larkbot.api import BotClient
from canon.notify.lark import LarkError

log = logging.getLogger(__name__)

#: 被明确拒绝（Secret 不对、平台选错、被禁用……）后多久再试：重试没用，别刷屏
REJECTED_RETRY_SECONDS = 600
#: 服务端没给 / 给的不像样时用的间隔（秒）。飞书上实测的是 90 / 25 / 90
DEFAULTS: dict[str, float] = {"ReconnectCount": -1, "ReconnectInterval": 120, "ReconnectNonce": 30, "PingInterval": 120}
#: 一次握手最多等多久 / 关连接最多等多久
OPEN_TIMEOUT = 15
CLOSE_TIMEOUT = 3

#: 事件 JSON → 回执里的 data（``None`` = 只回 200）。同步调用，必须很快（Lark 要 3 秒内回执）
Handler = Callable[[dict[str, Any]], dict[str, Any] | None]

#: ``HandshakeRejected`` 的 514 加这个 auth 码 = 连接数超限；其余 514 = 凭据不对
EXCEED_CONN_LIMIT = 1000040350
_WRONG_PLATFORM = 1000040351
_BAD_CREDENTIALS = (514, 1000040344, 1000040345)
_BAD_CREDENTIALS_OR_PLATFORM = 1000040343
_BAD_APP_ID = 1000040346  # 实测：msg 是 "app_id is invalid"
_EVENT_TYPE = re.compile(r"[A-Za-z0-9_.\-]{1,64}")


class HandshakeRejected(Exception):
    """握手被拒。``status`` 是响应头 ``handshake-status``（缺了就是 HTTP 状态码），``auth_code`` 是 ``handshake-autherrcode``。"""

    def __init__(self, status: int, auth_code: int | None) -> None:
        super().__init__(f"握手被拒（{status}）")
        self.status = status
        self.auth_code = auth_code


def is_wrong_platform(exc: BaseException) -> bool:
    """取连接地址时 Lark 说「这个应用不在这个平台」（飞书应用连了 Lark 国际版，或反过来）：认 code，也认 ``Incorrect domain`` 文本。
    管理接口存之前验凭据（``web.api.bots._verify``）与连接失败时翻人话（``reason_for``）用同一个判断。"""
    return isinstance(exc, LarkError) and (exc.code == _WRONG_PLATFORM or "Incorrect domain" in str(exc))


def reason_for(exc: BaseException, platform: str) -> tuple[str, bool]:
    """``(给人看的一句话, 是不是被明确拒绝)``。明确拒绝的重试没用，隔 ``REJECTED_RETRY_SECONDS`` 再试。"""
    too_many = ("连接数超限（同一个应用最多 50 条连接）", True)
    forbidden = ("这个应用被禁止使用长连接", True)
    if is_wrong_platform(exc):
        return f"平台选错了：这个应用不在{'飞书' if platform == 'feishu' else ' Lark 国际版'}", True
    if isinstance(exc, LarkError):
        code = exc.code
        if code in _BAD_CREDENTIALS:
            return "App ID 或 Secret 不对", True
        if code == _BAD_CREDENTIALS_OR_PLATFORM:
            return "App ID 或 Secret 不对，或平台选错了", True
        if code == _BAD_APP_ID:
            return "App ID 不对", True
        if code == EXCEED_CONN_LIMIT:
            return too_many
        if code == 403:
            return forbidden
        if code is None:
            return "连不上 Lark", False
        return f"Lark 返回 {code}", False
    if isinstance(exc, HandshakeRejected):
        if exc.status == 514:
            return too_many if exc.auth_code == EXCEED_CONN_LIMIT else ("App ID 或 Secret 不对", True)
        if exc.status == 403:
            return forbidden
        return f"Lark 拒绝了连接（{exc.status}）", False
    return "连不上 Lark", False


# ── 小工具 ──


def _number(value: Any, *, zero: bool = False) -> float | None:
    """服务端给的间隔：有限的正数（``zero`` = 0 也认）才要，其余 ``None``——0 或负数会让心跳空转。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value if value > 0 or (zero and value == 0) else None


def _apply(config: dict[str, float], raw: Any) -> None:
    """把服务端给的 ClientConfig（端点回的、pong 带的）并进 ``config``；不是对象、字段不像样的忽略。"""
    if not isinstance(raw, dict):
        return
    for key, zero in (("ReconnectInterval", False), ("PingInterval", False), ("ReconnectNonce", True)):
        number = _number(raw.get(key), zero=zero)
        if number is not None:
            config[key] = number


def _int(value: Any, default: int | None) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _service_id(url: str) -> int:
    values = parse_qs(urlparse(url).query).get("service_id") or ["0"]
    return _int(values[0], 0) or 0


def _event_type(obj: dict[str, Any]) -> str:
    header = obj.get("header")
    kind = header.get("event_type") if isinstance(header, dict) else None
    return kind if isinstance(kind, str) and _EVENT_TYPE.fullmatch(kind) else "?"


def _load(payload: bytes) -> dict[str, Any] | None:
    try:
        obj = json.loads(payload)
    except (ValueError, RecursionError):  # 不是 JSON / 嵌套深得吓人
        return None
    return obj if isinstance(obj, dict) else None


# ── 一条连接 ──


async def _open(url: str, connect: Any) -> Any:
    try:
        return await (connect or default_connect)(url, open_timeout=OPEN_TIMEOUT, close_timeout=CLOSE_TIMEOUT)
    except InvalidStatus as exc:
        headers = exc.response.headers
        status = _int(headers.get("handshake-status"), exc.response.status_code)
        raise HandshakeRejected(status or 0, _int(headers.get("handshake-autherrcode"), None)) from None


async def _pinger(ws: Any, service_id: int, config: dict[str, float]) -> None:
    data = frames.encode(frames.ping(service_id))
    while True:
        await ws.send(data)
        await asyncio.sleep(config["PingInterval"])


def _dispatch(handler: Handler, event: dict[str, Any], name: str) -> dict[str, Any] | None:
    """调处理函数。抛了（任何异常）当它什么都没回；日志只有事件类型与异常类型名。"""
    try:
        data = handler(event)
    except Exception as exc:  # noqa: BLE001 —— 处理函数的毛病不许断了连接
        log.warning("机器人「%s」处理事件出错：%s（事件 %s）", name, type(exc).__name__, _event_type(event))
        return None
    return data if isinstance(data, dict) else None


def _ack(frame: frames.Frame, data: dict[str, Any] | None, elapsed_ms: int, name: str) -> frames.Frame:
    try:
        return frames.ack(frame, data=data, elapsed_ms=elapsed_ms)
    except (TypeError, ValueError, RecursionError) as exc:  # data 里有 JSON 编不了的东西：只回 200，别断连接
        log.warning("机器人「%s」的回执内容编不了：%s", name, type(exc).__name__)
        return frames.ack(frame, elapsed_ms=elapsed_ms)


async def _on_message(
    ws: Any, raw: Any, reasm: frames.Reassembler, config: dict[str, float], handler: Handler, name: str
) -> None:
    if isinstance(raw, str):  # 文本帧：协议里没有
        return
    try:
        frame = frames.decode(raw)
    except frames.FrameError:
        log.warning("机器人「%s」收到解不开的帧，丢掉", name)
        return
    if frame.method == frames.CONTROL:
        if frame.header("type") == "pong" and frame.payload:
            try:
                _apply(config, json.loads(frame.payload))
            except (ValueError, RecursionError):
                pass
        return
    if frame.method != frames.DATA:
        return
    started = time.monotonic()
    try:
        payload = reasm.feed(frame)
    except frames.FrameError:
        log.warning("机器人「%s」收到对不上的分片，丢掉", name)
        return
    if payload is None:  # 分片还没齐
        return
    event = _load(payload)
    data = None
    if event is None:
        log.warning("机器人「%s」收到的事件不是 JSON 对象，已回执并丢弃", name)
    else:
        data = _dispatch(handler, event, name)
    elapsed = int((time.monotonic() - started) * 1000)
    await ws.send(frames.encode(_ack(frame, data, elapsed, name)))


async def _read(ws: Any, config: dict[str, float], handler: Handler, name: str) -> None:
    reasm = frames.Reassembler()
    try:
        async for raw in ws:
            await _on_message(ws, raw, reasm, config, handler, name)
    except ConnectionClosed:
        return


async def _session(ws: Any, service_id: int, config: dict[str, float], handler: Handler, stop: asyncio.Event, name: str) -> None:
    """连上之后的一辈子：心跳、收帧、等 stop。三者谁先结束都收摊：取消另外两个、关连接。"""
    pinger = asyncio.ensure_future(_pinger(ws, service_id, config))
    reader = asyncio.ensure_future(_read(ws, config, handler, name))
    stopper = asyncio.ensure_future(stop.wait())
    tasks = (pinger, reader, stopper)
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in (reader, pinger):
            if task.done() and not task.cancelled():
                exc = task.exception()
                if exc is not None and not isinstance(exc, ConnectionClosed):
                    log.warning("机器人「%s」的连接出错：%s", name, type(exc).__name__)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await ws.close()
        except Exception:  # noqa: BLE001, S110 —— 已经断了的连接关不关都无所谓
            pass


async def run_connection(
    client: BotClient,
    platform: str,
    handler: Handler,
    on_status: Callable[[str, str], None],
    *,
    stop: asyncio.Event,
    sleep: Callable[[float], Any] = asyncio.sleep,
    rng: Callable[[], float] = random.random,
    connect: Any = None,
    name: str = "",
) -> None:
    """一条连接的一生；``stop`` 置位才返回（永不放弃）。``sleep`` 只用于重连前的等待（测试注入）；
    ``name`` 只用来写日志。``on_status(state, reason)``：``connecting`` / ``connected`` / ``error``。"""
    config: dict[str, float] = dict(DEFAULTS)

    def report(state: str, reason: str) -> None:
        try:
            on_status(state, reason)
        except Exception as exc:  # noqa: BLE001 —— 状态回调的毛病不许断了连接
            log.warning("机器人「%s」的状态回调出错：%s", name, type(exc).__name__)

    async def pause(seconds: float) -> None:
        """等这么久，``stop`` 置位就提前醒。"""
        if stop.is_set():
            return
        waits = (asyncio.ensure_future(sleep(seconds)), asyncio.ensure_future(stop.wait()))
        try:
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in waits:
                task.cancel()
            await asyncio.gather(*waits, return_exceptions=True)

    async def one_round() -> bool:
        """取地址、连、跑到断。回 ``True`` = 连上过又断了；``False`` = 是 stop 让它停的。"""
        url, endpoint_config = await asyncio.to_thread(client.ws_endpoint)
        _apply(config, endpoint_config)
        if stop.is_set():
            return False
        report("connecting", "")
        ws = await _open(url, connect)
        report("connected", "")
        await _session(ws, _service_id(url), config, handler, stop, name)
        return not stop.is_set()

    while not stop.is_set():
        try:
            dropped = await one_round()
        except Exception as exc:  # noqa: BLE001 —— 任何失败都只是「等一会儿再来」，永不放弃
            reason, rejected = reason_for(exc, platform)
            code = exc.code if isinstance(exc, LarkError) else exc.status if isinstance(exc, HandshakeRejected) else None
            log.warning("机器人「%s」连不上：%s（%s，code=%s）", name, type(exc).__name__, reason, code)
            report("error", reason)
            await pause(REJECTED_RETRY_SECONDS if rejected else config["ReconnectInterval"])
            continue
        if not dropped:
            return
        report("connecting", "")
        await pause(rng() * config["ReconnectNonce"])
