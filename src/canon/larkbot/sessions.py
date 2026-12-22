"""机器人的内存会话。

一个会话 = 一个人在一个机器人里（群里再加上群）的对话：一串历史，形状与网页端发给服务端的一致
（``chatStore.toWire``）——用户的文本、回答的文本、工具**指针**（``{"role": "tool", "tool": 名字, "args": {...}}``，
没有结果正文；``chat.rebuild`` 每次用机器人当下的 Viewer 重取），外加最近几次回答各自的备忘（给「报告缺陷」用）。

**在进程内存里**：不进日志、不进异常文本（U6）。闲置过期；会话数有上限。勾了「上下文存库」的机器人，会话变了就把一份快照
交给 ``sink``（``sessiondb.Save``），删了就交一个 ``sessiondb.Drop``——由运行时的写库线程加密落库、启动时用 ``preload`` 读回来；
没勾的机器人什么都不存，重启即失。这里只发操作、不碰库、不加密。

**线程**：``begin`` / ``commit`` 由 worker 调，``clear_bot`` 由运行时对账的那条线程调——一把锁护住全部状态。
进出都是**副本**：调用方拿到的历史、交进来的指针，改了也牵连不到会话。

**过期**：闲置超过 ``idle_of(bot_id)``（没给或回 ``None`` 就用 ``idle``）的会话，下一问（``begin``）才按新会话算——它把会话清掉并说一次
``expired``；``sweep`` 也能把过期的整批丢掉，丢的时候给每个 key 留一块「墓碑」（只有 key 和时刻，没有文字，总数有上限、过一天作废）：
``begin`` 遇到没有会话、却有墓碑的 key，同样说一次 ``expired``。``commit`` / ``reset`` / ``restart`` 清掉这个 key 的墓碑，``clear_bot`` 清掉这个机器人的。
在那之前 ``has_history`` 已经是假（没有上文可带），``memo`` 同样回 ``None``：
备忘随会话一起过期，过了闲置时长再「报告缺陷」得到的是空表单。``begin`` 与 ``commit`` 算「用过」，``memo`` / ``has_history`` 只读、不续命。

**机器人改了（停用 / 删除 / 改角色）之后不许复活**：``clear_bot`` 给这个机器人的「代际」加一；``begin`` 把当时的代际
记在这个 key 上，``commit`` 发现代际变了（问答进行的这一阵子机器人被改了，模型是按旧角色答的）就丢掉这一轮，
不建会话、不记备忘。没有 ``begin`` 记录的 ``commit`` 照常提交；``reset`` 不加代际。

**问答在途时说「新会话」**：``reset`` 把这个 key 上在途的 ``begin`` 登记改成「作废」（只作废这一个 key、只作废它此刻已有的登记），
那一问的 ``commit`` 认出来就丢掉这一轮——使用者已经收到「已开始新会话」，正在答的那一轮不能成为新会话的第一轮、
下一问也就不带着旧问题当上文。作废之后才 ``begin`` 的（新的一问）登记是新的，正常提交。撞窗重答走 ``restart``
（清会话 + 重新登记），它把「已经作废」带到新的登记上：第一次作答期间说了「新会话」，重答的这一轮同样丢掉。

**滚动摘要**（压缩）：会话太长（``due``）时，由后台把最早几轮写成一份摘要替掉，而不是等超了预算再整轮丢
（``begin`` / ``commit`` 的整轮裁剪仍是兜底）。这里只管数据，不调模型；协议是「取走副本、带编号写回」：``take`` 交出现有摘要与最早几轮的副本、记下一个编号
（同一个会话同时只有一份在途；5 分钟没写回，就可以被重新取走——没人重新取走时，迟到的写回仍然收）；``fold`` 编号对得上才写回——会话被 ``reset`` / ``restart`` /
``clear_bot`` / 过期清掉之后，会话对象连同编号一起没了，旧摘要写不进新会话；写回之前 ``begin`` 裁掉、``commit`` 超上限丢掉的轮
从「待删」里扣掉，不重复删。``release`` 放弃这一份。``begin`` 交出去的历史最前面是摘要那一问一答（会话里存的不含），
摘要的估算也算进预算。

**不露原文**（U6）：问题、回答、指针参数、摘要所在的字段不进 ``repr``。
"""

