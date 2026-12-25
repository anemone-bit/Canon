"""闸门在变更集上的语义：路径闸门 + 七道，各至少一正一反。"""

from __future__ import annotations

from pathlib import Path

import pytest

from canon.core.layout import parse_layout
from canon.identity.access import viewer_for
from conftest import MINI_KB
from canon.writeback.gates import (
    GATES,
    GateContext,
    GateItem,
    gate_no_sensitive,
    path_problem,
    run_changeset_gates,
    run_gates,
)

WRITER = viewer_for(
    "lisi",
    ["dev"],
    write_allowed=True,
    write_rules={"dev": (("program", True), ("business_documentation", True), ("llm", True))},
)
ADMIN_RW = viewer_for("boss", ["admin"], write_allowed=True)
ADMIN_RO = viewer_for("boss", ["admin"])
API_FM = "---\nservice: crm\ncontroller: X\nevidence: 源码核实\nupdated: 2026-10-01\n---\n"


def _gate(reports, path, gate):
    report = next(r for r in reports if r.path == path)
    return next(g for g in report.results if g.gate == gate)


def _create(path, content):
    return GateItem("create", Path(path).stem, path, content=content)


def _read(mini_kb, rel):
    return (mini_kb / rel).read_text(encoding="utf-8")


def test_the_path_gate_comes_first():
    assert GATES[0] == "path_allowed" and len(GATES) == 8


# ── 0. 路径闸门 ──────────────────────────────────────────────────


LAYOUT = parse_layout((MINI_KB / "canon.toml").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "path,word",
    [
        ("sensitive/apollo.md", "受保护目录"),
        ("program/.obsidian/x.md", "以 . 开头"),
        (".git/config.md", "以 . 开头"),
        ("program/apis/../../x.md", "以 . 开头"),
        ("program/apis/crm/x.txt", ".md"),
        ("user/偏好.md", "ignore"),
        ("USER.md", "ignore"),
        ("program//x.md", "空段"),
        ("C:/Windows/x.md", "不合法"),
        ("", "没有给出路径"),
        ("sensitive./x.md", "结尾"),  # NTFS 上 sensitive. 就是 sensitive
        ("program/apis /x.md", "结尾"),
        # NTFS 8.3 短文件名别名：开了短名的盘上 SENSIT~1 就是 sensitive。
        ("SENSIT~1/x.md", "短文件名"),
        ("sensit~1/x.md", "短文件名"),
        ("program/CRM-AP~1.md", "短文件名"),
        # 控制符 / 格式符：DEL、RLO（从右到左覆盖）、ZWSP（零宽空格）都能让看到的文件名
        # 和实际路径对不上。
        (f"program/a{chr(0x7f)}b.md", "控制/格式字符"),
        ("program/a\u202eb.md", "控制/格式字符"),
        ("program/a\u200bb.md", "控制/格式字符"),
        # * ? [ ] 是 git pathspec 的通配符魔法字符：不挡住的话，不带 --literal-pathspecs
        # 的调用会把它们当成字符类/通配符展开，落库范围就跟调用者给的路径对不上。
        ("program/crm-[ab].md", "* ? [ ]"),
        ("program/crm-a*.md", "* ? [ ]"),
        ("program/crm-a?.md", "* ? [ ]"),
        # ".md 后缀必须是小写" 原来只在 direct._create 里查，挪进
        # path_problem 之后每个落库渠道都拦得住（提案发布、贡献采纳、管理员直改都绕过
        # direct.py 直接走 engine.land）。
        ("program/apis/crm/x.MD", "小写"),
        ("program/apis/crm/x.Md", "小写"),
    ],
)
def test_paths_that_can_never_be_written(path, word):
    problem = path_problem(path, LAYOUT)
    assert problem is not None and word in problem, problem


