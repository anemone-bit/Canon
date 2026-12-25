"""落库引擎：真 git + 临时 bare 远端。"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import pytest

from conftest import commit_file, git, parse_trailers
from canon.core.audit import recent
from canon.core.db import get_meta
from canon.core.version import content_version
from canon.identity.access import viewer_for
from canon.identity.users import create_user
from canon.indexing.gitsync import GitError, head_sha
from canon.writeback import engine, readiness
from canon.writeback.attribution import Attribution
from canon.writeback.engine import Change, Changeset, apply_replacements, count_occurrences, land
from canon.writeback.lock import BUSY, kb_write_lock

WRITES = {"dev": (("program", True), ("business_documentation", True), ("llm", True))}
LISI = viewer_for("lisi", ["dev"], write_allowed=True, write_rules=WRITES)
ADMIN_RW = viewer_for("boss", ["admin"], write_allowed=True)
API = "program/apis/crm/crm-Customer.md"
API_FM = "---\nservice: crm\ncontroller: X\nevidence: 源码核实\nupdated: 2026-10-01\n---\n"
DIRECT = Attribution(
    change_type="direct",
    author="lisi",
    edited_by="lisi",
    agent="claude-code/2.0 (token: lisi-laptop)",
    token_name="lisi-laptop",
)
ADMIN_ATTR = Attribution(change_type="admin", author="boss", edited_by="boss")


@pytest.fixture
def kb(wb):
    create_user(wb.conn, "lisi", "pw-123456", roles=["dev"], display_name="李四")
    create_user(wb.conn, "boss", "pw-123456", roles=["admin"], display_name="老板")
    return wb


def _raw(kb, rel):
    return (kb.repo / rel).read_bytes()


def _ver(kb, rel):
    return content_version(_raw(kb, rel))


def _land(kb, *changes, viewer=LISI, attribution=DIRECT, **kw):
    cs = Changeset(subject="改一笔", body="说明", changes=tuple(changes))
    return land(kb.conn, kb.settings, cs, attribution, viewer=viewer, **kw)


def _origin(kb):
    return git(kb.origin, "rev-parse", "main").strip()


def _edit_api(kb, old="# crm · CustomerController", new="# crm · 客户接口"):
    return Change("edit", API, replacements=((old, new),), base_version=_ver(kb, API))


# ── 纯函数 ────────────────────────────────────────────────────────


def test_occurrences_count_overlaps():
    assert count_occurrences("aaa", "aa") == 2
    assert count_occurrences("abc", "x") == 0


def test_replacements_apply_in_order_against_the_text_so_far():
    text, problem = apply_replacements("甲乙丙", (("甲", "丁"), ("丁乙", "戊")), crlf=False)
    assert (text, problem) == ("戊丙", None)


@pytest.mark.parametrize(
    "pairs,word",
    [((("", "x"),), "空"), ((("不存在", "x"),), "0 次"), ((("a", "b"),), "2 次")],
)
def test_bad_replacements_say_which_one_and_how_many(pairs, word):
    text, problem = apply_replacements("a-a", pairs, crlf=False)
    assert text is None and "第 1 条" in problem and word in problem


def test_replacements_follow_the_files_newlines():
    text, problem = apply_replacements("第一行\r\n第二行\r\n", (("第一行\n第二行", "改了\n一行"),), crlf=True)
    assert problem is None and text == "改了\r\n一行\r\n"


def test_resolved_rel_rejects_paths_that_escape_the_kb(tmp_path):
    assert engine._resolved_rel(tmp_path, "../outside.md") is None


# ── 成功落库 ─────────────────────────────────────────────────────


def test_an_edit_lands_as_one_signed_and_pushed_commit(kb):
    old = _raw(kb, API).decode("utf-8")
    landed = _land(
        kb, Change("edit", API, content=old.replace("## service CrmSrv", "## service CrmSrv2"), base_version=_ver(kb, API))
    )
    assert landed.ok and landed.code == "landed" and landed.pushed
    assert landed.commit == head_sha(kb.repo) == _origin(kb)
    (f,) = landed.files
    assert (f.path, f.basename, f.op, f.version) == (API, "crm-Customer", "edit", _ver(kb, API))
    assert git(kb.repo, "log", "-1", "--format=%an <%ae>|%cn <%ce>").strip() == (
        "李四 <lisi@canon.local>|Canon Bot <canon-bot@localhost>"
    )
    assert git(kb.repo, "log", "-1", "--format=%s").strip() == "kb: 改一笔"
    trailers = parse_trailers(git(kb.repo, "log", "-1", "--format=%B"))
    assert trailers["Change-Type"] == ["direct"]
    assert trailers["Edited-by"] == ["李四 <lisi@canon.local>"]
    assert trailers["Agent"] == ["claude-code/2.0 (token: lisi-laptop)"]


def test_the_index_follows_the_landing(kb):
    landed = _land(kb, _edit_api(kb))
    row = kb.conn.execute("SELECT content_sha, title FROM doc WHERE path = ?", (API,)).fetchone()
    assert row["content_sha"] == landed.files[0].version, "落库后马上就能拿返回的 version 接着改"
    assert get_meta(kb.conn, "commit_sha") == landed.commit


def test_landing_is_audited_without_the_content(kb):
    _land(kb, _edit_api(kb))
    (row,) = recent(kb.conn, action="kb_write")
    assert row["actor"] == "lisi"
    assert "lisi-laptop" in row["detail"] and API in row["detail"]
    assert "客户接口" not in row["detail"], "内容正文不进审计"


def test_a_warning_lands_and_comes_back(kb):
    landed = _land(kb, _edit_api(kb))
    assert any(w["gate"] == "paired_changes" for w in landed.warnings), "warn 不拦，但要带回去"


def test_replacements_only_touch_what_they_name(kb):
    before = _raw(kb, API)
    _land(kb, _edit_api(kb))
    after = _raw(kb, API)
    assert after == before.replace("# crm · CustomerController".encode(), "# crm · 客户接口".encode())


def test_documents_created_together_may_link_to_each_other(kb):
    a = Change("create", "program/apis/newsvc/newsvc-A.md", content=API_FM + "\n见 [[newsvc-B]]\n")
    b = Change("create", "program/apis/newsvc/newsvc-B.md", content=API_FM + "\n见 [[newsvc-A]]\n")
    landed = _land(kb, a, b)
    assert landed.ok, landed.as_dict()
    assert (kb.repo / "program/apis/newsvc/newsvc-A.md").is_file(), "新目录随文件出现"
    assert {f.op for f in landed.files} == {"create"}
    assert git(kb.repo, "show", "--name-only", "--format=", "HEAD").split() == [
        "program/apis/newsvc/newsvc-A.md",
        "program/apis/newsvc/newsvc-B.md",
    ], "一个变更集 = 一个 commit"


def test_a_crlf_file_stays_crlf(kb):
    rel = "program/apis/crm/crm-CRLF.md"
    commit_file(kb.repo, rel, (API_FM + "\n# CRLF\n\n第一行\n第二行\n").replace("\n", "\r\n"), push=True)
    landed = _land(kb, Change("edit", rel, replacements=(("第一行\n第二行", "改过\n第二行"),), base_version=_ver(kb, rel)))
    assert landed.ok, landed.as_dict()
    raw = _raw(kb, rel)
    assert "改过\r\n第二行\r\n".encode() in raw
    assert b"\n" not in raw.replace(b"\r\n", b""), "不许出现孤零零的 LF"
    assert landed.files[0].version == content_version(raw)


def test_whole_content_is_converted_to_the_files_newlines(kb):
    rel = "program/apis/crm/crm-CRLF.md"
    commit_file(kb.repo, rel, (API_FM + "\n# 旧\n").replace("\n", "\r\n"), push=True)
    landed = _land(kb, Change("edit", rel, content=API_FM + "\n# 新\n", base_version=_ver(kb, rel)))
    assert landed.ok
    assert _raw(kb, rel) == (API_FM + "\n# 新\n").replace("\n", "\r\n").encode()


def test_an_lf_file_stays_lf(kb):
    rel = "program/apis/crm/crm-LF.md"
    commit_file(kb.repo, rel, API_FM + "\n# LF\n", push=True)
    landed = _land(kb, Change("edit", rel, content=(API_FM + "\n# LF 改\n").replace("\n", "\r\n"), base_version=_ver(kb, rel)))
    assert landed.ok, landed.as_dict()
    assert b"\r\n" not in _raw(kb, rel)


def test_a_byte_order_mark_is_kept(kb):
    rel = "program/apis/crm/crm-BOM.md"
    commit_file(kb.repo, rel, "\ufeff" + API_FM + "\n# BOM\n", push=True)
    landed = _land(kb, Change("edit", rel, content=API_FM + "\n# BOM 改\n", base_version=_ver(kb, rel)))
    assert landed.ok, landed.as_dict()
    assert _raw(kb, rel).startswith(b"\xef\xbb\xbf")


def test_gate_text_strips_bom_and_flattens_newlines():
    """_gate_text 要去掉开头的 BOM、把 CRLF 拍平成 LF——闸门判的是语义，不是写回
    时才管的换行/BOM 这些事。"""
    assert engine._gate_text("\ufeff第一行\r\n第二行\r\n") == "第一行\n第二行\n"
    assert engine._gate_text("没有 BOM\n") == "没有 BOM\n"


def test_push_false_keeps_the_commit_local(kb):
    landed = _land(kb, _edit_api(kb), push=False)
    assert landed.ok and landed.pushed is False
    assert _origin(kb) != head_sha(kb.repo)


# ── 拒收：一个字节都不写 ─────────────────────────────────────────


def _unchanged(kb, before_head, files):
    assert head_sha(kb.repo) == before_head
    for rel, raw in files.items():
        assert _raw(kb, rel) == raw, rel
    assert git(kb.repo, "status", "--porcelain") == ""


def test_a_version_conflict_rejects_the_whole_changeset(kb):
    head, api, crm = head_sha(kb.repo), _raw(kb, API), _raw(kb, "llm/services/crm.md")
    landed = _land(
        kb,
        _edit_api(kb),
        Change("edit", "llm/services/crm.md", content="---\nservice: crm\nupdated: 2026-10-01\n---\n", base_version="0" * 16),
    )
    assert (landed.ok, landed.code) == (False, "conflict")
    (c,) = landed.conflicts
    assert c["path"] == "llm/services/crm.md" and c["expected"] == "0" * 16
    assert c["actual"] == content_version(crm)
    _unchanged(kb, head, {API: api, "llm/services/crm.md": crm})


@pytest.mark.parametrize(
    "old,word",
    [("这句话不存在", "0 次"), ("CustomerController", "2 次"), ("", "空")],
)
def test_a_bad_replacement_rejects_and_says_why(kb, old, word):
    head, api = head_sha(kb.repo), _raw(kb, API)
    landed = _land(kb, Change("edit", API, replacements=((old, "x"),), base_version=_ver(kb, API)))
    assert (landed.ok, landed.code) == (False, "rejected")
    assert "第 1 条" in landed.errors[0]["message"] and word in landed.errors[0]["message"]
    _unchanged(kb, head, {API: api})


def test_one_bad_item_means_no_item_is_written(kb):
    head = head_sha(kb.repo)
    good = Change("create", "program/apis/crm/crm-Good.md", content=API_FM + "\n# 好\n")
    bad = Change("create", "program/apis/crm/crm-Bad-v2.md", content=API_FM + "\n# 坏\n")
    landed = _land(kb, good, bad)
    assert (landed.ok, landed.code) == (False, "rejected")
    assert landed.gate_report, "闸门没过要把按文件分组的报告带回去"
    assert not (kb.repo / "program/apis/crm/crm-Good.md").exists()
    assert head_sha(kb.repo) == head


def test_content_and_replacements_are_either_or(kb):
    both = Change("edit", API, content="x", replacements=(("a", "b"),), base_version=_ver(kb, API))
    neither = Change("edit", API, base_version=_ver(kb, API))
    for change in (both, neither):
        landed = _land(kb, change)
        assert landed.code == "rejected" and "二选一" in landed.errors[0]["message"]


def test_an_edit_that_changes_nothing_is_refused(kb):
    landed = _land(kb, Change("edit", API, content=_raw(kb, API).decode("utf-8"), base_version=_ver(kb, API)))
    assert landed.code == "rejected" and "一模一样" in landed.errors[0]["message"]


def test_a_file_that_is_not_utf8_cannot_be_edited_online(kb):
    rel = "program/apis/crm/crm-GBK.md"
    (kb.repo / rel).write_bytes("---\nupdated: 2026-10-01\n---\n\n# 编码\n".encode("gbk"))
    git(kb.repo, "add", "--", rel)
    git(kb.repo, "commit", "-qm", "gbk")
    landed = _land(kb, Change("edit", rel, replacements=(("x", "y"),), base_version=_ver(kb, rel)))
    assert landed.code == "rejected" and "UTF-8" in landed.errors[0]["message"]


def test_size_limits(kb):
    big = API_FM + "\n" + "长" * (700 * 1024)  # 一个汉字 3 字节 → 2.1 MB
    landed = _land(kb, Change("create", "program/apis/crm/crm-Big.md", content=big))
    assert landed.code == "rejected" and "2 MB" in landed.errors[0]["message"]
    part = API_FM + "\n" + "长" * (500 * 1024)  # 1.5 MB × 3 = 4.5 MB
    landed = _land(kb, *(Change("create", f"program/apis/crm/crm-P{i}.md", content=part) for i in range(3)))
    assert landed.code == "rejected" and "4 MB" in landed.errors[-1]["message"]


def test_the_same_path_twice_in_one_changeset_is_refused(kb):
    landed = _land(kb, _edit_api(kb), _edit_api(kb, "## service CrmSrv", "## service X"))
    assert landed.code == "rejected" and "只能出现一次" in landed.errors[0]["message"]
    create = Change("create", "program/apis/crm/crm-Twice.md", content=API_FM)
    edit = Change("edit", "program/apis/crm/crm-Twice.md", content=API_FM + "x")
    assert _land(kb, create, edit).code == "rejected"


def test_creating_over_an_existing_file_is_a_conflict(kb):
    landed = _land(kb, Change("create", API, content=API_FM))
    assert landed.code == "conflict" and "已经有文件" in landed.conflicts[0]["message"]


def test_editing_a_file_that_is_gone_is_a_conflict(kb):
    landed = _land(kb, Change("edit", "program/apis/crm/不在了.md", content=API_FM, base_version="0" * 16))
    assert landed.code == "conflict" and "不存在" in landed.conflicts[0]["message"]


# ── 路径与权限：读盘之前就拒 ──────────────────────────────────────


@pytest.mark.parametrize(
    "path,word",
    [
        ("sensitive/口令.md", "sensitive"),
        ("program/apis/../../outside.md", "以 . 开头"),
        (".obsidian/workspace.md", "以 . 开头"),
        ("user/偏好.md", "ignore"),
        ("program/apis/crm/x.txt", ".md"),
    ],
)
def test_paths_that_can_never_be_written_are_refused(kb, path, word):
    landed = _land(kb, Change("create", path, content=API_FM))
    assert landed.code == "rejected" and word in landed.errors[0]["message"]


def test_a_place_gitignore_excludes_is_refused_before_anything_is_written(kb):
    """git add 会拒收被忽略的文件：动手之前就说清楚，不能写完了才发现提交不进去。"""
    commit_file(kb.repo, ".gitignore", "program/build/\n", "忽略构建产物", push=True)
    head = head_sha(kb.repo)
    path = "program/build/crm-Out.md"
    landed = _land(kb, Change("create", path, content=API_FM + "# x\n"), viewer=ADMIN_RW, attribution=ADMIN_ATTR)
    assert (landed.ok, landed.code) == (False, "rejected")
    assert ".gitignore" in str(landed.errors)
    _unchanged(kb, head, {})
    assert not (kb.repo / path).exists()


def test_a_document_can_still_be_moved_to_a_place_gitignore_excludes(kb):
    """git 只在新增文件时看 .gitignore：已经在库里的搬过去照样归它管，之后也照样能改。"""
    commit_file(kb.repo, ".gitignore", "program/build/\n", "忽略构建产物", push=True)
    path = "program/build/crm-Customer.md"
    moved = _land(kb, Change("move", API, new_path=path), viewer=ADMIN_RW, attribution=ADMIN_ATTR)
    assert moved.ok and moved.pushed, moved
    text = (kb.repo / path).read_text(encoding="utf-8")
    edited = _land(kb, Change("edit", path, content=text + "\n补一句。\n"), viewer=ADMIN_RW, attribution=ADMIN_ATTR)
    assert edited.ok and edited.pushed, edited


def test_a_read_only_admin_writes_nothing(kb):
    ro_admin = viewer_for("boss", ["admin"])
    landed = _land(kb, _edit_api(kb), viewer=ro_admin, attribution=ADMIN_ATTR)
    assert landed.code == "rejected" and "没有写权限" in landed.errors[0]["message"]


def test_creating_in_an_invisible_directory_says_no_permission_not_exists(kb):
    """dev 看不见 common/：那里有没有同名文件，连「已存在」都不能说。"""
    commit_file(kb.repo, "common/机密.md", "# 机密\n", push=True)
    landed = _land(kb, Change("create", "common/机密.md", content="---\nupdated: 2026-10-01\n---\n"))
    assert landed.code == "rejected"
    assert "没有写权限" in landed.errors[0]["message"]
    assert not landed.conflicts and "已经有文件" not in str(landed.as_dict())


def test_case_insensitive_filesystems_cannot_leak_invisible_files_via_path_mismatch(kb):
    """resolve() 在大小写不敏感的文件系统（Windows NTFS、macOS）上会把已存在那段
    路径规范化成磁盘上的实际大小写，不存在的尾段原样留着。如果「路径不一致」的判定跑在
    can_write_dir 之前，「common/Secret.md（大小写不同，文件其实存在）」会报「不一致」，
    「common/Missing.md（同目录但真没有）」会报「没有写权限」——两种不同的消息就等于告诉
    dev「common/ 下有一个叫 secret.md 的文件」。can_write_dir 判在字面路径上、且判在前面，
    两种情况就该是一模一样的「没有写权限」，不管这台机器的文件系统大小写敏不敏感。

    这里特意不用大小写不同的 **扩展名**（``.MD``）来制造别名——那条路现在
    在 ``path_problem`` 里会被「.md 必须小写」这道闸门先一步拦下，报的是另一句话，测不出
    can_write_dir 的排序；改用文件名**主体**大小写不同（扩展名仍是小写 ``.md``），一样能触发
    NTFS 的大小写不敏感别名，且不会被那道新闸门抢先拦截。"""
    commit_file(kb.repo, "common/secret.md", "# 机密\n", push=True)
    before = _raw(kb, "common/secret.md")
    existing_diff_case = _land(kb, Change("create", "common/Secret.md", content="---\nupdated: 2026-10-01\n---\n"))
    missing = _land(kb, Change("create", "common/Missing.md", content="---\nupdated: 2026-10-01\n---\n"))
    assert existing_diff_case.code == "rejected"
    assert missing.code == "rejected"
    assert existing_diff_case.errors[0]["message"] == missing.errors[0]["message"]
    assert "没有写权限" in existing_diff_case.errors[0]["message"]
    assert _raw(kb, "common/secret.md") == before


def test_a_writer_cannot_write_outside_their_rules(kb):
    landed = _land(kb, Change("create", "requirements/PRD/REQ-9-新.md", content="---\nstatus: 草稿\nupdated: 2026-10-01\n---\n"))
    assert landed.code == "rejected" and "requirements/PRD" in landed.errors[0]["message"]


def _symlink_or_skip(link, target):
    """target 用 os.path.join 拼——正斜杠的字符串在 Windows 的真实 I/O 里不保真。"""
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        pytest.skip("本机无法创建符号链接（Windows 未开 Developer Mode）")


def test_a_directory_symlink_cannot_tunnel_into_sensitive(kb):
    """path_problem 只看字面路径，symlink / NTFS 短名能让一个看起来合规的
    路径实际落进 sensitive/——resolved 之后只要跟字面路径对不上就直接拒绝，不等
    path_problem 对那个真实落点表态（can_write_dir 和闸门接下来都是照字面路径判的，
    这里不拒就等于允许穿透符号链接去判别处的权限）。"""
    link = kb.repo / "program" / "link"
    _symlink_or_skip(link, os.path.join("..", "sensitive"))
    git(kb.repo, "add", "-A")
    git(kb.repo, "commit", "-qm", "加一个符号链接（测试用，不落库）")
    landed = _land(
        kb,
        Change("create", "program/link/x.md", content=API_FM),
        viewer=ADMIN_RW,
        attribution=ADMIN_ATTR,
        override_gates=True,
    )
    assert landed.code == "rejected"
    assert '路径和磁盘上的实际位置不一致（经过符号链接、短文件名或大小写不同），请用 get_doc 给出的路径' in landed.errors[0]["message"]
    assert not (kb.repo / "sensitive" / "x.md").exists()


def test_a_dev_cannot_tunnel_into_an_invisible_directory_via_symlink(kb):
    """lisi 看不见 common/。穿过符号链接去碰它必须在读任何文件之前就被拦住——不能让
    他从「已经有文件了」这类冲突消息里反推 common/ 下有什么，也不能真的去读那边的内容。"""
    commit_file(kb.repo, "common/机密.md", "# 机密\n", push=True)
    link = kb.repo / "program" / "link"
    _symlink_or_skip(link, os.path.join("..", "common"))
    git(kb.repo, "add", "-A")
    git(kb.repo, "commit", "-qm", "加一个指向 common 的符号链接（测试用）")
    before = _raw(kb, "common/机密.md")
    landed = _land(kb, Change("create", "program/link/机密.md", content=API_FM))
    assert landed.code == "rejected"
    assert '路径和磁盘上的实际位置不一致（经过符号链接、短文件名或大小写不同），请用 get_doc 给出的路径' in landed.errors[0]["message"]
    assert not landed.conflicts, "不能报成「已经有文件了」——那等于承认 common/ 下有东西"
    assert _raw(kb, "common/机密.md") == before


def test_a_symlink_pointing_outside_the_kb_is_rejected(kb, tmp_path):
    """符号链接指到知识库之外（不是绕到库里某个敏感目录），_resolved_rel 回 None，
    走「路径越出了知识库」那一支，不是「不一致」那一支。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    link = kb.repo / "program" / "out"
    _symlink_or_skip(link, str(outside))
    git(kb.repo, "add", "-A")
    git(kb.repo, "commit", "-qm", "加一个指向知识库外的符号链接（测试用）")
    landed = _land(kb, Change("create", "program/out/x.md", content=API_FM))
    assert landed.code == "rejected"
    assert "路径越出了知识库" in landed.errors[0]["message"]
    assert not list(outside.iterdir()), "外面什么都不该被写"