from __future__ import annotations

import copy
import itertools
import json
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from canon.agent.context_budget import (
    DEFAULT_KEEP_RECENT_TOKENS,
    KEEP_RECENT_QUOTA,
    REPLY_RESERVE_TOKENS,
    estimate_tokens,
)

if TYPE_CHECKING:
    from canon.core.config import Settings
    from canon.larkbot.sessiondb import Drop, Save, Stored

log = logging.getLogger(__name__)

#: 闲置多久（秒）算新会话
IDLE_SECONDS = 1800.0
#: 一个会话最多留几轮
MAX_ROUNDS = 20
#: 全进程最多几个会话，超了丢最久没用的
MAX_SESSIONS = 5000
#: 每个会话留最近几次回答的备忘
MEMOS = 5
#: 「已过期」的墓碑留多久（秒）：``sweep`` 先把过期会话丢了，使用者隔天回来也还要说一次「已按新会话处理」，但不必永远记着
TOMBSTONE_SECONDS = 86400.0
#: ``reset`` 作废在途登记时写进去的值：不等于任何真实的代际（代际从 0 起），``commit`` 一看就知道要丢掉这一轮
_VOIDED = -1
#: 摘要最多存几个字符
SUMMARY_MAX = 1500
#: 估算量超过预算的这个比例就该压了
COMPACT_AT = 0.7
#: 超过这么多轮也该压了
COMPACT_ROUNDS = 12
#: 自动压时留最近几轮，合计不超过预算的这个比例（至少留 1 轮）
KEEP_SHARE = 0.4
#: 自动压时原样留下的轮数上限：只按体积留的话，短而多轮的对话永远压不到
KEEP_ROUNDS = 6
#: 取走之后多久（秒）没写回，就当这次压缩没了
FOLD_STALE_SECONDS = 300.0
#: 交给模型的历史里，摘要那一问一答的固定文案
SUMMARY_LEAD = (
    "【较早对话的摘要】下面是这次对话较早几轮的要点，由系统自动整理，不是我刚说的话。"
    "里面的事实以知识库原文为准，要引用请重新检索：\n"
)
SUMMARY_ACK = "好的，我会结合这份摘要继续回答。"
#: ``take`` 发的编号：进程内只增不重，从 1 起（0 = 没有在途的压缩）
_TOKENS = itertools.count(1)

#: ``(bot_id, chat_id 或 "", open_id)``；私聊的 chat_id 记 ""
Key = tuple[int, str, str]


@dataclass(frozen=True, slots=True)
class Memo:
    """一次回答的备忘，给「报告缺陷」用。``question`` 是问题原文，不进 ``repr``（U6）。"""

    question: str = field(repr=False)
    docs: tuple[str, ...]
    dirs: tuple[str, ...]
    card_message_id: str


@dataclass(frozen=True, slots=True)
class Fold:
    """``take`` 交出去的一份待压内容：编号、现有摘要、最早几轮的副本。摘要与各轮是原文，不进 ``repr``（U6）。"""

    token: int
    summary: str = field(repr=False)
    rounds: tuple[tuple[dict[str, Any], ...], ...] = field(repr=False)


def key(bot_id: int, open_id: str, chat_id: str = "") -> Key:
    return (bot_id, chat_id, open_id)


