"""write_kb：MCP 直改的契约与端到端（真 git + bare 远端 + MCP）。"""

from __future__ import annotations

import datetime
import json

import pytest

from conftest import commit_file, git, mcp_call, parse_trailers
from canon.agent import tools, toolspec
from canon.agent.toolspec import ToolContext
from canon.core import audit
from canon.core.audit import CST, recent
from canon.core.config import WRITEBACK_OFF, Settings
from canon.core.db import connect
from canon.core.version import content_version
from canon.identity.access import set_role_write_scopes, viewer_for, viewer_from_db
from canon.identity.users import create_user
from canon.indexing.gitsync import head_sha
from canon.writeback import contributions, direct, readiness

WRITES = {"dev": (("program", True), ("business_documentation", True), ("llm", True))}
LISI = viewer_for("lisi", ["dev"], write_allowed=True, write_rules=WRITES)
#: 只用来验证「writeback 关闭 / reason 不按身份分流」这一支——不需要真的在库里有这个账号
BOSS = viewer_for("boss", ["admin"], write_allowed=True)
API = "program/apis/crm/crm-Customer.md"
API_FM = "---\nservice: crm\ncontroller: X\nevidence: 源码核实\nupdated: 2026-10-01\n---\n"
SITE = "https://kb.example.com"


@pytest.fixture
def kb(wb):
    create_user(wb.conn, "lisi", "pw-123456", roles=["dev"], display_name="李四")
    return wb


def _write(kb, changes, *, viewer=LISI, message="改一笔\n\n原因写这里", settings=None, **kw):
    return direct.write(
        kb.conn,
        settings or kb.settings,
        viewer,
        message=message,
        changes=changes,
        agent="claude-code/2.0 (token: lisi-laptop)",
        site=SITE,
        **kw,
    )


def _v(kb, rel=API):
    return content_version((kb.repo / rel).read_bytes())


def _edit(kb, old="# crm · CustomerController", new="# crm · 客户接口", **extra):
    return {"op": "edit", "basename": "crm-Customer", "base_version": _v(kb), "replacements": [{"old": old, "new": new}], **extra}


# ── 成功 ─────────────────────────────────────────────────────────


def test_a_direct_edit_returns_versions_and_links_and_can_be_chained(kb):
    out = _write(kb, [_edit(kb)], sources=[{"kind": "source", "value": "acme.crm@3f9c21a src/CustomerController.cs:1"}])
    assert out["ok"] is True and out["pushed"] is True, out
    (f,) = out["files"]
    assert f["url"] == f"{SITE}/doc/crm-Customer"
    again = _write(
        kb,
        [{"op": "edit", "basename": "crm-Customer", "base_version": f["version"], "replacements": [{"old": "客户接口", "new": "客户"}]}],
    )
    assert again["ok"] is True, "拿返回的 version 接着改，不必重读"
    msg = git(kb.repo, "log", "-2", "--format=%B")
    assert "依据：\n  - source: acme.crm@3f9c21a src/CustomerController.cs:1" in msg
    t = parse_trailers(git(kb.repo, "log", "-1", "--format=%B"))
    assert t["Change-Type"] == ["direct"] and t["Edited-by"] == ["李四 <lisi@canon.local>"]


def test_create_takes_a_full_directory_and_adds_md(kb):
    out = _write(kb, [{"op": "create", "directory": "program/apis/newsvc", "filename": "newsvc-Order", "content": API_FM + "\n# 订单\n"}])
    assert out["ok"] is True, out
    assert out["files"][0]["path"] == "program/apis/newsvc/newsvc-Order.md"
    assert (kb.repo / "program/apis/newsvc/newsvc-Order.md").is_file()


def test_the_first_line_is_the_subject_and_the_rest_is_the_body(kb):
    _write(kb, [_edit(kb)], message="修正 crm-Customer 的标题\n\n控制器名写错了\n第二行")
    assert git(kb.repo, "log", "-1", "--format=%s").strip() == "kb: 修正 crm-Customer 的标题"
    assert "控制器名写错了\n第二行" in git(kb.repo, "log", "-1", "--format=%b")


# ── 拒绝：可读的 {ok: false, reason} ─────────────────────────────


