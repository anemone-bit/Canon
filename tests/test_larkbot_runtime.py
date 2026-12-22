"""运行时：一个后台线程、每个启用的机器人一条真的（本地）长连接，随 bot 表对账。

每个机器人一个 FakeLarkWs（各占一个 127.0.0.1 端口）；Lark 的 HTTP 一侧由 ``request`` 按 App ID 分给各自的 FakeLarkHttp。
等待一律带超时；每条测试自己起、结束时把运行时与假服务端都关掉；不连外网。
"""

import asyncio
import base64
import json
import sqlite3
import threading
import time
import urllib.request
from types import SimpleNamespace

import pytest
from conftest import ScriptedProvider, text_turn
from larkbot_helpers import FakeLarkHttp, FakeLarkWs, base, ensure_role, make_bot, message_event, save_bots, wait_until

from canon.core import appconfig
from canon.larkbot import cards, runtime, sessions, store
from canon.larkbot.api import BotClient
from canon.larkbot.runtime import Runtime

EVENT = {"schema": "2.0", "header": {"event_type": "im.message.receive_v1"}, "event": {"message": {"content": "你好"}}}
NEW_SECRET = "NEWSECRETSENTINEL2"


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    """``websockets`` 默认按环境变量 / 系统设置走代理；测试只连 127.0.0.1，不能被带偏。"""
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})


class World:
    """库、几个机器人、每个 App ID 一套假 Lark，以及被测的运行时。"""

    def __init__(self, conn, tmp_path):
        self.conn = conn
        self.base = base(tmp_path)
        ensure_role(conn, "support", ["support"])
        ensure_role(conn, "dev", ["services"])
        self.https: dict[str, FakeLarkHttp] = {}
        self.wss: dict[str, FakeLarkWs] = {}
        self.rt: Runtime | None = None
        #: ``factory`` 造过的运行时（``runtime.apply`` 用）：收尾时一并停掉
        self.made: list[Runtime] = []

    def request(self, method, url, headers, body, timeout):
        """按请求体里的 App ID 分给各自的假 Lark（取地址是 AppID，取 token 是 app_id）。"""
        data = json.loads(body) if body else {}
        app_id = data.get("AppID") or data.get("app_id")
        return self.https[app_id](method, url, headers, body, timeout)

    def lark(self, app_id: str) -> tuple[FakeLarkHttp, FakeLarkWs]:
        """这个 App ID 的假 Lark（没有就起一套）。"""
        if app_id not in self.https:
            self.https[app_id] = FakeLarkHttp()
            self.wss[app_id] = FakeLarkWs(self.https[app_id])
        return self.https[app_id], self.wss[app_id]

    def bot(self, name: str, app_id: str, *, enabled: bool = True, **kw) -> store.Bot:
        bot = make_bot(self.conn, self.base, name, app_id=app_id, **kw)
        if not enabled:
            bot, _ = store.update_bot(self.conn, self.base, bot.id, enabled=False, actor="t")
        return bot

    def runtime(self, **kw) -> Runtime:
        self.rt = Runtime(self.base, request=self.request, **kw)
        return self.rt

    def factory(self, settings, *, request=None) -> Runtime:
        """给 ``runtime.apply`` 的造法：按 apply 传进来的 Settings 造，Lark 一律是假的（默认按 App ID 分给各自的假 Lark）。"""
        rt = Runtime(settings, request=request or self.request)
        self.made.append(rt)
        return rt

    def close(self):
        try:
            for rt in [*self.made, *([self.rt] if self.rt is not None else [])]:
                rt.stop()
        finally:
            for ws in self.wss.values():
                ws.close()


@pytest.fixture
def world(conn, tmp_path):
    w = World(conn, tmp_path)
    try:
        yield w
    finally:
        w.close()


def state_of(rt: Runtime, bot: store.Bot) -> str:
    return rt.status(bot.id)["state"]


def loop_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == runtime.THREAD_NAME]


# ── 起 ──


def test_start_connects_every_enabled_bot_and_skips_the_rest(world):
    good = world.bot("客服助手", "cli_good")
    off = world.bot("停用的", "cli_off", enabled=False)
    broken = world.bot("坏密钥", "cli_broken")
    world.conn.execute("UPDATE bot SET secret_enc = 'v1:garbage' WHERE id = ?", (broken.id,))   # 改坏密文
    _, ws = world.lark("cli_good")
    rt = world.runtime()
    rt.start()
    ws.wait_connected()
    wait_until(lambda: state_of(rt, good) == "connected", what="启用的连上")
    assert state_of(rt, off) == "disabled"
    status = rt.status(broken.id)
    assert status["state"] == "error" and "密钥解不开" in status["reason"]
    assert ws.connections == 1                         # 就这一条连接：停用的、解不开的都没连
    assert isinstance(rt.client(good.id), BotClient) and rt.client(off.id) is None and rt.client(broken.id) is None
    assert rt.bot(good.id).name == "客服助手" and rt.bot(off.id).enabled is False and rt.bot(999) is None
    assert rt.status(999) == {"state": "disabled", "reason": "", "since": None}   # 不认识的 id 不抛
    assert rt.status(good.id)["since"]                 # 北京时间的 ISO 串
    assert ws.push(EVENT) == {"code": 200}             # 没接分流之前，处理函数什么都不做
    c = rt.open()                                      # open() 给一条新连接，live() 叠上后台设置
    try:
        assert rt.live(c).lark_bots_enabled is True
    finally:
        c.close()


def test_events_reach_the_handler_with_the_right_bot_id(world):
    a = world.bot("甲", "cli_a")
    b = world.bot("乙", "cli_b", roles=("dev",))
    ws_a, ws_b = world.lark("cli_a")[1], world.lark("cli_b")[1]
    seen: list = []

    def handler(bot_id, event):
        seen.append((bot_id, event))
        return {"toast": {"content": f"from {bot_id}"}}

    rt = world.runtime()
    rt.handler = handler                               # start 之前设、之后设都行：每次现取
    rt.start()
    ws_a.wait_connected()
    ws_b.wait_connected()
    ack_a = ws_a.push({**EVENT, "who": "a"})
    ack_b = ws_b.push({**EVENT, "who": "b"})
    assert seen == [(a.id, {**EVENT, "who": "a"}), (b.id, {**EVENT, "who": "b"})]
    assert json.loads(base64.b64decode(ack_a["data"])) == {"toast": {"content": f"from {a.id}"}}   # 返回值进回执
    assert json.loads(base64.b64decode(ack_b["data"])) == {"toast": {"content": f"from {b.id}"}}


