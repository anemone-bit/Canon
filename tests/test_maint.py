"""服务器上的维护：真 git + 临时 bare 仓库。

`kb.repo` 是线上工作副本（CANON_KB_ROOT），`kb.origin` 是 bare 仓库，`kb.edit` 是维护副本（CANON_MAINT_ROOT）。
维护副本在测试里另外关签名（Global Constraints）。
"""

from __future__ import annotations

import dataclasses
import sqlite3
import subprocess

import pytest

from conftest import commit_file, git, parse_trailers
from canon.core import audit
from canon.core.audit import recent
from canon.core.version import content_version
from canon.identity.access import viewer_for
from canon.identity.users import create_user, set_status
from canon.writeback import engine
from canon.writeback import maint as M
from canon.writeback.attribution import Attribution
from canon.writeback.sync import sync
from canon.writeback.worker import Worker

API = "program/apis/crm/crm-Customer.md"
FLOW = "business_documentation/platform/crm/crm-业务与数据流转.md"
OLD = "# crm · CustomerController"


@pytest.fixture
def kb(wb, tmp_path):
    create_user(wb.conn, "lisi", "pw-123456", roles=["dev"], display_name="李四")
    create_user(wb.conn, "boss", "pw-123456", roles=["admin"], display_name="老板")
    create_user(wb.conn, "zhao", "pw-123456", roles=["dev"], display_name="赵六")
    set_status(wb.conn, "zhao", "disabled")
    wb.edit = tmp_path / "canon-edit"
    wb.settings = dataclasses.replace(wb.settings, maint_root=wb.edit)
    return wb


def _begin(kb, who="lisi"):
    out = M.begin(kb.conn, kb.settings, as_user=who)
    assert out.code == M.EXIT_OK, out.lines
    git(kb.edit, "config", "commit.gpgsign", "false")
    return out


def _text(root, rel):
    return (root / rel).read_bytes().decode("utf-8")


def _said(out, words):
    return words in "\n".join(out.lines)


# ── begin ────────────────────────────────────────────────────────


def test_begin_clones_a_fresh_copy_signed_as_the_maintainer(kb):
    out = _begin(kb)
    assert git(kb.edit, "rev-parse", "HEAD").strip() == git(kb.origin, "rev-parse", "main").strip()
    assert git(kb.edit, "config", "user.name").strip() == "李四"
    assert git(kb.edit, "config", "user.email").strip() == "lisi@canon.local"
    assert git(kb.edit, "config", "canon.maintainer").strip() == "lisi"
    assert git(kb.edit, "config", "core.autocrlf").strip() == "false"
    assert _said(out, "已克隆维护副本")


def test_begin_clones_into_an_empty_directory_made_by_server_sh(kb):
    """server.sh 的 update 预先建好空的 /srv/canon-edit（运行用户在 /srv 下自己建不了）。"""
    kb.edit.mkdir()
    _begin(kb)
    assert (kb.edit / API).is_file()


def test_begin_refuses_a_directory_that_is_not_a_repository(kb):
    kb.edit.mkdir()
    (kb.edit / "notes.txt").write_text("别人的东西", encoding="utf-8")
    out = M.begin(kb.conn, kb.settings, as_user="lisi")
    assert out.code == M.EXIT_ERROR and _said(out, "不是 git 仓库")
    assert sorted(p.name for p in kb.edit.iterdir()) == ["notes.txt"]


def test_begin_fast_forwards_and_lists_what_came_in(kb, clone_of):
    _begin(kb)
    other = clone_of()
    commit_file(other, FLOW, _text(other, FLOW) + "\n别处补的一行\n", "别处推来的", push=True)
    out = M.begin(kb.conn, kb.settings, as_user="lisi")
    assert out.code == M.EXIT_OK
    assert git(kb.edit, "rev-parse", "HEAD").strip() == git(other, "rev-parse", "HEAD").strip()
    assert _said(out, "快进了 1 个提交") and _said(out, "别处推来的")
    assert _said(M.begin(kb.conn, kb.settings, as_user="lisi"), "已是最新")


