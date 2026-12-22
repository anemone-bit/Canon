"""改名时一起改写反链：四种链接形式、同一个 commit、反链不可写时不能勾、审核人再验一遍。"""

from __future__ import annotations

import pytest

from conftest import commit_file, git, parse_trailers
from canon.core.db import connect, init_schema
from canon.identity.access import set_role_write_scopes, viewer_for
from canon.identity.users import create_user
from canon.writeback import linkrewrite as L
from canon.writeback import proposals as P
from canon.writeback.gates import GateItem, run_changeset_gates
from canon.writeback.publish import publish
from canon.writeback.sync import sync

DB = "program/databases/crm-库表结构.md"
NEW_DB = "program/databases/crm-数据库表.md"
FLOW = "business_documentation/platform/crm/crm-业务与数据流转.md"
ALL_FORMS = "business_documentation/platform/crm/crm-链接大全.md"
PAGES = "program/pages/crm-管理端界面地图.md"
EVERYWHERE = {"dev": (("program", True), ("business_documentation", True), ("requirements", True))}
WRITER = viewer_for("lisi", ["dev"], write_allowed=True, write_rules=EVERYWHERE)
PROGRAM_ONLY = viewer_for("zhao", ["dev"], write_allowed=True, write_rules={"dev": (("program", True),)})
BOSS = viewer_for("boss", ["admin"], write_allowed=True)

#: 一篇把各种写法都用上的反链文档。「示例」之后的那一段（行内代码、围栏、别的文档）一处都不该动
LINKS = (
    "---\ntitle: 链接大全\nservice: crm\nevidence: 源码核实\nupdated: 2026-10-01\n---\n\n"
    "# 链接大全\n\n"
    "裸名 [[crm-库表结构]]，别名 [[crm-库表结构|库表]]，小节 [[crm-库表结构#字段]]，\n"
    "路径 [[program/databases/crm-库表结构]]，带后缀 [[crm-库表结构.md]]，嵌入 ![[crm-库表结构]]。\n\n"
    "| 列 | 链接 |\n|---|---|\n| a | [[crm-库表结构\\|表格里的别名]] |\n\n"
    "示例 `[[crm-库表结构]]` 不动，[[crm-业务与数据流转]] 也不动。\n\n"
    "```text\n[[crm-库表结构]]\n```\n"
)


def _expected(text: str, new: str = "crm-数据库表") -> str:
    head, tail = text.split("示例", 1)
    return head.replace("crm-库表结构", new) + "示例" + tail


def _rename(conn, viewer, **kw):
    return P.submit(
        conn, viewer, kind="move", target_basename="crm-库表结构", target_zone="program/databases",
        target_filename="crm-数据库表.md", rationale="改个更直白的名字", **kw,
    )


def _gate(p, name):
    return next(g for g in p.gate_report if g["gate"] == name)


# ── 纯函数：怎么改 ───────────────────────────────────────────────


def test_every_form_of_a_link_is_rewritten_on_a_rename():
    new, n = L.rewrite_wikilinks(LINKS, "crm-库表结构", new_path=NEW_DB)
    assert new == _expected(LINKS)
    assert n == 7, "裸名、别名、小节、路径、.md 后缀、嵌入、表格里的 \\| 别名"


def test_a_directory_move_only_rewrites_path_links():
    new, n = L.rewrite_wikilinks(LINKS, "crm-库表结构", new_path="program/databases/old/crm-库表结构.md")
    assert n == 1
    assert "[[program/databases/old/crm-库表结构]]" in new
    assert new.count("[[crm-库表结构") == LINKS.count("[[crm-库表结构"), "裸名按名解析，只换目录不受影响"


def test_frontmatter_and_lookalikes_are_not_touched():
    text = '---\nrelated: "[[crm-库表结构]]"\nupdated: 2026-10-01\n---\n见 [[crm-库表结构外传]] 与 [[crm-库表结构]]\n'
    new, n = L.rewrite_wikilinks(text, "crm-库表结构", new_path=NEW_DB)
    assert n == 1
    assert new == text.replace("与 [[crm-库表结构]]", "与 [[crm-数据库表]]")


