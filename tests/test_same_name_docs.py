"""各目录都有一篇 README 时，写入这一侧认的是哪一篇：反链闸门、落库结果、提案对账、改写反链、维护推送。

索引给重名文档里最浅的那篇用文件名，其余用去掉扩展名的完整路径。真 git + bare 远端。
"""

from __future__ import annotations

import dataclasses

import pytest

from conftest import commit_file, git
from canon.core.version import content_version
from canon.identity.access import viewer_for
from canon.identity.users import create_user
from canon.writeback import direct, engine
from canon.writeback import linkrewrite as L
from canon.writeback import maint as M
from canon.writeback import proposals as P
from canon.writeback.attribution import Attribution
from canon.writeback.publish import PushFailed, find_landed_commit, publish, retry_push
from canon.writeback.sync import sync

BOSS = viewer_for("boss", ["admin"], write_allowed=True)
ADMIN_ATTR = Attribution(change_type="admin", author="boss", edited_by="boss")
#: 没人链接的一篇 / 有人链接的一篇；根目录那篇 README 被 A、B 两篇链接
LONELY, LINKED = "requirements/README.md", "program/pages/README.md"
A, B = "llm/a.md", "llm/b.md"
FM = "---\nupdated: 2026-10-01\n---\n"


@pytest.fixture
def kb(wb):
    create_user(wb.conn, "boss", "pw-123456", roles=["admin"], display_name="老板")
    commit_file(wb.repo, LONELY, "# 需求\n")
    commit_file(wb.repo, LINKED, "# 页面\n")
    commit_file(wb.repo, A, FM + "\n见 [[README]]\n")
    commit_file(wb.repo, B, FM + "\n见 [[README]]，页面看 [[program/pages/README]] 与 [这篇](../program/pages/README.md)\n", push=True)
    sync(wb.conn, wb.settings)
    return wb


def _name(kb, path):
    return kb.conn.execute("SELECT basename FROM doc WHERE path = ?", (path,)).fetchone()["basename"]


def _broken(kb):
    rows = kb.conn.execute(
        "SELECT l.target_raw FROM link l JOIN doc d ON d.id = l.src_doc WHERE d.path IN (?, ?) "
        "AND l.target_resolved IS NULL AND l.target_asset IS NULL", (A, B)
    )
    return [r["target_raw"] for r in rows]


def _land(kb, *changes):
    cs = engine.Changeset(subject="改一笔", changes=tuple(changes))
    return engine.land(kb.conn, kb.settings, cs, ADMIN_ATTR, viewer=BOSS)


def _delete(kb, path):
    return engine.Change("delete", path, base_version=content_version((kb.repo / path).read_bytes()))


def test_the_fixture_has_a_short_name_and_long_names(kb):
    assert _name(kb, "README.md") == "README"
    assert (_name(kb, LONELY), _name(kb, LINKED)) == ("requirements/README", "program/pages/README")


# ── 反链闸门 ─────────────────────────────────────────────────────


def test_deleting_a_readme_nobody_links_to_ignores_the_links_to_the_root_one(kb):
    landed = _land(kb, _delete(kb, LONELY))
    assert landed.ok, landed.as_dict()
    assert not (kb.repo / LONELY).exists()


def test_deleting_a_linked_readme_is_stopped_even_if_the_root_one_is_not_linked(kb):
    commit_file(kb.repo, A, FM + "\n不链接了\n")
    commit_file(kb.repo, B, FM + "\n页面看 [[program/pages/README]]\n", push=True)
    sync(kb.conn, kb.settings)
    landed = _land(kb, _delete(kb, LINKED))
    assert landed.code == "rejected", landed.as_dict()
    said = next(g["message"] for r in landed.gate_report for g in r["results"] if g["gate"] == "inbound_links")
    assert "[[b]]" in said and "1 处断链" in said


@pytest.mark.parametrize("fixed", [True, False])
def test_links_written_as_paths_are_counted_in_the_edited_text_too(kb, fixed):
    """同一个变更集里改了反链：改干净才放行，还留着 ``[[目录/README]]`` 就照拦。"""
    text = FM + ("\n见 [[README]]\n" if fixed else "\n见 [[README]]，页面看 [[program/pages/README]]\n")
    edit = engine.Change("edit", B, content=text, base_version=content_version((kb.repo / B).read_bytes()))
    landed = _land(kb, _delete(kb, LINKED), edit)
    assert landed.ok is fixed, landed.as_dict()


