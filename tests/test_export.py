import datetime
import json
import zipfile

import pytest

from canon.core.audit import recent
from canon.query.export import exportable_docs, export_zip
from canon.indexing.indexer import Indexer
from canon.identity.access import Viewer

NOW = datetime.datetime(
    2026, 8, 28, 10, 30, tzinfo=datetime.timezone(datetime.timedelta(hours=8))
)


def _viewer(dirs=None, deny=(), user="henry.ford", roles=("admin",)):
    """造一个可见范围明确的 Viewer。``dirs=None`` 表示全库放行。"""
    if dirs is None:
        rules = (("*", True),)
    else:
        rules = tuple((d, True) for d in dirs) + tuple((d, False) for d in deny)
    return Viewer(user_id=user, roles=tuple(roles), scopes=(("test", rules),))


def _export(conn, tmp_path, **kw):
    kw.setdefault("user", "henry.ford")
    kw.setdefault("viewer", _viewer())
    kw.setdefault("now", NOW)
    dest = tmp_path / "kb.zip"
    manifest = export_zip(conn, dest, **kw)
    return dest, manifest


def test_export_writes_a_zip_with_a_manifest(indexed_mini, tmp_path):
    conn, _ = indexed_mini
    dest, manifest = _export(conn, tmp_path)
    with zipfile.ZipFile(dest) as zf:
        assert "manifest.json" in zf.namelist()
        payload = json.loads(zf.read("manifest.json").decode("utf-8"))
    assert payload == manifest.as_dict()


def test_manifest_matches_the_addendum_shape(indexed_mini, tmp_path):
    conn, _ = indexed_mini
    _, manifest = _export(conn, tmp_path)
    d = manifest.as_dict()
    assert set(d) == {
        "exported_at",
        "user",
        "roles",
        "scopes",
        "kb_commit_sha",
        "doc_count",
    }
    assert d["exported_at"] == "2026-08-28T10:30:00+08:00"
    assert d["user"] == "henry.ford"
    assert d["roles"] == ["admin"]
    assert d["kb_commit_sha"] == "deadbeef"
    assert d["doc_count"] == 9


def test_zip_contains_every_document_at_its_kb_path(indexed_mini, tmp_path):
    conn, _ = indexed_mini
    dest, _ = _export(conn, tmp_path)
    with zipfile.ZipFile(dest) as zf:
        names = set(zf.namelist()) - {"manifest.json"}
    assert names == {
        r["path"] for r in conn.execute("SELECT path FROM doc WHERE visibility='public'")
    }
    assert "program/apis/crm/crm-Customer.md" in names


def test_exported_markdown_round_trips_frontmatter_and_body(indexed_mini, tmp_path):
    conn, _ = indexed_mini
    dest, _ = _export(conn, tmp_path)
    with zipfile.ZipFile(dest) as zf:
        text = zf.read("llm/services/crm.md").decode("utf-8")
    assert text.startswith("---\n")
    assert "service: crm" in text
    assert "# crm 服务档案" in text


def test_export_is_clipped_to_the_visible_directories(indexed_mini, tmp_path):
    conn, _ = indexed_mini
    dest, manifest = _export(
        conn, tmp_path, viewer=_viewer(dirs=["program/databases", "llm/services"])
    )
    with zipfile.ZipFile(dest) as zf:
        names = set(zf.namelist()) - {"manifest.json"}
    assert names == {"program/databases/crm-库表结构.md", "llm/services/crm.md"}
    assert manifest.doc_count == 2
    assert manifest.scopes == (("llm/services", True), ("program/databases", True))


def test_export_respects_a_deny_carved_out_of_an_allowed_tree(indexed_mini, tmp_path):
    """放行 program、扣掉 program/databases：包里不许出现库表结构。"""
    conn, _ = indexed_mini
    dest, _ = _export(
        conn, tmp_path, viewer=_viewer(dirs=["program"], deny=["program/databases"])
    )
    with zipfile.ZipFile(dest) as zf:
        names = set(zf.namelist()) - {"manifest.json"}
    assert not [n for n in names if n.startswith("program/databases/")]
    assert [n for n in names if n.startswith("program/")]


def test_export_never_leaks_directories_outside_the_allowed_set(indexed_mini, tmp_path):
    """硬墙的旁路测试：没放行 sensitive，包里就不许出现 sensitive。"""
    conn, _ = indexed_mini
    dest, _ = _export(
        conn,
        tmp_path,
        viewer=_viewer(dirs=["business_documentation", "program", "requirements", "llm"]),
    )
    with zipfile.ZipFile(dest) as zf:
        assert not [n for n in zf.namelist() if n.startswith("sensitive/")]


def test_exportable_docs_requires_an_explicit_viewer(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(TypeError):
        exportable_docs(conn)  # type: ignore[call-arg]


def test_empty_scope_exports_nothing_rather_than_everything(indexed_mini, tmp_path):
    """空可见范围必须导出空包——绝不能退化成「不过滤」。"""
    conn, _ = indexed_mini
    dest, manifest = _export(conn, tmp_path, viewer=_viewer(dirs=[]))
    with zipfile.ZipFile(dest) as zf:
        assert set(zf.namelist()) == {"manifest.json"}
    assert manifest.doc_count == 0


def test_every_export_writes_one_audit_row(indexed_mini, tmp_path):
    conn, _ = indexed_mini
    _export(conn, tmp_path)
    _export(conn, tmp_path, user="someone.else", viewer=_viewer(dirs=["llm/services"]))
    rows = recent(conn, action="export")
    assert len(rows) == 2
    detail = json.loads(rows[0]["detail"])
    assert rows[0]["actor"] == "someone.else"
    assert detail["scopes"] == [["llm/services", True]]
    assert detail["doc_count"] == 1
    assert detail["kb_commit_sha"] == "deadbeef"


def test_audit_records_survive_a_reindex(indexed_mini, tmp_path, mini_kb):
    conn, _ = indexed_mini
    _export(conn, tmp_path)
    Indexer(conn).full_rebuild(mini_kb)
    assert len(recent(conn, action="export")) == 1


def test_export_to_a_missing_directory_creates_it(indexed_mini, tmp_path):
    conn, _ = indexed_mini
    dest = tmp_path / "deep" / "nested" / "kb.zip"
    export_zip(conn, dest, user="cli", viewer=_viewer(), now=NOW)
    assert dest.exists()
