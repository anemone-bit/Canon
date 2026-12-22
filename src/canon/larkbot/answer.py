"""一问的全过程。

两层：

- ``ask`` / ``render`` **不碰 Lark**：``ask`` 用机器人的 Viewer 跑一遍 ``chat.run``、把事件收成 ``Outcome``
  （给了 ``on_event`` 就每个事件告诉它一声，它回 ``False`` 就不再读）；``render`` 把 ``Outcome`` 变成卡片。
  命令行（``canon bots ask``）也走这两个，所以不连 Lark 就能看机器人会怎么答。
- ``run_ask`` / ``run_say`` 包上收发：先发一张卡（能用流式卡片就用卡片实体，不然 IM 占位卡，见 ``_open``）、
  答的过程中往卡上推进度与正文并每 ``RECHECK_EVERY`` 秒复查机器人（``_Watch``；使用者发了「停止」则在下一个事件上就停）、
  最后整张换成回答卡（换不上就另发）、
  会话的提交（会话快满了再排一个后台压缩，见 ``compact``）。**永不抛**——worker 线程不能因为一问死掉；在途计数（``rt.limiter``）在 ``finally`` 里归还，一次、只一次。
  群里的一问多两道闸（机器人还开着群聊、这个群还是「已开通」），调模型之前、答的过程中、交付之前都查（``_group_closed``）；
  ``note_pending`` 是群还没开通时 say 线程做的事（记名单、回一句）。

**不存原文（U6）**：问题、回答、模型报错的文字不进日志、不进异常文本、不进卡片的失败说明。这里的日志只有机器人名、
open_id、Lark 的 code、异常的类型名。
"""

from __future__ import annotations

import logging
import queue
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from canon.agent import chat, prompt, toolspec
from canon.agent.llm.base import LLMProvider, ProviderError, provider_for
from canon.core import usage
from canon.core.scopes import dir_for_path
from canon.identity.access import Viewer
from canon.larkbot import cards, live, sessions, store
from canon.larkbot.cards import NOTES, Source
from canon.larkbot.dispatch import Ask, Compact, FillNames, NotePending, Say
from canon.larkbot.sessions import Memo
from canon.notify.lark import LarkError

if TYPE_CHECKING:
    from canon.core.config import Settings
    from canon.larkbot.runtime import Runtime

log = logging.getLogger(__name__)

#: 整问（含所有模型请求与工具）的时限（秒）
DEADLINE_SECONDS = 90.0
#: 重放上文里工具结果的体积预算（估算 token；模型窗口没配时才用，见 ``RunOptions.replay_budget``）
REPLAY_BUDGET = 16_000
#: 答的过程中隔多少秒复查一次机器人（停用 / 删除、群关了、角色收窄了就中止这一问）；每次现读（测试会改）
RECHECK_EVERY = 5.0


@dataclass(slots=True)
class Outcome:
    """一问的结果。问题与回答的文字、检索命中都可能带原文，不进 ``repr``（U6）。"""

    text: str = field(default="", repr=False)
    sources: list[Source] = field(default_factory=list)
    unsourced: int = 0
    #: ``FallbackEvent.kind``：``provider`` / ``overflow`` / ``max_steps`` / ``deadline``；没降级是 ``None``
    fallback: str | None = None
    hits: list[dict[str, Any]] = field(default_factory=list, repr=False)
    stop: str = "error"
    steps: int = 0
    #: 用过的工具名（去重、按首次出现）
    tools: list[str] = field(default_factory=list)
    #: 每次工具调用一个 ``{"role": "tool", "tool", "args"}``（存进会话，下一问按它重取）
    pointers: list[dict[str, Any]] = field(default_factory=list, repr=False)
    #: 引用到的文档，与它们（及降级条目）所在的目录；给「报告缺陷」用。``dirs`` **不去重**：每篇不同的文档记一次它的目录，
    #: 所以一个目录出现几次 = 这次回答用了它下面几篇（「报告缺陷」挂目录的第一档数的就是这个，见 ``report.pick_directory``）
    docs: list[str] = field(default_factory=list)
    dirs: list[str] = field(default_factory=list)

    @property
    def answered(self) -> bool:
        """有话，且不是模型出错 / 撞窗收场：步数用尽、超时带着已写的话算答了（卡片上会标出来）；被中止的（``stop`` 是
        ``"aborted"``）、使用者发「停止」停掉的（``"stopped"``）写了多少都不算。"""
        return (
            bool(self.text) and self.fallback in (None, "max_steps", "deadline") and self.stop not in ("aborted", "stopped")
        )

    @property
    def status(self) -> str:
        return usage.OK if self.answered else usage.FAILED


def _add(items: list[str], value: str) -> None:
    if value and value not in items:
        items.append(value)