# ── 删除与移动（提案用） ─────────────────────────────────────────
def test_delete_and_move_land_as_git_operations(kb):
    rel = "investigation_reports/2026-01-01-示例排查报告.md"
    landed = _land(kb, Change("delete", rel, base_version=_ver(kb, rel)), viewer=ADMIN_RW, attribution=ADMIN_ATTR)
    assert landed.ok and not (kb.repo / rel).exists()
    assert landed.files[0].version is None
    moved = _land(
        kb,
        Change("move", API, new_path="program/apis/member/crm-Customer.md", base_version=_ver(kb, API)),
        viewer=ADMIN_RW,
        attribution=ADMIN_ATTR,
    )
    assert moved.ok, moved.as_dict()
    log = git(kb.repo, "log", "-1", "--name-status", "-M", "--format=").strip()
    assert log.startswith("R"), f"要让 git 认出重命名：{log}"


# ── git 的路径参数不是 pathspec 通配符 ──────────────
#
# 这两条绕开 _precheck 直接摆弄 _apply / _commit / _restore：gates.py 的 path_problem
# 现在会拒绝新建/改名成带 * ? [ ] 的文件名（防线一），但 crm-[ab].md 这种名字可能是旧渠道
# （比如直接在服务器上 git commit）留下的既有数据——防线二是 git 调用本身永远不能把它
# 当通配符展开，哪怕防线一哪天被绕过去。


