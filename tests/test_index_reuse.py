"""重建索引只为变了的内容付钱，结果和从头建的一模一样。

监听一个普通目录时，改一个字也会走到全量重建；以前每次都把全库重新分一遍词，链接与词频还占着写锁算。
"""

from __future__ import annotations

import random
import shutil

import jieba
import pytest

import canon.indexing.indexer as indexer_mod
from canon import cli
from canon.core.config import Settings
from canon.core.db import META_INDEX_REV, connect, get_meta, init_schema, set_meta
from canon.indexing import passes
from canon.indexing.gitsync import head_sha
from canon.indexing.indexer import INDEX_REV, Indexer, is_current
from canon.indexing.watch import Watcher
from conftest import commit_file
from synonym_helpers import LEXICON_PATH, doc, lexicon_doc, make_kb


@pytest.fixture
def kb(tmp_path, mini_kb):
    root = tmp_path / "kb"
    shutil.copytree(mini_kb, root)
    return root


@pytest.fixture
def cuts(monkeypatch):
    """每次分词切的文本。"""
    seen: list[str] = []
    real = jieba.cut_for_search
    monkeypatch.setattr(jieba, "cut_for_search", lambda text, *a, **k: seen.append(text) or real(text, *a, **k))
    return seen


#: 派生表的内容，去掉每次重建都可能不同的 id
_DUMPS = {
    "doc": "SELECT path, basename, title, zone, dir, service, frontmatter, fm_error, kind, verified, updated, undated, "
    "created_at, git_updated_at, content_sha, body FROM doc",
    "fts": "SELECT d.path, f.title, f.body FROM doc_fts f LEFT JOIN doc d ON d.id = f.rowid",
    "link": "SELECT d.path, l.target_raw, l.target_section, l.alias, t.path AS tp, a.path AS ap, l.form, l.embed, l.line "
    "FROM link l JOIN doc d ON d.id = l.src_doc LEFT JOIN doc t ON t.id = l.target_resolved "
    "LEFT JOIN asset a ON a.id = l.target_asset",
    "asset": "SELECT path, basename FROM asset",
    "tag": "SELECT d.path, t.tag FROM doc_tag t JOIN doc d ON d.id = t.doc",
    "term": "SELECT dir, zone, term, n, docs FROM dir_term",
    "route": "SELECT d.path, r.method, r.full_path, r.heading, r.line FROM api_route r JOIN doc d ON d.id = r.doc",
    "table": "SELECT d.path, t.table_name, t.heading, t.line FROM db_table t JOIN doc d ON d.id = t.doc",
    "service": "SELECT s.name, s.domain, s.external, d.path FROM service s LEFT JOIN doc d ON d.id = s.profile_doc",
    "service_edge": "SELECT e.service, d.path, e.derivation FROM service_edge e JOIN doc d ON d.id = e.doc",
    "synonym": "SELECT grp, tbl, line, kind, term, tokens FROM synonym_term",
}


def dump(conn) -> dict[str, list]:
    return {name: sorted(map(repr, map(tuple, conn.execute(sql)))) for name, sql in _DUMPS.items()}


def from_scratch(tmp_path, root, **kwargs) -> tuple[dict[str, list], tuple[int, int, int]]:
    """换一个空库从头建一遍。"""
    fresh = connect(":memory:")
    init_schema(fresh)
    stats = Indexer(fresh).full_rebuild(root, **kwargs)
    out = dump(fresh), (stats.docs, stats.links, stats.broken_links)
    fresh.close()
    return out


def assert_same(conn, stats, tmp_path, root) -> None:
    want, counts = from_scratch(tmp_path, root)
    got = dump(conn)
    for name in want:
        assert got[name] == want[name], name
    assert (stats.docs, stats.links, stats.broken_links) == counts


def write(root, rel, text) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(text.encode("utf-8"))


# ── 分词 ───────────────────────────────────────────────────────────


