"""运行时的会话存库：启动预读、写库线程、定时清理与补取姓名。

直接调 ``rt.sessions.begin / commit`` 模拟一问，不走真问答；Lark 一律是假的、长连接连不上（这里只看存库这一头）。
等待一律带超时；每条测试结束时把运行时都停掉。
"""

import json
import logging
import queue
import sqlite3
import threading
import time

import pytest
from larkbot_helpers import RAW_KEY, FakeLarkHttp, base, ensure_role, make_bot, wait_until

from canon.core import secretbox
from canon.larkbot import answer, runtime, sessiondb, store
from canon.larkbot.runtime import Runtime
from canon.larkbot.sessiondb import Drop, Save, Snapshot
from canon.larkbot.sessions import Memo, key

MASTER = secretbox.parse_key(RAW_KEY)
SECRET_WORD = "暗号XYZ"


class Rig:
    """库、几个机器人与被测的运行时（可以造好几个：停了再起一个新的，就是「重启」）。"""

    def __init__(self, conn, tmp_path):
        self.conn = conn
        self.base = base(tmp_path)
        ensure_role(conn, "support", ["program"])
        ensure_role(conn, "dev", ["services"])
        self.made: list[Runtime] = []
        self._n = 0

    def bot(self, name="客服助手", *, keep=True, **kw) -> store.Bot:
        self._n += 1
        return make_bot(self.conn, self.base, name, app_id=f"cli_test{self._n:04d}", keep_context=keep, **kw)

    def runtime(self, settings=None) -> Runtime:
        def refuse(url, **kw):
            raise ConnectionRefusedError()

        rt = Runtime(settings or self.base, request=FakeLarkHttp(), connect=refuse)
        self.made.append(rt)
        return rt

    def close(self) -> None:
        for rt in self.made:
            rt.stop()


@pytest.fixture
def rig(conn, tmp_path):
    r = Rig(conn, tmp_path)
    try:
        yield r
    finally:
        r.close()


def ask(rt: Runtime, bot: store.Bot, who: str, text: str = SECRET_WORD, *, chat: str = ""):
    """模拟一问：begin + commit 一轮。回这个会话的 key。"""
    k = key(bot.id, who, chat)
    rt.sessions.begin(k, budget=16000)
    rt.sessions.commit(k, question=text, answer="好的", pointers=[], memo=Memo(text, (), (), "om_c1"))
    return k


def rows(conn) -> list[tuple[int, str, str]]:
    return [tuple(r) for r in conn.execute("SELECT bot_id, chat_id, open_id FROM bot_session ORDER BY bot_id, chat_id, open_id")]


def store_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == runtime.STORE_THREAD and t.is_alive()]


def spy_on_write(monkeypatch) -> list[tuple[Save, bool]]:
    """包一层 ``sessiondb.write``：记下每次的 ``(操作, 真写了没有)``，其余照旧。"""
    seen: list[tuple[Save, bool]] = []
    real = sessiondb.write

    def spy(conn, master, op):
        wrote = real(conn, master, op)
        seen.append((op, wrote))
        return wrote

    monkeypatch.setattr(sessiondb, "write", spy)
    return seen


# ── 重启接得上 ──


def test_context_survives_runtime_restart(rig):
    bot = rig.bot()
    rt1 = rig.runtime()
    rt1.start()
    k = ask(rt1, bot, "ou_alice")
    wait_until(lambda: rows(rig.conn) == [k], what="这一轮落了库")
    rt1.stop()
    rt2 = rig.runtime()
    rt2.start()
    history, info = rt2.sessions.begin(k, budget=16000)
    assert SECRET_WORD in json.dumps(history, ensure_ascii=False) and info["expired"] is False
    assert rt2.sessions.memo(k) is not None, "备忘也读回来了"
    rt2.stop()


def test_no_restore_without_keep_context(rig):
    bot = rig.bot(keep=False)
    rt1 = rig.runtime()
    rt1.start()
    k = ask(rt1, bot, "ou_alice")
    rt1.stop()                                           # 停时把队列做完：这时库里还是空的，就是真没写
    assert rows(rig.conn) == []
    rt2 = rig.runtime()
    rt2.start()
    assert rt2.sessions.begin(k, budget=16000)[0] == []
    rt2.stop()