def ask(
    conn: sqlite3.Connection,
    settings: Settings,
    bot: store.Bot,
    viewer: Viewer,
    *,
    text: str,
    history: Sequence[dict[str, Any]],
    open_id: str,
    lark_name: str = "",
    group: bool = False,
    provider: LLMProvider | None = None,
    clock: Callable[[], float] = time.monotonic,
    on_event: Callable[[Any, str], bool] | None = None,
) -> Outcome:
    """用机器人的 ``viewer`` 问一遍，把事件收成 ``Outcome``。不碰 Lark。

    ``provider`` 没给就按 ``settings.llm`` 现造一个：**不重试**（``max_retries=0``）——每次请求的超时已经由
    ``chat.run`` 的截止时刻管着，SDK 再重试会把 90 秒的一问拖成近三倍。模型起不来（没配、接入方式不认、缺依赖）
    → ``Outcome(fallback="provider")``，不抛。

    步数上限是 ``settings.lark_bot_max_steps``：调用方传进来的是叠加了后台设置的（worker 每一问现取，``canon bots ask``
    也是），所以在系统设置里改了，从下一问起就按新值。

    ``on_event``：每个事件收进 ``Outcome`` 之后调 ``on_event(事件, 到此刻为止的全部正文)``（各段按到达的顺序接起来、
    没 strip；隔着工具调用的两段文字之间补成一个空行。只往后接，不改已有的字：每次拿到的都是前一次的延续）。
    它回 ``False`` = 喊停：不再把后面的增量读进来——``chat.run`` 在下一个检查点自己收场（已经开始的那个工具会跑完），
    照常留 ``agent_ask`` 审计（detail 里多一个 ``halted: true``；喊停恰好落在最后一个事件（``DoneEvent``）上时，
    审计行已经写完，没有 ``halted``）；``on_event`` 不再被调，``stop`` 记 ``"aborted"``，
    已经写出来的字照样进 ``text``。没给就与从前完全一样（命令行走这条）。
    """
    outcome = Outcome()
    parts: list[str] = []
    apart = False  # 已经有文字、之后又调过工具：下一段非空的文字之前要隔一个空行（模型不同轮的话别粘成一句）
    counted: set[str] = set()  # 已经记过目录的文档（按路径）：一篇只记一次，引用与降级条目共用
    events = None
    halted = False
    # 审计的附加键。chat.run 收场写审计时才读它（RunOptions 存的是引用），所以喊停之后还能往里补 halted
    extra: dict[str, Any] = {"lark_open_id": open_id, "lark_name": lark_name, "chat_type": "group" if group else "p2p"}

    def ticking() -> float:
        # 交给 chat.run 的钟：喊停之后一律「已经到点」，它就在下一个检查点（调模型之前、每个增量之后、每个工具之前）收场
        return float("inf") if halted else clock()

    options = chat.RunOptions(
        system=prompt.bot_system_prompt(bot.name, group=group, extra=bot.extra_prompt),
        surface=toolspec.BOT,
        gap_user=f"lark:{open_id}",
        max_steps=settings.lark_bot_max_steps,
        deadline=clock() + DEADLINE_SECONDS,
        fallback_on_limit=True,
        replay_budget=REPLAY_BUDGET,
        audit_extra=extra,
    )
    try:
        if provider is None and settings.llm is not None:
            provider = provider_for(settings.llm, max_retries=0)
        events = chat.run(
            conn,
            viewer,
            settings,
            history=[*history, {"role": "user", "content": text}],
            provider=provider,
            clock=ticking,
            options=options,
        )
        for event in events:
            if halted and isinstance(event, chat.FallbackEvent):
                continue  # 喊停之后的「到点」降级是收场的手法带出来的，不是真降级
            if isinstance(event, chat.TextEvent):
                if apart and event.delta:
                    parts.append(_blank_line_after("".join(parts)))
                    apart = False
                parts.append(event.delta)
            elif isinstance(event, chat.ToolEvent):
                if event.state == "start":
                    apart = apart or bool("".join(parts).strip())
                    _add(outcome.tools, event.name)
                    outcome.pointers.append({"role": "tool", "tool": event.name, "args": dict(event.args)})
            elif isinstance(event, chat.CitationEvent):
                prov = event.provenance if isinstance(event.provenance, dict) else {}
                outcome.sources.append(Source(event.basename, event.section, bool(prov.get("verified")), bool(prov.get("stale"))))
                _add(outcome.docs, event.basename)
                _add_dir(outcome.dirs, prov.get("path"), counted)
            elif isinstance(event, chat.UnsourcedEvent):
                outcome.unsourced += len(event.markers)
            elif isinstance(event, chat.FallbackEvent):
                outcome.fallback = event.kind
                outcome.hits = [dict(hit) for hit in event.results]
                for hit in outcome.hits:
                    prov = hit.get("provenance")
                    _add_dir(outcome.dirs, prov.get("path") if isinstance(prov, dict) else None, counted)
            elif isinstance(event, chat.DoneEvent):
                outcome.stop, outcome.steps = event.stop, event.steps
            if not halted and on_event is not None and not on_event(event, "".join(parts)):
                halted = True
                extra["halted"] = True  # 剩下的事件照读（chat.run 收场、写审计），只是不再告诉观察者
    except ProviderError:
        # 模型起不来（chat.run 在第一个事件之前就抛）；错误文本是模型那边的，不带出去
        outcome.fallback = outcome.fallback or "provider"
    finally:
        if events is not None:
            events.close()  # 读完了的再关一次无妨；半路出了异常时连带模型的流一起关掉
    if halted:
        outcome.stop = "aborted"  # 盖掉 DoneEvent 给的 deadline / end_turn
    outcome.text = "".join(parts).strip()
    return outcome


def _blank_line_after(text: str) -> str:
    """要补几个换行，``text`` 才以一个空行（``"\\n\\n"``）结尾：已经是就不补，已有一个换行就补一个。"""
    if text.endswith("\n\n"):
        return ""
    return "\n" if text.endswith("\n") else "\n\n"


