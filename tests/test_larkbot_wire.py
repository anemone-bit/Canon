"""长连接：起真的本地 websockets 服务端（FakeLarkWs），测一条连接的一生。

每条测试自己起一套假 Lark、结束时关干净；等待一律带超时；只连 127.0.0.1，不连外网。
"""

import asyncio
import base64
import json
import logging
import threading
import time
import urllib.request

import pytest
from larkbot_helpers import SECRET, FakeLarkHttp, FakeLarkWs, wait_until

from canon.larkbot import wire
from canon.larkbot.api import BotClient
from canon.notify.lark import LarkError

EVENT = {"schema": "2.0", "header": {"event_type": "im.message.receive_v1"}, "event": {"message": {"content": "你好"}}}


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    """``websockets`` 默认按环境变量 / 系统设置走代理；测试只连 127.0.0.1，不能被带偏。"""
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})


class Conn:
    """在自己的线程与事件循环里跑一条 ``run_connection``（运行时里就是这样），测试线程从外面看它。"""

    def __init__(self, client, *, platform="lark", handler=None, sleep=None, rng=None, name="测试机器人"):
        self.events: list[dict] = []
        self.statuses: list[tuple[str, str]] = []
        self.reply = None
        self.error: BaseException | None = None
        self.done = threading.Event()
        self._ready = threading.Event()
        self._loop = None
        self._stop = None
        self._args = (client, platform, handler or self._record, name)
        self._kw = {k: v for k, v in (("sleep", sleep), ("rng", rng)) if v is not None}
        self.thread = threading.Thread(target=self._run, name="test-conn", daemon=True)
        self.thread.start()
        assert self._ready.wait(3), "连接线程没起来"

    def _record(self, event):
        self.events.append(event)
        return self.reply

    def _run(self):
        try:
            asyncio.run(self._main())
        except BaseException as exc:  # noqa: BLE001 —— run_connection 不该抛：抛了让测试看见
            self.error = exc
        finally:
            self.done.set()

    async def _main(self):
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        self._ready.set()
        client, platform, handler, name = self._args
        await wire.run_connection(
            client, platform, handler, lambda s, r: self.statuses.append((s, r)), stop=self._stop, name=name, **self._kw
        )

    @property
    def states(self) -> list[str]:
        return [s for s, _ in list(self.statuses)]

    def stop(self, timeout: float = 3.0) -> None:
        if not self.done.is_set():
            self._loop.call_soon_threadsafe(self._stop.set)
        assert self.done.wait(timeout), "run_connection 没在时限内返回"
        self.thread.join(timeout)
        assert self.error is None, repr(self.error)


class Lark:
    """一套假 Lark（HTTP + WebSocket）、一个指向它的 BotClient，外加被测的连接们。"""

    def __init__(self):
        self.http = FakeLarkHttp()
        self.ws = FakeLarkWs(self.http)
        self.client = BotClient("https://open.larksuite.com", "cli_test0001", SECRET, request=self.http)
        self.conns: list[Conn] = []

    def conn(self, **kw) -> Conn:
        client = kw.pop("client", self.client)
        conn = Conn(client, **kw)
        self.conns.append(conn)
        return conn

    def close(self):
        try:
            for conn in self.conns:
                conn.stop()
        finally:
            self.ws.close()


@pytest.fixture
def lark():
    world = Lark()
    try:
        yield world
    finally:
        world.close()


def recording_sleep(waits: list):
    """顶替 ``asyncio.sleep``：记下该等多久，真的只等一眨眼。"""

    async def sleep(seconds):
        waits.append(seconds)
        await asyncio.sleep(0.01)

    return sleep


# ── 收发 ──


def test_connect_push_ack_roundtrip(lark):
    conn = lark.conn()
    lark.ws.wait_connected()
    ack = lark.ws.push(EVENT)
    assert conn.events == [EVENT]                      # handler 收到的就是推过去的事件
    assert ack == {"code": 200}                        # 没有 data：处理函数什么都没回
    assert "biz_rt" in dict(lark.ws.acks[-1].headers)  # 回执照抄原帧，帧头末尾多一个 biz_rt
    assert conn.states == ["connecting", "connected"]
    wait_until(lambda: lark.ws.pings >= 1, what="连上就发的第一个心跳")


def test_the_handlers_return_value_rides_in_the_ack_as_base64_data(lark):
    conn = lark.conn()
    conn.reply = {"toast": {"type": "info", "content": "收到"}}
    lark.ws.wait_connected()
    ack = lark.ws.push(EVENT)
    assert ack["code"] == 200
    assert json.loads(base64.b64decode(ack["data"])) == conn.reply


