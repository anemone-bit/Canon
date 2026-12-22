"""管理后台的只读端点：审计流水 GET /api/admin/audit、/api/admin/audit/facets，使用看板 GET /api/admin/usage。

仅 admin，非 admin 404。另外钉住使用统计的调用点：网页读文档、搜索，MCP 与 REST 的 get_doc。
"""

from __future__ import annotations

import datetime

import pytest

from conftest import mcp_call
from canon.core import audit, usage_stats
from canon.core.db import connect, init_schema

CST = audit.CST
AUDIT_ENDPOINTS = ["/api/admin/audit", "/api/admin/audit/facets"]


def _stamp(days_ago: int = 1) -> datetime.datetime:
    return datetime.datetime.now(CST) - datetime.timedelta(days=days_ago)


def _seed(live_app, rows):
    """往 live_app 的库里直接写审计行：``(actor, action, detail, days_ago)``。"""
    conn = connect(live_app.db)
    init_schema(conn)
    made = [audit.record(conn, actor, action, detail, now=_stamp(days_ago)) for actor, action, detail, days_ago in rows]
    conn.close()
    return made


def _audit_count(live_app) -> int:
    conn = connect(live_app.db)
    try:
        return conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize("path", AUDIT_ENDPOINTS)
@pytest.mark.parametrize("role", ["dev", "qa", "product", "ops"])
def test_audit_endpoints_404_for_non_admin(make_account, login, role, path):
    """403 会告诉对方「这里有个后台」。"""
    make_account("u", [role])
    assert login("u").get(path).status_code == 404


@pytest.mark.parametrize("path", AUDIT_ENDPOINTS)
def test_signed_out_audit_api_is_401(live_app, path):
    assert live_app().get(path).status_code == 401


def test_audit_endpoint_filters_and_pages(live_app, make_account, login):
    make_account("boss", ["admin"])
    c = login("boss")
    made = _seed(
        live_app,
        [
            ("carol", "login", {"ip": "10.0.0.1"}, 3),
            ("carol", "role_scopes", {"role": "dev"}, 3),
            ("dave", "role_scopes", {"role": "qa"}, 3),
            ("carol", "token_issue", {"name": "laptop"}, 2),
            ("carol", "legacy_thing", {}, 2),
            ("carol", "login", {"ip": "10.0.0.2"}, 1),
            ("carol", "export", {"files": 12}, 1),
        ],
    )
    body = c.get("/api/admin/audit", params={"actor": "carol"}).json()
    assert set(body) == {"rows", "next_before", "defaulted_since"}
    assert [r["id"] for r in body["rows"]] == [made[6], made[5], made[4], made[3], made[1], made[0]]
    assert body["next_before"] is None and body["defaulted_since"] is None
    first = body["rows"][0]
    assert (first["actor"], first["action"], first["label"], first["group"]) == ("carol", "export", "一键导出", "导出")
    assert first["detail"] == {"files": 12}

    # 分页：limit=2 连翻
    page1 = c.get("/api/admin/audit", params={"actor": "carol", "limit": 2}).json()
    assert [r["id"] for r in page1["rows"]] == [made[6], made[5]]
    page2 = c.get("/api/admin/audit", params={"actor": "carol", "limit": 2, "before": page1["next_before"]}).json()
    assert [r["id"] for r in page2["rows"]] == [made[4], made[3]]

    # action 可重复；组合 actor
    two = c.get("/api/admin/audit", params=[("actor", "carol"), ("action", "login"), ("action", "token_issue")]).json()
    assert [r["id"] for r in two["rows"]] == [made[5], made[3], made[0]]
    # 分组（中文，要 url 编码——客户端自己处理）与「其他」
    grp = c.get("/api/admin/audit", params={"actor": "carol", "group": "账号与权限"}).json()
    assert [r["id"] for r in grp["rows"]] == [made[1]]
    other = c.get("/api/admin/audit", params={"group": "其他"}).json()
    assert [r["id"] for r in other["rows"]] == [made[4]]
    # 日期
    day = (_stamp(2).astimezone(CST)).date().isoformat()
    dated = c.get("/api/admin/audit", params={"actor": "carol", "since": day, "until": day}).json()
    assert [r["id"] for r in dated["rows"]] == [made[4], made[3]]
    # 只给 q：默认查近 30 天，并如实说明；空串的筛选框当没给
    q = c.get("/api/admin/audit", params={"q": "laptop"}).json()
    assert [r["id"] for r in q["rows"]] == [made[3]]
    assert q["defaulted_since"] == (datetime.datetime.now(CST).date() - datetime.timedelta(days=30)).isoformat()
    blank = c.get("/api/admin/audit", params={"actor": "", "action": "", "group": "", "since": "", "until": "", "q": ""})
    assert blank.status_code == 200 and blank.json()["defaulted_since"] is None
    assert len(blank.json()["rows"]) >= 7
    # limit 越界夹到上限，不报错
    assert c.get("/api/admin/audit", params={"limit": 100000}).status_code == 200
    assert len(c.get("/api/admin/audit", params={"limit": 0}).json()["rows"]) == 1