@pytest.mark.parametrize("leftover,words", [("dirty", "没发布的改动"), ("unpushed", "还没推上去"), ("merging", "merge 中间")])
def test_begin_refuses_while_the_last_round_is_unfinished(kb, clone_of, leftover, words):
    _begin(kb)
    text = _text(kb.edit, API)
    if leftover == "dirty":
        (kb.edit / API).write_bytes((text + "\n改了一半\n").encode("utf-8"))
    elif leftover == "unpushed":
        commit_file(kb.edit, API, text + "\n提交了没推\n", "没推")
    else:
        other = clone_of()
        commit_file(other, API, text.replace(OLD, OLD + "（乙）"), "乙", push=True)
        commit_file(kb.edit, API, text.replace(OLD, OLD + "（甲）"), "甲")
        git(kb.edit, "fetch", "-q", "origin")
        assert subprocess.run(["git", "merge", "-q", "origin/main"], cwd=kb.edit, capture_output=True).returncode != 0
    head = git(kb.edit, "rev-parse", "HEAD")
    out = M.begin(kb.conn, kb.settings, as_user="lisi")
    assert out.code == M.EXIT_ERROR and _said(out, words), out.lines
    assert git(kb.edit, "rev-parse", "HEAD") == head, "什么都不动"


@pytest.mark.parametrize("who", ["nobody", "zhao"])
def test_begin_needs_an_active_account(kb, who):
    out = M.begin(kb.conn, kb.settings, as_user=who)
    assert out.code == M.EXIT_ERROR and _said(out, "不存在或已停用")
    assert not kb.edit.exists()


def test_begin_mentions_unpushed_commits_on_the_live_copy(kb):
    commit_file(kb.repo, FLOW, _text(kb.repo, FLOW) + "\n站内落的\n", "推送失败留下的", as_bot=True)
    out = _begin(kb)
    assert _said(out, "线上副本有 1 个未推送的提交")


# ── status ───────────────────────────────────────────────────────


def test_status_shows_changes_how_far_behind_and_who(kb, clone_of):
    _begin(kb)
    (kb.edit / API).write_bytes((_text(kb.edit, API) + "\n改一行\n").encode("utf-8"))
    (kb.edit / "llm/services/new.md").write_text("# 新\n", encoding="utf-8")
    other = clone_of()
    commit_file(other, FLOW, _text(other, FLOW) + "\n别处\n", "别处", push=True)
    out = M.status(kb.settings)
    assert out.code == M.EXIT_OK
    assert _said(out, API) and _said(out, "llm/services/new.md")
    assert _said(out, "落后 bare 仓库 1 个提交") and _said(out, "维护者：lisi")
    assert not _said(out, "merge 中间")


def test_status_without_a_copy_says_how_to_start(kb):
    out = M.status(kb.settings)
    assert out.code == M.EXIT_ERROR and _said(out, "maint begin --as")


# ── CLI ──────────────────────────────────────────────────────────


def test_the_cli_runs_begin_and_status(wb_live, tmp_path, monkeypatch, capsys):
    from canon import cli

    wb_live.account("lisi", ["dev"], display_name="李四")
    env = {
        "CANON_KB_ROOT": str(wb_live.repo),
        "CANON_DB_PATH": str(wb_live.db),
        "CANON_MAINT_ROOT": str(tmp_path / "edit"),
    }
    monkeypatch.setattr(cli, "environ", lambda: env)
    assert cli.main(["maint", "begin", "--as", "lisi"]) == 0
    assert "已克隆维护副本" in capsys.readouterr().out
    assert cli.main(["maint", "status"]) == 0
    assert "维护者：lisi" in capsys.readouterr().out
    assert cli.main(["maint", "begin", "--as", "nobody"]) == 1
    assert "不存在或已停用" in capsys.readouterr().err


# ── check：维护语境的闸门 ───────────────────────────────────────

DB = "program/databases/crm-库表结构.md"
BOSS = viewer_for("boss", ["admin"], write_allowed=True)


def _head(root):
    return git(root, "rev-parse", "HEAD").strip()


def _write(root, rel, text):
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(text.encode("utf-8"))