def test_role_change_while_stopped_drops_context(rig):
    bot = rig.bot()
    rt1 = rig.runtime()
    rt1.start()
    k = ask(rt1, bot, "ou_alice")
    wait_until(lambda: rows(rig.conn) == [k], what="落了库")
    rt1.stop()
    store.update_bot(rig.conn, rig.base, bot.id, roles=["dev"], actor="t")   # 运行时停着：接口进程在事务里删行
    assert rows(rig.conn) == []
    rt2 = rig.runtime()
    rt2.start()
    assert rt2.sessions.begin(k, budget=16000)[0] == []
    rt2.stop()


def test_inflight_commit_after_role_change_is_not_written(rig, monkeypatch):
    bot = rig.bot()
    seen = spy_on_write(monkeypatch)
    rt = rig.runtime()
    rt.start()
    k = key(bot.id, "ou_alice")
    rt.sessions.begin(k, budget=16000)                                       # 记下上下文代 0
    store.update_bot(rig.conn, rig.base, bot.id, roles=["dev"], actor="t")   # 代 → 1、删行；不 reconcile
    rt.sessions.commit(k, question=SECRET_WORD, answer="好的", pointers=[], memo=Memo(SECRET_WORD, (), (), "om_c1"))
    wait_until(lambda: len(seen) == 1, what="写库线程处理了这一份")
    assert seen[0][1] is False and rows(rig.conn) == [], "代对不上，没写进去"


def test_keep_context_off_stops_writing(rig, monkeypatch):
    bot = rig.bot()
    seen = spy_on_write(monkeypatch)
    rt = rig.runtime()
    rt.start()
    first = ask(rt, bot, "ou_alice")
    wait_until(lambda: rows(rig.conn) == [first], what="勾着的时候照写")
    store.update_bot(rig.conn, rig.base, bot.id, keep_context=False, actor="t")
    assert rows(rig.conn) == []
    rt.reconcile()                                                           # 快照刷新：不再勾了
    ask(rt, bot, "ou_bob")
    rt.stop()                                                                # 队列做完再退出：没发过 Save 就是真没发
    assert len(seen) == 1 and rows(rig.conn) == []


# ── 写库线程 ──


def test_stop_flushes_queued_writes(rig, monkeypatch):
    bot = rig.bot()
    real = sessiondb.write

    def slow(conn, master, op):
        time.sleep(0.05)
        return real(conn, master, op)

    monkeypatch.setattr(sessiondb, "write", slow)
    rt = rig.runtime()
    rt.start()
    keys = [ask(rt, bot, f"ou_u{n}") for n in range(5)]
    rt.stop()                                                                # 写得慢、队列里还排着：停时做完
    assert rows(rig.conn) == sorted(keys)


def test_writer_survives_db_errors(rig, monkeypatch, caplog):
    bot = rig.bot()
    real = sessiondb.write
    calls: list[int] = []

    def flaky(conn, master, op):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(conn, master, op)

    monkeypatch.setattr(sessiondb, "write", flaky)
    rt = rig.runtime()
    with caplog.at_level(logging.WARNING, logger="canon.larkbot.runtime"):
        rt.start()
        ask(rt, bot, "ou_alice", f"第一问 {SECRET_WORD}")                    # 这一份写不进去
        wait_until(lambda: len(calls) == 1, what="第一次写失败了")
        second = ask(rt, bot, "ou_bob")
        wait_until(lambda: rows(rig.conn) == [second], what="之后的写照常落库")
    assert len(store_threads()) == 1, "线程还活着"
    assert "OperationalError" in caplog.text and "locked" not in caplog.text and SECRET_WORD not in caplog.text