def test_audit_facets_endpoint(live_app, make_account, login):
    make_account("boss", ["admin"])
    make_account("carol", ["dev"])
    c = login("boss")
    # erin 没有账号（审计里出现过的任意名字，比如登录框里输错的）：不进「人」下拉
    _seed(live_app, [("carol", "login", {}, 5), ("erin", "legacy_thing", {}, 4)])
    body = c.get("/api/admin/audit/facets").json()
    assert set(body) == {"groups", "actors", "total", "earliest"}
    assert body["actors"] == ["boss", "carol", "cli", "system"]
    assert body["total"] == _audit_count(live_app)
    assert body["earliest"] is not None
    groups = {g["group"]: g["actions"] for g in body["groups"]}
    assert {"action": "legacy_thing", "label": "legacy_thing"} in groups["其他"]
    assert {"action": "role_scopes", "label": "改角色可见范围"} in groups["账号与权限"]


@pytest.mark.parametrize(
    "params",
    [
        {"since": "2026/11/12"},
        {"until": "昨天"},
        {"since": "2026-02-30"},
        {"group": "不存在的分组"},
        {"group": "login"},  # 分组名不是动作名
        {"until": "9999-12-31"},  # 次日溢出
        {"before": str(2**63)},  # 超过 SQLite 的整数范围
        {"before": "-1"},
    ],
)
def test_audit_endpoint_422_on_bad_filters(make_account, login, params):
    make_account("boss", ["admin"])
    r = login("boss").get("/api/admin/audit", params=params)
    assert r.status_code == 422, r.text
    reason = r.json()["detail"]["reason"]
    assert isinstance(reason, str) and any("一" <= ch <= "鿿" for ch in reason), reason


def test_reading_audit_writes_no_audit_row(live_app, make_account, login):
    """看审计这件事本身不记审计：不然每翻一页流水里就多一行「看流水」。"""
    make_account("boss", ["admin"])
    c = login("boss")  # 登录本身会记一行 login，先落定再数
    before = _audit_count(live_app)
    for _ in range(2):
        assert c.get("/api/admin/audit", params={"q": "x", "limit": 5}).status_code == 200
        assert c.get("/api/admin/audit/facets").status_code == 200
        assert c.get("/api/admin/audit", params={"since": "bad"}).status_code == 422
    assert _audit_count(live_app) == before