def _add_dir(dirs: list[str], path: Any, counted: set[str]) -> None:
    """这篇文档（按路径）还没记过就把它所在的目录追加一次；同一目录下的不同文档各追加一次，不去重。"""
    if isinstance(path, str) and path and path not in counted:
        counted.add(path)
        dirs.append(dir_for_path(path))


def render(
    bot: store.Bot,
    outcome: Outcome,
    settings: Settings,
    *,
    top_notes: Sequence[str] = (),
    foot_notes: Sequence[str] = (),
    group: bool = False,
) -> dict[str, Any]:
    """``Outcome`` → 卡片。一个字没说、也没降级（模型正常结束却是空的）→ 一行字的橙色卡。"""
    if not outcome.text and not outcome.fallback:
        return cards.note_card(bot.name, NOTES["empty"], color="orange")
    return cards.answer_card(
        bot.name,
        body=outcome.text,
        sources=outcome.sources,
        unsourced=outcome.unsourced,
        no_basis=bool(outcome.tools) and not outcome.sources and not outcome.fallback,
        top_notes=top_notes,
        foot_notes=foot_notes,
        degraded=outcome.fallback,
        hits=outcome.hits,
        site=settings.public_url,
        link_sources=bot.link_sources,
        can_report=settings.writeback_enabled,  # 写回开着才出「报告缺陷」按钮；点了之后的处理在 report.py
        group=group,
    )


# ── 收发 ─────────────────────────────────────────────────────────────────


@dataclass(slots=True)
class _Run:
    """一问进行中的状态：出了岔子要换成说明时，需要知道先发出去的是哪张卡（``board``）、回答已经送出去没有。"""

    rt: Runtime
    conn: sqlite3.Connection
    job: Ask
    bot: store.Bot
    client: Any
    settings: Settings
    viewer: Viewer
    #: 先发出去的那张卡的卡面：流式卡（卡片实体）或 IM 占位卡。中途推送、收尾、换成说明都经它
    board: live.Board
    delivered: bool = False
    #: 这一问从 ``_serve`` 开始的时刻（``time.monotonic``）；记录里的耗时用它
    started: float = 0.0
    #: ``note_user`` 回的姓名（只进审计的 ``lark_name``）
    lark_name: str = ""
    #: 这一问的记录写过没有：一问只记一次（出口多，意外异常的收尾也会走到 ``_finish``）
    recorded: bool = False
    #: 作答用的 Viewer 是按这几个角色造的（``_recheck`` 每次读出来记下）；交付前拿它对照机器人当下的角色
    roles: tuple[str, ...] = ()

    @property
    def group(self) -> bool:
        return self.job.chat_type == "group"

    @property
    def placeholder(self) -> str:
        """先发出去的那张卡的 message_id（流式卡与 IM 占位卡一样）。"""
        return self.board.message_id


def _send(client: Any, bot: store.Bot, job: Ask, card: dict[str, Any], purpose: str) -> str:
    """发一条新的卡片消息：私聊发到会话，群里回复在提问那条下面。回它的 message_id。

    ``card`` 也可以是 ``{"type": "card", "data": {"card_id": …}}``（发一个卡片实体）。"""
    uuid = cards.reply_uuid(bot.app_id, job.message_id, purpose)
    if job.chat_type == "group":
        return client.reply(job.message_id, "interactive", card, uuid=uuid)
    return client.send(job.chat_id, "chat_id", "interactive", card, uuid=uuid)


def _open(rt: Runtime, client: Any, bot: store.Bot, job: Ask, settings: Settings) -> live.Board | None:
    """发出这一问的第一张卡，回它的卡面；两条路都发不出去回 ``None``（答了也送不到）。

    能用流式卡片就先试：建卡片实体、用 card_id 发出去。「能用」= 这一问的设置开着总闸（``settings.lark_bot_stream``，
    叠加了后台设置的：在系统设置里关了，从下一问起就不试，也不记说明）且这个机器人最近没失败过（``rt.stream_usable``）。
    不能用、或这一步被拒 → IM 占位卡（分段刷新）；被拒过而占位卡发成了，才记「这个机器人的流式卡片用不了」——
    两条都不通是 Lark 连不上，不怪流式卡片。
    """
    refused: LarkError | None = None
    if settings.lark_bot_stream and rt.stream_usable(bot.id):
        try:
            card_id = client.create_card(cards.live_card(bot.name, NOTES["searching"]))
            message_id = _send(client, bot, job, {"type": "card", "data": {"card_id": card_id}}, "phs")
        except LarkError as exc:
            refused = exc
        else:
            rt.stream_ok(bot.id)
            return live.StreamBoard(client, card_id, message_id, bot.name, site=settings.public_url)
    try:
        message_id = _send(client, bot, job, cards.placeholder_card(bot.name), "ph")
    except LarkError as exc:
        log.warning("机器人「%s」给 %s 发占位卡失败（Lark code=%s），这一问作罢", bot.name, job.open_id, exc.code)
        return None
    if refused is not None:
        rt.stream_failed(bot.id, refused.code)
        log.info("机器人「%s」的流式卡片用不了（Lark code=%s），这一问改为分段刷新", bot.name, refused.code)
    return live.SegmentBoard(client, message_id, bot.name, site=settings.public_url)