def test_a_read_only_token_cannot_write(kb):
    """外面的技能按 reason 前缀匹配只读 token（「这枚 token 是只读的：」）——锁死精确相等，
    不是子串（fix round 1 minor 6）。"""
    out = _write(kb, [_edit(kb)], viewer=viewer_for("lisi", ["dev"], write_rules=WRITES))
    assert out["ok"] is False and out["reason"] == direct.READ_ONLY
    assert out["code"] == "read_only_token"


def test_an_admin_with_a_read_only_token_cannot_write_either(kb):
    """admin 身份不豁免只读闸门——判的是这一次请求（token）能不能写，不是这个人有没有权限。"""
    head = head_sha(kb.repo)
    admin_read_only = viewer_for("boss", ["admin"], write_allowed=False)
    out = _write(kb, [_edit(kb)], viewer=admin_read_only)
    assert out["ok"] is False and out["reason"] == direct.READ_ONLY
    assert out["code"] == "read_only_token"
    assert head_sha(kb.repo) == head


def test_a_user_without_any_write_rule_is_pointed_at_contributions(kb):
    out = _write(kb, [_edit(kb)], viewer=viewer_for("petra", ["product"], write_allowed=True))
    assert out["ok"] is False and "submit_contribution" in out["reason"]
    assert out["code"] == "no_write_grant"


def test_a_write_rule_on_an_invisible_dir_still_gets_no_grant(kb):
    """write_kb 的「有没有写权限」闸门要用 counts.can_write_somewhere，
    不能只看 viewer.has_write_grant——后者只问写规则本身放不放行，不管那条规则扣的目录是不是
    看得见。product 角色看不见 llm（ROLE_SCOPES 没给），把写规则配在 llm 上就是这种「规则在，
    但哪里都写不进去」的构造：has_write_grant 会回 True（规则确实放行），can_write_somewhere
    回 False（没有一个真正能落笔的目录）。"""
    narrow = viewer_for("petra", ["product"], write_allowed=True, write_rules={"product": (("llm", True),)})
    assert narrow.has_write_grant is True
    out = _write(kb, [_edit(kb)], viewer=narrow)
    assert out["ok"] is False and out["reason"] == direct.NO_GRANT
    assert out["code"] == "no_write_grant"


def test_writeback_off_and_not_ready(kb):
    off = Settings(kb_root=kb.repo, db_path=kb.settings.db_path)
    off_out = _write(kb, [_edit(kb)], viewer=BOSS, settings=off)
    assert off_out["reason"] == WRITEBACK_OFF
    assert off_out["code"] == "writeback_off"
    (kb.repo / "README.md").write_text("有人直接改了线上副本\n", encoding="utf-8")
    out = _write(kb, [_edit(kb)])
    assert out["ok"] is False and "未就绪" in out["reason"]
    assert out["code"] == "not_ready"


def test_a_non_admin_writer_gets_a_masked_not_ready_reason(kb):
    """direct.write 按 ``viewer.is_admin`` 调 ``readiness.state``，
    不是任务书原样的 ``readiness.state(conn, settings)``（那样默认 is_admin=True，非 admin
    写手就会看到工作副本路径、git stderr 这些只有排障的人才该看到的细节）。"""
    (kb.repo / "README.md").write_text("有人直接改了线上副本\n", encoding="utf-8")
    out = _write(kb, [_edit(kb)])  # LISI：非 admin
    assert out["ok"] is False
    assert out["code"] == "not_ready"
    assert readiness.GENERIC_NOT_READY_REASON in out["reason"]
    assert str(kb.repo) not in out["reason"] and str(kb.settings.maint_dir) not in out["reason"]
    admin_out = _write(kb, [_edit(kb)], viewer=BOSS)
    assert admin_out["ok"] is False
    assert "工作树不干净" in admin_out["reason"]


