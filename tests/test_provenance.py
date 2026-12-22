import datetime

import pytest

from canon.core.provenance import (
    Provenance,
    from_doc_row,
    is_stale,
)

TODAY = datetime.date(2026, 8, 28)


@pytest.mark.parametrize(
    ("updated", "expected"),
    [
        ("2026-08-27", False),
        ("2026-06-01", False),  # 88 天
        ("2026-05-30", False),  # 90 天整 → 未超
        ("2026-05-29", True),  # 91 天 → 超
        (None, False),  # 没写、规范也没要求：不知道，不算过期
        ("", False),
    ],
)
def test_is_stale_uses_the_90_day_rule(updated, expected):
    assert is_stale(updated, today=TODAY) is expected


def test_is_stale_boundary_is_exclusive():
    """整 90 天不算过期，第 91 天算。"""
    assert is_stale((TODAY - datetime.timedelta(days=90)).isoformat(), today=TODAY) is False
    assert is_stale((TODAY - datetime.timedelta(days=91)).isoformat(), today=TODAY) is True


def test_is_stale_treats_unparsable_dates_as_stale():
    assert is_stale("2026年8月", today=TODAY) is True


def test_provenance_has_eight_fields_and_no_origin():
    """origin 只用来区分「共享主树 / 本人私有区」。私有区移除后删掉，不留恒定值。"""
    assert list(Provenance.__dataclass_fields__) == [
        "layer",
        "verified",
        "path",
        "evidence",
        "baseline_date",
        "updated",
        "commit_sha",
        "stale",
    ]


def test_from_doc_row_builds_the_spec_shape():
    row = {
        "path": "program/apis/crm/crm-AgentList.md",
        "evidence": "源码核实",
        "verified": 1,
        "baseline_date": "2026-08-26",
        "updated": "2026-08-27",
        "undated": 0,
        "commit_sha": "69ed336",
    }
    p = from_doc_row(row, today=TODAY)
    assert p == Provenance(
        layer="kb",
        verified=True,
        path="program/apis/crm/crm-AgentList.md",
        evidence="源码核实",
        baseline_date="2026-08-26",
        updated="2026-08-27",
        commit_sha="69ed336",
        stale=False,
    )


def test_as_dict_matches_the_addendum_json_exactly():
    row = {
        "path": "program/apis/crm/crm-AgentList.md",
        "evidence": "源码核实",
        "verified": 1,
        "baseline_date": "2026-08-26",
        "updated": "2026-08-27",
        "undated": 0,
        "commit_sha": "69ed336",
    }
    assert from_doc_row(row, today=TODAY).as_dict() == {
        "layer": "kb",
        "verified": True,
        "path": "program/apis/crm/crm-AgentList.md",
        "evidence": "源码核实",
        "baseline_date": "2026-08-26",
        "updated": "2026-08-27",
        "commit_sha": "69ed336",
        "stale": False,
    }


def test_layer_is_always_kb_in_this_version():
    row = {
        "path": "a.md",
        "evidence": None,
        "verified": 0,
        "baseline_date": None,
        "updated": None,
        "undated": 0,
        "commit_sha": None,
    }
    p = from_doc_row(row, today=TODAY)
    assert p.layer == "kb"
    assert p.verified is False
    assert p.stale is False
    assert from_doc_row({**row, "path": "a/b.md", "undated": 1}, today=TODAY).stale is True, "规范要求写日期却没写，算过期"


def test_guides_never_go_stale():
    """库根的文档与各目录的 README 讲的是这个库怎么用，不算过期。"""
    row = {
        "evidence": None,
        "verified": 0,
        "baseline_date": None,
        "updated": "2020-01-01",
        "undated": 0,
        "commit_sha": None,
    }
    assert from_doc_row({**row, "path": "ops/README.md"}, today=TODAY).stale is False
    assert from_doc_row({**row, "path": "ops/deploy.md"}, today=TODAY).stale is True


def test_auto_extracted_evidence_is_not_verified():
    row = {
        "path": "program/databases/crm-库表结构.md",
        "evidence": "实库提取(自动)——demo-db 直连",
        "verified": 0,
        "baseline_date": "2026-08-27",
        "updated": "2026-08-27",
        "undated": 0,
        "commit_sha": "abc",
    }
    p = from_doc_row(row, today=TODAY)
    assert p.verified is False
    assert p.evidence == "实库提取(自动)——demo-db 直连", "evidence 必须原样透传，不截断"


def test_from_doc_row_accepts_sqlite_rows(indexed_mini):
    conn, _ = indexed_mini
    row = conn.execute(
        "SELECT path, evidence, verified, baseline_date, updated, undated, commit_sha "
        "FROM doc WHERE basename = 'crm-业务与数据流转'"
    ).fetchone()
    p = from_doc_row(row, today=TODAY)
    assert p.verified is True
    assert p.commit_sha == "deadbeef"
    assert "origin" not in p.as_dict()
