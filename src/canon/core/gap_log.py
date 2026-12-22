"""知识缺口·搜不到的词：判定、进程内记录、合并落盘、每天清理。

搜索返回之后，调用层（网页 ``/api/search``、``tools.call`` 里的 ``search_kb``）把结果交给 ``observe``：

- 零命中 → 记整条查询（``query``）；
- ``match = subset``（丢了某些词才搜到）→ 记被丢掉的每个词（``term``），这些正是库里没有的词；
- 全词命中、带了筛选 / 翻页 / 只按标签浏览、查询是空的 → 不记。

**请求线程里只做一件事：在一把锁下往内存字典里加一，永不抛、永不碰库。**读请求不许拿写锁
（``tests/test_read_path_no_write.py``）。写库只发生在 ``flush``：它挂在使用统计的落盘线程上
（``usage_stats.FLUSHERS``），每 10 秒把缓冲合并成一个事务写进 ``kb_gap``；撞上写锁就把这批并回缓冲。

**不存是谁搜的。**表里没有用户列；缓冲的键是 ``(kind, text, 北京时间的日期)``，值里只有次数、渠道、
最近一次的时间。「同一个人同一条词一小时内只算一次」的防刷靠另一个**只在进程内存里**的有界集合
（``_seen``，键里有用户），它不落盘、满了丢最旧的，也不是缓冲的一部分。

被杀掉最多丢一个周期的记录（这是统计，不是审计）。

**删除要删干净。**管理端删一行缺口时先 ``forget`` 再 DELETE：缓冲里的好办，难的是「正在落盘」的那一批——
快照已经换出缓冲、还在等写锁，``forget`` 在缓冲里找不到它。所以 ``forget`` 在有批次在途时多记一块墓碑，
落盘的并入与失败后的并回都按墓碑跳过「换出之后才被忘掉」的键，批次一结束墓碑就清（``forget`` 的文档里有细节）。
"""

from __future__ import annotations

import datetime
import logging
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from canon.core import usage_stats
from canon.core.audit import CST, now_iso
from canon.core.db import get_meta, set_meta

#: 规范化后最多留这么多字：长查询多半是 agent 拼的一次性长句，或误粘的一大段
TEXT_CAP = 80
#: 同一个人同一条词，这么多秒内只算一次
DEDUPE_SECONDS = 3600
#: 进程内去重集合的上限，满了丢最旧的（另外，过了 ``DEDUPE_SECONDS`` 的条目随时淘汰，见 ``_expire_seen``）
DEDUPE_MAX = 5000
#: 一次搜索最多记这么多个「被丢掉的词」：粘贴来的一大段话、很长的 agent 查询，一次请求会丢掉几十个词，
#: 每个都成一行 n=1 的噪声。只记前面这些（规范化之后不同的词）
MAX_TERMS_PER_OBSERVE = 20
#: 只出现过一次、且最近一次已经是这么多天前的 open 行，清理时删掉
KEEP_SINGLE_DAYS = 30
#: open 行的总数上限：超过了从次数最少、最旧的删起
MAX_OPEN = 5000
#: meta 里记「哪天清理过」
META_CLEANUP_DAY = "gap_cleanup_day"
#: 工具面 → 渠道；不在表里的面（预处理 triage）不记
CHANNELS = {"mcp": "mcp", "rest": "网页", "chat": "问答", "bot": "Lark"}
#: ``kb_gap.channels`` 里渠道的固定存放顺序（表外的渠道名排在后面、按字排）
CHANNEL_ORDER = ("网页", "mcp", "问答", "Lark")

log = logging.getLogger("canon.gap_log")

