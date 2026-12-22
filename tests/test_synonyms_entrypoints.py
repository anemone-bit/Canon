"""检索认同义词的各个入口：网页 ``GET /api/search``、``search_kb``
（库内 ``tools.call``、REST 镜像 ``/api/tools/search_kb``、MCP 与站内问答两个面的参数表）、命令行 ``canon search``，
以及知识缺口的记录与复核。

库固定为三篇：搜「付款」原词命中 o，同义词命中 s（写的是 deposit）、w（写的是存款）。
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from synonym_helpers import LEXICON_PATH, doc, lexicon_doc, make_kb, reindex

from canon.agent import tools, toolspec
from canon.cli import main
from canon.core import gap_log
from canon.core.config import Settings
from canon.core.db import set_meta
from canon.identity.access import SINGLE_USER_VIEWER, viewer_for
from canon.query import gaps
from canon.web.app import create_app

LEX = lexicon_doc("| 付款、存款 | deposit | |", "| 提现、退款、取款 | withdrawal | |")
DOCS = {
    LEXICON_PATH: LEX,
    "a/o.md": doc("甲", "付款说明"),
    "a/s.md": doc("乙", "deposit 说明"),
    "a/w.md": doc("丙", "取款与存款"),
}
ADMIN = viewer_for("boss", ["admin"])
CHAT = toolspec.ToolContext(surface=toolspec.CHAT)
#: 库里没有这个词
MISSING = "zzqxjv"
EXPANDED = [{"term": "付款", "synonyms": ["存款", "deposit"]}]
HINT_HEAD = (
    "已按同义词扩展：付款 → 存款、deposit（多找到 2 篇）。带 via_synonym 的是同义词命中的。只要字面命中就传 exact=true。"
)


@pytest.fixture
def kb(tmp_path):
    return make_kb(tmp_path, DOCS)


@pytest.fixture
def syn(conn, kb):
    """三篇 + 词表全量索引好的连接（库文件是 ``tmp_path / "index.db"``）。"""
    reindex(conn, kb)
    return conn


@pytest.fixture
def web(tmp_path, kb, syn):
    """打同一个库的应用，Viewer 是单用户 admin（照 conftest 的 ``app_client``）。"""
    settings = Settings(kb_root=kb, db_path=tmp_path / "index.db", writeback_enabled=True)
    with TestClient(create_app(settings, viewer=SINGLE_USER_VIEWER)) as client:
        yield client


# ── 网页 ─────────────────────────────────────────────────────────


def test_web_search_reports_the_expansion_and_marks_synonym_hits(web):
    body = web.get("/api/search", params={"q": "付款"}).json()
    assert body["expanded"] == EXPANDED and body["synonym_count"] == 2
    assert [r["via_synonym"] for r in body["results"]] == [False, True, True] and body["count"] == 3


def test_web_search_exact_turns_the_lexicon_off(web):
    body = web.get("/api/search", params={"q": "付款", "exact": "1"}).json()
    assert body["expanded"] == [] and body["synonym_count"] == 0 and [r["via_synonym"] for r in body["results"]] == [False]


# ── search_kb ────────────────────────────────────────────────────


def _assert_expanded_payload(out):
    assert out["expanded"] == EXPANDED and out["synonym_count"] == 2
    assert out["hint"].startswith(HINT_HEAD)
    assert ["via_synonym" in r for r in out["results"]] == [False, True, True] and out["results"][1]["via_synonym"] is True


def test_search_kb_reports_the_expansion(syn):
    _assert_expanded_payload(tools.call(syn, ADMIN, "search_kb", query="付款"))


def test_search_kb_over_the_rest_mirror_reports_the_expansion(web):
    r = web.post("/api/tools/search_kb", json={"query": "付款"})
    assert r.status_code == 200
    _assert_expanded_payload(r.json()["result"])


def test_search_kb_exact_equals_the_payload_without_a_lexicon(syn):
    plain = tools.call(syn, ADMIN, "search_kb", query="付款", exact=True)
    assert set(plain) == {"query", "count", "match", "dropped", "results", "hint"}
    assert not any("via_synonym" in r for r in plain["results"])

    syn.execute("DELETE FROM synonym_term")
    set_meta(syn, "synonym_rev", "")
    assert tools.call(syn, ADMIN, "search_kb", query="付款") == plain


def test_two_expansions_are_joined_with_a_full_width_semicolon(syn):
    out = tools.call(syn, ADMIN, "search_kb", query="付款 提现")          # 只有 w 命中，全靠同义词
    assert out["match"] == "all" and [r["basename"] for r in out["results"]] == ["w"]
    assert out["hint"].startswith(
        "已按同义词扩展：付款 → 存款、deposit；提现 → 退款、取款、withdrawal（多找到 1 篇）。"
    )


def test_the_expansion_sentence_comes_before_the_degradation_note(syn):
    out = tools.call(syn, ADMIN, "search_kb", query="付款 qqqzzz")
    assert out["match"] == "subset" and out["dropped"] == ["qqqzzz"]
    assert out["hint"].startswith(HINT_HEAD + "注意：库里没有同时包含全部检索词的文档")


def test_the_lexicon_is_still_a_readable_rule_doc(syn):
    assert "等价词" in tools.call(syn, ADMIN, "get_doc", basename="00-检索同义词表")["body"]
    assert "00-检索同义词表" in tools.call(syn, ADMIN, "whoami")["rule_docs"]


def test_exact_is_in_the_search_kb_parameters_on_mcp_and_chat():
    from canon.agent.mcp_server import build_server

    mcp = next(t for t in build_server()._tool_manager.list_tools() if t.name == "search_kb")
    exact = mcp.parameters["properties"]["exact"]
    assert exact["type"] == "boolean" and exact["default"] is False
    assert "exact" not in mcp.parameters.get("required", [])

    chat = next(s for s in toolspec.specs(toolspec.CHAT) if s.name == "search_kb")
    assert chat.parameters["properties"]["exact"] == {"type": "boolean", "default": False}
    assert "exact" not in chat.parameters["required"]
    assert "exact=True 只按字面检索" in chat.description


# ── 命令行 ───────────────────────────────────────────────────────


@pytest.fixture
def cli(tmp_path, kb, capsys):
    """照 tests/test_cli.py：先 ``index`` 再 ``search``，返回 capsys 抓到的 (out, err)。"""
    base = ["--kb-root", str(kb), "--db", str(tmp_path / "cli.db")]
    assert main([*base, "index"]) == 0
    capsys.readouterr()

    def search(*args):
        assert main([*base, "search", *args]) == 0
        return capsys.readouterr()

    return search


def test_cli_search_tells_the_expansion_on_stderr_and_marks_synonym_hits(cli):
    got = cli("付款")
    assert "[提示] 已按同义词扩展：付款 → 存款、deposit（多找到 2 篇）" in got.err
    blocks = {b.split("\n", 1)[0]: b for b in got.out.strip().split("\n\n")}
    assert set(blocks) == {"甲", "乙", "丙"}
    assert {title for title, block in blocks.items() if "同义词命中" in block} == {"乙", "丙"}


def test_cli_search_json_stays_a_plain_list(cli):
    got = cli("付款", "--json")
    payload = json.loads(got.out)
    assert isinstance(payload, list) and [h["via_synonym"] for h in payload] == [False, True, True]
    assert "[提示] 已按同义词扩展：付款 → 存款、deposit（多找到 2 篇）" in got.err


def test_cli_search_exact_says_nothing_about_synonyms(cli):
    got = cli("付款", "--exact")
    assert "同义词" not in got.err and "同义词命中" not in got.out
    assert got.out.startswith("甲\n")


# ── 知识缺口 ─────────────────────────────────────────────────────


def test_an_exact_search_that_finds_nothing_is_not_a_gap(web, syn):
    assert web.get("/api/search", params={"q": MISSING, "exact": "1"}).json()["count"] == 0
    assert web.post("/api/tools/search_kb", json={"query": MISSING, "exact": True}).json()["result"]["count"] == 0
    assert tools.call(syn, ADMIN, "search_kb", None, CHAT, query=MISSING, exact=True)["count"] == 0
    assert gap_log.pending() == 0

    tools.call(syn, ADMIN, "search_kb", None, CHAT, query=MISSING)      # 对照：不带 exact 照常记
    assert gap_log.pending() == 1


def test_a_gap_moves_to_now_findable_once_the_lexicon_carries_the_word(conn, tmp_path):
    kb = make_kb(tmp_path, {LEXICON_PATH: lexicon_doc("| 付款、存款 | deposit | |"), "a/t.md": doc("丁", "topup 到账")})
    reindex(conn, kb)
    assert tools.call(conn, ADMIN, "search_kb", None, CHAT, query="充值")["count"] == 0
    gap_log.flush(conn)
    before = next(i for i in gaps.list_gaps(conn, ADMIN, show_all=True)["items"] if i["text"] == "充值")
    assert before["kind"] == "query" and before["resolved"] is False and before["hits"] == 0

    make_kb(tmp_path, {LEXICON_PATH: lexicon_doc("| 付款、存款 | deposit | |", "| 充值、topup | | |")})
    reindex(conn, kb)
    after = next(i for i in gaps.list_gaps(conn, ADMIN, show_all=True)["items"] if i["text"] == "充值")
    assert after["resolved"] is True and after["hits"] == 1