def test_git_calls_do_not_glob_expand_bracket_names(kb):
    bracket = "program/apis/crm/crm-[ab].md"
    plain = "program/apis/crm/crm-a.md"
    commit_file(kb.repo, bracket, API_FM + "\n# 方括号\n", push=True)
    commit_file(kb.repo, plain, API_FM + "\n# 普通\n", push=True)
    change = Change("delete", bracket, base_version=_ver(kb, bracket))
    r = engine._Resolved(change, bracket)
    r.original = _raw(kb, bracket)
    engine._apply(kb.repo, [r], [])
    engine._commit(kb.repo, [r], "kb: 测试删除\n\nChange-Type: admin\n", "t <t@canon.local>")
    log = git(kb.repo, "show", "--name-status", "--format=", "HEAD").split()
    assert log == ["D", bracket], f"只能删这一个，crm-a.md 不该被连带删掉：{log}"
    assert (kb.repo / plain).exists()


def test_restore_does_not_glob_expand_bracket_names_either(kb):
    bracket = "program/apis/crm/crm-[cd].md"
    plain = "program/apis/crm/crm-c.md"
    commit_file(kb.repo, bracket, API_FM + "\n# 方括号\n", push=True)
    commit_file(kb.repo, plain, API_FM + "\n# 普通\n", push=True)
    change = Change("delete", bracket, base_version=_ver(kb, bracket))
    r = engine._Resolved(change, bracket)
    r.original = _raw(kb, bracket)
    engine._apply(kb.repo, [r], [])
    outcome = engine._restore(kb.repo, [r])
    assert outcome.ok, outcome.failures
    assert (kb.repo / bracket).exists(), "restore 应该把删掉的文件写回来"
    assert (kb.repo / plain).exists(), "restore 不该动到字符类能匹配上的别的文件"
    assert git(kb.repo, "status", "--porcelain") == ""


