"""六道闸门，每道至少一正一反。"""

import pytest

from canon.identity.access import viewer_for
from canon.writeback.gates import GATES, blocking, run_gates

ADMIN = viewer_for("boss", ["admin"])

GOOD_FM = "---\nservice: crm\ncontroller: NewController\nevidence: 源码核实\nupdated: 2026-08-28\n---\n"


def _p(**kw):
    base = {
        "kind": "create",
        "target_zone": "program/apis",
        "target_filename": "crm-NewThing.md",
        "content": GOOD_FM + "\n# 新东西\n",
    }
    base.update(kw)
    return base


def _result(conn, proposal, gate):
    return next(r for r in run_gates(conn, proposal, ADMIN) if r.gate == gate)


def test_all_six_gates_run(indexed_mini):
    conn, _ = indexed_mini
    assert [r.gate for r in run_gates(conn, _p(), ADMIN)] == list(GATES)


def test_a_clean_proposal_passes_everything(indexed_mini):
    conn, _ = indexed_mini
    assert blocking(run_gates(conn, _p(), ADMIN)) == []


# ── 1. 文件名全库唯一 ────────────────────────────────────────────


def test_gate1_accepts_a_fresh_name(indexed_mini):
    conn, _ = indexed_mini
    assert _result(conn, _p(), "unique_filename").ok is True


def test_gate1_rejects_a_name_already_in_the_library(indexed_mini):
    conn, _ = indexed_mini
    r = _result(conn, _p(target_filename="crm-库表结构.md"), "unique_filename")
    assert r.ok is False
    assert "禁止用日期/版本消歧" in r.message


def test_gate1_rejects_a_name_taken_by_an_attachment(indexed_mini):
    conn, _ = indexed_mini
    assert _result(conn, _p(target_filename="x.png"), "unique_filename").ok is False


def test_gate1_requires_the_edit_target_to_exist(indexed_mini):
    conn, _ = indexed_mini
    edit = _p(kind="edit", target_basename="根本没有这篇", target_filename=None)
    assert _result(conn, edit, "unique_filename").ok is False
    ok = _p(kind="edit", target_basename="crm-库表结构", target_filename=None)
    assert _result(conn, ok, "unique_filename").ok is True


# ── 2. 文件名不带日期/版本/核实后缀 ─────────────────────────────


@pytest.mark.parametrize(
    "name",
    [
        "crm-库表-v2.md",
        "crm-库表-v1.1.0.md",
        "crm-库表-2.5.8.md",
        "crm-库表-2026-08-27.md",
        "crm-库表-终版口径.md",
        "crm-库表-核实.md",
        "2026-08-27-某某排查.md",
    ],
)
def test_gate2_rejects_dated_versioned_and_verified_names(indexed_mini, name):
    conn, _ = indexed_mini
    assert _result(conn, _p(target_filename=name), "clean_filename").ok is False


@pytest.mark.parametrize(
    "name",
    [
        "crm-库表结构说明.md",
        "DPM-Apollo全量配置快照.md",  # 品牌前缀是主题标识，不是版本号
        "EUR-GBP全平台多币种测试范围清单.md",
        "finance-4.0.4-业务与数据流转.md",  # 版本在中间不在尾部，不误伤
    ],
)
def test_gate2_does_not_maim_legitimate_names(indexed_mini, name):
    conn, _ = indexed_mini
    assert _result(conn, _p(target_filename=name), "clean_filename").ok is True


def test_gate2_allows_the_date_prefix_in_investigation_reports(indexed_mini):
    """00-目录细则：调查报告是编年体，日期前缀是通则的唯一例外。"""
    conn, _ = indexed_mini
    good = _p(
        target_zone="investigation_reports",
        target_filename="2026-08-28-某某排查报告.md",
        content="---\nupdated: 2026-08-28\n---\n\n# 排查\n",
    )
    assert _result(conn, good, "clean_filename").ok is True


# ── 3. frontmatter 必填字段 ─────────────────────────────────────


def test_gate3_accepts_a_complete_apis_frontmatter(indexed_mini):
    conn, _ = indexed_mini
    assert _result(conn, _p(), "frontmatter_fields").ok is True


def test_gate3_rejects_missing_frontmatter(indexed_mini):
    conn, _ = indexed_mini
    assert _result(conn, _p(content="# 光秃秃\n"), "frontmatter_fields").ok is False


def test_gate3_names_the_missing_fields(indexed_mini):
    conn, _ = indexed_mini
    r = _result(
        conn,
        _p(content="---\nservice: crm\nupdated: 2026-08-28\n---\n\n# x\n"),
        "frontmatter_fields",
    )
    assert r.ok is False
    assert "controller" in r.message and "evidence" in r.message