def _note(title: str, reason: str) -> dict[str, Any]:
    """「这一问到此为止」的一行字卡：``aborted``（停用 / 删除 / 群关了）、``stopped``（使用者发了「停止」）灰色，
    ``changed``（角色收窄）橙色。"""
    return cards.note_card(title, NOTES[reason], color="orange" if reason == "changed" else "grey")


def _end(run: _Run, card: dict[str, Any]) -> None:
    """把卡换成一句说明就结束：经卡面收尾（流式卡顺带关掉流式）。换不上也不管——``finish`` 不抛、只记 code。"""
    run.board.finish(card)


# ── 记录：使用者、每天用量、使用日志 ───────────────────────────────────────

#: 正在取姓名的 ``(机器人 id, open_id)``。几个 worker 同时遇到同一个新用户（连着问两句），都会看到「该取姓名了」；
#: 进程内只让一条去取，别的用当下存着的（进程内的事，不进库）
_NAME_FETCHING: set[tuple[int, str]] = set()
_NAME_LOCK = threading.Lock()


def note_user(conn: sqlite3.Connection, client: Any, bot: store.Bot, job: Ask) -> str:
    """记下这个人用了机器人；该取姓名就取一次，回当下存着的姓名（可能是 ``""``）。**永不抛**。

    取姓名失败（``LarkError``：没权限、不在可见范围、没有名字）存 ``""``：``name_at`` 照样更新，``NAME_RETRY_HOURS`` 小时内不再取
    （取到的姓名 ``NAME_REFRESH_DAYS`` 天刷新一次）。
    日志里只有机器人名、open_id、Lark 的 code 或异常的类型名，没有姓名。
    """
    try:
        if store.touch_user(conn, bot.id, job.open_id, union_id=job.union_id):
            _fetch_name(conn, client, bot, job)
    except Exception as exc:  # noqa: BLE001 —— 记使用者的毛病不许拖垮这一问
        log.warning("机器人「%s」记 %s 的使用者出错：%s", bot.name, job.open_id, type(exc).__name__)
    try:
        return store.user_name(conn, bot.id, job.open_id)
    except Exception:  # noqa: BLE001
        return ""


def _claim_name(key: tuple[int, str]) -> bool:
    """占一个「正在取姓名」的槽；别的线程正占着就回 ``False``。占到的要 ``_release_name``。"""
    with _NAME_LOCK:
        if key in _NAME_FETCHING:
            return False
        _NAME_FETCHING.add(key)
        return True


def _release_name(key: tuple[int, str]) -> None:
    with _NAME_LOCK:
        _NAME_FETCHING.discard(key)


def _fetch_name(conn: sqlite3.Connection, client: Any, bot: store.Bot, job: Ask) -> None:
    key = (bot.id, job.open_id)
    if not _claim_name(key):  # 别的 worker 正在取：这一条用当下存着的
        return
    try:
        # 占到位之后再看一眼：占位之前，别的 worker 可能刚好取完、存好了
        if not store.touch_user(conn, bot.id, job.open_id, union_id=job.union_id):
            return
        try:
            name = client.user_name(job.open_id)
        except LarkError as exc:
            log.info("机器人「%s」没取到 %s 的姓名（Lark code=%s）", bot.name, job.open_id, exc.code)
            name = ""
        store.set_user_name(conn, bot.id, job.open_id, name)
    finally:
        _release_name(key)


def fill_names(rt: Runtime, job: FillNames) -> int:
    """补取一个机器人名下还空着的名字（say 线程里做，允许请求 Lark）：先是使用者的姓名，再是群名；回取到了几个**姓名**（群名不计）。**永不抛**。

    使用者：挑这个机器人 ``name = ''`` 且到了该取的时候（``store.names_to_fill``：从没取过，或上次失败在 ``NAME_RETRY_HOURS`` 小时前）的，
    从没取过的在前、其余按上次尝试的先后，最多 ``NAME_FILL_BATCH`` 个，逐个取：取不到存 ``""``（``name_at`` 照样更新，不算「取到」）。
    正被某个 worker 取着的跳过（同 ``note_user``）。
    群：``bot_chat`` 里群名还空着的（已开通的、待开通的都算；``store.chats_to_name``），最近被 @ 的在前，最多 ``NAME_FILL_BATCH`` 个；
    取到了补上，取不到什么都不存（没有「上次尝试」的记号，下一轮每小时再试）。需要应用开了 ``im:chat:readonly``。
    两步各自兜底：使用者那一步出错，群名照样补；反过来也一样。机器人不在、停用、没有客户端 → 0。
    日志里只有机器人名、open_id、Lark 的 code、异常的类型名，没有姓名与群名。
    """
    done = 0
    conn: sqlite3.Connection | None = None
    try:
        bot = rt.bot(job.bot_id)
        client = rt.client(job.bot_id)
        if bot is None or not bot.enabled or client is None:
            return 0
        conn = rt.open()
        try:
            done = _fill_user_names(conn, bot, client)
        except Exception as exc:  # noqa: BLE001 —— 补取的毛病不许带倒 say 线程；只记类型名
            log.warning("机器人 %s 补取姓名出错：%s", job.bot_id, type(exc).__name__)
        try:
            _fill_chat_names(conn, bot, client)
        except Exception as exc:  # noqa: BLE001
            log.warning("机器人 %s 补取群名出错：%s", job.bot_id, type(exc).__name__)
    except Exception as exc:  # noqa: BLE001 —— 连库都打不开之类
        log.warning("机器人 %s 补取姓名出错：%s", job.bot_id, type(exc).__name__)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
    return done