# ── 对账 ──


def test_reconcile_starts_stops_and_swaps_connections(world):
    a = world.bot("甲", "cli_a")
    ws_a = world.lark("cli_a")[1]
    changed: list = []
    rt = world.runtime()
    rt.on_change.append(changed.append)
    rt.start()
    ws_a.wait_connected()

    # 新增 → 连上（第一次读库没有上一版，on_change 不调）
    b = world.bot("乙", "cli_b")
    http_b, ws_b = world.lark("cli_b")
    rt.reconcile()
    ws_b.wait_connected()
    wait_until(lambda: state_of(rt, b) == "connected", what="新增的连上")
    assert changed == []

    # 停用 → 断开、on_change 被调、状态 disabled
    store.update_bot(world.conn, world.base, a.id, enabled=False, actor="t")
    rt.reconcile()
    ws_a.wait_closed()
    wait_until(lambda: changed == [a.id], what="on_change 被调")
    assert state_of(rt, a) == "disabled" and rt.client(a.id) is None and rt.bot(a.id).enabled is False

    # 换 Secret（App ID 不变）→ 旧连接断、新连接起，新连接用新 Secret 取地址
    store.update_bot(world.conn, world.base, b.id, app_secret=NEW_SECRET, actor="t")
    rt.reconcile()
    ws_b.wait_closed()
    ws_b.wait_connected(2)
    wait_until(lambda: state_of(rt, b) == "connected", what="换 Secret 后重新连上")
    endpoint_calls = [d for _, p, d in http_b.raw if p == "/callback/ws/endpoint"]
    assert [d["AppSecret"] for d in endpoint_calls][-1] == NEW_SECRET
    assert changed == [a.id]                           # 换 Secret 不算 on_change

    # 重新启用 → 又连上（enabled 由假变真不触发 on_change）
    store.update_bot(world.conn, world.base, a.id, enabled=True, actor="t")
    rt.reconcile()
    ws_a.wait_connected(2)
    wait_until(lambda: state_of(rt, a) == "connected", what="重新启用后连上")
    assert changed == [a.id]

    # 删除 → 断开、on_change 被调、状态变回「不认识」
    store.delete_bot(world.conn, b.id)
    rt.reconcile()
    ws_b.wait_closed(2)
    wait_until(lambda: changed == [a.id, b.id], what="删除也调 on_change")
    wait_until(lambda: rt.bot(b.id) is None, what="快照里没有了")
    assert rt.status(b.id) == {"state": "disabled", "reason": "", "since": None}


def test_changing_roles_fires_on_change_without_reconnecting(world):
    bot = world.bot("甲", "cli_a")
    ws = world.lark("cli_a")[1]
    changed: list = []
    rt = world.runtime()
    rt.on_change.append(changed.append)
    rt.start()
    ws.wait_connected()
    wait_until(lambda: state_of(rt, bot) == "connected", what="连上")
    store.update_bot(world.conn, world.base, bot.id, roles=["dev"], actor="t")
    rt.reconcile()
    wait_until(lambda: changed == [bot.id], what="改了角色，on_change 被调")
    time.sleep(0.1)                                    # 要是它错误地重连了，这点时间够它露馅
    assert (ws.connections, ws.closed) == (1, 0)
    assert rt.bot(bot.id).roles == ("dev",) and state_of(rt, bot) == "connected"


def test_load_alone_refreshes_the_snapshot_and_fires_on_change(world):
    a = world.bot("甲", "cli_a")
    off = world.bot("停用的", "cli_off", enabled=False)
    changed: list = []
    rt = world.runtime()
    rt.on_change.append(changed.append)
    rt.load()                                          # 第一次读库：没有上一版，不调；也不起连接
    assert changed == [] and loop_threads() == [] and world.wss == {}
    assert rt.bot(a.id).roles == ("support",) and isinstance(rt.client(a.id), BotClient) and rt.client(off.id) is None
    assert state_of(rt, a) == "off" and state_of(rt, off) == "disabled"   # 没起过连接：启用的是 off

    store.update_bot(world.conn, world.base, a.id, roles=["dev"], actor="t")
    rt.load()
    assert changed == [a.id] and rt.bot(a.id).roles == ("dev",)           # load() 与对账同一段：照样调
    store.update_bot(world.conn, world.base, a.id, enabled=False, actor="t")
    rt.reconcile()                                     # 没 start 过：reconcile 就等同 load()
    assert changed == [a.id, a.id] and state_of(rt, a) == "disabled" and rt.client(a.id) is None
    store.delete_bot(world.conn, off.id)
    rt.load()
    assert changed == [a.id, a.id, off.id] and rt.bot(off.id) is None
    rt.load()
    assert changed == [a.id, a.id, off.id]             # 没变就不调


def test_disabling_deleting_or_changing_roles_clears_that_bots_sessions_only(world):
    a, b, c = world.bot("甲", "cli_a"), world.bot("乙", "cli_b"), world.bot("丙", "cli_c")
    rt = world.runtime()
    rt.load()                                          # 第一次读库：on_change 不调，会话不动

    def talk(bot, who="ou_x", chat=""):
        rt.sessions.commit(sessions.key(bot.id, who, chat), question="问", answer="答", pointers=[],
                           memo=sessions.Memo("问", (), (), "om_1"))

    def has(bot, who="ou_x", chat=""):
        return rt.sessions.has_history(sessions.key(bot.id, who, chat))

    for bot in (a, b, c):
        talk(bot)
    talk(a, "ou_y", "oc_g")                            # 甲在群里还有一个人
    rt.load()
    assert len(rt.sessions) == 4                       # 没变化：不清

    store.update_bot(world.conn, world.base, a.id, enabled=False, actor="t")   # 停用：甲的全清（私聊与群里的）
    rt.load()
    assert not has(a) and not has(a, "ou_y", "oc_g") and has(b) and has(c) and len(rt.sessions) == 2

    store.update_bot(world.conn, world.base, b.id, roles=["dev"], actor="t")   # 改角色：乙的清，丙的还在
    rt.load()
    assert not has(b) and has(c) and len(rt.sessions) == 1

    store.delete_bot(world.conn, c.id)                 # 删除：丙的也清
    rt.load()
    assert not has(c) and len(rt.sessions) == 0


