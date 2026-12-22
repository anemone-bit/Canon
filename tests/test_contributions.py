"""贡献对象与状态机：每条边的正反用例、限流、重新打开期限、未读标记。

人物（都在 wb 夹具的库里建号）：
- zhangsan（qa）：提交人。看得见 program，**没有写权限**；
- lisi、wangwu（dev）：program 与 business_documentation 的写权限者 = 审核人；
- qian（qa）：看得见 program，没写权限，也不是提交人——这条贡献对他「不存在」；
- petra（product）：看不见 program/apis；
- boss（admin）。
"""

from __future__ import annotations

import dataclasses
import datetime

import pytest

from canon.core.layout import layout_of
from canon.core.audit import CST, recent
from canon.core.config import LlmSettings
from canon.core.version import content_version
from canon.identity.access import set_role_write_scopes, viewer_from_db
from canon.identity.users import create_user
from canon.writeback import contributions as C

LLM = LlmSettings(provider="openai", base_url=None, api_key="sk-test", model="fake-model")


def _triage_on(kb):
    """配了模型、也打开了预处理开关（CANON_TRIAGE_ENABLED，默认关）。"""
    return dataclasses.replace(kb.settings, llm=LLM, triage_enabled=True)


T0 =datetime.datetime(2026, 10, 1, 9, 0, tzinfo=CST)
API = "program/apis/crm/crm-Customer.md"


@pytest.fixture
def kb(wb):
    for name, roles, display in (
        ("zhangsan", ["qa"], "张三"),
        ("lisi", ["dev"], "李四"),
        ("wangwu", ["dev"], "王五"),
        ("qian", ["qa"], "钱七"),
        ("petra", ["product"], "佩特拉"),
        ("boss", ["admin"], "老板"),
    ):
        create_user(wb.conn, name, "pw-123456", roles=roles, display_name=display)
    set_role_write_scopes(wb.conn, "dev", [("program", True), ("business_documentation", True)])
    return wb


def V(kb, name, *, write=True):
    return viewer_from_db(kb.conn, name, write_allowed=write)


def _submit(kb, who="zhangsan", *, settings=None, now=None, **kw):
    args = {
        "type": "error",
        "description": "标题里的控制器名写错了",
        "basename": "crm-Customer",
        "quote": "# crm · CustomerController",
    }
    args.update(kw)
    return C.submit(kb.conn, settings or kb.settings, V(kb, who), now=now, **args)


def _actions(c_events):
    return [e["action"] for e in c_events]


# ── 提交（— → pending） ────────────────────────────────────────────
def test_submitting_hangs_the_contribution_on_the_document_and_its_version(kb):
    c = _submit(kb)
    assert (c.status, c.author, c.channel, c.type) == ("pending", "zhangsan", "web", "error")
    assert (c.target_basename, c.target_dir) == ("crm-Customer", "program/apis/crm")
    assert c.base_version == content_version((kb.repo / API).read_bytes())
    assert c.quote_found is True
    assert c.author_seen is True and c.reopen_count == 0
    assert c.triage_status == "skipped", "没配模型就跳过预处理"
    assert _actions(C.events(kb.conn, c.id)) == ["submit", "triage_skipped"]
    entry = next(r for r in recent(kb.conn) if r["action"] == "contribution_submit")
    assert '"description_len": 11' in entry["detail"], "说明正文不进审计，只记长度"


def test_switching_triage_on_queues_it(kb):
    c = _submit(kb, settings=_triage_on(kb))
    assert c.triage_status == "queued"
    assert _actions(C.events(kb.conn, c.id)) == ["submit"]


def test_a_model_without_the_triage_switch_skips_it(kb):
    """预处理默认关：只配了模型（站内问答要用）不等于要预处理。"""
    c = _submit(kb, settings=dataclasses.replace(kb.settings, llm=LLM))
    assert c.triage_status == "skipped"
    assert _actions(C.events(kb.conn, c.id)) == ["submit", "triage_skipped"]


def test_a_quote_copied_from_the_rendered_page_still_counts_as_found(kb):
    """页面上选中的是渲染后的文字：反引号、方括号、强调符号都没了，空白也可能变了。"""
    c = _submit(
        kb,
        basename="crm-业务与数据流转",
        quote="示例写法  [[内联里的不算]]。",
    )
    assert c.quote_found is True
    c2 = _submit(kb, basename="crm-业务与数据流转", quote="根本没有这句话")
    assert c2.quote_found is False, "对不上不拒收，只标出来"
    assert c2.status == "pending"


def test_an_invisible_document_is_simply_not_there(kb):
    with pytest.raises(C.NotFound) as exc:
        _submit(kb, who="petra")
    assert "不存在，或不在你的可见范围内" in str(exc.value)
    assert exc.value.code == 404 and exc.value.kind == "not_found"


@pytest.mark.parametrize(
    "overrides,word",
    [
        ({"type": "bug"}, "type 只能是"),
        ({"description": "   "}, "description 必填"),
        ({"description": "长" * 4001}, "说明最多 4000 字"),
        ({"quote": "引" * 2001}, "引文最多 2000 字"),
        ({"suggestion": "建" * 8001}, "建议写法最多 8000 字"),
        ({"quote_section": "节" * 501}, "小节标题最多 500 字"),
        ({"basename": None}, "要指出是哪一篇"),
        ({"type": "missing", "basename": None}, "要给 basename，或者给 directory"),
        ({"type": "missing", "basename": None, "directory": "program/apis/../x"}, ".."),
        ({"type": "missing", "basename": None, "directory": "program/.obsidian"}, "以 . 开头"),
    ],
)
def test_malformed_submissions_are_refused(kb, overrides, word):
    with pytest.raises(C.Invalid) as exc:
        _submit(kb, **overrides)
    assert word in str(exc.value)
    assert exc.value.code == 422 and exc.value.kind == "invalid"
    assert kb.conn.execute("SELECT count(*) FROM contribution").fetchone()[0] == 0


def test_submitting_needs_a_login(kb):
    anonymous = dataclasses.replace(V(kb, "zhangsan"), user_id=None)
    with pytest.raises(C.Forbidden) as exc:
        C.submit(kb.conn, kb.settings, anonymous, type="error", description="x", basename="crm-Customer")
    assert exc.value.code == 403 and exc.value.kind == "unauthenticated"


