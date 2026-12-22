"""首页看板的聚合取数。只读，不写。

看板是**全库概览**，因此也是最容易把使用者看不到的目录名、标签名、服务名漏
出去的地方。规矩只有一条：每个函数都从 ``scope_clause`` 取 WHERE 片段，
**绝不在这里自己拼可见范围**——那道判定全库只有 ``query.docs.scope_clause``
一处。

``dir_term`` 特意带了 dir / zone / visibility 三列，就是为了让同一个
``scope_clause`` 能原样套上去，不必为词云破例。
"""

from __future__ import annotations

import collections
import datetime
import sqlite3
from typing import Any

from canon.identity.access import Viewer
from canon.query.docs import scope_clause
from canon.query.services import public_service_sql

_OVERVIEW_KEYS = ("docs", "services", "routes", "tables", "links", "tags")

#: 出现在过半可见文档里的词是背景噪音，不进云。停用词表挡不住的那一类
#: （比如某个库里人人都写的产品名）靠它兜。
_DF_CEILING = 0.5


def overview(conn: sqlite3.Connection, *, viewer: Viewer) -> dict[str, int]:
    """统计卡片行的六个数。"""
    scope = scope_clause(conn, viewer)
    if scope is None:
        return dict.fromkeys(_OVERVIEW_KEYS, 0)
    clause, params = scope

    def count(sql: str) -> int:
        return conn.execute(sql, params).fetchone()[0]

    return {
        "docs": count(f"SELECT count(*) FROM doc d WHERE {clause}"),
        "services": count(
            "SELECT count(DISTINCT se.service) FROM service_edge se "
            f"JOIN doc d ON d.id = se.doc WHERE {clause} AND {public_service_sql('se.service')}"
        ),
        "routes": count(
            f"SELECT count(*) FROM api_route r JOIN doc d ON d.id = r.doc WHERE {clause}"
        ),
        "tables": count(
            f"SELECT count(*) FROM db_table t JOIN doc d ON d.id = t.doc WHERE {clause}"
        ),
        "links": count(
            f"SELECT count(*) FROM link l JOIN doc d ON d.id = l.src_doc WHERE {clause}"
        ),
        "tags": count(
            "SELECT count(DISTINCT dt.tag) FROM doc_tag dt "
            f"JOIN doc d ON d.id = dt.doc WHERE {clause}"
        ),
    }


def term_cloud(
    conn: sqlite3.Connection, *, viewer: Viewer, limit: int = 60
) -> list[dict[str, Any]]:
    """主题词云。**统计推断**，不是确定性抽取的实体——界面上要标出来。

    ``dir_term`` 只保证**目录内部**的大小写归并（``CRM``/``crm``/``Crm`` 在
    一个目录里已经合成一行）；不同目录完全可能各自选了不同的书写形式。跨目录聚合若直接按原始 ``term`` 分
    组，这个词会重新裂成好几行，词云首屏把同一个词画成好几块。所以这里再按
    ``term.lower()`` 归并一次；``docs``（文档频次）同样按归并后的键求和，展
    示形式取该词各书写形式里**加权（按 n）最高**的那个。
    """
    scope = scope_clause(conn, viewer, alias="t")
    if scope is None:
        return []
    clause, params = scope
    ceiling = max(1, int(overview(conn, viewer=viewer)["docs"] * _DF_CEILING))
    rows = conn.execute(
        f"SELECT t.term, t.n, t.docs FROM dir_term t WHERE {clause}", params
    ).fetchall()

    weight: collections.Counter[str] = collections.Counter()
    doc_freq: collections.Counter[str] = collections.Counter()
    spellings: dict[str, collections.Counter[str]] = collections.defaultdict(
        collections.Counter
    )
    for r in rows:
        key = r["term"].lower()
        weight[key] += r["n"]
        doc_freq[key] += r["docs"]
        spellings[key][r["term"]] += r["n"]

    # 排序与书写形式的选取都不能靠 Counter 的插入顺序（=SQLite 行返回顺序）兜
    # 底——那不是确定性排序，是"恰好这次这样"。平票一律按字典序，与文件里其余
    # 聚合（``ORDER BY n DESC, name``）的兜底规则保持一致。
    out = [
        {
            "term": min(spellings[key].items(), key=lambda kv: (-kv[1], kv[0]))[0],
            "weight": n,
        }
        for key, n in sorted(weight.items(), key=lambda kv: (-kv[1], kv[0]))
        if doc_freq[key] <= ceiling
    ]
    return out[:limit]