def test_a_failing_on_change_callback_neither_stops_the_others_nor_the_reconcile(world):
    bot = world.bot("甲", "cli_a")
    got: list = []

    def broken(bot_id):
        raise RuntimeError("回调炸了")

    rt = world.runtime()
    rt.on_change[:] = [broken, got.append]
    rt.load()
    store.update_bot(world.conn, world.base, bot.id, enabled=False, actor="t")
    rt.load()
    assert got == [bot.id] and rt.bot(bot.id).enabled is False


def test_one_bot_failing_does_not_touch_the_other(world):
    a = world.bot("甲", "cli_a")
    b = world.bot("乙", "cli_b")
    http_a, ws_a = world.lark("cli_a")
    _, ws_b = world.lark("cli_b")
    http_a.fail("ws/endpoint", 514, times=10**6)       # 甲的 Lark 不认它的 Secret
    boom = {a.id}

    def handler(bot_id, event):
        if bot_id in boom:
            raise RuntimeError("甲的处理函数炸了")
        return {"toast": {"content": "好"}}

    rt = world.runtime()
    rt.handler = handler
    rt.start()
    ws_b.wait_connected()
    wait_until(lambda: state_of(rt, a) == "error" and state_of(rt, b) == "connected", what="甲 error、乙 connected")
    assert "App ID 或 Secret 不对" in rt.status(a.id)["reason"]
    assert ws_a.connections == 0
    assert json.loads(base64.b64decode(ws_b.push(EVENT)["data"])) == {"toast": {"content": "好"}}

    http_a.heal()                                      # 甲的毛病好了：重连按钮让它马上再试，不等 600 秒
    rt.reconnect(a.id)
    ws_a.wait_connected()
    wait_until(lambda: state_of(rt, a) == "connected", what="甲连上")
    assert ws_a.push(EVENT) == {"code": 200}           # 甲的处理函数抛了：仍回执 200
    assert json.loads(base64.b64decode(ws_b.push(EVENT)["data"])) == {"toast": {"content": "好"}}   # 乙不受影响
    assert (ws_b.connections, ws_b.closed) == (1, 0)


def test_a_late_report_from_a_stopped_connection_does_not_overwrite_the_status(world, monkeypatch):
    async def fake(client, platform, handler, on_status, *, stop, **kw):
        on_status("connected", "")
        await stop.wait()
        on_status("error", "迟到的报告")                # 被停掉之后才报：不算数

    monkeypatch.setattr(runtime.wire, "run_connection", fake)
    bot = world.bot("甲", "cli_a")
    rt = world.runtime()
    rt.start()
    wait_until(lambda: state_of(rt, bot) == "connected", what="连上")
    store.update_bot(world.conn, world.base, bot.id, enabled=False, actor="t")
    rt.reconcile()
    wait_until(lambda: state_of(rt, bot) == "disabled", what="停用")
    time.sleep(0.1)                                    # 迟到的报告早该到了
    status = rt.status(bot.id)
    assert (status["state"], status["reason"]) == ("disabled", "")


def test_a_connection_task_that_raises_is_contained_and_retried(world, monkeypatch, caplog):
    monkeypatch.setattr(runtime, "RESTART_SECONDS", 0.05)
    a, b = world.bot("甲", "cli_a"), world.bot("乙", "cli_b")
    tries: list = []

    async def fake(client, platform, handler, on_status, *, stop, name="", **kw):
        if name == "甲":
            tries.append(1)
            raise RuntimeError("APPSECRETSENTINEL0001 不该出现在任何地方")
        on_status("connected", "")
        await stop.wait()

    monkeypatch.setattr(runtime.wire, "run_connection", fake)
    rt = world.runtime()
    rt.start()
    wait_until(lambda: len(tries) >= 3, what="甲的任务炸了之后一再重试")
    assert rt.status(a.id)["state"] == "error" and "连接出错" in rt.status(a.id)["reason"]
    assert "SENTINEL" not in rt.status(a.id)["reason"] and "SENTINEL" not in caplog.text   # 异常文本不进状态也不进日志
    assert "RuntimeError" in caplog.text               # 日志只有类型名
    assert state_of(rt, b) == "connected"              # 乙不受影响
    assert len(loop_threads()) == 1                    # 循环没死、没重起


def test_reconnect_drops_and_redials(world):
    bot = world.bot("甲", "cli_a")
    ws = world.lark("cli_a")[1]
    rt = world.runtime()
    rt.start()
    ws.wait_connected()
    wait_until(lambda: state_of(rt, bot) == "connected", what="连上")
    rt.reconnect(bot.id)                               # 不等 ReconnectNonce：断了马上重拨
    ws.wait_closed()
    ws.wait_connected(2)
    wait_until(lambda: state_of(rt, bot) == "connected" and ws.open_count == 1, what="重拨后连上")
    rt.reconnect(999)                                  # 不认识的 id：什么也不发生
    assert ws.push(EVENT) == {"code": 200}


def test_reconcile_is_safe_from_any_thread(world):
    bot = world.bot("甲", "cli_a")
    ws = world.lark("cli_a")[1]
    rt = world.runtime()
    rt.start()
    ws.wait_connected()
    errors: list = []

    def hammer():
        try:
            for _ in range(5):
                rt.reconcile()
                rt.status(bot.id)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=hammer) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(3)
    assert errors == []
    wait_until(lambda: state_of(rt, bot) == "connected", what="还连着")
    time.sleep(0.1)
    assert (ws.connections, ws.closed) == (1, 0)       # 什么都没变：对账不动连接


