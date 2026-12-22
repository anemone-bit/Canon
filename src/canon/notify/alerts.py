"""系统告警：写回就绪、推送、定时同步三个监测量，**只报边沿**。

每一轮（worker 每分钟一次）读三个现成的状态，**不触发任何 git 操作**——就绪与同步的结论是 worker / 引擎
早已写进 ``meta`` 的。

推送监测量有**自己的数据源** ``META_UNPUSHED``（``notify_unpushed``），**只有** ``worker.push_once`` 每分钟写它（读得出才写；
git 数不出来就不写）。**不看**就绪缓存里的 ``writeback_unpushed``：就绪会被页面访问（``readiness.current`` 缓存过期就重算）
和每小时自检随时重算，没有上游 / 仓库损坏时它把数写成 0——那不是「推送好了」，拿它判会把已报的推送告警误判成恢复。
所以「持续 10 分钟」判的是真的每分钟的采样：中间推送成功了，数就归零、不会误报；推送恢复后，同一轮里排在后面的
时钟那件活就报恢复。**没写过 / 读不懂（含 -1）= 没有意见**：不算坏，也不报恢复，状态原样不动。

| name | kind | 「有问题」的判定 | 原因文本（只用来判断，不进卡片） | 群里显示的通用话 |
|---|---|---|---|---|
| ``readiness`` | ``alert_readiness`` | ``readiness.cached`` 存在且 ``ready`` 为假 | 它的 ``reason`` | ``readiness.GENERIC_NOT_READY_REASON`` |
| ``push`` | ``alert_push`` | ``notify_unpushed`` > 0（只认 worker 写的） | ``有 N 个提交还没推送上去`` | 有提交还没推送上去，管理员会处理 |
| ``sync`` | ``alert_sync`` | ``META_SYNC_ERROR`` 非空 | 它的内容 | 定时同步出错，管理员会处理 |

三个监测量**统一**一条规矩：第一次看到有问题 → 记起点 → **持续满 ``GRACE_MINUTES`` 分钟才报**；恢复不设宽限。
（一次网络抖动让 ``git fetch`` 失败一回、或一次推送试推超时，就会各出一对「出错 / 已恢复」，宽限期就是挡这个的。）

各自的状态存在 ``meta`` 键 ``notify_alert_<name>``（JSON ``{"bad", "since", "reminded_at"}``）：

- ``since``：这个状况**第一次被看到**的时刻。宽限期里（``bad`` 还是假）就已经有了 ``since``——「第一次看到有问题
  时记下起点」；好的时候是 ``null``。
- ``bad``：告警是否已经发出（宽限期过了才是真）。
- ``reminded_at``：最近一次**提醒**的时刻；没提醒过是 ``null``。

好→坏入队一条（``state="bad"``）、坏→好入队一条（``"ok"``）、一直坏着距上次发出满 ``REMIND_HOURS`` 小时再入队一条
（``"remind"``）。第一次检查时本来就是好的什么也不发，也不写状态。一律发进通知机器人的群（通道 ``group``）；
没配通知机器人 → 不入队、也不记状态——以后配上了，还在坏着的会照样报一次。

**入队与状态更新在同一个事务里**：只有入队成功了才算「报过了」，不然下一轮重来；``dedup_key`` 再兜一层，
崩在中间不会发两遍。群里的人不都是管理员，原因全文（可能带路径、git 报错）不进卡片：payload 里只有
``reason_public``（``readiness.public_reason`` 换成的通用话）。
"""

from __future__ import annotations

import datetime
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from canon.core.audit import CST, now_iso
from canon.core.db import get_meta, rebuild_transaction, set_meta
from canon.notify import enabled, events, outbox
from canon.writeback import readiness
from canon.writeback.sync import META_SYNC_ERROR

#: 三个监测量的问题都要持续这么多分钟才报（推送：有未推送的提交持续这么久才算「推送持续失败」）
GRACE_MINUTES = 10
#: 旧名（原来只有推送有宽限期）
PUSH_GRACE_MINUTES = GRACE_MINUTES
#: 一直坏着，多久再提醒一次（小时）
REMIND_HOURS = 24
META_PREFIX = "notify_alert_"
#: 推送监测量的数据源：worker 每分钟推送那件活看到的「还没推到远端的提交数」（十进制整数串）。通知自己的键，
#: 与就绪缓存的 ``readiness.META_UNPUSHED`` 无关，也只由 ``worker.push_once`` 写
META_UNPUSHED = "notify_unpushed"

NO_REASON = "原因不明"


# ── 三个监测量：现在有没有问题（有就返回原因文本） ──────────────────
def _readiness_reason(conn: sqlite3.Connection) -> str | None:
    got = readiness.cached(conn)
    if got is None or got.ready:
        return None
    return got.reason or NO_REASON


class _NoOpinion:
    """监测量的第三种答案：不知道（数据源没有可用的值）。不算坏，更不能当成「好了」去报恢复。"""

    __slots__ = ()


NO_OPINION = _NoOpinion()


def _push_reason(conn: sqlite3.Connection) -> str | _NoOpinion | None:
    """只读 ``META_UNPUSHED``。没写过 / 读不懂 / 为负（-1 是「不知道」的约定）→ ``NO_OPINION``。"""
    raw = get_meta(conn, META_UNPUSHED)
    try:
        unpushed = int(raw) if raw is not None and raw.strip() else None
    except ValueError:
        unpushed = None
    if unpushed is None or unpushed < 0:
        return NO_OPINION
    return f"有 {unpushed} 个提交还没推送上去" if unpushed > 0 else None