def test_admin_readonly_token_can_read_audit(live_app, make_account):
    """纯读端点：admin 的只读 token 也能看（改动类端点才要可写）。"""
    from canon.identity.auth import issue_api_token

    make_account("boss", ["admin"])
    make_account("u", ["dev"])
    conn = connect(live_app.db)
    init_schema(conn)
    ro = issue_api_token(conn, "boss", "ro")  # 默认只读
    u_ro = issue_api_token(conn, "u", "u-ro")
    conn.close()
    for path in AUDIT_ENDPOINTS:
        r = live_app().get(path, headers={"Authorization": f"Bearer {ro}"})
        assert r.status_code == 200, (path, r.text[:200])
        # 非 admin 的 token 仍是 404
        assert live_app().get(path, headers={"Authorization": f"Bearer {u_ro}"}).status_code == 404


# ── 使用统计：调用点与看板接口 ────────────────────────────────────

USAGE_ENDPOINT = "/api/admin/usage"


def _flush(db) -> None:
    """把进程内的计数落到库里——请求线程里不写库，测试直接驱动落盘。"""
    c = connect(db)
    try:
        usage_stats.flush(c)
    finally:
        c.close()


def _table(db, sql):
    c = connect(db)
    try:
        return [tuple(r) for r in c.execute(sql)]
    finally:
        c.close()


def test_web_doc_read_and_search_are_counted_without_query_text(live_app, make_account, login):
    make_account("amy", ["admin"])
    c = login("amy")
    usage_stats.reset()  # 登录本身也计一次，这条用例只看后面两个调用点
    term = "绝密词汇zqx"
    assert c.get("/api/doc/crm-Customer", params={"html": "1"}).status_code == 200
    assert c.get("/api/search", params={"q": term}).status_code == 200
    assert c.get("/api/doc/no-such-doc").status_code == 404  # 404 不记
    assert c.get("/api/doc/crm-Customer/related").status_code == 200  # 附属端点不记
    assert c.get("/api/search").status_code == 422  # 参数不对的搜索不记

    # 缓冲里的键：搜索词哪儿都没有
    assert usage_stats.pending() == (2, 1)
    assert not any(term in str(key) for key in usage_stats._usage)
    assert not any(term in str(key) for key in usage_stats._docs)

    _flush(live_app.db)
    rows = _table(live_app.db, "SELECT user, channel, what, status, n FROM usage_daily ORDER BY what")
    assert rows == [("amy", "网页", "搜索", "成功", 1), ("amy", "网页", "读文档", "成功", 1)]
    assert _table(live_app.db, "SELECT basename, channel, n FROM usage_doc_daily") == [("crm-Customer", "网页", 1)]
    # 全表里（两张聚合表、审计）搜不到搜索词
    for table in ("usage_daily", "usage_doc_daily", "audit"):
        dumped = str(_table(live_app.db, f"SELECT * FROM {table}"))
        assert term not in dumped, table


def test_web_search_and_doc_read_log_lines_carry_no_query_text(live_app, make_account, login):
    import logging

    got: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            got.append(record.getMessage())

    handler = Grab()
    logger = logging.getLogger("canon.usage")
    logger.addHandler(handler)
    try:
        make_account("amy", ["admin"])
        c = login("amy")
        c.get("/api/search", params={"q": "绝密词汇zqx"})
        c.get("/api/doc/crm-Customer")
    finally:
        logger.removeHandler(handler)
    mine = [line for line in got if " 搜索 " in line or " 读文档 " in line]
    assert len(mine) == 2 and all(line.startswith("amy ") and " 网页 " in line and " 成功 " in line for line in mine)
    assert all("绝密词汇zqx" not in line and "crm-Customer" not in line for line in got)


