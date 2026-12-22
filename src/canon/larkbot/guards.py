"""分流的三道闸：去重、限流、提示节流。

全在进程内存里，时钟都可注入。**不碰网络、不碰库、不打日志**（里面没有任何一条文字内容，只有 id 与计数）。

线程：分流在事件循环线程里调 ``Dedupe.seen`` / ``RateLimiter.admit`` / ``HintThrottle.allow``，worker 在别的线程里调
``RateLimiter.leave``，所以每个类一把锁。
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable

#: 每人每分钟几问
PER_MINUTE = 6
#: 每人每天几问
PER_DAY = 200
#: 每个机器人每小时几问
BOT_PER_HOUR = 300
#: 每个机器人记最近多少个 id 用来去重
DEDUPE = 5000
#: 同一会话同一种提示多久最多一次（秒）
HINT_WINDOW = 600.0

_MINUTE = 60.0
_HOUR = 3600.0
_DAY = 86400.0


class Dedupe:
    """每个机器人只记最近 ``limit`` 个 id（消息 id、事件 id）。Lark 没等到回执会重推，重推的 id 不变。"""

    def __init__(self, limit: int = DEDUPE) -> None:
        self._limit = max(1, limit)
        self._lock = threading.Lock()
        self._seen: dict[int, OrderedDict[str, None]] = {}

    def seen(self, bot_id: int, ident: str) -> bool:
        """第一次见 → ``False`` 并记下；之后 → ``True``。"""
        with self._lock:
            ids = self._seen.setdefault(bot_id, OrderedDict())
            if ident in ids:
                return True
            ids[ident] = None
            while len(ids) > self._limit:
                ids.popitem(last=False)
            return False


class RateLimiter:
    """在途（同一个人同一个机器人同时一问）+ 每人每分钟 / 每天 + 每机器人每小时。

    ``admit`` 放行时才计数并标成在途；被拒的（``busy`` / ``rate``）什么都不记。时间窗是滑动的：
    最近 60 秒 / 24 小时 / 1 小时内放行过几次。``leave`` 归还在途；``refund=True`` 时连这次 ``admit`` 记下的次数
    也退掉（没真排上队的那一问：队列满了的人反复重试，不能把机器人一小时的名额烧光）。

    「停止」指令：``stop`` 给这个人在途的那一问记上「停」（没有在途就什么都不记），答的那边用 ``stopped`` 看；
    「停」只跟着在途走——``leave`` 一并清掉，下一问不会被上一次的「停」误伤。
    """

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        #: 在途的人 -> 他这一问是在什么时刻放行的（退次数时按这个时刻找回那一条记录）
        self._busy: dict[tuple[int, str], float] = {}
        #: 在途的人里，发了「停止」的（总是 ``_busy`` 的子集）
        self._stopped: set[tuple[int, str]] = set()
        #: 每个人最近 24 小时每次放行的时刻（先后顺序，最多 PER_DAY 条）
        self._asked: dict[tuple[int, str], deque[float]] = {}
        #: 每个机器人最近 1 小时每次放行的时刻（最多 BOT_PER_HOUR 条）
        self._bots: dict[int, deque[float]] = {}
        self._swept = clock()

    def admit(self, bot_id: int, open_id: str) -> str | None:
        """``None`` = 放行（计数 + 标成在途）；否则是 ``cards.HINTS`` 的键：``"busy"`` / ``"rate"``。"""
        who = (bot_id, open_id)
        now = self._clock()
        with self._lock:
            self._sweep(now)
            if who in self._busy:
                return "busy"
            asked = self._asked.get(who)
            if asked is not None:
                _expire(asked, now - _DAY)
                if len(asked) >= PER_DAY or _count_since(asked, now - _MINUTE) >= PER_MINUTE:
                    return "rate"
            hour = self._bots.get(bot_id)
            if hour is not None:
                _expire(hour, now - _HOUR)
                if len(hour) >= BOT_PER_HOUR:
                    return "rate"
            self._asked.setdefault(who, deque()).append(now)
            self._bots.setdefault(bot_id, deque()).append(now)
            self._busy[who] = now
            return None

    def leave(self, bot_id: int, open_id: str, *, refund: bool = False) -> None:
        """归还在途。多还、没借过就还，都不出错。

        ``refund=True``：这一问没真排上队（队列满了、入队出了意外），把这次 ``admit`` 记下的次数一并退掉——
        每分钟 / 每天（同一份记录）与机器人每小时。只退「还握着在途」的那一次；正常答完的 ``leave`` 不退。
        """
        who = (bot_id, open_id)
        with self._lock:
            stamp = self._busy.pop(who, None)
            self._stopped.discard(who)
            if refund and stamp is not None:
                _forget(self._asked.get(who), stamp)
                _forget(self._bots.get(bot_id), stamp)

    def stop(self, bot_id: int, open_id: str) -> bool:
        """这个人此刻有在途的一问 → 记上「停」、回 ``True``；没有 → 什么都不记、回 ``False``。"""
        who = (bot_id, open_id)
        with self._lock:
            if who not in self._busy:
                return False
            self._stopped.add(who)
            return True

    def stopped(self, bot_id: int, open_id: str) -> bool:
        """这个人在途的那一问被喊了「停」没有。"""
        with self._lock:
            return (bot_id, open_id) in self._stopped

    def _sweep(self, now: float) -> None:
        """每小时清一遍：24 小时没问过的人、1 小时没人问的机器人，不再占着内存。锁内调。"""
        if now - self._swept < _HOUR:
            return
        self._swept = now
        for times in self._asked.values():
            _expire(times, now - _DAY)
        for times in self._bots.values():
            _expire(times, now - _HOUR)
        self._asked = {who: times for who, times in self._asked.items() if times}
        self._bots = {bot_id: times for bot_id, times in self._bots.items() if times}


def _forget(times: deque[float] | None, stamp: float) -> None:
    """从记录里拿掉一次放行（已经过期被丢了就算了）。"""
    if times is None:
        return
    try:
        times.remove(stamp)
    except ValueError:
        pass


def _expire(times: deque[float], cutoff: float) -> None:
    """丢掉不晚于 ``cutoff`` 的（队首是最早的）。"""
    while times and times[0] <= cutoff:
        times.popleft()


def _count_since(times: deque[float], cutoff: float) -> int:
    """晚于 ``cutoff`` 的有几个（从队尾往前数，遇到旧的就停）。"""
    count = 0
    for stamp in reversed(times):
        if stamp <= cutoff:
            break
        count += 1
    return count


class HintThrottle:
    """同一个机器人、同一处（会话 id 或 open_id）、同一种提示，``window`` 秒内最多一次（只管被动提示）。

    被拒的调用不顺延窗口：从上一次放行算起。表按「上次放行的先后」排，过期的从最前面丢，所以不会越攒越多。
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic, window: float = HINT_WINDOW) -> None:
        self._clock = clock
        self._window = window
        self._lock = threading.Lock()
        self._last: OrderedDict[tuple[int, str, str], float] = OrderedDict()

    def allow(self, bot_id: int, where: str, hint: str) -> bool:
        now = self._clock()
        slot = (bot_id, where, hint)
        with self._lock:
            while self._last and next(iter(self._last.values())) <= now - self._window:
                self._last.popitem(last=False)
            last = self._last.get(slot)
            if last is not None and now - last < self._window:
                return False
            self._last[slot] = now
            self._last.move_to_end(slot)
            return True