@pytest.mark.parametrize(
    "path",
    [
        "program/apis/crm/crm-New.md",
        "business_documentation/platform/user/user-业务与数据流转.md",
        "program/apis/user/user-Login.md",
        "00-目录细则.md",
        "program/a~b.md",  # 普通 ~（不跟数字）不是短文件名别名形状，照常放行
    ],
)
def test_ordinary_paths_pass(path):
    assert path_problem(path, LAYOUT) is None, "只有**顶层** user/ 是本地专用"


def test_lowercase_suffix_rule_only_applies_to_new_paths():
    """".md 后缀必须小写" 只该管「即将新出现」的落点（create 的目标、
    move 的目的地）——edit / delete 的目标，以及 move 的**源**路径，都是库里已经存在、
    全量重建索引读得到的既有文档，哪怕文件名历史上就带着大小写不同的后缀，也不该因为
    这道闸门连带被拦下。"""
    assert path_problem("program/apis/crm/Legacy.MD", new_path=False) is None
    problem = path_problem("program/apis/crm/Legacy.MD", new_path=True)
    assert problem is not None and "小写" in problem
    # 其余检查不分新旧，两边都要过。
    assert path_problem("sensitive/Legacy.MD", LAYOUT, new_path=False) is not None


def test_an_edit_of_an_existing_non_lowercase_suffix_is_not_blocked_by_path_allowed(indexed_mini):
    conn, _ = indexed_mini
    item = GateItem(
        "edit",
        "Legacy",
        "program/apis/crm/Legacy.MD",
        content=API_FM + "\n# x\n",
    )
    reports = run_changeset_gates(conn, [item], WRITER)
    got = _gate(reports, item.path, "path_allowed")
    assert got.ok is True, got.message


def test_a_move_whose_destination_breaks_the_lowercase_suffix_rule_is_refused(indexed_mini):
    conn, _ = indexed_mini
    move = GateItem(
        "move", "crm-Customer", "program/apis/crm/crm-Customer.md", new_path="program/apis/crm/X.MD"
    )
    got = _gate(run_changeset_gates(conn, [move], WRITER), move.new_path, "path_allowed")
    assert got.ok is False and "小写" in got.message


def test_the_path_gate_checks_write_permission(indexed_mini):
    conn, _ = indexed_mini
    ok = _create("program/apis/crm/crm-New.md", API_FM + "\n# x\n")
    denied = _create("requirements/PRD/REQ-9-新.md", "---\nstatus: 草稿\nupdated: 2026-10-01\n---\n\n# x\n")
    reports = run_changeset_gates(conn, [ok, denied], WRITER)
    assert _gate(reports, ok.path, "path_allowed").ok is True
    got = _gate(reports, denied.path, "path_allowed")
    assert got.ok is False and "没有写权限" in got.message


def test_a_read_only_admin_cannot_pass_the_path_gate(indexed_mini):
    conn, _ = indexed_mini
    item = _create("llm/services/x.md", "---\nupdated: 2026-10-01\n---\n")
    assert _gate(run_changeset_gates(conn, [item], ADMIN_RO), item.path, "path_allowed").ok is False


def test_a_move_needs_both_ends_writable(indexed_mini):
    conn, _ = indexed_mini
    move = GateItem(
        "move", "crm-Customer", "program/apis/crm/crm-Customer.md", new_path="requirements/PRD/crm-Customer.md"
    )
    assert _gate(run_changeset_gates(conn, [move], WRITER), move.new_path, "path_allowed").ok is False


def test_a_move_is_blocked_when_only_the_source_dir_is_not_writable(indexed_mini):
    """目的地写得进去不够——源目录写不进去也得拦（两头都要写权限）。"""
    conn, _ = indexed_mini
    move = GateItem(
        "move", "REQ-9-旧", "requirements/PRD/REQ-9-旧.md", new_path="program/apis/crm/crm-Moved.md"
    )
    got = _gate(run_changeset_gates(conn, [move], WRITER), move.new_path, "path_allowed")
    assert got.ok is False and "没有写权限" in got.message


