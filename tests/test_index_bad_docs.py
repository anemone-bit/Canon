"""一篇写坏的文档只影响它自己：其余照常进索引，它的路径和原因出现在库健康的 frontmatter 清单里。"""

from __future__ import annotations

import json

import pytest

import canon.indexing.indexer as indexer_mod
from canon.core.db import META_UNREAD, get_meta
from canon.identity.access import Viewer
from canon.indexing.gitsync import head_sha
from canon.indexing.indexer import Indexer, parse_doc
from canon.indexing.storable import MAX_CHARS
from canon.query.health import missing_frontmatter
from canon.query.search import Fts5SearchBackend
from canon.writeback.sync import reindex
from conftest import commit_file, git
from synonym_helpers import make_kb

GOOD = "# 好的\n\n独角兽结算口径。\n"


def fm(row: dict) -> dict:
    return json.loads(row["frontmatter"])


def bomb(levels: int) -> str:
    """YAML 别名一层套一层：写出来几百字节，展开每层大 9 倍。"""
    lines = ["l0: &l0 [哈, 哈, 哈, 哈, 哈, 哈, 哈, 哈, 哈]"]
    lines += [f"l{i}: &l{i} [{', '.join([f'*l{i - 1}'] * 9)}]" for i in range(1, levels + 1)]
    return "---\nservice: crm\n" + "\n".join(lines) + "\n---\n# 炸弹\n"


def names(conn) -> set[str]:
    return {r["path"] for r in conn.execute("SELECT path FROM doc")}


def problems(conn, viewer=None) -> dict[str, str]:
    return {r.path: r.reason for r in missing_frontmatter(conn, viewer)}


def unread(conn) -> list[str]:
    """记下来、等能读了再补的那几篇。"""
    return json.loads(get_meta(conn, META_UNREAD))


def only(directory: str) -> Viewer:
    """只看得见这一个目录的人。"""
    return Viewer(user_id=None, roles=("r",), scopes=(("r", ((directory, True),)),))


# ── frontmatter 总能存得下 ─────────────────────────────────────────


def test_dates_and_other_values_can_be_keys():
    row = parse_doc("a.md", "---\nchangelog:\n  2026-01-05: 初稿\n  1: 一\n2026-02-01: 顶层\n---\n# a\n")
    assert fm(row) == {"changelog": {"2026-01-05": "初稿", "1": "一"}, "2026-02-01": "顶层"}
    assert row["fm_error"] is None, "写法合法，不算毛病"


def test_a_mapping_in_a_plain_field_does_not_break_the_row():
    row = parse_doc("a.md", "---\nservice:\n  2026-01-05: crm\n---\n# a\n")
    assert "2026-01-05" in row["service"]


def test_escaped_emoji_become_real_characters():
    row = parse_doc("a.md", '---\ntitle: "上线 \\ud83d\\ude80"\ntags: ["半个 \\ud83d"]\n---\n正文\n')
    assert row["title"] == "上线 🚀"
    assert fm(row)["tags"] == ["半个 \ufffd"]


def test_numbers_json_cannot_write_are_kept_as_text():
    """``NaN`` 存进去，文档接口就回不出合法的 JSON。"""
    row = parse_doc("a.md", "---\nratio: .nan\nmax: .inf\nn: 1.5\n---\n# a\n")
    assert fm(row) == {"ratio": "nan", "max": "inf", "n": 1.5}


def test_a_self_referencing_value_is_dropped_and_reported():
    row = parse_doc("a.md", "---\nservice: crm\nloop: &x [*x]\n---\n# a\n")
    assert fm(row) == {"service": "crm"} and row["service"] == "crm"
    assert "loop" in row["fm_error"]


def test_expanded_aliases_are_capped():
    text = bomb(7)
    assert len(text) < 1000
    row = parse_doc("a.md", text)
    kept = fm(row)
    assert kept["service"] == "crm" and "l1" in kept, "放得下的键照留"
    assert len(row["frontmatter"]) < 10 * MAX_CHARS
    assert "l7" not in kept and "l7" in row["fm_error"]


# ── 一篇坏的不拖垮整库 ─────────────────────────────────────────────