# ── 覆盖闸门（仅 admin，且路径闸门不能覆盖） ──────────────────────
def test_an_admin_override_lands_and_is_recorded(kb):
    bare = Change("create", "program/apis/crm/crm-Bare.md", content="# 没有 frontmatter\n")
    landed = _land(kb, bare, viewer=ADMIN_RW, attribution=ADMIN_ATTR, override_gates=True)
    assert landed.ok and landed.overridden == ("frontmatter_fields",)
    assert parse_trailers(git(kb.repo, "log", "-1", "--format=%B"))["Gates-Overridden"] == ["frontmatter_fields"]
    assert recent(kb.conn, action="gate_override")


def test_a_non_admin_cannot_override(kb):
    bare = Change("create", "program/apis/crm/crm-Bare.md", content="# 没有 frontmatter\n")
    assert _land(kb, bare, override_gates=True).code == "rejected"


def test_nobody_can_override_the_path_rules(kb):
    landed = _land(
        kb, Change("create", "sensitive/x.md", content="# x\n"), viewer=ADMIN_RW, attribution=ADMIN_ATTR, override_gates=True
    )
    assert landed.code == "rejected"


def test_an_override_set_only_lets_those_gates_through(kb):
    """给一组闸门名时只放行这几道；路径闸门写进去也不算。"""
    bare = Change("create", "program/apis/crm/crm-Bare.md", content="# 没有 frontmatter\n")
    kw = {"viewer": ADMIN_RW, "attribution": ADMIN_ATTR}
    assert _land(kb, bare, override_gates={"links_resolve"}, **kw).code == "rejected"
    assert _land(kb, bare, override_gates=frozenset(), **kw).code == "rejected"
    sensitive = Change("create", "sensitive/x.md", content="# x\n")
    assert _land(kb, sensitive, override_gates={"path_allowed"}, **kw).code == "rejected"
    landed = _land(kb, bare, override_gates={"frontmatter_fields"}, **kw)
    assert landed.ok and landed.overridden == ("frontmatter_fields",)