# 缓冲、去重集合与墓碑。只在 _lock 下读写。
#   _buffer:     (kind, text, 北京日期) → [次数, 渠道集合, 最近一次的时间]    —— 没有用户
#   _seen:       (user, kind, text) → 上次记下的时间，按记下的先后排，满了从头丢
#   _forget_seq: 第几次 forget（只增）。flush 换出快照时记下当时的值（「戳」），forget 的序号一定比它之前换出的戳大
#   _inflight:   正在落盘的各批的戳——快照已经换出缓冲、还没提交也没并回。通常最多一个，空缓冲不登记
#   _tombstones: (kind, text) → 最近一次在**有批次在途**时 forget 它的序号；批次一结束就清（见 ``forget`` / ``_settle``）
_lock = threading.Lock()
_buffer: dict[tuple[str, str, str], list[Any]] = {}
_seen: OrderedDict[tuple[Any, str, str], datetime.datetime] = OrderedDict()
_forget_seq = 0
_inflight: list[int] = []
_tombstones: dict[tuple[str, str], int] = {}


def normalize(text: str | None) -> str:
    """去首尾空白、连续空白折成一个空格、转小写、截 ``TEXT_CAP`` 字。None → 空串。"""
    if text is None:
        return ""
    return " ".join(str(text).split()).lower()[:TEXT_CAP]


def _cst(now: datetime.datetime | None) -> datetime.datetime:
    """统一成北京时间；没带时区的当北京时间；缺省取此刻。"""
    if now is None:
        return datetime.datetime.now(CST)
    if now.tzinfo is None:
        return now.replace(tzinfo=CST)
    return now.astimezone(CST)


def _channel(value: Any) -> str:
    """渠道名：逗号是 ``channels`` 列的分隔符，不能出现在名字里。"""
    return str(value).replace(",", " ").strip()[:TEXT_CAP] or "-"


def _join_channels(channels: Iterable[str]) -> str:
    rank = {name: i for i, name in enumerate(CHANNEL_ORDER)}
    return ",".join(sorted(set(channels), key=lambda c: (rank.get(c, len(rank)), c)))


def _first_terms(dropped: Iterable[Any]) -> list[str]:
    """被丢掉的词里，前 ``MAX_TERMS_PER_OBSERVE`` 个规范化之后不同的、非空的词（保持原来的顺序）。"""
    terms: dict[str, None] = {}
    for raw in dropped:
        word = normalize(raw)
        if word and word not in terms:
            terms[word] = None
            if len(terms) >= MAX_TERMS_PER_OBSERVE:
                break
    return list(terms)


def _expire_seen(when: datetime.datetime) -> None:
    """（在 ``_lock`` 下调）把去重集合里过了 ``DEDUPE_SECONDS`` 的条目从头部丢掉。

    ``_seen`` 按登记的先后排，最旧的在最前，所以从头丢到第一个没过期的为止，摊下来每次 O(1)。过期的条目
    没有去重价值，却带着「用户名 + 原始搜索词」留在进程内存里——误粘进搜索框的敏感内容要能淡出，
    不能在流量小的时候一留好几天。
    """
    window = datetime.timedelta(seconds=DEDUPE_SECONDS)
    while _seen:
        oldest = next(iter(_seen.values()))
        if when - oldest < window:
            break
        _seen.popitem(last=False)


def _admit(user: Any, kind: str, text: str, when: datetime.datetime) -> bool:
    """防刷（在 ``_lock`` 下调）：这个人这条词一小时内记过 → False；否则登记并放行。没有用户的不去重。"""
    _expire_seen(when)
    if user is None:
        return True
    key = (user, kind, text)
    last = _seen.get(key)
    if last is not None and when - last < datetime.timedelta(seconds=DEDUPE_SECONDS):
        return False
    _seen[key] = when
    _seen.move_to_end(key)
    while len(_seen) > DEDUPE_MAX:
        _seen.popitem(last=False)
    return True