@pytest.mark.parametrize(
    "make,limit",
    [
        (lambda n: {"description": "对" * n}, C.DESCRIPTION_MAX),
        (lambda n: {"quote": "引" * n}, C.QUOTE_MAX),
        (lambda n: {"suggestion": "改" * n}, C.SUGGESTION_MAX),
        (lambda n: {"quote_section": "节" * n}, C.SECTION_MAX),
    ],
)
def test_the_text_caps_accept_exactly_the_maximum(kb, make, limit):
    """上限是闭区间——恰好等于上限照收，多一个字拒。"""
    assert _submit(kb, **make(limit)).status == "pending"
    with pytest.raises(C.Invalid) as exc:
        _submit(kb, **make(limit + 1))
    assert "最多" in str(exc.value)


@pytest.mark.parametrize("key", ["value", "note"])
def test_each_piece_of_evidence_is_capped(kb, key):
    """证据每一项的 value / note 各 ≤ 2000 字（恰好等于照收，超出拒）。"""

    def evidence(n):
        ref = {"kind": "source", "value": "acme.crm@3f9c", "note": "顺手记的"}
        ref[key] = "证" * n
        return [ref]

    assert _submit(kb, evidence=evidence(C.EVIDENCE_TEXT_MAX)).status == "pending"
    with pytest.raises(C.Invalid) as exc:
        _submit(kb, evidence=evidence(C.EVIDENCE_TEXT_MAX + 1))
    assert "最多" in str(exc.value)


def test_missing_knowledge_can_hang_on_a_directory_you_can_see(kb):
    c = _submit(kb, type="missing", basename=None, quote=None, directory="program/apis/newsvc")
    assert (c.target_basename, c.target_dir, c.base_version) == (None, "program/apis/newsvc", None)
    root = _submit(kb, type="missing", basename=None, quote=None, directory=".")
    assert root.target_dir == "."
    with pytest.raises(C.NotFound):
        _submit(kb, who="petra", type="missing", basename=None, quote=None, directory="program/apis")


def test_local_only_directories_do_not_take_contributions(kb):
    """路径闸门永远拦着的不只 sensitive/——顶层 user/ 本地专用，同样挂不上贡献。"""
    with pytest.raises(C.Invalid) as exc:
        _submit(kb, who="boss", type="missing", basename=None, quote=None, directory="user")
    assert "不入库" in str(exc.value)


def test_fifty_a_day_then_wait_for_tomorrow(kb):
    for _ in range(C.DAILY_LIMIT):
        _submit(kb, now=T0)
    with pytest.raises(C.RateLimited) as exc:
        _submit(kb, now=T0 + datetime.timedelta(hours=3))
    assert exc.value.code == 429 and "每天最多" in str(exc.value) and exc.value.kind == "rate_limited"
    assert _submit(kb, now=T0 + datetime.timedelta(days=1)).status == "pending"


def test_naive_datetimes_are_read_as_beijing_wall_time(kb):
    """naive 的 now 按**北京时间的挂钟**读（补上 +08:00），不借系统本地时区换算。"""
    c = _submit(kb, now=datetime.datetime(2026, 10, 2, 23, 30))
    assert c.created_at == "2026-10-02T23:30:00+08:00"


def test_the_daily_limit_rolls_over_at_beijing_midnight(kb):
    """限额按北京时间的自然日数，别的时区的钟过北京零点照样翻篇。"""
    late = datetime.datetime(2026, 10, 1, 22, 0, tzinfo=CST)
    for _ in range(C.DAILY_LIMIT):
        _submit(kb, now=late)
    with pytest.raises(C.RateLimited) as exc:
        _submit(kb, now=late + datetime.timedelta(hours=1))  # 还是 10-01 的 23:00
    assert exc.value.kind == "rate_limited" and exc.value.code == 429, "kind 是字符串 code，code 仍是 HTTP 状态码"
    utc_past_midnight = datetime.datetime(2026, 10, 1, 16, 30, tzinfo=datetime.timezone.utc)  # 北京 10-02 00:30
    assert _submit(kb, now=utc_past_midnight).status == "pending"
    assert C.submitted_today(kb.conn, "zhangsan", now=utc_past_midnight) == 1


# ── 谁能看 ───────────────────────────────────────────────────────


def test_only_the_author_the_directorys_reviewers_and_admin_can_see_it(kb):
    c = _submit(kb)
    assert C.can_see(V(kb, "zhangsan"), c)
    assert C.can_see(V(kb, "lisi"), c)
    assert C.can_see(V(kb, "lisi", write=False), c), "只读 token 也看得到自己能审什么"
    assert C.can_see(V(kb, "boss"), c)
    assert not C.can_see(V(kb, "qian"), c)
    assert not C.can_see(V(kb, "petra"), c)
    with pytest.raises(C.NotFound):
        C.visible(kb.conn, V(kb, "qian"), c.id)
    with pytest.raises(C.NotFound):
        C.visible(kb.conn, V(kb, "lisi"), 9999)


def test_an_admin_with_a_narrowed_view_cannot_open_what_the_lists_hide(kb):
    """admin 的目录范围也可能被收窄（dir_allowlist 那种），按 id 打开与列表同口径。"""
    c = _submit(kb)
    narrowed = dataclasses.replace(V(kb, "boss"), dir_allowlist=frozenset({"business_documentation"}))
    assert narrowed.is_admin and not narrowed.can_see_dir("program/apis/crm")
    assert not C.can_see(narrowed, c)
    with pytest.raises(C.NotFound):
        C.visible(kb.conn, narrowed, c.id)
    assert [x.id for x in C.list_view(kb.conn, narrowed, "review")] == []
    assert C.can_see(V(kb, "boss"), c), "不收窄的 admin 照常看得见"


# ── pending → todo ────────────────────────────────────────────────


def test_a_reviewer_sends_it_to_the_todo_pool(kb):
    c = _submit(kb)
    got = C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), c.id, note="要对一下源码")
    assert (got.status, got.reviewed_by, got.review_note, got.claimed_by) == ("todo", "lisi", "要对一下源码", None)
    assert got.author_seen is False, "提交人有一条没看的更新"
    events = C.events(kb.conn, c.id)
    assert events[-1]["action"] == "todo" and events[-1]["detail"] == {"note": "要对一下源码"}