def tag_distribution(
    conn: sqlite3.Connection, *, viewer: Viewer, limit: int = 8
) -> dict[str, list[dict[str, Any]]]:
    """环形图的两层：内环 zone、外环 tag。尾巴折成「其他」，图例才看得下。"""
    scope = scope_clause(conn, viewer)
    if scope is None:
        return {"zones": [], "tags": []}
    clause, params = scope
    zones = [
        {"name": r["zone"], "count": r["n"]}
        for r in conn.execute(
            f"SELECT d.zone, count(*) AS n FROM doc d WHERE {clause} "
            "GROUP BY d.zone ORDER BY n DESC, d.zone",
            params,
        )
    ]
    rows = conn.execute(
        "SELECT dt.tag, count(*) AS n FROM doc_tag dt JOIN doc d ON d.id = dt.doc "
        f"WHERE {clause} GROUP BY dt.tag ORDER BY n DESC, dt.tag",
        params,
    ).fetchall()
    tags = [{"name": r["tag"], "count": r["n"]} for r in rows[:limit]]
    rest = sum(r["n"] for r in rows[limit:])
    if rest:
        tags.append({"name": "其他", "count": rest})
    return {"zones": zones, "tags": tags}


def _route_segment(full_path: str) -> str:
    """接口按一级路径段聚合：``/customer/list`` → ``/customer``。"""
    head = full_path.strip("/").split("/", 1)[0]
    return f"/{head}" if head else "/"


def top_entities(
    conn: sqlite3.Connection, *, viewer: Viewer, limit: int = 10
) -> dict[str, list[dict[str, Any]]]:
    """高频实体榜。三类**全部来自确定性抽取**，不从散文猜。"""
    scope = scope_clause(conn, viewer)
    if scope is None:
        return {"service": [], "route": [], "table": []}
    clause, params = scope

    services = [
        {"name": r["name"], "count": r["n"]}
        for r in conn.execute(
            "SELECT se.service AS name, count(DISTINCT d.id) AS n FROM service_edge se "
            f"JOIN doc d ON d.id = se.doc WHERE {clause} AND {public_service_sql('se.service')} "
            "GROUP BY se.service ORDER BY n DESC, name LIMIT ?",
            [*params, limit],
        )
    ]
    tables = [
        {"name": r["name"], "count": r["n"]}
        for r in conn.execute(
            "SELECT t.table_name AS name, count(DISTINCT d.id) AS n FROM db_table t "
            f"JOIN doc d ON d.id = t.doc WHERE {clause} "
            "GROUP BY t.table_name ORDER BY n DESC, name LIMIT ?",
            [*params, limit],
        )
    ]
    # 一级路径段的切分在 SQL 里写不干净，取回来在 Python 里归并
    counter: collections.Counter[str] = collections.Counter()
    for r in conn.execute(
        f"SELECT r.full_path FROM api_route r JOIN doc d ON d.id = r.doc WHERE {clause}",
        params,
    ):
        counter[_route_segment(r["full_path"])] += 1
    routes = [
        {"name": name, "count": n}
        for name, n in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    ]
    return {"service": services, "route": routes, "table": tables}


def week_start(iso_ts: str) -> str:
    """把 ISO 时间戳落到所在周的周一（``YYYY-MM-DD``）。

    对格式错误的输入严格抛 ``ValueError``——它是纯函数，有自己的单测；脏数据的
    容错是调用方（``activity_timeline``）的职责，不是这里的。
    """
    day = datetime.date.fromisoformat(iso_ts[:10])
    return (day - datetime.timedelta(days=day.weekday())).isoformat()


def _safe_week_start(iso_ts: str | None) -> str | None:
    """``week_start`` 的容错外壳：空值或解析失败一律当作"这篇不计入"跳过。

    看板是九块聚合挤在同一个请求里，一行脏时间戳（git 历史里没有的文件走
    mtime 兜底，格式不保证同源）不该让整块首页
    500——宁可这一篇不出现在时间线里，也不能拖累其余聚合。
    """
    if not iso_ts:
        return None
    try:
        return week_start(iso_ts)
    except ValueError:
        return None


def activity_timeline(
    conn: sqlite3.Connection,
    *,
    viewer: Viewer,
    weeks: int = 26,
    today: datetime.date | None = None,
) -> list[dict[str, Any]]:
    """按周分桶的新增与更新。

    ``changed`` 数的是「最后一次改动落在该周」的文档数，且**跳过与新增同周的**
    ——否则每篇新文档都会在同一根柱子上被计两次，看着像凭空多出一倍工作量。
    """
    scope = scope_clause(conn, viewer)
    if scope is None:
        return []
    clause, params = scope
    today = today or datetime.date.today()
    start = today - datetime.timedelta(days=today.weekday() + 7 * (weeks - 1))
    buckets: dict[str, list[int]] = {
        (start + datetime.timedelta(days=7 * i)).isoformat(): [0, 0] for i in range(weeks)
    }
    for r in conn.execute(
        f"SELECT d.created_at, d.git_updated_at FROM doc d WHERE {clause}", params
    ):
        created = _safe_week_start(r["created_at"])
        updated = _safe_week_start(r["git_updated_at"])
        if created is not None and created in buckets:
            buckets[created][0] += 1
        if updated is not None and updated in buckets and updated != created:
            buckets[updated][1] += 1
    return [
        {"week": week, "added": added, "changed": changed}
        for week, (added, changed) in sorted(buckets.items())
    ]
