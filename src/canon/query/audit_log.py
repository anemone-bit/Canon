"""审计流水的读：翻页、筛选、筛选下拉用的 facets。

只读：全文件没有 INSERT / UPDATE / DELETE，也不开事务（读请求不拿写锁）。
看审计这件事本身不记审计——这里没有 ``audit.record``。

翻页用 ``before=<id>`` 而不是 offset：流水一直在长，offset 翻着翻着会漏行、重行。
"""

from __future__ import annotations

import datetime
import json
import re
import sqlite3
from collections.abc import Sequence
from typing import Any

from canon.core.audit import CST
from canon.core.audit_vocab import GROUPS, OTHER, VOCAB, actions_in, describe

DEFAULT_LIMIT, MAX_LIMIT = 50, 200
#: 只给 ``q`` 不给 ``since`` 时默认往回查几天。``q`` 的子串匹配不走索引，必须有个时间下界兜着。
Q_DEFAULT_DAYS = 30
#: detail 解析不出对象时，给前端留多少字原文
RAW_CHARS = 200
#: 审计行 id 是 SQLite 的 INTEGER（64 位）；``before`` 超出这个范围绑定参数时会溢出
MAX_ROW_ID = 2**63 - 1
#: 「人」下拉里除了 user 表的账号，固定还有这几个后台名字（源码里实际写进审计 actor 的：到期释放等后台动作是
#: ``system``，命令行是 ``cli``）。别的 actor——包括 ``login_failed`` 记下的、填进登录框的原文——不进下拉，
#: 但仍可用 ``actor=`` 精确查。
SYSTEM_ACTORS = ("system", "cli")

_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class BadFilter(ValueError):
    """筛选条件不合法。``str(exc)`` 是给管理员看的中文说明（接口原样放进 422 的 reason）。"""


def _parse_day(value: str, name: str) -> datetime.date:
    """严格的 ``YYYY-MM-DD``（``fromisoformat`` 自己还认 ``20261112`` 这类，这里不放）。"""
    if _DAY.fullmatch(value):
        try:
            return datetime.date.fromisoformat(value)
        except ValueError:
            pass
    raise BadFilter(f"{name} 日期格式不对，应为 YYYY-MM-DD（北京时间）：{value!r}")