def test_sending_to_todo_can_claim_it_at_the_same_time(kb):
    c = _submit(kb)
    got = C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), c.id, claim=True, now=T0)
    assert got.claimed_by == "lisi"
    assert got.claim_expires_at == (T0 + datetime.timedelta(days=7)).isoformat(timespec="seconds")
    assert _actions(C.events(kb.conn, c.id))[-2:] == ["todo", "claim"]


def test_nobody_reviews_their_own_contribution(kb):
    c = _submit(kb, who="lisi")
    with pytest.raises(C.Forbidden) as exc:
        C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert exc.value.code == 403 and "不能审自己提交的" in str(exc.value)
    assert exc.value.kind == "not_reviewer"
    assert C.send_to_todo(kb.conn, kb.settings, V(kb, "wangwu"), c.id).status == "todo"


def test_an_admin_may_review_their_own(kb):
    """自批不变：某目录只有提交人自己能写时，由 admin 审。"""
    c = _submit(kb, who="boss")
    assert C.reject(kb.conn, V(kb, "boss"), c.id, "自己想了想，不对").status == "rejected"


def test_the_author_without_write_access_cannot_review(kb):
    c = _submit(kb)
    with pytest.raises(C.Forbidden) as exc:
        C.send_to_todo(kb.conn, kb.settings, V(kb, "zhangsan"), c.id)
    assert exc.value.kind == "not_reviewer"


def test_an_outsider_cannot_even_find_it(kb):
    c = _submit(kb)
    with pytest.raises(C.NotFound):
        C.send_to_todo(kb.conn, kb.settings, V(kb, "qian"), c.id)


def test_only_pending_contributions_go_to_todo(kb):
    c = _submit(kb)
    C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    with pytest.raises(C.Conflict):
        C.send_to_todo(kb.conn, kb.settings, V(kb, "wangwu"), c.id)


def test_a_second_reviewer_loses_the_race_with_a_conflict(kb):
    c = _submit(kb)
    C.reject(kb.conn, V(kb, "lisi"), c.id, "库里是对的")
    with pytest.raises(C.Conflict) as exc:
        C.send_to_todo(kb.conn, kb.settings, V(kb, "wangwu"), c.id)
    assert exc.value.code == 409 and exc.value.kind == "wrong_status"
    assert C.get(kb.conn, c.id).status == "rejected"


# ── pending → rejected ───────────────────────────────────────────


def test_rejecting_needs_a_reason_the_author_will_see(kb):
    c = _submit(kb)
    with pytest.raises(C.Invalid) as exc:
        C.reject(kb.conn, V(kb, "lisi"), c.id, "   ")
    assert "必须写理由" in str(exc.value)
    got = C.reject(kb.conn, V(kb, "lisi"), c.id, "核实后库里是对的", now=T0)
    assert (got.status, got.review_note, got.resolved_by) == ("rejected", "核实后库里是对的", "lisi")
    assert got.resolved_at == T0.isoformat(timespec="seconds")
    assert got.author_seen is False


def test_the_author_cannot_reject_their_own(kb):
    c = _submit(kb)
    with pytest.raises(C.Forbidden):
        C.reject(kb.conn, V(kb, "zhangsan"), c.id, "算了")


# ── pending → withdrawn ──────────────────────────────────────────


def test_the_author_withdraws_an_unreviewed_contribution(kb):
    c = _submit(kb, settings=_triage_on(kb))
    got = C.withdraw(kb.conn, V(kb, "zhangsan"), c.id)
    assert got.status == "withdrawn"
    assert got.triage_status == "skipped", "排着队的预处理不用再跑"
    assert got.author_seen is True, "自己撤回不算「有更新没看」"


def test_only_the_author_withdraws_and_only_while_pending(kb):
    c = _submit(kb)
    with pytest.raises(C.Forbidden):
        C.withdraw(kb.conn, V(kb, "lisi"), c.id)
    C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    with pytest.raises(C.Conflict) as exc:
        C.withdraw(kb.conn, V(kb, "zhangsan"), c.id)
    assert "还没审" in str(exc.value)


# ── 离开 pending 时清掉落库占位 ────────────────────
def test_a_second_reviewer_cannot_take_the_landing_hold(kb):
    c = _submit(kb, now=T0)
    C.hold_for_landing(kb.conn, c, "lisi", now=T0)
    with pytest.raises(C.Conflict) as busy:
        C.hold_for_landing(kb.conn, c, "wangwu", now=T0)
    assert str(busy.value) == C.LANDING_BUSY and busy.value.kind == "landing_busy" and busy.value.code == 409
    with pytest.raises(C.Conflict) as reject:
        C.reject(kb.conn, V(kb, "wangwu"), c.id, "库里是对的", now=T0)
    assert reject.value.kind == "landing_busy", "_change 在占位期间拒别人的转换，也是 landing_busy"


@pytest.mark.parametrize("leave", ["reject", "withdraw"])
def test_leaving_pending_clears_an_expired_landing_hold(kb, leave):
    """落库占位过期后（进程崩过、mark_landed 没跑成），驳回 / 撤回离开 pending 时顺带清掉它，
    不给已驳回 / 已撤回的行留一个没意义的 claimed_by。"""
    c = _submit(kb, now=T0)
    C.hold_for_landing(kb.conn, c, "lisi", now=T0)
    later = T0 + datetime.timedelta(minutes=C.LANDING_HOLD_MINUTES + 1)
    if leave == "reject":
        got = C.reject(kb.conn, V(kb, "wangwu"), c.id, "不对", now=later)
    else:
        got = C.withdraw(kb.conn, V(kb, "zhangsan"), c.id, now=later)
    assert (got.claimed_by, got.claimed_at, got.claim_expires_at) == (None, None, None)


# ── pending → landed / todo → fixed（这里只钉状态那一半，落库在别处测） ──
def test_marking_landed_closes_a_pending_one(kb):
    c = _submit(kb)
    got = C.mark_landed(kb.conn, c.id, reviewer="lisi", commit="abc123", note="采纳", draft_edited=True)
    assert (got.status, got.commit_sha, got.resolved_by, got.reviewed_by) == ("landed", "abc123", "lisi", "lisi")
    last = C.events(kb.conn, c.id)[-1]
    assert last["action"] == "adopt" and last["detail"]["draft_edited"] is True
    assert got.author_seen is False


