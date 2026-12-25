"""审核台的落库：采纳草稿、编辑后采纳、网页修复、详情。真 git + bare 远端。"""

from __future__ import annotations

import dataclasses
import json

import pytest

from conftest import commit_file, git, parse_trailers
from canon.core.config import LlmSettings
from canon.core.version import content_version
from canon.identity.access import set_role_write_scopes, viewer_from_db
from canon.identity.users import create_user
from canon.indexing.gitsync import head_sha
from canon.writeback import contributions as C
from canon.writeback import drafts, review
from canon.writeback.sync import sync

LLM = LlmSettings(provider="openai", base_url=None, api_key="sk-test", model="fake-model")
API = "program/apis/crm/crm-Customer.md"
OLD = "# crm · CustomerController"
NEW = "# crm · CustomerController（客户接口）"
SITE = "https://kb.example.com"
CONTRACT = {
    "id", "created_at", "updated_at", "author", "channel", "agent_name", "type", "target_basename",
    "target_dir", "target_exists", "quote", "quote_section", "quote_found", "description", "suggestion",
    "evidence_refs", "base_version", "status", "triage_status", "triage", "draft_diff", "draft_content",
    "draft_base_version", "draft_stale", "reviewed_by", "reviewed_at", "review_note", "claimed_by",
    "claimed_at", "claim_expires_at", "resolved_by", "resolved_at", "commit_sha", "reopen_count",
    "bot_id", "reporter_id", "reporter_name", "events", "actions",
}


@pytest.fixture
def kb(wb):
    for name, roles, display in (
        ("zhangsan", ["qa"], "张三"),
        ("lisi", ["dev"], "李四"),
        ("wangwu", ["dev"], "王五"),
        ("qian", ["qa"], "钱七"),
        ("boss", ["admin"], "老板"),
    ):
        create_user(wb.conn, name, "pw-123456", roles=roles, display_name=display)
    set_role_write_scopes(wb.conn, "dev", [("program", True), ("business_documentation", True)])
    return wb


def V(kb, name, *, write=True):
    return viewer_from_db(kb.conn, name, write_allowed=write)


def _submit(kb, **kw):
    args = {"type": "error", "description": "标题少了中文名", "basename": "crm-Customer", "quote": OLD}
    args.update(kw)
    return C.submit(kb.conn, kb.settings, V(kb, "zhangsan"), **args)


def _version(kb, rel=API):
    return content_version((kb.repo / rel).read_bytes())


def _draft(kb, c, pairs=((OLD, NEW),), *, model="fake-model"):
    result = {
        "route": "text",
        "summary": "标题缺中文名",
        "located": {"basename": "crm-Customer", "section": None, "excerpt": OLD},
        "reasoning": "纯文字补充",
        "duplicate_of": None,
        "draft": {"replacements": [{"old": o, "new": n} for o, n in pairs]},
        "suggested_location": None,
        "confidence": "high",
        "base_version": _version(kb),
        "gate_report": [],
        "warnings": [],
        "refs": ["crm-Customer"],
        "model": model,
        "steps": 2,
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        "error": None,
    }
    kb.conn.execute(
        "UPDATE contribution SET triage_status = 'done', triage_result = ? WHERE id = ?",
        (json.dumps(result, ensure_ascii=False), c.id),
    )
    return C.get(kb.conn, c.id)


def _trailers(kb):
    return parse_trailers(git(kb.repo, "log", "-1", "--format=%B"))


def _origin(kb):
    return git(kb.origin, "rev-parse", "main").strip()


# ── 采纳草稿 ─────────────────────────────────────────────────────