def observe(
    *,
    query: str | None,
    count: int,
    match: str,
    dropped: Sequence[str],
    user: str | None,
    channel: str,
    filtered: bool = False,
    now: datetime.datetime | None = None,
) -> None:
    """搜索返回之后调一次：判一下算不算「没搜到」，算就往缓冲里记一笔。

    ``filtered`` 由调用层判（给了筛选条件、翻页、只按标签浏览）——带筛选搜不到多半是筛选太窄，不是库里没有。
    ``user`` 只用来做进程内的去重，**不进缓冲**。只改内存，**永不抛、永不碰库**：记录出了岔子不能拖垮搜索。
    """
    try:
        if filtered:
            return
        text = normalize(query)
        if not text:
            return
        if count == 0:
            found = [("query", text)]
        elif match == "subset":
            found = [("term", word) for word in _first_terms(dropped)]
        else:
            return
        when = _cst(now)
        chan = _channel(channel)
        day = when.date().isoformat()
        with _lock:
            for kind, word in found:
                if not _admit(user, kind, word, when):
                    continue
                key = (kind, word, day)
                slot = _buffer.get(key)
                if slot is None:
                    _buffer[key] = [1, {chan}, when]
                else:
                    slot[0] += 1
                    slot[1].add(chan)
                    if when > slot[2]:
                        slot[2] = when
    except Exception:  # noqa: BLE001 —— 记录出问题不能拖垮搜索
        pass


def pending() -> int:
    """缓冲里有几个键（测试与排查用）。"""
    with _lock:
        return len(_buffer)


def reset() -> None:
    """清空缓冲、去重集合与墓碑（测试用）。在途批次的登记不动：它自己收尾时会清。"""
    with _lock:
        _buffer.clear()
        _seen.clear()
        _tombstones.clear()


def forget(kind: str, text: str) -> None:
    """把这条 ``(kind, text)`` 在内存里的痕迹整个抹掉：缓冲里所有日期的键，和去重集合里所有用户的登记。

    删除一行缺口是为了抹掉误粘进搜索框的敏感内容——库里那行删了，缓冲里还没落盘的同一个词若留着，
    下一次 ``flush`` 会把行再建出来；去重集合里的键还带着用户名和原词。``text`` 按行里存的原样比
    （表里存的本来就是规范化后的），不替调用方规范化。没有这个词就什么都不做；**永不抛**。

    **正在落盘的那一批也要拦。**``flush`` 把缓冲整个换成空的、拿着快照去抢写锁（锁被占时最多等一个 busy
    timeout，约一秒）：这时缓冲里找不到这个词，可它其实还在快照里，等一下并进库里、或者失败后并回缓冲，
    刚删的行就回来了。所以**有批次在途时**多记一块墓碑 ``(kind, text) → 本次 forget 的序号``；``flush`` 的并入
    （``_unforgotten``）与失败后的并回（``_put_back``）都跳过「在换出快照**之后**才被 forget」的键。
    没有批次在途就不记：之后换出的快照里只会有 forget 之后的观察，没有东西要拦。

    墓碑**永远不会拦住 forget 之后的新观察**：它不进 ``observe``、不看缓冲，只拿来过滤「在途批次的旧快照」，
    而旧快照里的数据都是在它被换出之前观察到的、也就都在这次 forget 之前；forget 之后的观察落在新缓冲里，
    进的是序号不小于这次 forget 的后一批快照，不被拦。
    """
    global _forget_seq
    try:
        with _lock:
            for key in [k for k in _buffer if k[0] == kind and k[1] == text]:
                del _buffer[key]
            for key in [k for k in _seen if k[1] == kind and k[2] == text]:
                del _seen[key]
            _forget_seq += 1
            if _inflight:
                _tombstones[(kind, text)] = _forget_seq
    except Exception:  # noqa: BLE001 —— 忘不掉也不能让删除这个动作失败
        log.warning("忘记缓冲里的缺口记录时出错", exc_info=True)


def _forgotten_since(key: tuple[str, str, str], stamp: int) -> bool:
    """（在 ``_lock`` 下调）这个键在戳为 ``stamp`` 的快照换出之后被 forget 过吗？"""
    return _tombstones.get((key[0], key[1]), 0) > stamp