def test_writer_survives_deleted_bot(rig, monkeypatch):
    gone, alive = rig.bot("要删的"), rig.bot("留着的")
    real = sessiondb.write
    gate = threading.Event()
    first = threading.Event()

    def held(conn, master, op):
        if not first.is_set():                                               # 第一份卡住，让后面的在队列里排着
            first.set()
            gate.wait(3)
        return real(conn, master, op)

    monkeypatch.setattr(sessiondb, "write", held)
    rt = rig.runtime()
    rt.start()
    k1 = ask(rt, alive, "ou_alice")
    assert first.wait(3), "写库线程取到了第一份"
    ask(rt, gone, "ou_alice")                                                # 排着一份要删的机器人的「存」
    store.delete_bot(rig.conn, gone.id)
    gate.set()
    k2 = ask(rt, alive, "ou_bob")
    wait_until(lambda: rows(rig.conn) == sorted([k1, k2]), what="别的机器人的写照常落库")
    assert len(store_threads()) == 1


def test_no_master_key_means_no_persistence(rig, monkeypatch):
    bot = rig.bot()
    seen = spy_on_write(monkeypatch)
    rt = rig.runtime(base(rig.base.kb_root, secret_key=""))                  # 同一个库、没有主密钥：机器人连不起来
    rt.start()
    k = ask(rt, bot, "ou_alice")
    history, _ = rt.sessions.begin(k, budget=16000)
    assert SECRET_WORD in json.dumps(history, ensure_ascii=False), "内存里照常用"
    rt.stop()
    assert rows(rig.conn) == [] and seen == []


def test_preload_failure_starts_normally(rig, monkeypatch, caplog):
    rig.bot()

    def boom(conn, master, *, now, limit=5000):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(sessiondb, "load_all", boom)
    rt = rig.runtime()
    with caplog.at_level(logging.WARNING, logger="canon.larkbot.runtime"):
        rt.start()
    assert len(rt.sessions) == 0 and len(store_threads()) == 1
    assert "OperationalError" in caplog.text and "locked" not in caplog.text


def test_sink_and_keep_of_never_raise(rig):
    bot = rig.bot()
    rt = rig.runtime()
    rt.load()
    assert rt._keep_of(bot.id) == (True, 0) and rt._keep_of(9999) is None
    rt.stores = queue.Queue(maxsize=1)
    k = key(bot.id, "ou_alice")
    rt._store_put(Drop(k))
    rt._store_put(Drop(k))                                                   # 满了：丢掉、不抛
    assert rt.stores.qsize() == 1


# ── 定时 ──


def test_sweep_timer_deletes_expired_rows(rig, monkeypatch):
    bot = rig.bot()
    swept: list[int] = []
    rt = rig.runtime()
    real = rt.sessions.sweep
    monkeypatch.setattr(rt.sessions, "sweep", lambda: swept.append(1) or real())
    rt.sweep_seconds = 0.2
    rt.start()
    k = key(bot.id, "ou_old")
    snapshot = Snapshot(({"role": "user", "content": "旧问题"},), "", (), False)
    assert sessiondb.write(rig.conn, MASTER, Save(k, snapshot, 1.0, 0, 1)), "用过的时间是 1970 年，早就闲置过期了"
    wait_until(lambda: rows(rig.conn) == [], what="清理把过期的行删了")
    assert swept, "内存里的过期会话也一并清了"


def test_nothing_is_swept_or_filled_at_startup(rig, monkeypatch):
    bot = rig.bot()
    filled: list[int] = []
    monkeypatch.setattr(answer, "fill_names", lambda rt, job: filled.append(job.bot_id) or 0)
    rt = rig.runtime()
    rt.start()
    k = key(bot.id, "ou_old")
    snapshot = Snapshot(({"role": "user", "content": "旧问题"},), "", (), False)
    assert sessiondb.write(rig.conn, MASTER, Save(k, snapshot, 1.0, 0, 1))
    time.sleep(0.7)                                                          # 好几个轮询周期：默认间隔是 600 秒与 1 小时，头一轮不在启动时
    assert rows(rig.conn) == [k] and filled == []