def test_adopting_a_draft_lands_one_signed_commit(kb):
    c = _draft(kb, _submit(kb))
    before = (kb.repo / API).read_bytes()
    out = review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id, site=SITE)
    assert out["ok"] is True and out["pushed"] is True, out
    (f,) = out["files"]
    assert (f["path"], f["url"]) == (API, f"{SITE}/doc/crm-Customer")
    assert out["contribution"] == {"id": c.id, "status": "landed"}
    assert _origin(kb) == out["commit"]

    raw = (kb.repo / API).read_bytes()
    # 夹具复制的是工作树：Windows 上 autocrlf 检出是 CRLF、Linux 上是 LF——断言「换行与落库前一致」
    assert NEW.encode("utf-8") in raw and (b"\r\n" in raw) == (b"\r\n" in before), "换行风格照旧"
    subject = git(kb.repo, "log", "-1", "--format=%s").strip()
    assert subject == f"kb: 修正 crm-Customer：标题缺中文名（贡献 #{c.id}）"
    assert _trailers(kb) == {
        "Change-Type": ["contribution"],
        "Contribution": [str(c.id)],
        "Reported-by": ["张三 <zhangsan@canon.local>"],
        "Reviewed-by": ["李四 <lisi@canon.local>"],
        "Edited-by": ["李四 <lisi@canon.local>"],
        "Agent": ["canon-triage (fake-model)"],
    }
    assert git(kb.repo, "log", "-1", "--format=%an|%cn").strip() == "李四|Canon Bot"
    got = C.get(kb.conn, c.id)
    assert (got.status, got.commit_sha, got.reviewed_by, got.author_seen) == ("landed", out["commit"], "lisi", False)


def test_a_stale_draft_is_a_409_and_writes_nothing(kb):
    c = _draft(kb, _submit(kb))
    text = (kb.repo / API).read_text(encoding="utf-8")
    commit_file(kb.repo, API, text.replace("## service CrmSrv", "## service CrmSrv（别人改的）"), push=True)
    head = head_sha(kb.repo)
    # 索引还没跟上时由引擎在锁里比出来（LandingFailed），跟上了由采纳前的预检拦（Conflict）——都是 409
    with pytest.raises(C.ContributionError) as exc:
        review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert exc.value.code == 409 and str(exc.value) == review.STALE_DRAFT
    assert head_sha(kb.repo) == head and C.get(kb.conn, c.id).status == "pending"
    sync(kb.conn, kb.settings)
    with pytest.raises(C.Conflict) as again:
        review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert str(again.value) == review.STALE_DRAFT
    assert again.value.kind == "stale_draft" and again.value.code == 409


def test_adopting_without_content_needs_a_draft(kb):
    c = _submit(kb)
    with pytest.raises(C.Invalid) as exc:
        review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert exc.value.code == 422 and str(exc.value) == review.NO_DRAFT
    assert exc.value.kind == "no_draft"


def test_a_not_ready_reason_is_masked_for_non_admin_reviewers(kb, monkeypatch):
    """not_ready 的原文带服务器路径——非 admin 只看通用话术，admin 看原文。"""
    from canon.writeback import engine, readiness

    def land(*args, **kwargs):
        return engine.Landed(ok=False, code="not_ready", reason="C:\\srv\\canon 不是 git 仓库的根")

    monkeypatch.setattr(engine, "land", land)
    c = _draft(kb, _submit(kb))
    with pytest.raises(review.LandingFailed) as exc:
        review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert str(exc.value) == readiness.GENERIC_NOT_READY_REASON
    d = _draft(kb, _submit(kb))
    with pytest.raises(review.LandingFailed) as boss_case:
        review.adopt(kb.conn, kb.settings, V(kb, "boss"), d.id)
    assert str(boss_case.value) == "C:\\srv\\canon 不是 git 仓库的根"
    assert C.get(kb.conn, c.id).claimed_by is None, "落库没成，占位还回去了"


# ── 编辑后采纳 ───────────────────────────────────────────────────


def test_editing_the_draft_before_adopting_marks_it(kb):
    c = _draft(kb, _submit(kb))
    st = drafts.state(kb.settings, c, API)
    edited = st.content.replace(NEW, "# crm · CustomerController（客户）")
    out = review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id, content=edited, base_version=st.base_version, note="改短一点")
    assert out["ok"] is True, out
    assert "（客户）".encode("utf-8") in (kb.repo / API).read_bytes()
    t = _trailers(kb)
    assert t["Draft-Edited"] == ["true"] and t["Agent"] == ["canon-triage (fake-model)"]
    assert "改短一点" in git(kb.repo, "log", "-1", "--format=%b"), "正文取审核备注"
    assert C.events(kb.conn, c.id)[-1]["detail"]["draft_edited"] is True


def test_without_a_draft_the_reviewer_edits_from_the_raw_text(kb):
    c = _submit(kb)
    raw = (kb.repo / API).read_bytes()
    text = drafts.as_text(raw).replace(OLD, NEW)
    out = review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id, content=text, base_version=content_version(raw))
    assert out["ok"] is True, out
    t = _trailers(kb)
    assert "Agent" not in t and "Draft-Edited" not in t, "不是从草稿起手的，不记预处理"
    assert t["Edited-by"] == ["李四 <lisi@canon.local>"]