# ── engine.land 自己吐出的原因也要遮（amendment (a) 只遮了预检） ──
def test_a_stale_ready_cache_does_not_leak_the_engines_own_not_ready_reason(kb):
    """就绪状态按 TTL 缓存（就绪 3600s）。热一次缓存之后把工作树直接改脏（不走 git）：
    write() 自己那次 readiness.state 预检读到的仍是缓存里的「就绪」，一路放行到
    engine.land；land 在锁里做的是真查，发现脏了，回 code=not_ready、reason 里带
    maint_dir 的绝对路径——这条路径不是从 readiness.state 来的，is_admin 参数管不到它，
    必须在 write() 收到 engine.land 的结果之后再遮一次。"""
    warm = _write(kb, [_edit(kb)])
    assert warm["ok"] is True, warm
    (kb.repo / "README.md").write_text("有人直接改了线上副本\n", encoding="utf-8")
    again = {
        "op": "edit",
        "basename": "crm-Customer",
        "base_version": warm["files"][0]["version"],
        "replacements": [{"old": "客户接口", "new": "客户"}],
    }
    out = _write(kb, [again])
    assert out["ok"] is False and out["code"] == "not_ready"
    assert out["reason"] == readiness.GENERIC_NOT_READY_REASON
    assert str(kb.settings.maint_dir) not in out["reason"] and str(kb.repo) not in out["reason"]

    # 这次非 admin 调用已经把缓存纠正回「未就绪」（engine.land 发现脏了会自己
    # mark_not_ready）——admin 这一次多半会在 write() 自己那次预检就拿到真实原因，不一定
    # 还会走到 engine.land；两条路对 admin 来说都不该遮，只要求看到真实文本。
    admin_out = _write(kb, [again], viewer=BOSS)
    assert admin_out["ok"] is False
    assert "工作树不干净" in admin_out["reason"]
    assert "自己的克隆" in admin_out["reason"]


def test_a_push_failure_note_is_masked_for_non_admins(kb, monkeypatch):
    """land() 成功但推送失败时，``note`` 会夹带 git stderr /「内容已在服务端生效」这类细节。
    非 admin 只该看到「还没推上去，稍后重推」，不是原始的 git 报错。"""
    from canon.writeback import engine

    fake = engine.Landed(
        ok=True,
        code="landed",
        commit="deadbeefcafe",
        pushed=False,
        files=(engine.LandedFile("program/apis/crm/crm-Customer.md", "crm-Customer", "edit", "abc123"),),
        reason="推送失败（远端拒绝了 C:\\srv\\canon.git 的证书）：内容已在服务端生效，稍后自动重推",
    )
    monkeypatch.setattr(engine, "land", lambda *a, **kw: fake)
    out = _write(kb, [_edit(kb)])
    assert out["ok"] is True
    assert out["note"] == "已落库；推送还没成功，稍后会自动重推"
    assert out["push_paused"] is False
    assert "C:\\srv" not in json.dumps(out, ensure_ascii=False)

    admin_out = _write(kb, [_edit(kb)], viewer=BOSS)
    assert admin_out["note"] == fake.reason


def test_a_push_paused_note_keeps_its_marker_but_hides_detail_for_non_admins(kb, monkeypatch):
    """「推送暂停：」是个特殊前缀（等管理员跑 repair）——非 admin 仍该知道「暂停」这件事，
    只是看不到后面带路径/提交者邮箱的细节。"""
    from canon.writeback import engine

    fake = engine.Landed(
        ok=True,
        code="landed",
        commit="deadbeefcafe",
        pushed=False,
        push_paused=True,
        files=(),
        reason=(
            "推送暂停：工作副本里有 2 个不是站内落库做的未推送提交（或 merge 提交），"
            "不能自动 rebase；请管理员运行 canon writeback repair"
        ),
    )
    monkeypatch.setattr(engine, "land", lambda *a, **kw: fake)
    out = _write(kb, [_edit(kb)])
    assert out["note"] == "推送暂停：内容已在服务端生效，等管理员处理"
    # Review Focus 4：非 admin 的 note 被遮成通用句，结构化的 push_paused 必须还在
    assert out["push_paused"] is True

    admin_out = _write(kb, [_edit(kb)], viewer=BOSS)
    assert admin_out["note"] == fake.reason
    assert admin_out["push_paused"] is True