def test_marking_landed_refuses_anything_but_pending(kb):
    c = _submit(kb)
    C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    with pytest.raises(C.Conflict):
        C.mark_landed(kb.conn, c.id, reviewer="lisi", commit="abc")


def test_marking_fixed_closes_a_todo(kb):
    c = _submit(kb)
    C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    got = C.mark_fixed(
        kb.conn, c.id, fixer="wangwu", commit="def456", files=["llm/services/crm.md"], touched_target=False
    )
    assert (got.status, got.commit_sha, got.resolved_by) == ("fixed", "def456", "wangwu")
    assert C.events(kb.conn, c.id)[-1]["detail"]["touched_target"] is False


def test_marking_fixed_refuses_a_pending_one(kb):
    c = _submit(kb)
    with pytest.raises(C.Conflict):
        C.mark_fixed(kb.conn, c.id, fixer="lisi", commit="x")


# ── todo → todo（认领 / 释放） ─────────────────────────────────────
def _todo(kb, now=None):
    c = _submit(kb)
    return C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), c.id, now=now)


def test_a_writer_claims_and_the_claim_expires_after_seven_days(kb):
    c = _todo(kb, now=T0)
    got = C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id, now=T0)
    assert got.claimed_by == "lisi"
    assert C.claim_holder(got, now=T0 + datetime.timedelta(days=6)) == "lisi"
    assert C.claim_holder(got, now=T0 + datetime.timedelta(days=8)) is None
    again = C.claim(kb.conn, kb.settings, V(kb, "wangwu"), c.id, now=T0 + datetime.timedelta(days=8))
    assert again.claimed_by == "wangwu", "过期的认领当作没人认领"


def test_a_claim_held_by_someone_else_is_refused(kb):
    c = _todo(kb)
    C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    with pytest.raises(C.Conflict) as exc:
        C.claim(kb.conn, kb.settings, V(kb, "wangwu"), c.id)
    assert "已被 lisi 认领" in str(exc.value)
    assert exc.value.kind == "claimed_by_other" and exc.value.code == 409


def test_claiming_twice_is_harmless(kb):
    c = _todo(kb)
    C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert _actions(C.events(kb.conn, c.id)).count("claim") == 1


def test_without_write_access_you_cannot_claim(kb):
    c = _todo(kb)
    with pytest.raises(C.Forbidden) as exc:
        C.claim(kb.conn, kb.settings, V(kb, "zhangsan"), c.id)
    assert "没有写权限" in str(exc.value)
    assert exc.value.kind == "no_write_grant" and exc.value.code == 403


def test_the_holder_or_an_admin_releases(kb):
    c = _todo(kb, now=T0)
    C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id, now=T0)
    with pytest.raises(C.Forbidden) as stranger:
        C.release(kb.conn, V(kb, "wangwu"), c.id, now=T0 + datetime.timedelta(hours=1))
    assert stranger.value.kind == "not_claimer"
    got = C.release(kb.conn, V(kb, "boss"), c.id, note="lisi 休假", now=T0 + datetime.timedelta(hours=1))
    assert got.claimed_by is None and got.claim_expires_at is None
    assert C.events(kb.conn, c.id)[-1]["detail"] == {"note": "lisi 休假", "holder": "lisi"}
    with pytest.raises(C.Conflict) as exc:
        C.release(kb.conn, V(kb, "lisi"), c.id)
    assert "还没人认领" in str(exc.value) and exc.value.kind == "wrong_status"


def test_an_admin_cannot_pull_a_fresh_claim_out_from_under_a_fix(kb):
    """修复先（续）认领再落库，那几分钟里 admin 释放不了；认领者自己随时能放。"""
    c = _todo(kb, now=T0)
    C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id, now=T0)
    later = T0 + datetime.timedelta(days=2)
    touched = C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id, now=later, auto=True)
    assert touched.claimed_at == later.isoformat(timespec="seconds"), "修复前顺带续一下认领"
    assert _actions(C.events(kb.conn, c.id)).count("claim") == 1, "续认领不另记时间线"
    with pytest.raises(C.Conflict) as exc:
        C.release(kb.conn, V(kb, "boss"), c.id, now=later + datetime.timedelta(minutes=5))
    assert str(exc.value) == C.CLAIM_FRESH
    assert exc.value.kind == "claim_fresh" and exc.value.code == 409
    assert C.release(kb.conn, V(kb, "boss"), c.id, now=later + datetime.timedelta(minutes=11)).claimed_by is None
    C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id, now=later)
    assert C.release(kb.conn, V(kb, "lisi"), c.id, now=later).claimed_by is None, "认领者自己随时能放"


def test_a_renewal_that_lost_its_claim_to_a_release_reports_a_conflict(kb, monkeypatch):
    """续认领的 UPDATE 打在 0 行上要报冲突，不能把没续成的旧快照当成功返回。"""
    c = _todo(kb, now=T0)
    C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id, now=T0)
    real = C._workable

    def released_behind_his_back(conn, viewer, cid):
        snap = real(conn, viewer, cid)  # claim() 看到的快照：还是 lisi 认领着
        C.release(kb.conn, V(kb, "boss"), cid, now=T0 + datetime.timedelta(minutes=30))
        return snap

    monkeypatch.setattr(C, "_workable", released_behind_his_back)
    with pytest.raises(C.Conflict) as exc:
        C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id, now=T0 + datetime.timedelta(minutes=31), auto=True)
    assert "已经不是你的了" in str(exc.value) and exc.value.kind == "claimed_by_other"
    assert C.get(kb.conn, c.id).claimed_by is None


def test_an_admin_release_that_races_a_renewal_reports_claim_fresh(kb, monkeypatch):
    """admin 拿着旧快照去释放，持有人恰好在这中间续了认领——原子核验拦下，
    报 CLAIM_FRESH，认领不被清掉。"""
    c = _todo(kb, now=T0)
    C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id, now=T0)
    later = T0 + datetime.timedelta(days=2)
    real_get = C.get
    armed = True

    def renew_behind_his_back(conn, cid):
        got = real_get(conn, cid)
        nonlocal armed
        if armed:
            armed = False
            C.claim(kb.conn, kb.settings, V(kb, "lisi"), cid, now=later, auto=True)
        return got

    monkeypatch.setattr(C, "get", renew_behind_his_back)
    with pytest.raises(C.Conflict) as exc:
        C.release(kb.conn, V(kb, "boss"), c.id, now=later + datetime.timedelta(minutes=1))
    assert str(exc.value) == C.CLAIM_FRESH
    got = real_get(kb.conn, c.id)
    assert (got.claimed_by, got.claimed_at) == ("lisi", later.isoformat(timespec="seconds")), "续上的认领还在"
    assert "release" not in [e["action"] for e in C.events(kb.conn, c.id)]