def test_an_edited_adoption_on_an_old_version_is_a_409(kb):
    c = _submit(kb)
    with pytest.raises(review.LandingFailed) as exc:
        review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id, content="# x\n", base_version="0" * 16)
    assert exc.value.code == 409 and str(exc.value) == review.STALE_EDIT
    assert exc.value.payload["conflicts"][0]["expected"] == "0" * 16


def test_an_edit_that_breaks_a_gate_is_a_422_with_the_report(kb):
    c = _submit(kb)
    raw = (kb.repo / API).read_bytes()
    text = drafts.as_text(raw).replace("controller: CustomerController\n", "")
    with pytest.raises(review.LandingFailed) as exc:
        review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id, content=text, base_version=content_version(raw))
    assert exc.value.code == 422
    gates = [r["gate"] for rep in exc.value.payload["gate_report"] for r in rep["results"] if not r["ok"] and r["level"] == "error"]
    assert gates == ["frontmatter_fields"]
    assert C.get(kb.conn, c.id).status == "pending"


def test_editing_needs_a_version(kb):
    c = _submit(kb)
    with pytest.raises(C.Invalid):
        review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id, content="# x\n")


# ── 谁能采纳 ─────────────────────────────────────────────────────


def test_only_a_reviewer_with_a_writable_identity_adopts(kb):
    c = _draft(kb, _submit(kb))
    with pytest.raises(C.Forbidden) as stranger:
        review.adopt(kb.conn, kb.settings, V(kb, "zhangsan"), c.id)
    assert stranger.value.kind == "not_reviewer"
    with pytest.raises(C.Forbidden) as exc:
        review.adopt(kb.conn, kb.settings, V(kb, "lisi", write=False), c.id)
    assert str(exc.value) == C.READ_ONLY_REVIEW and exc.value.kind == "read_only_token"
    with pytest.raises(C.NotFound):
        review.adopt(kb.conn, kb.settings, V(kb, "qian"), c.id)
    with pytest.raises(C.NotFound):
        review.adopt(kb.conn, kb.settings, V(kb, "qian", write=False), c.id)


def _raw_edit(kb):
    raw = (kb.repo / API).read_bytes()
    return drafts.as_text(raw).replace(OLD, NEW), content_version(raw)


#: 采纳 / 编辑后采纳 / 修复（其余动作在 test_contributions 的同名测试里）。每个都给一个「可写就会成功」的输入
LANDING_ACTIONS = {
    "adopt": ("pending", lambda kb, v, cid: review.adopt(kb.conn, kb.settings, v, cid)),
    "adopt_with_edits": (
        "pending",
        lambda kb, v, cid: review.adopt(kb.conn, kb.settings, v, cid, content=_raw_edit(kb)[0], base_version=_raw_edit(kb)[1]),
    ),
    "fix": (
        "todo",
        lambda kb, v, cid: review.fix(kb.conn, kb.settings, v, cid, content=_raw_edit(kb)[0], base_version=_raw_edit(kb)[1]),
    ),
}


@pytest.mark.parametrize("who", ["lisi", "boss"])
@pytest.mark.parametrize("action", sorted(LANDING_ACTIONS))
def test_a_read_only_token_lands_nothing_and_claims_nothing(kb, action, who):
    """审核与待修复都是写。只读 token（admin 也一样）在任何状态变化之前 403。"""
    state, do = LANDING_ACTIONS[action]
    c = _draft(kb, _submit(kb))
    if state == "todo":
        c = C.send_to_todo(kb.conn, kb.settings, V(kb, "wangwu"), c.id)
    head, origin = head_sha(kb.repo), _origin(kb)
    row, events = C.get(kb.conn, c.id), C.events(kb.conn, c.id)
    with pytest.raises(C.Forbidden) as exc:
        do(kb, V(kb, who, write=False), c.id)
    assert (exc.value.code, str(exc.value)) == (403, C.READ_ONLY_REVIEW)
    assert (head_sha(kb.repo), _origin(kb)) == (head, origin), "一个 commit 都没有"
    assert (C.get(kb.conn, c.id), C.events(kb.conn, c.id)) == (row, events), "没有自动认领、没有状态变化"
    out = do(kb, V(kb, who), c.id)
    assert out["ok"] is True, "同一个人换成网页会话 / 可写 token 就能做"


