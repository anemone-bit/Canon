"""一个从没为 Canon 准备过的 markdown 目录：到处是 README、用普通的相对链接和图片。

不用改任何东西，每一篇都要打得开、链接点得动、关系图连得上。
"""

from __future__ import annotations

import pytest

from conftest import commit_file, git
from canon.core.db import connect, init_schema
from canon.identity.access import Viewer, viewer_for
from canon.identity.users import create_user
from canon.indexing.gitsync import head_sha
from canon.indexing.indexer import Indexer
from canon.parse.markdown_scan import extract_relative_links, relative_target
from canon.parse.render import DbResolver, render_document
from canon.query.docs import get_doc, recently_updated, uses_evidence
from canon.query.health import broken_links, stale_docs
from canon.writeback.gates import GateItem, run_changeset_gates
from canon.writeback.linkrewrite import rebase_links, rewrite_wikilinks

BOSS = viewer_for("boss", ["admin"], write_allowed=True)
FILES = {
    "README.md": "# 首页\n\n看 [安装](docs/install.md#步骤 \"装\")、[目录](docs/)、[没有](docs/nope.md)、[外站](https://example.com/a.md)。\n\n![图](docs/img/a%20b.png)\n",
    "docs/README.md": "# 文档\n\n[回首页](../README.md) [同级](install.md) [从根算](/api/README.md)\n",
    "docs/install.md": "# 安装\n\n## 步骤\n\n`[示例](nope.md)` 不算。\n\n```\n[示例](nope.md)\n```\n",
    "api/README.md": "# 接口\n\n[![徽章](../docs/img/a%20b.png)](../docs/install.md)\n",
}


@pytest.fixture
def plain(tmp_path):
    root = tmp_path / "plain"
    for path, text in FILES.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    (root / "docs/img").mkdir()
    (root / "docs/img/a b.png").write_bytes(b"png")
    conn = connect(tmp_path / "i.db")
    init_schema(conn)
    Indexer(conn).full_rebuild(root)
    return conn, root


def _names(conn):
    return {r["path"]: r["basename"] for r in conn.execute("SELECT path, basename FROM doc")}


def test_every_readme_can_be_opened(plain):
    conn, root = plain
    assert _names(conn) == {
        "README.md": "README", "docs/README.md": "docs/README", "api/README.md": "api/README", "docs/install.md": "install",
    }
    assert get_doc(conn, viewer=BOSS, basename="docs/README").title == "文档"
    # 工具里直接给路径也认
    assert get_doc(conn, viewer=BOSS, basename="docs/install").path == "docs/install.md"
    assert get_doc(conn, viewer=BOSS, basename="docs/install.md").path == "docs/install.md"
    # 最浅的那篇没了，短名字让给下一篇
    (root / "README.md").unlink()
    Indexer(conn).full_rebuild(root)
    assert _names(conn)["api/README.md"] == "README"


@pytest.mark.parametrize(
    ("href", "want"),
    [
        ("b.md", ("a/b.md", None)), ("../c.md#小 节", ("c.md", "小 节")), ("/x/y.md", ("x/y.md", None)),
        ("<sp ace.md>", ("a/sp ace.md", None)), ("b.md?raw=1#s", ("a/b.md", "s")), ("%E5%AD%97.md", ("a/字.md", None)),
        ("#only", None), ("https://x.y/z.md", None), ("//cdn/z.md", None), ("mailto:a@b.c", None), ("../../etc/passwd", None),
    ],
)
def test_relative_target(href, want):
    assert relative_target(href, "a/doc.md") == want


def test_links_feed_the_graph_and_health(plain):
    conn, _ = plain
    pairs = {
        (r["s"], r["t"])
        for r in conn.execute(
            "SELECT s.path AS s, t.path AS t FROM link l JOIN doc s ON s.id = l.src_doc JOIN doc t ON t.id = l.target_resolved"
        )
    }
    assert pairs == {
        ("README.md", "docs/install.md"), ("docs/README.md", "README.md"), ("docs/README.md", "docs/install.md"),
        ("docs/README.md", "api/README.md"), ("api/README.md", "docs/install.md"),
    }
    # 目录不是断链，代码里的示例不算；真没有的只有这一处
    assert [(b.src_path, b.target_raw, b.form) for b in broken_links(conn)] == [("README.md", "docs/nope.md", "rel")]


def _html(conn, path, viewer=BOSS):
    doc = get_doc(conn, viewer=viewer, path=path)
    return render_document(doc.body, DbResolver(conn, viewer, path))


