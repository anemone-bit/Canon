"""知识缺口：三个搜索入口都在「搜索返回之后」记一笔，渠道各自正确（core/gap_log.py 的接线）。

- 网页 ``GET /api/search``（``web/api/reading.py``）；
- ``tools.call`` 分发 ``search_kb`` 之后：MCP、REST 镜像 ``/api/tools/search_kb``、站内问答三个入口共用；
- 预处理面（triage）与库内直接调用（``ctx`` 为空）不记。

记录只进内存缓冲，这里用 ``flush`` 落到一个真的库里看结果。
"""

from __future__ import annotations

import pytest

from conftest import mcp_call
from canon.agent import tools, toolspec
from canon.core import gap_log
from canon.core.db import connect
from canon.identity.access import viewer_for
from canon.identity.auth import issue_api_token

#: mini_kb 里没有这个词；「Customer」有（见 tests/fixtures/mini_kb）
MISSING = "zzqxjv"
SOMEONE = "who-searched-zz9"  # 特征串：缓冲里搜不到它，才算「不存」


def _landed(db) -> dict[tuple[str, str], tuple[int, str]]:
    """把缓冲落到库里，返回 {(kind, text): (n, channels)}。"""
    c = connect(db)
    try:
        gap_log.flush(c)
        return {(r["kind"], r["text"]): (r["n"], r["channels"]) for r in c.execute("SELECT * FROM kb_gap")}
    finally:
        c.close()


@pytest.fixture
def searcher(live_app, make_account, login):
    """一个已登录的普通搜索人（用户名是特征串），以及他的 MCP token。"""
    make_account(SOMEONE, ["admin"])
    client = login(SOMEONE)
    c = connect(live_app.db)
    token = issue_api_token(c, SOMEONE, "mcp")
    c.close()
    gap_log.reset()  # 登录那一笔不算
    return client, token, live_app


# ── 网页 ─────────────────────────────────────────────────────────


def test_web_search_zero_hit_is_recorded_with_channel_web(searcher):
    client, _, app = searcher
    assert client.get("/api/search", params={"q": f"  {MISSING.upper()} "}).json()["count"] == 0

    assert _landed(app.db) == {("query", MISSING): (1, "网页")}


def test_web_search_subset_records_the_dropped_terms(searcher):
    client, _, app = searcher
    body = client.get("/api/search", params={"q": f"Customer {MISSING}"}).json()
    assert body["match"] == "subset" and body["count"] > 0

    assert _landed(app.db) == {("term", MISSING): (1, "网页")}


def test_web_search_full_match_is_not_recorded(searcher):
    client, _, app = searcher
    assert client.get("/api/search", params={"q": "Customer"}).json()["count"] > 0

    assert _landed(app.db) == {}


def test_web_search_same_user_same_query_counts_once_an_hour(searcher):
    client, _, app = searcher
    for _ in range(3):
        client.get("/api/search", params={"q": MISSING})

    assert _landed(app.db) == {("query", MISSING): (1, "网页")}


@pytest.mark.parametrize(
    "extra",
    [
        {"service": "crm"},
        {"zone": "business"},
        {"evidence": "code"},
        {"stale_before": "2000-01-01"},
        {"tag": "客户"},  # q 之外再给了标签：也是带筛选
        {"offset": 1},
    ],
)
def test_web_search_with_filter_or_offset_is_not_recorded(searcher, extra):
    client, _, app = searcher
    r = client.get("/api/search", params={"q": MISSING, **extra})
    assert r.status_code == 200 and r.json()["count"] == 0

    assert gap_log.pending() == 0
    assert _landed(app.db) == {}


def test_web_search_by_tag_only_is_not_recorded(searcher):
    client, _, app = searcher
    assert client.get("/api/search", params={"tag": MISSING}).status_code == 200

    assert gap_log.pending() == 0


# ── 工具面：MCP / REST 镜像 / 站内问答共用 tools.call ──────────────


def test_mcp_search_kb_recorded_as_mcp(searcher):
    client, token, app = searcher
    out = mcp_call(app(), token, "search_kb", {"query": MISSING})
    assert out["count"] == 0

    assert _landed(app.db) == {("query", MISSING): (1, "mcp")}


def test_mcp_search_kb_subset_records_the_dropped_terms(searcher):
    _, token, app = searcher
    out = mcp_call(app(), token, "search_kb", {"query": f"Customer {MISSING}"})
    assert out["match"] == "subset"

    assert _landed(app.db) == {("term", MISSING): (1, "mcp")}