def test_a_pushed_but_unrelated_note_does_not_contradict_pushed_true(kb, monkeypatch):
    """triage 第 214 行：``pushed=True`` 时，note 说的不是推送（读 HEAD 失败、重建索引失败
    这类别的后续步骤），遮罩不能沿用「推送还没成功，稍后会自动重推」那句话——那和
    ``pushed=True`` 自相矛盾。"""
    from canon.writeback import engine

    fake = engine.Landed(
        ok=True,
        code="landed",
        commit="deadbeefcafe",
        pushed=True,
        files=(engine.LandedFile("program/apis/crm/crm-Customer.md", "crm-Customer", "edit", "abc123"),),
        reason="已落库，但读取新提交的 HEAD 失败，请管理员核查工作副本：C:\\srv\\canon",
    )
    monkeypatch.setattr(engine, "land", lambda *a, **kw: fake)
    out = _write(kb, [_edit(kb)])
    assert out["ok"] is True
    assert out["note"] == "已落库；有一处后续步骤没完成，管理员会处理"
    assert "推送还没成功" not in out["note"]
    assert "push_paused" not in out, "pushed=True 时不出现这个键"
    assert "C:\\srv" not in json.dumps(out, ensure_ascii=False)

    admin_out = _write(kb, [_edit(kb)], viewer=BOSS)
    assert admin_out["note"] == fake.reason


# ── fix round 1(f)：非字符串 message ────────────────────────────


def test_a_non_string_message_is_rejected_not_crashed(kb):
    out = _write(kb, [_edit(kb)], message=12345)
    assert out["ok"] is False
    assert out["errors"][0]["index"] == 0
    assert "字符串" in out["errors"][0]["message"]


# ── replacements 里缺 new 不能被当成删除 ──────────


def test_a_typod_new_key_is_rejected_not_silently_treated_as_a_deletion(kb):
    """{"old": "...", "neww": "typo"}（键名打错）曾经被 rep.get("new", "") 悄悄当成
    new=""，把命中的文字静默删掉再推送。现在必须整组拒绝，一个字节都不许落盘。"""
    head = head_sha(kb.repo)
    out = _write(
        kb,
        [
            {
                "op": "edit",
                "basename": "crm-Customer",
                "base_version": _v(kb),
                "replacements": [{"old": "# crm · CustomerController", "neww": "typo"}],
            }
        ],
    )
    assert out["ok"] is False
    assert "new" in json.dumps(out, ensure_ascii=False)
    assert head_sha(kb.repo) == head


@pytest.mark.parametrize(
    "changes,word",
    [
        ([], "1 到 20 项"),
        ([{"op": "create", "directory": "llm/services", "filename": f"x{i}", "content": "# x\n"} for i in range(21)], "最多 20 项"),
        ([{"op": "delete", "basename": "crm-Customer"}], "propose_edit"),
        ([{"op": "rename"}], "edit 或 create"),
        ([{"op": "edit", "basename": "crm-Customer", "content": "x"}], "base_version"),
        ([{"op": "edit", "basename": "crm-Customer", "base_version": "x", "content": "a", "replacements": [{"old": "a", "new": "b"}]}], "二选一"),
        ([{"op": "edit", "basename": "crm-Customer", "base_version": "x", "replacements": [{"old": "a", "new": "b"}] * 51}], "至多 50 条"),
        ([{"op": "edit", "basename": "根本没有这篇", "base_version": "x", "content": "a"}], "不存在"),
        ([{"op": "create", "directory": "llm/services", "filename": "x"}], "content"),
        (["不是对象"], "对象"),
    ],
)
def test_malformed_changesets_are_refused_whole(kb, changes, word):
    head = head_sha(kb.repo)
    out = _write(kb, changes)
    assert out["ok"] is False
    assert out["code"] == "invalid"
    assert word in json.dumps(out, ensure_ascii=False)
    assert head_sha(kb.repo) == head


def test_a_message_is_required(kb):
    out = _write(kb, [_edit(kb)], message="   ")
    assert out["ok"] is False and "message" in out["reason"]


