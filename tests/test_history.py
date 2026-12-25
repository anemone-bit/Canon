"""文档修改历史：--follow 跨改名、署名行解析、本地提交无署名行、merge 只在解决冲突时出现、
正文按读者可见性隐藏、单篇 diff。真 git + bare 远端。"""

from __future__ import annotations

import dataclasses
import datetime
import subprocess

import pytest

from conftest import commit_file, git
from canon.core.version import content_version
from canon.identity.access import viewer_from_db
from canon.identity.users import create_user
from canon.writeback import engine
from canon.writeback import history as H
from canon.writeback.attribution import Attribution
from canon.writeback.sync import sync

API = "program/apis/crm/crm-Customer.md"
FLOW = "business_documentation/platform/crm/crm-业务与数据流转.md"
OLD = "# crm · CustomerController"
NEW = "# crm · CustomerController（客户接口）"
NOTE = "- 这一节是未核实断言。"
KEYS = {
    "sha", "date", "subject", "channel", "author", "reported_by", "proposed_by", "reviewed_by",
    "edited_by", "agent", "contribution", "proposal", "draft_edited", "body", "body_hidden",
}


@pytest.fixture
def kb(wb):
    for name, roles, display in (
        ("zhangsan", ["qa"], "张三"),
        ("lisi", ["dev"], "李四"),
        ("wangwu", ["dev"], "王五"),
        ("petra", ["product"], "佩特拉"),
        ("boss", ["admin"], "老板"),
    ):
        create_user(wb.conn, name, "pw-123456", roles=roles, display_name=display)
    return wb


def V(kb, name):
    return viewer_from_db(kb.conn, name, write_allowed=True)


def _text(root, rel):
    return (root / rel).read_bytes().decode("utf-8")


def _land(kb, changes, attribution, *, subject="补上中文名", body="说明一段"):
    landed = engine.land(
        kb.conn,
        kb.settings,
        engine.Changeset(subject=subject, body=body, changes=tuple(changes)),
        attribution,
        viewer=V(kb, "boss"),
    )
    assert landed.ok, landed.as_dict()
    return landed.commit


def _edit(kb, rel, old, new):
    return engine.Change(
        "edit", rel, replacements=((old, new),), base_version=content_version((kb.repo / rel).read_bytes())
    )


def _history(kb, who, basename, settings=None):
    return H.doc_history(kb.conn, settings or kb.settings, V(kb, who), basename)


# ── 署名行 ───────────────────────────────────────────────────────


def test_signature_lines_become_a_channel_and_people(kb):
    sha = _land(
        kb,
        [_edit(kb, API, OLD, NEW)],
        Attribution(
            change_type="contribution", author="lisi", edited_by="lisi", reported_by="zhangsan",
            reviewed_by="wangwu", agent="canon-triage (fake-model)", contribution_id=42, draft_edited=True,
        ),
    )
    out = _history(kb, "lisi", "crm-Customer")
    assert out["basename"] == "crm-Customer" and out["path"] == API
    c = out["commits"][0]
    assert set(c) == KEYS
    assert c["sha"] == sha and c["subject"] == "kb: 补上中文名"
    assert (c["channel"], c["author"]) == ("contribution", "李四")
    assert (c["reported_by"], c["proposed_by"], c["reviewed_by"], c["edited_by"]) == ("张三", None, "王五", "李四")
    assert (c["agent"], c["contribution"], c["proposal"], c["draft_edited"]) == ("canon-triage (fake-model)", 42, None, True)
    assert c["body"].startswith("说明一段") and "Change-Type" not in c["body"], "署名行另给，不留在正文里"
    assert c["body_hidden"] is False
    assert datetime.datetime.fromisoformat(c["date"]).tzinfo is not None