def test_an_override_gates_given_as_a_bare_string_is_one_gate_not_many_characters(kb):
    """override_gates="frontmatter_fields" 是一个闸门名，不是一串单字符的 Iterable——
    str 本身也是 Iterable[str]，set(...) 会把它拆成 {'f','r','o',...}，凑不出这个闸门名。"""
    bare = Change("create", "program/apis/crm/crm-Bare.md", content="# 没有 frontmatter\n")
    landed = _land(kb, bare, viewer=ADMIN_RW, attribution=ADMIN_ATTR, override_gates="frontmatter_fields")
    assert landed.ok, landed.as_dict()
    assert landed.overridden == ("frontmatter_fields",)


# ── 写前同步 ─────────────────────────────────────────────────────


def test_the_pre_write_sync_brings_in_and_indexes_what_others_pushed(kb, clone_of):
    other = clone_of()
    theirs = commit_file(other, "llm/services/crm.md", "---\nservice: crm\nupdated: 2026-10-01\n---\n\n# 别处改的\n", push=True)
    landed = _land(kb, _edit_api(kb))
    assert landed.ok and landed.pushed
    assert git(kb.repo, "rev-parse", "HEAD~1").strip() == theirs, "先快进到远端，再提交"
    row = kb.conn.execute("SELECT content_sha FROM doc WHERE path = 'llm/services/crm.md'").fetchone()
    assert row["content_sha"] == _ver(kb, "llm/services/crm.md")