def test_an_invisible_document_is_simply_not_there(kb):
    """看不见的文档和不存在说同一句话——不在硬墙上开存在性探测口。"""
    narrow = viewer_for("petra", ["product"], write_allowed=True, write_rules={"product": (("business_documentation", True),)})
    out = _write(kb, [{"op": "edit", "basename": "crm-Customer", "base_version": "x", "content": "a"}], viewer=narrow)
    assert "不存在，或不在你的可见范围内" in json.dumps(out, ensure_ascii=False)


@pytest.mark.parametrize(
    "directory,filename,word",
    [
        ("../..", "x.md", "不许出现"),
        ("C:/Windows", "x.md", "不合法"),
        (".git", "config.md", "以 . 开头"),
        ("sensitive", "口令.md", "sensitive"),
        ("common", "机密.md", "没有写权限"),
        ("program/apis/crm", "a/b.md", "分隔符"),
    ],
)
def test_write_kb_refuses_paths_before_touching_the_disk(kb, directory, filename, word):
    commit_file(kb.repo, "common/机密.md", "# 机密\n", push=True)
    out = _write(kb, [{"op": "create", "directory": directory, "filename": filename, "content": API_FM}])
    blob = json.dumps(out, ensure_ascii=False)
    assert out["ok"] is False and word in blob, blob
    assert "已经有文件" not in blob, "看不见的目录里有没有文件，连「已存在」都不能说"
    if word == "没有写权限":
        assert out["code"] == "rejected"
        assert any(e.get("code") == "no_write_grant" for e in out["errors"]), out


# ── fix round 1 minors ───────────────────────────────────────────


def test_a_todo_is_closed_even_when_the_first_line_of_the_message_is_very_long(kb):
    """message 第一行会当作修复备注，备注的上限比 message 小：截断，不能落库之后才报错。"""
    create_user(kb.conn, "zhangsan", "pw-123456", roles=["qa"])
    set_role_write_scopes(kb.conn, "dev", [("program", True)])
    c = contributions.submit(
        kb.conn, kb.settings, viewer_from_db(kb.conn, "zhangsan"),
        type="error", description="标题少了中文名", basename="crm-Customer",
    )
    lisi = viewer_from_db(kb.conn, "lisi", write_allowed=True)
    contributions.send_to_todo(kb.conn, kb.settings, lisi, c.id)
    out = _write(kb, [_edit(kb)], viewer=lisi, message="改" * (contributions.DESCRIPTION_MAX + 400), todo_id=c.id)
    assert out["ok"] is True and out["todo"] == {"id": c.id, "status": "fixed"}
    assert contributions.get(kb.conn, c.id).commit_sha == head_sha(kb.repo)


def test_create_refuses_an_uppercase_md_suffix(kb):
    """minor 1：原来按 ``name.lower().endswith(".md")`` 判「要不要补后缀」——``Upper.MD``
    的小写形式也以 .md 结尾，于是被当成「已经有后缀了」，真实文件名的大小写原样落盘；
    增量重建索引用的 pathspec 是大小写敏感的 ``*.md``，这种文件永远进不了索引。"""
    head = head_sha(kb.repo)
    out = _write(kb, [{"op": "create", "directory": "llm/services", "filename": "Upper.MD", "content": API_FM}])
    blob = json.dumps(out, ensure_ascii=False)
    assert out["ok"] is False and "小写" in blob, blob
    assert head_sha(kb.repo) == head


def test_no_grant_short_circuits_before_any_readiness_check(kb, monkeypatch):
    """minor 2：can_write_somewhere 的 NO_GRANT 判要在 readiness.state 之前——没有任何
    写权限的 token 不该连带触发一次就绪刷新（缓存过期时那要拿写锁、跑 git status /
    push --dry-run）。用一个 spy 钉死：readiness.state 对这种 token 一次都不会被调用。"""
    calls = []
    monkeypatch.setattr(
        readiness,
        "state",
        lambda *a, **kw: calls.append((a, kw)) or {"enabled": True, "ready": True, "reason": None},
    )
    narrow = viewer_for("petra", ["product"], write_allowed=True, write_rules={"product": (("llm", True),)})
    out = _write(kb, [_edit(kb)], viewer=narrow)
    assert out["ok"] is False and out["reason"] == direct.NO_GRANT
    assert out["code"] == "no_write_grant"
    assert calls == [], "没有写权限的 token 不该触发 readiness.state"