def test_a_move_into_sensitive_is_blocked_even_for_admin(indexed_mini):
    """sensitive/ 是路径闸门永远拦着的，不是写权限问题——admin 也过不去。"""
    conn, _ = indexed_mini
    move = GateItem(
        "move", "crm-Customer", "program/apis/crm/crm-Customer.md", new_path="sensitive/crm-Customer.md"
    )
    got = _gate(run_changeset_gates(conn, [move], ADMIN_RW), move.new_path, "path_allowed")
    assert got.ok is False and "sensitive" in got.message

    # 不查写权限（check_write=False）时也一样被 path_problem 拦下，和权限无关。
    results = run_gates(
        conn,
        {"kind": "move", "target_basename": "crm-Customer", "target_zone": "sensitive"},
        ADMIN_RW,
    )
    assert next(r for r in results if r.gate == "path_allowed").ok is False


def test_proposal_submission_does_not_check_write_permission(indexed_mini):
    conn, _ = indexed_mini
    results = run_gates(
        conn,
        {"kind": "create", "target_zone": "program/apis", "target_filename": "crm-NewThing.md", "content": API_FM},
        viewer_for("dev1", ["dev"]),
    )
    gate = next(r for r in results if r.gate == "path_allowed")
    assert gate.ok is True and "合规" in gate.message


def test_proposal_submission_still_refuses_sensitive(indexed_mini):
    conn, _ = indexed_mini
    results = run_gates(
        conn,
        {"kind": "create", "target_zone": "sensitive", "target_filename": "口令.md", "content": "# 口令\n"},
        ADMIN_RW,
    )
    assert next(r for r in results if r.gate == "path_allowed").ok is False


# ── 1. 文件名全库唯一 ────────────────────────────────────────────


def test_two_new_documents_with_the_same_name_collide(indexed_mini):
    conn, _ = indexed_mini
    a = _create("program/apis/crm/crm-Twin.md", API_FM)
    b = _create("llm/services/crm-Twin.md", "---\nupdated: 2026-10-01\n---\n")
    reports = run_changeset_gates(conn, [a, b], WRITER)
    assert _gate(reports, a.path, "unique_filename").ok is False
    assert _gate(reports, b.path, "unique_filename").ok is False


def test_a_name_freed_in_the_same_changeset_can_be_reused(indexed_mini):
    conn, _ = indexed_mini
    gone = GateItem("delete", "crm-Customer", "program/apis/crm/crm-Customer.md")
    again = _create("program/apis/crm-Customer.md", API_FM)
    assert _gate(run_changeset_gates(conn, [gone, again], ADMIN_RW), again.path, "unique_filename").ok is True


# ── 2. 文件名干净（只看新名字） ──────────────────────────────────
def test_the_filename_gate_only_looks_at_new_names(indexed_mini, mini_kb):
    conn, _ = indexed_mini
    path = "program/databases/crm-库表结构.md"
    edit = GateItem("edit", "crm-库表结构", path, content=_read(mini_kb, path))
    assert _gate(run_changeset_gates(conn, [edit], ADMIN_RW), path, "clean_filename").ok is True
    rename = GateItem(
        "move", "crm-Customer", "program/apis/crm/crm-Customer.md", new_path="program/apis/crm/crm-Customer-v2.md"
    )
    assert _gate(run_changeset_gates(conn, [rename], ADMIN_RW), rename.new_path, "clean_filename").ok is False


# ── 3. frontmatter：原文就缺的降为 warn ─────────────────────────


def test_fields_the_original_already_lacked_are_only_a_warning(indexed_mini, mini_kb):
    """库里有篇缺 frontmatter 字段是既有欠账，不能因此改不了一个错字。"""
    conn, _ = indexed_mini
    path = "program/databases/crm-库表结构.md"
    old = _read(mini_kb, path)
    item = GateItem("edit", "crm-库表结构", path, content=old.replace("回到", "返回"), old_text=old)
    got = _gate(run_changeset_gates(conn, [item], ADMIN_RW), path, "frontmatter_fields")
    assert (got.ok, got.level) == (False, "warn")
    assert "service" in got.message and "repo_env" in got.message