def test_an_admin_release_that_races_a_reclaim_leaves_the_new_claim_alone(kb, monkeypatch):
    """认领过期后被别人重新认领——admin 的旧快照释放不了它，时间线与审计也不会
    把 holder 记成快照里那个旧名字。"""
    c = _todo(kb, now=T0)
    C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id, now=T0)
    later = T0 + datetime.timedelta(days=8)  # lisi 的认领已过期
    real_get = C.get
    armed = True

    def reclaimed_behind_his_back(conn, cid):
        got = real_get(conn, cid)
        nonlocal armed
        if armed:
            armed = False
            C.claim(kb.conn, kb.settings, V(kb, "wangwu"), cid, now=later)
        return got

    monkeypatch.setattr(C, "get", reclaimed_behind_his_back)
    with pytest.raises(C.Conflict) as exc:
        C.release(kb.conn, V(kb, "boss"), c.id, now=later + datetime.timedelta(minutes=1))
    assert "已被 wangwu 认领" in str(exc.value)
    got = real_get(kb.conn, c.id)
    assert (got.claimed_by, got.claimed_at, got.status) == ("wangwu", later.isoformat(timespec="seconds"), "todo")
    assert "release" not in [e["action"] for e in C.events(kb.conn, c.id)]
    assert not any(r["action"] == "todo_release" for r in recent(kb.conn))


def test_the_claim_fresh_window_includes_the_exact_minute(kb):
    """CLAIM_FRESH 的窗口含恰好到点的那一刻（与 release 原子核验同一条边），
    过了一秒才真放开——按钮也不提前画出来。"""
    c = _todo(kb, now=T0)
    mine = C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id, now=T0)
    exact = T0 + datetime.timedelta(minutes=C.LANDING_HOLD_MINUTES)
    assert C.actions_for(V(kb, "boss"), mine, layout=layout_of(kb.conn), now=exact) == [], "恰好十分钟还不开画 release"
    with pytest.raises(C.Conflict) as exc:
        C.release(kb.conn, V(kb, "boss"), c.id, now=exact)
    assert str(exc.value) == C.CLAIM_FRESH
    assert C.release(kb.conn, V(kb, "boss"), c.id, now=exact + datetime.timedelta(seconds=1)).claimed_by is None


def test_expired_claims_are_released_by_the_sweep(kb):
    c = _todo(kb, now=T0)
    C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id, now=T0)
    kb.conn.execute("UPDATE contribution SET author_seen = 1 WHERE id = ?", (c.id,))
    assert C.expire_claims(kb.conn, now=T0 + datetime.timedelta(days=6)) == 0
    assert C.expire_claims(kb.conn, now=T0 + datetime.timedelta(days=8)) == 1
    got = C.get(kb.conn, c.id)
    assert got.claimed_by is None and got.status == "todo"
    assert got.author_seen is False
    last = C.events(kb.conn, c.id)[-1]
    assert (last["action"], last["actor"], last["detail"]) == ("expire", "system", {"holder": "lisi"})
    assert any(r["action"] == "todo_expire" for r in recent(kb.conn))


# ── todo → rejected（判定无需修改） ───────────────────────────────
def test_the_holder_closes_it_with_a_reason(kb):
    c = _todo(kb)
    C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    with pytest.raises(C.Invalid):
        C.close(kb.conn, kb.settings, V(kb, "lisi"), c.id, "  ")
    got = C.close(kb.conn, kb.settings, V(kb, "lisi"), c.id, "核实 acme.crm@3f9c 后库里是对的")
    assert (got.status, got.resolved_by, got.review_note) == ("rejected", "lisi", "核实 acme.crm@3f9c 后库里是对的")


def test_closing_an_unclaimed_todo_claims_it_first(kb):
    c = _todo(kb)
    got = C.close(kb.conn, kb.settings, V(kb, "wangwu"), c.id, "库里是对的")
    assert got.status == "rejected" and got.claimed_by == "wangwu"
    events = C.events(kb.conn, c.id)
    assert [e["action"] for e in events[-2:]] == ["claim", "close"]
    assert events[-2]["detail"] == {"auto": True}


def test_nobody_closes_someone_elses_claim(kb):
    c = _todo(kb)
    C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    with pytest.raises(C.Conflict):
        C.close(kb.conn, kb.settings, V(kb, "wangwu"), c.id, "我觉得没错")


# ── landed / fixed / rejected → pending（重新打开） ────────────────
@pytest.mark.parametrize("closed", ["landed", "fixed", "rejected"])
def test_the_author_reopens_within_thirty_days(kb, closed):
    c = _submit(kb)
    if closed == "landed":
        C.mark_landed(kb.conn, c.id, reviewer="lisi", commit="a1", now=T0)
    elif closed == "fixed":
        C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), c.id, claim=True, now=T0)
        C.mark_fixed(kb.conn, c.id, fixer="lisi", commit="a2", now=T0)
    else:
        C.reject(kb.conn, V(kb, "lisi"), c.id, "不对", now=T0)
    llm = _triage_on(kb)
    got = C.reopen(kb.conn, llm, V(kb, "zhangsan"), c.id, "改完还是不对", now=T0 + datetime.timedelta(days=29))
    assert got.status == "pending" and got.reopen_count == 1
    assert got.triage_status == "queued" and got.triage_result is None, "重新排队预处理"
    assert (got.reviewed_by, got.claimed_by, got.resolved_by, got.commit_sha) == (None, None, None, None)
    assert C.events(kb.conn, got.id)[-1]["detail"] == {"note": "改完还是不对"}