def test_a_fragmented_event_arrives_whole(lark):
    conn = lark.conn()
    lark.ws.wait_connected()
    ack = lark.ws.push(EVENT, fragments=3)
    assert ack == {"code": 200}
    assert conn.events == [EVENT]                      # 三片拼成一个，只调一次
    assert len(lark.ws.acks) == 1                      # 也只回执一次（齐了才回）


def test_pings_follow_the_interval_and_a_pong_can_change_it(lark):
    class Client:  # 与 BotClient 同一个接口：BotClient 只放整数的间隔，要 0.05 秒得自己给
        def ws_endpoint(self):
            return lark.http.ws_url, {"PingInterval": 0.05}

    lark.ws.pong_config = {"PingInterval": 0.05}
    lark.conn(client=Client())
    lark.ws.wait_pings(4)                              # 每 0.05 秒一次：4 个不到 0.3 秒（间隔取了默认的 120 就会在这里超时）
    lark.ws.pong_config = {"PingInterval": 30}         # 之后的 pong 带来新的间隔
    time.sleep(0.25)                                   # 够下一个 pong 回来、新间隔生效
    seen = lark.ws.pings
    time.sleep(0.3)
    assert lark.ws.pings == seen                       # 间隔变成 30 秒：心跳停了


def test_a_pong_with_junk_or_a_zero_interval_changes_nothing_and_does_not_drop_the_connection(lark):
    class Client:
        def ws_endpoint(self):
            return lark.http.ws_url, {"PingInterval": 0.05}

    lark.ws.pong_config = {"PingInterval": 0}          # 0 会让心跳空转：不认
    conn = lark.conn(client=Client())
    lark.ws.wait_pings(2)
    lark.ws.pong_raw = b"not json"
    lark.ws.wait_pings(4)
    lark.ws.pong_raw = b"[1, 2]"
    lark.ws.wait_pings(6)
    lark.ws.pong_raw = None
    lark.ws.pong_config = {"PingInterval": -5, "ReconnectInterval": "x", "ReconnectNonce": True}
    lark.ws.wait_pings(8)                              # 间隔还是 0.05：没被 0 / 垃圾 / 负数改掉
    seen = lark.ws.pings
    time.sleep(0.2)
    assert lark.ws.pings - seen <= 8                   # 0.2 秒里 0.05 一次最多 4 个；空转的话是成百上千
    assert lark.ws.push(EVENT) == {"code": 200} and conn.events == [EVENT]
    assert lark.ws.connections == 1                    # 连接一直没断


def test_garbage_frames_and_non_json_payloads_do_not_drop_the_connection(lark):
    conn = lark.conn()
    lark.ws.wait_connected()
    lark.ws.push_raw(b"\xff\xff")                      # 帧解不开：丢，不回执
    assert lark.ws.push_payload(b"not json") == {"code": 200}   # 不是 JSON：回执 200、不理
    assert lark.ws.push_payload(b"[1, 2]") == {"code": 200}     # 是 JSON 但不是对象：同上
    assert lark.ws.push_payload(b"[" * 100_000) == {"code": 200}  # 嵌套深得吓人（解析会递归爆栈）：同上
    assert lark.ws.push_payload(b"\xff\xfe\x00") == {"code": 200}  # 连 UTF-8 都不是：同上
    assert conn.events == []                           # 这些都没交给 handler
    odd = {"header": {}}                               # 残缺的事件（缺字段）：交给 handler，由它认不认
    assert lark.ws.push(odd) == {"code": 200}
    assert lark.ws.push(EVENT) == {"code": 200}        # 之后正常的照样收得到
    assert conn.events == [odd, EVENT]
    assert lark.ws.connections == 1                    # 连接一直没断
    assert conn.states == ["connecting", "connected"]


def test_a_handler_that_raises_still_acks_200_and_the_next_event_is_handled(lark):
    calls = []

    def handler(event):
        calls.append(event)
        if len(calls) == 1:
            raise RuntimeError("炸了")
        return {"toast": {"content": "好"}}

    conn = lark.conn(handler=handler)
    lark.ws.wait_connected()
    assert lark.ws.push(EVENT) == {"code": 200}        # 抛了：当它什么都没回，仍回执 200
    second = lark.ws.push({**EVENT, "n": 2})
    assert json.loads(base64.b64decode(second["data"])) == {"toast": {"content": "好"}}
    assert len(calls) == 2 and lark.ws.connections == 1 and conn.states == ["connecting", "connected"]


