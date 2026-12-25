import json
import os
import shutil
from pathlib import Path

import pytest

from conftest import git
from canon.core.db import connect, get_meta, init_schema
from canon.indexing.indexer import Indexer, parse_doc


def test_parse_doc_promotes_frontmatter_fields():
    text = (
        "---\n"
        "title: crm 业务与数据流转\n"
        "service: crm\n"
        "repo:\n"
        "  - acme.crm\n"
        "  - acme.cms2\n"
        "branch: main\n"
        "evidence: 实库提取(自动)——dbtool\n"
        "baseline_date: 2026-08-26\n"
        "updated: 2026-08-27\n"
        "---\n"
        "\n# 标题\n正文\n"
    )
    row = parse_doc("business_documentation/platform/crm/crm-业务与数据流转.md", text)
    assert row["basename"] == "crm-业务与数据流转"
    assert row["title"] == "crm 业务与数据流转"
    assert row["zone"] == "business_documentation"
    assert row["service"] == "crm"
    assert row["repo"] == "acme.crm, acme.cms2"
    assert row["branch"] == "main"
    assert row["evidence"] == "实库提取(自动)——dbtool"
    assert row["evidence_cat"] == "实库提取(自动)"
    assert row["baseline_date"] == "2026-08-26"
    assert row["updated"] == "2026-08-27"
    assert row["fm_present"] == 1
    assert row["fm_error"] is None
    assert json.loads(row["frontmatter"])["service"] == "crm"
    assert row["body"].startswith("\n# 标题")


def test_parse_doc_without_frontmatter_falls_back_to_h1_title():
    row = parse_doc("README.md", "# mini kb\n\n内容\n")
    assert row["fm_present"] == 0
    assert row["title"] == "mini kb"
    assert row["zone"] == "."
    assert row["frontmatter"] == "{}"


def test_parse_doc_records_yaml_error_but_keeps_fields():
    text = "---\nservice: crm\narea: -\n---\n# t\n"
    row = parse_doc("program/apis/crm/crm-Customer.md", text)
    assert row["fm_present"] == 1
    assert row["fm_error"] is not None
    assert row["service"] == "crm"


def test_parse_doc_normalizes_windows_path():
    row = parse_doc(r"program\apis\crm\crm-Customer.md", "# t\n")
    assert row["path"] == "program/apis/crm/crm-Customer.md"


def test_full_rebuild_indexes_every_markdown_file(indexed_mini):
    conn, stats = indexed_mini
    assert stats.docs == 9
    assert conn.execute("SELECT count(*) FROM doc").fetchone()[0] == 9


def test_full_rebuild_records_commit_and_zone_counts(indexed_mini):
    conn, _ = indexed_mini
    from canon.core.db import get_meta

    assert get_meta(conn, "commit_sha") == "deadbeef"
    counts = {
        r["zone"]: r["n"]
        for r in conn.execute("SELECT zone, count(*) n FROM doc GROUP BY zone")
    }
    assert counts == {
        ".": 1,
        "sensitive": 1,
        "business_documentation": 1,
        "program/apis": 1,
        "program/databases": 1,
        "program/pages": 1,
        "llm/services": 1,
        "investigation_reports": 1,
        "requirements": 1,
    }


def test_full_rebuild_is_idempotent(conn, mini_kb):
    ix = Indexer(conn)
    ix.full_rebuild(mini_kb)
    ix.full_rebuild(mini_kb)
    assert conn.execute("SELECT count(*) FROM doc").fetchone()[0] == 9


def test_full_rebuild_keeps_old_index_when_it_blows_up_halfway(conn, mini_kb, tmp_path, monkeypatch):
    ix = Indexer(conn)
    ix.full_rebuild(mini_kb)
    before = conn.execute("SELECT count(*) FROM doc").fetchone()[0]

    import canon.indexing.indexer as indexer_mod

    def boom(*a, **kw):
        raise RuntimeError("落库时炸了")

    monkeypatch.setattr(indexer_mod, "store_links", boom)
    (tmp_path / "别的库").mkdir()
    with pytest.raises(RuntimeError):
        ix.full_rebuild(tmp_path / "别的库")
    assert conn.execute("SELECT count(*) FROM doc").fetchone()[0] == before


def test_scan_skips_dot_directories(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "x.md").write_text("# git", encoding="utf-8")
    (tmp_path / "a.md").write_text("# a", encoding="utf-8")
    (tmp_path / "b.txt").write_text("b", encoding="utf-8")
    found = Indexer.scan(tmp_path).markdown
    assert found == ["a.md"]


# ── 符号链接一律不入库 ────────────────────
def _symlink_or_skip(link, target, *, target_is_directory: bool) -> None:
    try:
        os.symlink(target, link, target_is_directory=target_is_directory)
    except OSError:
        pytest.skip("本机无法创建符号链接（Windows 未开 Developer Mode）")


def test_scan_skips_a_file_symlink_to_outside_the_kb(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("# secret", encoding="utf-8")
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "a.md").write_text("# a", encoding="utf-8")
    _symlink_or_skip(kb / "linked.md", outside / "secret.md", target_is_directory=False)
    found = Indexer.scan(kb).markdown
    assert found == ["a.md"]


def test_scan_does_not_descend_into_a_symlinked_directory_at_the_top_level(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("# secret", encoding="utf-8")
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "a.md").write_text("# a", encoding="utf-8")
    _symlink_or_skip(kb / "linkdir", outside, target_is_directory=True)
    found = Indexer.scan(kb).markdown
    assert found == ["a.md"]


