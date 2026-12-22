"""知识库规范 canon.toml：怎么解析、写错了怎么说、改了什么时候生效、规则松紧怎么算。"""

from __future__ import annotations

import pytest

from canon.core.layout import DEFAULT_RULES, FREE, LayoutError, is_guide, layout_of, parse_layout
from canon.identity.access import SINGLE_USER_VIEWER
from canon.indexing.indexer import Indexer
from canon.query.docs import get_doc, zone_counts
from canon.query.health import missing_frontmatter, stale_docs
from canon.writeback.gates import GateItem, run_changeset_gates

ADMIN = SINGLE_USER_VIEWER


def kb(tmp_path, files: dict[str, str]):
    root = tmp_path / "kb"
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def index(conn, root):
    return Indexer(conn).full_rebuild(root)


# ── 没有规范 ─────────────────────────────────────────────────────


def test_any_directory_of_markdown_works_without_a_config(conn, tmp_path):
    root = kb(tmp_path, {"首页.md": "# 首页\n", "随便/深/一点.md": "# 一点\n见 [[首页]]", "日记/2026-01-01.md": "今天"})
    stats = index(conn, root)
    assert (stats.docs, stats.broken_links, len(stats.errors)) == (3, 0, 0)
    assert dict(zone_counts(conn, viewer=ADMIN)) == {".": 1, "随便": 1, "日记": 1}
    assert get_doc(conn, viewer=ADMIN, basename="一点").title == "一点"
    assert layout_of(conn) == FREE
    assert missing_frontmatter(conn) == [], "没要求过，就不算毛病"
    assert stale_docs(conn) == []


def test_without_a_config_a_new_document_needs_no_frontmatter(conn, tmp_path):
    index(conn, kb(tmp_path, {"a.md": "# a\n"}))
    (report,) = run_changeset_gates(conn, [GateItem("create", "b", "新目录/b.md", content="# b\n见 [[a]]\n")], ADMIN, check_write=False)
    assert [r.gate for r in report.results if not r.ok] == []


# ── 解析 ─────────────────────────────────────────────────────────


def test_a_full_config_is_read_into_the_layout():
    layout = parse_layout(
        """
version = 1
name = "团队库"
required = ["updated"]
protected = ["机密/"]
ignore = ["草稿"]
[[section]]
path = "apis/"
label = "接口"
kind = "api"
by_service = true
required = ["service"]
tier = "L1"
[rules]
clean_filename = "off"
[provenance]
verified = ["已核实"]
"""
    )
    assert layout.name == "团队库"
    section = layout.section_for("apis/shop/订单.md")
    assert (section.path, section.label, section.kind, section.by_service) == ("apis", "接口", "api", True)
    assert layout.required_for("apis/shop/订单.md") == ("updated", "service")
    assert layout.required_for("别处/a.md") == ("updated",)
    assert layout.tier_for("apis/shop") == "L1" and layout.tier_for("别处") == ""
    assert layout.is_protected("机密/a.md") and not layout.is_protected("机密2/a.md")
    assert layout.is_ignored("草稿/a.md")
    assert layout.level("clean_filename") == "off" and layout.level("links_resolve") == DEFAULT_RULES["links_resolve"]
    assert layout.verified == ("已核实",)


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("name = ", "TOML"),
        ("version = 2", "version"),
        ('requird = ["updated"]', "requird"),
        ('required = "updated"', "required"),
        ('protected = ["../外面"]', "protected"),
        ("[section]\npath = 'a'", "两层方括号"),
        ("[[section]]\nlabel = 'a'", "缺 path"),
        ("[[section]]\npath = 'a'\nkind = 'wiki'", "kind"),
        ("[[section]]\npath = 'a'\nby_service = 'yes'", "true 或 false"),
        ("[[section]]\npath = 'a'\n[[section]]\npath = 'a/'", "写了两次"),
        ("[rules]\nclean_filename = 'strict'", "error / warn / off"),
        ("[rules]\npath_allowed = 'off'", "path_allowed"),
    ],
)
def test_a_mistake_is_named_not_ignored(text, says):
    with pytest.raises(LayoutError, match=says):
        parse_layout(text)