def test_a_writer_cannot_adopt_their_own_contribution(kb):
    """有写权限的提交人也不能审自己提的（admin 除外）。"""
    own = C.submit(
        kb.conn, kb.settings, V(kb, "lisi"), type="error", description="自己发现的", basename="crm-Customer", quote=OLD
    )
    c = _draft(kb, own)
    with pytest.raises(C.Forbidden) as exc:
        review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert "不能审自己提交的" in str(exc.value) and exc.value.kind == "not_reviewer"
    assert review.adopt(kb.conn, kb.settings, V(kb, "wangwu"), c.id)["ok"] is True


def test_adopting_after_someone_else_rejected_writes_nothing(kb):
    c = _draft(kb, _submit(kb))
    C.reject(kb.conn, V(kb, "wangwu"), c.id, "库里是对的")
    head = head_sha(kb.repo)
    with pytest.raises(C.Conflict):
        review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert head_sha(kb.repo) == head


def test_a_reject_or_withdraw_while_the_adoption_is_landing_waits_its_turn(kb, monkeypatch):
    """Review Focus 第一条：采纳**落库进行中**另一位审核人驳回 / 转待修复、提交人撤回——都拿 409
    「另一位审核人正在采纳」，落库照常、标 landed，不会「commit 推上去了、记录却是驳回」。"""
    from canon.writeback import engine

    c = _draft(kb, _submit(kb))
    real, seen, kinds = engine.land, {}, {}

    def land(*args, **kwargs):
        for name, act in (
            ("reject", lambda: C.reject(kb.conn, V(kb, "wangwu"), c.id, "库里是对的")),
            ("todo", lambda: C.send_to_todo(kb.conn, kb.settings, V(kb, "wangwu"), c.id)),
            ("withdraw", lambda: C.withdraw(kb.conn, V(kb, "zhangsan"), c.id)),
        ):
            with pytest.raises(C.Conflict) as exc:
                act()
            seen[name] = str(exc.value)
            kinds[name] = exc.value.kind
        return real(*args, **kwargs)

    monkeypatch.setattr(engine, "land", land)
    out = review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert out["ok"] is True and set(seen) == {"reject", "todo", "withdraw"}
    assert set(seen.values()) == {C.LANDING_BUSY}, seen
    assert set(kinds.values()) == {"landing_busy"}, kinds
    got = C.get(kb.conn, c.id)
    assert (got.status, got.claimed_by) == ("landed", None), "落完占位清空"


def _land_as_push_paused(monkeypatch):
    """真落库，再把结果改写成「没推上去、推送暂停」——验的是序列化出口，不是 git。"""
    from canon.writeback import engine

    real = engine.land
    monkeypatch.setattr(
        engine, "land", lambda *a, **kw: dataclasses.replace(real(*a, **kw), pushed=False, push_paused=True)
    )


def test_an_unpushed_adoption_does_not_carry_write_kbs_push_paused_key(kb, monkeypatch):
    """``push_paused`` 是 write_kb 的结构化字段，只在 ``direct.write`` 出口补；审核台（adopt，Web API 与
    MCP review_contribution 共用）的响应体不变——哪怕引擎报了「推送暂停」，也不多出这个键。"""
    _land_as_push_paused(monkeypatch)
    out = review.adopt(kb.conn, kb.settings, V(kb, "lisi"), _draft(kb, _submit(kb)).id, site=SITE)
    assert out["ok"] is True and out["pushed"] is False, out
    assert "push_paused" not in out


def test_an_unpushed_web_fix_does_not_carry_write_kbs_push_paused_key(kb, monkeypatch):
    _land_as_push_paused(monkeypatch)
    c = C.send_to_todo(kb.conn, kb.settings, V(kb, "wangwu"), _submit(kb).id, note="对一下源码")
    raw = (kb.repo / API).read_bytes()
    text = drafts.as_text(raw).replace(OLD, NEW)
    out = review.fix(kb.conn, kb.settings, V(kb, "lisi"), c.id, content=text, base_version=content_version(raw), site=SITE)
    assert out["ok"] is True and out["pushed"] is False, out
    assert "push_paused" not in out


