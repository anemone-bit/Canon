"""知识缺口的 HTTP 端点：搜不到的词（仅 admin）、四个写动作与审计、断链按目标聚合、用户报的缺失。

真身份系统 + 真 git 工作副本（``wb_live``），因为「转成贡献」要有真的贡献、端到端要走真的搜索。
"""

from __future__ import annotations

import json
import time

import pytest

from canon.core import gap_log
from canon.core.audit_vocab import VOCAB
from canon.core.db import connect, init_schema

#: mini_kb 里没有的词
NOWHERE = "zzqxjv"
#: 特征串：审计 detail 里搜不到它，才算「没把搜索词写进审计」
SECRET = "zzgapsecret9"
NOT_VISIBLE = "这条贡献不存在，或不在你的可见范围内"


@pytest.fixture
def web(wb_live):
    wb_live.tokens = {
        "boss": wb_live.account("boss", ["admin"], can_write=True),
        "dev1": wb_live.account("dev1", ["dev"], can_write=True),
        "alice": wb_live.account("alice", ["qa"]),
        "bob": wb_live.account("bob", ["qa"]),
    }
    return wb_live


def _login(make, name):
    client = make()
    r = client.post("/api/session", json={"username": name, "password": "pw-123456"})
    assert r.status_code == 200, r.text[:300]
    return client


def _db(web):
    conn = connect(web.db)
    init_schema(conn)
    return conn


def _gap(web, text, *, n=3, days=3, status="open", kind="query") -> int:
    conn = _db(web)
    try:
        cur = conn.execute(
            "INSERT INTO kb_gap (kind, text, n, days, channels, first_at, last_at, status) "
            "VALUES (?, ?, ?, ?, '网页', '2026-11-01T09:00:00+08:00', '2026-11-10T09:00:00+08:00', ?)",
            (kind, text, n, days, status),
        )
        return int(cur.lastrowid)
    finally:
        conn.close()


def _gap_row(web, gid):
    conn = _db(web)
    try:
        row = conn.execute("SELECT * FROM kb_gap WHERE id = ?", (gid,)).fetchone()
        return None if row is None else dict(row)
    finally:
        conn.close()


def _audit(web, like="gap_%"):
    conn = _db(web)
    try:
        return [
            (r["action"], r["actor"], json.loads(r["detail"]))
            for r in conn.execute("SELECT * FROM audit WHERE action LIKE ? ORDER BY id", (like,))
        ]
    finally:
        conn.close()


def _report_missing(client, description="缺一篇退款对账的说明", directory="program") -> int:
    r = client.post("/api/contributions", json={"type": "missing", "description": description, "directory": directory})
    assert r.status_code == 201, r.text[:300]
    return r.json()["id"]


# ── 谁能碰 ────────────────────────────────────────────────────────

ENDPOINTS = [
    ("get", "/api/admin/gaps", None),
    ("post", "/api/admin/gaps/{id}/dismiss", {"note": "x"}),
    ("post", "/api/admin/gaps/{id}/track", {"contribution_id": 1}),
    ("delete", "/api/admin/gaps/{id}", None),
    ("post", "/api/admin/gaps/clear-resolved", None),
]


@pytest.mark.parametrize("method,path,body", ENDPOINTS)
def test_admin_gap_endpoints_404_for_non_admin(web, method, path, body):
    """403 会告诉对方「这里有个后台」：已登录的非 admin 一律 404；没登录 401；库里的行一动不动。"""
    gid = _gap(web, "要被保护的词")
    url = path.format(id=gid)
    kwargs = {} if body is None else {"json": body}

    for who in ("dev1", "alice"):
        client = _login(web, who)
        assert getattr(client, method)(url, **kwargs).status_code == 404, (who, method, path)
    # 带可写 token 的非 admin 也是 404
    r = getattr(web(), method)(url, headers={"Authorization": f"Bearer {web.tokens['dev1']}"}, **kwargs)
    assert r.status_code == 404
    assert getattr(web(), method)(url, **kwargs).status_code == 401
    assert _gap_row(web, gid)["status"] == "open"
    assert _audit(web) == []


