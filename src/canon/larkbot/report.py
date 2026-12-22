"""报告缺陷：发表单、收表单。

- ``open_form``（「回一句 / 发表单」那条线程里跑，**永不抛**）：按提问人的会话找到那次回答的备忘（文档、所在目录、问题），
  造一张表单**私信**给他（私聊里就是当前会话，群里是私信），登记进 ``rt.forms``。
- ``submit``（连接线程里跑，**永不抛**；回的是卡片回调的应答）：表单值是客户端送回来的，**全部重验**，一条都不信——
  表单还在不在、机器人还在不在、写回开着没有、机器人当下的可见范围、每人每天 10 条、``target`` 是不是登记过的文档、``type`` 合不合法。
  通过了才以机器人的署名提一条贡献（``contributions.submit``，它自己还会再验一遍：文档现在还看不看得见、说明空不空、
  超不超 4000 字、机器人当天满没满 50 条）。拒绝一律是一句 toast，表单留着；成功才把表单销掉（一张表单只能交一次）。
- 目录兜底（``pick_directory``，三档）：「不针对某一篇」的报告也要挂在某个机器人看得见的目录上。

**不存原文（U6）**：问题只在内存的会话备忘里，只用来预填表单（人能改）；库里存的说明是报告人自己写的，
那本来就是这条贡献的内容。日志里只有机器人 id、open_id、Lark 的 code、异常的类型名。
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from canon.core import usage
from canon.core.scopes import ROOT
from canon.identity.access import Viewer
from canon.larkbot import cards, sessions, store
from canon.larkbot.cards import HINTS, NONE_TARGET, REPORT_TYPES
from canon.notify.lark import LarkError
from canon.query.docs import get_doc, visible_dirs
from canon.writeback import contributions

if TYPE_CHECKING:
    from canon.larkbot.dispatch import OpenForm
    from canon.larkbot.runtime import Runtime

log = logging.getLogger(__name__)

#: 每人每机器人每天最多报告几条
DAILY_PER_USER = 10
#: 机器人当天的贡献名额（``contributions.DAILY_LIMIT``）满了时回的那一句
BOT_FULL = "这个机器人今天收的报告满了，明天再来"
#: 表单发出去多久之内有效（秒）
FORM_TTL = 1800.0
#: 全进程最多登记几张表单，超了丢最早的
FORMS_MAX = 2000

#: 针对某一篇时 ``type`` 只许是这几个（「缺了什么」不在里面：它由「不针对某一篇」决定）
_TYPES = tuple(key for key, _ in REPORT_TYPES)


@dataclass(frozen=True, slots=True)
class Form:
    """一张发出去的表单：谁的、哪个机器人的，以及它当时登记的文档与目录（提交时 ``target`` 只能从 ``docs`` 里选）。"""

    bot_id: int
    open_id: str
    docs: tuple[str, ...]
    dirs: tuple[str, ...]


class Forms:
    """内存里的表单登记：表单卡的 ``message_id`` → ``Form``。线程安全（发的在 say 线程，收的在连接线程）。"""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        #: ``message_id → (登记时刻, Form)``，按登记先后排：最早的在最前
        self._forms: OrderedDict[str, tuple[float, Form]] = OrderedDict()

    def put(self, form_message_id: str, form: Form) -> None:
        """登记；超过 ``FORMS_MAX`` 丢最早的。同一个 ``message_id`` 再登记 = 换成新的、重新计时。"""
        with self._lock:
            self._forms.pop(form_message_id, None)
            self._forms[form_message_id] = (self._clock(), form)
            while len(self._forms) > FORMS_MAX:
                self._forms.popitem(last=False)

    def get(self, bot_id: int, open_id: str, form_message_id: str) -> Form | None:
        """过期的、不是这个人这个机器人的 → ``None``（过期的顺手清掉；别人的不动）。"""
        with self._lock:
            entry = self._forms.get(form_message_id)
            if entry is None:
                return None
            at, form = entry
            if self._clock() - at > FORM_TTL:
                del self._forms[form_message_id]
                return None
            return form if (form.bot_id, form.open_id) == (bot_id, open_id) else None

    def drop(self, form_message_id: str) -> None:
        with self._lock:
            self._forms.pop(form_message_id, None)

    def __len__(self) -> int:
        with self._lock:
            return len(self._forms)


# ── 目录兜底 ─────────────────────────────────────────────────────────────


def _usable(conn: sqlite3.Connection, viewer: Viewer, directory: str) -> str | None:
    """这个目录能不能挂缺陷：``contributions`` 提交时用的同一道判断（看得见、不是路径闸门永远拦着的），能就回规整后的写法。"""
    try:
        return contributions._directory(conn, viewer, directory)  # 与提交时的判断同一个函数，不再抄一份
    except contributions.ContributionError:
        return None


def pick_directory(conn: sqlite3.Connection, viewer: Viewer, dirs: Sequence[str]) -> str | None:
    """「不针对某一篇」的报告挂在哪个目录（三档，取第一个机器人**当下**看得见、``contributions`` 也不会拒的）：

    ① ``dirs``（这次回答引用的文档所在的目录）里出现最多的，并列取先出现的；② 根目录；
    ③ 机器人看得见的目录里层级最浅的（同层按名字排）。都没有 → ``None``。
    """
    counts = Counter(dirs)  # 按首次出现排；``sorted`` 是稳定的，并列的保持这个先后
    for directory in sorted(counts, key=lambda d: -counts[d]):
        if (got := _usable(conn, viewer, directory)) is not None:
            return got
    if (got := _usable(conn, viewer, ROOT)) is not None:
        return got
    for directory in sorted(visible_dirs(conn, viewer) or (), key=lambda d: (d.count("/"), d)):
        if (got := _usable(conn, viewer, directory)) is not None:
            return got
    return None


# ── 发表单 ───────────────────────────────────────────────────────────────


def open_form(rt: Runtime, job: OpenForm) -> None:
    """发一张报告表单。**永不抛**：机器人没了 / 停用了什么都不发；发不出去且是群，在那张回答卡下面回一句（受节流）。"""
    conn: sqlite3.Connection | None = None
    try:
        conn = rt.open()
        _open(rt, conn, job)
    except Exception as exc:  # noqa: BLE001 —— 发表单的毛病不许带倒 say 线程；只记类型名
        log.warning("机器人 %s 给 %s 发报告表单出错：%s", job.bot_id, job.open_id, type(exc).__name__)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def _say(rt: Runtime, job: OpenForm, hint: str) -> None:
    """表单没发成，说一句：群里挂在那张回答卡下面，私聊发到会话（菜单事件没有会话：按 open_id）。"""
    if job.chat_type == "group":
        rt.say(job.bot_id, hint, chat_id=job.chat_id, reply_to=job.card_message_id, person=job.open_id)
    elif job.chat_id:
        rt.say(job.bot_id, hint, chat_id=job.chat_id)
    else:
        rt.say(job.bot_id, hint, open_id=job.open_id)


def _open(rt: Runtime, conn: sqlite3.Connection, job: OpenForm) -> None:
    bot = store.get_bot(conn, job.bot_id)
    client = rt.client(job.bot_id)
    if bot is None or not bot.enabled or client is None:
        return
    if not rt.live(conn).writeback_enabled:  # 入口那一刻开着、排队期间被关了
        _say(rt, job, "no_report")
        return
    viewer = store.viewer_for(conn, bot)
    if viewer is None:
        _say(rt, job, "no_scope")
        return
    # 备忘：私聊按（机器人, 人），群里按（机器人, 群, 人）。没有（「新会话」、过期、机器人改过、别人点了他的卡）就是空表单，不是错
    group = job.chat_type == "group"
    memo = rt.sessions.memo(sessions.key(bot.id, job.open_id, job.chat_id if group else ""), job.card_message_id)
    # 机器人当下还看得见的才给选（回答之后角色可能被调小）
    docs = tuple(name for name in (memo.docs if memo else ()) if get_doc(conn, viewer=viewer, basename=name) is not None)
    card = cards.report_form(bot.name, docs=docs, question=memo.question if memo else "")
    # 用途里带当前的分钟数（与 ``answer.run_say`` 同一个写法）：Lark 对同一 uuid 1 小时内只认第一次，不带分钟的话，
    # 同一张回答卡（或同一个人的文字指令 / 菜单）一小时内就只能要到一张表单；同一分钟里的重复点击仍只出一张
    uuid = cards.reply_uuid(bot.app_id, job.card_message_id or job.open_id, f"form:{int(time.time() // 60)}")
    try:
        # 一律按 open_id 发：私聊里就是当前会话，群里就是私信
        message_id = client.send(job.open_id, "open_id", "interactive", card, uuid=uuid)
    except LarkError as exc:
        log.warning("机器人「%s」给 %s 发报告表单失败（Lark code=%s）", bot.name, job.open_id, exc.code)
        if group:
            rt.say(bot.id, "form_failed", chat_id=job.chat_id, reply_to=job.card_message_id, person=job.open_id)
        return
    rt.forms.put(message_id, Form(bot.id, job.open_id, docs, tuple(memo.dirs) if memo else ()))
    _note_user(conn, client, bot, job)


def _note_user(conn: sqlite3.Connection, client: Any, bot: store.Bot, job: OpenForm) -> None:
    """从没提过问、直接从菜单或文字指令来报告的人：表单上写着「会记下你的 Lark 姓名」，姓名得在这里取到。
    规矩全用 ``answer.note_user`` 的（记使用者、该取才取、取不到存空串、``NAME_RETRY_HOURS`` 小时内不再取；永不抛）。
    这条线程允许请求 Lark；表单已经发出去、也登记好了，取名的结果不影响它。"""
    from canon.larkbot import answer  # 函数内引入：answer 引 dispatch、dispatch 引 report，放在顶上会成环
    from canon.larkbot.dispatch import Ask

    # note_user 读的是 open_id 与 union_id；表单任务没有 union_id（传空串：``touch_user`` 不会拿空值盖掉已有的）
    answer.note_user(conn, client, bot, Ask(bot.id, job.open_id, "", job.chat_id, job.chat_type, "", ""))


# ── 收表单 ───────────────────────────────────────────────────────────────


def _error(text: str) -> dict[str, Any]:
    return {"toast": {"type": "error", "content": text}}


def submit(rt: Runtime, bot_id: int, open_id: str, form_message_id: str, values: Mapping[str, Any]) -> dict[str, Any]:
    """表单提交的回调应答。**永不抛**。``values`` 是客户端送回来的 ``form_value``，不可信。"""
    conn: sqlite3.Connection | None = None
    try:
        form = rt.forms.get(bot_id, open_id, form_message_id)
        if form is None:
            return _error("表单已过期，请重新点「报告缺陷」")
        conn = rt.open()
        return _submit(rt, conn, bot_id, open_id, form_message_id, form, values)
    except Exception as exc:  # noqa: BLE001 —— 只记类型名：异常文本里可能带说明的原文
        log.warning("机器人 %s 收 %s 的报告出错：%s", bot_id, open_id, type(exc).__name__)
        return _error("提交失败，稍后再试")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def _submit(
    rt: Runtime,
    conn: sqlite3.Connection,
    bot_id: int,
    open_id: str,
    form_message_id: str,
    form: Form,
    values: Mapping[str, Any],
) -> dict[str, Any]:
    # 2. 机器人、写回开关、机器人当下的范围
    bot = store.get_bot(conn, bot_id)
    if bot is None or not bot.enabled:
        return _error("这个机器人已停用")
    settings = rt.live(conn)
    if not settings.writeback_enabled:
        return _error(HINTS["no_report"])
    viewer = store.viewer_for(conn, bot)
    if viewer is None:
        return _error(HINTS["no_scope"])
    # 3. 每人每天
    if store.usage_today(conn, bot.id, open_id, store.REPORT, usage.OK) >= DAILY_PER_USER:
        return _error(f"今天已经报告了 {DAILY_PER_USER} 条，明天再来")
    # 4. 针对哪一篇：不选、或选「不针对某一篇」→ 缺了什么，目录兜底；否则只能是这张表单登记过的文档
    target, kind = values.get("target"), values.get("type")
    basename: str | None = None
    directory: str | None = None
    if target is None or target == "" or target == NONE_TARGET:
        kind = "missing"
        directory = pick_directory(conn, viewer, form.dirs)
        if directory is None:
            return _error("这个机器人没有可以挂缺陷的目录")
    else:
        if not isinstance(target, str) or target not in form.docs:
            return _error("只能选这次回答引用过的文档")
        if not isinstance(kind, str) or kind not in _TYPES:
            return _error("类型不对")
        basename = target
    description = values.get("desc")
    # 5. 提交。它自己还会验：说明空不空、够不够长、文档现在还看不看得见、机器人当天满没满
    try:
        c = contributions.submit(
            conn,
            settings,
            viewer,
            type=kind,
            description=description if isinstance(description, str) else "",
            basename=basename,
            directory=directory,
            channel="web",
            bot_id=bot.id,
            reporter_id=open_id,
            reporter_name=store.user_name(conn, bot.id, open_id) or None,
        )
    except contributions.RateLimited:
        # 贡献按作者记每天的数，机器人署名的全是同一个作者：这是「机器人」当天的名额满了，不是这个人自己的上限
        # （他自己的上限是上面第 3 步那一句）；原文「每人每天最多提 50 条贡献」会让人以为是自己用多了
        return _error(BOT_FULL)
    except contributions.ContributionError as exc:  # Invalid / NotFound / Forbidden：说的是什么就回什么
        return _error(str(exc))
    # 6. 记录与收尾。贡献已经落了：下面任何一步的毛病都不能让人看到「提交失败」再交一遍
    try:
        store.bump_usage(conn, bot.id, open_id, store.REPORT, usage.OK)
    except Exception as exc:  # noqa: BLE001 —— 比如机器人刚好被删、外键写不进去
        log.warning("机器人「%s」记 %s 的报告用量出错：%s", bot.name, open_id, type(exc).__name__)
    usage.record(
        user=bot.signature, ip="", channel="Lark", what=store.REPORT, status=usage.OK, detail={"lark": open_id, "编号": c.id}
    )
    rt.forms.drop(form_message_id)
    return {
        "toast": {"type": "success", "content": f"已提交，编号 #{c.id}"},
        "card": {"type": "raw", "data": cards.report_done(bot.name, c.id)},
    }