def test_a_return_value_that_cannot_be_encoded_still_acks_200(lark):
    conn = lark.conn(handler=lambda event: {"card": {1, 2, 3}})   # 集合编不成 JSON
    lark.ws.wait_connected()
    assert lark.ws.push(EVENT) == {"code": 200}
    assert lark.ws.push(EVENT) == {"code": 200} and lark.ws.connections == 1
    assert conn.states == ["connecting", "connected"]


# ── 断线重连 ──


def test_after_a_drop_it_waits_the_nonce_then_reconnects(lark):
    waits: list = []
    lark.ws.pong_config = {}                           # pong 不带数字：免得它抢在 drop 之前把 ReconnectNonce 改了
    conn = lark.conn(sleep=recording_sleep(waits), rng=lambda: 0.5)
    lark.ws.wait_connected()
    lark.ws.drop()
    lark.ws.wait_connected(2)                          # 等 0.5 * ReconnectNonce 后重新连上
    again = ["connecting", "connected", "connecting", "connecting", "connected"]
    wait_until(lambda: conn.states == again, what="断线 → 等 → 重连后状态回到 connected")
    assert waits == [0.5 * 30]                         # ReconnectNonce 取自端点的 ClientConfig（30）
    assert lark.ws.push(EVENT) == {"code": 200}        # 新连接照常收发


@pytest.mark.parametrize(
    "fail,reason,wait",
    [
        (("ws/endpoint", 514), "App ID 或 Secret 不对", 600),
        (("ws/endpoint", 1000040345), "App ID 或 Secret 不对", 600),       # 飞书上实测：Secret 错
        (("ws/endpoint", 1000040343), "App ID 或 Secret 不对，或平台选错了", 600),  # 实测：App ID 不存在
        (("ws/endpoint", 1000040346), "App ID 不对", 600),                    # 实测：app_id is invalid
        (("ws/endpoint", 1000040351), "平台选错了：这个应用不在 Lark 国际版", 600),
        (("handshake", 514, 1000040350), "连接数超限", 600),
        (("handshake", 403, None), "被禁止使用长连接", 600),
        (("network",), "连不上 Lark", 120),
    ],
)
def test_a_rejection_sets_a_readable_error_and_keeps_retrying(lark, fail, reason, wait):
    waits: list = []

    def break_it():
        if fail[0] == "ws/endpoint":
            lark.http.fail("ws/endpoint", fail[1], times=10**6)
        elif fail[0] == "handshake":
            lark.ws.reject_handshake(fail[1], fail[2])
        else:
            lark.http.explode = OSError("没网")

    def heal():
        lark.http.heal()
        lark.http.explode = None
        lark.ws.reject_handshake(None)

    break_it()
    conn = lark.conn(sleep=recording_sleep(waits))
    wait_until(lambda: any(s == "error" and reason in r for s, r in list(conn.statuses)), what="可读的 error 状态")
    wait_until(lambda: waits, what="第一次重试前的等待")
    assert set(waits) == {wait}                        # 被明确拒绝等 600 秒，其余等 ReconnectInterval（120）
    assert not any(s == "connected" for s in conn.states)
    heal()                                             # 假 Lark 改回正常：下一轮连上
    lark.ws.wait_connected()
    wait_until(lambda: conn.states[-1] == "connected", what="状态变 connected")
    assert conn.statuses[-1] == ("connected", "")


def test_the_endpoint_config_sets_the_retry_interval(lark):
    waits: list = []

    class Client:
        def __init__(self):
            self.calls = 0

        def ws_endpoint(self):
            self.calls += 1
            if self.calls == 1:
                return lark.http.ws_url, {"ReconnectInterval": 7, "ReconnectNonce": 0, "PingInterval": 90}
            raise LarkError("Lark 返回 99999：x", 99999)

    lark.ws.pong_config = {}                           # pong 不带数字：免得它抢在 drop 之前把端点给的数字改了
    conn = lark.conn(client=Client(), sleep=recording_sleep(waits), rng=lambda: 0.9)
    lark.ws.wait_connected()
    lark.ws.drop()
    wait_until(lambda: len(waits) >= 2, what="drop 之后的两次等待")
    assert waits[0] == 0.0                             # 断线后先等 rng() * ReconnectNonce（这里是 0）
    assert waits[1] == 7                               # 再失败就每 ReconnectInterval 一次（端点给的 7）
    assert ("error", "Lark 返回 99999") in conn.statuses


# ── 停 ──