def test_a_date_key_does_not_stop_the_rebuild(conn, tmp_path):
    kb = make_kb(tmp_path, {"bad.md": "---\nchangelog:\n  2026-01-05: 初稿\n---\n# bad\n", "good.md": GOOD})
    stats = Indexer(conn).full_rebuild(kb)
    assert names(conn) == {"bad.md", "good.md"} and stats.errors == ()
    assert Fts5SearchBackend(conn).search("独角兽").total == 1


def test_dropped_values_show_up_in_health(conn, tmp_path):
    Indexer(conn).full_rebuild(make_kb(tmp_path, {"docs/bad.md": "---\nloop: &x [*x]\n---\n# bad\n"}))
    assert "loop" in problems(conn)["docs/bad.md"]


@pytest.fixture
def explode(monkeypatch):
    """让指定路径在解析时出一个想不到的错。"""
    bad: set[str] = set()
    real = parse_doc

    def parse(rel, *args, **kwargs):
        if rel in bad:
            raise RuntimeError("解析炸了")
        return real(rel, *args, **kwargs)

    monkeypatch.setattr(indexer_mod, "parse_doc", parse)
    return bad


def test_an_unexpected_failure_skips_only_that_document(conn, tmp_path, explode):
    kb = make_kb(tmp_path, {"docs/bad.md": "# 坏的\n", "docs/ok.md": "# ok\n", "open/a.md": "# a\n", "good.md": GOOD})
    explode.add("docs/bad.md")
    stats = Indexer(conn).full_rebuild(kb)
    assert names(conn) == {"docs/ok.md", "open/a.md", "good.md"}
    assert len(stats.errors) == 1 and stats.errors[0].startswith("docs/bad.md：") and "解析炸了" in stats.errors[0]
    assert unread(conn) == [], "内容有毛病的，再读多少遍也一样"
    assert "解析炸了" in problems(conn)["docs/bad.md"]
    assert "docs/bad.md" in problems(conn, only("docs"))
    assert "docs/bad.md" not in problems(conn, only("open")), "看不见这个目录的人不知道有它"
    explode.clear()
    Indexer(conn).full_rebuild(kb)
    assert names(conn) == {"docs/bad.md", "docs/ok.md", "open/a.md", "good.md"} and "docs/bad.md" not in problems(conn)


@pytest.fixture
def locked(monkeypatch):
    """这些名字的文件读不出来，像被别的程序锁着那样。"""
    held: set[str] = set()
    real = indexer_mod._read

    def read(file):
        if file.name in held:
            raise PermissionError(13, "被占用")
        return real(file)

    monkeypatch.setattr(indexer_mod, "_read", read)
    return held


def test_an_unreadable_document_keeps_its_previous_version(conn, tmp_path, locked):
    """被别的程序锁住、没有读权限：索引里有上一版就留着，不能让它从站上消失。"""
    kb = make_kb(tmp_path, {"a.md": GOOD, "b.md": "# b\n"})
    Indexer(conn).full_rebuild(kb)
    locked |= {"a.md", "c.md"}
    (kb / "b.md").write_text("# b\n\n长颈鹿\n", encoding="utf-8")
    (kb / "c.md").write_text("# c\n", encoding="utf-8")
    Indexer(conn).full_rebuild(kb)
    search = Fts5SearchBackend(conn).search
    assert names(conn) == {"a.md", "b.md"} and search("独角兽").total == 1 and search("长颈鹿").total == 1
    assert {"a.md", "c.md"} == set(problems(conn)) == set(unread(conn))
    conn.execute("UPDATE doc_fts SET body = '旧规则切的'")
    Indexer(conn).full_rebuild(kb, fresh=True)
    assert names(conn) == {"a.md", "b.md"} and search("独角兽").total == 1, "全部重算时也不丢，上一版重新分词"
    locked.clear()
    assert Indexer(conn).full_rebuild(kb).errors == ()
    assert names(conn) == {"a.md", "b.md", "c.md"} and problems(conn) == {}


def test_names_that_are_not_utf8_are_reported_not_fatal(conn, tmp_path):
    """旧系统打的包解开后常见：文件名是别的编码。文档和附件都可能这样。"""
    kb = make_kb(tmp_path, {"good.md": GOOD, "docs/a.md": "# a\n"})
    try:
        (kb / "docs" / "\udcc4\udce3.md").write_text("# x\n", encoding="utf-8")
        (kb / "docs" / "\udcc4.png").write_bytes(b"png")
    except OSError:
        pytest.skip("这个文件系统不收这种文件名")
    stats = Indexer(conn).full_rebuild(kb)
    assert names(conn) == {"good.md", "docs/a.md"}
    assert conn.execute("SELECT count(*) FROM asset").fetchone()[0] == 0
    assert len(stats.errors) == 2 and all("UTF-8" in e for e in stats.errors)
    assert set(problems(conn)) == {"docs/\ufffd\ufffd.md", "docs/\ufffd.png"}
    assert problems(conn, only("别处")) == {}, "看不见这个目录的人不知道有它"