def test_a_read_only_admin_token_can_read_the_list_but_not_change_it(web):
    gid = _gap(web, "查得到但改不了")
    headers = {"Authorization": f"Bearer {web.account('ro-boss', ['admin'])}"}  # account() 默认签只读 token
    client = web()
    assert client.get("/api/admin/gaps", headers=headers).status_code == 200
    assert client.post(f"/api/admin/gaps/{gid}/dismiss", json={}, headers=headers).status_code == 403
    assert client.delete(f"/api/admin/gaps/{gid}", headers=headers).status_code == 403
    assert _gap_row(web, gid)["status"] == "open"


# ── 清单 ──────────────────────────────────────────────────────────


def test_gap_list_shape_params_and_validation(web):
    _gap(web, "两次的", n=2, days=1)
    _gap(web, "一次的", n=1, days=1)
    _gap(web, "忽略过的", n=5, days=5, status="dismissed")
    boss = _login(web, "boss")

    body = boss.get("/api/admin/gaps").json()
    assert set(body) == {"status", "total", "truncated", "items"}
    assert [i["text"] for i in body["items"]] == ["两次的"] and body["total"] == 1
    assert set(body["items"][0]) == {
        "id", "kind", "text", "n", "days", "channels", "first_at", "last_at", "status",
        "contribution_id", "note", "handled_by", "handled_at", "resolved", "hits",
    }
    shown = boss.get("/api/admin/gaps", params={"all": 1}).json()
    assert {i["text"] for i in shown["items"]} == {"两次的", "一次的"}
    assert boss.get("/api/admin/gaps", params={"all": "0"}).json()["total"] == 1
    dismissed = boss.get("/api/admin/gaps", params={"status": "dismissed"}).json()
    assert [i["text"] for i in dismissed["items"]] == ["忽略过的"]

    r = boss.get("/api/admin/gaps", params={"status": "bogus"})
    assert r.status_code == 422 and "reason" in r.json()["detail"]


def test_a_single_hit_row_stays_findable_after_it_is_dismissed_or_tracked(web):
    """「显示全部」里处理掉的单次行，要能在已忽略 / 已转贡献里找回来（够格过滤只管 open）。"""
    once = _gap(web, "单次的词", n=1, days=1)
    boss = _login(web, "boss")
    assert boss.get("/api/admin/gaps").json()["items"] == []
    assert [i["id"] for i in boss.get("/api/admin/gaps", params={"all": 1}).json()["items"]] == [once]

    assert boss.post(f"/api/admin/gaps/{once}/dismiss", json={"note": "不是缺口"}).status_code == 200
    for params in ({"status": "dismissed"}, {"status": "dismissed", "all": 0}):
        assert [i["id"] for i in boss.get("/api/admin/gaps", params=params).json()["items"]] == [once]

    other = _gap(web, "另一个单次的词", n=1, days=1)
    cid = _report_missing(_login(web, "alice"))
    assert boss.post(f"/api/admin/gaps/{other}/track", json={"contribution_id": cid}).status_code == 200
    tracked = boss.get("/api/admin/gaps", params={"status": "tracked"}).json()
    assert [(i["id"], i["contribution_id"]) for i in tracked["items"]] == [(other, cid)]


def test_gap_list_rechecks_with_the_admins_own_scope(web):
    _gap(web, "CustomerController")  # 库里有
    _gap(web, NOWHERE)  # 库里没有
    body = _login(web, "boss").get("/api/admin/gaps").json()
    by_text = {i["text"]: i for i in body["items"]}
    assert by_text["CustomerController"]["resolved"] is True and by_text["CustomerController"]["hits"] > 0
    assert by_text[NOWHERE]["resolved"] is False and by_text[NOWHERE]["hits"] == 0
    blob = json.dumps(body, ensure_ascii=False)
    assert "crm-Customer" not in blob and "program/apis" not in blob