def test_the_watcher_only_tokenizes_the_edited_document(tmp_path, kb, cuts):
    settings = Settings(kb_root=kb, db_path=tmp_path / "i.db")
    conn = connect(settings.db_path)
    init_schema(conn)
    watcher = Watcher(settings)
    watcher.tick()
    assert watcher.tick() is True and cuts
    readme = kb / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + "\n独角兽\n", encoding="utf-8")
    cuts.clear()
    watcher.tick()
    assert watcher.tick() is True
    assert cuts and len(cuts) <= 2, "只有改过的那篇：标题一次、正文一次"
    assert conn.execute("SELECT count(*) FROM doc_fts WHERE doc_fts MATCH '独角兽'").fetchone()[0] == 1
    conn.close()


def test_a_moved_document_is_not_tokenized_again(conn, kb, cuts):
    Indexer(conn).full_rebuild(kb)
    old = kb / "requirements" / "PRD" / "REQ-1-示例-PRD.md"
    (kb / "archive").mkdir()
    old.rename(kb / "archive" / old.name)
    cuts.clear()
    Indexer(conn).full_rebuild(kb)
    assert cuts == []


def test_fresh_recomputes_everything(conn, kb, cuts):
    """``canon index`` 用它：换了分词词典之后，靠内容有没有变是看不出来的。"""
    Indexer(conn).full_rebuild(kb)
    conn.execute("UPDATE doc_fts SET body = '旧规则切的'")
    Indexer(conn).full_rebuild(kb)
    assert conn.execute("SELECT count(*) FROM doc_fts WHERE body = '旧规则切的'").fetchone()[0] == 9, "平时沿用"
    Indexer(conn).full_rebuild(kb, fresh=True)
    assert conn.execute("SELECT count(*) FROM doc_fts WHERE body = '旧规则切的'").fetchone()[0] == 0


@pytest.mark.parametrize("stored", [None, "旧的"])
def test_an_index_built_by_older_rules_is_recomputed(conn, git_kb, stored):
    repo, _ = git_kb
    ix = Indexer(conn)
    old = head_sha(repo)
    ix.full_rebuild(repo, commit_sha=old)
    assert is_current(conn) and get_meta(conn, META_INDEX_REV) == INDEX_REV
    conn.execute("UPDATE doc_fts SET body = '旧规则切的'")
    conn.execute("DELETE FROM meta WHERE key = ?", (META_INDEX_REV,))
    if stored:
        set_meta(conn, META_INDEX_REV, stored)
    assert not is_current(conn)
    ix.incremental(repo, old, commit_file(repo, "新的.md", "# 新的\n"))
    assert is_current(conn)
    assert conn.execute("SELECT count(*) FROM doc_fts WHERE body = '旧规则切的'").fetchone()[0] == 0


def test_upgrading_recomputes_the_index_on_the_next_start(tmp_path, git_kb, cuts):
    """git 库重启时 commit 没变，本来什么都不用做；程序换了分词规则，就得自己重算，账号等数据原样留着。"""
    repo, _ = git_kb
    settings = Settings.from_env({"CANON_KB_ROOT": str(repo), "CANON_DB_PATH": str(tmp_path / "i.db")})
    conn = connect(settings.db_path)
    init_schema(conn)
    cli._first_run(settings, conn)
    conn.execute("DELETE FROM meta WHERE key = ?", (META_INDEX_REV,))  # 老版本建的索引没有这一项
    conn.execute("UPDATE doc_fts SET body = '旧规则切的'")
    people = [tuple(r) for r in conn.execute("SELECT * FROM user")]
    assert people

    _, lines = cli._first_run(settings, conn)
    assert any("索引完成" in line for line in lines)
    assert conn.execute("SELECT count(*) FROM doc_fts WHERE body = '旧规则切的'").fetchone()[0] == 0
    assert [tuple(r) for r in conn.execute("SELECT * FROM user")] == people

    cuts.clear()
    _, lines = cli._first_run(settings, conn)
    assert lines == [] and cuts == [], "只重算这一次"
    conn.close()


