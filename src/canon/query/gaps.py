"""知识缺口的取数与处理。

三个来源，三种取法：

- **搜不到的词**（``kb_gap``，由 ``core/gap_log.py`` 落盘）：``list_gaps`` 打开清单时对每一行用
  **查看者自己的**可见范围现搜一遍复核——别人范围窄搜不到、但库里其实有的不算缺口，后来补上了的自动
  退场，查看者范围外的东西也不会因为复核而露出来。**返回里只有命中篇数，没有任何文档的名字、路径、
  摘要。**处理动作 ``dismiss`` / ``track`` / ``delete`` / ``clear_resolved`` 是写操作，只给管理端点用。
- **断链指向的不存在文档**：``missing_targets`` 把 ``health.broken_links`` 按目标名聚合，可见范围沿用它。
- **用户报的缺失**：``missing_reports`` 列 ``missing`` 类型、还没关闭、查看者能看见的贡献。

读函数（``list_gaps`` / ``missing_targets`` / ``missing_reports``）只有 SELECT，不开事务、不拿写锁。
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Any

from canon.core import gap_log
from canon.core.audit import now_iso
from canon.identity.access import Viewer
from canon.query.docs import visible_dirs
from canon.query.health import broken_links
from canon.query.search import Fts5SearchBackend
from canon.writeback import contributions

#: 一次最多复核（也是最多展示）这么多行：每行一次全文检索，几毫秒一条
RECHECK_MAX = 100
STATUSES = ("open", "dismissed", "tracked")
log = logging.getLogger("canon.gaps")

#: 忽略时的备注最多留这么多字
NOTE_MAX = 200
#: 复核时每行最多数到这么多篇命中
RECHECK_HITS = 20
#: 「用户报的缺失」一次最多给这么多条
REPORTS_MAX = 100

# 够格展示：出现过两次以上，或者出现在两个以上的日子里
_QUALIFIED = "(n >= 2 OR days >= 2)"
_ORDER = "ORDER BY days DESC, n DESC, last_at DESC, id DESC"


def _findable(backend: Fts5SearchBackend, dirs: frozenset[str] | None, kind: str, text: str) -> int:
    """这条词在这个范围里现在能搜到几篇（至多 ``RECHECK_HITS``）。检索抛任何异常都当作没搜到。

    ``query`` 行（整条查询）：搜到就算。``term`` 行（被丢掉的词）要更严：只有**整词命中**（``match == "all"``）
    才算——单独搜一个词，jieba 会把 3 字以上的词连同子词一起切出来，AND 打空后 ``_relax`` 把词本身丢掉、
    靠子词以 ``subset`` 命中，这时那个词其实**仍被丢掉**，不能判成「现在能搜到了」。
    判成已解决的话这类词永远不以缺口出现，「清掉已解决」还会把真缺口删了。不算命中时命中篇数记 0。
    """
    try:
        outcome = backend.search(text, dirs=dirs, limit=RECHECK_HITS)
        if kind == "term" and outcome.match != "all":
            return 0
        return len(outcome.hits)
    except Exception as exc:  # noqa: BLE001 —— 一行复核失败不能拖垮整份清单
        # 只记异常的类型名：搜索词（可能是误粘的敏感内容）与异常原文（可能带着搜索词）都不进日志
        log.debug("缺口复核的检索出错，当作没搜到：%s", type(exc).__name__)
        return 0


def _item(row: sqlite3.Row, hits: int) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "text": row["text"],
        "n": row["n"],
        "days": row["days"],
        "channels": [c for c in row["channels"].split(",") if c],
        "first_at": row["first_at"],
        "last_at": row["last_at"],
        "status": row["status"],
        "contribution_id": row["contribution_id"],
        "note": row["note"],
        "handled_by": row["handled_by"],
        "handled_at": row["handled_at"],
        "resolved": hits > 0,
        "hits": hits,
    }


def list_gaps(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    status: str = "open",
    show_all: bool = False,
) -> dict[str, Any]:
    """某个状态下的缺口行，``open`` 的带复核结果（``resolved`` / ``hits``）。

    ``open`` 默认只要够格的（``n >= 2`` 或 ``days >= 2``），``show_all`` 连单次的一起给。**这条过滤只管 ``open``**：
    ``dismissed`` / ``tracked`` 一律给全部——管理员从「显示全部」里忽略或转走的单次行，要能在各自的清单里找回来。
    按 ``days``、``n``、``last_at`` 倒序，至多 ``RECHECK_MAX`` 行：``total`` 是截断前的行数，``truncated`` 说有没有被截。
    非 ``open`` 的行不复核（``resolved`` 一律 False、``hits`` 一律 0）。
    """
    if status not in STATUSES:
        raise ValueError(f"status 只能是 {' / '.join(STATUSES)}")
    where = "status = ?" + (f" AND {_QUALIFIED}" if status == "open" and not show_all else "")
    total = conn.execute(f"SELECT COUNT(*) FROM kb_gap WHERE {where}", (status,)).fetchone()[0]
    rows = conn.execute(
        f"SELECT * FROM kb_gap WHERE {where} {_ORDER} LIMIT ?", (status, RECHECK_MAX)
    ).fetchall()
    if status == "open":
        backend, dirs = Fts5SearchBackend(conn), visible_dirs(conn, viewer)
        items = [_item(r, _findable(backend, dirs, r["kind"], r["text"])) for r in rows]
    else:
        items = [_item(r, 0) for r in rows]
    return {"status": status, "total": total, "truncated": total > RECHECK_MAX, "items": items}


def dismiss(conn: sqlite3.Connection, gap_id: int, *, actor: str, note: str = "") -> bool:
    """标 ``dismissed``，备注截 ``NOTE_MAX`` 字。行不存在返回 False。"""
    cur = conn.execute(
        "UPDATE kb_gap SET status = 'dismissed', note = ?, handled_by = ?, handled_at = ? WHERE id = ?",
        ((note or "")[:NOTE_MAX], actor, now_iso(), int(gap_id)),
    )
    return cur.rowcount > 0


def track(conn: sqlite3.Connection, viewer: Viewer, gap_id: int, contribution_id: int) -> bool:
    """转成贡献：标 ``tracked`` 并链到那条贡献。

    行不存在返回 False（先判，不管贡献）；贡献不存在、或查看者看不见（``contributions.can_see``）
    抛 ``ValueError``，文案同贡献详情的「不存在或不在可见范围内」，不区分是哪一种。
    """
    if conn.execute("SELECT 1 FROM kb_gap WHERE id = ?", (int(gap_id),)).fetchone() is None:
        return False
    found = contributions.get(conn, contribution_id)
    if found is None or not contributions.can_see(viewer, found):
        raise ValueError(contributions.NOT_FOUND)
    cur = conn.execute(
        "UPDATE kb_gap SET status = 'tracked', contribution_id = ?, handled_by = ?, handled_at = ? "
        "WHERE id = ?",
        (found.id, viewer.user_id, now_iso(), int(gap_id)),
    )
    return cur.rowcount > 0


def delete(conn: sqlite3.Connection, gap_id: int) -> bool:
    """直接删掉这一行（误粘的敏感内容用它）。行不存在返回 False。

    连 ``gap_log`` 缓冲里还没落盘的同一个词一起忘掉，不然下一次落盘会把行再建出来。先忘、再删：
    先删的话，两步之间落盘一轮就会把行重建，``forget`` 却已经晚了。正在落盘的那一批（快照已换出缓冲、
    还在等写锁）``forget`` 在缓冲里找不到，由 ``gap_log`` 的墓碑拦住。
    """
    row = conn.execute("SELECT kind, text FROM kb_gap WHERE id = ?", (int(gap_id),)).fetchone()
    if row is None:
        return False
    gap_log.forget(row["kind"], row["text"])
    return conn.execute("DELETE FROM kb_gap WHERE id = ?", (int(gap_id),)).rowcount > 0


def clear_resolved(conn: sqlite3.Connection, viewer: Viewer) -> int:
    """把「现在能搜到了」的 ``open`` 行整批删掉，返回删了几行。

    复核的批次与 ``list_gaps(show_all=True)`` 是同一批（连单次的、同样至多 ``RECHECK_MAX`` 行），
    用查看者自己的范围，「已解决」的口径同 ``list_gaps``（词条要整词命中）。删的时候再卡一次
    ``status = 'open'``：复核到删除之间被别人忽略 / 转走的行不动。

    和 ``delete`` 一样，对**真要删**的每一行先 ``gap_log.forget`` 再删：缓冲里还没落盘的同一个词留着，
    下一轮落盘会把刚删的行再建出来。被别人忽略 / 转走而没删的行不忘，它缓冲里的计数照常并进去。
    """
    resolved = [i["id"] for i in list_gaps(conn, viewer, status="open", show_all=True)["items"] if i["resolved"]]
    if not resolved:
        return 0
    marks = ", ".join("?" * len(resolved))
    for row in conn.execute(f"SELECT kind, text FROM kb_gap WHERE status = 'open' AND id IN ({marks})", resolved):
        gap_log.forget(row["kind"], row["text"])
    return conn.execute(
        f"DELETE FROM kb_gap WHERE status = 'open' AND id IN ({marks})", resolved
    ).rowcount


def _target_key(raw: str) -> str:
    """断链目标的聚合键：去掉 ``#`` 之后的部分、去掉结尾的 ``.md``、去首尾空白。"""
    key = raw.split("#", 1)[0].strip()
    if key.endswith(".md"):
        key = key[:-3].strip()
    return key