def test_listing_does_not_record_its_own_rechecks_as_misses(web):
    """打开清单时的复核是一串搜索，它们自己不能被当成「又有人搜了一次没搜到」：缓冲不动、flush 合并 0 个键。"""
    _gap(web, NOWHERE)
    _gap(web, "CustomerController")
    boss = _login(web, "boss")
    gap_log.reset()  # 登录之类的前序动作不算
    conn = _db(web)
    try:
        before = [tuple(r) for r in conn.execute("SELECT id, n, days, last_at FROM kb_gap ORDER BY id")]
        assert boss.get("/api/admin/gaps").status_code == 200
        assert boss.get("/api/admin/gaps", params={"all": 1}).status_code == 200
        assert gap_log.pending() == 0
        assert gap_log.flush(conn) == 0
        assert [tuple(r) for r in conn.execute("SELECT id, n, days, last_at FROM kb_gap ORDER BY id")] == before
    finally:
        conn.close()


def test_the_read_endpoints_need_no_write_lock(web):
    """别的连接占着写锁：清单、断链聚合、用户报的缺失照常、马上回来（读请求不写库）。"""
    _gap(web, NOWHERE)
    boss = _login(web, "boss")
    holder = connect(web.db)
    holder.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        for path in ("/api/admin/gaps", "/api/health/missing-targets", "/api/health/missing-reports"):
            assert boss.get(path).status_code == 200, path
        assert time.monotonic() - started < 2
    finally:
        holder.rollback()
        holder.close()


# ── 四个写动作与审计 ───────────────────────────────────────────────


def test_dismiss_track_delete_and_clear_over_http(web):
    a, b, c = _gap(web, "要忽略"), _gap(web, "要转"), _gap(web, "要删")
    cleared = _gap(web, "Customer", n=2, days=2)  # 现在能搜到了
    boss = _login(web, "boss")

    r = boss.post(f"/api/admin/gaps/{a}/dismiss", json={"note": "这是别的系统的词"})
    assert (r.status_code, r.json()) == (200, {"ok": True})
    assert _gap_row(web, a)["status"] == "dismissed" and _gap_row(web, a)["note"] == "这是别的系统的词"
    assert _gap_row(web, a)["handled_by"] == "boss"
    # 体可以省：只是没有备注
    again = boss.post(f"/api/admin/gaps/{a}/dismiss")
    assert again.status_code == 200 and _gap_row(web, a)["note"] == ""

    cid = _report_missing(_login(web, "alice"))
    r = boss.post(f"/api/admin/gaps/{b}/track", json={"contribution_id": cid})
    assert (r.status_code, r.json()) == (200, {"ok": True})
    row = _gap_row(web, b)
    assert (row["status"], row["contribution_id"], row["handled_by"]) == ("tracked", cid, "boss")

    r = boss.delete(f"/api/admin/gaps/{c}")
    assert r.status_code == 204 and r.content == b"" and _gap_row(web, c) is None

    r = boss.post("/api/admin/gaps/clear-resolved")
    assert (r.status_code, r.json()) == (200, {"deleted": 1})
    assert _gap_row(web, cleared) is None
    assert _gap_row(web, a) is not None and _gap_row(web, b) is not None  # 非 open 的不碰


def test_each_missing_row_is_404_and_a_bad_contribution_is_422(web):
    gid = _gap(web, "在的")
    boss = _login(web, "boss")
    assert boss.post("/api/admin/gaps/9999/dismiss", json={"note": ""}).status_code == 404
    assert boss.post("/api/admin/gaps/9999/track", json={"contribution_id": 1}).status_code == 404
    assert boss.delete("/api/admin/gaps/9999").status_code == 404

    r = boss.post(f"/api/admin/gaps/{gid}/track", json={"contribution_id": 424242})
    assert r.status_code == 422 and r.json()["detail"] == {"reason": NOT_VISIBLE}
    assert boss.post(f"/api/admin/gaps/{gid}/track", json={}).status_code == 422  # 缺 contribution_id
    row = _gap_row(web, gid)
    assert (row["status"], row["contribution_id"]) == ("open", None)
    assert _audit(web) == [], "失败的动作不记审计"