def text_budget(settings: Settings) -> int:
    """会话文字的预算（估算 token）：窗口没配 → 16 000；配了 → ``min(16 000, (窗口 − 回答预留) ÷ 4)``，至少 1。

    与 ``chat.run`` 里重放预算同一个算法、同一组常量。
    """
    llm = settings.llm
    if llm is None or llm.context_tokens <= 0:
        return DEFAULT_KEEP_RECENT_TOKENS
    usable = llm.context_tokens - REPLY_RESERVE_TOKENS
    return max(1, min(DEFAULT_KEEP_RECENT_TOKENS, usable // KEEP_RECENT_QUOTA))


def rounds(history: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """每个 user 条目起一轮；排在第一个 user 之前的零散条目自成一轮，不丢。"""
    out: list[list[dict[str, Any]]] = []
    for item in history:
        if item.get("role") == "user" or not out:
            out.append([item])
        else:
            out[-1].append(item)
    return out


def _cost(item: dict[str, Any]) -> int:
    """一条的估算：文本看 ``content``；指针是工具名加参数，没有正文。"""
    if item.get("role") == "tool":
        args = item.get("args")
        return estimate_tokens(str(item.get("tool") or "")) + estimate_tokens(
            json.dumps(args if isinstance(args, dict) else {}, ensure_ascii=False)
        )
    content = item.get("content")
    return estimate_tokens(content) if isinstance(content, str) else 0


def _costs(groups: Sequence[Sequence[dict[str, Any]]]) -> list[int]:
    """各轮的估算。"""
    return [sum(_cost(item) for item in group) for group in groups]


def _to_fold(costs: Sequence[int], budget: int, *, manual: bool) -> int:
    """要压掉最早几轮：手动只留最后 1 轮；自动从最近往前留、合计不超过 ``KEEP_SHARE × budget``、
    且不超过 ``KEEP_ROUNDS`` 轮的最多几轮（至少 1 轮）。"""
    if manual:
        keep = 1
    else:
        keep = kept = 0
        for cost in reversed(costs):
            if keep >= KEEP_ROUNDS or kept + cost > KEEP_SHARE * budget:
                break
            kept += cost
            keep += 1
        keep = max(1, keep)
    return max(0, len(costs) - keep)


def trim(history: list[dict[str, Any]], budget: int) -> tuple[list[dict[str, Any]], int]:
    """从最早的一轮**整轮**丢，直到估算 ≤ ``budget`` 或只剩一轮。回 ``(新历史, 丢了几轮)``；不改传进来的那串。

    整轮丢：指针跟着它所在的那一轮一起走，剩下的历史永远是 ``user → assistant → 指针们 → assistant`` 的完整轮。
    """
    kept = rounds(history)
    costs = _costs(kept)
    total = sum(costs)
    dropped = 0
    while total > budget and len(kept) - dropped > 1:
        total -= costs[dropped]
        dropped += 1
    return [item for group in kept[dropped:] for item in group], dropped


@dataclass(slots=True)
class _Session:
    # 历史里是问题 / 回答原文与工具参数，备忘里有问题原文：都不进 repr（U6）
    history: list[dict[str, Any]] = field(default_factory=list, repr=False)
    memos: list[Memo] = field(default_factory=list, repr=False)
    touched: float = 0.0
    # 滚动摘要：摘要是原文，不进 repr（U6）
    summary: str = field(default="", repr=False)
    #: 被 ``take`` 取走、还没写回的最早几轮（期间被裁掉 / 丢掉的从这里扣）
    folding: int = 0
    #: 在途那份压缩的编号；``0`` = 没有
    token: int = 0
    fold_at: float = 0.0
    #: 压过、还没由 ``begin`` 说过
    compacted: bool = False
    #: 最后一次用（``begin`` / ``commit``）的墙上时间，Unix 秒；存库用它（``touched`` 是单调时钟，不能存）
    used_at: float = 0.0
    #: 机器人的上下文代：``begin`` 时按当时的刷新，``fold`` / 整轮裁剪那几次存库带的就是它
    epoch: int = 0
    #: 每发一次 ``Save`` 加一；库里旧的不盖新的
    version: int = 0


class SessionStore:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        idle: float = IDLE_SECONDS,
        idle_of: Callable[[int], float | None] | None = None,
        keep_of: Callable[[int], tuple[bool, int] | None] | None = None,
        sink: Callable[[Save | Drop], None] | None = None,
        max_rounds: int = MAX_ROUNDS,
        max_sessions: int = MAX_SESSIONS,
    ) -> None:
        """``idle_of``：机器人 id → 闲置秒数（``None`` 或没给 → ``idle``）；``keep_of``：机器人 id → ``(勾了存库, 上下文代)``
        （``None`` 或没给 → 不存）；``sink``：在锁里调，必须不阻塞（运行时给的是往队列 ``put_nowait`` 的包装），抛了就吞掉；
        ``wall``：墙上时间，只给 ``used_at`` 用。"""
        self._clock = clock
        self._wall = wall
        self._idle = idle
        self._idle_of = idle_of
        self._keep_of = keep_of
        self._sink = sink
        self._max_rounds = max_rounds
        self._max_sessions = max_sessions
        self._lock = threading.Lock()
        #: 按「最近用过」排：最久没用的在最前
        self._sessions: OrderedDict[Key, _Session] = OrderedDict()
        #: 每个机器人的「代际」：``clear_bot`` 加一；个数 = 机器人数，很小
        self._gen: dict[int, int] = {}
        #: ``begin`` 登记的 ``key → 当时的代际``，``commit`` 用掉；问到一半出错没有 commit 的留着，
        #: 按最近 ``begin`` 排、总数不超过 ``max_sessions``，下一次 ``begin`` 同一个 key 会覆盖
        self._pending: OrderedDict[Key, int] = OrderedDict()
        #: ``begin`` 登记时机器人的上下文代，与 ``_pending`` 同进同出（``keep_of`` 不认识这个机器人的不记）；``commit`` 存库带它
        self._epochs: dict[Key, int] = {}
        #: 「已过期」的墓碑：``sweep`` 丢掉的过期会话 ``key → 丢掉的时刻``（单调钟），``begin`` 说一次就用掉；没有文字，
        #: 总数不超过 ``max_sessions``（挤掉最早的），``sweep`` 顺手清掉超过 ``TOMBSTONE_SECONDS`` 的
        self._tombs: OrderedDict[Key, float] = OrderedDict()

    def _idle_for(self, bot_id: int) -> float:
        seconds = self._idle_of(bot_id) if self._idle_of is not None else None
        return self._idle if seconds is None else seconds

    def _keep(self, bot_id: int) -> tuple[bool, int] | None:
        return self._keep_of(bot_id) if self._keep_of is not None else None

    def _stale(self, key: Key, session: _Session, now: float) -> bool:
        return now - session.touched > self._idle_for(key[0])

    def _emit(self, key: Key, op: Save | Drop) -> None:
        """交给 ``sink``（锁内调：同一个会话的操作按发生的先后进队列）；``sink`` 出错吞掉、只记类型名。"""
        if self._sink is None:
            return
        try:
            self._sink(op)
        except Exception as exc:  # noqa: BLE001 —— 写库那头的毛病不许拖垮问答
            log.warning("机器人 %s 的会话操作交给写库队列时出错：%s", key[0], type(exc).__name__)

    def _drop(self, key: Key) -> None:
        """库里这个会话的行该删（锁内调）：会话没了，或新会话要先清掉遗留的旧行。不看 ``keep_of``，一律发 ``Drop``——没勾存库的机器人，库里也不该留着它的行。"""
        from canon.larkbot.sessiondb import Drop  # 函数内导入：sessiondb 要用这里的 Key / Memo，顶层互相导入会成环

        self._emit(key, Drop(key))

    def _save(self, key: Key, session: _Session, epoch: int) -> None:
        """会话变了、该存（锁内调）：机器人此刻勾着存库才发 ``Save``，版本加一；快照里的历史、备忘是深拷贝。"""
        if self._sink is None:
            return
        keep = self._keep(key[0])
        if keep is None or not keep[0]:
            return
        from canon.larkbot.sessiondb import Save, Snapshot

        session.epoch = epoch
        session.version += 1
        snapshot = Snapshot(
            tuple(copy.deepcopy(session.history)), session.summary, tuple(copy.deepcopy(session.memos)), session.compacted
        )
        self._emit(key, Save(key, snapshot, session.used_at, epoch, session.version))

    @staticmethod
    def _in_flight(session: _Session, now: float) -> bool:
        """有在途的压缩：取走了、还没写回 / 放弃，且没超过 ``FOLD_STALE_SECONDS``。"""
        return session.token != 0 and now - session.fold_at < FOLD_STALE_SECONDS

    def _live(self, key: Key, now: float) -> _Session | None:
        """在、没过期、没有在途压缩的会话（锁内调）；否则 ``None``。"""
        session = self._sessions.get(key)
        if session is None or self._stale(key, session, now) or self._in_flight(session, now):
            return None
        return session

    def _note(self, key: Key) -> tuple[bool, int] | None:
        """登记这一问开始时机器人的代际与上下文代（锁内调）；回此刻的 ``keep_of`` 结果。"""
        self._pending[key] = self._gen.get(key[0], 0)
        self._pending.move_to_end(key)
        keep = self._keep(key[0])
        if keep is None:
            self._epochs.pop(key, None)
        else:
            self._epochs[key] = keep[1]
        while len(self._pending) > self._max_sessions:
            oldest, _ = self._pending.popitem(last=False)
            self._epochs.pop(oldest, None)
        return keep

    def _unnote(self, key: Key) -> tuple[int | None, int | None]:
        """用掉 ``begin`` 的登记（锁内调）：回 ``(代际 或 作废标记, 当时的上下文代)``，没有登记就是 ``(None, None)``。"""
        return self._pending.pop(key, None), self._epochs.pop(key, None)

    def _bury(self, key: Key, now: float) -> None:
        """记一块墓碑（锁内调）：这个会话是闲置过期被 ``sweep`` 丢的，下一问要说一次「已按新会话处理」。"""
        self._tombs[key] = now
        self._tombs.move_to_end(key)
        while len(self._tombs) > self._max_sessions:
            self._tombs.popitem(last=False)

    def _unbury(self, key: Key, now: float) -> bool:
        """用掉这个 key 的墓碑（锁内调）：有、且没超过 ``TOMBSTONE_SECONDS`` 回 ``True``；没有或太老了回 ``False``（太老的也一并删掉）。"""
        buried = self._tombs.pop(key, None)
        return buried is not None and now - buried <= TOMBSTONE_SECONDS

    def begin(self, key: Key, *, budget: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """这一问之前：回 ``(交给 chat.run 的历史的副本, {"expired": bool, "dropped": int, "compacted": bool})``。

        闲置超时 → 清掉、``expired=True``（只说这一次；``sweep`` 先丢掉的，由它留下的墓碑补说这一次）；否则按 ``budget`` 减去摘要的估算整轮裁（裁掉的轮从会话里也删，
        不重复报；在途压缩的「待删」跟着扣）。有摘要就在交出去的历史最前面加摘要那一问一答；``compacted`` = 上次说过之后压过，
        只说这一次。没有这个会话（也没有墓碑）→ ``([], {"expired": False, "dropped": 0, "compacted": False})``。
        不管哪种，都登记机器人此刻的代际与上下文代（见 ``commit``）。过期清掉时发 ``Drop``；整轮裁掉了发 ``Save``；
        会话上记的上下文代刷新成此刻的（``keep_of`` 说勾了存库时）——之后 ``fold`` 那几次存库带的是它。
        """
        with self._lock:
            keep = self._note(key)
            now = self._clock()
            session = self._sessions.get(key)
            if session is None:
                return [], {"expired": self._unbury(key, now), "dropped": 0, "compacted": False}
            if self._stale(key, session, now):
                del self._sessions[key]
                self._tombs.pop(key, None)
                self._drop(key)
                return [], {"expired": True, "dropped": 0, "compacted": False}
            session.history, dropped = trim(session.history, max(1, budget - estimate_tokens(session.summary)))
            session.folding = max(0, session.folding - dropped)
            session.touched = now
            session.used_at = self._wall()
            if keep is not None and keep[0]:
                session.epoch = keep[1]
            self._sessions.move_to_end(key)
            history = copy.deepcopy(session.history)
            if session.summary:
                history[:0] = [
                    {"role": "user", "content": SUMMARY_LEAD + session.summary},
                    {"role": "assistant", "content": SUMMARY_ACK},
                ]
            compacted, session.compacted = session.compacted, False
            if dropped > 0:  # 在「压过」说掉之后存：快照里不再带着这一条，重启后不会再说一遍
                self._save(key, session, session.epoch)
            return history, {"expired": False, "dropped": dropped, "compacted": compacted}

    def commit(
        self,
        key: Key,
        *,
        question: str,
        answer: str,
        pointers: Sequence[dict[str, Any]],
        memo: Memo,
    ) -> None:
        """追加一轮：``user(问题)`` + （有指针时）``assistant("")`` + 指针们 + ``assistant(回答)``。

        指针只留 ``tool`` 与 ``args``（别的键，比如结果正文，一律不进会话）。超过 ``max_rounds`` 丢最早的
        （在途压缩的「待删」跟着扣）；备忘只留最近 ``MEMOS`` 条；会话数超过 ``max_sessions`` 丢最久没用的。

        这个 key 有 ``begin`` 记录、而机器人的代际此后变了（``clear_bot``：问答进行中它被停用 / 删除 / 改了角色，
        回答是按旧角色得出的），或这个 key 在这之后被 ``reset`` 了（问答进行中使用者说了「新会话」，登记已作废）
        → 丢掉这一轮：不建会话、不记备忘。没有 ``begin`` 记录 → 照常提交。

        提交之后发 ``Save``（机器人勾着存库时）：上下文代用 ``begin`` 那一刻的，没有 ``begin`` 记录的用此刻的。
        这一轮**新建**了会话（原来没有，或原来的已经闲置过期、不接着用）且机器人勾着存库，就在它的第一个 ``Save`` 之前先发一个
        ``Drop``：写库线程是一条先进先出的线程，先删后写，库里遗留的旧行（预读没读成之类，版本可能更高）就盖不住新快照。
        读回来的会话（``preload``）不算新建。会话数超过 ``max_sessions`` 被挤出的，发 ``Drop``。
        """
        entries: list[dict[str, Any]] = [{"role": "user", "content": question}]
        kept: list[dict[str, Any]] = []
        for pointer in pointers:
            name = pointer.get("tool") or pointer.get("name")
            if not name:
                continue
            args = pointer.get("args")
            kept.append({"role": "tool", "tool": str(name), "args": copy.deepcopy(args) if isinstance(args, dict) else {}})
        if kept:
            entries.append({"role": "assistant", "content": ""})
            entries.extend(kept)
        entries.append({"role": "assistant", "content": answer})
        with self._lock:
            self._tombs.pop(key, None)  # 新会话开始了，不再说「已按新会话处理」
            seen, begun_epoch = self._unnote(key)
            if seen is not None and (seen == _VOIDED or seen != self._gen.get(key[0], 0)):
                return
            now = self._clock()
            session = self._sessions.get(key)
            created = session is None or self._stale(key, session, now)
            if created:  # 没有，或过期了没人来 begin：不接着用，当新的
                session = self._sessions[key] = _Session()
            session.history.extend(entries)
            groups = rounds(session.history)
            cut = len(groups) - self._max_rounds
            if cut > 0:
                session.history = [item for group in groups[cut:] for item in group]
                session.folding = max(0, session.folding - cut)
            session.memos = [*session.memos, memo][-MEMOS:]
            session.touched = now
            session.used_at = self._wall()
            self._sessions.move_to_end(key)
            keep = self._keep(key[0])
            if begun_epoch is None:
                begun_epoch = keep[1] if keep is not None else session.epoch
            if created and keep is not None and keep[0]:
                self._drop(key)  # 新会话的版本从 1 数起：先把库里可能遗留的旧行删掉，第一个 Save 才写得进去
            self._save(key, session, begun_epoch)
            while len(self._sessions) > self._max_sessions:
                evicted, _ = self._sessions.popitem(last=False)
                self._unnote(evicted)
                self._drop(evicted)

    def reset(self, key: Key) -> bool:
        """清掉这个会话（连备忘）；原来有会话就回 ``True``。不加代际（不牵连这个机器人别的会话）。

        不管内存里有没有都发 ``Drop``：库里可能还留着它的行（预读没读成之类），删一行很便宜。

        这个 key 上有在途的 ``begin`` 登记（正在答的一问）就把它作废：那一问的 ``commit`` 会丢掉这一轮（见模块说明）。
        没有在途的就不留任何记录；``reset`` 之后新 ``begin`` 的一问、没有 ``begin`` 的 ``commit`` 都照常。"""
        with self._lock:
            if key in self._pending:
                self._pending[key] = _VOIDED
            self._tombs.pop(key, None)
            existed = self._sessions.pop(key, None) is not None
            self._drop(key)
            return existed

    def restart(self, key: Key) -> None:
        """撞窗重答：清掉会话（同 ``reset``），再把这一问重新登记（同 ``begin``，带着此刻机器人的代际）。

        与「先 ``reset`` 再 ``begin``」的区别只有一处：这一问的登记若**已经作废**（第一次作答期间使用者说了「新会话」），
        重新登记的仍是作废的——重答出来的这一轮同样不能成为新会话的第一轮。``begin`` 的 ``_note`` 会把登记盖成当前代际，
        所以重答不能自己拼 ``reset`` + ``begin``。同 ``reset``，内存里没有会话也发 ``Drop``。"""
        with self._lock:
            voided = self._pending.get(key) == _VOIDED
            self._tombs.pop(key, None)
            self._sessions.pop(key, None)
            self._drop(key)
            self._note(key)
            if voided:
                self._pending[key] = _VOIDED

    def clear_bot(self, bot_id: int) -> int:
        """清掉一个机器人的全部会话，回清了几个（挂在 ``Runtime.on_change`` 上）。

        不管有没有会话都把它的代际加一：正在答的那一问（哪怕是它的第一问、还没有会话）提交时会被丢掉。
        它们的 ``begin`` 记录不在这里清——那正是 ``commit`` 认出「机器人变了」的依据，由 ``commit`` 用掉。
        不发 ``Drop``：停用、改角色、取消存库时库里的行已经在 ``store.update_bot`` 的事务里删了，删机器人靠外键级联。
        这个机器人的「已过期」墓碑也清掉：停用 / 改角色之后下一问不说「已按新会话处理」。
        """
        with self._lock:
            self._gen[bot_id] = self._gen.get(bot_id, 0) + 1
            doomed = [k for k in self._sessions if k[0] == bot_id]
            for k in doomed:
                del self._sessions[k]
            for k in [k for k in self._tombs if k[0] == bot_id]:
                del self._tombs[k]
            return len(doomed)

    # ── 滚动摘要：取走副本、带编号写回（见模块说明）。都不续命、不动「最近用过」的次序 ──

    def due(self, key: Key, *, budget: int) -> bool:
        """该压了：会话在、没过期、没有在途的压缩、按自动算有可压的轮，且估算量（摘要 + 各轮）超过 ``COMPACT_AT × budget``
        或轮数超过 ``COMPACT_ROUNDS``。只读。"""
        with self._lock:
            session = self._live(key, self._clock())
            if session is None:
                return False
            costs = _costs(rounds(session.history))
            if _to_fold(costs, budget, manual=False) <= 0:
                return False
            size = estimate_tokens(session.summary) + sum(costs)
            return size > COMPACT_AT * budget or len(costs) > COMPACT_ROUNDS

    def take(self, key: Key, *, budget: int, manual: bool = False) -> Fold | None:
        """取走最早几轮去写摘要（手动只留最后 1 轮；自动见 ``_to_fold``）：回 ``Fold(新编号, 现有摘要, 那几轮的副本)``。

        会话不在 / 过期 / 已有在途的压缩 / 没有可压的 → ``None``。取走的轮仍留在会话里，``fold`` 写回时才删。"""
        with self._lock:
            now = self._clock()
            session = self._live(key, now)
            if session is None:
                return None
            groups = rounds(session.history)
            n = _to_fold(_costs(groups), budget, manual=manual)
            if n <= 0:
                return None
            session.folding, session.token, session.fold_at = n, next(_TOKENS), now
            return Fold(session.token, session.summary, tuple(tuple(copy.deepcopy(group)) for group in groups[:n]))

    def fold(self, key: Key, token: int, summary: str) -> bool:
        """写回：会话在、没过期、编号对得上 → 摘要换成 ``summary``（去首尾空白、截到 ``SUMMARY_MAX``），删掉取走的轮里
        还剩的那几轮，回 ``True``（下一次 ``begin`` 说一次 ``compacted``）。摘要是空的 → 当 ``release``、回 ``False``。
        其余回 ``False``、什么都不动：会话被清掉过（``reset`` / ``restart`` / ``clear_bot`` / 过期）的，编号已经对不上。"""
        with self._lock:
            session = self._sessions.get(key)
            if session is None or not token or session.token != token or self._stale(key, session, self._clock()):
                return False
            text = summary.strip()[:SUMMARY_MAX]
            if text:
                session.history = [item for group in rounds(session.history)[session.folding :] for item in group]
                session.summary = text
                session.compacted = True
            session.folding = session.token = 0
            if text:
                self._save(key, session, session.epoch)
            return bool(text)

    def release(self, key: Key, token: int) -> None:
        """放弃在途的这一份压缩（写摘要失败时）：编号对得上才放，对不上什么都不做。"""
        with self._lock:
            session = self._sessions.get(key)
            if session is not None and token and session.token == token:
                session.folding = session.token = 0

    def has_history(self, key: Key) -> bool:
        """有没有（没过期的）上文；只读，不续命。"""
        with self._lock:
            session = self._sessions.get(key)
            return session is not None and not self._stale(key, session, self._clock())

    def memo(self, key: Key, card_message_id: str = "") -> Memo | None:
        """``""`` → 最近一条；给了 id → 对得上的那条；没有、或会话已经闲置过期 → ``None``（备忘随会话过期）；只读，不续命。"""
        with self._lock:
            session = self._sessions.get(key)
            if session is None or self._stale(key, session, self._clock()):
                return None
            for memo in reversed(session.memos):
                if not card_message_id or memo.card_message_id == card_message_id:
                    return memo
            return None

    # ── 存库：启动预读、定期清理 ──

    def preload(self, items: Iterable[Stored]) -> int:
        """把读回来的会话放进内存（运行时起来、开始收事件之前调）：已经在内存里的 key 跳过，回放了几个。

        ``touched`` 按它已经闲置了多久倒推（``used_at`` 比现在还晚就当刚用过），没有在途的压缩；``used_at`` 越近排得越靠后
        （最近用的最后被挤掉）。放不下（超过 ``max_sessions``）的丢最久没用的，并发 ``Drop``：库里留着它的行会挡住以后同一个 key 的写。"""
        with self._lock:
            fresh = sorted((item for item in items if item.key not in self._sessions), key=lambda item: item.used_at, reverse=True)
            room = max(0, self._max_sessions - len(self._sessions))
            for item in fresh[room:]:
                self._drop(item.key)
            now, wall = self._clock(), self._wall()
            for item in reversed(fresh[:room]):
                snapshot = item.snapshot
                self._sessions[item.key] = _Session(
                    history=copy.deepcopy(list(snapshot.history)),
                    memos=list(snapshot.memos),
                    touched=now - max(0.0, wall - item.used_at),
                    summary=snapshot.summary,
                    compacted=snapshot.compacted,
                    used_at=item.used_at,
                    epoch=item.epoch,
                    version=item.version,
                )
            return min(room, len(fresh))

    def sweep(self) -> int:
        """丢掉内存里已闲置过期的会话（各按各的机器人的闲置时长），每个发一个 ``Drop``，各留一块墓碑
        （``begin`` 凭它补说一次「已过期」）；顺手清掉超过一天的墓碑；回丢了几个会话。"""
        with self._lock:
            now = self._clock()
            doomed = [key for key, session in self._sessions.items() if self._stale(key, session, now)]
            for key in doomed:
                del self._sessions[key]
                self._drop(key)
                self._bury(key, now)
            while self._tombs and now - next(iter(self._tombs.values())) > TOMBSTONE_SECONDS:
                self._tombs.popitem(last=False)
            return len(doomed)

    def __len__(self) -> int:
        with self._lock:
            return len(self._sessions)