def test_removing_a_field_the_original_had_is_an_error(indexed_mini, mini_kb):
    conn, _ = indexed_mini
    path = "program/databases/crm-库表结构.md"
    old = _read(mini_kb, path)
    item = GateItem("edit", "crm-库表结构", path, content=old.replace("db: crm_db\n", ""), old_text=old)
    got = _gate(run_changeset_gates(conn, [item], ADMIN_RW), path, "frontmatter_fields")
    assert (got.ok, got.level) == (False, "error")
    assert "db" in got.message


def test_without_old_text_the_gate_falls_back_to_the_index(indexed_mini):
    conn, _ = indexed_mini
    path = "program/databases/crm-库表结构.md"
    content = "---\ndb: crm_db\nevidence: x\nbaseline_date: 2026-10-01\nupdated: 2026-10-01\n---\n\n# x\n"
    item = GateItem("edit", "crm-库表结构", path, content=content)
    assert _gate(run_changeset_gates(conn, [item], ADMIN_RW), path, "frontmatter_fields").level == "warn"


def test_an_original_without_frontmatter_is_owed_debt(indexed_mini, mini_kb):
    conn, _ = indexed_mini
    old = "# 早就在库里的一篇\n"
    path = "business_documentation/旧文.md"
    item = GateItem("edit", "旧文", path, content=old + "\n补一句\n", old_text=old)
    got = _gate(run_changeset_gates(conn, [item], ADMIN_RW), path, "frontmatter_fields")
    assert (got.ok, got.level) == (False, "warn")


def test_a_new_document_missing_frontmatter_is_still_an_error(indexed_mini):
    conn, _ = indexed_mini
    item = _create("program/apis/crm/crm-Bare.md", "# 光秃秃\n")
    got = _gate(run_changeset_gates(conn, [item], WRITER), item.path, "frontmatter_fields")
    assert (got.ok, got.level) == (False, "error")


# ── 4. 新增链接：同集新建的算可解析 ─────────────────────────────


def test_documents_created_together_may_link_to_each_other(indexed_mini):
    conn, _ = indexed_mini
    a = _create("program/apis/crm/crm-A.md", API_FM + "\n见 [[crm-B]]\n")
    b = _create("program/apis/crm/crm-B.md", API_FM + "\n见 [[crm-A]]\n")
    reports = run_changeset_gates(conn, [a, b], WRITER)
    assert _gate(reports, a.path, "links_resolve").ok is True
    assert _gate(reports, b.path, "links_resolve").ok is True


def test_a_link_to_a_document_deleted_in_the_same_changeset_is_broken(indexed_mini):
    conn, _ = indexed_mini
    gone = GateItem("delete", "crm-管理端界面地图", "program/pages/crm-管理端界面地图.md")
    a = _create("program/apis/crm/crm-A.md", API_FM + "\n见 [[crm-管理端界面地图]]\n")
    assert _gate(run_changeset_gates(conn, [gone, a], ADMIN_RW), a.path, "links_resolve").ok is False


# ── 5. 不引用 sensitive/：逐项判 ─────────────────────────────────


def test_the_sensitive_gate_judges_each_item(indexed_mini):
    conn, _ = indexed_mini
    clean = _create("program/apis/crm/crm-A.md", API_FM + "\n干净\n")
    dirty = _create("program/apis/crm/crm-B.md", API_FM + "\n口令见 sensitive/apollo.md\n")
    reports = run_changeset_gates(conn, [clean, dirty], WRITER)
    assert _gate(reports, clean.path, "no_sensitive").ok is True
    assert _gate(reports, dirty.path, "no_sensitive").ok is False


PROTECTED = parse_layout('protected = ["secrets", "hr"]\n')


def _references(conn, item):
    return gate_no_sensitive(conn, item, GateContext(ADMIN_RW, (item,), layout=PROTECTED))


