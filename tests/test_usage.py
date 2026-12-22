"""使用日志：每次用工具、问答、登录、git 拉推，往 stderr 打一行「使用 …」，给 docker logs 里 grep。

格式：``<时间> 使用 <用户> <IP> <渠道> <做了什么> <结果> [耗时] [键=值…]``。这里不看时间与耗时的具体值。
"""

from __future__ import annotations

import logging
import time

import pytest
from fastapi.testclient import TestClient

from conftest import mcp_call
from test_git_http import _basic
from test_web_agent import Scripted, _app, patch_provider
from canon.agent.llm.base import Stop, TextDelta, ToolCallArgsDelta, ToolCallStart
from canon.core import usage
from canon.web.app import create_app


@pytest.fixture
def lines():
    """收集 canon.usage 打出的每一行（它不往根 logger 传，caplog 抓不到）。"""
    got: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            got.append(record.getMessage())

    handler = Grab()
    logger = logging.getLogger("canon.usage")
    logger.addHandler(handler)
    try:
        yield got
    finally:
        logger.removeHandler(handler)


def _only(lines, needle, *, wait: float = 0):
    """恰好一行含 ``needle``。``wait``：真 HTTP 服务那边，响应发完之后才打日志，客户端可能先返回，等一会儿。"""
    deadline = time.monotonic() + wait
    while True:
        hits = [line for line in lines if needle in line]
        if hits or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    assert len(hits) == 1, f"想要恰好一行含 {needle!r}，实际：{lines}"
    return hits[0]


# ── 格式 ────────────────────────────────────────────────────────


def test_the_line_keeps_a_fixed_order_and_folds_whitespace():
    text = usage.line(
        user="wendy",
        ip="192.168.4.20",
        channel="mcp",
        what="search_kb",
        status=usage.OK,
        seconds=0.035,
        detail={"query": "订单\n入账  调用方", "limit": "20", "空的": "", "没有": None},
    )
    assert text == "wendy 192.168.4.20 mcp search_kb 成功 35ms query=订单 入账 调用方 limit=20"


def test_unknown_user_and_ip_and_long_values():
    text = usage.line(user=None, ip="", channel="git", what="推送", status=usage.UNAUTHENTICATED, detail={"x": "长" * 200})
    assert text.startswith("? - git 推送 未认证 x=")
    assert text.endswith("…") and len(text.split("x=", 1)[1]) == usage.VALUE_CAP


def test_durations():
    assert usage.duration(0.0123) == "12ms"
    assert usage.duration(41.26) == "41.3s"


def test_doc_read_counts_every_successful_get_doc_whatever_arguments_it_had():
    """成功的 get_doc 不管带不带 section / raw 都是「读了这篇」：MCP 说明推荐的路径是 search_kb(outline=True)
    → get_doc(section=…)，根本没有不带参数的那次。同一个人 10 分钟内重复读同一篇只算一次，那是 ``usage_stats`` 的事。"""
    ok = {"ok": True, "basename": "crm-Customer"}
    for args in (
        {"basename": "crm-Customer"},
        {"basename": "crm-Customer", "section": None, "raw": False},
        {"basename": "crm-Customer", "section": "字段"},
        {"basename": "crm-Customer", "raw": True},
        {"basename": "crm-Customer", "section": "字段", "raw": True},
    ):
        assert usage.doc_read("get_doc", ok, args) == "crm-Customer", args
    # 原有的口径不变
    assert usage.doc_read("search_kb", ok, {"basename": "crm-Customer"}) is None
    assert usage.doc_read("get_doc", None, {"basename": "crm-Customer"}) is None
    assert usage.doc_read("get_doc", {"ok": False}, {"basename": "crm-Customer"}) is None
    assert usage.doc_read("get_doc", {"found": True}, {"basename": "from-args"}) == "from-args"


def test_doc_read_does_not_count_a_get_doc_that_came_back_with_an_error():
    """section 对不上时 get_doc 回 ``{"error": …, "outline": …}``（没有 ok: False），没读到那一节，不算一次阅读；
    网页上同样的情况是 404，本来就不计。"""
    miss = {"basename": "crm-Customer", "error": "没有名为 '不存在' 的小节", "outline": []}
    assert usage.doc_read("get_doc", miss, {"basename": "crm-Customer", "section": "不存在"}) is None
    # 同样的返回里没有 error（成功取到小节）还是算
    hit = {"basename": "crm-Customer", "section_path": ["字段"], "outline": []}
    assert usage.doc_read("get_doc", hit, {"basename": "crm-Customer", "section": "字段"}) == "crm-Customer"


