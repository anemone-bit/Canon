"""读请求不该要写锁。

以前每个请求都跑两遍 ``init_schema``、登录态请求还要更新 ``last_seen`` / ``last_used``——
全是写库。重建索引占着写锁的那段时间，连只读的页面都会等 5 秒然后报 ``database is locked``。
这里钉住：别的连接占着写锁时，读请求照常、马上回来。
"""

from __future__ import annotations

import datetime
import logging
import sqlite3
import time

import pytest

from canon.core.db import SCHEMA_VERSION, connect, get_meta, init_schema, set_meta
from canon.identity.auth import (
    create_session,
    issue_api_token,
    list_api_tokens,
    resolve_api_token,
    resolve_session,
)
from canon.identity.users import create_user

NOW = datetime.datetime(2026, 11, 12, 10, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))


class _WriteLock:
    """另开一条连接占住写锁——重建索引期间别的连接看到的就是这个局面。"""

    def __init__(self, db_path):
        self.conn = connect(db_path)

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, *exc):
        self.conn.rollback()
        self.conn.close()


def _impatient(db_path) -> sqlite3.Connection:
    """等锁只等 50 毫秒的连接：要写锁的代码立刻现形，测试不用干等 5 秒。"""
    c = sqlite3.connect(db_path, timeout=0.05, isolation_level=None)
    c.row_factory = sqlite3.Row
    return c


# ── ensure_schema：读路径上的建表检查 ─────────────────────────────


def test_ensure_schema_initializes_a_fresh_database(tmp_path):
    from canon.core.db import ensure_schema

    c = connect(tmp_path / "fresh.db")
    try:
        ensure_schema(c)
        assert get_meta(c, "schema_version") == str(SCHEMA_VERSION)
        assert c.execute("SELECT count(*) FROM role WHERE name = 'admin'").fetchone()[0] == 1
    finally:
        c.close()


def test_ensure_schema_upgrades_a_database_left_on_an_older_version(tmp_path):
    from canon.core.db import ensure_schema

    db = tmp_path / "old.db"
    c = connect(db)
    try:
        init_schema(c)
        set_meta(c, "schema_version", str(SCHEMA_VERSION - 1))
        ensure_schema(c)
        assert get_meta(c, "schema_version") == str(SCHEMA_VERSION)
    finally:
        c.close()


def test_ensure_schema_needs_no_write_lock_on_an_up_to_date_database(tmp_path):
    from canon.core.db import ensure_schema

    db = tmp_path / "current.db"
    c = connect(db)
    init_schema(c)
    c.close()

    with _WriteLock(db):
        reader = _impatient(db)
        try:
            ensure_schema(reader)  # 要写锁的话这里 50 毫秒后就抛 database is locked
        finally:
            reader.close()


# ── 认证：解析会话 / token 不该每次都写库 ─────────────────────────


@pytest.fixture
def account(tmp_path):
    db = tmp_path / "auth.db"
    c = connect(db)
    init_schema(c)
    create_user(c, "henry", "s3cret", roles=["admin"], created_by="bootstrap")
    yield c, db
    c.close()


def test_resolving_a_session_needs_no_write_lock(account):
    conn, db = account
    token = create_session(conn, "henry", now=NOW)

    with _WriteLock(db):
        reader = _impatient(db)
        try:
            principal = resolve_session(reader, token, now=NOW)
        finally:
            reader.close()

    assert principal is not None and principal.username == "henry"


def test_api_token_last_used_is_not_rewritten_within_a_minute(account):
    conn, _ = account
    token = issue_api_token(conn, "henry", "mcp", now=NOW)

    resolve_api_token(conn, token, now=NOW)
    first = list_api_tokens(conn, "henry")[0]["last_used"]
    resolve_api_token(conn, token, now=NOW + datetime.timedelta(seconds=30))
    assert list_api_tokens(conn, "henry")[0]["last_used"] == first

    resolve_api_token(conn, token, now=NOW + datetime.timedelta(seconds=61))
    assert list_api_tokens(conn, "henry")[0]["last_used"] != first