def test_the_loop_restarts_after_an_unexpected_exit_and_every_bot_goes_back_to_connecting(world, monkeypatch):
    monkeypatch.setattr(runtime, "RESTART_SECONDS", 0.3)
    bot = world.bot("甲", "cli_a")
    ws = world.lark("cli_a")[1]
    real_sync = Runtime._sync
    calls: list = []

    async def flaky(self):
        calls.append(1)
        if len(calls) == 2:                            # 第二次对账（reconcile 触发的）让整个循环炸掉
            raise RuntimeError("循环炸了")
        return await real_sync(self)                   # 对账的结果（读库成没成）原样交回去

    monkeypatch.setattr(Runtime, "_sync", flaky)
    rt = world.runtime()
    rt.start()
    ws.wait_connected()
    wait_until(lambda: state_of(rt, bot) == "connected", what="连上")
    rt.reconcile()
    ws.wait_closed()                                   # 循环退出时连接被收掉
    wait_until(lambda: state_of(rt, bot) == "connecting", what="状态全部回到 connecting")
    ws.wait_connected(2)                               # 等了 RESTART_SECONDS 之后重起，又连上
    wait_until(lambda: state_of(rt, bot) == "connected", what="重起后又连上")
    assert len(loop_threads()) == 1


# ── 总入口 ──


@pytest.mark.parametrize("kw", [{"lark_bots_enabled": False}, {"secret_key": ""}, {"secret_key": "不是合法的主密钥"}])
def test_apply_returns_none_when_not_runnable(tmp_path, kw):
    app = SimpleNamespace(state=SimpleNamespace())
    assert runtime.apply(base(tmp_path, **kw), app) is None     # 开关关 / 没主密钥 / 主密钥不合法
    assert loop_threads() == []                        # 没有名叫 larkbot-loop 的线程
    assert app.state.larkbot is None                   # 原来没有这个属性也置上


def test_apply_attaches_to_the_app_and_is_idempotent(world):
    app = SimpleNamespace(state=SimpleNamespace())
    rt = runtime.apply(world.base, app)                # 库里没有机器人：不会去连任何地方
    assert rt is not None and app.state.larkbot is rt
    world.rt = rt                                      # 收尾时由夹具停掉
    assert len(loop_threads()) == 1 and loop_threads()[0].daemon
    rt.start()                                         # 幂等：不会再起一条线程
    assert len(loop_threads()) == 1
    rt.stop()
    assert loop_threads() == []
    rt.stop()                                          # 停两次也不要紧


def test_stop_closes_the_connections_and_ends_the_thread(world):
    bot = world.bot("甲", "cli_a")
    off = world.bot("停用的", "cli_off", enabled=False)
    ws = world.lark("cli_a")[1]
    rt = world.runtime()
    rt.start()
    ws.wait_connected()
    wait_until(lambda: state_of(rt, bot) == "connected", what="连上")
    started = time.monotonic()
    rt.stop()
    assert time.monotonic() - started < 2.0 and loop_threads() == []
    ws.wait_closed()
    assert state_of(rt, bot) == "off" and state_of(rt, off) == "disabled"   # 停了：启用的显示「没在运行」
    rt.start()                                         # 停了还能再起
    ws.wait_connected(2)
    wait_until(lambda: state_of(rt, bot) == "connected", what="再起之后又连上")


# ── 读库：start 返回时快照就在；读库失败过一阵自己再读 ──


def flaky_refresh(monkeypatch, failures: int) -> list:
    """让 ``_refresh`` 的前 ``failures`` 次抛错（异常文本带特征串），之后恢复；回调用记录。"""
    real = Runtime._refresh
    calls: list = []

    def flaky(self):
        calls.append(1)
        if len(calls) <= failures:
            raise sqlite3.OperationalError("APPSECRETSENTINEL0001 database is locked")
        return real(self)

    monkeypatch.setattr(Runtime, "_refresh", flaky)
    return calls


def test_start_primes_the_snapshot_so_an_enabled_bot_is_never_shown_as_disabled(world, monkeypatch):
    good = world.bot("客服助手", "cli_good")
    off = world.bot("停用的", "cli_off", enabled=False)
    broken = world.bot("坏密钥", "cli_broken")
    world.conn.execute("UPDATE bot SET secret_enc = 'v1:garbage' WHERE id = ?", (broken.id,))
    _, ws = world.lark("cli_good")
    gate = threading.Event()
    real_sync = Runtime._sync

    async def gated(self):                             # 循环线程的第一次读库被拖住：start() 返回时它一定还没读过
        await asyncio.to_thread(gate.wait, 3)
        return await real_sync(self)

    monkeypatch.setattr(Runtime, "_sync", gated)
    rt = world.runtime()
    rt.start()
    try:
        assert state_of(rt, good) == "connecting"      # 不是 disabled：start() 自己先把快照读好了
        assert state_of(rt, off) == "disabled"
        assert rt.status(broken.id)["state"] == "error" and "密钥解不开" in rt.status(broken.id)["reason"]
        assert isinstance(rt.client(good.id), BotClient) and rt.bot(good.id).name == "客服助手"
        assert ws.connections == 0                     # 连接是循环起的，这时它还被拖着
    finally:
        gate.set()
    ws.wait_connected()
    wait_until(lambda: state_of(rt, good) == "connected", what="放行之后连上")
    assert ws.connections == 1                         # start() 里那次读库只刷快照，没有起第二条连接


def test_a_failed_first_read_is_retried_by_the_loop_without_anyone_reconciling(world, monkeypatch, caplog):
    monkeypatch.setattr(runtime, "RESTART_SECONDS", 0.05)
    bot = world.bot("甲", "cli_a")
    ws = world.lark("cli_a")[1]
    calls = flaky_refresh(monkeypatch, 2)              # start() 里那次、循环里的第一次，都读不了
    rt = world.runtime()
    rt.start()                                         # start() 读库失败：不抛
    assert state_of(rt, bot) in ("connecting", "connected")   # 还没读到库，也不能说成 disabled
    ws.wait_connected()                                # 不调 reconcile()：循环过一小会儿自己再读
    wait_until(lambda: state_of(rt, bot) == "connected", what="自己再读之后连上")
    assert len(calls) >= 3 and ws.connections == 1
    assert "OperationalError" in caplog.text           # 读库失败只记异常类型名
    assert "SENTINEL" not in caplog.text