def test_a_failed_adoption_gives_the_contribution_back(kb):
    c = _draft(kb, _submit(kb))
    text = (kb.repo / API).read_text(encoding="utf-8")
    commit_file(kb.repo, API, text.replace("## service CrmSrv", "## service X"), push=True)  # 索引没跟上：引擎在锁里比出冲突
    with pytest.raises(review.LandingFailed):
        review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert C.get(kb.conn, c.id).claimed_by is None, "占位还回去了"
    assert C.reject(kb.conn, V(kb, "wangwu"), c.id, "草稿过期了").status == "rejected"


def test_an_overlong_note_is_refused_before_anything_lands(kb):
    """先落库再报「备注太长」的话，文档改了、贡献却还挂着。"""
    head, long = head_sha(kb.repo), "长" * (C.DESCRIPTION_MAX + 1)
    c = _draft(kb, _submit(kb))
    with pytest.raises(C.Invalid, match="采纳备注"):
        review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id, note=long)
    assert C.get(kb.conn, c.id) == c, "没占位，状态也没动"
    todo = C.send_to_todo(kb.conn, kb.settings, V(kb, "wangwu"), _submit(kb).id)
    raw = (kb.repo / API).read_bytes()
    text = drafts.as_text(raw).replace(OLD, NEW)
    with pytest.raises(C.Invalid, match="修复备注"):
        review.fix(
            kb.conn, kb.settings, V(kb, "lisi"), todo.id, content=text, base_version=content_version(raw), note=long
        )
    assert C.get(kb.conn, todo.id) == todo, "没有自动认领"
    assert head_sha(kb.repo) == head


# ── 目标文档挪了 / 改名了 ────────────────────────────────────────


def _move(kb, new):
    (kb.repo / new).parent.mkdir(parents=True, exist_ok=True)
    git(kb.repo, "mv", API, new)
    git(kb.repo, "commit", "-qm", "挪一下")
    git(kb.repo, "push", "-q", "origin", "HEAD")
    sync(kb.conn, kb.settings)


def test_a_target_that_only_moved_is_still_adoptable(kb):
    c = _draft(kb, _submit(kb))
    _move(kb, "program/apis/member/crm-Customer.md")
    out = review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert out["ok"] is True and out["files"][0]["path"] == "program/apis/member/crm-Customer.md"
    assert NEW.encode("utf-8") in (kb.repo / "program/apis/member/crm-Customer.md").read_bytes()