def test_reopening_has_a_deadline_a_reason_and_an_owner(kb):
    c = _submit(kb)
    C.reject(kb.conn, V(kb, "lisi"), c.id, "不对", now=T0)
    with pytest.raises(C.Invalid):
        C.reopen(kb.conn, kb.settings, V(kb, "zhangsan"), c.id, " ", now=T0)
    with pytest.raises(C.Forbidden):
        C.reopen(kb.conn, kb.settings, V(kb, "lisi"), c.id, "我替他打开", now=T0)
    with pytest.raises(C.Conflict) as exc:
        C.reopen(kb.conn, kb.settings, V(kb, "zhangsan"), c.id, "晚了", now=T0 + datetime.timedelta(days=31))
    assert "30 天" in str(exc.value)


def test_reopening_exactly_thirty_days_is_still_in_time(kb):
    """30 天是闭区间——整整三十天还能打开，多一秒不行。"""
    c = _submit(kb)
    C.reject(kb.conn, V(kb, "lisi"), c.id, "不对", now=T0)
    got = C.reopen(
        kb.conn, kb.settings, V(kb, "zhangsan"), c.id, "整整三十天", now=T0 + datetime.timedelta(days=30)
    )
    assert got.status == "pending"
    d = _submit(kb)
    C.reject(kb.conn, V(kb, "lisi"), d.id, "不对", now=T0)
    with pytest.raises(C.Conflict):
        C.reopen(
            kb.conn, kb.settings, V(kb, "zhangsan"), d.id, "多一秒", now=T0 + datetime.timedelta(days=30, seconds=1)
        )


@pytest.mark.parametrize("state", ["pending", "withdrawn", "todo"])
def test_open_or_withdrawn_ones_cannot_be_reopened(kb, state):
    c = _submit(kb)
    if state == "withdrawn":
        C.withdraw(kb.conn, V(kb, "zhangsan"), c.id)
    elif state == "todo":
        C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    with pytest.raises(C.Conflict):
        C.reopen(kb.conn, kb.settings, V(kb, "zhangsan"), c.id, "再看看")


# ── 预处理排队（retriage） ────────────────────────────────────────
def test_a_reviewer_requeues_the_triage_only_when_it_is_on(kb):
    c = _submit(kb)
    with pytest.raises(C.Conflict) as exc:
        C.retriage(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    assert "预处理没开（「系统设置 → 其它」里没打开，或没有配置模型），不能预处理" in str(exc.value)
    assert "CANON_TRIAGE_ENABLED" not in str(exc.value)
    with pytest.raises(C.Conflict) as exc:
        C.retriage(kb.conn, dataclasses.replace(kb.settings, llm=LLM), V(kb, "lisi"), c.id)
    assert "预处理没开" in str(exc.value), "只配了模型、开关没开，也不能重新预处理"
    llm = _triage_on(kb)
    got = C.retriage(kb.conn, llm, V(kb, "lisi"), c.id)
    assert got.triage_status == "queued" and got.triage_attempts == 0
    with pytest.raises(C.Conflict):
        C.retriage(kb.conn, llm, V(kb, "lisi"), c.id)
    assert got.author_seen is True, "重新排队不是状态变化，不打扰提交人"


# ── 未读与时间线 ─────────────────────────────────────────────────


def test_opening_marks_it_seen_only_for_the_author(kb):
    c = C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), _submit(kb).id)
    C.mark_seen(kb.conn, V(kb, "lisi"), c)
    assert C.get(kb.conn, c.id).author_seen is False
    C.mark_seen(kb.conn, V(kb, "zhangsan"), c)
    assert C.get(kb.conn, c.id).author_seen is True


def test_mark_seen_does_not_stamp_a_stale_snapshot_over_a_newer_change(kb):
    """打开详情到写「已读」之间这条贡献又被改过（比如刚被认领）——不拿过时的
    已读去盖掉新的变化；下次拿最新快照来自然标得上。"""
    stale = C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), _submit(kb).id, now=T0)
    assert stale.author_seen is False
    C.claim(kb.conn, kb.settings, V(kb, "lisi"), stale.id, now=T0 + datetime.timedelta(hours=1))
    C.mark_seen(kb.conn, V(kb, "zhangsan"), stale)
    assert C.get(kb.conn, stale.id).author_seen is False, "过时的快照标不动"
    C.mark_seen(kb.conn, V(kb, "zhangsan"), C.get(kb.conn, stale.id))
    assert C.get(kb.conn, stale.id).author_seen is True


def test_every_state_change_leaves_a_line_on_the_timeline(kb):
    c = _submit(kb)
    C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), c.id)
    C.claim(kb.conn, kb.settings, V(kb, "wangwu"), c.id)
    C.release(kb.conn, V(kb, "wangwu"), c.id)
    C.close(kb.conn, kb.settings, V(kb, "lisi"), c.id, "库里是对的")
    assert _actions(C.events(kb.conn, c.id)) == [
        "submit", "triage_skipped", "todo", "claim", "release", "claim", "close"
    ]
    assert {e["actor"] for e in C.events(kb.conn, c.id)} == {"zhangsan", "system", "lisi", "wangwu"}


# ── 能做什么（actions） ───────────────────────────────────────────
def test_the_actions_follow_the_state_and_the_caller(kb):
    c = _submit(kb)
    assert C.actions_for(V(kb, "lisi"), c, layout=layout_of(kb.conn)) == ["adopt", "todo", "reject", "retriage"]
    assert C.actions_for(V(kb, "lisi", write=False), c, layout=layout_of(kb.conn)) == [], "只读 token 审不了（审核即写）"
    assert C.actions_for(V(kb, "zhangsan", write=False), c, layout=layout_of(kb.conn)) == ["withdraw"], "提交人自己撤回不算审核"
    assert C.actions_for(V(kb, "lisi"), c, layout=layout_of(kb.conn), triage_available=False) == ["adopt", "todo", "reject"]
    assert C.actions_for(V(kb, "zhangsan"), c, layout=layout_of(kb.conn)) == ["withdraw"]

    todo = C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), c.id, now=T0)
    assert C.actions_for(V(kb, "lisi"), todo, layout=layout_of(kb.conn), now=T0) == ["claim", "fix", "close"]
    mine = C.claim(kb.conn, kb.settings, V(kb, "lisi"), c.id, now=T0)
    assert C.actions_for(V(kb, "lisi"), mine, layout=layout_of(kb.conn), now=T0) == ["release", "fix", "close"]
    assert C.actions_for(V(kb, "wangwu"), mine, layout=layout_of(kb.conn), now=T0) == []
    assert C.actions_for(V(kb, "boss"), mine, layout=layout_of(kb.conn), now=T0) == [], "刚认领的新鲜窗口里 admin 也不画 release"
    after_hold = T0 + datetime.timedelta(minutes=C.LANDING_HOLD_MINUTES + 1)
    assert C.actions_for(V(kb, "boss"), mine, layout=layout_of(kb.conn), now=after_hold) == ["release"], "过了新鲜窗口 admin 能释放别人的认领"
    assert C.actions_for(V(kb, "wangwu"), mine, layout=layout_of(kb.conn), now=T0 + datetime.timedelta(days=8)) == ["claim", "fix", "close"]

    done = C.close(kb.conn, kb.settings, V(kb, "lisi"), c.id, "没错", now=T0)
    assert C.actions_for(V(kb, "zhangsan"), done, layout=layout_of(kb.conn), now=T0) == ["reopen"]
    assert C.actions_for(V(kb, "zhangsan"), done, layout=layout_of(kb.conn), now=T0 + datetime.timedelta(days=31)) == []
    assert C.actions_for(V(kb, "lisi"), done, layout=layout_of(kb.conn), now=T0) == []