def test_record_never_raises(monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("日志坏了")

    monkeypatch.setattr(usage.log, "info", boom)
    usage.record(user="a", ip="b", channel="mcp", what="x", status=usage.OK)


# ── MCP ─────────────────────────────────────────────────────────


def test_mcp_success_and_refusal_each_get_a_line(wb_live, lines):
    client = wb_live()
    rw = wb_live.account("lisi", ["dev"], write_rules={"dev": [("program", True)]}, can_write=True)
    ro = wb_live.account("wang", ["dev"])
    mcp_call(client, rw, "get_doc", {"basename": "crm-Customer"})
    line = _only(lines, "get_doc")
    assert line.startswith("lisi testclient mcp get_doc 成功 ")
    assert "basename=crm-Customer" in line

    out = mcp_call(client, ro, "write_kb", {"message": "改一下", "changes": [{"op": "edit"}]})
    assert out["ok"] is False
    refused = _only(lines, "write_kb")
    assert refused.startswith("wang testclient mcp write_kb 被拒 ")
    assert "原因=" in refused and "changes=<1 项>" in refused


def test_mcp_with_a_bad_token_is_logged_as_unauthenticated(wb_live, lines):
    client = wb_live()
    r = client.post(
        "/mcp/",
        headers={"Authorization": "Bearer no-such-token", "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert r.status_code == 401
    assert _only(lines, " mcp ").startswith("? testclient mcp - 未认证")


def test_mcp_without_any_token_is_not_logged(wb_live, lines):
    client = wb_live()
    assert client.post("/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401
    assert lines == []


# ── 网页上的工具 ────────────────────────────────────────────────


def test_rest_tools(app_client, lines):
    assert app_client.post("/api/tools/search_kb", json={"query": "crm"}).status_code == 200
    assert " 网页 search_kb 成功 " in _only(lines, "search_kb")
    assert app_client.post("/api/tools/search_kb", json={"nope": 1}).status_code == 422
    assert " 网页 search_kb 被拒 " in lines[-1]
    assert app_client.post("/api/tools/no_such_tool", json={}).status_code == 404
    assert " 网页 no_such_tool 被拒 " in lines[-1] and "原因=没有这个工具" in lines[-1]


# ── 问答 ────────────────────────────────────────────────────────


def test_one_line_per_question(tmp_path, mini_kb, monkeypatch, lines):
    app, _ = _app(tmp_path, mini_kb)
    patch_provider(
        monkeypatch,
        Scripted(
            [
                ToolCallStart(id="c1", name="get_doc"),
                ToolCallArgsDelta(id="c1", fragment='{"basename": "crm-库表结构"}'),
                Stop("tool_use"),
            ],
            [TextDelta("见 [[crm-库表结构]]"), Stop("end_turn")],
        ),
    )
    with TestClient(app) as client:
        r = client.post("/api/agent/ask", json={"messages": [{"role": "user", "content": "订单表"}]})
    assert r.status_code == 200
    line = _only(lines, " 问答 ")
    assert line.startswith("henry testclient 问答 提问 成功 ")
    assert "步数=1" in line and "结束=end_turn" in line and "工具=get_doc" in line


# ── 登录 ────────────────────────────────────────────────────────


def test_login_success_and_failure(live_app, make_account, lines):
    make_account("bonny", ["dev"])
    client = live_app()
    assert client.post("/api/session", json={"username": "bonny", "password": "错的"}).status_code == 401
    assert client.post("/api/session", json={"username": "bonny", "password": "pw-123456"}).status_code == 200
    assert lines[0].startswith("bonny testclient 网页 登录 被拒 ")
    assert lines[1].startswith("bonny testclient 网页 登录 成功")


# ── git ─────────────────────────────────────────────────────────

REFS = "/git/canon.git/info/refs"


def test_git_auth_outcomes(http_kb, lines):
    with TestClient(create_app(http_kb.make())) as c:
        assert c.get(REFS, params={"service": "git-upload-pack"}).status_code == 401
        assert lines == [], "没带凭据的那一次是 git 的例行试探：不记"
        assert c.get(REFS, params={"service": "git-upload-pack"}, headers=_basic("boss", "错的")).status_code == 401
        assert lines[-1].startswith("boss testclient git 拉取 未认证")
        r = c.get(REFS, params={"service": "git-receive-pack"}, headers=_basic("boss", http_kb.tokens["boss_ro"]))
        assert r.status_code == 403
        assert lines[-1].startswith("boss testclient git 推送 被拒 ") and "原因=" in lines[-1]
        n = len(lines)
        assert c.get(REFS, params={"service": "git-upload-pack"}, headers=_basic("boss", http_kb.tokens["boss_rw"])).status_code == 200
        assert len(lines) == n, "info/refs 只是广告：真正的拉取 / 推送在随后的 POST 里记"


def test_git_push_and_fetch_over_real_http(http_kb, serve, git_client, tmp_path, lines):
    base = serve(create_app(http_kb.make()))
    url = f"http://boss:{http_kb.tokens['boss_rw']}@{base.removeprefix('http://')}/git/canon.git"
    work = tmp_path / "local"
    assert git_client(tmp_path, "clone", "-q", url, str(work)).returncode == 0
    assert " git 拉取 成功 " in _only(lines, "拉取", wait=5), "protocol v2 的 ls-refs 不单算一次拉取"
    (work / "新的一篇.md").write_text("# 新\n", encoding="utf-8")
    git_client(work, "add", "-A")
    git_client(work, "commit", "-qm", "本机加一篇")
    assert git_client(work, "push", "-q", "origin", "main").returncode == 0
    pushed = _only(lines, "推送", wait=5)
    assert pushed.startswith("boss 127.0.0.1 git 推送 成功 ") and "更新=" in pushed and "→" in pushed