@pytest.mark.parametrize(
    "line",
    [
        "挂载到 /run/secrets/db_password",
        "`GET /api/chr/list`",
        "`GET /api/hr/list`",
        "https://example.com/secrets/rotate",
        "看 my-secrets/ 和 app.secrets/x",
        "${ROOT}/secrets/x",
        "secrets 和 hr 是两个目录",
    ],
)
def test_a_path_that_only_looks_like_a_protected_directory_is_fine(indexed_mini, line):
    """目录名撞上容器路径、接口路径里的一段，不是引用。"""
    assert _references(indexed_mini[0], _create("program/x.md", f"{line}\n")).ok is True


@pytest.mark.parametrize(
    "line",
    [
        "口令见 secrets/db.md",
        "口令见secrets/db.md。",
        "口令见 `secrets/`",
        "[口令](/secrets/db.md)",
        "[口令](../Secrets/db.md)",
        "[口令](./../secrets/db.md)",
        "[口令](%73ecrets/../../%73ecrets/db.md)",
        "[口令][1]\n\n[1]: ../secrets/db.md",
        "见/secrets/db.md",
        "见../secrets/db.md",
        "见./secrets/db.md",
        "[[secrets/db]]",
        "![[hr/工资.xlsx]]",
        '"secrets/db"',
    ],
)
def test_a_new_reference_into_a_protected_directory_is_blocked(indexed_mini, line):
    got = _references(indexed_mini[0], _create("program/x.md", f"{line}\n"))
    assert got.ok is False and ("secrets/" in got.message or "hr/" in got.message)


def test_a_link_is_judged_by_where_it_leads(indexed_mini):
    """受保护的是多级目录时，从旁边的文档写相对链接，正文里根本不出现它的完整路径。"""
    layout = parse_layout('protected = ["ops/secrets"]\n')

    def ok(path, text, **kw):
        item = GateItem(kw.pop("op", "create"), "x", path, content=text, **kw)
        return gate_no_sensitive(indexed_mini[0], item, GateContext(ADMIN_RW, (item,), layout=layout)).ok

    assert ok("ops/x.md", "![](secrets/key.png)\n") is False
    assert ok("ops/run/x.md", "[口令](../secrets/db.md)\n") is False
    assert ok("guides/x.md", "[口令](secrets/db.md)\n") is True
    old = "[口令](secrets/db.md)\n"
    assert ok("ops/x.md", old + "改了个错字\n", op="edit", old_text=old) is True


def test_a_reference_that_was_already_there_does_not_block_an_unrelated_edit(indexed_mini):
    """与断链同一个道理：只管新写进去的；同一个目录下换一个路径也是新写的。"""
    conn, _ = indexed_mini
    old = "口令见 secrets/db.md\n"

    def edit(new):
        return _references(conn, GateItem("edit", "x", "program/x.md", content=new, old_text=old))

    assert edit(old + "改了个错字\n").ok is True
    assert edit(old + "还有 secrets/redis.md\n").ok is False


def test_the_original_falls_back_to_the_index(indexed_mini):
    """提案提交时手上没有原文，退回索引里那一版。"""
    conn, _ = indexed_mini
    conn.execute("UPDATE doc SET body = body || '口令见 secrets/db.md' WHERE basename = 'crm-Customer'")
    item = GateItem("edit", "crm-Customer", "program/apis/crm/crm-Customer.md", content="# 改了\n口令见 secrets/db.md\n")
    assert _references(conn, item).ok is True


# ── 6. 变更三处成对：同集带上配对文档就不提示 ─────────────────────

EDIT_BIZ = GateItem(
    "edit",
    "crm-业务与数据流转",
    "business_documentation/platform/crm/crm-业务与数据流转.md",
    content="---\nupdated: 2026-10-01\n---\n\n# 改了\n",
)


def test_paired_changes_warn_on_their_own(indexed_mini):
    conn, _ = indexed_mini
    got = _gate(run_changeset_gates(conn, [EDIT_BIZ], WRITER), EDIT_BIZ.path, "paired_changes")
    assert (got.ok, got.level) == (False, "warn")