def test_actions_for_never_offers_adopt_or_fix_on_a_sensitive_doc(kb):
    """：sensitive/ 被路径闸门永远拦死（``gates.never_writable``），
    跟写规则怎么配无关，admin 也落不了库——``actions_for`` 不该为它画出 adopt / fix（否则点了
    就是引擎的 422）。贡献本身可以正常提（``submit`` 只在「缺了什么只给目录」那条路上才挡
    sensitive/；挂在一篇具体文档上不挡），这里只改它的 ``target_dir`` 来钉住 sensitive/ 这一支。"""
    c = _submit(kb)
    pending = dataclasses.replace(c, target_dir="sensitive")
    assert C.actions_for(V(kb, "boss"), pending, layout=layout_of(kb.conn)) == ["todo", "reject", "retriage"]
    todo = dataclasses.replace(pending, status="todo", claimed_by=None, claim_expires_at=None)
    assert C.actions_for(V(kb, "boss"), todo, layout=layout_of(kb.conn)) == ["claim", "close"]


# ── 只读 token：审核与待修复的每个动作都是写 ──
def _claimed_by_lisi(kb):
    return C.claim(kb.conn, kb.settings, V(kb, "lisi"), _todo(kb).id)


#: 动作名 → (造出前置状态, 用给定 viewer 做这件事)。采纳 / 编辑后采纳 / 修复在 test_review_landing 的同名测试里
REVIEW_ACTIONS = {
    "todo": (_submit, lambda kb, v, cid: C.send_to_todo(kb.conn, kb.settings, v, cid, note="核实")),
    "todo_and_claim": (_submit, lambda kb, v, cid: C.send_to_todo(kb.conn, kb.settings, v, cid, claim=True)),
    "reject": (_submit, lambda kb, v, cid: C.reject(kb.conn, v, cid, "库里是对的")),
    "retriage": (
        _submit,
        lambda kb, v, cid: C.retriage(kb.conn, _triage_on(kb), v, cid),
    ),
    "claim": (_todo, lambda kb, v, cid: C.claim(kb.conn, kb.settings, v, cid)),
    "claim_auto": (_todo, lambda kb, v, cid: C.claim(kb.conn, kb.settings, v, cid, auto=True)),
    "release": (_claimed_by_lisi, lambda kb, v, cid: C.release(kb.conn, v, cid, note="放手")),
    "close": (_todo, lambda kb, v, cid: C.close(kb.conn, kb.settings, v, cid, "库里是对的")),
    "close_own_claim": (_claimed_by_lisi, lambda kb, v, cid: C.close(kb.conn, kb.settings, v, cid, "库里是对的")),
}


def _footprint(kb, cid):
    return (
        C.get(kb.conn, cid),
        C.events(kb.conn, cid),
        kb.conn.execute("SELECT count(*) FROM audit").fetchone()[0],
    )


@pytest.mark.parametrize("who", ["lisi", "boss"])
@pytest.mark.parametrize("action", sorted(REVIEW_ACTIONS))
def test_a_read_only_token_cannot_review_or_work_on_anything(kb, action, who):
    setup, do = REVIEW_ACTIONS[action]
    c = setup(kb)
    before = _footprint(kb, c.id)
    with pytest.raises(C.Forbidden) as exc:
        do(kb, V(kb, who, write=False), c.id)
    assert (exc.value.code, str(exc.value)) == (403, C.READ_ONLY_REVIEW)
    assert exc.value.kind == "read_only_token"
    assert _footprint(kb, c.id) == before, "一个字节都不动：状态、时间线、审计"
    if who == "lisi":
        assert do(kb, V(kb, "lisi"), c.id).id == c.id, "同一个人换成网页会话 / 可写 token 就能做"


def test_a_read_only_outsider_still_gets_not_found(kb):
    """只读检查排在「看得见」之后：看不见的照旧当不存在，不因为 403 泄露它在。"""
    c = _submit(kb)
    with pytest.raises(C.NotFound):
        C.reject(kb.conn, V(kb, "qian", write=False), c.id, "x")


def test_the_authors_own_withdraw_and_reopen_are_not_review(kb):
    c = _submit(kb)
    assert C.withdraw(kb.conn, V(kb, "zhangsan", write=False), c.id).status == "withdrawn"
    d = _submit(kb)
    C.reject(kb.conn, V(kb, "lisi"), d.id, "不对", now=T0)
    again = C.reopen(kb.conn, kb.settings, V(kb, "zhangsan", write=False), d.id, "还是不对", now=T0)
    assert again.status == "pending"