def test_the_index_command_recomputes_everything(tmp_path, kb, cuts, capsys):
    args = ["--kb-root", str(kb), "--db", str(tmp_path / "i.db"), "index"]
    assert cli.main(args) == 0
    first = len(cuts)
    assert cli.main(args) == 0 and len(cuts) == 2 * first > 0


def test_a_failed_recompute_leaves_the_old_index_and_its_revision(conn, kb, monkeypatch):
    Indexer(conn).full_rebuild(kb)
    set_meta(conn, META_INDEX_REV, "旧的")
    before = dump(conn)

    def boom(*args, **kwargs):
        raise RuntimeError("落库时炸了")

    monkeypatch.setattr(indexer_mod, "rebuild_services", boom)
    write(kb, "新的.md", "# 新的\n")
    with pytest.raises(RuntimeError):
        Indexer(conn).full_rebuild(kb)
    assert dump(conn) == before and get_meta(conn, META_INDEX_REV) == "旧的"


# ── 链接与词频在写事务外面算 ───────────────────────────────────────


@pytest.fixture
def heavy(monkeypatch):
    """记下链接提取与词频计数：处理了哪些、当时在不在事务里。"""
    calls: dict[str, list] = {"links": [], "terms": [], "locked": []}
    watched: list = []

    def spy(name, real):
        def run(first, *args, **kwargs):
            if name == "terms":
                first = list(first)
                calls["terms"].extend(directory for directory, _, _ in first)
            else:
                calls["links"].append(first)
            calls["locked"].extend(c.in_transaction for c in watched)
            return real(first, *args, **kwargs)

        return run

    monkeypatch.setattr(indexer_mod, "extract_links", spy("links", passes.extract_links))
    monkeypatch.setattr(indexer_mod, "count_terms", spy("terms", passes.count_terms))
    return calls, watched


def test_links_and_terms_are_computed_outside_the_write_transaction(conn, git_kb, heavy):
    repo, _ = git_kb
    calls, watched = heavy
    watched.append(conn)
    old = head_sha(repo)
    Indexer(conn).full_rebuild(repo, commit_sha=old)
    assert len(calls["links"]) == 9 and calls["terms"]
    Indexer(conn).incremental(repo, old, commit_file(repo, "新的.md", "# 新的\n"))
    assert calls["locked"] and not any(calls["locked"])


@pytest.mark.parametrize("how", ["full", "incremental"])
def test_an_edit_does_not_rescan_the_other_documents(conn, git_kb, heavy, how):
    repo, _ = git_kb
    calls, _ = heavy
    old = head_sha(repo)
    ix = Indexer(conn)
    ix.full_rebuild(repo, commit_sha=old)
    new = commit_file(repo, "llm/services/crm.md", "# crm\n\n见 [[crm-库表结构]]\n")
    calls["links"].clear(), calls["terms"].clear()
    if how == "full":
        ix.full_rebuild(repo, commit_sha=new)
    else:
        ix.incremental(repo, old, new)
    assert calls["links"] == ["llm/services/crm.md"]
    assert set(calls["terms"]) == {"llm/services"}


# ── 结果和从头建的一样 ─────────────────────────────────────────────


def test_links_elsewhere_follow_documents_and_assets_that_come_and_go(conn, tmp_path):
    kb = make_kb(tmp_path, {"a.md": "[[b]] ![[图]] [说明](LICENSE) [目录](docs)\n", "docs/c.md": "[[a]]\n"})
    ix = Indexer(conn)

    def state():
        assert_same(conn, ix.full_rebuild(kb), tmp_path, kb)
        return dump(conn)["link"]

    state()
    write(kb, "b.md", "# b\n")
    assert "'b.md'" in "".join(state())
    (kb / "图.png").write_bytes(b"png")
    assert "'图.png'" in "".join(state())
    (kb / "LICENSE").write_bytes(b"MIT")
    assert "'LICENSE'" in "".join(state()), "原来当目录跳过的，现在是附件"
    (kb / "b.md").unlink()
    (kb / "图.png").unlink()
    assert "'b.md'" not in "".join(state())