def test_recently_used_api_token_needs_no_write_lock(account):
    conn, db = account
    token = issue_api_token(conn, "henry", "mcp", now=NOW)
    resolve_api_token(conn, token, now=NOW)

    with _WriteLock(db):
        reader = _impatient(db)
        try:
            principal = resolve_api_token(reader, token, now=NOW + datetime.timedelta(seconds=5))
        finally:
            reader.close()

    assert principal is not None and principal.username == "henry"


def test_api_token_still_resolves_when_last_used_cannot_be_written(account):
    """库正忙、``last_used`` 这一笔写不进去：认证照过，时间下次再记。"""
    conn, db = account
    token = issue_api_token(conn, "henry", "mcp", now=NOW)  # last_used 还是空的，会去写

    with _WriteLock(db):
        reader = _impatient(db)
        try:
            principal = resolve_api_token(reader, token, now=NOW)
        finally:
            reader.close()

    assert principal is not None and principal.can_write is False
    assert list_api_tokens(conn, "henry")[0]["last_used"] is None


def test_recording_last_used_does_not_wait_out_the_default_lock_timeout(account):
    """「库正忙就不记」要很快放弃：等满默认的 5 秒再放弃，每个请求都被拖 5 秒。"""
    conn, db = account
    token = issue_api_token(conn, "henry", "mcp", now=NOW)

    reader = connect(db)
    try:
        before = reader.execute("PRAGMA busy_timeout").fetchone()[0]
        with _WriteLock(db):
            start = time.perf_counter()
            principal = resolve_api_token(reader, token, now=NOW)
            elapsed = time.perf_counter() - start
        assert principal is not None
        assert elapsed < 1, f"为了记一笔 last_used 等了 {elapsed:.1f} 秒"
        assert reader.execute("PRAGMA busy_timeout").fetchone()[0] == before, "这条连接后面的写还要照常等"
    finally:
        reader.close()


# ── 整条请求链路 ───────────────────────────────────────────────────


def _timed_get(client, path, **kwargs):
    start = time.perf_counter()
    response = client.get(path, **kwargs)
    return response, time.perf_counter() - start


def test_a_read_request_is_served_while_the_index_is_being_rebuilt(app_client):
    with _WriteLock(app_client.app_settings.db_path):
        response, elapsed = _timed_get(app_client, "/api/nav")

    assert response.status_code == 200
    assert elapsed < 2, f"读请求等了 {elapsed:.1f} 秒写锁"


def test_a_logged_in_request_is_served_while_the_index_is_being_rebuilt(
    live_app, make_account, login
):
    make_account("amy", ["admin"])
    client = login("amy")

    with _WriteLock(live_app.db):
        response, elapsed = _timed_get(client, "/api/nav")

    assert response.status_code == 200
    assert elapsed < 2, f"登录态请求等了 {elapsed:.1f} 秒写锁"


def test_a_token_request_is_served_while_the_index_is_being_rebuilt(live_app, make_account):
    make_account("amy", ["admin"])
    c = connect(live_app.db)
    token = issue_api_token(c, "amy", "mcp")
    c.close()
    client = live_app()
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/nav", headers=headers).status_code == 200  # 第一次用，记下 last_used

    with _WriteLock(live_app.db):
        response, elapsed = _timed_get(client, "/api/nav", headers=headers)

    assert response.status_code == 200
    assert elapsed < 2, f"token 请求等了 {elapsed:.1f} 秒写锁"


def test_an_mcp_read_is_served_while_the_index_is_being_rebuilt(live_app, make_account):
    """这枚 token 还没记过 last_used，审计也写不进去：两笔都不许让人干等到超时，更不许让调用失败。"""
    make_account("amy", ["admin"])
    c = connect(live_app.db)
    token = issue_api_token(c, "amy", "mcp")
    c.close()
    client = live_app()

    with _WriteLock(live_app.db):
        start = time.perf_counter()
        response = client.post(
            "/mcp/",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "get_index", "arguments": {}},
            },
        )
        elapsed = time.perf_counter() - start

    result = response.json()["result"]
    assert not result.get("isError"), result
    assert elapsed < 4, f"MCP 读工具等了 {elapsed:.1f} 秒写锁"


