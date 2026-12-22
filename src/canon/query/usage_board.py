"""使用看板的取数：从 ``usage_daily`` / ``usage_doc_daily`` 两张聚合表一次给完。

只读：全文件没有 INSERT / UPDATE / DELETE，也不开事务（读请求不拿写锁）。表里的数是
``core/usage_stats.py`` 的落盘线程写进去的，所以最近几秒的调用可能还没到。

热门文档的可见范围只走 ``scope_clause``：看不见的目录下的文档不出现，已删除的文档（``doc`` 里没有了）
也不出现。表里没有 user 列，这里自然也列不出「谁读了哪篇」。
"""

from __future__ import annotations

import datetime
import sqlite3
from typing import Any

from canon.core.audit import CST
from canon.core import usage
from canon.identity.access import Viewer
from canon.query.docs import scope_clause

RANGES = (7, 30, 90)
#: 渠道的固定排法；别的渠道排在后面（按名字）
CHANNEL_ORDER = ("网页", "mcp", "问答", "Lark", "git")
#: 「提问」总数 = 这两个渠道里动作是 ``ASK_WHAT`` 的次数（网页问答与 Lark 机器人；``Lark`` 渠道里还有「报告缺陷」，不算提问）
ASK_CHANNELS = ("问答", "Lark")
ASK_WHAT = "提问"
TOOLS_LIMIT = 30
DOCS_LIMIT = 20
LOGIN = usage.LOGIN
#: **不算「这个人在用」**的行：未认证（谁都能往一个真实用户名下刷），以及登录没成功（试错密码、被锁）。
#: 只管人员表那几个数（``active_users`` / ``last_active`` / ``calls`` / ``by_channel``）；
#: 总次数、被拒 / 出错 / 未认证占比、趋势、工具排行照旧把它们全算上——那是整站发生了什么。
#: 不然有人拿 ``henry`` 去试错密码，henry 就在看板上变成「活跃」。参数顺序：未认证、登录、成功。
NOT_ACTIVITY_SQL = "(status = ? OR (what = ? AND status <> ?))"
NOT_ACTIVITY_PARAMS = (usage.UNAUTHENTICATED, LOGIN, usage.OK)


class BadRange(ValueError):
    """``days`` 不在 ``RANGES`` 里。``str(exc)`` 是给管理员看的中文说明（接口原样放进 422 的 reason）。"""


def _channel_rank(channel: str) -> tuple[int, str]:
    return (CHANNEL_ORDER.index(channel), "") if channel in CHANNEL_ORDER else (len(CHANNEL_ORDER), channel)