def test_an_edit_based_on_a_version_someone_just_replaced_is_a_conflict(kb, clone_of):
    """绝不自动三方合并：别人刚改了同一篇，我手上的版本就过期了。"""
    seen = _ver(kb, API)
    other = clone_of()
    commit_file(other, API, (other / API).read_text(encoding="utf-8") + "\n别人加的一句\n", push=True)
    landed = _land(kb, Change("edit", API, replacements=(("# crm · CustomerController", "# x"),), base_version=seen))
    assert landed.code == "conflict"
    assert "别人加的一句" in _raw(kb, API).decode("utf-8"), "同步照常做了，只是我这一笔没落"


# ── 就绪、写锁、恢复 ─────────────────────────────────────────────


def test_a_dirty_working_copy_is_not_ready(kb):
    (kb.repo / "README.md").write_text("有人直接改了线上副本\n", encoding="utf-8")
    landed = _land(kb, _edit_api(kb))
    assert landed.code == "not_ready" and "工作树不干净" in landed.reason
    assert readiness.cached(kb.conn).ready is False


def test_a_plain_directory_is_not_ready(conn, tmp_path, mini_kb):
    import shutil

    from canon.core.config import Settings

    kb_dir = tmp_path / "plain"
    shutil.copytree(mini_kb, kb_dir)
    settings = Settings(kb_root=kb_dir, db_path=tmp_path / "index.db", writeback_enabled=True)
    landed = land(
        conn, settings, Changeset(subject="x", changes=(Change("create", "llm/x.md", content="# x\n"),)), DIRECT, viewer=LISI
    )
    assert landed.code == "not_ready" and "不是 git 仓库" in landed.reason


def test_a_busy_lock_is_reported_not_waited_forever(kb):
    with kb_write_lock(kb.settings.lock_path):
        landed = _land(kb, _edit_api(kb), lock_timeout=0.2)
    assert (landed.code, landed.reason) == ("busy", BUSY)


def test_a_failure_before_commit_restores_every_byte(kb, monkeypatch):
    rel_new = "program/apis/crm/crm-New.md"
    head, api = head_sha(kb.repo), _raw(kb, API)

    def boom(*args, **kwargs):
        raise RuntimeError("磁盘满了")

    monkeypatch.setattr(engine, "_commit", boom)
    landed = _land(kb, _edit_api(kb), Change("create", rel_new, content=API_FM + "\n# 新\n"))
    assert landed.code == "error" and "已恢复原状" in landed.reason
    assert _raw(kb, API) == api, "按读进来的原始字节写回"
    assert not (kb.repo / rel_new).exists(), "新建的文件删掉"
    assert head_sha(kb.repo) == head
    assert git(kb.repo, "status", "--porcelain") == ""
    assert recent(kb.conn, action="writeback_restore")


def test_a_failure_right_after_the_commit_also_rolls_head_back(kb, monkeypatch):
    """commit 已经建出来、之后才出错：HEAD 退回落库前，工作树干净，下一次落库不受影响。"""
    head, api = head_sha(kb.repo), _raw(kb, API)
    real = engine._commit

    def commit_then_boom(*args, **kwargs):
        real(*args, **kwargs)
        raise RuntimeError("提交建出来之后才出错")

    monkeypatch.setattr(engine, "_commit", commit_then_boom)
    landed = _land(kb, _edit_api(kb))
    assert landed.code == "error" and "已恢复原状" in landed.reason
    assert head_sha(kb.repo) == head, "HEAD 退回落库前"
    assert _raw(kb, API) == api
    assert git(kb.repo, "status", "--porcelain") == ""
    monkeypatch.undo()
    assert _land(kb, _edit_api(kb)).ok, "没有留下让下一次 not_ready 的脏状态"


def test_restore_removes_newly_created_empty_directories(kb, monkeypatch):
    """create 到一个全新的目录里，落库失败后不能把这个新目录空壳留在知识库里。"""
    rel = "program/apis/newbrand/sub/crm-New.md"

    def boom(*args, **kwargs):
        raise RuntimeError("磁盘满了")

    monkeypatch.setattr(engine, "_commit", boom)
    landed = _land(kb, Change("create", rel, content=API_FM + "\n# 新\n"))
    assert landed.code == "error"
    assert not (kb.repo / rel).exists()
    assert not (kb.repo / "program/apis/newbrand").exists(), "新建的空目录应该被清掉（深到浅）"
    assert (kb.repo / "program/apis").exists(), "本来就有的目录不能被动到"


def test_restore_reports_failures_instead_of_raising(kb, monkeypatch):
    """_restore 自己出错不能再往外抛——一步失败不耽误其余几步，把失败的路径收集起来。"""
    rel = "program/apis/crm/crm-New.md"
    change = Change("create", rel, content=API_FM + "\n# 新\n")
    r = engine._Resolved(change, rel)
    r.new_bytes = (API_FM + "\n# 新\n").encode("utf-8")
    engine._apply(kb.repo, [r], [])
    real_unlink = Path.unlink

    def flaky_unlink(self, *args, **kwargs):
        if self.name == "crm-New.md":
            raise OSError("模拟磁盘错误")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    outcome = engine._restore(kb.repo, [r])
    assert outcome.ok is False
    assert any(rel in f for f in outcome.failures)


def test_restore_unstage_failure_names_the_paths(kb, monkeypatch):
    """_restore 自己的 git reset（取消暂存）失败时，消息要点名动到的路径，不能
    只甩一句 git 的 stderr 让人猜是哪几个文件。"""
    rel = "program/apis/crm/crm-New.md"
    change = Change("create", rel, content=API_FM + "\n# 新\n")
    r = engine._Resolved(change, rel)
    r.new_bytes = (API_FM + "\n# 新\n").encode("utf-8")
    engine._apply(kb.repo, [r], [])
    real_git_run = engine.git_run

    class _Fake:
        returncode = 1
        stdout = ""
        stderr = "模拟 unstage 失败"

    def flaky(root, *args, **kwargs):
        if args[:2] == ("--literal-pathspecs", "reset"):
            return _Fake()
        return real_git_run(root, *args, **kwargs)

    monkeypatch.setattr(engine, "git_run", flaky)
    outcome = engine._restore(kb.repo, [r])
    assert outcome.ok is False
    assert any(rel in f for f in outcome.failures), outcome.failures


