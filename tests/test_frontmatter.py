import datetime
import time

from canon.parse.frontmatter import (
    Frontmatter,
    evidence_category,
    iso_date,
    parse_frontmatter,
    scalar,
)


def test_no_frontmatter_returns_absent_and_full_body():
    text = "# 标题\n\n正文\n"
    fm, body = parse_frontmatter(text)
    assert fm == Frontmatter(present=False, data={}, error=None)
    assert body == text


def test_parses_simple_frontmatter_and_strips_it():
    text = "---\nservice: crm\nupdated: 2026-08-27\n---\n\n# 标题\n"
    fm, body = parse_frontmatter(text)
    assert fm.present is True
    assert fm.error is None
    assert fm.data["service"] == "crm"
    assert body == "\n# 标题\n"


def test_crlf_frontmatter_is_handled():
    text = "---\r\nservice: crm\r\n---\r\n# 标题\r\n"
    fm, body = parse_frontmatter(text)
    assert fm.data["service"] == "crm"
    assert body.strip() == "# 标题"


def test_yaml_failure_falls_back_to_line_parser_and_records_error():
    # 真实样本 program/apis/crm/crm-Balance.md：`area: -` 让 YAML 以为要开一个序列
    text = (
        "---\n"
        "service: crm\n"
        "controller: BalanceController\n"
        "area: -\n"
        "route_convention: \n"
        "evidence: 源码核实\n"
        "---\n"
        "# crm · BalanceController\n"
    )
    fm, body = parse_frontmatter(text)
    assert fm.present is True
    assert fm.error is not None
    assert fm.data["service"] == "crm"
    assert fm.data["controller"] == "BalanceController"
    assert fm.data["area"] == "-"
    assert fm.data["route_convention"] == ""
    assert fm.data["evidence"] == "源码核实"
    assert body.startswith("# crm")


def test_non_mapping_frontmatter_is_an_error_not_a_crash():
    text = "---\n- a\n- b\n---\n正文\n"
    fm, _ = parse_frontmatter(text)
    assert fm.present is True
    assert fm.error is not None
    assert fm.data == {}


def test_unterminated_frontmatter_is_treated_as_body():
    text = "---\nservice: crm\n\n# 没有闭合分隔符\n"
    fm, body = parse_frontmatter(text)
    assert fm.present is False
    assert body == text


def test_scalar_normalizes_lists_dates_and_blanks():
    assert scalar("acme.crm") == "acme.crm"
    assert scalar(["acme.cms2", "acme.wallet"]) == "acme.cms2, acme.wallet"
    assert scalar(datetime.date(2026, 8, 27)) == "2026-08-27"
    assert scalar(None) is None
    assert scalar("  ") is None
    assert scalar({"a": 1}) == '{"a": 1}'


def test_iso_date_accepts_date_objects_and_iso_strings_only():
    assert iso_date(datetime.date(2026, 8, 27)) == "2026-08-27"
    assert iso_date("2026-08-27") == "2026-08-27"
    assert iso_date("2026-08-27 16:01:31") == "2026-08-27"
    assert iso_date("2026年8月27日") is None
    assert iso_date(None) is None


def test_evidence_category_strips_the_dash_tail():
    assert evidence_category("源码核实") == "源码核实"
    assert evidence_category("源码提取(自动)") == "源码提取(自动)"
    assert (
        evidence_category("实库提取(自动)——demo-db 直连，字段含义取自 DB 注释")
        == "实库提取(自动)"
    )
    assert evidence_category(None) is None


def test_fallback_parser_is_not_slowed_down_by_a_wide_gap():
    """值中间一大片空格、整块又不是合法 YAML：回退解析照样取得到，也不能慢得离谱。"""
    started = time.monotonic()
    fm, _ = parse_frontmatter(f"---\narea: -\ntitle: 甲{' ' * 100_000}乙  \n---\n正文\n")
    assert fm.error is not None
    assert fm.data["title"] == f"甲{' ' * 100_000}乙"
    assert time.monotonic() - started < 10