def _unforgotten(snapshot: dict[tuple[str, str, str], list[Any]], stamp: int) -> dict[tuple[str, str, str], list[Any]]:
    """快照里去掉换出之后被 forget 过的键。**要在 ``BEGIN IMMEDIATE`` 成功之后读**（见 ``flush``）：抢锁的那
    一秒里才来的 forget，正好也读得到。"""
    with _lock:
        if not _tombstones:
            return snapshot
        return {k: v for k, v in snapshot.items() if not _forgotten_since(k, stamp)}


def _settle(stamp: int) -> None:
    """一批落盘收尾（提交了，或并回完了）：撤掉它的在途登记，清掉不再有人需要的墓碑。

    墓碑只给「换出快照早于这次 forget」的在途批次用：序号不大于所有剩余在途批次的最小戳的墓碑，
    再没有批次需要它。没有别的在途批次就全清——**包括这一批进行期间才登记的**，因为它们拦的就是这一批。
    """
    with _lock:
        try:
            _inflight.remove(stamp)
        except ValueError:  # 测试里 reset 过
            pass
        floor = min(_inflight, default=None)
        for tomb in [t for t, seq in _tombstones.items() if floor is None or seq <= floor]:
            del _tombstones[tomb]


def _put_back(snapshot: dict[tuple[str, str, str], list[Any]], stamp: int | None = None) -> None:
    """落盘失败：把这批**加回**缓冲。落盘期间新来的记录已经在缓冲里了，只能累加，不能覆盖。

    ``stamp`` 是这批换出时的戳：换出之后被 ``forget`` 的键不加回（那是删除要抹掉的东西，加回就是复活；
    和缓冲里 forget 之后的新观察合并更是把旧次数算进新记录）。检查与加回在同一把锁下，``forget`` 插不进来。
    """
    with _lock:
        for key, (n, channels, last) in snapshot.items():
            if stamp is not None and _forgotten_since(key, stamp):
                continue
            slot = _buffer.get(key)
            if slot is None:
                _buffer[key] = [n, channels, last]
            else:
                slot[0] += n
                slot[1] |= channels
                if last > slot[2]:
                    slot[2] = last