# ── 增量同理 ───────────────────────────────────────────────────────


def test_a_bad_document_in_a_commit_does_not_block_the_next_ones(conn, git_kb, explode):
    repo, _ = git_kb
    start = head_sha(repo)
    ix = Indexer(conn)
    ix.full_rebuild(repo, commit_sha=start)
    bad = commit_file(repo, "bad.md", "# 坏的\n")
    explode.add("bad.md")
    stats = ix.incremental(repo, start, bad)
    assert len(stats.errors) == 1 and get_meta(conn, "commit_sha") == bad
    after = commit_file(repo, "good.md", GOOD)
    ix.incremental(repo, bad, after)
    assert "good.md" in names(conn) and "bad.md" not in names(conn)
    assert "解析炸了" in problems(conn)["bad.md"], "没修之前一直看得到"
    explode.clear()
    fixed = commit_file(repo, "bad.md", "# 修好了\n")
    ix.incremental(repo, after, fixed)
    assert "bad.md" in names(conn) and "bad.md" not in problems(conn)


# ── 同步那一刻读不了的，之后要补上 ─────────────────────────────────


def body(conn, path) -> str | None:
    row = conn.execute("SELECT body FROM doc WHERE path = ?", (path,)).fetchone()
    return None if row is None else row["body"]


def test_a_document_unreadable_during_a_sync_is_caught_up_later(conn, git_kb, locked):
    """文件之后未必再有提交，得自己记着；一直读不了的，也不能每次同步都重写一遍索引。"""
    repo, _ = git_kb
    reindex(conn, repo, commit_file(repo, "a.md", "# 旧的\n"))
    locked.add("a.md")
    head = commit_file(repo, "a.md", GOOD)
    assert reindex(conn, repo, head)[0] == "incremental" and unread(conn) == ["a.md"]
    assert "旧的" in body(conn, "a.md") and "读不了" in problems(conn)["a.md"]
    gen = get_meta(conn, "index_gen")
    assert reindex(conn, repo, head)[0] == "none" and get_meta(conn, "index_gen") == gen

    head = commit_file(repo, "b.md", "# b\n")
    assert reindex(conn, repo, head)[0] == "incremental" and unread(conn) == ["a.md"], "中间有别的提交也还记着"
    locked.clear()
    assert reindex(conn, repo, head)[0] == "incremental"
    assert "独角兽" in body(conn, "a.md") and "a.md" not in problems(conn)
    assert reindex(conn, repo, head)[0] == "none"


def test_the_next_commit_brings_in_what_the_first_index_could_not_read(conn, git_kb, locked):
    repo, _ = git_kb
    head = commit_file(repo, "a.md", GOOD)
    locked.add("a.md")
    assert reindex(conn, repo, head)[0] == "full" and unread(conn) == ["a.md"] and body(conn, "a.md") is None
    locked.clear()
    assert reindex(conn, repo, commit_file(repo, "b.md", "# b\n"))[0] == "incremental" and unread(conn) == []
    assert "独角兽" in body(conn, "a.md") and "a.md" not in problems(conn)


@pytest.mark.parametrize("committed", [True, False])
def test_an_unreadable_document_that_is_gone_is_forgotten(conn, git_kb, locked, committed):
    repo, _ = git_kb
    head = commit_file(repo, "a.md", GOOD)
    reindex(conn, repo, head)
    locked.add("a.md")
    head = commit_file(repo, "a.md", "# 新的\n")
    reindex(conn, repo, head)
    locked.clear()
    (repo / "a.md").unlink()
    if committed:
        git(repo, "commit", "-qam", "删掉")
        head = head_sha(repo)
    assert reindex(conn, repo, head)[0] == "incremental" and unread(conn) == []
    assert body(conn, "a.md") is None and "a.md" not in problems(conn)
    assert reindex(conn, repo, head)[0] == "none"