def test_rendered_links_stay_inside_the_site(plain):
    conn, _ = plain
    home = _html(conn, "README.md")
    assert '<a href="/doc/install#步骤" title="装" class="wikilink">安装</a>' in home
    assert '<a href="/dir/docs" class="dir">目录</a>' in home
    assert '<span class="link-broken" title="断链：目标不存在">没有</span>' in home
    assert '<a href="https://example.com/a.md">外站</a>' in home
    assert 'src="/asset/docs/img/a b.png"' in home
    assert 'href="/doc/README"' in _html(conn, "docs/README.md") and 'href="/doc/api/README"' in _html(conn, "docs/README.md")
    badge = _html(conn, "api/README.md")
    assert 'href="/doc/install"' in badge and 'src="/asset/docs/img/a b.png"' in badge


def test_a_link_to_a_hidden_document_says_nothing_about_it(plain):
    conn, _ = plain
    narrow = Viewer("r", ("r",), scopes=(("r", (("api", True),)),))
    assert '<span class="link-restricted"' in _html(conn, "api/README.md", narrow)


def _gate(conn, item, name, *others):
    reports = run_changeset_gates(conn, [item, *others], viewer=BOSS)
    return next(r for r in reports[0].results if r.gate == name)


def test_gates_treat_plain_links_like_any_other(plain):
    conn, _ = plain
    good = "# 新\n\n[a](install.md) [b](../README.md)\n"
    ok = GateItem(op="create", basename="new", path="docs/new.md", content=good)
    assert _gate(conn, ok, "links_resolve").ok
    bad = _gate(conn, GateItem(op="create", basename="new", path="docs/new.md", content="[a](gone.md)\n"), "links_resolve")
    assert not bad.ok and "docs/gone.md" in bad.message
    # 同一个变更集里新建的也算数
    pair = GateItem(op="create", basename="gone", path="docs/gone.md", content="# x\n")
    assert _gate(conn, GateItem(op="create", basename="new", path="docs/new.md", content="[a](gone.md)\n"), "links_resolve", pair).ok
    # 原有的断链不追究
    edit = GateItem(op="edit", basename="README", path="README.md", content=FILES["README.md"] + "\n加一行\n")
    assert _gate(conn, edit, "links_resolve").ok
    # 换目录会断掉相对链接，所以要拦
    move = GateItem(op="move", basename="install", path="docs/install.md", new_path="guides/install.md")
    assert not _gate(conn, move, "inbound_links").ok


def test_each_folder_may_have_its_own_readme(plain):
    conn, _ = plain
    page = GateItem(op="create", basename="README", path="guides/README.md", content="# 指南\n")
    assert _gate(conn, page, "unique_filename").ok
    dup = GateItem(op="create", basename="install", path="guides/install.md", content="# x\n")
    assert not _gate(conn, dup, "unique_filename").ok


def test_moving_a_document_rewrites_plain_links():
    text = "# x\n\n[a](../docs/old.md#s) `[a](../docs/old.md)` [b](/docs/old.md \"t\") [c](other.md) [[old]]\n"
    new, n = rewrite_wikilinks(text, "old", new_path="guides/新 名.md", src_path="api/x.md", old_path="docs/old.md")
    assert n == 3
    assert new == (
        "# x\n\n[a](../guides/%E6%96%B0%20%E5%90%8D.md#s) `[a](../docs/old.md)` "
        "[b](/guides/%E6%96%B0%20%E5%90%8D.md \"t\") [c](other.md) [[新 名]]\n"
    )
    assert [ln.target for ln in extract_relative_links(new, "api/x.md")] == ["guides/新 名.md", "guides/新 名.md", "api/other.md"]


#: 引用式写法：地址集中写在文末。第一条紧跟在一段文字后面，按 Markdown 的规矩还是那段文字，不是定义
DEFINED = """# 步骤

照 [部署][dep] 做，结构见 ![图][pic]。
[不是定义]: ../docs/gone.md

`[示例]: ../docs/gone.md`

```
[示例]: ../docs/gone.md
```

[dep]: ../docs/old.md#上线 "部署"
[pic]: <img/a b.png>
[站外]: https://example.com/a.md
[^1]: 数据来自2.0版的统计

- [列表里]: old.md
"""


def test_reference_definitions_are_links():
    found = [(ln.target, ln.section, ln.alias, ln.form, ln.line) for ln in extract_relative_links(DEFINED, "api/x.md")]
    assert found == [
        ("docs/old.md", "上线", "dep", "rel", 11), ("api/img/a b.png", None, "pic", "rel", 12), ("api/old.md", None, "列表里", "rel", 16),
    ], "脚注后面是一句话，不是地址"


def test_an_image_defined_at_the_end_is_shown_and_counts_as_a_link(plain):
    conn, root = plain
    (root / "docs/guide.md").write_text("# 指南\n\n![图][i] 与 [首页][h]\n\n[i]: img/only.png\n[h]: ../README.md\n", encoding="utf-8")
    (root / "docs/img/only.png").write_bytes(b"png")
    Indexer(conn).full_rebuild(root)
    page = _html(conn, "docs/guide.md", Viewer("r", ("r",), scopes=(("r", (("docs", True),)),)))
    assert 'src="/asset/docs/img/only.png"' in page, "只有这种写法引用它的图，也要取得到"
    move = GateItem(op="move", basename="README", path="README.md", new_path="总览.md")
    assert "[[guide]]" in _gate(conn, move, "inbound_links").message
    assert [b.target_raw for b in broken_links(conn)] == ["docs/nope.md"]