def _avg_ms(ms_sum: int, n: int) -> int:
    """平均耗时（毫秒），四舍五入取整；没有次数或没有耗时是 0。"""
    return (ms_sum + n // 2) // n if n > 0 and ms_sum > 0 else 0


def board(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    days: int = 30,
    today: datetime.date | None = None,
) -> dict[str, Any]:
    """看板的全部数据。区间 = 含今天在内的最近 ``days`` 天（北京时间的日期）。"""
    if days not in RANGES:
        raise BadRange("days 只能取 " + "、".join(str(d) for d in RANGES) + f"，收到 {days!r}")
    until = today or datetime.datetime.now(CST).date()
    since = until - datetime.timedelta(days=days - 1)
    span = (since.isoformat(), until.isoformat())

    tracking_since = conn.execute("SELECT MIN(day) FROM usage_daily").fetchone()[0]

    # 账号：从 user 表左连，区间内零活动的人也在；已删除的账号与「?」不在 user 表里，自然不出现
    roles: dict[str, list[str]] = {}
    for r in conn.execute("SELECT username, role FROM user_role ORDER BY role"):
        roles.setdefault(r["username"], []).append(r["role"])
    tokens = {
        r["username"]: r["n"]
        for r in conn.execute("SELECT username, COUNT(*) AS n FROM api_token WHERE revoked = 0 GROUP BY username")
    }
    last_active = {
        r["user"]: r["day"]
        for r in conn.execute(
            f"SELECT user, MAX(day) AS day FROM usage_daily WHERE NOT {NOT_ACTIVITY_SQL} GROUP BY user",
            NOT_ACTIVITY_PARAMS,
        )
    }
    people = {
        r["username"]: {
            "username": r["username"],
            "display_name": r["display_name"],
            "roles": roles.get(r["username"], []),
            "status": r["status"],
            "last_active": last_active.get(r["username"]),
            "calls": 0,
            "by_channel": {},
            "tokens": tokens.get(r["username"], 0),
        }
        for r in conn.execute("SELECT username, display_name, status FROM user")
    }

    totals = {"active_users": 0, "calls": 0, "refused": 0, "failed": 0, "unauthenticated": 0, "asks": 0}
    status_key = {usage.REFUSED: "refused", usage.FAILED: "failed", usage.UNAUTHENTICATED: "unauthenticated"}
    per_day: dict[str, dict[str, int]] = {}
    channels_seen: set[str] = set()
    active: set[str] = set()
    for r in conn.execute(
        f"SELECT day, user, channel, what, status, {NOT_ACTIVITY_SQL} AS noise, SUM(n) AS n FROM usage_daily "
        "WHERE day BETWEEN ? AND ? GROUP BY day, user, channel, what, status, noise",
        (*NOT_ACTIVITY_PARAMS, *span),
    ):
        n = r["n"]
        totals["calls"] += n
        if r["status"] in status_key:
            totals[status_key[r["status"]]] += n
        if r["channel"] in ASK_CHANNELS and r["what"] == ASK_WHAT:
            totals["asks"] += n
        channels_seen.add(r["channel"])
        day_row = per_day.setdefault(r["day"], {})
        day_row[r["channel"]] = day_row.get(r["channel"], 0) + n
        person = people.get(r["user"])
        if person is not None and not r["noise"]:
            active.add(r["user"])
            person["calls"] += n
            person["by_channel"][r["channel"]] = person["by_channel"].get(r["channel"], 0) + n
    totals["active_users"] = len(active)

    channels = sorted(channels_seen, key=_channel_rank)
    daily = []
    for offset in range(days):
        day = (since + datetime.timedelta(days=offset)).isoformat()
        by_channel = per_day.get(day, {})
        daily.append({"day": day, "by_channel": {c: by_channel[c] for c in channels if c in by_channel}})

    users = sorted(people.values(), key=lambda u: u["username"])
    users.sort(key=lambda u: u["last_active"] or "", reverse=True)  # 稳定排序：同一天的仍按用户名，没用过的（空串）排最后
    for person in users:
        person["by_channel"] = {c: person["by_channel"][c] for c in channels if c in person["by_channel"]}

    tools = [
        {
            "channel": r["channel"],
            "what": r["what"],
            "n": r["n"],
            "refused": r["refused"],
            "failed": r["failed"],
            "avg_ms": _avg_ms(r["ms_sum"], r["n"]),
        }
        for r in conn.execute(
            "SELECT channel, what, SUM(n) AS n, "
            "SUM(CASE WHEN status = ? THEN n ELSE 0 END) AS refused, "
            "SUM(CASE WHEN status = ? THEN n ELSE 0 END) AS failed, "
            "SUM(ms_sum) AS ms_sum "
            "FROM usage_daily WHERE day BETWEEN ? AND ? GROUP BY channel, what "
            "ORDER BY n DESC, channel, what LIMIT ?",
            (usage.REFUSED, usage.FAILED, *span, TOOLS_LIMIT),
        )
    ]

    return {
        "days": days,
        "since": span[0],
        "until": span[1],
        "tracking_since": tracking_since,
        "totals": totals,
        "channels": channels,
        "daily": daily,
        "users": users,
        "tools": tools,
        "docs": _hot_docs(conn, viewer, span),
    }


def _hot_docs(conn: sqlite3.Connection, viewer: Viewer, span: tuple[str, str]) -> list[dict[str, Any]]:
    """区间内读得最多的文档前 20。连 ``doc`` 再套可见范围——看不见的、已删除的都不出现。"""
    scope = scope_clause(conn, viewer, "d")
    if scope is None:
        return []
    clause, params = scope
    # 先按 basename 汇总次数，再连 doc；万一重名（知识库准入规则是全库唯一），取 path 最小的那篇
    # （同 ``get_doc`` 的口径，``MIN(d.path)`` 让别的列取自那一行），次数不会因为重名翻倍。
    rows = conn.execute(
        "SELECT d.basename, d.title, d.dir, u.n, MIN(d.path) "
        "FROM (SELECT basename, SUM(n) AS n FROM usage_doc_daily WHERE day BETWEEN ? AND ? GROUP BY basename) u "
        "JOIN doc d ON d.basename = u.basename "
        f"WHERE {clause} "
        "GROUP BY u.basename ORDER BY u.n DESC, u.basename LIMIT ?",
        (*span, *params, DOCS_LIMIT),
    ).fetchall()
    return [{"basename": r["basename"], "title": r["title"], "dir": r["dir"], "n": r["n"]} for r in rows]