def test_mcp_and_rest_get_doc_count_into_doc_table(wb_live):
    client = wb_live()
    token = wb_live.account("amy", ["admin"])
    mcp_call(client, token, "get_doc", {"basename": "crm-Customer"})
    mcp_call(client, token, "get_doc", {"basename": "crm-Customer", "section": "Customer"})  # 带 section：不再另算一篇
    mcp_call(client, token, "search_kb", {"query": "Customer"})  # 别的工具不带 doc
    out = mcp_call(client, token, "get_doc", {"basename": "no-such-doc"})  # 不存在不算
    assert out.get("found") is False
    auth = {"Authorization": f"Bearer {token}"}
    assert client.post("/api/tools/get_doc", json={"basename": "crm-库表结构"}, headers=auth).status_code == 200
    assert client.post("/api/tools/get_doc", json={"basename": "no-such-doc"}, headers=auth).status_code == 404

    _flush(wb_live.db)
    assert sorted(_table(wb_live.db, "SELECT basename, channel, n FROM usage_doc_daily")) == [
        ("crm-Customer", "mcp", 1),
        ("crm-库表结构", "网页", 1),
    ]
    tools = {
        (ch, what, status): n
        for ch, what, status, n in _table(wb_live.db, "SELECT channel, what, status, n FROM usage_daily")
    }
    assert tools[("mcp", "get_doc", "成功")] == 3  # 含「不存在」那次（现有口径：结果为空也记成功）
    assert tools[("mcp", "search_kb", "成功")] == 1
    assert tools[("网页", "get_doc", "成功")] == 2