def test_each_write_action_writes_one_audit_row_without_the_text(web):
    a = _gap(web, f"手机号 {SECRET} 甲")
    b = _gap(web, f"{SECRET} 乙")
    c = _gap(web, f"{SECRET} 丙")
    _gap(web, "Customer", n=2, days=2)
    boss = _login(web, "boss")
    cid = _report_missing(_login(web, "alice"))

    assert boss.post(f"/api/admin/gaps/{a}/dismiss", json={"note": f"备注里也有 {SECRET}"}).status_code == 200
    assert boss.post(f"/api/admin/gaps/{b}/track", json={"contribution_id": cid}).status_code == 200
    assert boss.delete(f"/api/admin/gaps/{c}").status_code == 204
    assert boss.post("/api/admin/gaps/clear-resolved").status_code == 200

    assert _audit(web) == [
        ("gap_dismiss", "boss", {"id": a}),
        ("gap_track", "boss", {"id": b, "contribution_id": cid}),
        ("gap_delete", "boss", {"id": c}),
        ("gap_clear", "boss", {"count": 1}),
    ]
    conn = _db(web)
    try:
        everything = [r["detail"] for r in conn.execute("SELECT detail FROM audit")]
    finally:
        conn.close()
    assert not [d for d in everything if SECRET in d], "审计里不许出现搜索词或备注"
    # 备注确实存进了行里——上面的断言不是因为根本没有这个串
    assert SECRET in _gap_row(web, a)["note"] and SECRET in _gap_row(web, a)["text"]


def test_deleting_a_row_over_http_also_erases_what_is_still_in_the_buffer(web):
    """误粘的敏感内容：行删了，缓冲里还没落盘的同一个词不能让下一次落盘把它再建出来。"""
    gap_log.reset()
    conn = _db(web)
    try:
        # 一个人搜了没搜到 → 落盘成一行；另一个人又搜一次（同一个人一小时内只算一次，所以换人）→ 只在缓冲里
        assert _login(web, "alice").get("/api/search", params={"q": NOWHERE}).json()["count"] == 0
        assert gap_log.flush(conn) == 1
        gid = conn.execute("SELECT id FROM kb_gap WHERE text = ?", (NOWHERE,)).fetchone()["id"]
        assert _login(web, "bob").get("/api/search", params={"q": NOWHERE}).json()["count"] == 0
        assert gap_log.pending() == 1

        assert _login(web, "boss").delete(f"/api/admin/gaps/{gid}").status_code == 204

        assert gap_log.pending() == 0
        assert gap_log.flush(conn) == 0
        assert conn.execute("SELECT COUNT(*) FROM kb_gap").fetchone()[0] == 0
        # 去重登记也忘了：之前搜过这个词的人再搜，照记
        assert _login(web, "alice").get("/api/search", params={"q": NOWHERE}).json()["count"] == 0
        assert gap_log.pending() == 1
    finally:
        conn.close()


def test_an_empty_clear_still_leaves_a_trace(web):
    assert _login(web, "boss").post("/api/admin/gaps/clear-resolved").json() == {"deleted": 0}
    assert _audit(web) == [("gap_clear", "boss", {"count": 0})]


def test_new_audit_actions_are_in_vocab(web):
    for action, label in (
        ("gap_dismiss", "忽略搜不到的词"),
        ("gap_track", "搜不到的词转成贡献"),
        ("gap_delete", "删除搜不到的词"),
        ("gap_clear", "清掉已解决的缺口"),
    ):
        assert VOCAB[action] == ("知识缺口", label)
    # 流水页里它们带着中文名与分组出现
    gid = _gap(web, "x词")
    boss = _login(web, "boss")
    boss.post(f"/api/admin/gaps/{gid}/dismiss", json={})
    rows = boss.get("/api/admin/audit", params={"group": "知识缺口"}).json()["rows"]
    assert [(r["action"], r["label"], r["group"]) for r in rows] == [("gap_dismiss", "忽略搜不到的词", "知识缺口")]


# ── 来源 B、C ──────────────────────────────────────────────────────


def test_missing_targets_route_not_swallowed_by_report_param(web):
    """``/api/health/{report}`` 是路径参数：这两条要先于它匹配，否则会被当成未知报告 404。"""
    alice = _login(web, "alice")
    r = alice.get("/api/health/missing-targets")
    assert r.status_code == 200, r.text[:200]
    assert [i["target"] for i in r.json()["items"]] == ["根本没有这篇"]
    item = r.json()["items"][0]
    assert item["count"] == 1 and item["sources"][0]["path"].endswith("crm-业务与数据流转.md")
    assert alice.get("/api/health/missing-reports").status_code == 200
    # 原来的报告照旧，未知的报告照旧 404
    broken = alice.get("/api/health/broken")
    assert broken.status_code == 200 and set(broken.json()) == {"broken"}
    assert alice.get("/api/health/not-a-report").status_code == 404
    assert web().get("/api/health/missing-targets").status_code == 401


