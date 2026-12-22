"""get_doc 的写回配套：每次都回 path / version，raw 回文件原文。"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from conftest import mcp_call
from canon.agent import tools
from canon.core.config import Settings
from canon.core.version import content_version
from canon.identity.access import viewer_for
from canon.indexing.indexer import Indexer

ADMIN = viewer_for("boss", ["admin"])
PRODUCT = viewer_for("petra", ["product"])
CRLF = "program/apis/crm/crm-CRLF.md"


@pytest.fixture
def kb(conn, tmp_path, mini_kb):
    root = tmp_path / "kb"
    shutil.copytree(mini_kb, root)
    (root / CRLF).write_bytes("---\r\nservice: crm\r\n---\r\n\r\n# CRLF\r\n\r\n正文\r\n".encode("utf-8"))
    (root / "program/apis/crm/crm-GBK.md").write_bytes("# 编码\n".encode("gbk"))
    (root / "llm/services/大档案.md").write_text(
        "---\nupdated: 2026-10-01\n---\n\n# 大\n\n" + "一行字。\n" * 2000, encoding="utf-8"
    )
    Indexer(conn).full_rebuild(root)
    settings = Settings(kb_root=root, db_path=tmp_path / "index.db", max_body_bytes=4096, outline_budget=2048)
    return conn, root, settings


def test_every_get_doc_carries_path_and_version(kb):
    conn, root, _ = kb
    whole = tools.get_doc(conn, ADMIN, "crm-库表结构")
    assert whole["path"] == "program/databases/crm-库表结构.md"
    assert whole["version"] == content_version((root / whole["path"]).read_bytes())
    part = tools.get_doc(conn, ADMIN, "crm-库表结构", section="表结构")
    assert (part["path"], part["version"]) == (whole["path"], whole["version"])


def test_raw_returns_the_file_byte_for_byte(kb):
    conn, root, settings = kb
    out = tools.call(conn, ADMIN, "get_doc", settings, basename="crm-CRLF", raw=True)
    raw_bytes = (root / CRLF).read_bytes()
    assert out["raw"].encode("utf-8") == raw_bytes, "frontmatter 与 CRLF 原样回来"
    assert "body" not in out
    assert out["version"] == content_version(raw_bytes)
    assert out["version"] == tools.get_doc(conn, ADMIN, "crm-CRLF")["version"], "与索引里的版本一致"
    assert out["bytes"] == len(raw_bytes)


def test_raw_is_ignored_when_a_section_is_given(kb):
    conn, _, settings = kb
    out = tools.call(conn, ADMIN, "get_doc", settings, basename="crm-库表结构", section="表结构", raw=True)
    assert "raw" not in out and out["body"].startswith("## 表结构")


def test_raw_over_budget_points_at_replacements(kb):
    conn, root, settings = kb
    out = tools.call(conn, ADMIN, "get_doc", settings, basename="大档案", raw=True)
    assert out["raw_omitted"] is True and "raw" not in out
    assert "replacements" in out["hint"]
    assert out["version"] == content_version((root / "llm/services/大档案.md").read_bytes())
    assert out["outline"], "照 outline 还能按小节读"


def test_raw_refuses_a_file_that_is_not_utf8(kb):
    conn, _, settings = kb
    out = tools.call(conn, ADMIN, "get_doc", settings, basename="crm-GBK", raw=True)
    assert out["raw_omitted"] is True and "UTF-8" in out["hint"]


def test_raw_respects_the_wall(kb):
    conn, _, settings = kb
    assert tools.call(conn, PRODUCT, "get_doc", settings, basename="crm-CRLF", raw=True) is None


def test_the_request_body_cannot_point_raw_at_another_tree(kb, tmp_path):
    conn, root, settings = kb
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "program/apis/crm").mkdir(parents=True)
    (elsewhere / CRLF).write_text("别处的东西\n", encoding="utf-8")
    out = tools.call(conn, ADMIN, "get_doc", settings, basename="crm-CRLF", raw=True, kb_root=str(elsewhere))
    assert "别处的东西" not in out["raw"]
    assert out["raw"].encode("utf-8") == (root / CRLF).read_bytes()


def test_raw_through_mcp(wb_live):
    token = wb_live.account("u", ["admin"])
    out = mcp_call(wb_live(), token, "get_doc", {"basename": "crm-库表结构", "raw": True})
    on_disk = (wb_live.repo / "program/databases/crm-库表结构.md").read_bytes()
    assert out["raw"].encode("utf-8") == on_disk
    assert out["version"] == content_version(on_disk)


# ── fix round 1（minors） ────────────────────────────
def test_raw_refuses_when_the_resolved_path_differs_from_the_indexed_one(kb, monkeypatch):
    """索引器已经不收符号链接，这里是第二道：索引落后于磁盘变化时（符号链接是索引之后
    才建的）的兜底——``resolved_rel`` 回出跟 ``doc.path`` 不一致的结果就必须拒绝，
    而且**不能真的去读那个文件**（b）。"""
    conn, _, settings = kb
    monkeypatch.setattr(tools, "resolved_rel", lambda base, rel: "别处.md")

    def _must_not_read(self):
        raise AssertionError("不该去读磁盘")

    monkeypatch.setattr(Path, "read_bytes", _must_not_read)
    out = tools.call(conn, ADMIN, "get_doc", settings, basename="crm-库表结构", raw=True)
    assert out["raw_omitted"] is True
    assert "符号链接" in out["hint"]
    assert "raw" not in out and "version" not in out


def test_raw_omitted_when_there_is_no_kb_root(kb):
    """裸调用 ``get_doc(raw=True)`` 不给 ``kb_root``（没经过 ``tools.call`` 的注入）：
    取不到工作副本，不回 ``version``——那是索引里的旧记录，跟磁盘对不上（minor d/e）。"""
    conn, _, _ = kb
    out = tools.get_doc(conn, ADMIN, "crm-库表结构", raw=True)
    assert out["raw_omitted"] is True
    assert "raw" not in out and "version" not in out


def test_raw_omitted_when_the_file_is_gone(kb):
    """索引建好之后文件被删掉：读盘 ``OSError``，``raw_omitted`` 带"读不到"提示，
    不回 ``version``（minor d/e）。"""
    conn, root, settings = kb
    (root / "program/databases/crm-库表结构.md").unlink()
    out = tools.call(conn, ADMIN, "get_doc", settings, basename="crm-库表结构", raw=True)
    assert out["raw_omitted"] is True and "读不到" in out["hint"]
    assert "raw" not in out and "version" not in out
