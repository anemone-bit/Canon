"""运行时：一个后台线程（``larkbot-loop``，里面一个事件循环），每个「启用 ∧ Secret 解得开」的机器人一条长连接，
随 ``bot`` 表对账。

**线程**：事件循环线程拥有所有连接（``_conns``）；别的线程（管理接口、命令行、测试）只通过 ``reconcile()`` /
``reconnect()`` 往循环里「排事」，读状态走 ``status()`` / ``bot()`` / ``client()``——它们读的是锁保护的快照，
**不会抛**（``status()`` 尤其：管理接口的列表每次请求都对每个机器人调它）。

**对账** = 重读库（``_refresh``，在工作线程里读、不堵循环）→ 与上一版快照对比（该调 ``on_change`` 的在这里统一调）
→ 在循环里把连接对齐：该停的停、该起的起、``(平台, App ID, Secret)`` 变了的停旧起新。``load()`` 走的是同一段读库
（只是不起、不停连接），所以没 ``start`` 过时改了库再 ``load()``，``on_change`` 一样会被调。

**worker**：``start()`` 另起 ``WORKERS`` 个提问线程（``larkbot-ask-N``，取 ``asks``、跑 ``answer.run_ask``；会话的后台压缩
也排在 ``asks`` 里，跑 ``compact.run_compact``）与一条「回一句」
线程（``larkbot-say``，取 ``says``：回一句、发表单、记待开通的群）。分流（在事件循环线程里）只入队；问模型、发 Lark 都在这些线程里。
**群**：分流问 ``chat_allowed()``——``_refresh`` 时从 ``bot_chat`` 读出来的内存快照，不读库；机器人自己的 open_id 在连上后
由线程池里的 ``bot_info`` 取、记进 ``bot`` 表、刷新快照（没记之前群消息一律不理）。
``stop()`` 把它们一起停掉（都是守护线程：正在答的一问不等，最多等 ``timeout`` 秒）。

**存库**（勾了「上下文存库」的机器人）：事件循环线程（分流、回执）**不碰库**，
存库的三件事都在别的线程里。启动预读：``start()`` 在调用方这条线程里、起循环线程之前，把库里没过期的会话读回内存
（``sessiondb.load_all`` → ``SessionStore.preload``；任何错只记异常类型名、照常启动）。写库线程（``larkbot-store``，自己一条库连接）：
会话仓在锁里把「存 / 删」操作 ``put_nowait`` 进 ``stores`` 队列（满了丢掉、记一笔），这条线程按先后顺序落库，每个操作单独 try
（库忙、机器人刚被删都只记一笔、线程不死）；没有可用的主密钥就不存（只读写库不读内存）；``stop()`` 时先把队列里剩下的做完再退。
定时：写库线程每 ``sweep_seconds``（10 分钟）清一次过期的（内存与库），每 ``name_fill_seconds``（1 小时）给每个启用的机器人往
``says`` 里排一个 ``FillNames``；头一轮都在启动一个间隔之后。

**流式卡片**：worker 问 ``stream_usable()``、用不了时报 ``stream_failed()``、用成了报 ``stream_ok()``——只在内存里记
「这个机器人的流式卡片用不了」，十分钟后再试；记着的期间「已连接」的状态上带一句说明。总闸 ``lark_bot_stream`` 不在这里看：
``answer._open`` 每一问按当下生效的设置看它。

**起停**：``apply(base, app)`` 按当下生效的设置（环境变量叠上后台存的「机器人问答」那一组）把运行时起起来或停掉，挂在
``app.state.larkbot`` 上。``serve`` 启动时调一次；设置接口存 / 恢复这一组之后再调——开关改了不用重启。

**日志**只有机器人名、异常的类型名；不写 Secret、不写事件内容。一个连接任务的异常不会传到别的任务。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import queue
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from canon.core import appconfig, audit, db, secretbox
from canon.larkbot import answer, compact, report, sessiondb
from canon.larkbot import state as larkstate
from canon.larkbot import store, wire
from canon.larkbot.api import BotClient
from canon.larkbot.dispatch import (
    ASK_QUEUE,
    GROUP_HINTS,
    SAY_QUEUE,
    THROTTLED,
    Ask,
    Compact,
    Dispatcher,
    FillNames,
    NotePending,
    OpenForm,
    Say,
)
from canon.larkbot.guards import Dedupe, HintThrottle, RateLimiter
from canon.larkbot.sessiondb import Drop, Save
from canon.larkbot.sessions import SessionStore
from canon.notify import lark

if TYPE_CHECKING:
    from canon.agent.llm.base import LLMProvider
    from canon.core.config import Settings

log = logging.getLogger(__name__)

THREAD_NAME = "larkbot-loop"
#: 提问的 worker 数；另有一条线程专发「回一句」，所以提示不排在 90 秒的问答后面
WORKERS = 4
ASK_THREAD_PREFIX = "larkbot-ask-"
SAY_THREAD = "larkbot-say"
#: 写库线程（会话存库）
STORE_THREAD = "larkbot-store"
#: 写库队列的容量；满了丢掉新来的（内存里的会话照常用）
STORE_QUEUE = 10000
#: 写库线程每隔多久清一次过期的会话（内存与库），秒
SWEEP_SECONDS = 600.0
#: 每隔多久给每个启用的机器人排一次补取姓名，秒
NAME_FILL_SECONDS = 3600.0
#: 停止时写库线程把队列做完的时限（秒）：库被占着时不能一直耗着，过了就丢下剩的退出
STORE_DRAIN_SECONDS = 10.0
#: worker 等队列的间隔（秒）：``stop()`` 之后最多这么久就退出
POLL_SECONDS = 0.2
#: 循环意外退出后等多久重起（秒）
RESTART_SECONDS = 5.0
#: 停一条连接时等它自己收尾的时限（秒），过了就取消
STOP_GRACE = 2.0
UNREADABLE = "密钥解不开，请重新填写 App Secret"
_RESTARTING = "连接出错，稍后重试"
#: 连上了、却没取到机器人自己的 open_id（群里认不出 @ 了谁，群消息一律不理）：隔多久再取一次（秒）。重新连上时不等它、马上再取
OPEN_ID_RETRY_SECONDS = 180.0
#: 这期间「已连接」状态上带的说明（状态本身仍是 connected，私聊照常；取到了就撤掉）
NO_OPEN_ID = "没取到机器人自己的 open_id，群里暂时不可用（会隔几分钟自动重试；也可以点重连）"
#: 一个机器人的流式卡片用不了之后，多久内不再试（秒）；满了就再试一次
STREAM_RETRY_SECONDS = 600.0
#: Lark 回这些 code = 应用没开流式卡片权限
STREAM_SCOPE_CODES = frozenset({99991672})
#: 流式卡片用不了期间「已连接」状态上带的说明（回答照常，只是分段刷新；``stream_ok`` 或「重连」撤掉）
NO_STREAM_SCOPE = "没开流式卡片权限（cardkit:card:write），回答改为分段刷新"
NO_STREAM = "流式卡片暂时用不了（Lark 返回 {code}），回答改为分段刷新"
NO_STREAM_UNKNOWN = "流式卡片暂时用不了，回答改为分段刷新"

_StatusRow = tuple[str, str, str | None]  # (state, reason, since)


@dataclass(frozen=True, slots=True)
class _Plan:
    """对账读出来的一个机器人该怎么处置。``client`` 为 ``None`` = 不连（停用，或 ``problem`` 说的原因）。"""

    bot: store.Bot
    client: BotClient | None = None
    #: ``(平台, App ID, Secret 的摘要)``：变了就得重连。只存摘要，不在这里多留一份 Secret
    key: tuple[str, str, str] | None = None
    problem: str = ""


@dataclass(slots=True)
class _Conn:
    """一条在跑的连接（只有循环线程碰它）。"""

    key: tuple[str, str, str]
    stop: asyncio.Event
    task: asyncio.Task[None] | None = None


class Runtime:
    def __init__(self, base: Settings, *, request: lark.Request | None = None, connect: Any = None) -> None:
        self.base = base
        #: 三道闸（内存）：去重、限流、提示节流。分流每次现取，测试可以整个换掉
        self.dedupe = Dedupe()
        self.limiter = RateLimiter()
        self.hints = HintThrottle()
        #: 提问队列（worker 取；会话的后台压缩也排在这里）与「回一句 / 发表单」队列（另一条线程取，不排在 90 秒的问答后面）
        self.asks: queue.Queue[Ask | Compact] = queue.Queue(maxsize=ASK_QUEUE)
        self.says: queue.Queue[Any] = queue.Queue(maxsize=SAY_QUEUE)
        #: 会话存库的操作队列（写库线程取）；``sweep_seconds`` / ``name_fill_seconds`` 是写库线程的两个定时（测试可改小，要在 ``start`` 之前）
        self.stores: queue.Queue[Save | Drop] = queue.Queue(maxsize=STORE_QUEUE)
        self.sweep_seconds = SWEEP_SECONDS
        self.name_fill_seconds = NAME_FILL_SECONDS
        self._store_full = False  # 队列满了记过一笔：之后到放进得去之前只记调试级别，免得刷屏
        self.dispatcher = Dispatcher(self)
        #: (bot_id, 事件) → 回执里的 data。在事件循环线程里同步调用，必须很快、不能抛：默认就是分流
        self.handler: Callable[[int, dict[str, Any]], dict[str, Any] | None] = self.dispatcher.handle
        #: 机器人被停用 / 删除 / 改了角色时逐个调（参数是机器人 id）；在做对账的那条线程里同步调
        self.on_change: list[Callable[[int], None]] = []
        #: 内存会话；机器人被停用 / 删除 / 改了角色时它的会话全清（``clear_bot`` 线程安全，不碰 start / stop）。
        #: 闲置多久算过期按机器人各自的设置（``_idle_seconds``）；勾了存库的机器人（``_keep_of``）会话一变就把「存 / 删」
        #: 交给写库线程（``_store_put`` → ``stores``），启动时 ``start`` 预读回来
        self.sessions = SessionStore(idle_of=self._idle_seconds, keep_of=self._keep_of, sink=self._store_put)
        self.on_change.append(self.sessions.clear_bot)
        #: 发出去的报告表单（内存）：表单卡的 message_id → 谁的、当时登记的文档与目录；提交时按它重验
        self.forms = report.Forms()
        #: 测试注入的假模型；``None`` = 每一问按当下（叠加了后台设置的）模型配置现造
        self.provider: LLMProvider | None = None
        #: 钟（算流式卡片的十分钟重试用）；测试直接换
        self.clock: Callable[[], float] = time.monotonic
        self._request = request
        self._connect = connect
        self._lock = threading.Lock()  # 护着下面「快照」与状态
        self._bots: dict[int, store.Bot] = {}
        self._clients: dict[int, BotClient] = {}
        self._keys: dict[int, tuple[str, str, str]] = {}
        self._status: dict[int, _StatusRow] = {}
        #: 流式卡片用不了的机器人 → (说明, 那次失败时 ``clock()`` 的读数)。与 ``_status`` 分开存：不和 open_id 那句说明互相踩
        self._stream_failed: dict[int, tuple[str, float]] = {}
        #: 已开通的群 ``(bot_id, chat_id)``（内存快照，``_refresh`` 时从 ``bot_chat`` 读）：分流只问它，不读库
        self._allowed: frozenset[tuple[int, str]] = frozenset()
        self._force: set[int] = set()  # reconnect() 点名要重连的
        #: 正在取自己 open_id 的机器人 → 它的任务（只有循环线程碰；字典拿着引用，免得没跑完就被回收）。每个机器人至多一个
        self._learning: dict[int, asyncio.Task[None]] = {}
        self._loaded = False
        self._refresh_lock = threading.Lock()  # 同一时刻只有一条线程在重读库
        self._life = threading.Lock()  # start / stop
        self._thread: threading.Thread | None = None
        self._halt = threading.Event()
        #: (循环, 唤醒事件)：循环在跑时才有；一次赋值，别的线程读到的永远是成对的
        self._hook: tuple[asyncio.AbstractEventLoop, asyncio.Event] | None = None
        self._conns: dict[int, _Conn] = {}  # 只有循环线程动
        #: 这一代 worker 线程与它们的停止信号（每次 ``start`` 换一代，上一代只听自己那代的信号）
        self._pool: list[threading.Thread] = []
        self._pool_stop = threading.Event()

    # ── 读 ──

    def open(self) -> sqlite3.Connection:
        """一条新的库连接；调用方负责关。"""
        return db.connect(self.base.db_path)

    def live(self, conn: sqlite3.Connection) -> Settings:
        """叠上后台设置之后的 Settings。"""
        return appconfig.effective(conn, self.base)

    def bot(self, bot_id: int) -> store.Bot | None:
        """内存快照里的机器人（不读库）。"""
        with self._lock:
            return self._bots.get(bot_id)

    def _idle_seconds(self, bot_id: int) -> float | None:
        """会话仓问「这个机器人闲置多少秒算新会话」：快照里它的 ``idle_minutes``；不在快照里回 ``None``（用默认）。
        会话仓在自己的锁里调它，所以**不许抛**、不碰库。"""
        try:
            bot = self.bot(bot_id)
            return None if bot is None else bot.idle_minutes * 60.0
        except Exception:  # noqa: BLE001
            return None

    def _keep_of(self, bot_id: int) -> tuple[bool, int] | None:
        """会话仓问「这个机器人勾了存库没有、上下文代是几」：快照里的 ``(keep_context, context_epoch)``；不在快照里回 ``None``。
        同 ``_idle_seconds``：在会话仓的锁里调，**不许抛**、不碰库。"""
        try:
            bot = self.bot(bot_id)
            return None if bot is None else (bool(bot.keep_context), int(bot.context_epoch))
        except Exception:  # noqa: BLE001
            return None

    def _master(self) -> bytes | None:
        """会话存库用的主密钥：``Settings.secret_key`` 解出来的 32 字节；没配 / 格式不对回 ``None``。**不抛、不碰库**。
        ``secret_key`` 只来自环境变量（``appconfig.compose`` 从不覆盖它），所以读 ``base`` 就是生效的那个——
        写库线程与预读都不必为它读一次库（读失败一次就把这一代的存库关掉，不值当）。"""
        try:
            return secretbox.parse_key(getattr(self.base, "secret_key", ""))
        except Exception:  # noqa: BLE001
            return None

    def _store_put(self, op: Save | Drop) -> None:
        """会话仓的 ``sink``（在它的锁里调）：往写库队列放；满了丢掉这一份、记一笔（只有机器人 id）。不阻塞、不抛。"""
        try:
            self.stores.put_nowait(op)
        except queue.Full:
            level = logging.DEBUG if self._store_full else logging.WARNING
            self._store_full = True
            log.log(level, "机器人 %s 的会话写库队列满了，丢掉一份（内存里照常用）", op.key[0])
        else:
            self._store_full = False

    def client(self, bot_id: int) -> BotClient | None:
        """停用、Secret 解不开的没有。"""
        with self._lock:
            return self._clients.get(bot_id)

    def chat_allowed(self, bot_id: int, chat_id: str) -> bool:
        """这个群对这个机器人是不是「已开通」。内存快照（``load`` / ``reconcile`` 时从 ``bot_chat`` 刷新），不读库、不抛：
        分流在事件循环线程里跑，只能问它。管理接口开通 / 移除一个群之后要 ``reconcile()`` 才看得到。"""
        with self._lock:
            return (bot_id, chat_id) in self._allowed

    def status(self, bot_id: int) -> dict[str, Any]:
        """``{"state", "reason", "since"}``；**不抛**。不认识的 id → ``disabled``。``connected`` 而流式卡片用不了时，
        ``reason`` 末尾接上那句说明（原来就有说明的用「；」接）。"""
        try:
            with self._lock:
                row = self._status.get(bot_id)
                stream = self._stream_failed.get(bot_id)
                # 快照里有、该连、还没来得及起连接（刚建的、刚启用的）：马上就要连了。
                # 线程起了、却还一次都没读成库（start() 里那次读库失败了，循环会再读）：谁启没启用还不知道，
                # 不能当成 disabled
                known = bot_id in self._clients or (not self._loaded and self._alive())
        except Exception:  # noqa: BLE001 —— 比如 id 根本不是个能当键的东西
            row, stream, known = None, None, False
        if row is None:
            return {"state": "connecting" if known else "disabled", "reason": "", "since": None}
        reason = row[1]
        if row[0] == "connected" and stream is not None:
            reason = f"{reason}；{stream[0]}" if reason else stream[0]
        return {"state": row[0], "reason": reason, "since": row[2]}

    # ── 流式卡片用不用得了（worker 线程调；只在内存里） ──

    def stream_usable(self, bot_id: int) -> bool:
        """这个机器人这一问用不用得了流式卡片，只看它的失败记录：上次失败不到 ``STREAM_RETRY_SECONDS`` → 不用；
        满了 → 再试一次（说明留着，直到 ``stream_ok``）。总闸（``lark_bot_stream``）不在这里看：``answer._open``
        先按这一问的设置看它，关着就不问这里、也不记说明。"""
        with self._lock:
            failed = self._stream_failed.get(bot_id)
        return failed is None or self.clock() - failed[1] >= STREAM_RETRY_SECONDS

    def stream_failed(self, bot_id: int, code: int | None) -> None:
        """记一笔：这个机器人的流式卡片用不了（``code`` 是 Lark 回的 code，没有就是 ``None``）。此后
        ``STREAM_RETRY_SECONDS`` 内不再试，「已连接」的状态上带一句说明。"""
        if code in STREAM_SCOPE_CODES:
            note = NO_STREAM_SCOPE
        elif code is None:
            note = NO_STREAM_UNKNOWN
        else:
            note = NO_STREAM.format(code=code)
        now = self.clock()
        with self._lock:
            self._stream_failed[bot_id] = (note, now)

    def stream_ok(self, bot_id: int) -> None:
        """流式卡片用成了：清掉这个机器人的失败记录（状态上那句说明一起撤）。"""
        with self._lock:
            self._stream_failed.pop(bot_id, None)

    def say(
        self, bot_id: int, hint: str, *, chat_id: str = "", open_id: str = "", reply_to: str = "", person: str = ""
    ) -> None:
        """回一句（只入队，由 worker 去发）。被动提示（``THROTTLED``）先过节流：同一个会话（没有就按 ``open_id``）
        同一种提示 10 分钟一次；队列满了就丢。**不碰网络、不碰库。**

        ``person`` 是引起这句话的那个人的 open_id，**只用来定节流的键**（不影响发给谁）：群里的会话是（机器人, 群, 人），
        说给某个人听的提示（``GROUP_HINTS`` 之外的）按（群, 人）节流，A 收到了不影响 B 也收到；群级的
        （没开群聊、群没开通）仍按群。私聊、或没给 ``person`` 的，按会话（没有就按 ``open_id``）。"""
        if hint in THROTTLED:
            where = chat_id or open_id
            if chat_id and person and hint not in GROUP_HINTS:
                where = f"{chat_id}:{person}"
            if not self.hints.allow(bot_id, where, hint):
                return
        try:
            self.says.put_nowait(Say(bot_id, hint, chat_id=chat_id, open_id=open_id, reply_to=reply_to))
        except queue.Full:
            log.debug("机器人 %s 的「回一句」队列满了，丢掉一句（%s）", bot_id, hint)

    def _put_status(self, bot_id: int, state: str, reason: str = "") -> None:
        with self._lock:
            row = self._status.get(bot_id)
            if row is not None and row[0] == state:  # 状态没变：``since`` 不动，原因可以更新
                if row[1] != reason:
                    self._status[bot_id] = (state, reason, row[2])
                return
            self._status[bot_id] = (state, reason, audit.now_iso())
        bot = self.bot(bot_id)
        if bot is not None and state in ("connected", "error"):
            log.info("机器人「%s」：%s%s", bot.name, state, f"（{reason}）" if reason else "")

    # ── 重读库 ──

    def _refresh(self) -> list[_Plan]:
        """重读 ``bot`` 表：刷新快照与客户端；与上一版快照对比，该调 ``on_change`` 的调。回每个机器人该怎么处置。

        Secret 只在这个函数里出现一瞬（解出来、拿去建客户端、算摘要）。
        """
        with self._refresh_lock:
            conn = self.open()
            try:
                live = self.live(conn)
                bots = store.list_bots(conn)
                secrets: dict[int, str | None] = {}
                for bot in bots:
                    if not bot.enabled:
                        continue
                    try:
                        secrets[bot.id] = store.secret_of(conn, live, bot.id)
                    except store.BotError:  # 解不开（SecretUnavailable），或读到一半被人删了（NotFound）
                        secrets[bot.id] = None
                allowed = frozenset(
                    (int(row[0]), str(row[1]))
                    for row in conn.execute("SELECT bot_id, chat_id FROM bot_chat WHERE status = 'allowed'")
                )
            finally:
                conn.close()
            plans: list[_Plan] = []
            clients: dict[int, BotClient] = {}
            keys: dict[int, tuple[str, str, str]] = {}
            with self._lock:
                for bot in bots:
                    if not bot.enabled:
                        plans.append(_Plan(bot))
                        continue
                    secret = secrets[bot.id]
                    if secret is None:
                        plans.append(_Plan(bot, problem=UNREADABLE))
                        continue
                    key = (bot.platform, bot.app_id, hashlib.sha256(secret.encode("utf-8")).hexdigest())
                    client = self._clients.get(bot.id) if self._keys.get(bot.id) == key else None
                    if client is None:
                        client = BotClient(bot.base_url, bot.app_id, secret, request=self._request)
                    clients[bot.id], keys[bot.id] = client, key
                    plans.append(_Plan(bot, client, key))
                previous, loaded = self._bots, self._loaded
                self._bots = {bot.id: bot for bot in bots}
                # 流式卡片的失败记录跟着凭据走：换了凭据（可能换到了已开权限的应用）、或不在了的机器人，记录作废
                for bot_id in [i for i in self._stream_failed if i not in self._bots or keys.get(i) != self._keys.get(i)]:
                    del self._stream_failed[bot_id]
                self._clients, self._keys, self._loaded = clients, keys, True
                self._allowed = allowed
            fired = self._changed(previous, self._bots) if loaded else []
        for bot in fired:  # 锁外调：回调里再调 load() / reconcile() 也不会卡死
            self._fire(bot)
        return plans

    @staticmethod
    def _changed(previous: dict[int, store.Bot], current: dict[int, store.Bot]) -> list[store.Bot]:
        """停用（真变假）、删除、改了角色的机器人（取上一版的样子，删了的只有它）。"""
        out = []
        for bot_id, old in previous.items():
            new = current.get(bot_id)
            if new is None or (old.enabled and not new.enabled) or set(old.roles) != set(new.roles):
                out.append(old)
        return out

    def _fire(self, bot: store.Bot) -> None:
        for callback in list(self.on_change):
            try:
                callback(bot.id)
            except Exception as exc:  # noqa: BLE001 —— 一个回调的毛病不许挡住别的回调、也不许让对账失败
                log.warning("机器人「%s」的 on_change 回调出错：%s", bot.name, type(exc).__name__)

    def load(self) -> None:
        """同步读一遍 ``bot`` 表，刷新快照与客户端；不起连接（测试与命令行用）。库读不了就抛。"""
        plans = self._refresh()
        self._settle(plans, running=self._alive())

    def _alive(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def _settle(self, plans: list[_Plan], *, running: bool) -> None:
        """停用 / 解不开的定下状态；启用的：没在跑就是 ``off``；清掉已经删了的。"""
        for plan in plans:
            if plan.problem:
                self._put_status(plan.bot.id, "error", plan.problem)
            elif plan.client is None:
                self._put_status(plan.bot.id, "disabled")
            elif not running:
                self._put_status(plan.bot.id, "off")
        alive = {plan.bot.id for plan in plans}
        with self._lock:
            for bot_id in [i for i in self._status if i not in alive]:
                del self._status[bot_id]

    # ── 线程 ──

    def start(self) -> None:
        """起连接线程（守护线程）：调用方这条线程先同步把快照读好（所以 ``start()`` 一返回，启用的机器人就是
        ``connecting``，不会在循环线程第一次读库之前显示成 ``disabled``），再由线程里的循环读库、按快照起连接。
        幂等；这里读库失败不抛（只记一笔），循环会再读。"""
        with self._life:
            thread = self._thread
            if thread is not None and thread.is_alive():
                if not self._halt.is_set():
                    return
                thread.join(STOP_GRACE + 1)  # 上一次 stop 还在收尾：等它走完
                if thread.is_alive():
                    return
            self._halt.clear()
            self._prime()
            self._preload()
            self._thread = threading.Thread(target=self._thread_main, name=THREAD_NAME, daemon=True)
            self._thread.start()
            self._start_workers()

    def _start_workers(self) -> None:
        """``WORKERS`` 个 ``larkbot-ask-N``（取提问、跑 ``answer.run_ask``）、1 个 ``larkbot-say``（取「回一句」、按类型分发）
        与 1 个 ``larkbot-store``（会话存库的写库线程）。每次换一代信号：上一次 ``stop`` 时还在收尾的老线程只听老信号，
        不会被这一次的 ``start`` 重新拉回来。写库线程排在最前：``stop`` 按这个顺序等，它收尾（把队列做完）不会被在途的一问耗掉时限。"""
        stop = threading.Event()
        pool = [threading.Thread(target=self._store_worker, args=(stop,), name=STORE_THREAD, daemon=True)]
        pool.extend(
            threading.Thread(target=self._ask_worker, args=(stop,), name=f"{ASK_THREAD_PREFIX}{n}", daemon=True)
            for n in range(1, WORKERS + 1)
        )
        pool.append(threading.Thread(target=self._say_worker, args=(stop,), name=SAY_THREAD, daemon=True))
        self._pool_stop, self._pool = stop, pool
        for thread in pool:
            thread.start()

    def _ask_worker(self, stop: threading.Event) -> None:
        """取一问、答一问；取到的是会话的压缩就去压（``compact.run_compact``：不经过限流器，没有在途可还）。
        ``run_ask`` / ``run_compact`` 自己永不抛（``run_ask`` 自己还在途计数）；这里再兜一层，免得线程死掉。"""
        while not stop.is_set():
            try:
                job = self.asks.get(timeout=POLL_SECONDS)
            except queue.Empty:
                continue
            try:
                if isinstance(job, Compact):
                    compact.run_compact(self, job)
                else:
                    answer.run_ask(self, job)
            except Exception as exc:  # noqa: BLE001
                log.error("机器人 %s 的提问线程出错：%s", job.bot_id, type(exc).__name__)

    def _say_worker(self, stop: threading.Event) -> None:
        """取「回一句 / 发表单 / 记待开通的群 / 补取姓名」，按类型分发。"""
        while not stop.is_set():
            try:
                job = self.says.get(timeout=POLL_SECONDS)
            except queue.Empty:
                continue
            try:
                if isinstance(job, Say):
                    answer.run_say(self, job)
                elif isinstance(job, OpenForm):
                    report.open_form(self, job)  # 永不抛
                elif isinstance(job, NotePending):
                    answer.note_pending(self, job)  # 永不抛
                elif isinstance(job, FillNames):
                    answer.fill_names(self, job)  # 永不抛
                else:  # 不认识的不堵队列
                    log.debug("「回一句」队列里有个不认识的任务：%s", type(job).__name__)
            except Exception as exc:  # noqa: BLE001
                log.error("回一句的线程出错：%s", type(exc).__name__)

    def _store_conn(self, conn: sqlite3.Connection | None) -> sqlite3.Connection | None:
        """写库线程的那条连接：有就用；没有（起来时没打开）就再开一次，开不了回 ``None``（这一次的操作跳过，只记类型名）。"""
        if conn is not None:
            return conn
        try:
            return self.open()
        except Exception as exc:  # noqa: BLE001
            log.warning("会话写库线程打不开库：%s", type(exc).__name__)
            return None

    def _store_worker(self, stop: threading.Event) -> None:
        """写库线程：按先后顺序取 ``stores`` 里的「存 / 删」落库，每个操作单独 try、只记异常类型名（外键写不进去、库被占着
        都在这里吞掉，线程不死）。每过 ``sweep_seconds`` 清一次过期的，每过 ``name_fill_seconds`` 排一轮补取姓名（头一轮都在
        一个间隔之后）。停止信号到了：把队列里剩下的做完（至多 ``STORE_DRAIN_SECONDS``）再退。自己一条库连接，退出时关。
        主密钥读不出来（没配 / 格式不对）= 不存：``Save`` 直接跳过，``Drop`` 与清理照做（它们不用密钥）。"""
        conn: sqlite3.Connection | None = None
        master = self._master()
        if master is None:
            log.info("没有可用的主密钥：会话只留在内存里，不存库")
        try:
            conn = self.open()
        except Exception as exc:  # noqa: BLE001 —— 打不开就先没有连接；之后每个操作再试
            log.warning("会话写库线程起来时出错：%s", type(exc).__name__)
        start = time.monotonic()
        sweep_at, fill_at = start + self.sweep_seconds, start + self.name_fill_seconds
        try:
            while not stop.is_set():
                try:  # 兜底：任何没想到的错只记类型名、下一圈接着干，不能让存库在这一代里悄悄停掉
                    try:
                        op = self.stores.get(timeout=POLL_SECONDS)
                    except queue.Empty:
                        op = None
                    if op is not None:
                        conn = self._store_apply(conn, master, op)
                    now = time.monotonic()
                    if now >= sweep_at:
                        sweep_at = now + self.sweep_seconds  # 先排下一次：这一次抛了也不会每圈都重来
                        conn = self._store_sweep(conn)
                    if now >= fill_at:
                        fill_at = now + self.name_fill_seconds
                        self._queue_name_fills()
                except Exception as exc:  # noqa: BLE001
                    log.error("会话写库线程出错：%s", type(exc).__name__)
            deadline = time.monotonic() + STORE_DRAIN_SECONDS  # 收尾：把排着的做完
            while True:
                try:
                    op = self.stores.get_nowait()
                except queue.Empty:
                    break
                if time.monotonic() >= deadline:
                    log.warning("会话写库线程停止时库一直忙，还有 %d 份没写（内存本来就随进程没了）", self.stores.qsize() + 1)
                    break
                conn = self._store_apply(conn, master, op)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    def _store_apply(self, conn: sqlite3.Connection | None, master: bytes | None, op: Save | Drop) -> sqlite3.Connection | None:
        """落一个操作；回写库线程该继续用的连接。永不抛。"""
        conn = self._store_conn(conn)
        if conn is None:
            return None
        try:
            if isinstance(op, Save):
                if master is not None:
                    sessiondb.write(conn, master, op)
            elif isinstance(op, Drop):
                sessiondb.delete(conn, op.key)
        except Exception as exc:  # noqa: BLE001 —— 库忙、磁盘满、机器人刚被删；不重试，下一次会话变了会再写整份
            log.warning("机器人 %s 的会话写库出错：%s", op.key[0], type(exc).__name__)
        return conn

    def _store_sweep(self, conn: sqlite3.Connection | None) -> sqlite3.Connection | None:
        """清过期的：内存里的会话（各发一个 ``Drop`` 排在队列里）与库里的行。两件各自 try；永不抛。"""
        try:
            self.sessions.sweep()
        except Exception as exc:  # noqa: BLE001
            log.warning("清理内存里过期的会话出错：%s", type(exc).__name__)
        conn = self._store_conn(conn)
        if conn is None:
            return None
        try:
            sessiondb.sweep(conn, now=time.time())
        except Exception as exc:  # noqa: BLE001
            log.warning("清理库里过期的会话出错：%s", type(exc).__name__)
        return conn

    def _queue_name_fills(self) -> None:
        """给每个启用的机器人往 ``says`` 排一个 ``FillNames``（say 线程去取）；队列满了跳过这个。只读内存快照，不碰库。"""
        with self._lock:
            enabled = [bot.id for bot in self._bots.values() if bot.enabled]
        for bot_id in enabled:
            try:
                self.says.put_nowait(FillNames(bot_id))
            except queue.Full:
                log.debug("机器人 %s 的补取姓名排不进「回一句」队列（满了），这一轮跳过", bot_id)

    def _preload(self) -> None:
        """起循环线程之前、在调用方这条线程里把存库的会话读回内存（``load_all`` 先按规矩清掉过期 / 对不上代 / 解不开的）；
        事件循环线程从来不碰库。没有可用的主密钥就什么都不读；读库出任何错只记异常类型名、照常启动（上下文从空的开始）。"""
        conn: sqlite3.Connection | None = None
        try:
            conn = self.open()
            master = self._master()
            restored = self.sessions.preload(sessiondb.load_all(conn, master, now=time.time()))
            if restored:
                log.info("预读了 %d 个会话", restored)
        except Exception as exc:  # noqa: BLE001
            log.warning("会话预读失败：%s（照常启动，上下文从空的开始）", type(exc).__name__)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    def _prime(self) -> None:
        """起线程之前先读一遍库：快照有了，停用 / 解不开的定下状态，启用的是 ``connecting``。读不了只记一笔。"""
        try:
            plans = self._refresh()
        except Exception as exc:  # noqa: BLE001 —— 读库失败不拦着起线程：循环隔一会儿会再读
            log.warning("机器人启动读库失败：%s（稍后重读）", type(exc).__name__)
            return
        self._settle(plans, running=True)
        for plan in plans:
            if plan.client is not None:  # 启用且解得开：马上就要连（停过再起的，也从 off 回到 connecting）
                self._put_status(plan.bot.id, "connecting")

    def stop(self, timeout: float = 5.0) -> None:
        """停掉所有连接与线程（最多等 ``timeout`` 秒，写库线程也在这个总时限里等：它先把队列里排着的存 / 删做完再退）。
        停了还能再 ``start()``。"""
        with self._life:
            thread = self._thread
            pool = list(self._pool)
            self._halt.set()
            self._pool_stop.set()
        self._poke()
        end = time.monotonic() + timeout  # 总共最多等 timeout 秒（正在答的一问不等：线程是守护线程）
        for each in (thread, *pool):
            if each is not None:
                each.join(max(0.0, end - time.monotonic()))

    def reconcile(self) -> None:
        """任何线程都能调：把「重读库 → 该起的起、该停的停、变了的重连」排进事件循环（不等连接动完）。
        线程没在跑就等同 ``load()``。线程在跑时，调用方这条线程先把快照刷了（所以刚建的机器人马上就查得到、
        该调的 ``on_change`` 在返回前就调了），连接的起停由循环随后完成；读库出错只记一笔，循环那边会再读。"""
        if self._hook is None:
            self.load()
            return
        try:
            self._refresh()
        except Exception as exc:  # noqa: BLE001
            log.warning("机器人对账读库失败：%s", type(exc).__name__)
        self._poke()

    def reconnect(self, bot_id: int) -> None:
        """让这个机器人的连接断了马上重拨（不等 ReconnectNonce；在等「被拒后重试」的也立刻再试）。线程没在跑就不重拨。
        流式卡片的失败记录一律清掉：管理员补完权限点「重连」，下一问马上再试，不等十分钟。"""
        self.stream_ok(bot_id)
        if self._hook is None:
            return
        with self._lock:
            self._force.add(bot_id)
        self._poke()

    def _poke(self) -> None:
        hook = self._hook
        if hook is None:
            return
        try:
            hook[0].call_soon_threadsafe(hook[1].set)
        except RuntimeError:  # 循环刚好关了：重起之后会重新对账
            pass

    def _thread_main(self) -> None:
        while True:
            try:
                asyncio.run(self._main())
            except Exception as exc:  # noqa: BLE001 —— 循环意外退出：等一会儿重起，不让线程死掉
                log.error("机器人连接循环意外退出：%s", type(exc).__name__)
            finally:
                self._hook = None
            if self._halt.is_set():
                return
            with self._lock:
                connecting = list(self._clients)
            for bot_id in connecting:  # 重起之后每一条都要重新连：状态先回到 connecting
                self._put_status(bot_id, "connecting")
            if self._halt.wait(RESTART_SECONDS):
                return

    async def _main(self) -> None:
        wake = asyncio.Event()
        self._conns = {}
        self._hook = (asyncio.get_running_loop(), wake)
        try:
            while not self._halt.is_set():
                wake.clear()  # 先清再对账：对账期间来的 reconcile() 不会丢
                read = await self._sync()
                if self._halt.is_set():
                    break
                try:  # 读库失败了：不能只等别人来叫，RESTART_SECONDS 之后自己再读（stop / reconcile 可提前叫醒）
                    await asyncio.wait_for(wake.wait(), None if read else RESTART_SECONDS)
                except TimeoutError:
                    pass
        finally:
            self._hook = None
            await self._drop(list(self._conns))
            if self._halt.is_set():
                with self._lock:
                    enabled = list(self._clients)
                for bot_id in enabled:
                    self._put_status(bot_id, "off")

    async def _sync(self) -> bool:
        """重读库，再把连接对齐到库里的样子。读库失败只记一笔（类型名）、保持现状、回 ``False``（调用方过一阵再读）。"""
        try:
            plans = await asyncio.to_thread(self._refresh)
        except Exception as exc:  # noqa: BLE001
            log.warning("机器人对账读库失败：%s", type(exc).__name__)
            return False
        with self._lock:
            forced, self._force = self._force, set()
        wanted = {plan.bot.id: plan for plan in plans}
        stale = [
            bot_id
            for bot_id, conn in self._conns.items()
            if bot_id in forced or (plan := wanted.get(bot_id)) is None or plan.key != conn.key
        ]
        going = self._detach(stale)
        self._settle(plans, running=True)  # 停用 / 删除的状态马上定下，不等它们断干净
        await self._finish(going)
        for plan in plans:
            if plan.client is not None and plan.bot.id not in self._conns:
                self._spawn(plan)
        return True

    def _spawn(self, plan: _Plan) -> None:
        assert plan.key is not None
        conn = _Conn(plan.key, asyncio.Event())
        self._conns[plan.bot.id] = conn
        self._put_status(plan.bot.id, "connecting")
        conn.task = asyncio.get_running_loop().create_task(self._guard(plan, conn), name=f"larkbot-conn-{plan.bot.id}")

    def _detach(self, bot_ids: list[int]) -> list[_Conn]:
        """这几条连接从表里拿掉（它们之后的状态回报不再算数）并通知它们收尾。"""
        conns = [conn for bot_id in bot_ids if (conn := self._conns.pop(bot_id, None)) is not None]
        for conn in conns:
            conn.stop.set()
        return conns

    @staticmethod
    async def _finish(conns: list[_Conn]) -> None:
        """等它们自己收尾，超时就取消。"""
        tasks = [conn.task for conn in conns if conn.task is not None]
        if not tasks:
            return
        _, pending = await asyncio.wait(tasks, timeout=STOP_GRACE)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _drop(self, bot_ids: list[int]) -> None:
        await self._finish(self._detach(bot_ids))

    def _learn_open_id(self, bot: store.Bot, client: BotClient) -> None:
        """（在事件循环线程里）连上了，而这个机器人自己的 open_id 还没记：在线程池里取、记下、刷新快照。
        分流靠它认「@ 了本机器人」，没记之前群消息一律不理。不等结果、不抛。取不到会隔 ``OPEN_ID_RETRY_SECONDS`` 再取
        （见 ``_fetch_open_id``）；重新连上时若还有一个在睡的重试，换成一个马上再取的新任务。"""
        try:
            current = self.bot(bot.id)
            if current is None or current.open_id:
                return
            old = self._learning.get(bot.id)
            if old is not None:
                old.cancel()  # 它的 finally 认得「已经不是我了」，不会动新任务的登记
            task = asyncio.get_running_loop().create_task(self._fetch_open_id(bot, client), name=f"larkbot-open-id-{bot.id}")
            self._learning[bot.id] = task
            task.add_done_callback(lambda done, bot_id=bot.id: self._forget_learner(bot_id, done))
        except Exception as exc:  # noqa: BLE001 —— 排不上任务只记一笔，连接照常
            log.warning("机器人「%s」排不上取自己 open_id 的任务：%s", bot.name, type(exc).__name__)

    def _forget_learner(self, bot_id: int, task: asyncio.Task[None]) -> None:
        if self._learning.get(bot_id) is task:
            del self._learning[bot_id]

    async def _fetch_open_id(self, bot: store.Bot, client: BotClient) -> None:
        """取到为止：取不到就在「已连接」的状态上写一句说明，隔 ``OPEN_ID_RETRY_SECONDS`` 再取；不连着了（掉线、停用、
        删除、换了凭据、运行时停了）就收手——下一次连上时 ``_learn_open_id`` 会重新来过。取 open_id 是网络请求，
        在线程池里做，不在连接线程里。日志只记第一次失败（应用没开机器人能力时会一直失败，不能刷屏），且只有异常的类型名。"""
        warned = False
        while True:
            try:
                await asyncio.to_thread(self._store_open_id, bot.id, client)
            except Exception as exc:  # noqa: BLE001 —— 取不到不影响连接：照常是 connected，状态上写明原因
                level = logging.DEBUG if warned else logging.WARNING
                warned = True
                log.log(level, "机器人「%s」没取到自己的 open_id：%s", bot.name, type(exc).__name__)
                self._annotate(bot.id, NO_OPEN_ID)
            else:
                self._annotate(bot.id, "", replacing=NO_OPEN_ID)
                return
            await asyncio.sleep(OPEN_ID_RETRY_SECONDS)
            current = self.bot(bot.id)
            if (
                self._halt.is_set()
                or current is None
                or not current.enabled
                or current.open_id
                or self.client(bot.id) is not client
                or self.status(bot.id)["state"] != "connected"
            ):
                return

    def _annotate(self, bot_id: int, reason: str, *, replacing: str | None = None) -> None:
        """给「已连接」的状态写一句说明（状态与 ``since`` 不动）。已经不是 connected 的不碰；``replacing`` 给了，
        只在现有说明恰好是它时才改（撤掉自己写的说明，不踩别人的）。"""
        with self._lock:
            row = self._status.get(bot_id)
            if row is None or row[0] != "connected" or (replacing is not None and row[1] != replacing):
                return
            self._status[bot_id] = ("connected", reason, row[2])

    def _store_open_id(self, bot_id: int, client: BotClient) -> None:
        """（线程池里）问 Lark、写进 ``bot`` 表、重读库刷新快照（先写后读，``_refresh`` 持锁：不会被一次更早读的旧快照盖掉）。"""
        open_id = client.bot_info()["open_id"]
        conn = self.open()
        try:
            store.set_open_id(conn, bot_id, open_id)
        finally:
            conn.close()
        self._refresh()

    async def _guard(self, plan: _Plan, conn: _Conn) -> None:
        """一条连接的任务：``run_connection`` 不抛（永不放弃），这里再兜一层——什么异常都出不了这个任务。"""
        bot = plan.bot
        assert plan.client is not None
        client = plan.client

        def on_status(state: str, reason: str) -> None:
            if self._conns.get(bot.id) is conn:  # 已经被换掉 / 停掉的旧连接，别再改状态
                self._put_status(bot.id, state, reason)
                if state == "connected":
                    self._learn_open_id(bot, client)

        def handle(event: dict[str, Any]) -> dict[str, Any] | None:
            return self.handler(bot.id, event)  # 每次现取：start 之后再换处理函数也生效

        while not conn.stop.is_set():
            try:
                await wire.run_connection(
                    plan.client, bot.platform, handle, on_status, stop=conn.stop, connect=self._connect, name=bot.name
                )
                return
            except Exception as exc:  # noqa: BLE001 —— 不许传到别的任务
                log.error("机器人「%s」的连接任务出错：%s", bot.name, type(exc).__name__)
                on_status("error", _RESTARTING)
                try:
                    await asyncio.wait_for(conn.stop.wait(), RESTART_SECONDS)
                except TimeoutError:
                    pass


#: ``apply`` 全程持有：同一时刻只有一次对齐，并发调用只会起一个运行时
_APPLY_LOCK = threading.Lock()


def apply(base: Settings, app: Any, *, factory: Callable[[Settings], Runtime] = Runtime) -> Runtime | None:
    """按当下生效的设置（``base`` 叠上后台存的）把运行时起起来或停掉，回 ``app.state.larkbot`` 上此刻挂着的那个（没有是 ``None``）。
    ``serve`` 启动时调一次；设置接口存 / 恢复「机器人问答」那一组之后，经 ``app.state.larkbot_apply`` 再调。

    - 该跑（开关开着、主密钥合法；没配模型也跑：连接照常，提问时回「问答暂时不可用」）：已经挂着一个 → 原样返回它（不重起、
      不动连接）；没有 → ``factory(base)`` 造一个、``start()``、挂上。``start()`` 抛了就不挂（异常交给调用方），并先 ``stop()``
      把半起的停掉：``start()`` 先起循环线程再起 worker，后者抛了时循环线程已经在连 Lark，不停掉就成了谁也停不到的一个。
    - 不该跑：先把 ``app.state.larkbot`` 置 ``None``（原来没有这个属性也置上；管理接口从此看不到它），再 ``stop()`` 原来那个：
      连接断开；还在排队的丢掉、不回话；内存里的会话随它一起没了（与重启相同）；勾了「上下文存库」的机器人，写库队列里还排着的存 / 删
      在 ``stop`` 时先做完（至多 ``STORE_DRAIN_SECONDS``），库里的会话由下一次 ``start`` 的预读读回来，开关再打开接着聊。``stop`` 最多等 5 秒，且会把剩下的时限都花在
      等在途的 worker 上：有一问在途时，这里要等满这 5 秒（那一问先答完则更早）才返回，调用方（保存设置的请求）因此多等这么久；
      那一问不会被打断，之后照常答完、送出（worker 是守护线程）。
    - 全程一把模块级锁（``_APPLY_LOCK``）。锁里会 ``stop()``、等运行时自己的线程，那些线程不碰这把锁，不会互等。
    - 读叠加后的设置开一条新的库连接，用完就关；读库的异常不吞，交给调用方。
    """
    with _APPLY_LOCK:
        conn = db.connect(base.db_path)
        try:
            live = appconfig.effective(conn, base)
        finally:
            conn.close()
        current = getattr(app.state, "larkbot", None)
        if larkstate.state(live).runnable:
            if current is not None:
                return current
            rt = factory(base)
            try:
                rt.start()
            except BaseException:
                rt.stop()  # 半起的（循环线程已经起了）停掉再抛；不挂
                raise
            app.state.larkbot = rt
            return rt
        app.state.larkbot = None
        if current is not None:
            current.stop()
        return None