def test_parse_trailer_block():
    block = "Change-Type: proposal\nProposal: 7\nProposed-by: 王五 <wangwu@canon.local>\nnot a trailer\n"
    assert H.parse_trailer_block(block) == {
        "change-type": ["proposal"], "proposal": ["7"], "proposed-by": ["王五 <wangwu@canon.local>"],
    }


def test_a_commit_without_signature_lines_is_external(kb):
    commit_file(kb.repo, API, _text(kb.repo, API) + "\n本机补的一行\n", "本机直接改的", push=True)
    sync(kb.conn, kb.settings)
    first, *_, init = _history(kb, "lisi", "crm-Customer")["commits"]
    assert (first["subject"], first["channel"], first["author"]) == ("本机直接改的", "external", "t")
    assert (first["reported_by"], first["edited_by"], first["contribution"], first["draft_edited"]) == (None, None, None, False)
    assert first["body"] == ""
    assert (init["subject"], init["channel"]) == ("init", "external")


# ── 跨改名 ───────────────────────────────────────────────────────


def test_history_follows_the_document_across_a_rename(kb):
    commit_file(kb.repo, API, _text(kb.repo, API) + "\n补一行\n", "改一笔", push=True)
    renamed = "program/apis/crm/crm-CustomerApi.md"
    git(kb.repo, "mv", API, renamed)
    git(kb.repo, "commit", "-qm", "改名")
    commit_file(kb.repo, renamed, _text(kb.repo, renamed) + "\n再补一行\n", "改名后再改", push=True)
    sync(kb.conn, kb.settings)
    out = _history(kb, "lisi", "crm-CustomerApi")
    assert out["path"] == renamed
    assert [c["subject"] for c in out["commits"]] == ["改名后再改", "改名", "改一笔", "init"], "新的在前"
    assert _history(kb, "lisi", "crm-Customer") is None, "旧名字已经没有这篇了"


# ── merge ────────────────────────────────────────────────────────


def test_a_merge_shows_up_only_when_it_resolved_this_document(kb, clone_of):
    a, b = clone_of("a"), clone_of("b")
    text = _text(a, API)
    commit_file(b, API, text.replace(OLD, OLD + "（乙）"), "乙改", push=True)
    commit_file(a, API, text.replace(OLD, OLD + "（甲）"), "甲改")
    git(a, "fetch", "-q", "origin")
    clash = subprocess.run(["git", "merge", "-q", "origin/main"], cwd=a, capture_output=True, text=True)
    assert clash.returncode != 0, "两边改了同一行，得有冲突"
    (a / API).write_bytes(text.replace(OLD, OLD + "（甲乙）").encode("utf-8"))
    git(a, "add", API)
    git(a, "commit", "-qm", "合并：解决冲突")
    # 第二次 merge：这篇只在一边动过，合并结果与那一边一样（TREESAME）→ 不出现
    commit_file(b, FLOW, _text(b, FLOW) + "\n别的文件\n", "乙改别的", push=True)
    commit_file(a, API, _text(a, API) + "\n甲再改\n", "甲再改")
    git(a, "fetch", "-q", "origin")
    git(a, "merge", "-q", "--no-ff", "-m", "合并：别的文件", "origin/main")

    commits = _history(kb, "lisi", "crm-Customer", dataclasses.replace(kb.settings, kb_root=a))["commits"]
    subjects = [c["subject"] for c in commits]
    assert [c["subject"] for c in commits if c["channel"] == "merge"] == ["合并：解决冲突"]
    assert "合并：别的文件" not in subjects and "乙改别的" not in subjects
    assert set(subjects) == {"甲再改", "合并：解决冲突", "甲改", "乙改", "init"}
    assert subjects.index("甲再改") < subjects.index("合并：解决冲突") < min(subjects.index("甲改"), subjects.index("乙改"))
    assert subjects[-1] == "init"


# ── 硬墙 ─────────────────────────────────────────────────────────