def test_a_failed_read_later_on_is_retried_too(world, monkeypatch):
    monkeypatch.setattr(runtime, "RESTART_SECONDS", 0.05)
    a = world.bot("甲", "cli_a")
    ws_a = world.lark("cli_a")[1]
    rt = world.runtime()
    rt.start()
    ws_a.wait_connected()
    wait_until(lambda: state_of(rt, a) == "connected", what="连上")
    b = world.bot("乙", "cli_b")
    ws_b = world.lark("cli_b")[1]
    calls = flaky_refresh(monkeypatch, 2)              # reconcile() 里那次、循环里的那次，都读不了
    rt.reconcile()                                     # 不抛
    ws_b.wait_connected()                              # 只有这一次 reconcile()，之后全靠循环自己再读
    wait_until(lambda: state_of(rt, b) == "connected", what="乙在读库失败之后连上")
    assert len(calls) >= 3 and state_of(rt, a) == "connected" and (ws_a.connections, ws_a.closed) == (1, 0)


def test_status_never_raises_even_before_the_first_read(world, monkeypatch):
    monkeypatch.setattr(runtime, "RESTART_SECONDS", 0.05)
    bot = world.bot("甲", "cli_a")
    world.lark("cli_a")
    flaky_refresh(monkeypatch, 10**6)                  # 一直读不了
    rt = world.runtime()
    rt.start()
    for _ in range(5):
        assert rt.status(bot.id)["state"] == "connecting"   # 快照还是空的：启用的也不显示成 disabled
        assert rt.status(object())["state"] in ("connecting", "disabled")   # 乱七八糟的 id 也不抛
        time.sleep(0.02)
    assert rt.bot(bot.id) is None and rt.client(bot.id) is None


# ── 群：机器人自己的 open_id、已开通群的内存快照 ──


def test_the_bot_learns_its_own_open_id_once_connected(world, caplog):
    bot = world.bot("甲", "cli_a")
    http, ws = world.lark("cli_a")
    http.fail("/open-apis/bot/v3/info", 99991, "x")            # 第一次取不到：只记日志，连接照常是 connected
    rt = world.rt = Runtime(world.base, request=http)          # 取机器人自己是不带请求体的 GET：单个机器人直接用它的假 Lark
    assert rt.bot(bot.id) is None and store.get_bot(world.conn, bot.id).open_id == ""
    rt.start()
    ws.wait_connected()
    wait_until(lambda: "LarkError" in caplog.text, what="取不到的那一次留了日志")
    assert state_of(rt, bot) == "connected" and rt.bot(bot.id).open_id == "" and store.get_bot(world.conn, bot.id).open_id == ""
    assert "SENTINEL" not in caplog.text
    rt.reconnect(bot.id)                                       # 下一次连上再取
    ws.wait_connected(2)
    wait_until(lambda: rt.bot(bot.id).open_id == http.bot_open_id, what="快照里有了机器人自己的 open_id")
    assert store.get_bot(world.conn, bot.id).open_id == http.bot_open_id and state_of(rt, bot) in ("connecting", "connected")
    wait_until(lambda: state_of(rt, bot) == "connected", what="仍然连着")
    assert sum(1 for _, path, _ in http.calls if path == "/open-apis/bot/v3/info") == 2


def test_an_open_id_already_known_is_not_fetched_again(world):
    bot = world.bot("甲", "cli_a")
    http, ws = world.lark("cli_a")
    store.set_open_id(world.conn, bot.id, "ou_known")
    rt = world.rt = Runtime(world.base, request=http)
    rt.start()
    ws.wait_connected()
    wait_until(lambda: state_of(rt, bot) == "connected", what="连上")
    rt.reconnect(bot.id)
    ws.wait_connected(2)
    wait_until(lambda: state_of(rt, bot) == "connected", what="重连后又连上")
    assert not any(path == "/open-apis/bot/v3/info" for _, path, _ in http.calls) and rt.bot(bot.id).open_id == "ou_known"


def test_chat_allowed_is_a_memory_snapshot_refreshed_by_load_and_reconcile(world):
    a = world.bot("甲", "cli_a")
    b = world.bot("乙", "cli_b", enabled=False)                # 另一个机器人（停用的不连）：同一个 chat_id 在它那里不算开通
    http, ws = world.lark("cli_a")
    rt = world.rt = Runtime(world.base, request=http)
    rt.load()
    assert rt.chat_allowed(a.id, "oc_g") is False and rt.chat_allowed(999, "oc_g") is False
    store.note_pending_chat(world.conn, a.id, "oc_g", asked_by="ou_x")
    rt.load()
    assert rt.chat_allowed(a.id, "oc_g") is False, "待开通不算"
    store.allow_chat(world.conn, a.id, "oc_g", actor="henry")
    assert rt.chat_allowed(a.id, "oc_g") is False, "只看快照：库里改了、没刷新之前不变（分流不读库）"
    rt.load()
    assert rt.chat_allowed(a.id, "oc_g") is True and rt.chat_allowed(b.id, "oc_g") is False and rt.chat_allowed(a.id, "oc_h") is False
    rt.start()                                                 # 线程在跑：reconcile() 在调用方这条线程里先把快照刷好
    ws.wait_connected()
    store.remove_chat(world.conn, a.id, "oc_g")
    rt.reconcile()
    assert rt.chat_allowed(a.id, "oc_g") is False


# ── 终审 F6：连上那一刻取自己的 open_id 失败，隔一阵再取，别一直静默 ──

def count_info(http) -> int:
    return sum(1 for _, path, _ in http.calls if path == "/open-apis/bot/v3/info")


def test_a_failed_open_id_fetch_is_retried_while_the_connection_stays_up(world, monkeypatch):
    monkeypatch.setattr(runtime, "OPEN_ID_RETRY_SECONDS", 0.05)
    bot = world.bot("甲", "cli_a")
    http, ws = world.lark("cli_a")
    http.fail("/open-apis/bot/v3/info", 99991, "x", times=2)
    rt = world.rt = Runtime(world.base, request=http)
    rt.start()
    ws.wait_connected()
    wait_until(lambda: rt.bot(bot.id).open_id == http.bot_open_id, what="没重连也取到了：隔一阵自己再取")
    assert count_info(http) == 3 and ws.connections == 1 and store.get_bot(world.conn, bot.id).open_id == http.bot_open_id
    assert rt.status(bot.id)["state"] == "connected" and rt.status(bot.id)["reason"] == "", "取到了：说明撤掉"