def test_a_broken_config_keeps_the_last_good_one(conn, tmp_path):
    root = kb(tmp_path, {"canon.toml": 'name = "好的"\n', "a.md": "# a\n"})
    index(conn, root)
    (root / "canon.toml").write_text("name = ", encoding="utf-8")
    stats = index(conn, root)
    assert stats.docs == 1, "规范写坏了，索引照建"
    assert len(stats.errors) == 1 and "canon.toml" in stats.errors[0]
    assert layout_of(conn).name == "好的"


def test_the_frontmatter_kind_beats_the_section():
    layout = parse_layout('[[section]]\npath = "apis"\nkind = "api"\n')
    assert layout.kind_for("apis/a.md") == "api"
    assert layout.kind_for("apis/a.md", "table") == "table"
    assert layout.kind_for("别处/a.md", "service") == "service"
    assert layout.kind_for("别处/a.md", "乱写的") == "doc"


@pytest.mark.parametrize(
    ("path", "expected"),
    [("规范.md", True), ("a/README.md", True), ("a/b/index.md", True), ("a/00-约定.md", True), ("a/b.md", False)],
)
def test_guides_are_exempt_from_frontmatter(path, expected):
    assert is_guide(path) is expected


def test_verified_follows_the_config(conn, tmp_path):
    doc = "---\nevidence: 已对过\n---\n# a\n"
    index(conn, kb(tmp_path, {"a.md": doc}))
    assert get_doc(conn, viewer=ADMIN, basename="a").provenance.verified is False
    index(conn, kb(tmp_path, {"a.md": doc, "canon.toml": '[provenance]\nverified = ["已对过"]\n'}))
    assert get_doc(conn, viewer=ADMIN, basename="a").provenance.verified is True


# ── 规则松紧 ─────────────────────────────────────────────────────

_RULED = """
required = ["updated"]
protected = ["机密"]
[[section]]
path = "周报"
dated = true
[rules]
{rules}
"""


def _gates(conn, tmp_path, rules, item):
    index(conn, kb(tmp_path, {"canon.toml": _RULED.format(rules=rules), "a.md": "# a\n", "机密/x.md": "# x\n"}))
    (report,) = run_changeset_gates(conn, [item], ADMIN)
    return {r.gate: r for r in report.results}


@pytest.mark.parametrize(
    ("level", "ok", "shown"), [("error", False, "error"), ("warn", False, "warn"), ("off", True, "warn")]
)
def test_each_rule_has_three_levels(conn, tmp_path, level, ok, shown):
    item = GateItem("create", "b", "b目录/b.md", content="没有 frontmatter，见 [[不存在]]")
    got = _gates(conn, tmp_path, f'frontmatter_fields = "{level}"\nlinks_resolve = "{level}"', item)
    for gate in ("frontmatter_fields", "links_resolve"):
        assert (got[gate].ok, got[gate].level) == (ok, shown), gate


def test_no_level_can_open_a_protected_directory(conn, tmp_path):
    every = "\n".join(f'{rule} = "off"' for rule in DEFAULT_RULES)
    got = _gates(conn, tmp_path, every, GateItem("create", "b", "机密/b.md", content="x"))
    assert (got["path_allowed"].ok, got["path_allowed"].level) == (False, "error")


def test_dated_sections_accept_a_date_prefix(conn, tmp_path):
    text = "---\nupdated: 2026-01-02\n---\n"
    ok = _gates(conn, tmp_path, "", GateItem("create", "2026-01-02-周报", "周报/2026-01-02-周报.md", content=text))
    assert ok["clean_filename"].ok
    bad = _gates(conn, tmp_path, "", GateItem("create", "2026-01-02-周报", "别处/2026-01-02-周报.md", content=text))
    assert (bad["clean_filename"].ok, bad["clean_filename"].level) == (False, "warn"), "默认只提示"