def _two_files(kb):
    return _land(
        kb,
        [_edit(kb, FLOW, NOTE, "- 这一节已核实。"), _edit(kb, API, OLD, NEW)],
        Attribution(change_type="direct", author="boss", edited_by="boss"),
        subject="两篇一起改",
        body="顺手把 crm-Customer 的标题也补上了",
    )


def test_the_body_is_hidden_when_the_commit_also_touched_what_you_cannot_see(kb):
    sha = _two_files(kb)
    petra = _history(kb, "petra", "crm-业务与数据流转")["commits"][0]
    assert petra["sha"] == sha and petra["subject"] == "kb: 两篇一起改", "主题与署名行照给"
    assert (petra["body"], petra["body_hidden"]) == (None, True)
    assert (petra["channel"], petra["edited_by"]) == ("direct", "老板")
    lisi = _history(kb, "lisi", "crm-业务与数据流转")["commits"][0]
    assert lisi["body"].startswith("顺手把") and lisi["body_hidden"] is False
    assert _history(kb, "petra", "crm-Customer") is None, "看不见的文档：当不存在"


def test_the_diff_is_only_this_document(kb):
    sha = _two_files(kb)
    d = H.doc_commit_diff(kb.conn, kb.settings, V(kb, "lisi"), "crm-业务与数据流转", sha[:10])
    assert (d["basename"], d["sha"], d["path"]) == ("crm-业务与数据流转", sha, FLOW)
    assert "+- 这一节已核实。" in d["diff"] and API not in d["diff"]
    only_api = _land(kb, [_edit(kb, API, NEW, OLD)], Attribution(change_type="direct", author="boss", edited_by="boss"))
    assert H.doc_commit_diff(kb.conn, kb.settings, V(kb, "lisi"), "crm-业务与数据流转", only_api) is None, "不在这篇的历史里"
    assert H.doc_commit_diff(kb.conn, kb.settings, V(kb, "lisi"), "crm-业务与数据流转", "0" * 40) is None
    assert H.doc_commit_diff(kb.conn, kb.settings, V(kb, "lisi"), "crm-业务与数据流转", "HEAD~1") is None


def test_a_rename_out_of_a_hidden_directory_only_shows_the_new_side(kb):
    moved = "program/pages/crm-Customer.md"
    git(kb.repo, "mv", API, moved)
    git(kb.repo, "commit", "-qm", "挪到页面下")
    git(kb.repo, "push", "-q", "origin", "HEAD")
    sync(kb.conn, kb.settings)
    commits = _history(kb, "petra", "crm-Customer")["commits"]
    assert [c["subject"] for c in commits] == ["挪到页面下", "init"]
    assert all(c["body_hidden"] for c in commits), "两次提交都动过 petra 看不见的 program/apis"
    d = H.doc_commit_diff(kb.conn, kb.settings, V(kb, "petra"), "crm-Customer", commits[0]["sha"])
    assert d["path"] == moved and "program/apis" not in d["diff"] and "new file" in d["diff"]
    init = H.doc_commit_diff(kb.conn, kb.settings, V(kb, "petra"), "crm-Customer", commits[1]["sha"])
    assert init["diff"] == "", "那时它在 petra 看不见的目录里：不给内容"
    full = H.doc_commit_diff(kb.conn, kb.settings, V(kb, "lisi"), "crm-Customer", commits[0]["sha"])
    assert "rename from program/apis/crm/crm-Customer.md" in full["diff"]