def test_a_push_deleting_a_readme_is_judged_by_its_own_backlinks(kb, tmp_path):
    settings = dataclasses.replace(kb.settings, maint_root=tmp_path / "edit")
    assert M.begin(kb.conn, settings, as_user="boss").code == M.EXIT_OK
    (tmp_path / "edit" / LONELY).unlink()
    out = M.check(kb.conn, settings)
    assert out.code == M.EXIT_OK, out.lines
    (tmp_path / "edit" / LINKED).unlink()
    out = M.check(kb.conn, settings)
    assert out.code == M.EXIT_ERROR and "2 处断链" in "\n".join(out.lines), out.lines


def test_publish_prints_the_address_of_that_readme(kb, tmp_path):
    settings = dataclasses.replace(kb.settings, maint_root=tmp_path / "edit", public_url="https://kb.example.com")
    assert M.begin(kb.conn, settings, as_user="boss").code == M.EXIT_OK
    git(tmp_path / "edit", "config", "commit.gpgsign", "false")
    (tmp_path / "edit" / LINKED).write_text("# 页面说明\n", encoding="utf-8")
    (tmp_path / "edit" / LONELY).unlink()
    out = M.publish(kb.conn, settings, "整理说明页")
    assert out.code == M.EXIT_OK, out.lines
    assert f"  {LINKED}  https://kb.example.com/doc/program/pages/README" in out.lines
    assert f"  {LONELY}" in out.lines, "删掉的没有页面可开"


# ── 落库结果 ─────────────────────────────────────────────────────


def test_saving_a_readme_returns_the_address_of_that_readme(kb):
    raw = (kb.repo / LINKED).read_bytes()
    out = direct.write(
        kb.conn, kb.settings, BOSS, message="改一笔", site="https://kb.example.com",
        changes=[{"op": "edit", "basename": "program/pages/README", "base_version": content_version(raw), "content": "# 页面说明\n"}],
    )
    (f,) = out["files"]
    assert (f["path"], f["basename"]) == (LINKED, "program/pages/README")
    assert f["url"] == "https://kb.example.com/doc/program/pages/README"


def test_a_new_readme_gets_its_name_from_the_new_index(kb):
    landed = _land(kb, engine.Change("create", "llm/README.md", content="# 机器维护层\n"))
    assert landed.files[0].basename == "llm/README"


def test_a_version_conflict_names_the_right_document(kb):
    landed = _land(kb, engine.Change("edit", LINKED, content="# 新\n", base_version="0" * 16))
    assert landed.conflicts[0]["basename"] == "program/pages/README"


# ── 提案 ─────────────────────────────────────────────────────────


def _approved(kb, **kw):
    p = P.submit(kb.conn, BOSS, rationale="不要了", **kw)
    return P.approve(kb.conn, BOSS, p.id, "好")


def test_a_delete_proposal_lands_and_is_found_again(kb):
    p = _approved(kb, kind="delete", target_basename="requirements/README")
    sha = publish(kb.conn, kb.settings, p, BOSS)
    assert P.get(kb.conn, p.id).status == "merged"
    assert find_landed_commit(kb.conn, kb.settings, P.get(kb.conn, p.id)) == sha


def test_a_delete_whose_push_failed_is_merged_by_the_retry(kb, tmp_path):
    """首次推送失败后补推成功：按署名找回的提交要认得出是这条提案的，不能再落一次、报成冲突。"""
    p = _approved(kb, kind="delete", target_basename="requirements/README")
    away = tmp_path / "away.git"
    kb.origin.rename(away)
    with pytest.raises(PushFailed):
        publish(kb.conn, kb.settings, p, BOSS)
    away.rename(kb.origin)
    retry_push(kb.conn, kb.settings, P.get(kb.conn, p.id), BOSS)
    assert P.get(kb.conn, p.id).status == "merged"


def test_a_commit_that_only_touched_another_readme_is_not_this_proposals(kb):
    """署名对上了还要核对动的是不是这一篇：重名的另一篇不算。"""
    p = _approved(kb, kind="delete", target_basename="requirements/README")
    git(kb.repo, "rm", "-q", LINKED)
    git(kb.repo, "commit", "-qm", f"删另一篇\n\nProposal: {p.id}")
    assert find_landed_commit(kb.conn, kb.settings, p) is None