def test_get_doc_with_a_missing_section_is_not_a_reading(wb_live):
    """section 对不上时 get_doc 回 ``{"error": …, "outline": …}``：没读到那一节，不进热门文档（网页上同样是 404）；
    工具调用本身照旧计一次。MCP 与 REST 镜像一个口径。"""
    client = wb_live()
    token = wb_live.account("amy", ["admin"])
    auth = {"Authorization": f"Bearer {token}"}

    out = mcp_call(client, token, "get_doc", {"basename": "crm-Customer", "section": "没有这一节"})
    assert out.get("error") and out.get("outline"), out
    r = client.post("/api/tools/get_doc", json={"basename": "crm-Customer", "section": "没有这一节"}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["result"].get("error"), r.text

    assert usage_stats.pending() == (2, 0), "两次工具调用都计，一篇阅读都没有"
    _flush(wb_live.db)
    assert _table(wb_live.db, "SELECT basename, channel, n FROM usage_doc_daily") == []
    tools = {
        (ch, what, status): n
        for ch, what, status, n in _table(wb_live.db, "SELECT channel, what, status, n FROM usage_daily")
    }
    assert tools[("mcp", "get_doc", "成功")] == 1 and tools[("网页", "get_doc", "成功")] == 1


def test_one_reading_of_a_doc_counts_once_however_many_calls_it_takes(wb_live):
    """先拿大纲、再按 section 取、改之前 raw=True 取原文，是同一次阅读：同一个人、同一篇、同一渠道 10 分钟内只算一次。
    MCP 与 REST 镜像共用 ``usage.doc_read`` 与同一套去重，两边口径一样；工具调用本身（``usage_daily``）照旧每次都计。"""
    client = wb_live()
    token = wb_live.account("amy", ["admin"])
    auth = {"Authorization": f"Bearer {token}"}

    def mcp(**args):
        return mcp_call(client, token, "get_doc", {"basename": "crm-Customer", **args})

    def rest(**args):
        r = client.post("/api/tools/get_doc", json={"basename": "crm-Customer", **args}, headers=auth)
        assert r.status_code == 200, r.text
        return r.json()["result"]

    for call in (mcp, rest):
        assert call()["outline"], "先拿大纲：这一次算一篇"
        for heading in ("POST /customer/list — CustomerList", "service CrmSrv"):
            assert call(section=heading).get("error") is None, heading
        assert "raw" in call(raw=True)
        call(section="service CrmSrv", raw=True)  # 两个都给：raw 被忽略，仍然是取小节

    assert sum(usage_stats._docs.values()) == 2, "每个渠道一次阅读 = 一次"
    _flush(wb_live.db)
    assert sorted(_table(wb_live.db, "SELECT basename, channel, n FROM usage_doc_daily")) == [
        ("crm-Customer", "mcp", 1),
        ("crm-Customer", "网页", 1),
    ]
    tools = {(ch, what): n for ch, what, n in _table(wb_live.db, "SELECT channel, what, n FROM usage_daily")}
    assert tools[("mcp", "get_doc")] == 5 and tools[("网页", "get_doc")] == 5, "工具调用本身每次都计"


def test_a_reading_that_only_ever_uses_sections_still_counts_once(wb_live):
    """MCP 说明推荐的路径：search_kb(outline=True) → get_doc(section=…)，**没有**不带参数的 get_doc。
    以前只算不带 section / raw 的那次，这样的阅读在热门文档里是零。"""
    client = wb_live()
    token = wb_live.account("amy", ["admin"])
    mcp_call(client, token, "search_kb", {"query": "Customer", "outline": True})
    for heading in ("POST /customer/list — CustomerList", "service CrmSrv", "POST /customer/list — CustomerList"):
        out = mcp_call(client, token, "get_doc", {"basename": "crm-Customer", "section": heading})
        assert out.get("error") is None, heading
    assert mcp_call(client, token, "get_doc", {"basename": "crm-库表结构", "raw": True}).get("raw") is not None

    _flush(wb_live.db)
    assert sorted(_table(wb_live.db, "SELECT basename, channel, n FROM usage_doc_daily")) == [
        ("crm-Customer", "mcp", 1),
        ("crm-库表结构", "mcp", 1),
    ]
    tools = {(what, status): n for what, status, n in _table(wb_live.db, "SELECT what, status, n FROM usage_daily")}
    assert tools[("get_doc", "成功")] == 4, "工具调用本身每次都计"


def test_two_people_and_two_docs_and_two_channels_count_separately(wb_live):
    client = wb_live()
    amy = wb_live.account("amy", ["admin"])
    bob = wb_live.account("bob", ["admin"])
    for token in (amy, bob):
        mcp_call(client, token, "get_doc", {"basename": "crm-Customer"})
        mcp_call(client, token, "get_doc", {"basename": "crm-Customer", "section": "service CrmSrv"})
    mcp_call(client, amy, "get_doc", {"basename": "crm-库表结构"})
    client.post("/api/tools/get_doc", json={"basename": "crm-Customer"}, headers={"Authorization": f"Bearer {amy}"})

    _flush(wb_live.db)
    assert sorted(_table(wb_live.db, "SELECT basename, channel, n FROM usage_doc_daily")) == [
        ("crm-Customer", "mcp", 2),  # amy 与 bob 各一次
        ("crm-Customer", "网页", 1),  # amy 走 REST 镜像：另一个渠道
        ("crm-库表结构", "mcp", 1),
    ]


def test_opening_the_same_page_twice_within_ten_minutes_counts_once(live_app, make_account, login, monkeypatch):
    """网页读文档 ``GET /api/doc/…`` 与 MCP 走同一条去重：同一个人 10 分钟内打开同一篇两次只算一次；
    十分钟之后再开又算一次。登录 / 访问本身（``usage_daily``）照旧每次都计。"""
    clock = [5000.0]
    monkeypatch.setattr(usage_stats, "_clock", lambda: clock[0])
    make_account("amy", ["admin"])
    make_account("bob", ["admin"])
    amy, bob = login("amy"), login("bob")
    usage_stats.reset()
    assert amy.get("/api/doc/crm-Customer").status_code == 200
    assert amy.get("/api/doc/crm-Customer", params={"html": "1"}).status_code == 200
    assert bob.get("/api/doc/crm-Customer").status_code == 200
    assert sum(usage_stats._docs.values()) == 2, "amy 一次 + bob 一次"
    clock[0] += 601
    assert amy.get("/api/doc/crm-Customer").status_code == 200
    assert sum(usage_stats._docs.values()) == 3

    _flush(live_app.db)
    assert _table(live_app.db, "SELECT basename, channel, n FROM usage_doc_daily") == [("crm-Customer", "网页", 3)]
    assert _table(live_app.db, "SELECT SUM(n) FROM usage_daily WHERE what = '读文档'") == [(4,)]


def test_anonymous_requests_counted_under_question_mark_not_in_users(wb_live):
    client = wb_live()
    boss = wb_live.account("boss", ["admin"])
    bad = client.post(
        "/mcp/",
        headers={"Authorization": "Bearer no-such-token", "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert bad.status_code == 401
    assert client.post("/api/session", json={"username": "nobody", "password": "x"}).status_code == 401

    _flush(wb_live.db)
    rows = {
        (user, ch, what, status): n
        for user, ch, what, status, n in _table(wb_live.db, "SELECT user, channel, what, status, n FROM usage_daily")
    }
    assert rows[("?", "mcp", "-", "未认证")] == 1
    assert rows[("?", "网页", "登录", "被拒")] == 1, "登录框里填的名字不成为统计的键，一律记在 ? 下"
    assert not any(user == "nobody" for user, *_ in rows)

    body = client.get(USAGE_ENDPOINT, headers={"Authorization": f"Bearer {boss}"}).json()
    assert [u["username"] for u in body["users"]] == ["boss"], "? 与不存在的账号都不进人员表"
    assert body["totals"]["calls"] == 2
    assert body["totals"]["unauthenticated"] == 1 and body["totals"]["refused"] == 1
    assert body["totals"]["active_users"] == 0


def test_usage_endpoint_returns_the_board_shape(live_app, make_account, login):
    make_account("boss", ["admin"])
    make_account("dev1", ["dev"])
    c = login("boss")
    dev = login("dev1")
    assert dev.get("/api/doc/crm-Customer").status_code == 200
    assert dev.get("/api/search", params={"q": "Customer"}).status_code == 200
    _flush(live_app.db)

    body = c.get(USAGE_ENDPOINT).json()
    assert set(body) == {
        "days", "since", "until", "tracking_since", "totals", "channels", "daily", "users", "tools", "docs",
    }
    assert body["days"] == 30 and len(body["daily"]) == 30
    today = datetime.datetime.now(CST).date().isoformat()
    assert body["until"] == today and body["tracking_since"] == today
    assert body["channels"] == ["网页"]
    users = {u["username"]: u for u in body["users"]}
    assert users["dev1"]["calls"] == 3  # 登录 + 读文档 + 搜索
    assert users["dev1"]["by_channel"] == {"网页": 3} and users["dev1"]["last_active"] == today
    assert users["boss"]["calls"] == 1  # 登录
    assert users["dev1"]["roles"] == ["dev"]
    assert {t["what"] for t in body["tools"]} == {"登录", "读文档", "搜索"}
    assert [d["basename"] for d in body["docs"]] == ["crm-Customer"]
    assert c.get(USAGE_ENDPOINT, params={"days": 7}).json()["days"] == 7
    assert len(c.get(USAGE_ENDPOINT, params={"days": 90}).json()["daily"]) == 90


def test_usage_endpoint_404_for_non_admin_and_422_on_bad_days(live_app, make_account, login):
    make_account("boss", ["admin"])
    for role in ("dev", "qa", "product", "ops"):
        make_account(f"u-{role}", [role])
        assert login(f"u-{role}").get(USAGE_ENDPOINT).status_code == 404, role
    assert live_app().get(USAGE_ENDPOINT).status_code == 401

    c = login("boss")
    for bad in ("5", "0", "-7", "365", "abc", ""):
        r = c.get(USAGE_ENDPOINT, params={"days": bad})
        assert r.status_code == 422, (bad, r.text)
    reason = c.get(USAGE_ENDPOINT, params={"days": 5}).json()["detail"]["reason"]
    assert isinstance(reason, str) and any("一" <= ch <= "鿿" for ch in reason), reason
    for ok in (7, 30, 90):
        assert c.get(USAGE_ENDPOINT, params={"days": ok}).status_code == 200


def test_admin_readonly_token_can_read_usage(live_app, make_account):
    """纯读端点：admin 的只读 token 也能看；非 admin 的 token 仍是 404。"""
    from canon.identity.auth import issue_api_token

    make_account("boss", ["admin"])
    make_account("u", ["dev"])
    conn = connect(live_app.db)
    init_schema(conn)
    ro = issue_api_token(conn, "boss", "ro")
    u_ro = issue_api_token(conn, "u", "u-ro")
    conn.close()
    assert live_app().get(USAGE_ENDPOINT, headers={"Authorization": f"Bearer {ro}"}).status_code == 200
    assert live_app().get(USAGE_ENDPOINT, headers={"Authorization": f"Bearer {u_ro}"}).status_code == 404


def test_reading_the_usage_board_writes_nothing(live_app, make_account, login):
    """看看板这件事本身不记审计、不记统计（计数缓冲不会因为看板而增加）。"""
    make_account("boss", ["admin"])
    c = login("boss")
    before_audit = _audit_count(live_app)
    usage_stats.reset()
    for _ in range(2):
        assert c.get(USAGE_ENDPOINT).status_code == 200
        assert c.get(USAGE_ENDPOINT, params={"days": 3}).status_code == 422
    assert _audit_count(live_app) == before_audit
    assert usage_stats.pending() == (0, 0)


def test_wrong_passwords_against_a_real_account_do_not_make_it_look_active(http_kb):
    """真实账号 lisi 被人试错密码（网页登录、git）：看板上他不算活跃，整体的被拒 / 未认证照数；
    他自己真登录之后才算。走真实的登录端点与 git 端点，再落盘、再读看板。"""
    from fastapi.testclient import TestClient

    from test_git_http import _basic
    from canon.web.app import create_app

    refs = "/git/canon.git/info/refs"
    boss = {"Authorization": f"Bearer {http_kb.tokens['boss_ro']}"}  # admin 只读 token：看板是纯读
    with TestClient(create_app(http_kb.make())) as c:
        assert c.post("/api/session", json={"username": "lisi", "password": "错的"}).status_code == 401
        assert c.get(refs, params={"service": "git-upload-pack"}, headers=_basic("lisi", "错的")).status_code == 401
        _flush(http_kb.db)

        body = c.get(USAGE_ENDPOINT, headers=boss).json()
        lisi = {u["username"]: u for u in body["users"]}["lisi"]
        assert lisi["calls"] == 0 and lisi["by_channel"] == {} and lisi["last_active"] is None
        assert body["totals"]["active_users"] == 0
        assert body["totals"]["calls"] == 2 and body["totals"]["refused"] == 1 and body["totals"]["unauthenticated"] == 1
        assert {(t["channel"], t["what"]) for t in body["tools"]} == {("网页", "登录"), ("git", "拉取")}
        # 统计表里这两行都记在 ? 下：对方填的用户名不成为 usage_daily 的键
        rows = _table(http_kb.db, "SELECT user, channel, what, status, n FROM usage_daily ORDER BY channel, what")
        assert rows == [("?", "git", "拉取", "未认证", 1), ("?", "网页", "登录", "被拒", 1)]

        # 他自己真的登录了：这才算活跃
        assert c.post("/api/session", json={"username": "lisi", "password": "pw-123456"}).status_code == 200
        c.cookies.clear()  # 会话 cookie 优先于 Bearer：丢掉 lisi 的，下面接着以 boss 的 token 看板
        _flush(http_kb.db)
        body = c.get(USAGE_ENDPOINT, headers=boss).json()
        lisi = {u["username"]: u for u in body["users"]}["lisi"]
        today = datetime.datetime.now(CST).date().isoformat()
        assert lisi["calls"] == 1 and lisi["by_channel"] == {"网页": 1} and lisi["last_active"] == today
        assert body["totals"]["active_users"] == 1 and body["totals"]["calls"] == 3