def _fill_user_names(conn: sqlite3.Connection, bot: store.Bot, client: Any) -> int:
    """``fill_names`` 的使用者那一步：回取到了几个。非 ``LarkError`` 的错往外抛（由 ``fill_names`` 记类型名）；已取到的不丢。"""
    done = 0
    for open_id in store.names_to_fill(conn, bot.id):
        key = (bot.id, open_id)
        if not _claim_name(key):
            continue
        try:
            try:
                name = client.user_name(open_id)
            except LarkError as exc:
                log.info("机器人「%s」补取 %s 的姓名没取到（Lark code=%s）", bot.name, open_id, exc.code)
                name = ""
            store.set_user_name(conn, bot.id, open_id, name)
            done += 1 if name else 0
        finally:
            _release_name(key)
    return done


def _fill_chat_names(conn: sqlite3.Connection, bot: store.Bot, client: Any) -> None:
    """``fill_names`` 的群名那一步：``note_pending`` 与它同在 say 线程里跑，不会撞车，所以不用占槽。取不到的留空、只记 Lark 的 code。"""
    for chat_id in store.chats_to_name(conn, bot.id):
        try:
            name = client.chat_name(chat_id)
        except LarkError as exc:
            log.info("机器人「%s」补取群名没取到（Lark code=%s）", bot.name, exc.code)
            continue
        store.set_chat_name(conn, bot.id, chat_id, name)