def test_sources_must_be_a_list_or_none(kb):
    """minor 3：``sources=5`` 这类非法类型不能让 normalize_evidence 替我们抛 TypeError
    （``5 or []`` 短路成 5，for 循环直接迭代一个整数）——必须回可读的拒绝。"""
    head = head_sha(kb.repo)
    out = _write(kb, [_edit(kb)], sources=5)
    assert out["ok"] is False
    assert "sources" in json.dumps(out, ensure_ascii=False)
    assert head_sha(kb.repo) == head


@pytest.mark.parametrize("directory", ["/etc", "\\\\server\\share", "/"])
def test_create_refuses_a_directory_with_a_leading_slash_or_unc(kb, directory):
    """minor 4：normalize_dir 会把开头的 / 或 \\ 悄悄 strip 掉（含 UNC 路径），落点看着像是
    在库里、实际是调用方自己传了个绝对路径——直接拒收，不帮它纠正。"""
    head = head_sha(kb.repo)
    out = _write(kb, [{"op": "create", "directory": directory, "filename": "x.md", "content": API_FM}])
    blob = json.dumps(out, ensure_ascii=False)
    assert out["ok"] is False and "相对目录" in blob, blob
    assert head_sha(kb.repo) == head


def test_message_is_capped_at_16000_chars(kb):
    """minor 5。"""
    head = head_sha(kb.repo)
    out = _write(kb, [_edit(kb)], message="x" * (direct.MAX_MESSAGE_CHARS + 1))
    assert out["ok"] is False
    assert out["errors"][0] == {
        "index": 0,
        "path": None,
        "message": f"message 至多 {direct.MAX_MESSAGE_CHARS} 字符（这次 {direct.MAX_MESSAGE_CHARS + 1} 字符）",
    }
    assert head_sha(kb.repo) == head


def test_sources_is_capped_at_50_items(kb):
    """minor 5。"""
    head = head_sha(kb.repo)
    out = _write(kb, [_edit(kb)], sources=[{"kind": "note", "value": "x"}] * 51)
    assert out["ok"] is False
    assert out["errors"][0]["index"] == 0
    assert "50" in out["errors"][0]["message"]
    assert head_sha(kb.repo) == head


def test_sixty_changesets_an_hour_is_the_ceiling(kb):
    for _ in range(direct.MAX_CHANGESETS_PER_HOUR):
        audit.record(kb.conn, actor="lisi", action="kb_write", detail={})
    out = _write(kb, [_edit(kb)])
    assert out["ok"] is False and "每人每小时" in out["reason"]
    assert out["code"] == "rate_limited"
    later = datetime.datetime.now(CST) + datetime.timedelta(hours=2)
    assert direct.over_rate(kb.conn, "lisi", now=later) is False


def test_write_kb_only_works_on_the_mcp_surface(kb):
    for ctx in (None, ToolContext(surface=toolspec.CHAT)):
        out = tools.write_kb(kb.conn, LISI, message="x", changes=[_edit(kb)], settings=kb.settings, ctx=ctx)
        assert out["ok"] is False and "MCP" in out["reason"]
        assert out["code"] == "invalid", "不是 MCP 面：调用方这一面用错了，不是权限问题"
    with pytest.raises(KeyError):
        tools.call(kb.conn, LISI, "write_kb", kb.settings, ToolContext(surface=toolspec.REST), message="x", changes=[])


def test_whoami_now_advertises_write_kb(kb):
    assert "write_kb" in tools.whoami(kb.conn, LISI, settings=kb.settings)["server"]["features"]


# ── 端到端：MCP ──────────────────────────────────────────────────