def test_while_the_open_id_is_missing_the_status_says_so_and_the_failure_is_logged_once(world, monkeypatch, caplog):
    monkeypatch.setattr(runtime, "OPEN_ID_RETRY_SECONDS", 0.05)
    bot = world.bot("甲", "cli_a")
    http, ws = world.lark("cli_a")
    http.fail("/open-apis/bot/v3/info", 99991, "x", times=10_000)
    rt = world.rt = Runtime(world.base, request=http)
    rt.start()
    ws.wait_connected()
    wait_until(lambda: count_info(http) >= 4, what="重试了好几次")
    status = rt.status(bot.id)
    assert status["state"] == "connected" and status["since"] and "没取到机器人自己的 open_id，群里暂时不可用" in status["reason"]
    assert caplog.text.count("没取到自己的 open_id") == 1, "反复失败（比如应用没开机器人能力）不能刷屏：只记第一次"
    http.heal()
    wait_until(lambda: rt.bot(bot.id).open_id == http.bot_open_id, what="好了就取到")
    wait_until(lambda: rt.status(bot.id)["reason"] == "", what="说明撤掉")
    assert rt.status(bot.id)["state"] == "connected"


@pytest.mark.parametrize("how", ["disabled", "deleted", "runtime_stopped"])
def test_the_open_id_retries_stop_when_the_bot_goes_away_or_the_runtime_stops(world, monkeypatch, how):
    monkeypatch.setattr(runtime, "OPEN_ID_RETRY_SECONDS", 0.05)
    bot = world.bot("甲", "cli_a")
    http, ws = world.lark("cli_a")
    http.fail("/open-apis/bot/v3/info", 99991, "x", times=10_000)
    rt = world.rt = Runtime(world.base, request=http)                          # 取机器人自己是不带请求体的 GET：单个机器人直接用它的假 Lark
    rt.start()
    ws.wait_connected()
    wait_until(lambda: count_info(http) >= 3, what="在重试")
    if how == "disabled":
        store.update_bot(world.conn, world.base, bot.id, enabled=False, actor="t"); rt.reconcile()
    elif how == "deleted":
        store.delete_bot(world.conn, bot.id); rt.reconcile()
    else:
        rt.stop()
    wait_until(lambda: rt._learning == {}, what="重试的任务收掉了")
    time.sleep(0.2); seen = count_info(http); time.sleep(0.3)
    assert count_info(http) == seen, "不再取了"


def test_a_reconnect_fetches_the_open_id_straight_away_even_while_the_retry_is_waiting(world, monkeypatch):
    monkeypatch.setattr(runtime, "OPEN_ID_RETRY_SECONDS", 3600.0)             # 重试在睡一个小时
    bot = world.bot("甲", "cli_a")
    http, ws = world.lark("cli_a")
    http.fail("/open-apis/bot/v3/info", 99991, "x")
    rt = world.rt = Runtime(world.base, request=http)
    rt.start()
    ws.wait_connected()
    wait_until(lambda: count_info(http) == 1 and "没取到机器人自己的 open_id" in rt.status(bot.id)["reason"], what="第一次失败")
    rt.reconnect(bot.id)
    ws.wait_connected(2)
    wait_until(lambda: rt.bot(bot.id).open_id == http.bot_open_id, what="重新连上马上再取，不等一个小时")
    assert count_info(http) == 2


# ── 流式卡片用不用得了：运行时记一笔，十分钟后再试；状态行带说明；部署总闸 ──


def connected_bot(world) -> tuple[Runtime, store.Bot, FakeLarkWs]:
    """一个已连接的机器人：open_id 先记好（不去取），状态上没有别的说明。"""
    bot = world.bot("甲", "cli_a")
    store.set_open_id(world.conn, bot.id, "ou_known")
    ws = world.lark("cli_a")[1]
    rt = world.runtime()
    rt.start()
    ws.wait_connected()
    wait_until(lambda: state_of(rt, bot) == "connected", what="连上")
    assert rt.status(bot.id)["reason"] == ""
    return rt, bot, ws


def test_stream_card_availability_is_remembered_for_ten_minutes(world):
    bot = world.bot("甲", "cli_a")
    other = world.bot("乙", "cli_b")
    rt = world.runtime()
    assert rt.clock is time.monotonic and runtime.STREAM_RETRY_SECONDS == 600.0
    now = [1000.0]; rt.clock = lambda: now[0]
    assert rt.stream_usable(bot.id)
    rt.stream_failed(bot.id, 99991672); assert not rt.stream_usable(bot.id)
    assert rt.stream_usable(other.id), "只记这一个机器人"
    now[0] += 599; assert not rt.stream_usable(bot.id)
    now[0] += 2; assert rt.stream_usable(bot.id), "十分钟后再试一次"
    rt.stream_failed(bot.id, 230001); assert not rt.stream_usable(bot.id)
    rt.stream_ok(bot.id); assert rt.stream_usable(bot.id)
    rt.stream_ok(bot.id); rt.stream_ok(999)           # 没有记录的：什么也不发生
    assert rt.stream_usable(bot.id) and rt.stream_usable(999)


def test_changing_credentials_or_removing_the_bot_forgets_the_stream_failure(world):
    a, b = world.bot("甲", "cli_a"), world.bot("乙", "cli_b")
    rt = world.runtime()
    rt.load()
    rt.stream_failed(a.id, 99991672)
    rt.stream_failed(b.id, 99991672)
    rt.load()
    assert not rt.stream_usable(a.id) and not rt.stream_usable(b.id), "凭据没变：记录还在"
    store.update_bot(world.conn, world.base, a.id, app_secret=NEW_SECRET, actor="t")
    rt.load()
    assert rt.stream_usable(a.id), "换了凭据：记录没了，下一问就试流式卡片"
    assert a.id not in rt._stream_failed and not rt.stream_usable(b.id), "只忘掉换了凭据的那一个"
    store.delete_bot(world.conn, b.id)
    rt.load()
    assert b.id not in rt._stream_failed, "删掉的机器人不留记录"