def missing_targets(
    conn: sqlite3.Connection, viewer: Viewer, *, sources_per_target: int = 5
) -> list[dict[str, Any]]:
    """被引用的不存在文档：``broken_links`` 按目标聚合。

    ``count`` 是链到它的**不同来源文档**数（同一篇里链两次只算一篇），``sources`` 是按路径排序的
    前几篇来源。按 ``count`` 降、``target`` 升排序；空键（只有锚点、全是空白）跳过。
    可见范围就是 ``broken_links`` 自己的收口：看不见来源文档的人，那一条断链根本不在它的结果里。
    """
    grouped: dict[str, dict[str, str]] = {}
    for row in broken_links(conn, viewer):
        key = _target_key(row.target_raw)
        if key:
            grouped.setdefault(key, {})[row.src_path] = row.src_title
    out = [
        {
            "target": key,
            "count": len(sources),
            "sources": [{"path": p, "title": sources[p]} for p in sorted(sources)[:sources_per_target]],
        }
        for key, sources in grouped.items()
    ]
    out.sort(key=lambda item: (-item["count"], item["target"]))
    return out


def missing_reports(conn: sqlite3.Connection, viewer: Viewer) -> list[dict[str, Any]]:
    """用户报的缺失：``missing`` 类型、状态还开着（``OPEN``）、查看者能看见的贡献，新的在前，至多 100 条。"""
    marks = ", ".join("?" * len(contributions.OPEN))
    ids = [
        r["id"]
        for r in conn.execute(
            f"SELECT id FROM contribution WHERE type = 'missing' AND status IN ({marks}) ORDER BY id DESC",
            contributions.OPEN,
        )
    ]
    out: list[dict[str, Any]] = []
    for cid in ids:
        c = contributions.get(conn, cid)
        if c is None or not contributions.can_see(viewer, c):
            continue
        out.append(contributions.item(c, mine=(c.author == viewer.user_id)))
        if len(out) >= REPORTS_MAX:
            break
    return out
