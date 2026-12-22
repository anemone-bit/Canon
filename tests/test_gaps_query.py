"""知识缺口·清单与复核、四个处理动作、断链按目标聚合、用户报的缺失（query/gaps.py）。

``kb_gap`` 的行用 SQL 直接插；复核要搜真的库，所以用 mini_kb 全量索引好的连接（``indexed_mini``）。
动到贡献的（``track``、``missing_reports``）用写回夹具 ``wb``：真 git 工作副本 + 真贡献。
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3

import pytest

from canon.core import gap_log
from canon.core.audit import now_iso
from canon.core.db import connect
from canon.identity.access import Viewer, set_role_write_scopes, viewer_for, viewer_from_db
from canon.identity.users import create_user
from canon.parse.tokenizer import tokenize
from canon.query import gaps
from canon.query.search import Fts5SearchBackend
from canon.writeback import contributions as C

ADMIN = viewer_for("boss", ("admin",))
#: mini_kb 里确实有的词（crm-Customer.md 的标题）
FINDABLE = "CustomerController"
#: mini_kb 里没有的词
NOWHERE = "zzqxjv"


def _gap(
    conn,
    text,
    *,
    kind="query",
    n=1,
    days=1,
    channels="网页",
    status="open",
    last_at="2026-11-10T09:00:00+08:00",
    first_at="2026-11-01T09:00:00+08:00",
    contribution_id=None,
    note=None,
    handled_by=None,
    handled_at=None,
) -> int:
    cur = conn.execute(
        "INSERT INTO kb_gap (kind, text, n, days, channels, first_at, last_at, status, contribution_id, "
        "note, handled_by, handled_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (kind, text, n, days, channels, first_at, last_at, status, contribution_id, note, handled_by, handled_at),
    )
    return int(cur.lastrowid)


def _add_doc(conn, path, *, title, body, basename=None) -> int:
    """往索引里直接塞一篇（含全文索引）：``dir`` 取 path 的目录。"""
    directory = path.rsplit("/", 1)[0] if "/" in path else "."
    name = basename or path.rsplit("/", 1)[-1][:-3]
    cur = conn.execute(
        "INSERT INTO doc (path, basename, title, zone, dir, body) VALUES (?,?,?,?,?,?)",
        (path, name, title, "program", directory, body),
    )
    conn.execute(
        "INSERT INTO doc_fts (rowid, title, body) VALUES (?,?,?)",
        (cur.lastrowid, tokenize(title), tokenize(body)),
    )
    return int(cur.lastrowid)


def _doc_id(conn, path) -> int:
    return conn.execute("SELECT id FROM doc WHERE path = ?", (path,)).fetchone()["id"]


def _link(conn, src_path, raw, *, line=1):
    conn.execute(
        "INSERT INTO link (src_doc, target_raw, form, line) VALUES (?, ?, 'bare', ?)",
        (_doc_id(conn, src_path), raw, line),
    )


def _row(out, text):
    return next(i for i in out["items"] if i["text"] == text)


# ── list_gaps：够格、排序、截断 ────────────────────────────────────


def test_default_hides_singletons_and_show_all_reveals(indexed_mini):
    conn, _ = indexed_mini
    _gap(conn, "一次的", n=1, days=1)
    _gap(conn, "两次同天", n=2, days=1)
    _gap(conn, "两天各一次", n=2, days=2)
    _gap(conn, "天数够次数不够", n=1, days=2)  # days >= 2 也算够格

    default = gaps.list_gaps(conn, ADMIN)
    assert {i["text"] for i in default["items"]} == {"两次同天", "两天各一次", "天数够次数不够"}
    assert default["total"] == 3 and default["truncated"] is False and default["status"] == "open"

    everything = gaps.list_gaps(conn, ADMIN, show_all=True)
    assert {i["text"] for i in everything["items"]} == {"一次的", "两次同天", "两天各一次", "天数够次数不够"}
    assert everything["total"] == 4


def test_item_shape(indexed_mini):
    conn, _ = indexed_mini
    gid = _gap(
        conn, "退款 对账", n=5, days=3, channels="网页,mcp",
        first_at="2026-11-01T09:00:00+08:00", last_at="2026-11-10T09:00:00+08:00",
    )
    out = gaps.list_gaps(conn, ADMIN)
    assert out == {
        "status": "open",
        "total": 1,
        "truncated": False,
        "items": [
            {
                "id": gid, "kind": "query", "text": "退款 对账", "n": 5, "days": 3, "channels": ["网页", "mcp"],
                "first_at": "2026-11-01T09:00:00+08:00", "last_at": "2026-11-10T09:00:00+08:00",
                "status": "open", "contribution_id": None, "note": None, "handled_by": None, "handled_at": None,
                "resolved": False, "hits": 0,
            }
        ],
    }
    # 渠道为空串 → 空列表，不是 [""]
    _gap(conn, "没渠道", n=2, days=2, channels="")
    assert _row(gaps.list_gaps(conn, ADMIN), "没渠道")["channels"] == []


def test_sorted_by_days_then_n(indexed_mini):
    conn, _ = indexed_mini
    _gap(conn, "d2n9", n=9, days=2)
    _gap(conn, "d3n4", n=4, days=3)
    _gap(conn, "d3n7", n=7, days=3)
    _gap(conn, "d2n9-newer", n=9, days=2, last_at="2026-11-11T09:00:00+08:00")
    _gap(conn, "d5n2", n=2, days=5)

    texts = [i["text"] for i in gaps.list_gaps(conn, ADMIN)["items"]]
    # days 降 → n 降 → last_at 降（同 days 同 n，较新的在前）
    assert texts == ["d5n2", "d3n7", "d3n4", "d2n9-newer", "d2n9"]


def test_list_picks_the_requested_status(indexed_mini):
    conn, _ = indexed_mini
    _gap(conn, "开着的", n=3, days=3)
    _gap(conn, "忽略了的", n=3, days=3, status="dismissed", note="别的系统的词", handled_by="boss",
         handled_at="2026-11-11T10:00:00+08:00")
    _gap(conn, "已转的", n=3, days=3, status="tracked", contribution_id=7, handled_by="boss",
         handled_at="2026-11-11T10:00:00+08:00")

    assert [i["text"] for i in gaps.list_gaps(conn, ADMIN, status="open")["items"]] == ["开着的"]
    dismissed = gaps.list_gaps(conn, ADMIN, status="dismissed")
    assert [(i["text"], i["note"], i["handled_by"]) for i in dismissed["items"]] == [("忽略了的", "别的系统的词", "boss")]
    tracked = gaps.list_gaps(conn, ADMIN, status="tracked")
    assert [(i["text"], i["contribution_id"]) for i in tracked["items"]] == [("已转的", 7)]
    with pytest.raises(ValueError):
        gaps.list_gaps(conn, ADMIN, status="bogus")


def test_the_qualifying_filter_applies_only_to_open_rows(indexed_mini):
    """忽略 / 转成贡献的行，不管当初够不够格都要能在各自的清单里找到（否则从「显示全部」里处理的单次行就丢了）。"""
    conn, _ = indexed_mini
    _gap(conn, "开着的单次", n=1, days=1)
    _gap(conn, "忽略的单次", n=1, days=1, status="dismissed", note="x", handled_by="boss")
    _gap(conn, "转走的单次", n=1, days=1, status="tracked", contribution_id=3, handled_by="boss")

    assert gaps.list_gaps(conn, ADMIN)["items"] == []  # open 照旧：单次的默认不展示
    assert [i["text"] for i in gaps.list_gaps(conn, ADMIN, show_all=True)["items"]] == ["开着的单次"]
    for status, text in (("dismissed", "忽略的单次"), ("tracked", "转走的单次")):
        for show_all in (False, True):
            out = gaps.list_gaps(conn, ADMIN, status=status, show_all=show_all)
            assert [i["text"] for i in out["items"]] == [text], (status, show_all)
            assert out["total"] == 1 and out["truncated"] is False


def test_dismissed_and_tracked_lists_are_still_sorted_and_capped(indexed_mini, monkeypatch):
    conn, _ = indexed_mini
    monkeypatch.setattr(gaps, "RECHECK_MAX", 2)
    for status in ("dismissed", "tracked"):
        for i in range(4):  # 都是单次的：不靠「够格」过滤也要排好序、截断
            _gap(conn, f"{status}-{i}", n=1, days=1 + i, status=status)

        out = gaps.list_gaps(conn, ADMIN, status=status)
        assert [i["text"] for i in out["items"]] == [f"{status}-3", f"{status}-2"]
        assert out["total"] == 4 and out["truncated"] is True
        assert all(i["resolved"] is False and i["hits"] == 0 for i in out["items"])


def test_truncated_at_recheck_max(indexed_mini, monkeypatch):
    conn, _ = indexed_mini
    monkeypatch.setattr(gaps, "RECHECK_MAX", 2)
    for i in range(5):
        _gap(conn, f"词{i}", n=2, days=i + 1)

    out = gaps.list_gaps(conn, ADMIN)
    assert [i["text"] for i in out["items"]] == ["词4", "词3"]  # 排序靠前的留下
    assert out["total"] == 5 and out["truncated"] is True

    none = gaps.list_gaps(conn, ADMIN, show_all=True, status="dismissed")  # 没有这个状态的行
    assert none["total"] == 0 and none["truncated"] is False and none["items"] == []

    conn.execute("DELETE FROM kb_gap WHERE text IN ('词0', '词1', '词2')")
    out = gaps.list_gaps(conn, ADMIN)
    assert out["total"] == 2 and out["truncated"] is False  # 刚好等于上限：没被截


def test_the_default_recheck_max_is_100():
    assert gaps.RECHECK_MAX == 100
    assert gaps.STATUSES == ("open", "dismissed", "tracked")


# ── 复核 ──────────────────────────────────────────────────────────


def test_recheck_marks_resolved_when_viewer_can_find_it(indexed_mini):
    conn, _ = indexed_mini
    _gap(conn, FINDABLE, n=3, days=3)
    _gap(conn, NOWHERE, n=3, days=3)

    out = gaps.list_gaps(conn, ADMIN)
    found, lost = _row(out, FINDABLE), _row(out, NOWHERE)
    assert found["resolved"] is True and found["hits"] > 0
    assert lost["resolved"] is False and lost["hits"] == 0


def test_recheck_counts_hits_at_most_twenty(indexed_mini):
    conn, _ = indexed_mini
    for i in range(25):
        _add_doc(conn, f"program/apis/crm/bulk-{i:02d}.md", title=f"bulkmarker {i}", body="bulkmarker 的正文")
    _gap(conn, "bulkmarker", n=3, days=3)

    item = _row(gaps.list_gaps(conn, ADMIN), "bulkmarker")
    assert item["resolved"] is True and item["hits"] == 20


def test_a_term_row_whose_word_is_still_dropped_is_not_resolved(indexed_mini):
    """词条复核：这个词单独搜，AND 打空、被 ``_relax`` 当元凶丢掉、靠子词以 subset 命中——那个词仍被丢掉，仍是缺口。

    库里只有一篇含「结算周期」的，没有任何一篇含「周期表」：jieba 把「周期表」切成「周期」「周期表」，
    「周期表」DF 为 0 先被丢，「周期」命中。不能因此判成「现在能搜到了」，否则这类词永远不以缺口出现、
    还会被「清掉已解决」删掉。
    """
    conn, _ = indexed_mini
    _add_doc(conn, "program/apis/crm/settle-cycle.md", title="结算周期说明", body="结算周期 每月一号开始")
    probe = Fts5SearchBackend(conn).search("周期表", limit=20)
    assert probe.hits and probe.match == "subset" and probe.dropped == ("周期表",), "前提：这个词确实是靠丢词才搜到的"
    gid = _gap(conn, "周期表", kind="term", n=3, days=3)

    item = _row(gaps.list_gaps(conn, ADMIN), "周期表")
    assert item["resolved"] is False and item["hits"] == 0

    assert gaps.clear_resolved(conn, ADMIN) == 0
    assert conn.execute("SELECT 1 FROM kb_gap WHERE id = ?", (gid,)).fetchone() is not None


def test_a_term_row_whose_whole_word_now_exists_is_resolved(indexed_mini):
    conn, _ = indexed_mini
    _add_doc(conn, "program/apis/crm/periodic.md", title="周期表说明", body="周期表 列出每个结算周期")
    gid = _gap(conn, "周期表", kind="term", n=3, days=3)

    item = _row(gaps.list_gaps(conn, ADMIN), "周期表")
    assert item["resolved"] is True and item["hits"] == 1

    assert gaps.clear_resolved(conn, ADMIN) == 1
    assert conn.execute("SELECT 1 FROM kb_gap WHERE id = ?", (gid,)).fetchone() is None


def test_a_query_row_is_still_resolved_by_any_hit(indexed_mini):
    """整条查询的行保持原口径：搜得到（哪怕是丢了词才搜到的）就算现在能搜到——词条才要求「整词」。"""
    conn, _ = indexed_mini
    _add_doc(conn, "program/apis/crm/settle-cycle.md", title="结算周期说明", body="结算周期 每月一号开始")
    _gap(conn, "周期表", kind="query", n=3, days=3)

    item = _row(gaps.list_gaps(conn, ADMIN), "周期表")
    assert item["resolved"] is True and item["hits"] == 1


@pytest.mark.parametrize(
    "narrow",
    [
        pytest.param(lambda: dataclasses.replace(ADMIN, dir_allowlist=frozenset({"program/apis/crm"})), id="allowlist"),
        pytest.param(
            lambda: Viewer(user_id="x", roles=("custom",), scopes=(("custom", (("program/apis", True),)),)),
            id="narrow-role-rule",
        ),
    ],
)
def test_recheck_uses_viewers_own_scope(indexed_mini, narrow):
    """词只在 program/databases 的一篇里；看不见那个目录的人复核出来仍是缺口，返回里没有那篇的任何信息。"""
    conn, _ = indexed_mini
    _add_doc(
        conn,
        "program/databases/hidden-plan.md",
        title="隐藏计划标题Qz",
        body="秘密计划关键词zzsecretword 只写在这一篇里",
    )
    _gap(conn, "zzsecretword", n=3, days=3)

    seen_by_admin = _row(gaps.list_gaps(conn, ADMIN), "zzsecretword")
    assert seen_by_admin["resolved"] is True and seen_by_admin["hits"] == 1

    out = gaps.list_gaps(conn, narrow())
    item = _row(out, "zzsecretword")
    assert item["resolved"] is False and item["hits"] == 0
    blob = json.dumps(out, ensure_ascii=False)
    for leak in ("hidden-plan", "隐藏计划标题Qz", "program/databases", "秘密计划", "只写在这一篇里"):
        assert leak not in blob, f"返回里漏了那篇文档的信息：{leak}"


def test_the_response_never_carries_document_details(indexed_mini):
    conn, _ = indexed_mini
    _gap(conn, FINDABLE, n=3, days=3)
    blob = json.dumps(gaps.list_gaps(conn, ADMIN), ensure_ascii=False)
    for leak in ("crm-Customer", "program/apis", "snippet", "basename", "title"):
        assert leak not in blob


def test_an_empty_scope_viewer_finds_nothing(indexed_mini):
    conn, _ = indexed_mini
    _gap(conn, FINDABLE, n=3, days=3)
    nothing = dataclasses.replace(ADMIN, dir_allowlist=frozenset())
    item = _row(gaps.list_gaps(conn, nothing), FINDABLE)
    assert item["resolved"] is False and item["hits"] == 0


@pytest.mark.parametrize("text", ['"unbalanced', "a AND", "*", "NEAR(", "foo OR", '""', "(((", "-"])
def test_recheck_survives_fts_syntax_characters(indexed_mini, text):
    conn, _ = indexed_mini
    _gap(conn, text, n=3, days=3)

    out = gaps.list_gaps(conn, ADMIN)  # 不抛
    item = _row(out, text)
    assert item["resolved"] is False and item["hits"] == 0


def test_a_search_that_raises_counts_as_not_found(indexed_mini, monkeypatch):
    conn, _ = indexed_mini
    _gap(conn, FINDABLE, n=3, days=3)

    def boom(self, *a, **kw):
        raise RuntimeError("索引坏了")

    monkeypatch.setattr(Fts5SearchBackend, "search", boom)
    item = _row(gaps.list_gaps(conn, ADMIN), FINDABLE)
    assert item["resolved"] is False and item["hits"] == 0


def test_non_open_rows_are_not_rechecked(indexed_mini, monkeypatch):
    conn, _ = indexed_mini
    _gap(conn, FINDABLE, n=3, days=3, status="dismissed")
    _gap(conn, "CustomerController tracked", n=3, days=3, status="tracked", contribution_id=1)
    calls = []
    real = Fts5SearchBackend.search

    def counting(self, *a, **kw):
        calls.append(a)
        return real(self, *a, **kw)

    monkeypatch.setattr(Fts5SearchBackend, "search", counting)
    for status in ("dismissed", "tracked"):
        for item in gaps.list_gaps(conn, ADMIN, status=status)["items"]:
            assert item["resolved"] is False and item["hits"] == 0
    assert calls == []


def test_recheck_searches_the_row_text_with_limit_twenty_over_the_viewers_dirs(indexed_mini, monkeypatch):
    from canon.query.docs import visible_dirs

    conn, _ = indexed_mini
    _gap(conn, "查什么", n=3, days=3)
    narrow = dataclasses.replace(ADMIN, dir_allowlist=frozenset({"program/pages"}))
    seen = []
    real = Fts5SearchBackend.search

    def spy(self, query=None, **kw):
        seen.append((query, kw.get("dirs"), kw.get("limit")))
        return real(self, query, **kw)

    monkeypatch.setattr(Fts5SearchBackend, "search", spy)
    gaps.list_gaps(conn, narrow)
    assert seen == [("查什么", visible_dirs(conn, narrow), 20)]


# ── 四个动作 ──────────────────────────────────────────────────────


def test_dismiss_track_delete(kb):
    conn = kb.conn
    a, b, c = _gap(conn, "要忽略", n=3, days=3), _gap(conn, "要转", n=3, days=3), _gap(conn, "要删", n=3, days=3)

    assert gaps.dismiss(conn, a, actor="boss", note="这是别的系统的词") is True
    row = conn.execute("SELECT * FROM kb_gap WHERE id = ?", (a,)).fetchone()
    assert (row["status"], row["note"], row["handled_by"]) == ("dismissed", "这是别的系统的词", "boss")
    assert row["handled_at"] and row["handled_at"].endswith("+08:00")
    assert row["contribution_id"] is None
    assert gaps.dismiss(conn, 9999, actor="boss") is False

    missing = _submit_missing(kb)
    assert gaps.track(conn, ADMIN, b, missing.id) is True
    row = conn.execute("SELECT * FROM kb_gap WHERE id = ?", (b,)).fetchone()
    assert (row["status"], row["contribution_id"], row["handled_by"]) == ("tracked", missing.id, "boss")
    assert row["handled_at"]
    assert gaps.track(conn, ADMIN, 9999, missing.id) is False

    assert gaps.delete(conn, c) is True
    assert conn.execute("SELECT 1 FROM kb_gap WHERE id = ?", (c,)).fetchone() is None
    assert gaps.delete(conn, c) is False
    # 另外两行没被牵连
    assert {r["id"] for r in conn.execute("SELECT id FROM kb_gap")} == {a, b}


def test_dismiss_truncates_the_note_to_200_chars(indexed_mini):
    conn, _ = indexed_mini
    gid = _gap(conn, "长备注", n=3, days=3)
    assert gaps.dismiss(conn, gid, actor="boss", note="字" * 500) is True
    assert conn.execute("SELECT note FROM kb_gap WHERE id = ?", (gid,)).fetchone()["note"] == "字" * 200
    # 没给备注：存空串，不是 None（与默认参数一致）
    other = _gap(conn, "没备注", n=3, days=3)
    gaps.dismiss(conn, other, actor="boss")
    assert conn.execute("SELECT note FROM kb_gap WHERE id = ?", (other,)).fetchone()["note"] == ""


def test_dismissed_rows_leave_the_open_list_and_come_back_under_their_status(indexed_mini):
    conn, _ = indexed_mini
    gid = _gap(conn, "忽略它", n=3, days=3)
    gaps.dismiss(conn, gid, actor="boss", note="x")
    assert gaps.list_gaps(conn, ADMIN)["items"] == []
    assert [i["id"] for i in gaps.list_gaps(conn, ADMIN, status="dismissed")["items"]] == [gid]


def test_delete_also_forgets_the_unflushed_buffer_entry(indexed_mini):
    """删除就是为了抹掉误粘的敏感内容：缓冲里还没落盘的那份不能让下一次 flush 把行再建出来。"""
    conn, _ = indexed_mini
    miss = dict(query="手机号 13800000000", count=0, match="all", dropped=(), channel="网页")
    gap_log.observe(user="amy", **miss)
    assert gap_log.flush(conn) == 1
    gid = conn.execute("SELECT id FROM kb_gap WHERE text = '手机号 13800000000'").fetchone()["id"]
    gap_log.observe(user="bob", **miss)  # 另一个人又搜了一次：现在只在缓冲里
    gap_log.observe(user="bob", query="无关的词", count=0, match="all", dropped=(), channel="网页")
    assert gap_log.pending() == 2

    assert gaps.delete(conn, gid) is True

    assert gap_log.pending() == 1  # 只忘了被删的那条，别的词不受牵连
    gap_log.flush(conn)
    assert [r["text"] for r in conn.execute("SELECT text FROM kb_gap")] == ["无关的词"]


def test_deleting_a_term_row_forgets_the_term_not_the_query_with_the_same_text(indexed_mini):
    conn, _ = indexed_mini
    gap_log.observe(user="amy", query="同名词", count=0, match="all", dropped=(), channel="网页")
    gap_log.observe(user="amy", query="别的 同名词", count=2, match="subset", dropped=("同名词",), channel="网页")
    gap_log.flush(conn)
    term = conn.execute("SELECT id FROM kb_gap WHERE kind = 'term'").fetchone()["id"]
    gap_log.observe(user="bob", query="同名词", count=0, match="all", dropped=(), channel="网页")
    gap_log.observe(user="bob", query="别的 同名词", count=2, match="subset", dropped=("同名词",), channel="网页")

    gaps.delete(conn, term)
    gap_log.flush(conn)

    rows = {(r["kind"], r["text"]): r["n"] for r in conn.execute("SELECT * FROM kb_gap")}
    assert rows == {("query", "同名词"): 2}  # term 行没回来；query 行的缓冲照常并进去


def test_delete_during_a_flush_that_has_the_batch_out_is_not_undone(indexed_mini, monkeypatch):
    """落盘正拿着快照等写锁（缓冲已经是空的）：``delete`` 的 forget 在缓冲里落空，行删掉之后也不能被这一批重建。"""
    conn, _ = indexed_mini
    miss = dict(query="手机号 13800000000", count=0, match="all", dropped=(), channel="网页")
    gap_log.observe(user="amy", **miss)
    gap_log.flush(conn)
    gid = conn.execute("SELECT id FROM kb_gap WHERE text = '手机号 13800000000'").fetchone()["id"]
    gap_log.observe(user="bob", **miss)
    gap_log.observe(user="bob", query="无关的词", count=0, match="all", dropped=(), channel="网页")
    real = gap_log._in_write_transaction
    done = []

    def delete_first(c, work):
        if not done:
            done.append(gaps.delete(conn, gid))  # 快照已经换出缓冲、事务还没开
        return real(c, work)

    monkeypatch.setattr(gap_log, "_in_write_transaction", delete_first)
    gap_log.flush(conn)

    assert done == [True]
    assert [r["text"] for r in conn.execute("SELECT text FROM kb_gap")] == ["无关的词"]
    assert gap_log.pending() == 0


def test_deleting_a_missing_row_touches_nothing(indexed_mini):
    conn, _ = indexed_mini
    gap_log.observe(user="amy", query="在缓冲里", count=0, match="all", dropped=(), channel="网页")
    assert gaps.delete(conn, 9999) is False
    assert gap_log.pending() == 1


def test_the_recheck_never_records_its_own_searches_as_misses(indexed_mini):
    """复核是用搜索做的，但它自己的检索不能被当成「又有人搜了一次没搜到」记进缓冲。"""
    conn, _ = indexed_mini
    _gap(conn, NOWHERE, n=3, days=3)
    _gap(conn, FINDABLE, n=3, days=3)
    before = [r["n"] for r in conn.execute("SELECT n FROM kb_gap ORDER BY id")]
    assert gap_log.pending() == 0

    gaps.list_gaps(conn, ADMIN)
    gaps.clear_resolved(conn, ADMIN)

    assert gap_log.pending() == 0
    assert gap_log.flush(conn) == 0
    assert [r["n"] for r in conn.execute("SELECT n FROM kb_gap ORDER BY id")] == [before[0]]  # 能搜到的那行被清掉了，另一行没变


def test_a_failing_recheck_search_is_logged_by_exception_type_only(indexed_mini, monkeypatch, caplog):
    import logging

    conn, _ = indexed_mini
    _gap(conn, "手机号 13800000000", n=3, days=3)

    def boom(self, *a, **kw):
        raise RuntimeError("索引坏了 13800000000")

    monkeypatch.setattr(Fts5SearchBackend, "search", boom)
    with caplog.at_level(logging.DEBUG, logger="canon.gaps"):
        item = _row(gaps.list_gaps(conn, ADMIN), "手机号 13800000000")

    assert item["resolved"] is False
    messages = [r.getMessage() for r in caplog.records if r.name == "canon.gaps"]
    assert len(messages) == 1 and "RuntimeError" in messages[0]
    # 日志里没有搜索词，也没有异常原文（异常原文里可能带着搜索词）
    assert not [m for m in messages if "13800000000" in m or "手机号" in m or "索引坏了" in m]


def test_track_rejects_invisible_or_missing_contribution(kb):
    conn = kb.conn
    gid = _gap(conn, "要转", n=3, days=3)
    missing = _submit_missing(kb)  # 张三提的，挂 program/apis/crm

    with pytest.raises(ValueError, match="不存在，或不在你的可见范围内"):
        gaps.track(conn, ADMIN, gid, 424242)
    # 看不见那个目录的 admin（收窄）也拿不到——对他来说这条贡献不存在
    narrow = dataclasses.replace(ADMIN, dir_allowlist=frozenset({"program/pages"}))
    with pytest.raises(ValueError, match="不存在，或不在你的可见范围内"):
        gaps.track(conn, narrow, gid, missing.id)
    # 非作者、没写权限的人同理
    with pytest.raises(ValueError):
        gaps.track(conn, V(kb, "qian"), gid, missing.id)

    row = conn.execute("SELECT * FROM kb_gap WHERE id = ?", (gid,)).fetchone()
    assert (row["status"], row["contribution_id"], row["handled_by"], row["handled_at"]) == ("open", None, None, None)


def test_track_checks_the_row_before_the_contribution(kb):
    """行不存在返回 False（端点 404），不去管贡献。"""
    assert gaps.track(kb.conn, ADMIN, 777, 424242) is False


def test_clear_resolved_deletes_only_findable_rows(indexed_mini):
    conn, _ = indexed_mini
    _gap(conn, FINDABLE, n=3, days=3)
    _gap(conn, "Customer", n=1, days=1)  # 单次的（默认不展示）也在「现在能搜到了」那组里
    lost = _gap(conn, NOWHERE, n=3, days=3)
    dismissed = _gap(conn, "crm", n=3, days=3, status="dismissed")  # 非 open 不碰
    tracked = _gap(conn, "库表结构", n=3, days=3, status="tracked", contribution_id=1)

    assert gaps.clear_resolved(conn, ADMIN) == 2
    assert {r["id"] for r in conn.execute("SELECT id FROM kb_gap")} == {lost, dismissed, tracked}
    assert gaps.clear_resolved(conn, ADMIN) == 0


def test_clear_resolved_also_forgets_the_unflushed_buffer_entries(indexed_mini):
    """清掉已解决的行时，缓冲里还没落盘的同一个词也要忘掉，不然下一轮落盘把刚删的行重建出来（与 ``delete`` 同理）。"""
    conn, _ = indexed_mini
    word = gap_log.normalize(FINDABLE)  # 表里存的本来就是规范化后的
    _gap(conn, word, kind="query", n=3, days=3)
    _gap(conn, word, kind="term", n=3, days=3)
    keep = _gap(conn, NOWHERE, kind="query", n=3, days=3)  # 没解决：行与缓冲都不动
    gap_log.observe(user="amy", query=FINDABLE, count=0, match="all", dropped=(), channel="网页")
    gap_log.observe(user="amy", query="别的 " + FINDABLE, count=2, match="subset", dropped=(FINDABLE,), channel="mcp")
    gap_log.observe(user="amy", query=NOWHERE, count=0, match="all", dropped=(), channel="网页")
    assert gap_log.pending() == 3

    assert gaps.clear_resolved(conn, ADMIN) == 2
    assert gap_log.pending() == 1

    gap_log.flush(conn)
    assert {(r["id"], r["kind"], r["text"], r["n"]) for r in conn.execute("SELECT * FROM kb_gap")} == {
        (keep, "query", NOWHERE, 4)
    }


def test_clear_resolved_forgets_only_the_rows_it_actually_deletes(indexed_mini, monkeypatch):
    """复核之后、删除之前被别人忽略的行不会被删，它缓冲里的计数也不能被忘掉。"""
    conn, _ = indexed_mini
    word = gap_log.normalize(FINDABLE)
    gid = _gap(conn, word, n=3, days=3)
    gap_log.observe(user="amy", query=FINDABLE, count=0, match="all", dropped=(), channel="网页")
    real = gaps.list_gaps

    def list_then_dismiss(*a, **kw):
        out = real(*a, **kw)
        gaps.dismiss(conn, gid, actor="other-admin")
        return out

    monkeypatch.setattr(gaps, "list_gaps", list_then_dismiss)
    assert gaps.clear_resolved(conn, ADMIN) == 0
    assert gap_log.pending() == 1

    gap_log.flush(conn)
    row = conn.execute("SELECT n, status FROM kb_gap WHERE id = ?", (gid,)).fetchone()
    assert (row["n"], row["status"]) == (4, "dismissed")


def test_clear_resolved_uses_the_callers_scope(indexed_mini):
    conn, _ = indexed_mini
    _add_doc(conn, "program/databases/hidden-plan.md", title="隐藏计划", body="zzsecretword 只在这里")
    gid = _gap(conn, "zzsecretword", n=3, days=3)
    narrow = dataclasses.replace(ADMIN, dir_allowlist=frozenset({"program/apis/crm"}))

    assert gaps.clear_resolved(conn, narrow) == 0  # 他看不见，不算解决
    assert conn.execute("SELECT 1 FROM kb_gap WHERE id = ?", (gid,)).fetchone() is not None
    assert gaps.clear_resolved(conn, ADMIN) == 1


def test_clear_resolved_looks_at_the_same_batch_as_the_list(indexed_mini, monkeypatch):
    conn, _ = indexed_mini
    monkeypatch.setattr(gaps, "RECHECK_MAX", 2)
    ids = [_gap(conn, f"Customer{i}", n=3, days=10 - i) for i in range(3)]
    for i in range(3):  # 让三行都搜得到：文档里放上这三个词
        _add_doc(conn, f"program/apis/crm/c{i}.md", title=f"Customer{i}", body=f"Customer{i} 正文")

    # 排序靠前的两行（days 10、9）是这一批；第三行（days 8）不在批里，留着
    assert gaps.clear_resolved(conn, ADMIN) == 2
    assert {r["id"] for r in conn.execute("SELECT id FROM kb_gap")} == {ids[2]}


def test_clear_resolved_does_not_delete_a_row_handled_in_between(indexed_mini, monkeypatch):
    """复核之后、删除之前这一行被别人忽略了：不能连它一起删。"""
    conn, _ = indexed_mini
    gid = _gap(conn, FINDABLE, n=3, days=3)
    real = gaps.list_gaps

    def list_then_dismiss(*a, **kw):
        out = real(*a, **kw)
        gaps.dismiss(conn, gid, actor="other-admin")
        return out

    monkeypatch.setattr(gaps, "list_gaps", list_then_dismiss)
    assert gaps.clear_resolved(conn, ADMIN) == 0
    assert conn.execute("SELECT status FROM kb_gap WHERE id = ?", (gid,)).fetchone()["status"] == "dismissed"


# ── 来源 B：断链按目标聚合 ─────────────────────────────────────────


def test_missing_targets_groups_by_target_and_counts_distinct_sources(indexed_mini):
    conn, _ = indexed_mini
    # 同一篇里链两次只算一篇；带 #锚点、带 .md、带空白的并到一起
    _link(conn, "program/databases/crm-库表结构.md", "缺失文档", line=3)
    _link(conn, "program/databases/crm-库表结构.md", "缺失文档", line=9)
    _link(conn, "program/apis/crm/crm-Customer.md", "缺失文档#某一节")
    _link(conn, "program/pages/crm-管理端界面地图.md", "缺失文档.md")
    _link(conn, "requirements/PRD/REQ-1-示例-PRD.md", "  缺失文档  ")
    _link(conn, "README.md", "另一个缺的")
    # 空键：只有锚点、全是空白 → 跳过
    _link(conn, "README.md", "#只有锚点")
    _link(conn, "README.md", "   ")

    items = gaps.missing_targets(conn, ADMIN)
    assert [(i["target"], i["count"]) for i in items] == [
        ("缺失文档", 4),
        # 数量并列的按 target 升序：「另」(U+53E6) < 「根」(U+6839)
        ("另一个缺的", 1),
        ("根本没有这篇", 1),
    ]
    top = items[0]
    assert set(top) == {"target", "count", "sources"}
    assert top["sources"] == [
        {"path": "program/apis/crm/crm-Customer.md", "title": _title(conn, "program/apis/crm/crm-Customer.md")},
        {"path": "program/databases/crm-库表结构.md", "title": _title(conn, "program/databases/crm-库表结构.md")},
        {"path": "program/pages/crm-管理端界面地图.md", "title": _title(conn, "program/pages/crm-管理端界面地图.md")},
        {"path": "requirements/PRD/REQ-1-示例-PRD.md", "title": _title(conn, "requirements/PRD/REQ-1-示例-PRD.md")},
    ]


def _title(conn, path):
    return conn.execute("SELECT title FROM doc WHERE path = ?", (path,)).fetchone()["title"]


def test_missing_targets_sources_are_the_first_five_by_path(indexed_mini):
    conn, _ = indexed_mini
    for i in range(7):
        path = f"program/apis/crm/src-{i}.md"
        _add_doc(conn, path, title=f"来源{i}", body="x")
        _link(conn, path, "很多人链它")

    (item,) = [i for i in gaps.missing_targets(conn, ADMIN) if i["target"] == "很多人链它"]
    assert item["count"] == 7
    assert [s["path"] for s in item["sources"]] == [f"program/apis/crm/src-{i}.md" for i in range(5)]
    (small,) = [i for i in gaps.missing_targets(conn, ADMIN, sources_per_target=2) if i["target"] == "很多人链它"]
    assert small["count"] == 7 and len(small["sources"]) == 2


def test_missing_targets_follow_broken_links_scope(indexed_mini):
    """看不见来源文档的人拿不到那一项；看得见的范围里数出来的次数也只算他看得见的来源。"""
    conn, _ = indexed_mini
    _link(conn, "program/databases/crm-库表结构.md", "只在库表里缺")
    _link(conn, "program/databases/crm-库表结构.md", "两边都有")
    _link(conn, "program/pages/crm-管理端界面地图.md", "两边都有")

    everything = {i["target"]: i for i in gaps.missing_targets(conn, ADMIN)}
    assert set(everything) == {"只在库表里缺", "两边都有", "根本没有这篇"}
    assert everything["两边都有"]["count"] == 2

    narrow = dataclasses.replace(ADMIN, dir_allowlist=frozenset({"program/pages"}))
    seen = {i["target"]: i for i in gaps.missing_targets(conn, narrow)}
    assert set(seen) == {"两边都有"}  # 「根本没有这篇」的来源在 business_documentation，同样看不见
    assert seen["两边都有"]["count"] == 1
    assert [s["path"] for s in seen["两边都有"]["sources"]] == ["program/pages/crm-管理端界面地图.md"]

    nothing = dataclasses.replace(ADMIN, dir_allowlist=frozenset())
    assert gaps.missing_targets(conn, nothing) == []


def test_local_only_targets_are_not_missing_targets(indexed_mini):
    """断链清单本来就不算 USER 与 user/ 下的（本地私有文件）——聚合沿用它的口径。"""
    conn, _ = indexed_mini
    _link(conn, "README.md", "USER")
    _link(conn, "README.md", "user/偏好")
    assert {i["target"] for i in gaps.missing_targets(conn, ADMIN)} == {"根本没有这篇"}


# ── 来源 C：用户报的缺失 ───────────────────────────────────────────


@pytest.fixture
def kb(wb):
    for name, roles, display in (
        ("zhangsan", ["qa"], "张三"),
        ("lisi", ["dev"], "李四"),
        ("qian", ["qa"], "钱七"),
        ("petra", ["product"], "佩特拉"),
        ("boss", ["admin"], "老板"),
    ):
        create_user(wb.conn, name, "pw-123456", roles=roles, display_name=display)
    set_role_write_scopes(wb.conn, "dev", [("program", True), ("business_documentation", True)])
    return wb


def V(kb, name, *, write=True):
    return viewer_from_db(kb.conn, name, write_allowed=write)


def _submit_missing(kb, who="zhangsan", *, directory="program/apis/crm", **kw):
    args = {"type": "missing", "description": "缺一篇退款对账的说明", "directory": directory}
    args.update(kw)
    return C.submit(kb.conn, kb.settings, V(kb, who), **args)


def test_missing_reports_only_open_missing_and_visible(kb):
    conn = kb.conn
    pending = _submit_missing(kb)  # pending
    asked_fix = _submit_missing(kb, description="缺另一篇")  # 改成 todo：也算开着
    landed = _submit_missing(kb, description="已经补上的")
    withdrawn = _submit_missing(kb, description="撤回的")
    wrong_type = C.submit(
        kb.conn, kb.settings, V(kb, "zhangsan"), type="error", description="写错了",
        basename="crm-Customer", quote="# crm · CustomerController",
    )
    conn.execute("UPDATE contribution SET status = 'todo' WHERE id = ?", (asked_fix.id,))
    conn.execute("UPDATE contribution SET status = 'landed' WHERE id = ?", (landed.id,))
    conn.execute("UPDATE contribution SET status = 'withdrawn' WHERE id = ?", (withdrawn.id,))

    def ids(who):
        return [i["id"] for i in gaps.missing_reports(conn, V(kb, who))]

    assert wrong_type.id not in ids("boss")
    assert ids("boss") == [asked_fix.id, pending.id]  # 新的在前
    assert ids("zhangsan") == [asked_fix.id, pending.id]  # 自己提的
    assert ids("lisi") == [asked_fix.id, pending.id]  # program 的写权限者 = 审核人
    assert ids("qian") == []  # 非作者、没写权限：对他不存在
    assert ids("petra") == []

    mine = gaps.missing_reports(conn, V(kb, "zhangsan"))
    assert mine[0] == C.item(C.get(conn, asked_fix.id), mine=True) and mine[0]["author_seen"] is True
    theirs = gaps.missing_reports(conn, V(kb, "lisi"))
    assert theirs[0] == C.item(C.get(conn, asked_fix.id), mine=False) and "author_seen" not in theirs[0]


def test_missing_reports_respect_a_narrowed_admin(kb):
    _submit_missing(kb)
    narrow = dataclasses.replace(ADMIN, dir_allowlist=frozenset({"program/pages"}))
    assert gaps.missing_reports(kb.conn, narrow) == []
    assert len(gaps.missing_reports(kb.conn, ADMIN)) == 1


def test_missing_reports_cap_at_one_hundred_newest_first(kb):
    conn = kb.conn
    stamp = now_iso()
    conn.executemany(
        "INSERT INTO contribution (created_at, updated_at, author, channel, type, target_dir, description) "
        "VALUES (?, ?, 'zhangsan', 'web', 'missing', 'program/apis/crm', ?)",
        [(stamp, stamp, f"缺 {i}") for i in range(105)],
    )
    newest = conn.execute("SELECT max(id) FROM contribution").fetchone()[0]

    out = gaps.missing_reports(conn, ADMIN)
    assert len(out) == 100
    assert out[0]["id"] == newest and out[-1]["id"] == newest - 99


# ── 读路径不要写锁 ─────────────────────────────────────────────────


def test_the_reads_need_no_write_lock(indexed_mini):
    """别的连接占着写锁（重建索引那段时间）：清单、断链聚合、用户报的缺失照常、马上回来。"""
    conn, _ = indexed_mini
    _gap(conn, FINDABLE, n=3, days=3)
    _gap(conn, NOWHERE, n=3, days=3)
    db = conn.execute("PRAGMA database_list").fetchone()["file"]
    other = connect(db)
    other.execute("BEGIN IMMEDIATE")
    reader = sqlite3.connect(db, timeout=0.05, isolation_level=None)  # 要写锁的话 50 毫秒后就抛 locked
    reader.row_factory = sqlite3.Row
    try:
        out = gaps.list_gaps(reader, ADMIN)
        assert {i["text"]: i["resolved"] for i in out["items"]} == {FINDABLE: True, NOWHERE: False}
        assert gaps.missing_targets(reader, ADMIN)
        assert gaps.missing_reports(reader, ADMIN) == []
        assert not reader.in_transaction
    finally:
        reader.close()
        other.rollback()
        other.close()