def test_a_restore_failure_marks_not_ready_instead_of_claiming_success(kb, monkeypatch):
    """commit 之后又出错、这回连恢复都没能完全成功——不能说「已恢复原状」，得标成
    未就绪，让管理员用 canon writeback repair 看过。(b)：原因要点名是「回退 HEAD
    失败」，并带上 git 给的那句话，不能只甩一句「文件写不回去」让人以为字节丢了。"""
    real_git_run = engine.git_run

    class _Fake:
        returncode = 1
        stdout = ""
        stderr = "模拟 reset --soft 失败"

    def flaky(root, *args, **kwargs):
        if args[:3] == ("reset", "-q", "--soft"):
            return _Fake()
        return real_git_run(root, *args, **kwargs)

    monkeypatch.setattr(engine, "git_run", flaky)
    real_commit = engine._commit

    def commit_then_boom(*args, **kwargs):
        real_commit(*args, **kwargs)
        raise RuntimeError("提交建出来之后才出错")

    monkeypatch.setattr(engine, "_commit", commit_then_boom)
    landed = _land(kb, _edit_api(kb))
    assert landed.code == "error"
    assert "已恢复原状" not in landed.reason
    assert "回退 HEAD 失败" in landed.reason
    assert "模拟 reset --soft 失败" in landed.reason
    assert "repair" in landed.reason
    assert readiness.cached(kb.conn).ready is False


def test_a_restore_audit_failure_does_not_crash_land(kb, monkeypatch):
    """恢复路径里写 writeback_restore 审计这一步本身出错（conn 本身有毛病，比如
    SQLite "database is locked"——很可能正是为什么会走到这条恢复路径上）也不能让
    land() 炸出去；工作树该是干净的还是干净的。"""

    def boom_commit(*args, **kwargs):
        raise RuntimeError("磁盘满了")

    monkeypatch.setattr(engine, "_commit", boom_commit)
    real_record = engine.audit.record

    def flaky_record(conn, actor, action, detail=None, now=None):
        if action == "writeback_restore":
            raise RuntimeError("模拟审计写入失败（database is locked）")
        return real_record(conn, actor, action, detail, now)

    monkeypatch.setattr(engine.audit, "record", flaky_record)
    landed = _land(kb, _edit_api(kb))
    assert landed.code == "error"
    assert git(kb.repo, "status", "--porcelain") == ""


def test_a_git_error_in_the_pre_write_sync_is_not_ready_not_a_crash(kb, monkeypatch):
    def broken(*args, **kwargs):
        raise GitError("git fetch 失败（128）：磁盘坏了")

    monkeypatch.setattr(engine.sync_mod, "sync_locked", broken)
    landed = _land(kb, _edit_api(kb))
    assert landed.code == "not_ready" and "git 出错" in landed.reason
    assert readiness.cached(kb.conn).ready is False


def test_a_sqlite_error_in_the_pre_write_reindex_is_not_ready_not_a_crash(kb, clone_of, monkeypatch):
    """P-A：维护者先推一笔，写前同步快进之后要重建索引；这一步如果炸出一个
    纯 sqlite3 异常（不是 GitError / NotReady），land() 不能把它漏出去——按 not_ready 处理，
    不往外抛。"""
    import sqlite3

    commit_file(clone_of(), "README.md", "# 别处\n", "维护者先推一笔", push=True)

    def boom(conn, root, head):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(engine.sync_mod, "reindex", boom)
    landed = _land(kb, _edit_api(kb))
    assert landed.code == "not_ready"
    assert "database is locked" in landed.reason
    assert readiness.cached(kb.conn).ready is False
    assert git(kb.repo, "status", "--porcelain") == ""