def _sync_reason(conn: sqlite3.Connection) -> str | None:
    return (get_meta(conn, META_SYNC_ERROR) or "").strip() or None


@dataclass(frozen=True, slots=True)
class _Monitor:
    name: str
    kind: str
    #: 现在有问题就返回原因，没问题返回 None，不知道返回 ``NO_OPINION``
    reason: Callable[[sqlite3.Connection], str | _NoOpinion | None]
    #: 问题要持续这么久才算「坏」
    grace: datetime.timedelta
    #: 群里显示的通用话（原因全文不进卡片）
    generic: str


_GRACE = datetime.timedelta(minutes=GRACE_MINUTES)

_MONITORS = (
    _Monitor("readiness", "alert_readiness", _readiness_reason, _GRACE, readiness.GENERIC_NOT_READY_REASON),
    _Monitor("push", "alert_push", _push_reason, _GRACE, "有提交还没推送上去，管理员会处理"),
    _Monitor("sync", "alert_sync", _sync_reason, _GRACE, "定时同步出错，管理员会处理"),
)


# ── 状态 ─────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _State:
    bad: bool = False
    since: str | None = None
    reminded_at: str | None = None

    def dump(self) -> str:
        return json.dumps({"bad": self.bad, "since": self.since, "reminded_at": self.reminded_at})


def _parse(stamp: Any) -> datetime.datetime | None:
    if not isinstance(stamp, str):
        return None
    try:
        when = datetime.datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return when.replace(tzinfo=CST) if when.tzinfo is None else when


def _load(conn: sqlite3.Connection, name: str) -> _State:
    """读状态。读不懂（不是 JSON / 不是对象 / 坏了却没有起点）一律当「还没有状态」——按第一次检查处理。"""
    try:
        raw = json.loads(get_meta(conn, META_PREFIX + name) or "null")
    except ValueError:
        return _State()
    if not isinstance(raw, dict):
        return _State()
    since = raw.get("since") if _parse(raw.get("since")) else None
    reminded = raw.get("reminded_at") if _parse(raw.get("reminded_at")) else None
    bad = raw.get("bad") is True
    if bad and since is None:
        return _State()
    return _State(bad, since, reminded)


# ── 检查 ─────────────────────────────────────────────────────────


def check(conn: sqlite3.Connection, settings: Any, *, now: datetime.datetime | None = None) -> int:
    """查一遍三个监测量，边沿处入队。返回入队了几条。

    通知没生效、或没配通知机器人，什么也不做。每个监测量各自一个事务（只在要动手的时候才开）。
    """
    if not enabled(settings)[0] or not settings.lark.has_group:
        return 0
    base = outbox.now_cst(now)
    return sum(_step(conn, m, base) for m in _MONITORS)


def _step(conn: sqlite3.Connection, m: _Monitor, base: datetime.datetime) -> int:
    reason = m.reason(conn)
    if reason is NO_OPINION:  # 没有意见：状态原样不动，不报坏也不报恢复
        return 0
    state = _load(conn, m.name)
    stamp = now_iso(base)

    if reason is None:
        if state.bad:  # 坏 → 好
            return _send(conn, m, base, "ok", f"alert:{m.name}:ok:{state.since}", "", state.since, after=_State())
        if state.since is not None:  # 宽限期里就好了：从没报过，不用报恢复
            set_meta(conn, META_PREFIX + m.name, _State().dump())
        return 0

    since = state.since or stamp
    if not state.bad:
        if base - _parse(since) >= m.grace:  # 好 → 坏
            return _send(
                conn, m, base, "bad", f"alert:{m.name}:bad:{since}", reason, since, after=_State(True, since, None)
            )
        if state.since is None:  # 第一次看到：记下起点，宽限期从这里算
            set_meta(conn, META_PREFIX + m.name, _State(False, since, None).dump())
        return 0

    last = _parse(state.reminded_at or since)
    if base - last >= datetime.timedelta(hours=REMIND_HOURS):  # 一直坏着，满 24 小时再提醒一次
        return _send(
            conn, m, base, "remind", f"alert:{m.name}:remind:{stamp}", reason, since, after=_State(True, since, stamp)
        )
    return 0


def _send(
    conn: sqlite3.Connection,
    m: _Monitor,
    base: datetime.datetime,
    state_name: str,
    dedup_key: str,
    reason: str,
    since: str | None,
    *,
    after: _State,
) -> int:
    """入队一条告警（``state_name`` 是 bad / ok / remind）并把状态推进到 ``after``——同一个事务，入队失败整个回滚。"""
    payload = {
        "state": state_name,
        "reason_public": readiness.public_reason(reason, is_admin=False, generic=m.generic) if reason else "",
        "since": since,
    }
    with rebuild_transaction(conn):
        nid = outbox.enqueue(
            conn,
            channel=events.GROUP,
            kind=m.kind,
            subject_kind="system",
            subject_id=0,
            payload=payload,
            dedup_key=dedup_key,
            now=base,
        )
        set_meta(conn, META_PREFIX + m.name, after.dump())
    return 0 if nid is None else 1