def record(
    conn: sqlite3.Connection, bot: store.Bot, job: Ask, status: str, seconds: float, outcome: Outcome | None = None
) -> None:
    """一问的记录：这个人今天的用量加一次（``bot_usage_daily``），再打一行使用日志、记进全站使用统计。**永不抛**。

    只有次数与耗时，没有问题与回答的文字。机器人刚被删、外键写不进用量表：吞掉（使用日志与统计照记）。
    ``outcome`` 为 ``None`` = 没走到模型（没配模型、没有可见范围、占位卡发不出去……）：步数 0、结束写 ``refused`` / ``error``。
    """
    try:
        store.bump_usage(conn, bot.id, job.open_id, store.ASK, status, ms=int(seconds * 1000))
    except sqlite3.IntegrityError:
        pass
    except Exception as exc:  # noqa: BLE001
        log.warning("机器人「%s」记 %s 的用量出错：%s", bot.name, job.open_id, type(exc).__name__)
    try:
        if outcome is not None:
            steps, stop, tools = outcome.steps, outcome.stop, ",".join(outcome.tools)
        else:
            steps, stop, tools = 0, "refused" if status == usage.REFUSED else "error", ""
        usage.record(
            user=bot.signature,
            ip="",
            channel="Lark",
            what=store.ASK,
            status=status,
            seconds=seconds,
            detail={"步数": steps, "结束": stop, "工具": tools, "lark": job.open_id},
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("机器人「%s」打使用日志出错：%s", bot.name, type(exc).__name__)


def _finish(run: _Run, status: str, outcome: Outcome | None = None) -> None:
    """这一问的记录，只记一次：先到先记，之后再来的（比如记完才出的意外异常）不重复。"""
    if run.recorded:
        return
    run.recorded = True
    record(run.conn, run.bot, run.job, status, time.monotonic() - run.started, outcome)


def run_ask(rt: Runtime, job: Ask) -> None:
    """worker 取到一问之后的全部：**永不抛**；``finally`` 里一定还掉这个人的在途计数、关掉自己开的连接。"""
    conn: sqlite3.Connection | None = None
    try:
        conn = rt.open()
        _serve(rt, conn, job)
    except Exception as exc:  # noqa: BLE001 —— 一问的毛病不许带倒 worker；只记类型名
        log.warning("机器人 %s 的一问出错（%s）：%s", job.bot_id, job.open_id, type(exc).__name__)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            rt.limiter.leave(job.bot_id, job.open_id)
        except Exception as exc:  # noqa: BLE001
            log.error("机器人 %s 归还在途失败（%s）：%s", job.bot_id, job.open_id, type(exc).__name__)


def _serve(rt: Runtime, conn: sqlite3.Connection, job: Ask) -> None:
    # 1. 机器人还在、还启用、有客户端；不然什么都不发
    bot = store.get_bot(conn, job.bot_id)
    if bot is None or not bot.enabled:
        return
    client = rt.client(bot.id)
    if client is None:
        return
    # 从这里起每条出口都记一笔（用量、使用日志）：没走到模型的是「被拒」或「出错」，意外异常记「出错」再往上抛
    started = time.monotonic()
    try:
        # 1a. 还在排队时就被使用者「停止」了：不发卡、不调模型，记一笔「成功」（结束 ``stopped``；是他自己停的，不算出错）
        if rt.limiter.stopped(bot.id, job.open_id):
            record(conn, bot, job, usage.OK, time.monotonic() - started, Outcome(stop="stopped"))
            return
        # 1b. 群里的一问：排队的这一阵子群被关了（机器人不再开着群聊，或这个群被移除了）就安静作罢——不发占位卡
        #     （发了也没人来收尾，群里会留一张永远停在「正在查知识库…」的卡），也不回提示。同调模型之前那处复查（``_recheck``）
        if _group_closed(conn, bot, job):
            record(conn, bot, job, usage.FAILED, time.monotonic() - started)
            return
        # 2. 模型（按后台设置叠加之后的配置判，不看环境变量）与可见范围
        settings = rt.live(conn)
        reply_to = job.message_id if job.chat_type == "group" else ""
        if rt.provider is None and settings.llm is None:
            rt.say(bot.id, "no_llm", chat_id=job.chat_id, reply_to=reply_to)
            record(conn, bot, job, usage.REFUSED, time.monotonic() - started)
            return
        viewer = store.viewer_for(conn, bot)
        if viewer is None:
            rt.say(bot.id, "no_scope", chat_id=job.chat_id, reply_to=reply_to)
            record(conn, bot, job, usage.REFUSED, time.monotonic() - started)
            return
        # 3. 第一张卡：流式卡片（卡片实体）或 IM 占位卡。都发不出去，答了也送不到：不调模型
        board = _open(rt, client, bot, job, settings)
        if board is None:
            record(conn, bot, job, usage.FAILED, time.monotonic() - started)
            return
    except Exception:
        record(conn, bot, job, usage.FAILED, time.monotonic() - started)
        raise
    run = _Run(rt, conn, job, bot, client, settings, viewer, board, started=started)
    run.lark_name = note_user(conn, client, bot, job)  # 卡发出去之后才记使用者：发不出去的那一问不算「用过」
    try:
        _answer(run)
    except Exception as exc:  # noqa: BLE001 —— 10. 第 4–9 步里的任何别的异常（推送器已经由 _answer 的 finally 停了）
        log.warning("机器人「%s」答 %s 的一问出错：%s", bot.name, job.open_id, type(exc).__name__)
        if not run.delivered:  # 回答已经送出去了就别再盖掉它
            _end(run, cards.note_card(bot.name, NOTES["failed"], color="red"))
        _finish(run, usage.FAILED)  # 已经记过的（回答送出去之后才出的异常）不重复记


def _group_closed(conn: sqlite3.Connection, bot: store.Bot, job: Ask) -> bool:
    """群里的一问，这一刻两道闸有一道关了：机器人不再开着群聊，或这个群不再是「已开通」。私聊没有这两道闸，回 ``False``。

    三处用它（读的都是库，不是分流那份内存快照）：调模型之前（``_recheck``）——关了的群不该再花一次模型；
    答的过程中与交付之前（``_gone``）——答的这一阵子关了，回答就不往群里发。"""
    if job.chat_type != "group":
        return False
    return not bot.group_enabled or store.chat_status(conn, bot.id, job.chat_id) != "allowed"


def _recheck(run: _Run) -> bool:
    """每次 ``begin`` 之后、调模型之前：重读机器人与它的可见范围。回 ``False`` = 这一问到此为止（卡已经换成说明）。

    - 机器人不在了 / 停用了，或（群里的一问）群聊关了 / 这个群不再开通 → 不调模型、不发回答，卡换成「这次回答已中止」；
    - 一个活的角色都没有了 → 卡换成失败卡；
    - 否则换上刚读到的机器人与 Viewer。第 2 步造的 Viewer 在发占位卡（一次网络请求）之前，``begin`` 登记的代际在它之后：
      这中间（或第一次作答期间）改了角色，``clear_bot`` 已经过去，提交时代际对得上，旧范围下的回答就会写回会话。
      所以提问用的 Viewer 一律是**登记之后**读出来的，之后再变就由代际挡住。
    """
    fresh = store.get_bot(run.conn, run.bot.id)
    if fresh is None or not fresh.enabled or _group_closed(run.conn, fresh, run.job):
        _end(run, _note(run.bot.name, "aborted"))
        _finish(run, usage.FAILED)  # 答到一半机器人被停用 / 删除，或群被关了
        return False
    viewer = store.viewer_for(run.conn, fresh)
    if viewer is None:
        _end(run, cards.note_card(fresh.name, NOTES["failed"], color="red"))
        _finish(run, usage.REFUSED)  # 没有可见范围
        return False
    run.bot, run.viewer, run.roles = fresh, viewer, store.live_roles(run.conn, fresh)
    return True


def _gone(run: _Run) -> tuple[str | None, store.Bot | None]:
    """重读机器人，看这一问还该不该答下去：回 ``(原因, 刚读到的机器人)``，原因是 ``None`` 就接着答。

    - 使用者发了「停止」（内存里的记号，最先看；不读库）→ ``"stopped"``；
    - 机器人不在了 / 停用了，或（群里的一问）群聊关了 / 这个群不再开通 → ``"aborted"``；
    - 作答用的角色里有现在不在的（角色被收窄了；只变宽、只换了顺序不算）→ ``"changed"``——旧范围的回答不能送出去。
    """
    if run.rt.limiter.stopped(run.bot.id, run.job.open_id):
        return "stopped", run.bot
    current = store.get_bot(run.conn, run.bot.id)
    if current is None or not current.enabled or _group_closed(run.conn, current, run.job):
        return "aborted", current
    if not set(run.roles) <= set(store.live_roles(run.conn, current)):
        return "changed", current
    return None, current


class _Watch:
    """答的过程中看着每个事件（``ask`` 的 ``on_event``，在 worker 线程里调）：进度与正文交给推送器（不阻塞），
    每 ``RECHECK_EVERY`` 秒复查一次机器人（``_gone``），有原因就把卡换成说明、叫 ``ask`` 别再读（``aborted`` 记下原因）。
    使用者的「停止」是内存里的记号，看一眼很便宜：每个事件都先看它。"""

    def __init__(self, run: _Run) -> None:
        self.run = run
        self.progress = live.Progress()
        self.pusher = live.Pusher(run.board)
        self.checked = time.monotonic()
        #: 中止的原因（``"stopped"`` / ``"aborted"`` / ``"changed"``）；``None`` = 没中止
        self.aborted: str | None = None

    def __call__(self, event: Any, text: str) -> bool:
        if self.aborted is not None:
            return False
        if self.run.rt.limiter.stopped(self.run.bot.id, self.run.job.open_id):
            self.abort("stopped")
            return False
        self.progress.feed(event)
        self.pusher.offer(self.progress.line(), text)
        now = time.monotonic()
        if now - self.checked >= RECHECK_EVERY:
            self.checked = now
            reason, _ = _gone(self.run)
            if reason is not None:
                self.abort(reason)
                return False
        return True

    def abort(self, reason: str) -> None:
        self.aborted = reason
        self.close()
        _end(self.run, _note(self.run.bot.name, reason))

    def restart(self) -> None:
        """撞窗重答：停掉旧的推送器（它待推的是第一次作答的字）、计数从头来、卡上清掉正文，换一个新的推送器。"""
        self.close()
        self.progress.restart()
        self.run.board.restart(self.progress.line())
        self.pusher = live.Pusher(self.run.board)

    def close(self) -> None:
        """停推送（幂等）。返回时可能还有一次推送在路上：卡面的锁与 ``closed`` 保证它不会落在收尾之后。"""
        self.pusher.stop()


def _answer(run: _Run) -> None:
    rt, conn, job, settings = run.rt, run.conn, run.job, run.settings
    # 4. 会话与提问
    key = sessions.key(run.bot.id, job.open_id, job.chat_id if run.group else "")
    budget = sessions.text_budget(settings)
    history, info = rt.sessions.begin(key, budget=budget)
    if not _recheck(run):
        return
    watch = _Watch(run)

    def once(past: Sequence[dict[str, Any]]) -> Outcome:
        return ask(
            conn,
            settings,
            run.bot,
            run.viewer,
            text=job.text,
            history=past,
            open_id=job.open_id,
            lark_name=run.lark_name,
            group=run.group,
            provider=rt.provider,
            on_event=watch,
        )

    try:
        outcome = once(history)
        top: list[str] = [cards.expired_note(run.bot.idle_minutes)] if info["expired"] else []
        dropped = info["dropped"]
        compacted = info["compacted"]  # 上次说过之后会话压过（begin 只说这一次）
        # 5. 撞窗重答：只在带了上文时，只这一次。``restart`` = 清会话 + 重新登记这一问（用此刻的代际），再重读机器人与范围——
        #    不然第一次作答期间机器人被改了（停用、换角色），重答还按旧角色答、答出来的又会被写回会话。
        #    不能自己拼 reset + begin：第一次作答期间使用者说了「新会话」的话，登记已作废，begin 会把它盖成新的；restart 把作废带过来
        if watch.aborted is None and outcome.fallback == "overflow" and history:
            rt.sessions.restart(key)
            if not _recheck(run):
                return
            watch.restart()  # 卡上清掉第一次写的字，进度行换成「正在按新会话重答…」
            outcome = once([])
            dropped = 0  # 会话整个清了，之后不再有「较早的几轮已不再带入」
            compacted = False  # 摘要也跟着清了，不能再说「已压缩成摘要」
            if outcome.fallback != "overflow":  # 重答又撞窗的话，卡上写的是「模型处理不了」，不能同时说「已按新会话回答」
                top.append(NOTES["overflow_retried"])
    finally:
        watch.close()  # 先停推送，后面才动卡
    if watch.aborted is not None:  # 答的过程中看到「停」或复查到了：卡已经由 watch 换成说明
        _halt(run, watch.aborted, outcome)
        return
    # 6 / 6b. 答完之后的最后一道闸：使用者发了「停止」→ 「已停止回答」；机器人被停用 / 删除了，或（群里）群聊关了、
    #     这个群被移除了 → 「这次回答已中止」；角色被收窄了 → 「机器人的配置变了」。都不发回答、不进会话（停止的记「成功」，
    #     别的记「出错」）。窗口最多一整问（90 秒）；``clear_bot`` 已经挡住了「写回会话」，这里挡「送出去」
    reason, current = _gone(run)
    if reason is not None or current is None:
        reason = reason or "aborted"
        _end(run, _note(run.bot.name, reason))
        _halt(run, reason, outcome)
        return
    # 7. 提示与卡片（用刚读到的机器人：名字、是否带链接可能在这期间改了）
    foot = [*([NOTES["compacted"]] if compacted else []), *([NOTES["trimmed"]] if dropped else [])]
    card = render(current, outcome, settings, top_notes=top, foot_notes=foot, group=run.group)
    # 8. 交付：经卡面整张换上去；换不上就另发一条。另发也不行就认了，不重试
    message_id = _deliver(run, card)
    if message_id is None:
        _finish(run, usage.FAILED, outcome)
        return
    run.delivered = True
    # 记录：撞窗重答只在这里记一次（用重答的结果）；先记再进会话，会话的毛病不会让这一问漏记
    _finish(run, outcome.status, outcome)
    # 9. 答成了才进会话（降级与空回答的不进）。进了之后看一眼该不该压：该压就排一个后台压缩（不占在途、不出声），
    #    队列满了就算了——下一问答完再看
    if outcome.answered:
        rt.sessions.commit(
            key,
            question=job.text,
            answer=outcome.text,
            pointers=outcome.pointers,
            memo=Memo(job.text, tuple(outcome.docs), tuple(outcome.dirs), message_id),
        )
        if rt.sessions.due(key, budget=budget):
            try:
                rt.asks.put_nowait(Compact(run.bot.id, job.open_id, scope=job.chat_id if run.group else ""))
            except queue.Full:
                pass


def _halt(run: _Run, reason: str, outcome: Outcome) -> None:
    """这一问没交付就到此为止（卡已经换成说明）的记录：使用者自己停的（``stopped``）记「成功」、结束 ``stopped``；
    别的原因（停用 / 群关了 / 角色收窄）记「出错」。"""
    if reason == "stopped":
        outcome.stop = "stopped"
        _finish(run, usage.OK, outcome)
    else:
        _finish(run, usage.FAILED, outcome)


def _deliver(run: _Run, card: dict[str, Any]) -> str | None:
    """回答卡所在消息的 message_id：卡面换上去了就是那张卡的，换不上就另发一条、回新消息的；都不行回 ``None``。"""
    if run.board.finish(card):
        return run.board.message_id
    log.info("机器人「%s」的回答卡没能原地换上，改为另发", run.bot.name)  # 卡面那边已经记了每一步的 code
    try:
        return _send(run.client, run.bot, run.job, card, "ans")
    except LarkError as exc:
        log.warning("机器人「%s」给 %s 的回答送不出去（Lark code=%s）", run.bot.name, run.job.open_id, exc.code)
        return None


def run_say(rt: Runtime, job: Say) -> None:
    """回一句文字（被动提示、指令的回复）。**永不抛**。

    ``chat_id`` 非空发到会话（``reply_to`` 非空就用回复挂在那条消息下），否则按 ``open_id`` 发。``uuid`` 里带当前的分钟数：
    同一分钟同一句重发，Lark 只认第一次；过了这一分钟才是新的一句。读的是运行时内存里的快照，不碰库。
    """
    bot = None
    try:
        bot = rt.bot(job.bot_id)
        client = rt.client(job.bot_id)
        if bot is None or not bot.enabled or client is None:
            return
        text = cards.usage_text(bot) if job.hint == "usage" else cards.HINTS.get(job.hint)  # 帮助随机器人的设置变，现拼
        if text is None:
            return
        content = {"text": text}
        target = job.reply_to or job.chat_id or job.open_id
        uuid = cards.reply_uuid(bot.app_id, target, f"say:{job.hint}:{int(time.time() // 60)}")
        if job.chat_id:
            if job.reply_to:
                client.reply(job.reply_to, "text", content, uuid=uuid)
            else:
                client.send(job.chat_id, "chat_id", "text", content, uuid=uuid)
        elif job.open_id:
            client.send(job.open_id, "open_id", "text", content, uuid=uuid)
    except LarkError as exc:
        log.warning("机器人「%s」回一句（%s）没发出去（Lark code=%s）", bot.name if bot else job.bot_id, job.hint, exc.code)
    except Exception as exc:  # noqa: BLE001
        log.warning("机器人 %s 回一句（%s）出错：%s", job.bot_id, job.hint, type(exc).__name__)


def note_pending(rt: Runtime, job: NotePending) -> None:
    """群里有人 @ 了机器人、这个群还没开通（say 线程里，允许请求 Lark）：记一行 ``pending``，再在那条消息下回一句「还没开通」。**永不抛**。

    这个群第一次见（名单里没有这一行）才取群名，取不到就空着；``asked_by`` 是这个人在这个机器人这儿存着的姓名，没有就是 open_id。
    记完发现这个群已经被开通了（排队的这一阵子管理员开通了）就不说「还没开通」。日志里只有机器人名、Lark 的 code、异常的类型名。
    """
    conn: sqlite3.Connection | None = None
    bot = None
    try:
        bot = rt.bot(job.bot_id)
        client = rt.client(job.bot_id)
        if bot is None or not bot.enabled or client is None:
            return
        conn = rt.open()
        name = ""
        if store.chat_status(conn, bot.id, job.chat_id) is None:
            try:
                name = client.chat_name(job.chat_id)
            except LarkError as exc:
                log.info("机器人「%s」没取到群名（Lark code=%s）", bot.name, exc.code)
        asked_by = store.user_name(conn, bot.id, job.open_id) or job.open_id
        status = store.note_pending_chat(conn, bot.id, job.chat_id, asked_by=asked_by, name=name)
        if status != "allowed":
            uuid = cards.reply_uuid(bot.app_id, job.reply_to, f"say:chat_pending:{int(time.time() // 60)}")
            client.reply(job.reply_to, "text", {"text": cards.HINTS["chat_pending"]}, uuid=uuid)
    except LarkError as exc:
        log.warning("机器人「%s」回「群还没开通」没发出去（Lark code=%s）", bot.name if bot else job.bot_id, exc.code)
    except Exception as exc:  # noqa: BLE001 —— 记名单的毛病不许带倒 say 线程；只记类型名
        log.warning("机器人 %s 记待开通的群出错：%s", job.bot_id, type(exc).__name__)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