def test_a_writable_token_lands_a_changeset_through_mcp(wb_live):
    token = wb_live.account(
        "lisi", ["dev"], display_name="李四", write_rules={"dev": [("program", True)]}, can_write=True
    )
    client = wb_live(public_url=SITE)
    doc = mcp_call(client, token, "get_doc", {"basename": "crm-Customer", "raw": True})
    out = mcp_call(
        client,
        token,
        "write_kb",
        {
            "message": "修正 crm-Customer 的标题\n\n控制器名少了说明",
            "changes": [
                {
                    "op": "edit",
                    "basename": "crm-Customer",
                    "base_version": doc["version"],
                    "replacements": [{"old": "# crm · CustomerController", "new": "# crm · CustomerController（客户）"}],
                }
            ],
            "sources": [{"kind": "source", "value": "acme.crm@3f9c21a src/CustomerController.cs:1"}],
        },
        user_agent="claude-code/2.0.31 (darwin)",
    )
    assert out["ok"] is True and out["pushed"] is True, out
    (f,) = out["files"]
    assert f["url"] == f"{SITE}/doc/crm-Customer"
    assert git(wb_live.origin, "rev-parse", "main").strip() == out["commit"]
    t = parse_trailers(git(wb_live.repo, "log", "-1", "--format=%B"))
    assert t["Change-Type"] == ["direct"]
    assert t["Edited-by"] == ["李四 <lisi@canon.local>"]
    assert t["Agent"] == ["claude-code/2.0.31 (token: lisi-laptop)"]
    assert mcp_call(client, token, "get_doc", {"basename": "crm-Customer"})["version"] == f["version"]

    conn = connect(wb_live.db)
    rows = recent(conn, action="mcp_tool")
    conn.close()
    detail = json.loads(next(r["detail"] for r in rows if '"write_kb"' in r["detail"]))
    assert detail["args"]["changes"] == "<1 项>"
    assert "（客户）" not in json.dumps(detail, ensure_ascii=False), "内容正文不进审计"


STATES = ("只读", "可写", "写回关闭")


@pytest.mark.parametrize("state", STATES)
def test_the_tools_in_each_token_state(wb_live, state):
    """MCP 工具在 token 只读 / 可写 / 写回关闭三种状态下的返回。"""
    token = wb_live.account(
        "lisi", ["dev"], write_rules={"dev": [("program", True)]}, can_write=(state != "只读")
    )
    client = wb_live(writeback_enabled=(state != "写回关闭"))
    doc = mcp_call(client, token, "get_doc", {"basename": "crm-Customer"})
    assert doc["version"], "读三种状态都一样"
    assert mcp_call(client, token, "docs_for_repo", {"repo": "acme.crm"})["docs"]
    me = mcp_call(client, token, "whoami")
    assert me["token"]["can_write"] is (state != "只读")
    assert me["writeback"]["enabled"] is (state != "写回关闭")
    out = mcp_call(
        client,
        token,
        "write_kb",
        {
            "message": "试一笔",
            "changes": [
                {
                    "op": "edit",
                    "basename": "crm-Customer",
                    "base_version": doc["version"],
                    "replacements": [{"old": "## service CrmSrv", "new": "## service CrmSrv（客户）"}],
                }
            ],
        },
    )
    if state == "可写":
        assert out["ok"] is True, out
    elif state == "只读":
        assert out["ok"] is False and "只读" in out["reason"]
        assert out["code"] == "read_only_token"
    else:
        # 开关关着时 write_kb 根本走不到 direct.write：tools.call 分发口先抛带 code 的 ValueError(WRITEBACK_OFF)，
        # 由 mcp_server 的兜底 catch 转成结果
        assert out == {"ok": False, "code": "writeback_off", "reason": WRITEBACK_OFF}


def test_write_kb_is_not_reachable_over_the_rest_mirror(wb_live):
    token = wb_live.account("boss", ["admin"], can_write=True)
    client = wb_live()
    assert client.post("/api/session", json={"username": "boss", "password": "pw-123456"}).status_code == 200
    head = head_sha(wb_live.repo)
    body = {
        "message": "试",
        "changes": [{"op": "create", "directory": "llm/services", "filename": "x", "content": "# x\n"}],
    }
    assert client.post("/api/tools/write_kb", json=body).status_code == 404, "带 cookie 的写路径不许存在"
    bearer = wb_live().post("/api/tools/write_kb", json=body, headers={"Authorization": f"Bearer {token}"})
    assert bearer.status_code == 404
    assert "write_kb" not in client.get("/api/tools").json()["tools"]
    assert head_sha(wb_live.repo) == head