def test_a_history_doc_in_the_same_changeset_counts_as_paired(indexed_mini):
    conn, _ = indexed_mini
    history = _create(
        "business_documentation/platform/crm/crm-业务与数据流转-变更历史.md",
        "---\nupdated: 2026-10-01\n---\n\n# 变更历史\n",
    )
    got = _gate(run_changeset_gates(conn, [EDIT_BIZ, history], WRITER), EDIT_BIZ.path, "paired_changes")
    assert got.ok is True and "配对" in got.message


def test_the_service_dossier_in_the_same_changeset_counts_as_paired(indexed_mini):
    conn, _ = indexed_mini
    dossier = GateItem("edit", "crm", "llm/services/crm.md", content="---\nservice: crm\nupdated: 2026-10-01\n---\n\n# crm\n")
    got = _gate(run_changeset_gates(conn, [EDIT_BIZ, dossier], WRITER), EDIT_BIZ.path, "paired_changes")
    assert got.ok is True


# ── 7. 反链：按变更集改写之后的内容判 ────────────────────────────


def _backlinks(conn, basename):
    rows = conn.execute(
        "SELECT DISTINCT src.path AS path FROM link l JOIN doc t ON t.id = l.target_resolved "
        "JOIN doc src ON src.id = l.src_doc WHERE t.basename = ? AND src.basename <> t.basename",
        (basename,),
    ).fetchall()
    assert rows, f"夹具里得有人链着 {basename}"
    return [r["path"] for r in rows]


def test_a_rename_with_every_backlink_rewritten_in_the_same_changeset_passes(indexed_mini, mini_kb):
    conn, _ = indexed_mini
    move = GateItem(
        "move", "crm-库表结构", "program/databases/crm-库表结构.md", new_path="program/databases/crm-数据库表.md"
    )
    edits = []
    for path in _backlinks(conn, "crm-库表结构"):
        old = _read(mini_kb, path)
        edits.append(
            GateItem("edit", Path(path).stem, path, content=old.replace("[[crm-库表结构]]", "[[crm-数据库表]]"), old_text=old)
        )
    reports = run_changeset_gates(conn, [move, *edits], ADMIN_RW)
    assert _gate(reports, move.new_path, "inbound_links").ok is True


def test_a_rename_with_a_backlink_left_behind_is_still_blocked(indexed_mini):
    conn, _ = indexed_mini
    move = GateItem(
        "move", "crm-库表结构", "program/databases/crm-库表结构.md", new_path="program/databases/crm-数据库表.md"
    )
    got = _gate(run_changeset_gates(conn, [move], ADMIN_RW), move.new_path, "inbound_links")
    assert got.ok is False and "断链" in got.message


def test_deleting_after_removing_the_link_in_the_same_changeset_passes(indexed_mini, mini_kb):
    conn, _ = indexed_mini
    target = "crm-管理端界面地图"
    gone = GateItem("delete", target, "program/pages/crm-管理端界面地图.md")
    edits = []
    for path in _backlinks(conn, target):
        old = _read(mini_kb, path)
        edits.append(
            GateItem("edit", Path(path).stem, path, content=old.replace("[[program/pages/crm-管理端界面地图]]", "管理端界面"), old_text=old)
        )
    assert _gate(run_changeset_gates(conn, [gone, *edits], ADMIN_RW), gone.path, "inbound_links").ok is True
    assert _gate(run_changeset_gates(conn, [gone], ADMIN_RW), gone.path, "inbound_links").ok is False


# ── 报告按文件分组 ───────────────────────────────────────────────


def test_the_report_comes_back_one_entry_per_file(indexed_mini):
    conn, _ = indexed_mini
    a = _create("program/apis/crm/crm-A.md", API_FM)
    b = _create("program/apis/crm/crm-B.md", API_FM)
    reports = run_changeset_gates(conn, [a, b], WRITER)
    assert [r.path for r in reports] == [a.path, b.path]
    assert [g.gate for g in reports[0].results] == list(GATES)
    assert set(reports[0].as_dict()) == {"path", "results"}
    assert reports[0].errors == [] and reports[0].as_dict()["results"][0]["gate"] == "path_allowed"