@pytest.mark.parametrize(
    "path, params",
    [
        ("/api/admin/audit", {}),
        ("/api/admin/audit", {"q": "login", "limit": 5}),
        ("/api/admin/audit/facets", {}),
        ("/api/admin/usage", {}),
        ("/api/admin/usage", {"days": 7}),
        ("/api/admin/settings", {}),
    ],
)
def test_the_audit_and_usage_board_pages_are_served_while_the_index_is_being_rebuilt(
    live_app, make_account, login, path, params
):
    """审计流水、筛选下拉、使用看板都是纯读（看它们本身不记审计、不记统计）：别的连接占着写锁，管理员照样立刻看到。"""
    make_account("boss", ["admin"])
    client = login("boss")

    with _WriteLock(live_app.db):
        response, elapsed = _timed_get(client, path, params=params)

    assert response.status_code == 200, response.text[:200]
    assert elapsed < 2, f"{path} 等了 {elapsed:.1f} 秒写锁"


# ── 访问日志：k8s 探针不刷屏 ───────────────────────────────────────


def _access_record(path: str, status: int) -> logging.LogRecord:
    """uvicorn 访问日志那条记录的形状：(来源, 方法, 路径, HTTP 版本, 状态码)。"""
    return logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 0,
        '%s - "%s %s HTTP/%s" %d', ("10.0.0.7:51234", "GET", path, "1.1", status), None,
    )


def test_successful_probe_requests_are_dropped_from_the_access_log():
    from canon.web.probes import ProbeLogFilter

    f = ProbeLogFilter()
    assert f.filter(_access_record("/healthz/live", 200)) is False
    assert f.filter(_access_record("/healthz/ready", 200)) is False


def test_failing_probe_requests_stay_in_the_access_log():
    from canon.web.probes import ProbeLogFilter

    assert ProbeLogFilter().filter(_access_record("/healthz/ready", 503)) is True


def test_ordinary_requests_stay_in_the_access_log():
    from canon.web.probes import ProbeLogFilter

    f = ProbeLogFilter()
    assert f.filter(_access_record("/api/nav", 200)) is True
    assert f.filter(_access_record("/healthz-not-a-probe", 200)) is True
    # 不是访问日志那个形状的记录（uvicorn 自己的别的话）一律放行
    other = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 0, "hello", None, None)
    assert f.filter(other) is True


def test_serve_installs_the_probe_filter_on_the_access_log(tmp_path, mini_kb, monkeypatch):
    import uvicorn

    from canon import cli
    from canon.web.probes import ProbeLogFilter

    access = logging.getLogger("uvicorn.access")
    before = list(access.filters)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: None)
    try:
        cli.main(["--kb-root", str(mini_kb), "--db", str(tmp_path / "x.db"), "serve"])
        cli.main(["--kb-root", str(mini_kb), "--db", str(tmp_path / "x.db"), "serve"])
        installed = [f for f in access.filters if isinstance(f, ProbeLogFilter)]
        assert len(installed) == 1, "装一个就够，起两次也不叠"
    finally:
        access.filters[:] = before


# ── 使用统计：网页读文档、搜索只计数，不写库 ────────────────────────


def test_doc_and_search_return_while_write_lock_held_and_counts_land_later(live_app, make_account, login):
    """占着写锁时 ``GET /api/doc/…`` 与 ``GET /api/search`` 照常立刻返回（计数只进内存）；
    放锁后落盘，``usage_daily`` 里读文档、搜索各有一行。"""
    from canon.core import usage_stats

    make_account("amy", ["admin"])
    client = login("amy")
    usage_stats.reset()  # 登录那一笔不算

    with _WriteLock(live_app.db):
        doc, doc_elapsed = _timed_get(client, "/api/doc/crm-Customer")
        found, search_elapsed = _timed_get(client, "/api/search", params={"q": "Customer"})

    assert doc.status_code == 200 and found.status_code == 200
    assert doc_elapsed < 2, f"读文档等了 {doc_elapsed:.1f} 秒写锁"
    assert search_elapsed < 2, f"搜索等了 {search_elapsed:.1f} 秒写锁"
    assert usage_stats.pending() == (2, 1), "计数留在缓冲里，等落盘线程"

    c = connect(live_app.db)
    try:
        assert c.execute("SELECT COUNT(*) FROM usage_daily").fetchone()[0] == 0, "锁着的时候一行都没写"
        usage_stats.flush(c)
        rows = {(r["channel"], r["what"], r["status"]): r["n"] for r in c.execute("SELECT * FROM usage_daily")}
        assert rows == {("网页", "读文档", "成功"): 1, ("网页", "搜索", "成功"): 1}
        assert [tuple(r) for r in c.execute("SELECT basename, channel, n FROM usage_doc_daily")] == [
            ("crm-Customer", "网页", 1)
        ]
    finally:
        c.close()


