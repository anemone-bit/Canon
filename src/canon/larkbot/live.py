"""机器人答的过程中往卡上推：进度口径、两种卡面（卡片实体 / IM 分段刷新）、只推最新值的推送器。

零件，不碰库、不读模型；谁来喂事件、什么时候收尾，是回答流程（``answer.py``）的事。贯穿的规矩：

- 推到卡上的正文每次都是**整段**过 ``cards.sanitize``（写到一半的外站链接也不放过），不是只净化新增的部分；
- 推送在自己的线程里：读模型的线程只调 ``Pusher.offer``（存一下就回），不会被 Lark 的慢拖住；
- 同一张卡的操作排成一队（卡面自己的一把锁，锁里发请求是有意的），所以收尾换上去的回答卡，
  不会被还在路上的某次推送盖掉；
- 日志里只有机器人名、Lark 的 code 或异常类型名——不出现推的正文（U6）。
"""

from __future__ import annotations

import logging
import threading
import time
from abc import ABC, abstractmethod
from typing import Any

from canon.agent.chat import TextEvent, ToolEvent
from canon.larkbot import cards
from canon.larkbot.api import BotClient
from canon.larkbot.cards import BODY_ID, PROGRESS_ID
from canon.notify.lark import LarkError

log = logging.getLogger(__name__)

#: 流式卡（卡片实体）两次推送之间至少隔多少秒
STREAM_EVERY = 0.5
#: 分段刷新（IM 占位卡上整张 PATCH）两次推送之间至少隔多少秒
SEGMENT_EVERY = 1.5
#: 推送里每个请求的超时秒数（Lark 不回，就别拖住这一张卡的队）
PUSH_TIMEOUT = 3.0
#: 推送连着失败几次就放弃（这张卡不再中途推，等收尾）
FAIL_LIMIT = 3
#: 分段刷新：一次「不知道 Lark 收没收到」的推送（超时、断线、看不懂的回复）之后，收尾要等这么久再发——
#: IM 的 PATCH 没有 sequence，那次被放弃的请求 Lark 可能晚一点照样处理，晚到收尾之后就把回答卡盖回半截
SETTLE_SECONDS = 5.0
#: 读文档的工具名（不算「检索」，算「读了」）
READER = "get_doc"


def _why(exc: BaseException) -> str:
    """失败的原因，只给 Lark 的 code 或异常的类型名（文本里可能带地址与内容）。"""
    code = exc.code if isinstance(exc, LarkError) else None
    return f"code={code}" if code is not None else type(exc).__name__


# ── 进度 ──────────────────────────────────────────────────────────────────


class Progress:
    """进度行的计数，口径同网页问答的 ``traceSummary``：检索次数、读了几篇（按篇去重、只数读成功的）、写没写、是不是在重答。

    只在喂事件的那条线程里用，不带锁。
    """

    def __init__(self) -> None:
        self._lookups = 0
        self._read: set[str] = set()
        self._writing = False
        self._retrying = False

    def feed(self, event: Any) -> None:
        if isinstance(event, ToolEvent):
            if event.state == "start":
                self._writing = False
                if event.name != READER:
                    self._lookups += 1
            elif event.name == READER and event.state == "ok":
                self._read.add(str(event.args.get("basename") or ""))
        elif isinstance(event, TextEvent) and event.delta:
            self._writing = True

    def restart(self) -> None:
        """撞窗重答：计数从头来，之后一直标着「重答」。"""
        self._lookups = 0
        self._read.clear()
        self._writing = False
        self._retrying = True

    def line(self) -> str:
        return cards.progress_line(self._lookups, len(self._read), writing=self._writing, retrying=self._retrying)


# ── 卡面 ──────────────────────────────────────────────────────────────────