def test_a_long_history_does_not_start_one_git_per_commit(kb, monkeypatch):
    """起一次 git 就是几十毫秒：改过几百次的文档，逐个提交问一遍要等半分钟。"""
    calls = []
    real = H._git
    monkeypatch.setattr(H, "_git", lambda *a, **kw: calls.append(a) or real(*a, **kw))

    def cost():
        calls.clear()
        commits = _history(kb, "lisi", "crm-Customer")["commits"]
        return len(commits), len(calls)

    assert cost()[0] == 1
    few = cost()[1]
    for i in range(4):
        commit_file(kb.repo, API, _text(kb.repo, API) + f"\n第 {i} 行\n", f"第 {i} 次改", push=True)
    git(kb.repo, "checkout", "-qb", "side", "HEAD~1")
    commit_file(kb.repo, API, _text(kb.repo, API) + "\n旁支\n", "旁支改")
    git(kb.repo, "checkout", "-q", "main")
    git(kb.repo, "merge", "-q", "-X", "ours", "-m", "合并", "side")
    sync(kb.conn, kb.settings)
    assert cost() == (6, few), "没有合并出来的 merge 不算"


def test_a_merge_that_brought_in_what_you_cannot_see_hides_its_body(kb, clone_of):
    """合并提交按带进主线的那些文件判，一次问一批也一样。"""
    a, b = clone_of("a"), clone_of("b")
    commit_file(b, API, _text(b, API) + "\n乙\n", "乙改接口")
    commit_file(b, FLOW, _text(b, FLOW).replace(NOTE, NOTE + "（乙）"), "乙改流转", push=True)
    commit_file(a, FLOW, _text(a, FLOW).replace(NOTE, NOTE + "（甲）"), "甲改流转")
    git(a, "fetch", "-q", "origin")
    subprocess.run(["git", "merge", "-q", "origin/main"], cwd=a, capture_output=True)
    (a / FLOW).write_bytes(_text(b, FLOW).replace("（乙）", "（甲乙）").encode("utf-8"))
    git(a, "add", FLOW)
    git(a, "commit", "-qm", "合并：解决冲突\n\n接口那篇也带进来了")
    settings = dataclasses.replace(kb.settings, kb_root=a)
    hidden = {c["subject"]: c["body_hidden"] for c in _history(kb, "petra", "crm-业务与数据流转", settings)["commits"]}
    assert hidden == {"合并：解决冲突": True, "乙改流转": False, "甲改流转": False, "init": True}
    merge = _history(kb, "petra", "crm-业务与数据流转", settings)["commits"][0]
    d = H.doc_commit_diff(kb.conn, settings, V(kb, "petra"), "crm-业务与数据流转", merge["sha"])
    assert d["path"] == FLOW and "（甲乙）" in d["diff"] and API not in d["diff"]


def test_not_a_git_repository_means_no_commits(kb, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "program/apis/crm").mkdir(parents=True)
    (plain / API).write_bytes((kb.repo / API).read_bytes())
    out = _history(kb, "lisi", "crm-Customer", dataclasses.replace(kb.settings, kb_root=plain))
    assert out == {"basename": "crm-Customer", "path": API, "commits": []}


# ── HTTP ─────────────────────────────────────────────────────────


def test_the_history_endpoints_ignore_the_writeback_switch(wb_live):
    wb_live.account("lisi", ["dev"], display_name="李四")
    wb_live.account("petra", ["product"], display_name="佩特拉")
    off = wb_live(writeback_enabled=False)
    assert off.get("/api/doc/crm-Customer/history").status_code == 401, "要登录"
    assert off.post("/api/session", json={"username": "lisi", "password": "pw-123456"}).status_code == 200
    body = off.get("/api/doc/crm-Customer/history").json()
    assert body["path"] == API and [c["subject"] for c in body["commits"]] == ["init"]
    sha = body["commits"][0]["sha"]
    diff = off.get(f"/api/doc/crm-Customer/history/{sha}").json()
    assert set(diff) == {"basename", "sha", "path", "diff"} and diff["path"] == API
    assert off.get("/api/doc/crm-Customer/history/0000000").status_code == 404
    assert off.get("/api/doc/crm-Customer").json()["basename"] == "crm-Customer", "阅读路由不受影响"
    petra = wb_live()
    assert petra.post("/api/session", json={"username": "petra", "password": "pw-123456"}).status_code == 200
    assert petra.get("/api/doc/crm-Customer/history").status_code == 404