def test_status_reason_carries_the_stream_note_only_while_connected(world):
    rt, bot, _ = connected_bot(world)
    now = [1000.0]; rt.clock = lambda: now[0]
    since = rt.status(bot.id)["since"]
    rt.stream_failed(bot.id, 99991672)
    assert rt.status(bot.id) == {"state": "connected", "reason": "没开流式卡片权限（cardkit:card:write），回答改为分段刷新", "since": since}
    rt.stream_failed(bot.id, 230001)
    assert rt.status(bot.id)["reason"] == "流式卡片暂时用不了（Lark 返回 230001），回答改为分段刷新"
    rt.stream_failed(bot.id, None)
    assert rt.status(bot.id)["reason"] == "流式卡片暂时用不了，回答改为分段刷新"
    now[0] += runtime.STREAM_RETRY_SECONDS + 1
    assert rt.stream_usable(bot.id), "十分钟到了：该再试了"
    assert rt.status(bot.id)["reason"] == "流式卡片暂时用不了，回答改为分段刷新", "说明留到 stream_ok 才撤"
    rt.stream_ok(bot.id)
    assert rt.status(bot.id) == {"state": "connected", "reason": "", "since": since}
    rt.stream_failed(bot.id, 230001)
    rt.stop()                                          # 不是 connected 了：不接这句
    wait_until(lambda: state_of(rt, bot) == "off", what="停了")
    assert rt.status(bot.id)["reason"] == ""


def test_the_stream_note_follows_the_open_id_note_and_neither_clobbers_the_other(world, monkeypatch):
    monkeypatch.setattr(runtime, "OPEN_ID_RETRY_SECONDS", 0.05)
    bot = world.bot("甲", "cli_a")
    http, ws = world.lark("cli_a")
    http.fail("/open-apis/bot/v3/info", 99991, "x", times=10_000)
    rt = world.rt = Runtime(world.base, request=http)          # 取机器人自己是不带请求体的 GET：单个机器人直接用它的假 Lark
    rt.start()
    ws.wait_connected()
    wait_until(lambda: rt.status(bot.id)["reason"] == runtime.NO_OPEN_ID, what="open_id 那句说明")
    rt.stream_failed(bot.id, None)
    assert rt.status(bot.id)["reason"] == runtime.NO_OPEN_ID + "；" + "流式卡片暂时用不了，回答改为分段刷新"
    wait_until(lambda: count_info(http) >= 3, what="open_id 还在重试（每次失败都重写它那句）")
    assert rt.status(bot.id)["reason"] == runtime.NO_OPEN_ID + "；" + "流式卡片暂时用不了，回答改为分段刷新"
    rt.stream_ok(bot.id)
    assert rt.status(bot.id)["reason"] == runtime.NO_OPEN_ID, "回到原样"
    rt.stream_failed(bot.id, 99991672)
    http.heal()
    wait_until(lambda: rt.bot(bot.id).open_id == http.bot_open_id, what="取到 open_id")
    wait_until(lambda: rt.status(bot.id)["reason"] == runtime.NO_STREAM_SCOPE, what="open_id 那句撤了，流式那句还在")
    assert rt.status(bot.id)["state"] == "connected"


def test_stream_usable_ignores_the_global_stream_switch(world, tmp_path):
    """运行时的 ``stream_usable`` 不看总闸（``lark_bot_stream``），只管这个机器人的失败记录；总闸由 ``answer._open``
    按这一问的设置看（「关着 → 不建卡片实体」在 test_larkbot_stream 里验）。"""
    world.base = base(tmp_path, lark_bot_stream=False)
    rt, bot, _ = connected_bot(world)
    assert rt.stream_usable(bot.id) and rt.stream_usable(999), "不再看总闸：没有失败记录就是用得了"
    status = rt.status(bot.id)
    assert status["state"] == "connected" and status["reason"] == "", "总闸不是故障：状态行不提"


def test_reconnect_clears_the_stream_note(world):
    rt, bot, ws = connected_bot(world)
    rt.stream_failed(bot.id, 99991672)
    assert not rt.stream_usable(bot.id) and rt.status(bot.id)["reason"] == runtime.NO_STREAM_SCOPE
    rt.reconnect(bot.id)                               # 管理员补完权限点「重连」：马上再试，不等十分钟
    assert rt.stream_usable(bot.id)
    ws.wait_closed()
    ws.wait_connected(2)
    wait_until(lambda: state_of(rt, bot) == "connected", what="重拨后连上")
    assert rt.status(bot.id)["reason"] == ""


# ── apply：按当下生效的设置起 / 停，改了开关不用重启 ──


def fake_app() -> SimpleNamespace:
    return SimpleNamespace(state=SimpleNamespace())


def test_apply_follows_the_saved_switch_without_a_restart(world, tmp_path):
    app = fake_app()
    off = base(tmp_path, lark_bots_enabled=False)
    assert runtime.apply(off, app, factory=world.factory) is None           # 环境变量关着、后台没存过
    assert app.state.larkbot is None and loop_threads() == [] and world.made == []

    save_bots(world.conn, off, enabled=True)                                 # 后台打开：不重启就起来
    rt = runtime.apply(off, app, factory=world.factory)
    assert isinstance(rt, Runtime) and app.state.larkbot is rt and len(loop_threads()) == 1
    assert runtime.apply(off, app, factory=world.factory) is rt, "已经起着：原样返回"
    assert world.made == [rt] and len(loop_threads()) == 1

    save_bots(world.conn, off, enabled=False)                                # 后台关掉：停
    assert runtime.apply(off, app, factory=world.factory) is None
    assert app.state.larkbot is None and loop_threads() == []

    on = base(tmp_path)                                                      # 环境变量开着、后台存着关：后台说了算
    assert runtime.apply(on, app, factory=world.factory) is None and loop_threads() == []
    appconfig.reset(world.conn, on, "bots", actor="t")                       # 恢复：回到环境变量
    again = runtime.apply(on, app, factory=world.factory)
    assert isinstance(again, Runtime) and again is not rt and app.state.larkbot is again and len(loop_threads()) == 1

    save_bots(world.conn, on, enabled=True)                                  # 后台开着，主密钥却不行：不起（起着的停掉）
    for bad in ("", "不是合法的主密钥"):
        assert runtime.apply(base(tmp_path, secret_key=bad), app, factory=world.factory) is None
        assert app.state.larkbot is None and loop_threads() == []