def test_a_touched_file_gets_its_new_time(conn, tmp_path):
    import os

    kb = make_kb(tmp_path, {"a.md": "# a\n"})
    Indexer(conn).full_rebuild(kb)
    os.utime(kb / "a.md", (1_700_000_000, 1_700_000_000))
    assert_same(conn, Indexer(conn).full_rebuild(kb), tmp_path, kb)


def test_a_new_layout_reaches_documents_that_did_not_change(conn, kb, cuts):
    Indexer(conn).full_rebuild(kb)
    write(kb, "canon.toml", 'version = 1\n[[section]]\npath = "llm"\nlabel = "模型"\n')
    cuts.clear()
    stats = Indexer(conn).full_rebuild(kb)
    assert cuts == []
    assert_same(conn, stats, conn, kb)


def test_the_lexicon_document_stays_out_of_the_fulltext_index(conn, tmp_path):
    """词表正文不进全文索引；和它一字不差的另一篇照常进。"""
    text = lexicon_doc("| 入金、deposit | | |")
    kb = make_kb(tmp_path, {LEXICON_PATH: text, "副本.md": text, "a.md": doc("a", "入金")})
    for _ in range(2):
        assert_same(conn, Indexer(conn).full_rebuild(kb), tmp_path, kb)
    bodies = {r["path"]: r["body"] for r in conn.execute("SELECT d.path, f.body FROM doc_fts f JOIN doc d ON d.id = f.rowid")}
    assert bodies[LEXICON_PATH] == "" and "deposit" in bodies["副本.md"]


@pytest.mark.parametrize("seed", range(4))
def test_any_sequence_of_edits_ends_up_like_a_fresh_build(conn, tmp_path, seed):
    """随机加、改、删、挪文档与附件，每一步都与空库从头建的逐表相同。"""
    rnd = random.Random(seed)
    kb = make_kb(tmp_path, {"README.md": "# 首页\n\n[[甲]] [[乙]]\n"})
    ix = Indexer(conn)
    stems, folders = ["甲", "乙", "丙", "README"], ["", "x/", "x/y/", "服务/"]

    def text() -> str:
        head = rnd.choice(["", "---\nservice: 甲\ntags: [t, u]\n---\n", "---\nkind: api\n---\n", "---\nbad: -\n---\n"])
        body = [f"# {rnd.choice(stems)}", "", f"[[{rnd.choice(stems)}]] 和 [字]({rnd.choice(folders)}{rnd.choice(stems)}.md)"]
        body += [f"![[{rnd.choice(stems)}]] ![图](p{rnd.randrange(2)}.png) [夹]({rnd.choice(['x', 'x/y', 'LICENSE'])})"]
        body += ["", "## GET /a — B", "", rnd.choice(["退款流程 CRM", "对账 crm", "结算"])]
        return head + "\n".join(body) + "\n"

    for _ in range(12):
        rel = rnd.choice(folders) + rnd.choice(stems) + ".md"
        what = rnd.choice(["write", "write", "delete", "move", "asset", "lexicon"])
        if what == "delete":
            (kb / rel).unlink(missing_ok=True)
        elif what == "move" and (kb / rel).exists():
            (kb / "x").mkdir(exist_ok=True)
            (kb / rel).replace(kb / "x" / "丙.md")
        elif what == "asset":
            asset = kb / rnd.choice(["甲.png", "x/甲.png", "p0.png", "LICENSE", "x/p1.png"])
            asset.parent.mkdir(exist_ok=True)
            asset.unlink() if asset.exists() else asset.write_bytes(b"x")
        elif what == "lexicon":
            write(kb, LEXICON_PATH, lexicon_doc(rnd.choice(["| 退款、refund | | |", "| 结算、对账 | | |"])))
        else:
            write(kb, rel, text())
        assert_same(conn, ix.full_rebuild(kb), tmp_path, kb)