def test_scan_skips_an_in_kb_alias_symlink(tmp_path):
    """别名符号链接（库内指库内）一样不收——否则它绕过目录可见性硬墙。"""
    kb = tmp_path / "kb"
    (kb / "real").mkdir(parents=True)
    (kb / "real" / "doc.md").write_text("# doc", encoding="utf-8")
    _symlink_or_skip(kb / "alias.md", kb / "real" / "doc.md", target_is_directory=False)
    found = Indexer.scan(kb).markdown
    assert found == ["real/doc.md"]


def test_full_rebuild_does_not_index_an_in_kb_alias_symlink(conn, mini_kb, tmp_path):
    """`requirements/PRD/alias.md` 符号链接指向 `crm-库表结构.md`：不入库，
    `get_doc("alias")` 自然取不到（不看调用者是谁，这篇压根没被索引）。"""
    from canon.identity.access import viewer_for
    from canon.query.docs import get_doc

    root = tmp_path / "kb"
    shutil.copytree(mini_kb, root)
    _symlink_or_skip(
        root / "requirements" / "PRD" / "alias.md",
        root / "program" / "databases" / "crm-库表结构.md",
        target_is_directory=False,
    )
    Indexer(conn).full_rebuild(root)
    admin = viewer_for("boss", ["admin"])
    assert get_doc(conn, viewer=admin, basename="alias") is None
    assert conn.execute("SELECT count(*) FROM doc WHERE basename = 'alias'").fetchone()[0] == 0


def test_scan_skips_a_directory_whose_resolved_path_differs_even_without_is_symlink(
    tmp_path, monkeypatch
):
    """复审 round 2 item 2：Windows 的目录联接（junction）不一定能被 ``Path.is_symlink()``
    认出来，但 ``resolved_rel`` 解出来的落点还是会跟字面路径对不上。这里用一个真的目录
    符号链接，但把 ``is_symlink`` 打成恒 False，逼着代码必须单靠 ``resolved_rel`` 那一条线
    才能挡住——一个真的 junction 测试不是必须的（复审原话）。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("# secret", encoding="utf-8")
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "a.md").write_text("# a", encoding="utf-8")
    _symlink_or_skip(kb / "linkdir", outside, target_is_directory=True)

    monkeypatch.setattr(Path, "is_symlink", lambda self: False)
    found = Indexer.scan(kb).markdown
    assert found == ["a.md"]


# ── incremental：changed_markdown 不经过 scan，要单独核一道 ──
def _init_repo(repo: Path) -> None:
    git(repo, "init", "-q", "-b", "main")
    for key, value in (
        ("user.email", "t@example.com"),
        ("user.name", "t"),
        ("core.autocrlf", "false"),
        ("commit.gpgsign", "false"),
        ("core.symlinks", "true"),
    ):
        git(repo, "config", key, value)


def test_incremental_does_not_index_a_symlinked_or_aliased_markdown_path(tmp_path, conn):
    """``incremental`` 从 ``changed_markdown`` 直接拿 git diff 报出来的路径，不经过
    ``scan`` 那道闸门——必须单独核一次 ``resolved_rel``。在真 git 仓库里提交
    mode-120000 的符号链接：一条库内别名指向 `crm-库表结构.md`，一条指向库外。两条都不能
    被收进索引；`alias.md` 在上一次提交时还是普通文件，被换成符号链接之后也要从索引里
    清掉（不能留着假装没变）。"""
    from canon.indexing.gitsync import head_sha

    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    (repo / "program" / "databases").mkdir(parents=True)
    (repo / "program" / "databases" / "crm-库表结构.md").write_text(
        "# crm 库表结构\n", encoding="utf-8"
    )
    (repo / "requirements" / "PRD").mkdir(parents=True)
    (repo / "requirements" / "PRD" / "alias.md").write_text(
        "# 旧内容（当时还是个普通文件）\n", encoding="utf-8"
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    old_sha = head_sha(repo)

    Indexer(conn).full_rebuild(repo, commit_sha=old_sha)
    assert (
        conn.execute(
            "SELECT count(*) FROM doc WHERE path = ?", ("requirements/PRD/alias.md",)
        ).fetchone()[0]
        == 1
    )

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("# secret", encoding="utf-8")

    (repo / "requirements" / "PRD" / "alias.md").unlink()
    _symlink_or_skip(
        repo / "requirements" / "PRD" / "alias.md",
        "../../program/databases/crm-库表结构.md",
        target_is_directory=False,
    )
    _symlink_or_skip(
        repo / "requirements" / "PRD" / "outside.md",
        str(outside / "secret.md"),
        target_is_directory=False,
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "换成符号链接 + 新增一条指库外的")
    new_sha = head_sha(repo)

    Indexer(conn).incremental(repo, old_sha, new_sha)

    rows = conn.execute(
        "SELECT path FROM doc WHERE path IN (?, ?)",
        ("requirements/PRD/alias.md", "requirements/PRD/outside.md"),
    ).fetchall()
    assert rows == []


def test_a_plain_directory_does_not_keep_the_previous_commit(tmp_path, mini_kb):
    """从 git 知识库换到普通目录：留着上一个的提交号，换回去时会以为索引已经是最新的。"""
    conn = connect(tmp_path / "i.db")
    init_schema(conn)
    Indexer(conn).full_rebuild(mini_kb, commit_sha="a" * 40)
    Indexer(conn).full_rebuild(mini_kb)
    assert get_meta(conn, "commit_sha") is None
    conn.close()