def test_stop_closes_the_connection_promptly(lark):
    conn = lark.conn()
    lark.ws.wait_connected()
    started = time.monotonic()
    conn.stop()
    lark.ws.wait_closed()
    assert time.monotonic() - started < 1.0
    assert conn.states == ["connecting", "connected"]  # 停下时不再报状态：之后显示什么是运行时的事
    assert lark.ws.open_count == 0


def test_stop_also_cuts_a_long_wait_short(lark):
    lark.http.fail("ws/endpoint", 514, times=10**6)
    conn = lark.conn()                                 # 不注入 sleep：真等 600 秒
    wait_until(lambda: "error" in conn.states, what="error 状态")
    started = time.monotonic()
    conn.stop()
    assert time.monotonic() - started < 1.0


# ── 日志 ──


def test_no_log_line_ever_carries_the_event_body(lark, caplog):
    caplog.set_level(logging.DEBUG, logger="canon")

    def boom(event):
        raise RuntimeError("炸了 " + event["event"]["message"]["content"])

    lark.http.fail("ws/endpoint", 99999, "MSGSENTINEL", times=1)   # 先让取地址失败一次：Lark 的 msg 也不许进日志
    waits: list = []
    conn = lark.conn(handler=boom, sleep=recording_sleep(waits))
    lark.ws.wait_connected()
    body = {"header": {"event_type": "im.message.receive_v1"}, "event": {"message": {"content": "QSENTINEL7781 退款审核"}}}
    lark.ws.push(body)                                 # handler 抛的异常文本里带着 QSENTINEL
    lark.ws.push({**body, "header": {"event_type": "QSENTINEL7781 乱写的类型"}})  # 事件类型是对方给的，也不原样写
    lark.ws.push_payload(b"not json QSENTINEL7781")
    lark.ws.push_payload(b'["QSENTINEL7781"]')
    lark.ws.push_raw(b"\xff\xffQSENTINEL7781")
    lark.ws.push(EVENT)                                # 收尾：保证上面几条都处理完了
    text = caplog.text
    assert "QSENTINEL" not in text and "MSGSENTINEL" not in text
    assert "RuntimeError" in text and "im.message.receive_v1" in text    # 日志有，只是只有类型名与事件类型
    for secret in (SECRET, "AKSENTINEL", "TICKETSENTINEL", "127.0.0.1"):  # Secret、连接凭证、地址都不进日志
        assert secret not in text
    assert all("QSENTINEL" not in r for _, r in conn.statuses)


# ── reason_for ──


@pytest.mark.parametrize(
    "exc,platform,want",
    [
        (LarkError("x", 1000040351), "lark", ("平台选错了：这个应用不在 Lark 国际版", True)),
        (LarkError("x", 1000040351), "feishu", ("平台选错了：这个应用不在飞书", True)),
        (LarkError("Lark 返回 1：Incorrect domain name", 1), "feishu", ("平台选错了：这个应用不在飞书", True)),
        (LarkError("x", 514), "lark", ("App ID 或 Secret 不对", True)),
        (LarkError("x", 1000040344), "lark", ("App ID 或 Secret 不对", True)),
        (LarkError("x", 1000040345), "lark", ("App ID 或 Secret 不对", True)),
        (LarkError("x", 1000040343), "lark", ("App ID 或 Secret 不对，或平台选错了", True)),
        (LarkError("app_id is invalid", 1000040346), "lark", ("App ID 不对", True)),   # 飞书上实测：App ID 无效
        (wire.HandshakeRejected(514, None), "lark", ("App ID 或 Secret 不对", True)),
        (wire.HandshakeRejected(514, 1000040344), "lark", ("App ID 或 Secret 不对", True)),
        (wire.HandshakeRejected(514, 1000040350), "lark", ("连接数超限（同一个应用最多 50 条连接）", True)),
        (LarkError("x", 1000040350), "lark", ("连接数超限（同一个应用最多 50 条连接）", True)),
        (wire.HandshakeRejected(403, None), "lark", ("这个应用被禁止使用长连接", True)),
        (LarkError("x", 403), "lark", ("这个应用被禁止使用长连接", True)),
        (LarkError("连不上 Lark：OSError"), "lark", ("连不上 Lark", False)),
        (OSError("boom"), "lark", ("连不上 Lark", False)),
        (LarkError("x", 99991), "lark", ("Lark 返回 99991", False)),
        (wire.HandshakeRejected(500, None), "lark", ("Lark 拒绝了连接（500）", False)),
    ],
)
def test_reason_for_reads_the_error_into_one_plain_sentence(exc, platform, want):
    assert wire.reason_for(exc, platform) == want