# ── 备注与理由的上限 ────────────────────────
#: 动作 → 造好前置状态后带着 n 个字的备注做这件事；第二个元素是做完应有的状态
NOTE_ACTIONS = {
    "reject": (lambda kb, n: C.reject(kb.conn, V(kb, "lisi"), _submit(kb).id, "理" * n, now=T0), "rejected"),
    "todo": (
        lambda kb, n: C.send_to_todo(kb.conn, kb.settings, V(kb, "lisi"), _submit(kb).id, note="理" * n, now=T0),
        "todo",
    ),
    "close": (
        lambda kb, n: C.close(kb.conn, kb.settings, V(kb, "lisi"), _todo(kb, now=T0).id, "理" * n, now=T0),
        "rejected",
    ),
    "release": (
        lambda kb, n: C.release(
            kb.conn,
            V(kb, "boss"),
            C.claim(kb.conn, kb.settings, V(kb, "lisi"), _todo(kb, now=T0).id, now=T0).id,
            note="理" * n,
            now=T0 + datetime.timedelta(minutes=30),
        ),
        "todo",
    ),
    "reopen": (
        lambda kb, n: C.reopen(
            kb.conn,
            kb.settings,
            V(kb, "zhangsan"),
            C.reject(kb.conn, V(kb, "lisi"), _submit(kb).id, "先关掉", now=T0).id,
            "理" * n,
            now=T0 + datetime.timedelta(days=1),
        ),
        "pending",
    ),
    "adopt": (
        lambda kb, n: C.mark_landed(kb.conn, _submit(kb).id, reviewer="lisi", commit="abc", note="理" * n, now=T0),
        "landed",
    ),
    "fix": (
        lambda kb, n: C.mark_fixed(kb.conn, _todo(kb, now=T0).id, fixer="lisi", commit="abc", note="理" * n, now=T0),
        "fixed",
    ),
}


@pytest.mark.parametrize("action", sorted(NOTE_ACTIONS))
def test_review_notes_are_capped_at_four_thousand(kb, action):
    """审核 / 待修复各动作的备注与理由都 ≤ 4000 字（恰好等于照收，超出拒）。"""
    do, expected = NOTE_ACTIONS[action]
    assert do(kb, C.DESCRIPTION_MAX).status == expected
    with pytest.raises(C.Invalid) as exc:
        do(kb, C.DESCRIPTION_MAX + 1)
    assert "最多" in str(exc.value)


# ── 列表 ─────────────────────────────────────────────────────────


def test_the_lists(kb):
    a = _submit(kb)
    b = _submit(kb, who="lisi")
    c = C.send_to_todo(kb.conn, kb.settings, V(kb, "wangwu"), _submit(kb).id)
    d = C.reject(kb.conn, V(kb, "lisi"), _submit(kb).id, "不对")

    def ids(viewer, view):
        return [x.id for x in C.list_view(kb.conn, viewer, view)]

    assert ids(V(kb, "zhangsan"), "mine") == [d.id, c.id, a.id]
    assert ids(V(kb, "lisi"), "review") == [a.id], "自己提的不在自己的审核列表里"
    assert ids(V(kb, "wangwu"), "review") == [b.id, a.id]
    assert ids(V(kb, "boss"), "review") == [b.id, a.id]
    assert ids(V(kb, "lisi"), "todo") == [c.id]
    assert ids(V(kb, "zhangsan"), "todo") == [], "没有写权限就没有待修复池"
    assert ids(V(kb, "lisi"), "done") == [d.id]
    with pytest.raises(C.Invalid):
        C.list_view(kb.conn, V(kb, "lisi"), "everything")


def test_list_items_use_the_list_queue_field_names(kb):
    c = _submit(kb, description="长" * 300)
    row = C.item(c, mine=True)
    assert set(row) == {
        "kind", "id", "type", "status", "target", "dir", "summary", "author", "created_at",
        "claimed_by", "triage", "author_seen", "bot_id", "reporter_id", "reporter_name",
    }
    assert row["kind"] == "contribution" and len(row["summary"]) == 200
    assert row["triage"] == {"status": "skipped", "route": None, "confidence": None}
    assert "author_seen" not in C.item(c)


def test_open_contributions_on_a_document(kb):
    a = _submit(kb)
    b = _submit(kb, description="说" * 300)
    C.reject(kb.conn, V(kb, "lisi"), _submit(kb).id, "不对")
    rows = C.open_on_doc(kb.conn, "crm-Customer")
    assert [r["id"] for r in rows] == [a.id, b.id]
    assert set(rows[0]) == {"id", "type", "description", "status"}
    assert len(rows[1]["description"]) == 200
    assert [r["id"] for r in C.open_on_doc(kb.conn, "crm-Customer", exclude=a.id)] == [b.id]
    assert C.open_on_doc(kb.conn, None) == []


def test_open_on_doc_filters_rows_the_viewer_cannot_see(kb):
    """给了 viewer 就按它的可见范围筛——看不见 target_dir 的行不列；默认 None 不筛。"""
    a = _submit(kb)
    assert [r["id"] for r in C.open_on_doc(kb.conn, "crm-Customer", viewer=V(kb, "lisi"))] == [a.id]
    assert C.open_on_doc(kb.conn, "crm-Customer", viewer=V(kb, "petra")) == []
    assert [r["id"] for r in C.open_on_doc(kb.conn, "crm-Customer")] == [a.id], "默认不筛，保持老行为"


# ── 机器人署名的贡献（Lark 报告缺陷） ────────────────────────────
def test_submit_stores_the_bot_and_the_reporter_and_item_carries_them(kb):
    bot_viewer = dataclasses.replace(V(kb, "zhangsan"), user_id="bot:客服助手")
    c = C.submit(
        kb.conn, kb.settings, bot_viewer, type="error", description="字段少了一个", basename="crm-Customer",
        bot_id=7, reporter_id="ou_a", reporter_name="张三",
    )
    assert (c.author, c.bot_id, c.reporter_id, c.reporter_name) == ("bot:客服助手", 7, "ou_a", "张三")
    assert (C.get(kb.conn, c.id).bot_id, C.get(kb.conn, c.id).reporter_id, C.get(kb.conn, c.id).reporter_name) == (7, "ou_a", "张三")
    assert {k: C.item(c)[k] for k in ("bot_id", "reporter_id", "reporter_name")} == {"bot_id": 7, "reporter_id": "ou_a", "reporter_name": "张三"}
    assert {k: c.fields()[k] for k in ("bot_id", "reporter_id", "reporter_name")} == {"bot_id": 7, "reporter_id": "ou_a", "reporter_name": "张三"}
    plain = _submit(kb)
    assert (plain.bot_id, plain.reporter_id, plain.reporter_name) == (None, None, None)
    assert {k: C.item(plain)[k] for k in ("bot_id", "reporter_id", "reporter_name")} == {"bot_id": None, "reporter_id": None, "reporter_name": None}
    assert plain.fields()["reporter_name"] is None