def test_an_anchor_only_link_is_not_a_backlink():
    new, n = L.rewrite_wikilinks("本页 [[#crm-库表结构]]\n", "crm-库表结构", new_path=NEW_DB)
    assert (new, n) == ("本页 [[#crm-库表结构]]\n", 0)


# ── 提交：能不能勾 ───────────────────────────────────────────────


def test_a_rename_without_rewriting_is_stopped_by_the_backlink_gate(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(P.Rejected) as exc:
        _rename(conn, WRITER)
    assert "断链" in str(exc.value)


def test_a_rename_with_rewrite_links_passes_the_gates(indexed_mini):
    conn, _ = indexed_mini
    p = _rename(conn, WRITER, rewrite_links=True)
    assert p.rewrite_links is True and p.status == "pending"
    assert _gate(p, "inbound_links")["ok"] is True, "闸门 7 按改写后的状态判"
    plan = L.plan_from_index(conn, "crm-库表结构", new_path=NEW_DB)
    assert [(r.path, r.count) for r in plan] == [(FLOW, 1)]


def test_backlinks_you_cannot_write_mean_you_cannot_tick_it(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(P.NotAllowed) as exc:
        _rename(conn, PROGRAM_ONLY, rewrite_links=True)
    assert "不能写" in str(exc.value) and "admin" in str(exc.value)
    assert exc.value.kind == "links_blocked"
    assert P.list_proposals(conn) == [], "一条都没进队列"


def test_propose_edit_tells_the_agent_the_backlinks_are_blocked(indexed_mini):
    """MCP 出口：NotAllowed 上挂的 links_blocked 盖过「没有可写的权限」的默认 code。"""
    from canon.agent import tools

    conn, _ = indexed_mini
    out = tools.propose_edit(
        conn, PROGRAM_ONLY, kind="move", basename="crm-库表结构", zone="program/databases",
        filename="crm-数据库表.md", rationale="改个更直白的名字", rewrite_links=True,
    )
    assert out["accepted"] is False and out["code"] == "links_blocked", out
    assert "不能写" in out["reason"] and "gate_report" not in out


def test_a_directory_move_with_path_links_needs_the_rewrite_too(indexed_mini):
    conn, _ = indexed_mini
    move = {"kind": "move", "target_basename": "crm-管理端界面地图", "target_zone": "program/pages", "target_dir": "admin", "rationale": "归到 admin 下"}
    with pytest.raises(P.Rejected):
        P.submit(conn, WRITER, **move)
    p = P.submit(conn, WRITER, rewrite_links=True, **move)
    assert _gate(p, "inbound_links")["ok"] is True


@pytest.mark.parametrize("fixed", [True, False])
def test_gate_7_accepts_path_links_already_pointing_at_the_new_place(indexed_mini, mini_kb, fixed):
    """只换目录时，改指新位置的路径链接不算断链；还指着旧位置的照拦。"""
    conn, _ = indexed_mini
    old = (mini_kb / FLOW).read_bytes().decode("utf-8").replace("\r\n", "\n")
    new_stem = "program/pages/admin/crm-管理端界面地图"
    content = old.replace("[[program/pages/crm-管理端界面地图]]", f"[[{new_stem}]]") if fixed else old + "\n补一行\n"
    move = GateItem("move", "crm-管理端界面地图", PAGES, new_path=f"{new_stem}.md")
    edit = GateItem("edit", "crm-业务与数据流转", FLOW, content=content, old_text=old)
    reports = run_changeset_gates(conn, [move, edit], BOSS, check_write=False)
    gate = next(g for g in reports[0].results if g.gate == "inbound_links")
    assert gate.ok is fixed, gate.message


def test_the_http_refusal_is_a_403(make_account, login, live_app):
    make_account("dev1", ["dev"])
    c = connect(live_app.db)
    init_schema(c)
    set_role_write_scopes(c, "dev", [("program", True)])
    c.close()
    r = login("dev1").post(
        "/api/proposals",
        json={
            "kind": "move", "target_basename": "crm-库表结构", "target_zone": "program/databases",
            "target_filename": "crm-数据库表.md", "rationale": "改名", "rewrite_links": True,
        },
    )
    assert r.status_code == 403 and "不能写" in r.json()["detail"]["reason"]


# ── 审核：按审核人再验一遍 ──────────────────────────────────────


def test_the_reviewer_must_be_able_to_write_every_rewritten_backlink(indexed_mini):
    conn, _ = indexed_mini
    p = _rename(conn, WRITER, rewrite_links=True)
    assert P.can_review(conn, PROGRAM_ONLY, p) is True, "源和目标都在 program 下，审得了这次移动"
    with pytest.raises(ValueError) as exc:
        P.approve(conn, PROGRAM_ONLY, p.id, "好")
    assert "反链" in str(exc.value) and exc.value.kind == "links_blocked"
    assert P.get(conn, p.id).status == "pending"
    assert P.approve(conn, BOSS, p.id, "好").status == "approved_pending_push"


# ── 落库：同一个 commit ─────────────────────────────────────────


@pytest.fixture
def kb(wb):
    create_user(wb.conn, "boss", "pw-123456", roles=["admin"], display_name="老板")
    create_user(wb.conn, "lisi", "pw-123456", roles=["dev"], display_name="李四")
    set_role_write_scopes(wb.conn, "dev", list(EVERYWHERE["dev"]))
    commit_file(wb.repo, ALL_FORMS, LINKS, "加一篇链接大全", push=True)
    sync(wb.conn, wb.settings)
    return wb


def _text(kb, rel):
    return (kb.repo / rel).read_bytes().decode("utf-8").replace("\r\n", "\n")


def _name_status(kb):
    out = git(kb.repo, "-c", "core.quotepath=false", "show", "--name-status", "-M", "--format=", "HEAD")
    return {tuple([parts[0][0], *parts[1:]]) for parts in (line.split("\t") for line in out.splitlines() if line)}


def test_the_move_and_every_rewrite_land_in_one_commit(kb):
    before = int(git(kb.repo, "rev-list", "--count", "HEAD"))
    moved_bytes = (kb.repo / DB).read_bytes()
    p = _rename(kb.conn, WRITER, rewrite_links=True)
    approved = P.approve(kb.conn, BOSS, p.id, "改得好")
    sha = publish(kb.conn, kb.settings, approved, BOSS)

    assert int(git(kb.repo, "rev-list", "--count", "HEAD")) == before + 1, "只多一个 commit"
    assert git(kb.origin, "rev-parse", "main").strip() == sha
    assert _name_status(kb) == {("R", DB, NEW_DB), ("M", FLOW), ("M", ALL_FORMS)}
    assert (kb.repo / NEW_DB).read_bytes() == moved_bytes, "移动本身不碰内容"
    assert _text(kb, ALL_FORMS) == _expected(LINKS), "四种形式（及其变体）一次改完，代码里的示例不动"
    flow = _text(kb, FLOW)
    assert "[[crm-数据库表]]" in flow and "[[program/pages/crm-管理端界面地图]]" in flow

    body = git(kb.repo, "log", "-1", "--format=%B")
    assert "一起改写了 2 篇文档里指向它的链接。" in body
    t = parse_trailers(body)
    assert t["Change-Type"] == ["proposal"] and t["Proposal"] == [str(p.id)]
    assert kb.conn.execute("SELECT count(*) FROM link WHERE target_raw = 'crm-库表结构'").fetchone()[0] == 0
    assert P.get(kb.conn, p.id).status == "merged"


def test_a_directory_move_rewrites_only_the_path_link(kb):
    p = P.submit(
        kb.conn, WRITER, kind="move", target_basename="crm-管理端界面地图", target_zone="program/pages",
        target_dir="admin", rationale="归到 admin 下", rewrite_links=True,
    )
    publish(kb.conn, kb.settings, P.approve(kb.conn, BOSS, p.id, "好"), BOSS)
    assert _name_status(kb) == {("R", PAGES, "program/pages/admin/crm-管理端界面地图.md"), ("M", FLOW)}
    assert "[[program/pages/admin/crm-管理端界面地图]]" in _text(kb, FLOW)