def test_a_permission_error_reading_the_target_is_error_not_a_crash(kb, monkeypatch):
    """P-A2：读目标文件时抛 PermissionError（权限被人手工改了之类的运维情况）
    ——commit 还没开始做，land() 不能把异常漏出去，老实报 error，工作树保持干净。"""
    change = _edit_api(kb)  # 在打补丁之前先算好 base_version，不然这一步本身也会撞上补丁
    real_read_bytes = Path.read_bytes

    def flaky(self, *args, **kwargs):
        if self.name == "crm-Customer.md":
            raise PermissionError(13, "Permission denied", str(self))
        return real_read_bytes(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", flaky)
    landed = _land(kb, change)
    assert landed.code == "error"
    assert "整组未落库" in landed.reason
    assert "Permission denied" in landed.reason or "PermissionError" in landed.reason or "13" in landed.reason
    monkeypatch.undo()
    assert git(kb.repo, "status", "--porcelain") == ""


# ── quick_check 本身不该抛、kb_write_lock 开不了锁、broad except 要留痕 ──


def test_a_permission_error_in_quick_check_is_not_ready_not_a_crash(kb, monkeypatch):
    """新 Important：quick_check 跑在 _land_locked 最前面，原来完全没有保护——
    git 子进程起不来（PermissionError，不是 GitError）会把 land() 直接炸穿。"""
    from canon.indexing import gitsync

    def boom(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(gitsync.subprocess, "run", boom)
    landed = _land(kb, _edit_api(kb))
    assert landed.code == "not_ready"
    assert "PermissionError" in landed.reason or "Permission denied" in landed.reason
    assert readiness.cached(kb.conn).ready is False


def test_land_survives_the_write_lock_failing_to_open(kb, monkeypatch):
    """新 Important 第 3 条：kb_write_lock 自己开不了锁（mkdir / sqlite3.connect 失败，
    lock.py:28-29）不是 WriteBusy，原来会从这里漏出去。"""
    from contextlib import contextmanager

    @contextmanager
    def boom(path, *, timeout=engine.LOCK_TIMEOUT):
        raise OSError(13, "Permission denied")
        yield  # pragma: no cover

    monkeypatch.setattr(engine, "kb_write_lock", boom)
    landed = _land(kb, _edit_api(kb))
    assert landed.code == "not_ready"
    assert "写锁打不开" in landed.reason


def test_an_unexpected_error_in_the_gates_phase_is_logged_and_audited(kb, monkeypatch, caplog):
    """新 Important：broad except 原来既不记日志也不留痕——一个程序性 bug（闸门函数本身
    抛了个 TypeError）跟正常的拒绝长得一模一样，非 admin 与排障的人都看不出区别。admin
    可见的 reason 要带异常类型，审计要留一笔 writeback_error，日志里要能看到这次异常。"""

    def boom(conn, items, viewer):
        raise TypeError("模拟一个编程错误")

    monkeypatch.setattr(engine, "run_changeset_gates", boom)
    with caplog.at_level(logging.ERROR, logger="canon.writeback"):
        landed = _land(kb, _edit_api(kb), viewer=ADMIN_RW, attribution=ADMIN_ATTR)
    assert landed.code == "error"
    assert "TypeError" in landed.reason
    rows = recent(kb.conn, action="writeback_error")
    assert rows, "应该留一笔 writeback_error 审计"
    detail = json.loads(rows[0]["detail"])
    assert detail["stage"] == "gates"
    assert detail["type"] == "TypeError"
    assert any(r.name == "canon.writeback" for r in caplog.records)


def test_a_git_error_while_pushing_keeps_the_landing_and_reports_unpushed(kb, monkeypatch):
    """commit 已经在了：不往外抛，照样重建索引、记 kb_write，pushed=False。"""

    def broken(*args, **kwargs):
        raise GitError("git merge-base 失败（1）：")

    monkeypatch.setattr(engine, "_push", broken)
    before = _origin(kb)
    landed = _land(kb, _edit_api(kb))
    assert landed.ok and landed.pushed is False and "git 出错" in landed.reason
    assert landed.commit == head_sha(kb.repo) != before == _origin(kb)
    (row,) = recent(kb.conn, action="kb_write")
    assert json.loads(row["detail"])["pushed"] is False
    doc = kb.conn.execute("SELECT content_sha FROM doc WHERE path = ?", (API,)).fetchone()
    assert doc["content_sha"] == _ver(kb, API), "索引照样跟上"


def test_a_reindex_failure_after_landing_does_not_crash_and_still_audits(kb, monkeypatch):
    """commit 已经落地、push 也成功，重建索引这一步再出错——不能让 land() 炸出去，
    也不能因此漏掉 kb_write 审计（内容已经真的落库了）。

    ``sync_mod.reindex`` 这一个函数对象被两处调用：写前同步（锁内，commit 之前）和这里
    测的落库之后这一次——两次调用对象完全一样，不能无条件 boom。之后写前同步那次
    即使炸了也不会再让 land() 崩溃，但会被 ``_land_locked`` 接住、提前回 ``not_ready``——
    测出来的就不是这里要测的「commit 之后」这个场景了。按传进去的 head 是不是落库后的新
    提交来区分这两次调用。
    """
    real_reindex = engine.sync_mod.reindex
    before_head = head_sha(kb.repo)

    def boom(conn, root, head):
        if head == before_head:
            return real_reindex(conn, root, head)
        raise RuntimeError("索引库炸了")

    monkeypatch.setattr(engine.sync_mod, "reindex", boom)
    landed = _land(kb, _edit_api(kb))
    assert landed.ok and landed.code == "landed", landed.as_dict()
    assert "重建索引失败" in landed.reason
    (row,) = recent(kb.conn, action="kb_write")
    assert row["actor"] == "lisi"


def test_a_git_error_reading_head_right_after_a_successful_commit_does_not_crash(kb, monkeypatch):
    """commit 已经成功落地，紧接着读新 HEAD 失败（比如这一刻 git 本身抖了一下）——
    land() 不能把这个异常漏出去，也不能假装没有落库：内容已经生效了。既然真没确认过
    新 HEAD 是什么，``commit`` 字段（以及 kb_write 审计里那个 commit）就该老实说 None，
    不能拿 base（落库之前的旧提交）充数——那等于谎报了一个假的 commit sha。"""

    def broken(root):
        raise GitError("模拟 git rev-parse 失败")

    monkeypatch.setattr(engine, "head_sha", broken)
    landed = _land(kb, _edit_api(kb), push=False)
    assert landed.ok and landed.code == "landed", landed.as_dict()
    assert landed.commit is None
    assert "读取新提交的 HEAD 失败" in landed.reason
    assert "客户接口" in _raw(kb, API).decode("utf-8"), "commit 本身是真做成了的"
    (row,) = recent(kb.conn, action="kb_write")
    assert json.loads(row["detail"])["commit"] is None


def test_head_and_push_failures_combine_into_one_note_and_leave_commit_unconfirmed(kb, monkeypatch):
    """读新 HEAD 失败、推送又出错——两条消息都要带上，后一条不能把前一条顶掉；两次
    都没能确认真正的新 commit，``commit`` 字段只能是 None。"""

    def broken_head(root):
        raise GitError("模拟 git rev-parse 失败")

    def broken_push(*args, **kwargs):
        raise GitError("git push 失败（1）：模拟网络断了")

    monkeypatch.setattr(engine, "head_sha", broken_head)
    monkeypatch.setattr(engine, "_push", broken_push)
    landed = _land(kb, _edit_api(kb))
    assert landed.ok and landed.code == "landed", landed.as_dict()
    assert landed.commit is None
    assert "读取新提交的 HEAD 失败" in landed.reason
    assert "git 出错" in landed.reason
    assert "；" in landed.reason
    (row,) = recent(kb.conn, action="kb_write")
    assert json.loads(row["detail"])["commit"] is None


def test_an_anonymous_viewer_cannot_land(kb):
    anon = viewer_for(None, ["admin"], write_allowed=True)
    assert _land(kb, _edit_api(kb), viewer=anon).code == "rejected"