def test_moving_a_readme_without_a_new_name_keeps_its_file_name(kb):
    P.check_initiator(kb.conn, BOSS, kind="move", target_basename="requirements/README", target_zone="llm")
    p = _approved(kb, kind="move", target_basename="requirements/README", target_zone="llm")
    assert p.target_path == "llm/README.md"
    publish(kb.conn, kb.settings, p, BOSS)
    assert (kb.repo / "llm/README.md").is_file() and not (kb.repo / LONELY).exists()


# ── 一起改写反链 ─────────────────────────────────────────────────


def test_moving_a_readme_rewrites_only_the_links_to_that_one(kb):
    p = _approved(
        kb, kind="move", target_basename="program/pages/README", target_zone="llm", target_dir="pages", rewrite_links=True
    )
    publish(kb.conn, kb.settings, p, BOSS)
    text = (kb.repo / B).read_text(encoding="utf-8")
    assert "见 [[README]]，页面看 [[llm/pages/README]] 与 [这篇](pages/README.md)" in text
    assert _broken(kb) == []


def test_renaming_the_root_readme_leaves_links_to_the_others_alone(kb):
    p = _approved(kb, kind="move", target_basename="README", target_zone=".", target_filename="总览.md", rewrite_links=True)
    publish(kb.conn, kb.settings, p, BOSS)
    text = (kb.repo / B).read_text(encoding="utf-8")
    assert "见 [[总览]]，页面看 [[program/pages/README]] 与 [这篇](../program/pages/README.md)" in text
    assert _broken(kb) == []


def test_moving_the_root_readme_down_takes_its_links_along(kb):
    """文件名没变，但根目录一空，``[[README]]`` 就落到别的目录那篇上去了：不改写就拦下，改写就写成路径。"""
    base = content_version((kb.repo / "README.md").read_bytes())
    landed = _land(kb, engine.Change("move", "README.md", new_path="llm/pages/README.md", base_version=base))
    assert landed.code == "rejected" and "2 处" in str(landed.as_dict()), landed.as_dict()
    p = _approved(
        kb, kind="move", target_basename="README", target_zone="llm", target_dir="pages", rewrite_links=True
    )
    publish(kb.conn, kb.settings, p, BOSS)
    text = (kb.repo / B).read_text(encoding="utf-8")
    assert "见 [[llm/pages/README]]，页面看 [[program/pages/README]] 与 [这篇](../program/pages/README.md)" in text
    assert _broken(kb) == []


def test_a_move_that_keeps_the_short_name_leaves_bare_links_alone(kb):
    """搬完还是最浅的那篇：``[[README]]`` 照样指着它，不用改。"""
    p = _approved(kb, kind="move", target_basename="README", target_zone="llm")
    publish(kb.conn, kb.settings, p, BOSS)
    assert _name(kb, "llm/README.md") == "README"
    assert "见 [[README]]" in (kb.repo / A).read_text(encoding="utf-8")


@pytest.mark.parametrize("ahead", [True, False])
def test_who_keeps_the_short_name_is_judged_after_the_whole_changeset(kb, ahead):
    """整个目录树一起往下搬：比它浅的那篇也搬走了，短名字还是它的；搬完反而排到它前面的，就让出去了。"""
    def move(path, new_path):
        return engine.Change("move", path, new_path=new_path, base_version=content_version((kb.repo / path).read_bytes()))

    landed = _land(kb, move("README.md", "rz/README.md"), move(LONELY, "ra/README.md" if ahead else "rz/requirements/README.md"))
    assert landed.ok is not ahead, landed.as_dict()
    if landed.ok:
        assert _name(kb, "rz/README.md") == "README" and _broken(kb) == []


def test_renaming_to_a_readme_links_to_it_by_path():
    """新名字是 README：裸名会落到最浅的那篇上，要写成路径。"""
    new, n = L.rewrite_wikilinks("见 [[概述]]\n", "概述", new_path="guide/README.md", old_path="guide/概述.md")
    assert (new, n) == ("见 [[guide/README]]\n", 1)