def _in_write_transaction(conn: sqlite3.Connection, work: Callable[[], Any]) -> Any:
    """连接是自动提交模式：显式 ``BEGIN IMMEDIATE`` 开一个写事务，``work`` 抛了就回滚。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = work()
        conn.execute("COMMIT")
        return result
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _merge(conn: sqlite3.Connection, snapshot: dict[tuple[str, str, str], list[Any]]) -> None:
    """逐键并进 ``kb_gap``（在写事务里）。按日期从早到晚走：一批里跨了零点，每个新的一天各加一次 ``days``。

    ``dismissed`` / ``tracked`` 的行照样累加，**状态与备注不动**。
    """
    for (kind, text, day), (n, channels, last) in sorted(snapshot.items(), key=lambda it: (it[0][2], it[0][0], it[0][1])):
        stamp = now_iso(last)
        row = conn.execute(
            "SELECT id, channels, last_at FROM kb_gap WHERE kind = ? AND text = ?", (kind, text)
        ).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO kb_gap (kind, text, n, days, channels, first_at, last_at) VALUES (?,?,?,?,?,?,?)",
                (kind, text, n, 1, _join_channels(channels), stamp, stamp),
            )
            continue
        known = [c for c in row["channels"].split(",") if c]
        conn.execute(
            "UPDATE kb_gap SET n = n + ?, days = days + ?, channels = ?, last_at = ? WHERE id = ?",
            (
                n,
                1 if day > row["last_at"][:10] else 0,
                _join_channels([*known, *channels]),
                max(stamp, row["last_at"]),
                row["id"],
            ),
        )


def cleanup(conn: sqlite3.Connection, *, now: datetime.datetime | None = None) -> int:
    """清噪声，返回删了几行。``dismissed`` / ``tracked`` 一概不动。

    1. ``open`` 且只出现过一次、最近一次早于 ``KEEP_SINGLE_DAYS`` 天的：一次性的噪声，
       也是误粘敏感内容的兜底；
    2. 然后 ``open`` 行还多于 ``MAX_OPEN`` 的，从次数最少、最旧的删起，删到剩 ``MAX_OPEN``。
    """
    cutoff = now_iso(_cst(now) - datetime.timedelta(days=KEEP_SINGLE_DAYS))

    def work() -> int:
        dropped = conn.execute(
            "DELETE FROM kb_gap WHERE status = 'open' AND n = 1 AND last_at < ?", (cutoff,)
        ).rowcount
        excess = conn.execute("SELECT COUNT(*) FROM kb_gap WHERE status = 'open'").fetchone()[0] - MAX_OPEN
        if excess > 0:
            dropped += conn.execute(
                "DELETE FROM kb_gap WHERE id IN "
                "(SELECT id FROM kb_gap WHERE status = 'open' ORDER BY n, last_at, id LIMIT ?)",
                (excess,),
            ).rowcount
        return dropped

    return _in_write_transaction(conn, work)


def _daily_cleanup(conn: sqlite3.Connection, now: datetime.datetime | None) -> None:
    """今天还没清过就清一次，并记下日期。**不抛**：合并已经提交了，清理失败只记日志，下一轮再来。

    查「今天清过没有」是一条只读查询，只有真要清理时才写库。
    """
    try:
        today = _cst(now).date().isoformat()
        if get_meta(conn, META_CLEANUP_DAY) == today:
            return
        cleanup(conn, now=now)
        set_meta(conn, META_CLEANUP_DAY, today)
    except Exception:  # noqa: BLE001
        log.warning("知识缺口的每日清理没做成，下一轮再试", exc_info=True)


def flush(conn: sqlite3.Connection, *, now: datetime.datetime | None = None) -> int:
    """把缓冲合并写库，返回合并了几个键；落盘之后顺手做每天一次的清理。

    锁内把缓冲整体换成空的，拿着快照在**一个**事务里逐键合并。空缓冲不开事务。任何异常
    （含 ``database is locked``）：回滚、把这批并回缓冲、再抛——重试时不丢也不重复计。

    快照换出到提交 / 并回之间是「在途」：这段时间里 ``forget`` 在缓冲里找不到的词，靠墓碑拦在两个出口——
    事务开成之后（``BEGIN IMMEDIATE`` 抢到锁了）先读一次墓碑、并入时跳过被忘掉的键；失败并回时同样跳过。
    返回值只数真正并进去的键。收尾（无论成败）在 ``finally`` 里撤登记、清墓碑，不会漏。
    """
    global _buffer
    when = _cst(now)
    with _lock:
        _expire_seen(when)  # 流量停了也要让过期的去重条目淡出：落盘线程每 10 秒来一次
        snapshot = _buffer
        merged = len(snapshot)
        stamp = _forget_seq
        if snapshot:
            _buffer = {}
            _inflight.append(stamp)
    if snapshot:
        try:
            merged = _in_write_transaction(conn, lambda: _merge_unforgotten(conn, snapshot, stamp))
        except BaseException:
            _put_back(snapshot, stamp)
            raise
        finally:
            _settle(stamp)
    _daily_cleanup(conn, now)
    return merged


def _merge_unforgotten(conn: sqlite3.Connection, snapshot: dict[tuple[str, str, str], list[Any]], stamp: int) -> int:
    """（在写事务里调）读墓碑、跳过换出之后被忘掉的键，把剩下的并进库；返回并了几个键。"""
    live = _unforgotten(snapshot, stamp)
    _merge(conn, live)
    return len(live)


# 挂到使用统计的落盘线程上：它每 10 秒落一轮（``usage_stats._flush_round``：先 ``flush``、再逐个调 ``FLUSHERS``），各块各自隔离
if flush not in usage_stats.FLUSHERS:
    usage_stats.FLUSHERS.append(flush)