def test_gates_check_reference_definitions(plain):
    conn, _ = plain
    page = GateItem(op="create", basename="new", path="docs/new.md", content="# 新\n\n[a][1]\n\n[1]: gone.md\n")
    said = _gate(conn, page, "links_resolve")
    assert not said.ok and "docs/gone.md" in said.message


def test_moving_a_document_rewrites_reference_definitions():
    new, n = rewrite_wikilinks(DEFINED, "old", new_path="guides/新.md", src_path="api/x.md", old_path="docs/old.md")
    assert n == 1
    assert new == DEFINED.replace("[dep]: ../docs/old.md#上线", "[dep]: ../guides/%E6%96%B0.md#上线")


def test_a_moved_document_keeps_its_own_reference_definitions():
    there = {"docs/old.md", "api/img/a b.png"}
    new, n = rebase_links(DEFINED, old_path="api/x.md", new_path="guides/deep/x.md", exists=there.__contains__)
    assert n == 2, "本来就断着的那条不动"
    assert new == DEFINED.replace("[dep]: ../docs/old.md", "[dep]: ../../docs/old.md").replace(
        "<img/a b.png>", "<../../api/img/a b.png>"
    )


def test_renaming_through_a_proposal_updates_plain_backlinks(wb):
    from canon.writeback import proposals as P
    from canon.writeback.publish import publish
    from canon.writeback.sync import sync

    src = "business_documentation/platform/crm/plain.md"
    commit_file(wb.repo, src, "---\ntitle: 普通链接\nservice: crm\nevidence: 源码核实\nupdated: 2026-10-01\n---\n\n[库表](../../../program/databases/crm-库表结构.md)\n")
    git(wb.repo, "push", "-q", "origin", "HEAD")
    sync(wb.conn, wb.settings)
    create_user(wb.conn, "boss", "pw-boss-123456", roles=["admin"])
    create_user(wb.conn, "mover", "pw-mover-123456", roles=["admin"])
    mover = viewer_for("mover", ["admin"], write_allowed=True)
    p = P.submit(
        wb.conn, mover, kind="move", target_basename="crm-库表结构", target_zone="program/databases",
        target_filename="crm-数据库表.md", rationale="改名", rewrite_links=True,
    )
    publish(wb.conn, wb.settings, P.approve(wb.conn, BOSS, p.id, "好"), BOSS)
    assert "(../../../program/databases/crm-%E6%95%B0%E6%8D%AE%E5%BA%93%E8%A1%A8.md)" in (wb.repo / src).read_text(encoding="utf-8")
    assert head_sha(wb.repo) == head_sha(wb.origin)


def test_a_broken_canon_toml_shows_up_in_health(app_client):
    settings = app_client.app_settings
    assert "layout_error" not in app_client.get("/api/health/all").json()
    with open(settings.kb_root / "canon.toml", "a", encoding="utf-8") as fh:
        fh.write("\n[typo]\n")
    conn = connect(settings.db_path)
    Indexer(conn).full_rebuild(settings.kb_root)
    conn.close()
    assert "typo" in app_client.get("/api/health/all").json()["layout_error"]


def test_docs_that_declare_nothing_are_not_called_stale(plain):
    """没写日期、也没人要求写：不挂「引用前先核实」，更新日期用文件自己的。"""
    conn, root = plain
    doc = get_doc(conn, viewer=BOSS, basename="install")
    assert doc.provenance.stale is False and doc.provenance.updated is None
    assert doc.changed and len(doc.changed) == 10
    assert stale_docs(conn, viewer=BOSS) == []
    assert uses_evidence(conn, viewer=BOSS) is False


def test_requiring_a_date_makes_undated_docs_stale(plain):
    conn, root = plain
    (root / "canon.toml").write_text('version = 1\nrequired = ["updated"]\n', encoding="utf-8")
    (root / "docs/dated.md").write_text("---\nupdated: 2001-02-03\nevidence: 实测\n---\n# 旧\n", encoding="utf-8")
    Indexer(conn).full_rebuild(root)
    assert [(d.path, d.updated) for d in stale_docs(conn, viewer=BOSS)] == [
        ("docs/dated.md", "2001-02-03"), ("docs/install.md", None),
    ]
    assert get_doc(conn, viewer=BOSS, basename="install").provenance.stale is True
    assert get_doc(conn, viewer=BOSS, basename="docs/README").provenance.stale is False
    assert recently_updated(conn, viewer=BOSS)[-1].path == "docs/dated.md"
    assert uses_evidence(conn, viewer=BOSS) is True