def _like_literal(text: str) -> str:
    """把用户输入变成 LIKE 的字面模式：``\\`` ``%`` ``_`` 都转义（配 ``ESCAPE '\\'``）。"""
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _detail(raw: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        parsed = None
    return parsed if isinstance(parsed, dict) else {"raw": str(raw)[:RAW_CHARS]}


def _action_filter(actions: Sequence[str], group: str | None) -> tuple[str, list[Any]] | None:
    """``actions`` 与 ``group`` 合成一个 WHERE 片段 ``(SQL, 参数)``；都没给返回 None。

    两个同时给取交集。分组「其他」= 词表外的动作，词表里没有它们的名单，只能用 NOT IN 表达。
    交集为空时返回恒假的片段，不去碰数据库。
    """
    wanted = {a for a in ([actions] if isinstance(actions, str) else actions) if a}
    if group is None:
        if not wanted:
            return None
        marks = ",".join("?" * len(wanted))
        return f"action IN ({marks})", sorted(wanted)
    if group == OTHER:
        outside = {a for a in wanted if a not in VOCAB}
        if wanted:
            if not outside:
                return "0", []
            marks = ",".join("?" * len(outside))
            return f"action IN ({marks})", sorted(outside)
        marks = ",".join("?" * len(VOCAB))
        return f"action NOT IN ({marks})", sorted(VOCAB)
    inside = set(actions_in(group))
    keep = inside & wanted if wanted else inside
    if not keep:
        return "0", []
    marks = ",".join("?" * len(keep))
    return f"action IN ({marks})", sorted(keep)


def search(
    conn: sqlite3.Connection,
    *,
    actor: str | None = None,
    actions: Sequence[str] = (),
    group: str | None = None,
    since: str | None = None,
    until: str | None = None,
    q: str | None = None,
    before: int | None = None,
    limit: int = DEFAULT_LIMIT,
    today: datetime.date | None = None,
) -> dict[str, Any]:
    """按 id 倒序取一页审计行。

    - ``since`` / ``until``：``YYYY-MM-DD``，北京时间的日期，**含首含尾**。审计的 ``ts`` 是带
      ``+08:00`` 的 ISO 串，按字符串比：``ts >= since`` 且 ``ts < until 的次日``。
    - ``q``：在 ``detail`` 列做字面子串匹配（``%`` ``_`` ``\\`` 都当普通字符；ASCII 字母不分大小写，
      这是 SQLite ``LIKE`` 的口径）。只给 ``q`` 不给 ``since`` 时，``since`` 取 ``today`` 往前
      ``Q_DEFAULT_DAYS`` 天，并在 ``defaulted_since`` 里如实返回这个日期。
    - ``limit`` 夹到 ``[1, MAX_LIMIT]``；取满一页才给 ``next_before``。
    - 日期格式不对、``until`` 大到次日溢出、``before`` 超出行 id 的范围、分组不存在抛 ``BadFilter``（是 ``ValueError``）。
    """
    group = group or None  # 空串是「没选」，不是分组名
    if group is not None and group not in GROUPS:
        raise BadFilter(f"没有这个动作分组：{group!r}")
    since_day = _parse_day(since, "since") if since else None
    until_day = _parse_day(until, "until") if until else None
    until_end = None  # until 的次日零点：``ts < until_end``
    if until_day is not None:
        try:
            until_end = (until_day + datetime.timedelta(days=1)).isoformat()
        except OverflowError:  # 9999-12-31 的次日不存在
            raise BadFilter(f"until 日期太大了，没有它的次日：{until!r}") from None
    if before is not None and not 0 <= before <= MAX_ROW_ID:
        raise BadFilter(f"before 应是 0 到 {MAX_ROW_ID} 之间的行 id：{before!r}")

    defaulted_since = None
    if q and since_day is None:
        today = today or datetime.datetime.now(CST).date()
        since_day = today - datetime.timedelta(days=Q_DEFAULT_DAYS)
        defaulted_since = since_day.isoformat()

    where: list[str] = []
    params: list[Any] = []
    if actor:
        where.append("actor = ?")
        params.append(actor)
    action_part = _action_filter(actions, group)
    if action_part is not None:
        where.append(action_part[0])
        params += action_part[1]
    if since_day is not None:
        where.append("ts >= ?")
        params.append(since_day.isoformat())
    if until_end is not None:
        where.append("ts < ?")
        params.append(until_end)
    if q:
        where.append("detail LIKE ? ESCAPE '\\'")
        params.append(_like_literal(q))
    if before is not None:
        where.append("id < ?")
        params.append(before)

    size = max(1, min(int(limit), MAX_LIMIT))
    sql = "SELECT id, ts, actor, action, detail FROM audit"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"
    fetched = conn.execute(sql, [*params, size]).fetchall()

    rows = []
    for r in fetched:
        group_name, label = describe(r["action"])
        rows.append(
            {
                "id": r["id"],
                "ts": r["ts"],
                "actor": r["actor"],
                "action": r["action"],
                "label": label,
                "group": group_name,
                "detail": _detail(r["detail"]),
            }
        )
    return {
        "rows": rows,
        "next_before": rows[-1]["id"] if len(rows) == size else None,
        "defaulted_since": defaulted_since,
    }


def facets(conn: sqlite3.Connection) -> dict[str, Any]:
    """筛选下拉用的东西：分组 → 动作（整张词表，库里出现没出现都列）、可选的人、总行数与最早时间。

    库里出现过、词表外的动作并进「其他」（中文名就是原名）——不然选不到它们。
    「人」= ``user`` 表里的账号 + ``SYSTEM_ACTORS``，**不是**审计表里出现过的所有 actor：``login_failed`` 的 actor
    是填进用户名框的原文（可能是误填的密码，谁都能刷），列出来等于把它摆在管理员眼前。
    """
    groups: dict[str, list[dict[str, str]]] = {
        g: [{"action": a, "label": VOCAB[a][1]} for a in actions_in(g)] for g in GROUPS
    }
    seen = [r[0] for r in conn.execute("SELECT DISTINCT action FROM audit ORDER BY action")]
    groups[OTHER] += [{"action": a, "label": a} for a in seen if a not in VOCAB]
    total, earliest = conn.execute("SELECT COUNT(*), MIN(ts) FROM audit").fetchone()
    return {
        "groups": [{"group": g, "actions": acts} for g, acts in groups.items()],
        "actors": sorted({r[0] for r in conn.execute("SELECT username FROM user")} | set(SYSTEM_ACTORS)),
        "total": total,
        "earliest": earliest,
    }