def test_missing_targets_are_open_to_everyone_in_their_own_scope(web):
    """不要 admin：断链聚合给所有登录用户，范围同断链清单（看不见来源文档的人拿不到那一项）。"""
    for who in ("dev1", "alice", "boss"):
        items = _login(web, who).get("/api/health/missing-targets").json()["items"]
        broken = _login(web, who).get("/api/health/broken").json()["broken"]
        assert {i["target"] for i in items} == {b["target"] for b in broken}, who


def test_missing_reports_are_the_open_missing_contributions_the_viewer_can_see(web):
    mine = _report_missing(_login(web, "alice"), "alice 报的")
    other = _report_missing(_login(web, "bob"), "bob 报的")
    err = _login(web, "alice").post(
        "/api/contributions",
        json={"type": "error", "description": "写错了", "basename": "crm-Customer", "quote": "# crm · CustomerController"},
    )
    assert err.status_code == 201

    def ids(who):
        return [i["id"] for i in _login(web, who).get("/api/health/missing-reports").json()["items"]]

    assert ids("alice") == [mine]  # 自己提的；bob 的对她不存在
    assert ids("bob") == [other]
    assert ids("boss") == [other, mine]  # admin 看全部，新的在前
    item = _login(web, "alice").get("/api/health/missing-reports").json()["items"][0]
    assert item["kind"] == "contribution" and item["type"] == "missing" and item["author_seen"] is True


def test_missing_reports_empty_when_writeback_off(web):
    """写回关了：贡献整组下线，「用户报的缺失」给空；断链聚合照常。"""
    _report_missing(_login(web, "alice"))
    assert len(_login(web, "alice").get("/api/health/missing-reports").json()["items"]) == 1

    off = web(writeback_enabled=False)
    off.post("/api/session", json={"username": "alice", "password": "pw-123456"})
    assert off.get("/api/health/missing-reports").json() == {"items": []}
    r = off.get("/api/health/missing-targets")
    assert r.status_code == 200 and r.json()["items"], "没开写回，断链聚合照常可用"


# ── 端到端 ────────────────────────────────────────────────────────


def test_end_to_end_search_miss_to_tracked(web):
    # 两个不同的人各搜一次同一个不存在的词（同一个人一小时内只算一次，所以换人）
    for who in ("alice", "bob"):
        assert _login(web, who).get("/api/search", params={"q": NOWHERE}).json()["count"] == 0
    conn = _db(web)
    try:
        assert gap_log.flush(conn) == 1  # 两次合成一个键
    finally:
        conn.close()

    boss = _login(web, "boss")
    items = boss.get("/api/admin/gaps").json()["items"]
    assert len(items) == 1
    gap = items[0]
    assert (gap["kind"], gap["text"], gap["n"], gap["channels"], gap["status"]) == ("query", NOWHERE, 2, ["网页"], "open")
    assert gap["resolved"] is False and gap["hits"] == 0
    # 不存是谁搜的
    assert "alice" not in json.dumps(items) and "bob" not in json.dumps(items)

    cid = _report_missing(_login(web, "alice"), f"「{NOWHERE}」近 1 天被搜了 2 次没有结果")
    assert boss.post(f"/api/admin/gaps/{gap['id']}/track", json={"contribution_id": cid}).status_code == 200

    assert boss.get("/api/admin/gaps").json()["items"] == []  # 离开 open 清单
    tracked = boss.get("/api/admin/gaps", params={"status": "tracked"}).json()["items"]
    assert [(i["id"], i["status"], i["contribution_id"], i["handled_by"]) for i in tracked] == [
        (gap["id"], "tracked", cid, "boss")
    ]
    assert boss.get("/api/health/missing-reports").json()["items"][0]["id"] == cid
    assert _audit(web) == [("gap_track", "boss", {"id": gap["id"], "contribution_id": cid})]