class Board(ABC):
    """一张卡的卡面：``show`` 推中途的进度与正文，``restart`` 撞窗重答时清正文，``finish`` 换上最后的回答卡。

    三个方法都拿着卡面自己的一把锁做完（锁里发请求，是有意的：同一张卡的操作排成一队）。
    ``show`` 失败会抛（由推送器数）；``restart`` 与 ``finish`` 不抛。``finish`` 之后卡面 ``closed``，
    再来的 ``show`` / ``restart`` / ``finish`` 都不发请求。

    接口（推送器与回答流程只用这些）：``message_id``、``title``（机器人名，日志里认这张卡的唯一线索）、
    ``every``、``closed``，和 ``show`` / ``restart`` / ``finish``。
    """

    def __init__(self, client: BotClient, message_id: str, title: str, *, site: str = "") -> None:
        self.client = client
        self.message_id = message_id
        #: 机器人名：卡的标题，也是日志里认这张卡的唯一线索
        self.title = title
        self.site = site
        self.closed = False
        self._lock = threading.Lock()

    @property
    @abstractmethod
    def every(self) -> float:
        """两次推送之间至少隔多少秒；每次现读模块变量（测试会改）。"""

    def show(self, progress: str, body: str) -> None:
        with self._lock:
            if not self.closed:
                self._show(progress, body)

    def restart(self, progress: str) -> None:
        with self._lock:
            if self.closed:
                return
            try:
                self._restart(progress)
            except Exception as exc:  # noqa: BLE001 —— 清不掉就算了，收尾会整张换掉；只记原因
                self._fail("重置", exc)

    def finish(self, card: dict[str, Any]) -> bool:
        """把最后的回答卡换上去；换成了回 ``True``。不抛；已经收过尾的再调不发请求、回 ``False``。"""
        with self._lock:
            if self.closed:
                return False
            self.closed = True
            return self._finish(card)

    @abstractmethod
    def _show(self, progress: str, body: str) -> None: ...

    @abstractmethod
    def _restart(self, progress: str) -> None: ...

    @abstractmethod
    def _finish(self, card: dict[str, Any]) -> bool: ...

    def _fail(self, what: str, exc: BaseException) -> None:
        log.info("机器人 %s 的卡片%s失败：%s", self.title, what, _why(exc))

    def _patch_message(self, card: dict[str, Any]) -> bool:
        """用 IM 的接口把整张卡换掉；不抛。"""
        try:
            self.client.update_card(self.message_id, card)
        except Exception as exc:  # noqa: BLE001 —— 回 False 由调用方另想办法；只记原因
            self._fail("IM 更新", exc)
            return False
        return True


class StreamBoard(Board):
    """卡片实体（流式卡）：进度行与正文区是两个带 ``element_id`` 的元素，各自往里推全文，客户端接着打字。

    sequence：每张卡自己从 1 数起，每发一次 CardKit 请求之前加一，被拒的也算用掉。
    """

    def __init__(self, client: BotClient, card_id: str, message_id: str, title: str, *, site: str = "") -> None:
        super().__init__(client, message_id, title, site=site)
        self.card_id = card_id
        self._sequence = 0
        #: 上一次**成功**推上去的进度行（``None`` = 刚建好，算什么都没推过）与正文
        self._progress: str | None = None
        self._body = ""

    @property
    def every(self) -> float:
        return STREAM_EVERY

    def _next(self) -> int:
        self._sequence += 1
        return self._sequence

    def _show(self, progress: str, body: str) -> None:
        if progress != self._progress:
            self.client.stream_text(self.card_id, PROGRESS_ID, progress, self._next(), timeout=PUSH_TIMEOUT)
            self._progress = progress
        text = cards.sanitize(body, site=self.site)
        if text and text != self._body:  # 空串不推：Lark 会拒
            self.client.stream_text(self.card_id, BODY_ID, text, self._next(), timeout=PUSH_TIMEOUT)
            self._body = text

    def _restart(self, progress: str) -> None:
        card = cards.live_card(self.title, progress)
        self.client.replace_card(self.card_id, card, self._next(), timeout=PUSH_TIMEOUT)
        self._progress, self._body = progress, ""

    def _finish(self, card: dict[str, Any]) -> bool:
        try:
            self.client.replace_card(self.card_id, cards.settled(card), self._next())
            return True
        except Exception as exc:  # noqa: BLE001 —— 退到下一步；只记原因
            self._fail("整卡替换", exc)
        try:
            self.client.card_settings(self.card_id, {"config": {"streaming_mode": False}}, self._next())
        except Exception as exc:  # noqa: BLE001 —— 关不掉也往下走：IM 的 PATCH 有可能照样成
            self._fail("关流式", exc)
        return self._patch_message(card)