def test_gate3_uses_the_databases_contract_for_databases(indexed_mini):
    conn, _ = indexed_mini
    bad = _p(
        target_zone="program/databases",
        target_filename="newsvc-库表结构.md",
        content="---\ndb: pro_new\nupdated: 2026-08-28\n---\n\n# x\n",
    )
    r = _result(conn, bad, "frontmatter_fields")
    assert r.ok is False
    assert "repo_env" in r.message and "baseline_date" in r.message

    good = _p(
        target_zone="program/databases",
        target_filename="newsvc-库表结构.md",
        content=(
            "---\ndb: pro_new\nservice: newsvc\nrepo_env: demo-db\n"
            "baseline_date: 2026-08-28\nevidence: 实库提取(自动)\nupdated: 2026-08-28\n---\n\n# x\n"
        ),
    )
    assert _result(conn, good, "frontmatter_fields").ok is True


# ── 4. 新增链接必须可解析 ────────────────────────────────────────


def test_gate4_accepts_links_to_existing_documents(indexed_mini):
    conn, _ = indexed_mini
    p = _p(content=GOOD_FM + "\n见 [[crm-库表结构]]。\n")
    assert _result(conn, p, "links_resolve").ok is True


def test_gate4_rejects_new_broken_links(indexed_mini):
    conn, _ = indexed_mini
    p = _p(content=GOOD_FM + "\n见 [[压根不存在的文档]]。\n")
    r = _result(conn, p, "links_resolve")
    assert r.ok is False
    assert "不许制造新断链" in r.message


def test_gate4_ignores_broken_links_the_document_already_had(indexed_mini):
    """原有断链不该让一条无关提案过不去。"""
    conn, _ = indexed_mini
    row = conn.execute(
        "SELECT body FROM doc WHERE basename = 'crm-业务与数据流转'"
    ).fetchone()
    assert "根本没有这篇" in row["body"]
    edit = _p(
        kind="edit",
        target_basename="crm-业务与数据流转",
        target_filename=None,
        content=GOOD_FM + row["body"] + "\n补一句。\n",
    )
    assert _result(conn, edit, "links_resolve").ok is True


def test_gate4_accepts_attachment_links(indexed_mini):
    conn, _ = indexed_mini
    p = _p(content=GOOD_FM + "\n![[attachments/x.png]]\n")
    assert _result(conn, p, "links_resolve").ok is True


# ── 5. 禁止引用 sensitive/ ──────────────────────────────────────


def test_gate5_rejects_a_sensitive_path_mention(indexed_mini):
    conn, _ = indexed_mini
    p = _p(content=GOOD_FM + "\n口令见 sensitive/apollo/dpm.md。\n")
    r = _result(conn, p, "no_sensitive")
    assert r.ok is False
    assert "受保护目录" in r.message


def test_gate5_rejects_a_sensitive_wikilink(indexed_mini):
    conn, _ = indexed_mini
    p = _p(content=GOOD_FM + "\n见 [[sensitive/README]]。\n")
    assert _result(conn, p, "no_sensitive").ok is False


def test_gate5_accepts_ordinary_content(indexed_mini):
    conn, _ = indexed_mini
    assert _result(conn, _p(), "no_sensitive").ok is True


# ── 6. 变更三处成对（warn） ──────────────────────────────────────
def test_gate6_is_a_warning_not_a_blocker(indexed_mini):
    conn, _ = indexed_mini
    edit = _p(
        kind="edit",
        target_basename="crm-库表结构",
        target_filename=None,
        content="---\ndb: crm_db\nservice: crm\nrepo_env: demo-db\n"
        "baseline_date: 2026-08-28\nevidence: 实库提取(自动)\nupdated: 2026-08-28\n---\n\n# x\n",
    )
    r = _result(conn, edit, "paired_changes")
    assert r.level == "warn"
    assert blocking(run_gates(conn, edit, ADMIN)) == [], "warn 不能拦住提交"


def test_gate6_points_at_the_service_dossier(indexed_mini):
    conn, _ = indexed_mini
    edit = _p(
        kind="edit",
        target_basename="crm-业务与数据流转",
        target_filename=None,
        content=GOOD_FM + "\n# 改了\n",
    )
    r = _result(conn, edit, "paired_changes")
    assert r.ok is False
    assert "llm/services/crm.md" in r.message


def test_gate6_says_nothing_for_new_documents(indexed_mini):
    conn, _ = indexed_mini
    assert _result(conn, _p(), "paired_changes").ok is True


def test_gate6_skips_zones_where_the_rule_does_not_apply(indexed_mini):
    conn, _ = indexed_mini
    edit = _p(
        kind="edit",
        target_basename="REQ-1-示例-PRD",
        target_filename=None,
        content="---\nstatus: 定稿\nupdated: 2026-08-28\n---\n\n# x\n",
    )
    assert _result(conn, edit, "paired_changes").ok is True