@pytest.mark.parametrize("extra", [{"service": "crm"}, {"zone": "business"}, {"evidence": "code"}, {"stale_before": "2000-01-01"}])
def test_mcp_search_kb_with_filter_is_not_recorded(searcher, extra):
    _, token, app = searcher
    mcp_call(app(), token, "search_kb", {"query": MISSING, **extra})

    assert gap_log.pending() == 0


def test_rest_tool_search_kb_recorded_as_web(searcher):
    client, _, app = searcher
    r = client.post("/api/tools/search_kb", json={"query": MISSING})
    assert r.status_code == 200 and r.json()["result"]["count"] == 0

    assert _landed(app.db) == {("query", MISSING): (1, "网页")}


def test_chat_search_kb_recorded_as_ask(indexed_mini):
    conn, _ = indexed_mini
    viewer = viewer_for("amy", ["admin"])

    result = tools.call(conn, viewer, "search_kb", None, toolspec.ToolContext(surface=toolspec.CHAT), query=MISSING)

    assert result["count"] == 0
    gap_log.flush(conn)
    assert {(r["kind"], r["text"], r["n"], r["channels"]) for r in conn.execute("SELECT * FROM kb_gap")} == {
        ("query", MISSING, 1, "问答")
    }


def test_triage_surface_and_direct_calls_not_recorded(indexed_mini):
    conn, _ = indexed_mini
    viewer = viewer_for("amy", ["admin"])

    tools.call(conn, viewer, "search_kb", None, toolspec.ToolContext(surface=toolspec.TRIAGE), query=MISSING)
    tools.call(conn, viewer, "search_kb", query=MISSING)  # 库内直接调用：没有 ctx
    tools.call(conn, viewer, "search_kb", None, None, query=MISSING)

    assert gap_log.pending() == 0


def test_other_tools_are_not_recorded(indexed_mini):
    conn, _ = indexed_mini
    viewer = viewer_for("amy", ["admin"])

    tools.call(conn, viewer, "get_doc", None, toolspec.ToolContext(surface=toolspec.CHAT), basename=MISSING)
    tools.call(conn, viewer, "find_api", None, toolspec.ToolContext(surface=toolspec.CHAT), path_pattern=MISSING)

    assert gap_log.pending() == 0


# ── 不存是谁搜的 / 记录出了岔子不拖累搜索 ──────────────────────────


def test_buffer_keys_hold_no_username(searcher):
    client, token, app = searcher
    client.get("/api/search", params={"q": f"{MISSING}a"})
    client.get("/api/search", params={"q": f"Customer {MISSING}b"})
    client.post("/api/tools/search_kb", json={"query": f"{MISSING}c"})
    mcp_call(app(), token, "search_kb", {"query": f"{MISSING}d"})
    assert gap_log.pending() == 4

    assert SOMEONE not in repr(gap_log._buffer)
    c = connect(app.db)
    try:
        gap_log.flush(c)
        assert SOMEONE not in repr([tuple(r) for r in c.execute("SELECT * FROM kb_gap")])
    finally:
        c.close()


def test_a_broken_recorder_never_fails_a_search_or_a_tool_call(searcher, indexed_mini, monkeypatch):
    client, token, app = searcher

    def boom(*args, **kwargs):
        raise RuntimeError("记录那头坏了")

    monkeypatch.setattr(gap_log, "normalize", boom)

    assert client.get("/api/search", params={"q": MISSING}).status_code == 200
    assert client.post("/api/tools/search_kb", json={"query": MISSING}).status_code == 200
    assert mcp_call(app(), token, "search_kb", {"query": MISSING})["count"] == 0
    conn, _ = indexed_mini
    viewer = viewer_for("amy", ["admin"])
    assert tools.call(conn, viewer, "search_kb", None, toolspec.ToolContext(surface=toolspec.CHAT), query=MISSING)[
        "count"
    ] == 0
    assert gap_log.pending() == 0


def test_the_recording_helper_itself_cannot_fail_a_tool_call(indexed_mini):
    """守卫（ctx 为空 / 面不对）与取结果字段都在 try 里：传进来的东西再离谱也不抛。"""
    conn, _ = indexed_mini
    viewer = viewer_for("amy", ["admin"])

    tools._note_search_gap(viewer, object(), {"query": MISSING}, {"count": 0, "match": "any", "dropped": []})
    tools._note_search_gap(viewer, None, {"query": MISSING}, {"count": 0, "match": "any", "dropped": []})
    ctx = toolspec.ToolContext(surface=toolspec.CHAT)
    tools._note_search_gap(viewer, ctx, {"query": MISSING}, None)  # 结果不是预期的形状
    tools._note_search_gap(object(), ctx, {"query": MISSING}, {"count": 0, "match": "any", "dropped": []})  # 没有 user_id

    assert gap_log.pending() == 0