def _land_on_site(kb, old, new):
    """站内落一笔（线上副本 → bare）：扮演维护期间团队照常写。"""
    landed = engine.land(
        kb.conn,
        kb.settings,
        engine.Changeset(
            subject="站内改一笔",
            changes=(
                engine.Change(
                    "edit", API, replacements=((old, new),), base_version=content_version((kb.repo / API).read_bytes())
                ),
            ),
        ),
        Attribution(change_type="direct", author="boss", edited_by="boss"),
        viewer=BOSS,
    )
    assert landed.ok and landed.pushed, landed.as_dict()
    return landed.commit


def test_check_reports_without_touching_anything(kb):
    _begin(kb)
    live = _head(kb.repo)
    # 工作树里的 mini_kb 在 Windows 上是 CRLF（autocrlf 检出）、在 Linux 上是 LF：两种都删掉这一行
    text = _text(kb.edit, API)
    _write(kb.edit, API, text.replace("controller: CustomerController\r\n", "").replace("controller: CustomerController\n", ""))
    (kb.edit / "attachments/new.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    _write(kb.edit, ".obsidian/workspace.json", "{}")
    before = git(kb.edit, "status", "--porcelain", "-uall")
    out = M.check(kb.conn, kb.settings)
    assert out.code == M.EXIT_ERROR
    assert _said(out, f"✗ {API}：[frontmatter_fields]")
    assert _said(out, "✗ .obsidian/workspace.json：[path_allowed]")
    assert not _said(out, "✗ attachments/new.png"), "非 .md 只查路径，图片照常入库"
    assert git(kb.edit, "status", "--porcelain", "-uall") == before and git(kb.edit, "diff", "--cached") == "", "真索引一概不动"
    assert _head(kb.repo) == live, "线上副本看不到维护副本里的任何东西"


@pytest.mark.parametrize(
    "scenario,ok",
    [("delete", False), ("rename", False), ("rename_and_fix_backlinks", True)],
)
def test_check_understands_deletes_and_renames(kb, scenario, ok):
    _begin(kb)
    if scenario == "delete":
        (kb.edit / DB).unlink()
    else:
        (kb.edit / DB).replace(kb.edit / "program/databases/crm-数据库表.md")
    if scenario == "rename_and_fix_backlinks":
        _write(kb.edit, FLOW, _text(kb.edit, FLOW).replace("[[crm-库表结构]]", "[[crm-数据库表]]"))
    out = M.check(kb.conn, kb.settings)
    assert (out.code == M.EXIT_OK) is ok, out.lines
    assert _said(out, "[inbound_links]") is not ok, "改名 + 同轮改完反链能过，漏一处就拦"


def test_a_renamed_and_rewritten_document_is_judged_at_its_new_place(kb):
    _begin(kb)
    moved = "program/databases/crm-Customer.md"
    (kb.edit / API).replace(kb.edit / moved)
    assert M.check(kb.conn, kb.settings).code == M.EXIT_OK, "只换位置：结构闸门按移动判，不查内容"
    _write(kb.edit, moved, _text(kb.edit, moved) + "\n挪过来顺手补一句\n")
    out = M.check(kb.conn, kb.settings)
    assert out.code == M.EXIT_ERROR and _said(out, f"✗ {moved}：[frontmatter_fields]"), "内容闸门按新位置（program/databases 的必填字段）"


def test_moving_a_page_and_fixing_its_path_links_in_the_same_round_passes(kb):
    """只换目录：写了路径的反链要一起改指新位置，漏了才拦（靠 `_still_links`）。"""
    _begin(kb)
    page, moved = "program/pages/crm-管理端界面地图.md", "program/pages/admin/crm-管理端界面地图.md"
    (kb.edit / moved).parent.mkdir(parents=True, exist_ok=True)
    (kb.edit / page).replace(kb.edit / moved)
    out = M.check(kb.conn, kb.settings)
    assert out.code == M.EXIT_ERROR and _said(out, "[inbound_links]"), "FLOW 里写了路径的那条还指着旧位置"
    _write(kb.edit, FLOW, _text(kb.edit, FLOW).replace("[[program/pages/crm-管理端界面地图]]", "[[program/pages/admin/crm-管理端界面地图]]"))
    assert M.check(kb.conn, kb.settings).code == M.EXIT_OK


GUIDE_FM = "---\nupdated: 2026-10-01\n---\n"


def _guide(kb):
    """一个目录，里面几篇用相对链接互指，再链一篇目录外的。"""
    pages = {
        "README.md": "[甲](a.md) [乙](b.md)\n",
        "a.md": GUIDE_FM + "\n[乙](b.md) [回目录](README.md) [表](../program/databases/crm-库表结构.md)\n",
        "b.md": GUIDE_FM + "\n[甲](a.md) [[a]]\n",
    }
    for name, text in pages.items():
        commit_file(kb.repo, f"guide/{name}", text, f"加 {name}")
    git(kb.repo, "push", "-q", "origin", "HEAD")
    sync(kb.conn, kb.settings)
    _begin(kb)


@pytest.mark.parametrize("edited", [False, True])
def test_renaming_a_whole_directory_keeps_the_links_inside_it(kb, edited):
    """目录整体改名，里面的相对链接跟着一起走，没有断；顺手改了内容也一样。"""
    _guide(kb)
    git(kb.edit, "mv", "guide", "handbook")
    if edited:
        for name in ("a.md", "b.md"):
            _write(kb.edit, f"handbook/{name}", _text(kb.edit, f"handbook/{name}") + "\n顺手补一句，内容不长\n")
    out = M.check(kb.conn, kb.settings)
    assert out.code == M.EXIT_OK, out.lines


def test_a_directory_rename_still_reports_links_from_outside(kb):
    _guide(kb)
    commit_file(kb.repo, "llm/x.md", GUIDE_FM + "\n[甲](../guide/a.md)\n", "目录外的反链", push=True)
    sync(kb.conn, kb.settings)
    assert M.begin(kb.conn, kb.settings, as_user="lisi").code == M.EXIT_OK
    git(kb.edit, "mv", "guide", "handbook")
    out = M.check(kb.conn, kb.settings)
    assert out.code == M.EXIT_ERROR and _said(out, "1 处断链：[[x]]:1"), out.lines
    _write(kb.edit, "llm/x.md", GUIDE_FM + "\n[甲](../handbook/a.md)\n")
    assert M.check(kb.conn, kb.settings).code == M.EXIT_OK


@pytest.mark.parametrize("edited", [False, True])
def test_moving_a_directory_deeper_reports_its_own_links_that_break(kb, edited):
    """目录搬深了一层：互指的还通，``../`` 指到目录外的断了——站内移动会重算，推送的要自己改好。"""
    _guide(kb)
    (kb.edit / "docs").mkdir()
    git(kb.edit, "mv", "guide", "docs/guide")
    if edited:
        _write(kb.edit, "docs/guide/a.md", _text(kb.edit, "docs/guide/a.md") + "\n顺手补一句，内容不长\n")
    out = M.check(kb.conn, kb.settings)
    assert out.code == M.EXIT_ERROR, out.lines
    assert _said(out, "✗ docs/guide/a.md：[links_resolve]") and _said(out, "docs/program/databases/crm-库表结构.md")
    assert len([line for line in out.lines if line.startswith("✗")]) == 1, out.lines


def test_a_link_already_broken_before_the_move_is_not_new(kb):
    _guide(kb)
    commit_file(kb.repo, "guide/c.md", GUIDE_FM + "\n[没有这篇](nope.md)\n", "本来就断", push=True)
    sync(kb.conn, kb.settings)
    assert M.begin(kb.conn, kb.settings, as_user="lisi").code == M.EXIT_OK
    (kb.edit / "guide/c.md").replace(kb.edit / "llm/c.md")
    assert M.check(kb.conn, kb.settings).code == M.EXIT_OK


def test_a_move_git_did_not_recognise_as_a_rename_keeps_the_name(kb):
    """搬家的同时大改内容，git 认成删一篇、新建一篇：名字还在，``[[a]]`` 照样有着落。"""
    _guide(kb)
    (kb.edit / "guide/a.md").unlink()
    _write(kb.edit, "llm/a.md", GUIDE_FM + "\n" + "".join(f"第 {i} 行全是新写的\n" for i in range(30)))
    _write(kb.edit, "guide/README.md", "[甲](../llm/a.md) [乙](b.md)\n")
    _write(kb.edit, "guide/b.md", GUIDE_FM + "\n[甲](../llm/a.md) [[a]]\n")
    commit_file(kb.repo, "llm/y.md", GUIDE_FM + "\n[[a]]\n", "没改的反链", push=True)
    sync(kb.conn, kb.settings)
    assert {s for s, _, _ in M._worktree_changes(kb.edit)} == {"A", "D", "M"}, "这一条要的就是没认成改名"
    out = M.check(kb.conn, kb.settings)
    assert out.code == M.EXIT_OK, out.lines


def test_each_changed_document_is_scanned_a_fixed_number_of_times(kb, monkeypatch):
    """N 篇一起搬，每篇只解析固定几遍：逐篇重扫全部改动的话是 N² 次。"""
    from canon.writeback import gates

    seen = []
    real = gates.extract_relative_links
    monkeypatch.setattr(gates, "extract_relative_links", lambda body, path: seen.append(path) or real(body, path))
    for i in range(12):
        commit_file(kb.repo, f"guide/p{i}.md", GUIDE_FM + f"\n第 {i} 篇 [下一篇](p{(i + 1) % 12}.md)\n" + "一行正文\n" * 10)
    git(kb.repo, "push", "-q", "origin", "HEAD")
    sync(kb.conn, kb.settings)
    _begin(kb)
    git(kb.edit, "mv", "guide", "handbook")
    for i in range(12):
        _write(kb.edit, f"handbook/p{i}.md", _text(kb.edit, f"handbook/p{i}.md") + "\n补一句\n")
    assert M.check(kb.conn, kb.settings).code == M.EXIT_OK
    assert len(seen) <= 12 * 3, len(seen)


def test_check_with_nothing_changed(kb):
    _begin(kb)
    out = M.check(kb.conn, kb.settings)
    assert out.code == M.EXIT_OK and _said(out, "没有改动")


# ── publish ──────────────────────────────────────────────────────


def test_publish_makes_one_commit_signed_by_the_maintainer(kb):
    _begin(kb)
    live = _head(kb.repo)
    count = int(git(kb.origin, "rev-list", "--count", "main"))
    _write(kb.edit, FLOW, _text(kb.edit, FLOW).replace("- 这一节是未核实断言。", "- 这一节已核实。"))
    (kb.edit / "attachments/flow.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    out = M.publish(kb.conn, kb.settings, "核实了流转说明，补一张图")
    assert out.code == M.EXIT_OK, out.lines
    assert _head(kb.edit) == git(kb.origin, "rev-parse", "main").strip()
    assert int(git(kb.origin, "rev-list", "--count", "main")) == count + 1, "整轮一个 commit"
    who = git(kb.edit, "log", "-1", "--format=%an <%ae>|%cn <%ce>").strip()
    assert who == "李四 <lisi@canon.local>|李四 <lisi@canon.local>", "作者与提交者都是维护者"
    body = git(kb.edit, "log", "-1", "--format=%B")
    assert body.startswith("kb: 核实了流转说明，补一张图") and "改动 2 个文件。" in body
    t = parse_trailers(body)
    assert t["Change-Type"] == ["maintenance"] and t["Edited-by"] == ["李四 <lisi@canon.local>"]
    assert "Gates-Overridden" not in t
    assert _head(kb.repo) == live, "测试里没有 post-receive：线上副本要等 sync 才动"
    sync(kb.conn, kb.settings)
    assert "- 这一节已核实。" in _text(kb.repo, FLOW)
    assert recent(kb.conn, action="maintenance_publish")


def test_a_finished_publish_is_not_a_failure_when_its_audit_row_cannot_be_written(kb, monkeypatch, caplog):
    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    _begin(kb)
    _write(kb.edit, FLOW, _text(kb.edit, FLOW) + "\n补一句。\n")
    monkeypatch.setattr(audit, "record", locked)
    out = M.publish(kb.conn, kb.settings, "补一句")
    assert out.code == M.EXIT_OK, out.lines
    assert _head(kb.edit) == git(kb.origin, "rev-parse", "main").strip()
    assert "maintenance_publish" in caplog.text


def test_a_gate_failure_commits_nothing_then_override_records_it(kb):
    _begin(kb)
    head = _head(kb.edit)
    _write(kb.edit, "program/apis/crm/crm-Bad.md", "# 没有 frontmatter\n")
    out = M.publish(kb.conn, kb.settings, "加一篇")
    assert out.code == M.EXIT_ERROR and _said(out, "什么都没提交") and _said(out, "[frontmatter_fields]")
    assert _head(kb.edit) == head and git(kb.edit, "diff", "--cached") == "", "暂存撤回"
    assert "?? program/apis/crm/crm-Bad.md" in git(kb.edit, "status", "--porcelain", "-uall"), "工作区原样"
    assert M.publish(kb.conn, kb.settings, "加一篇", override=True).code == M.EXIT_OK
    t = parse_trailers(git(kb.edit, "log", "-1", "--format=%B"))
    assert "frontmatter_fields" in t["Gates-Overridden"][0]
    rows = recent(kb.conn, action="gate_override")
    assert rows and "frontmatter_fields" in str(rows[0]["detail"])


def test_the_path_gate_cannot_be_overridden(kb):
    _begin(kb)
    head = _head(kb.edit)
    _write(kb.edit, "sensitive/secret.md", "---\nupdated: 2026-10-01\n---\n# x\n")
    out = M.publish(kb.conn, kb.settings, "不该进来", override=True)
    assert out.code == M.EXIT_ERROR and _said(out, "路径闸门不能覆盖")
    assert _head(kb.edit) == head


def test_publish_needs_a_message_for_new_changes(kb):
    _begin(kb)
    _write(kb.edit, FLOW, _text(kb.edit, FLOW) + "\n多一行\n")
    out = M.publish(kb.conn, kb.settings, "  ")
    assert out.code == M.EXIT_ERROR and _said(out, "-m")


def test_nothing_to_publish(kb):
    _begin(kb)
    out = M.publish(kb.conn, kb.settings, "")
    assert out.code == M.EXIT_OK and _said(out, "没有要发布的改动")


def test_publish_merges_what_landed_on_the_site_meanwhile(kb):
    _begin(kb)
    _write(kb.edit, FLOW, _text(kb.edit, FLOW) + "\n维护者补的\n")
    site = _land_on_site(kb, OLD, OLD + "（站内）")
    out = M.publish(kb.conn, kb.settings, "补一行")
    assert out.code == M.EXIT_OK and _said(out, "合并了这期间进来的提交"), out.lines
    assert len(git(kb.edit, "log", "-1", "--format=%P").split()) == 2, "merge，不 rebase"
    assert git(kb.origin, "rev-parse", "main").strip() == _head(kb.edit)
    assert subprocess.run(["git", "merge-base", "--is-ancestor", site, "main"], cwd=kb.origin).returncode == 0


def test_a_conflict_stops_in_the_middle_with_exit_3_and_publish_resumes(kb):
    _begin(kb)
    text = _text(kb.edit, API)
    _write(kb.edit, API, text.replace(OLD, OLD + "（维护者）"))
    site = _land_on_site(kb, OLD, OLD + "（站内）")
    out = M.publish(kb.conn, kb.settings, "改标题")
    assert out.code == M.EXIT_CONFLICT, out.lines
    assert _said(out, f"冲突：{API}") and _said(out, "commit --no-edit")
    assert git(kb.origin, "rev-parse", "main").strip() == site, "什么都没推"
    assert _head(kb.repo) == site, "线上副本只有站内那一笔，看不到维护者的半成品"
    assert M.publish(kb.conn, kb.settings, "").code == M.EXIT_CONFLICT, "没解决就再跑：还是 3"

    _write(kb.edit, API, text.replace(OLD, OLD + "（客户接口）"))
    git(kb.edit, "add", API)
    git(kb.edit, "commit", "--no-edit", "-q")
    again = M.publish(kb.conn, kb.settings, "")
    assert again.code == M.EXIT_OK and _said(again, "续跑"), again.lines
    assert git(kb.origin, "rev-parse", "main").strip() == _head(kb.edit)
    assert "（客户接口）" in git(kb.origin, "show", f"main:{API}")


def _racer(kb, clone_of, times):
    """替换推送：前 times 次推之前，先让别处往 bare 仓库推一笔（另一篇），扮演「推送时站内恰好又落了一笔」。"""
    other = clone_of("racer")
    real = M._git_push
    state = {"n": 0}

    def push(root):
        state["n"] += 1
        if state["n"] <= times:
            git(other, "pull", "-q", "--ff-only")
            commit_file(other, DB, _text(other, DB) + f"\n抢先 {state['n']}\n", f"抢先 {state['n']}", push=True)
        return real(root)

    return push


def test_a_lost_push_race_is_retried_once(kb, clone_of, monkeypatch):
    _begin(kb)
    monkeypatch.setattr(M, "_git_push", _racer(kb, clone_of, times=1))
    _write(kb.edit, FLOW, _text(kb.edit, FLOW) + "\n维护者补的\n")
    out = M.publish(kb.conn, kb.settings, "补一行")
    assert out.code == M.EXIT_OK and _said(out, "推送被抢先"), out.lines
    assert git(kb.origin, "rev-parse", "main").strip() == _head(kb.edit)
    assert "抢先 1" in git(kb.origin, "show", f"main:{DB}")


def test_losing_the_race_twice_gives_up_without_losing_the_commit(kb, clone_of, monkeypatch):
    _begin(kb)
    monkeypatch.setattr(M, "_git_push", _racer(kb, clone_of, times=2))
    _write(kb.edit, FLOW, _text(kb.edit, FLOW) + "\n维护者补的\n")
    out = M.publish(kb.conn, kb.settings, "补一行")
    assert out.code == M.EXIT_ERROR and _said(out, "再跑一次 canon maint publish")
    assert int(git(kb.edit, "rev-list", "--count", "@{u}..HEAD")) >= 1, "提交还在维护副本里"
    monkeypatch.undo()
    assert M.publish(kb.conn, kb.settings, "").code == M.EXIT_OK, "再跑一次就推上去"


def test_publishing_while_the_live_copy_has_unpushed_commits_loses_nothing(kb):
    """Review Focus：线上副本有推送失败留下的 Bot 提交（动 FLOW），维护者发布动 API；之后 worker 的重推把
    站内那条接到维护者的提交之上推出去，两边都不丢。"""
    commit_file(kb.repo, FLOW, _text(kb.repo, FLOW) + "\n站内落的一行\n", "推送失败留下的", as_bot=True)
    out = _begin(kb)
    assert _said(out, "线上副本有 1 个未推送的提交")
    _write(kb.edit, API, _text(kb.edit, API).replace(OLD, OLD + "（维护者）"))
    assert M.publish(kb.conn, kb.settings, "改标题").code == M.EXIT_OK
    maintainer = _head(kb.edit)

    pushed = Worker(kb.conn, kb.settings).push_once()
    assert pushed["pushed"] is True and pushed["unpushed"] == 0, pushed
    tip = git(kb.origin, "rev-parse", "main").strip()
    assert _head(kb.repo) == tip
    assert subprocess.run(["git", "merge-base", "--is-ancestor", maintainer, tip], cwd=kb.origin).returncode == 0
    assert "（维护者）" in git(kb.origin, "show", f"main:{API}")
    assert "站内落的一行" in git(kb.origin, "show", f"main:{FLOW}")


def test_the_cli_runs_check_and_publish(wb_live, tmp_path, monkeypatch, capsys):
    from canon import cli

    wb_live.account("lisi", ["dev"], display_name="李四")
    edit = tmp_path / "edit"
    env = {"CANON_KB_ROOT": str(wb_live.repo), "CANON_DB_PATH": str(wb_live.db), "CANON_MAINT_ROOT": str(edit)}
    monkeypatch.setattr(cli, "environ", lambda: env)
    assert cli.main(["maint", "begin", "--as", "lisi"]) == 0
    git(edit, "config", "commit.gpgsign", "false")
    _write(edit, FLOW, _text(edit, FLOW) + "\n命令行补的\n")
    assert cli.main(["maint", "check"]) == 0
    assert cli.main(["maint", "publish", "-m", "命令行发布"]) == 0
    assert "已推送" in capsys.readouterr().out
    assert git(wb_live.origin, "rev-parse", "main").strip() == _head(edit)