def test_a_renamed_target_cannot_be_adopted(kb):
    c = _draft(kb, _submit(kb))
    _move(kb, "program/apis/crm/crm-CustomerApi.md")
    assert review.detail(kb.conn, kb.settings, V(kb, "lisi"), c.id)["target_exists"] is False
    with pytest.raises(C.Conflict) as exc:
        review.adopt(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert str(exc.value) == review.TARGET_GONE and exc.value.kind == "target_gone"


# ── 网页修复 ─────────────────────────────────────────────────────


def test_fixing_from_the_web_editor(kb):
    c = C.send_to_todo(kb.conn, kb.settings, V(kb, "wangwu"), _submit(kb).id, note="对一下源码")
    raw = (kb.repo / API).read_bytes()
    text = drafts.as_text(raw).replace(OLD, NEW)
    out = review.fix(kb.conn, kb.settings, V(kb, "lisi"), c.id, content=text, base_version=content_version(raw), site=SITE)
    assert out["ok"] is True and out["contribution"] == {"id": c.id, "status": "fixed"}
    got = C.get(kb.conn, c.id)
    assert (got.status, got.claimed_by, got.resolved_by) == ("fixed", "lisi", "lisi"), "未认领时修复即自动认领"
    assert [e["action"] for e in C.events(kb.conn, c.id)][-2:] == ["claim", "fix"]
    t = _trailers(kb)
    assert t["Change-Type"] == ["contribution"] and t["Contribution"] == [str(c.id)]
    assert t["Reported-by"] == ["张三 <zhangsan@canon.local>"]
    assert t["Reviewed-by"] == ["王五 <wangwu@canon.local>"], "转待修复的人批过问题本身"
    assert t["Edited-by"] == ["李四 <lisi@canon.local>"]
    assert git(kb.repo, "log", "-1", "--format=%an").strip() == "李四"


def test_fixing_someone_elses_claim_is_refused(kb):
    c = C.send_to_todo(kb.conn, kb.settings, V(kb, "wangwu"), _submit(kb).id, claim=True)
    raw = (kb.repo / API).read_bytes()
    with pytest.raises(C.Conflict) as exc:
        review.fix(kb.conn, kb.settings, V(kb, "lisi"), c.id, content="# x\n", base_version=content_version(raw))
    assert "已被 wangwu 认领" in str(exc.value) and exc.value.kind == "claimed_by_other"


def test_fixing_without_write_access_to_the_directory_is_refused(kb):
    c = C.send_to_todo(kb.conn, kb.settings, V(kb, "wangwu"), _submit(kb).id)
    raw = (kb.repo / API).read_bytes()
    with pytest.raises(C.Forbidden) as exc:
        review.fix(kb.conn, kb.settings, V(kb, "zhangsan"), c.id, content="# x\n", base_version=content_version(raw))
    assert str(exc.value) == C.NO_WRITE_GRANT and exc.value.kind == "no_write_grant" and exc.value.code == 403


def test_a_fix_on_an_old_version_is_a_409(kb):
    c = C.send_to_todo(kb.conn, kb.settings, V(kb, "wangwu"), _submit(kb).id)
    with pytest.raises(review.LandingFailed) as exc:
        review.fix(kb.conn, kb.settings, V(kb, "lisi"), c.id, content="# x\n", base_version="0" * 16)
    assert exc.value.code == 409 and str(exc.value) == review.STALE_EDIT


def test_a_fix_needs_a_target_document(kb):
    c = _submit(kb, type="missing", basename=None, quote=None, directory="program/apis/crm")
    C.send_to_todo(kb.conn, kb.settings, V(kb, "wangwu"), c.id)
    with pytest.raises(C.Conflict) as exc:
        review.fix(kb.conn, kb.settings, V(kb, "lisi"), c.id, content="# x\n", base_version="x")
    assert "write_kb" in str(exc.value)


# ── 详情 ─────────────────────────────────────────────────────────


def test_the_detail_has_exactly_the_contract_fields(kb):
    c = _draft(kb, _submit(kb))
    out = review.detail(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert set(out) == CONTRACT
    assert out["target_exists"] is True and out["evidence_refs"] == []


def test_the_detail_shows_the_draft_against_the_current_version(kb):
    llm = dataclasses.replace(kb.settings, llm=LLM, triage_enabled=True)
    c = _draft(kb, _submit(kb))
    out = review.detail(kb.conn, llm, V(kb, "lisi"), c.id)
    assert out["draft_stale"] is False and NEW in out["draft_content"]
    assert f"+{NEW}" in out["draft_diff"]
    assert out["draft_base_version"] == _version(kb)
    report = out["triage"]["gate_report"]
    assert report and report[0]["path"] == API, "草稿的闸门结论按查看人现跑"
    assert out["actions"] == ["adopt", "todo", "reject", "retriage"]
    mcp = review.detail(kb.conn, llm, V(kb, "lisi"), c.id, surface="mcp")
    assert mcp["actions"] == ["adopt", "todo", "reject"], "MCP 上没有重新预处理"


def test_the_detail_offers_no_retriage_while_triage_is_off(kb):
    """只配了模型、没打开 CANON_TRIAGE_ENABLED：审核台不给「重新预处理」。"""
    c = _draft(kb, _submit(kb))
    out = review.detail(kb.conn, dataclasses.replace(kb.settings, llm=LLM), V(kb, "lisi"), c.id)
    assert out["actions"] == ["adopt", "todo", "reject"]


def test_a_stale_draft_in_the_detail(kb):
    c = _draft(kb, _submit(kb))
    text = (kb.repo / API).read_text(encoding="utf-8")
    commit_file(kb.repo, API, text.replace("## service CrmSrv", "## service X"), push=True)
    out = review.detail(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert out["draft_stale"] is True and out["draft_content"] is None
    assert out["triage"]["gate_report"] == []


def test_opening_the_detail_marks_it_seen_for_the_author_only(kb):
    c = C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), _submit(kb).id)
    review.detail(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert C.get(kb.conn, c.id).author_seen is False
    out = review.detail(kb.conn, kb.settings, V(kb, "zhangsan"), c.id)
    assert C.get(kb.conn, c.id).author_seen is True
    assert [e["action"] for e in out["events"]] == ["submit", "triage_skipped", "todo"]


def test_outsiders_get_nothing(kb):
    c = _submit(kb)
    assert review.detail(kb.conn, kb.settings, V(kb, "qian"), c.id) is None
    assert review.detail(kb.conn, kb.settings, V(kb, "lisi"), 9999) is None