def test_apply_connects_and_disconnects_the_bots(world, tmp_path):
    world.base = base(tmp_path, lark_bots_enabled=False)                     # 环境变量关着……
    bot = world.bot("甲", "cli_a")
    store.set_open_id(world.conn, bot.id, "ou_known")                        # 不去取自己的 open_id
    ws = world.lark("cli_a")[1]
    app = fake_app()
    save_bots(world.conn, world.base, enabled=True)                          # ……后台存成开（与设置接口同一条路）
    first = runtime.apply(world.base, app, factory=world.factory)            # 机器人真的连上
    ws.wait_connected()
    wait_until(lambda: state_of(first, bot) == "connected", what="连上")
    assert len(loop_threads()) == 1

    save_bots(world.conn, world.base, enabled=False)
    assert runtime.apply(world.base, app, factory=world.factory) is None
    ws.wait_closed()
    assert app.state.larkbot is None and loop_threads() == [] and state_of(first, bot) == "off"

    save_bots(world.conn, world.base, enabled=True)
    second = runtime.apply(world.base, app, factory=world.factory)
    assert isinstance(second, Runtime) and second is not first and app.state.larkbot is second
    ws.wait_connected(2)
    wait_until(lambda: state_of(second, bot) == "connected", what="又连上")
    assert len(loop_threads()) == 1 and (ws.connections, ws.closed) == (2, 1)


def test_concurrent_apply_starts_exactly_one_runtime(world):
    """四条线程同时 ``apply``。``factory`` 里登记「又进来一个人」，再最多等约 0.3 秒「第二个人也进来了」：有锁时第二个人
    进不来，必然等到超时、只造一个；没锁时第二个人必然进来、造出不止一个——结果不靠线程碰巧怎么排。"""
    app = fake_app()
    gate = threading.Barrier(4)
    got: list = []
    errors: list = []
    entered: list = []
    entered_lock = threading.Lock()
    second = threading.Event()

    def factory(settings):
        with entered_lock:
            entered.append(1)
            if len(entered) >= 2:
                second.set()
        second.wait(0.3)                               # 有意的超时等待：有锁时等满，没锁时第二个人马上就到
        return world.factory(settings)

    def go():
        try:
            gate.wait(3)
            got.append(runtime.apply(world.base, app, factory=factory))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert errors == [] and len(got) == 4
    assert isinstance(got[0], Runtime) and all(rt is got[0] for rt in got) and app.state.larkbot is got[0]
    assert world.made == [got[0]] and len(loop_threads()) == 1, "只造了一个、只起了一条"


def test_apply_stops_a_runtime_whose_start_fails_halfway(world):
    """``start()`` 先起循环线程再起 worker；后者抛了：``apply`` 把半起的停掉、把异常抛出来、不挂。不然那条循环线程谁也
    停不到，之后存「开」还会再起一个（同一个应用两条连接）。"""

    class HalfStarted(Runtime):
        def _start_workers(self):
            raise RuntimeError("worker 起不来")

    broken: list[Runtime] = []

    def failing(settings):
        rt = HalfStarted(settings, request=world.request)
        broken.append(rt)
        world.made.append(rt)                          # 万一没停掉，收尾时也由夹具停
        return rt

    app = fake_app()
    with pytest.raises(RuntimeError, match="worker 起不来"):
        runtime.apply(world.base, app, factory=failing)
    assert len(broken) == 1 and broken[0]._thread is not None, "循环线程确实起过"
    assert getattr(app.state, "larkbot", None) is None, "没挂上"
    assert loop_threads() == [], "半起的循环线程已经停掉"

    rt = runtime.apply(world.base, app, factory=world.factory)               # 换回正常的造法再来一次
    assert isinstance(rt, Runtime) and rt is not broken[0] and app.state.larkbot is rt
    assert len(loop_threads()) == 1, "恰好一条"


def test_apply_off_lets_the_question_in_flight_finish(world):
    bot = world.bot("甲", "cli_a")
    store.set_open_id(world.conn, bot.id, "ou_known")
    http, ws = world.lark("cli_a")
    asked, release = threading.Event(), threading.Event()

    class Held(ScriptedProvider):
        """一开口就卡住，等测试放行（这一问正在答）。"""

        def stream(self, **kw):
            asked.set()
            release.wait(5)
            yield from text_turn("关掉之后照样答完")

    def factory(settings):
        rt = world.factory(settings, request=http)     # 只有一个机器人：发消息的请求不带 App ID，直接用它的假 Lark
        rt.provider = Held()
        stop = rt.stop
        rt.stop = lambda timeout=0.5: stop(timeout)    # 把 stop 的等待压短（apply 调的是 current.stop()）
        return rt

    app = fake_app()
    rt = runtime.apply(world.base, app, factory=factory)
    ws.wait_connected()
    wait_until(lambda: state_of(rt, bot) == "connected", what="连上")
    try:
        assert ws.push(message_event()) == {"code": 200}                   # 分流只入队，由 worker 去答
        assert asked.wait(3), "这一问已经在问模型了"
        save_bots(world.conn, world.base, enabled=False)
        started = time.monotonic()
        assert runtime.apply(world.base, app, factory=factory) is None
        assert time.monotonic() - started < 2.0, "不等在途的那一问：stop 的时限一到就返回"
        assert app.state.larkbot is None and not release.is_set()
        ws.wait_closed()
        wait_until(lambda: loop_threads() == [], what="larkbot-loop 没了")
    finally:
        release.set()

    def delivered():
        return [s for s in http.sent() if s["via"] == "patch" and "关掉之后照样答完" in cards.texts(s["content"])]

    wait_until(delivered, what="那一问的回答卡照样发出去了")
    wait_until(lambda: not [t for t in threading.enumerate() if t.name.startswith("larkbot-")], what="worker 答完就退出")