class SegmentBoard(Board):
    """IM 占位卡上的分段刷新（卡片实体不可用时）：每次推送是把整张卡 PATCH 一遍。

    IM 的 PATCH 没有 sequence：一次中途推送没回音（``LarkError`` 而 ``code is None``：超时、断线、看不懂的回复）
    时，Lark 那头可能晚一点照样处理它。所以这之后这张卡不再中途推（路上最多一张旧卡），收尾先等到
    那次推送之后 ``SETTLE_SECONDS`` 秒再发，免得回答卡被晚到的半截盖掉。带错误码的失败是明确被拒，照常推。
    """

    def __init__(self, client: BotClient, message_id: str, title: str, *, site: str = "") -> None:
        super().__init__(client, message_id, title, site=site)
        #: 上一次成功推上去的整张卡（``None`` = 还没推过）
        self._card: dict[str, Any] | None = None
        #: 有过一次没回音的推送：收尾最早在这个时刻（``time.monotonic()`` 的读数）发；``None`` = 没有过
        self._settle_at: float | None = None

    @property
    def every(self) -> float:
        return SEGMENT_EVERY

    def _show(self, progress: str, body: str) -> None:
        if self._settle_at is not None:
            return
        card = cards.live_card(self.title, progress, body, site=self.site, streaming=False)
        if card != self._card:
            self._update(card)
            self._card = card

    def _restart(self, progress: str) -> None:
        if self._settle_at is not None:
            return
        card = cards.placeholder_card(self.title, progress)
        self._update(card)
        self._card = card

    def _update(self, card: dict[str, Any]) -> None:
        """中途推一次；没回音（``code is None``）就记下收尾最早什么时候发，再原样抛出。"""
        try:
            self.client.update_card(self.message_id, card, timeout=PUSH_TIMEOUT)
        except LarkError as exc:
            if exc.code is None:
                self._settle_at = time.monotonic() + SETTLE_SECONDS
            raise

    def _finish(self, card: dict[str, Any]) -> bool:
        while self._settle_at is not None and (left := self._settle_at - time.monotonic()) > 0:
            time.sleep(left)  # 循环：sleep 偶尔会比要的早醒一点点
        return self._patch_message(card)


# ── 推送器 ────────────────────────────────────────────────────────────────


class Pusher:
    """读模型的线程只管 ``offer`` 最新的 ``(进度行, 正文)``，真正往卡上推的是这里的一条 daemon 线程。

    - ``offer`` 只存最新值（盖掉还没推出去的旧值）、叫醒线程；不阻塞、不抛；
    - 线程每隔 ``board.every`` 秒最多推一次，推的是**此刻最新**的值；
    - 连着失败 ``FAIL_LIMIT`` 次就放弃（``dead``）：这张卡不再中途推，等收尾整张换；
    - ``stop`` 之后（或 ``dead`` 之后）``offer`` 是空操作。
    """

    def __init__(self, board: Board) -> None:
        self._board = board
        self._cond = threading.Condition()
        self._pending: tuple[str, str] | None = None
        self._stopped = False
        #: 连着失败满了 ``FAIL_LIMIT`` 次，线程已经退出
        self.dead = False
        self._last = time.monotonic()  # 第一次推送也要等满 ``every``
        self._thread = threading.Thread(target=self._run, name="larkbot-push", daemon=True)
        self._thread.start()

    def offer(self, progress: str, body: str) -> None:
        with self._cond:
            if self._stopped or self.dead:
                return
            self._pending = (progress, body)
            self._cond.notify()

    def stop(self) -> None:
        """不再推（待推的丢掉）；等在途的那一次结束（最多 ``PUSH_TIMEOUT + 1`` 秒）。幂等、不抛。"""
        with self._cond:
            self._stopped = True
            self._pending = None
            self._cond.notify_all()
        if self._thread is not threading.current_thread():
            self._thread.join(PUSH_TIMEOUT + 1)

    def _take(self) -> tuple[str, str] | None:
        """等到有待推的值、又过了间隔，取走它；``stop`` 了回 ``None``。等待能被 ``stop`` 立刻叫醒。"""
        with self._cond:
            while not self._stopped:
                if self._pending is None:
                    self._cond.wait()
                    continue
                remaining = self._last + self._board.every - time.monotonic()
                if remaining <= 0:
                    item, self._pending = self._pending, None
                    return item
                self._cond.wait(remaining)
        return None

    def _run(self) -> None:
        failures = 0
        while (item := self._take()) is not None:
            try:
                self._board.show(*item)
            except Exception as exc:  # noqa: BLE001 —— 推不上去不能拖垮回答；只记原因
                failures += 1
                log.info("机器人 %s 的卡片推送失败（连着第 %d 次）：%s", self._board.title, failures, _why(exc))
                if failures >= FAIL_LIMIT:
                    self.dead = True
                    return
            else:
                failures = 0
            self._last = time.monotonic()
