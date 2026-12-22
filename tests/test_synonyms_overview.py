"""给维护词表的人的工具：词表概况（几组、几个词、哪些行写错了）、
逐组核对（每个词字面与按短语各命中几篇、整组比只搜第一个词多找到什么），以及接到库健康接口与命令行
``canon synonyms`` 上的样子。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from synonym_helpers import LEXICON_PATH, doc, lexicon_doc, make_kb, reindex

from canon.cli import main
from canon.core.config import Settings
from canon.identity.access import Viewer, viewer_for
from canon.query.synonyms import overview, report
from canon.web.app import create_app

#: 第二行的「存款」与第一行撞了：一条问题，第二行只剩「储蓄」——2 组、4 个词
WITH_ISSUE = lexicon_doc("| 付款、存款 | deposit | |", "| 存款、储蓄 | | |")
#: 「用户分组」字面与短语都只命中甲；「user group」字面只有丁，短语还命中丙的下划线写法
ACCOUNT_GROUP = {
    LEXICON_PATH: lexicon_doc("| 用户分组、user group | | |"),
    "a/a.md": doc("甲", "用户分组配置"),
    "a/b.md": doc("乙", "用户开立之后，过了很久，再做分组"),
    "a/c.md": doc("丙", "字段 user_group 的含义"),
    "a/d.md": doc("丁", "User Group 一览"),
}


# ── 概况与逐组核对 ─────────────────────────────────────────────────


def test_overview_counts_groups_terms_and_lists_issues(conn, tmp_path):
    reindex(conn, make_kb(tmp_path, {LEXICON_PATH: lexicon_doc("| 付款、存款 | deposit | |", "| 存款、储蓄 | | |")}))
    o = overview(conn)
    assert (o["path"], o["basename"], o["exists"], o["groups"], o["terms"]) == ("00-检索同义词表.md", "00-检索同义词表", True, 2, 4)
    assert [(i["table"], i["row"], i["term"]) for i in o["issues"]] == [(1, 2, "存款")] and o["issues"][0]["problem"]


def test_overview_without_the_document(conn, tmp_path):
    reindex(conn, make_kb(tmp_path, {"a/x.md": doc("甲", "付款")}))
    assert overview(conn) == {"path": "00-检索同义词表.md", "basename": "00-检索同义词表", "exists": False, "groups": 0, "terms": 0, "issues": []}


def test_overview_and_report_before_any_indexing_or_without_the_table(conn, tmp_path):
    # 从没索引过：meta 里没有问题清单；表被丢了：照样按没有词表算，不抛
    assert overview(conn)["issues"] == [] and report(conn) == []
    reindex(conn, make_kb(tmp_path, {LEXICON_PATH: WITH_ISSUE}))
    conn.execute("DROP TABLE synonym_term")
    o = overview(conn)
    assert (o["exists"], o["groups"], o["terms"]) == (True, 0, 0) and report(conn) == []


def test_report_shows_what_each_term_and_each_group_reaches(conn, tmp_path):
    reindex(conn, make_kb(tmp_path, {LEXICON_PATH: lexicon_doc("| 用户分组、user group | | |"),
        "a/a.md": doc("甲", "用户分组配置"), "a/b.md": doc("乙", "用户开立之后，过了很久，再做分组"),
        "a/c.md": doc("丙", "字段 user_group 的含义"), "a/d.md": doc("丁", "User Group 一览")}))
    (g,) = report(conn)
    by = {t["text"]: t for t in g["terms"]}
    assert (by["用户分组"]["tokens"], by["用户分组"]["literal"], by["用户分组"]["phrase"]) == (["用户", "分组"], 1, 1)
    assert (by["user group"]["literal"], by["user group"]["phrase"]) == (1, 2)     # 字面只有丁；短语还命中丙的下划线写法
    assert (g["first"], g["expanded"]) == (1, 3) and set(g["extra"]) == {"丙", "丁"}


def test_report_follows_the_document_order_and_counts_oneway_terms_in_the_group(conn, tmp_path):
    reindex(conn, make_kb(tmp_path, {
        LEXICON_PATH: lexicon_doc("| 付款、存款 | deposit | |", "| 存款、储蓄 | | |"),
        "a/a.md": doc("甲", "付款"), "a/b.md": doc("乙", "deposit"), "a/c.md": doc("丙", "储蓄"),
    }))
    first, second = report(conn)
    assert (first["table"], first["row"], second["table"], second["row"]) == (1, 1, 1, 2)
    assert [(t["text"], t["kind"]) for t in first["terms"]] == [("付款", "eq"), ("存款", "eq"), ("deposit", "oneway")]
    assert (first["first"], first["expanded"], first["extra"]) == (1, 2, ["乙"])
    assert ([t["text"] for t in second["terms"]], second["first"], second["expanded"], second["extra"]) == (["储蓄"], 1, 1, [])


# ── 库健康接口 ────────────────────────────────────────────────────

#: 看得见 a/、看不见根目录（词表在根级）
NARROW = Viewer(user_id="n", roles=("narrow",), scopes=(("narrow", (("a", True),)),))


@pytest.fixture
def health(conn, tmp_path):
    """词表（带一条问题）+ 一篇 a/ 下的文档全量索引好；返回 ``make(viewer)`` → 打这个库的客户端（照
    tests/test_synonyms_entrypoints.py 的 ``web``）。"""
    kb = make_kb(tmp_path, {LEXICON_PATH: WITH_ISSUE, "a/x.md": doc("甲", "付款")})
    reindex(conn, kb)
    settings = Settings(kb_root=kb, db_path=tmp_path / "index.db", writeback_enabled=True)
    opened: list[TestClient] = []

    def make(viewer: Viewer) -> TestClient:
        client = TestClient(create_app(settings, viewer=viewer))
        client.__enter__()
        opened.append(client)
        return client

    yield make
    for client in opened:
        client.__exit__(None, None, None)


def test_health_shows_the_lexicon_only_to_those_who_see_the_root(conn, health):
    admin = health(viewer_for("boss", ["admin"]))
    body = admin.get("/api/health/all").json()
    assert body["synonyms"] == overview(conn) and {"broken", "frontmatter", "stale", "orphan"} <= set(body)
    assert admin.get("/api/health/synonyms").json() == {"synonyms": overview(conn)}

    narrow = health(NARROW)
    body = narrow.get("/api/health/all").json()
    assert set(body) == {"broken", "frontmatter", "stale", "orphan"}
    assert narrow.get("/api/health/synonyms").status_code == 404


#: 非管理员、规则里放行了根目录（根目录照字面写 "."）——种子角色 dev / qa / product / ops 都是这样
ROOTED = Viewer(user_id="r", roles=("rooted",), scopes=(("rooted", ((".", True), ("a", True))),))


def test_health_shows_the_lexicon_to_a_non_admin_who_sees_the_root(conn, health):
    rooted = health(ROOTED)
    body = rooted.get("/api/health/all").json()
    assert body["synonyms"] == overview(conn) and {"broken", "frontmatter", "stale", "orphan"} <= set(body)
    response = rooted.get("/api/health/synonyms")
    assert response.status_code == 200 and response.json() == {"synonyms": overview(conn)}


# ── 命令行 ───────────────────────────────────────────────────────


def _synonyms(tmp_path, capsys, name, files, *args) -> str:
    """建一个库（``tmp_path / name``）、``index``、再 ``synonyms *args``，返回 stdout。"""
    kb = make_kb(tmp_path / name, files)
    base = ["--kb-root", str(kb), "--db", str(tmp_path / f"{name}.db")]
    assert main([*base, "index"]) == 0
    capsys.readouterr()
    assert main([*base, "synonyms", *args]) == 0
    return capsys.readouterr().out


def test_cli_prints_the_overview_and_the_report(tmp_path, capsys):
    out = _synonyms(tmp_path, capsys, "issue", {LEXICON_PATH: WITH_ISSUE})
    assert all(s in out for s in ("00-检索同义词表.md", "2 组", "4 个词", "存款")), out
    assert "第 1 张表第 2 行" in out, out

    out = _synonyms(tmp_path, capsys, "none", {"a/x.md": doc("甲", "付款")})
    assert "还没有同义词表" in out and "00-检索同义词表.md" in out, out

    out = _synonyms(tmp_path, capsys, "report", ACCOUNT_GROUP, "--report")
    (group,) = [b for b in out.split("\n\n") if "第 1 张表第 1 行" in b]
    lines = group.splitlines()
    assert "用户分组" in lines[0] and "1 篇" in lines[0] and "3 篇" in lines[0], group     # first / expanded
    (zh,) = [ln for ln in lines if ln.strip().startswith("用户分组")]
    (en,) = [ln for ln in lines if ln.strip().startswith("user group")]
    assert all(s in zh for s in ("用户 / 分组", "字面 1", "短语 1")), zh
    assert all(s in en for s in ("user / group", "字面 1", "短语 2")), en
    (extra,) = [ln for ln in lines if "多出来" in ln]
    assert "丙" in extra and "丁" in extra and "甲" not in extra, group


def test_cli_report_says_which_way_the_two_counts_are_apart(tmp_path, capsys):
    # 三篇都写「user_group」「信用金额」「attribute」：user group 字面 0、短语 3（下划线写法也算上了）；
    # 信用金字面 3、短语 0（被切成「信用 / 金额」，这个词搜不全——只有它是警告）；IB 字面 3、短语 0（attribute 的一部分）
    files = {LEXICON_PATH: lexicon_doc("| 用户分组、user group | | |", "| 信用金 | | |", "| IB、渠道合作方 | | |"),
             **{f"a/{n}.md": doc(n, "字段 user_group 的含义，信用金额的上限，attribute 列表") for n in ("x", "y", "z")}}
    out = _synonyms(tmp_path, capsys, "far", files, "--report")

    def line(head):
        (ln,) = [ln for ln in out.splitlines() if ln.strip().startswith(head)]
        return ln

    assert line("user group").endswith("字面 0 · 短语 3  · 整词多：下划线、大小写等写法也算上了，看「多出来的」是不是想要的"), out
    assert line("信用金").endswith("字面 3 · 短语 0  ⚠ 字面多、整词少：正文里多半被切成了别的样子，这个词搜不全"), out
    assert line("IB").endswith("字面 3 · 短语 0  · 字面多：多半是别的词的一部分（如 ib 之于 attribute），不碍事"), out
    assert line("用户分组").endswith("字面 0 · 短语 0") and out.count("⚠") == 1, out


def test_cli_says_whole_document_when_no_group_was_read(tmp_path, capsys):
    # 表头写成「同义词」：一组词都没读到，不能报「0 组 · 没有问题」
    lex = "# 检索同义词表\n\n| 同义词 | 说明 |\n|---|---|\n| 付款、存款 | |\n"
    out = _synonyms(tmp_path, capsys, "nogroup", {LEXICON_PATH: lex})
    assert "0 组" in out and "整篇：没有读到任何一组词：要有一张表头第一格是「等价词」的表" in out, out
    assert "没有问题" not in out, out


def test_cli_says_whole_document_for_a_parse_failure(tmp_path, capsys, monkeypatch):
    # 整篇解析失败的那条问题坐标是第 0 张表第 0 行：要说「整篇」，不说「第 0 张表第 0 行」
    monkeypatch.setattr("canon.parse.synonyms.parse_synonym_doc", lambda body: 1 / 0)
    out = _synonyms(tmp_path, capsys, "broken", {LEXICON_PATH: WITH_ISSUE})
    assert "整篇" in out and "ZeroDivisionError" in out and "第 0 张表" not in out, out