def test_a_flush_that_hits_the_write_lock_fails_fast_and_keeps_the_counts(live_app, make_account, login):
    """落盘撞上写锁：抛错、不丢计数——下一轮（放锁之后）补上。这是落盘线程「撞锁留着下一轮」的底。"""
    from canon.core import usage_stats

    make_account("amy", ["admin"])
    client = login("amy")
    usage_stats.reset()
    assert client.get("/api/doc/crm-Customer").status_code == 200

    with _WriteLock(live_app.db):
        impatient = _impatient(live_app.db)
        try:
            with pytest.raises(sqlite3.OperationalError):
                usage_stats.flush(impatient)
        finally:
            impatient.close()
    assert usage_stats.pending() == (1, 1)
    c = connect(live_app.db)
    try:
        assert usage_stats.flush(c) == 2
    finally:
        c.close()


# ── 知识缺口：搜不到的词只进内存，落盘由后台线程做 ─────────────────


def test_search_returns_while_write_lock_held_and_gap_lands_later(live_app, make_account, login):
    """占着写锁时，搜一个库里没有的词（网页与 REST 工具镜像各一次）照常立刻返回；缺口只记在内存里，
    放锁后落盘，``kb_gap`` 里各有一行，渠道正确、不带用户。"""
    from canon.core import gap_log

    make_account("amy", ["admin"])
    client = login("amy")
    gap_log.reset()

    with _WriteLock(live_app.db):
        web, web_elapsed = _timed_get(client, "/api/search", params={"q": "zzqxjv"})
        start = time.perf_counter()
        tool = client.post("/api/tools/search_kb", json={"query": "zzqxjw"})
        tool_elapsed = time.perf_counter() - start

    assert web.status_code == 200 and web.json()["count"] == 0
    assert tool.status_code == 200 and tool.json()["result"]["count"] == 0
    assert web_elapsed < 2, f"网页搜索等了 {web_elapsed:.1f} 秒写锁"
    assert tool_elapsed < 2, f"工具搜索等了 {tool_elapsed:.1f} 秒写锁"
    assert gap_log.pending() == 2, "缺口留在缓冲里，等落盘线程"

    c = connect(live_app.db)
    try:
        assert c.execute("SELECT COUNT(*) FROM kb_gap").fetchone()[0] == 0, "锁着的时候一行都没写"
        assert gap_log.flush(c) == 2
        rows = {(r["kind"], r["text"]): (r["n"], r["channels"]) for r in c.execute("SELECT * FROM kb_gap")}
        assert rows == {("query", "zzqxjv"): (1, "网页"), ("query", "zzqxjw"): (1, "网页")}
    finally:
        c.close()


def test_a_gap_flush_that_hits_the_write_lock_fails_fast_and_keeps_the_batch(live_app):
    """落盘撞上写锁：抛错、不丢——放锁之后补上。这是落盘线程「撞锁留着下一轮」的底。"""
    from canon.core import gap_log

    gap_log.observe(query="zzqxjv", count=0, match="any", dropped=(), user=None, channel="网页")

    with _WriteLock(live_app.db):
        impatient = _impatient(live_app.db)
        try:
            with pytest.raises(sqlite3.OperationalError):
                gap_log.flush(impatient)
        finally:
            impatient.close()
    assert gap_log.pending() == 1
    c = connect(live_app.db)
    try:
        assert gap_log.flush(c) == 1
        assert c.execute("SELECT n FROM kb_gap WHERE text = 'zzqxjv'").fetchone()[0] == 1
    finally:
        c.close()