def test_name_fill_jobs_are_queued(rig, monkeypatch):
    on = rig.bot("在用的")
    off = rig.bot("停用的")
    store.update_bot(rig.conn, rig.base, off.id, enabled=False, actor="t")
    filled: list[int] = []
    monkeypatch.setattr(answer, "fill_names", lambda rt, job: filled.append(job.bot_id) or 0)
    rt = rig.runtime()
    rt.name_fill_seconds = 0.2
    rt.start()
    wait_until(lambda: len(filled) >= 2, what="补取姓名的活排进去、被 say 线程取走（不止一轮）")
    assert set(filled) == {on.id}, "停用的机器人不排"


def test_name_fill_skips_when_the_queue_is_full(rig):
    rig.bot()
    rt = rig.runtime()
    rt.says = queue.Queue(maxsize=1)
    rt.says.put_nowait("占着位置")
    rt.load()
    rt._queue_name_fills()                                                   # 满了：跳过、不抛
    assert rt.says.qsize() == 1


def test_store_thread_is_stopped(rig):
    rig.bot()
    rt = rig.runtime()
    rt.start()
    assert len(store_threads()) == 1
    rt.stop()
    wait_until(lambda: store_threads() == [], what="larkbot-store 没了")
    rt.start()                                                               # 停了还能再起
    assert len(store_threads()) == 1
    rt.stop()
    assert store_threads() == []


# ── 主密钥只看环境变量、不走库；写库线程出任何错都不死 ──


def test_master_key_never_touches_the_settings_table(rig, monkeypatch):
    """``secret_key`` 只来自环境变量（``appconfig.compose`` 从不覆盖它）：写库线程与预读读它不该经过一次库读，
    库读失败一次不能让这一代的存库整个关掉。"""
    bot = rig.bot()
    rt = rig.runtime()

    def boom(conn):
        raise sqlite3.OperationalError("database is locked")

    rt.load()                                                                # 机器人的快照先读好：之后 live() 再坏，对账读不了库，快照还在
    monkeypatch.setattr(rt, "live", boom)
    assert rt._master() == MASTER
    rt.start()
    k = ask(rt, bot, "ou_alice")
    wait_until(lambda: rows(rig.conn) == [k], what="库读失败也照常存")
    rt.stop()
    rt2 = rig.runtime()
    rt2.load()
    monkeypatch.setattr(rt2, "live", boom)
    rt2.start()
    history, _ = rt2.sessions.begin(k, budget=16000)
    assert SECRET_WORD in json.dumps(history, ensure_ascii=False), "预读也不走库读主密钥"
    rt2.stop()


@pytest.mark.parametrize("raw", ["", "不是合法的主密钥", "QQ"])
def test_master_never_raises_and_is_none_for_an_empty_or_invalid_key(rig, raw):
    assert rig.runtime(base(rig.base.kb_root, secret_key=raw))._master() is None


def test_the_writer_survives_an_unexpected_error_in_its_timers(rig, monkeypatch, caplog):
    bot = rig.bot()
    rt = rig.runtime()
    calls: list[int] = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("QSENTINEL")

    monkeypatch.setattr(rt, "_queue_name_fills", flaky)
    rt.name_fill_seconds = 0.2
    with caplog.at_level(logging.WARNING, logger="canon.larkbot.runtime"):
        rt.start()
        wait_until(lambda: len(calls) >= 2, what="第一轮抛了，线程接着干、又排了一轮")
        k = ask(rt, bot, "ou_alice")
        wait_until(lambda: rows(rig.conn) == [k], what="之后的存照常落库")
    assert len(store_threads()) == 1, "线程还活着"
    assert "RuntimeError" in caplog.text and "QSENTINEL" not in caplog.text


def test_the_writer_survives_an_unexpected_error_in_the_sweep(rig, monkeypatch):
    bot = rig.bot()
    rt = rig.runtime()
    calls: list[int] = []

    def flaky(conn):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return conn

    monkeypatch.setattr(rt, "_store_sweep", flaky)
    rt.sweep_seconds = 0.2
    rt.start()
    wait_until(lambda: len(calls) >= 2, what="清理第一次抛了，线程接着干")
    k = ask(rt, bot, "ou_alice")
    wait_until(lambda: rows(rig.conn) == [k], what="之后的存照常落库")
    assert len(store_threads()) == 1
