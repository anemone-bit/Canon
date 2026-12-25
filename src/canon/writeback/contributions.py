"""贡献：对象、谁能看、谁能审、状态机、时间线与未读。

这里只管**数据库里的那一条贡献**。落库（采纳、修复）在 ``writeback/review.py``，落完调
``mark_landed`` / ``mark_fixed`` 收尾；预处理在 ``writeback/triage.py``。

权限（审核权 = 写权限）：

- **能看**：提交人、该目录的审核人（``Viewer.write_granted(target_dir)``）、admin。别人一律当不存在；
- **能审**（``pending`` 上的采纳 / 转待修复 / 驳回 / 重新预处理）：``write_granted(target_dir)`` 且不是
  提交人；admin 可以审自己提的（自批不变）；
- **能修**（``todo`` 池里的认领 / 修复 / 判定无需修改）：``write_granted(target_dir)``；
- 「这一次能不能落库」另由 ``Viewer.can_write_dir`` 管（只读 token 不行），在 ``review.py`` 判。

**看得见、列得出**用 ``write_granted`` 而不是 ``can_write_dir``：与 ``counts_for`` 同一口径，
拿只读 token 的人也该看得到自己能审什么。**动手**不一样：审核与待修复上的每个
动作都是写——转待修复、驳回、重新预处理、认领、释放、判定无需修改（以及 ``review.py`` 的采纳 / 修复）
一律先过 ``require_writable``：这一次请求是只读 token（admin 也一样）就 403 ``READ_ONLY_REVIEW``，在任何
状态变化之前。提交人自己的撤回、重新打开不算审核，只读 token 照常（提贡献本来就不要可写 token）。

每次状态变化写一条 ``contribution_event``；动手的人不是提交人时把 ``author_seen`` 置 0（提交人自己撤回、
重新打开不算「有更新没看」）。所有状态转换都是带 ``WHERE status IN (…)`` 的条件 UPDATE：两个人同时点，
只有一个算数，另一个拿到「状态已经变了」。
"""

from __future__ import annotations

import datetime
import json
import logging
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from canon.core import audit
from canon.core.audit import CST, now_iso
from canon.core.config import triage_on
from canon.core.db import rebuild_transaction
from canon.core.scopes import ROOT, dir_for_path
from canon.core.layout import Layout, layout_of
from canon.core.zones import BadPath, normalize_dir
from canon.identity.access import Viewer
from canon.query.docs import get_doc
from canon.writeback.gates import never_writable
from canon.writeback.proposals import normalize_evidence

log = logging.getLogger("canon.contributions")

TYPES = ("error", "outdated", "missing", "other")
TYPE_LABELS = {"error": "内容有误", "outdated": "已过时", "missing": "缺了什么", "other": "其他"}
STATUSES = ("pending", "landed", "todo", "fixed", "rejected", "withdrawn")
OPEN = ("pending", "todo")
CLOSED = ("landed", "fixed", "rejected")
VIEWS = ("mine", "review", "todo", "done")
QUOTE_MAX = 2000
DESCRIPTION_MAX = 4000
SUGGESTION_MAX = 8000
SECTION_MAX = 500
MAX_EVIDENCE = 20
#: 证据每一项 value / note 各自的上限——沿用原有的那几个数，
#: 是这轮复审新定的，跟 QUOTE_MAX 同一个量级（都是「一段引文大小的文字」）但各自是独立常量，
#: 不借用 QUOTE_MAX：两者含义不同，以后谁的数变了不该牵连另一个。
EVIDENCE_TEXT_MAX = 2000
DAILY_LIMIT = 50
REOPEN_DAYS = 30
SUMMARY_CHARS = 200
#: 时间线里「系统做的」那一类事的 actor（到期释放、没配模型跳过预处理）
SYSTEM = "system"
#: actions_for 的固定顺序：名字就是 POST /api/contributions/{id}/<动作> 的最后一段
VERBS = ("adopt", "todo", "reject", "retriage", "withdraw", "claim", "release", "fix", "close", "reopen")

NOT_FOUND = "这条贡献不存在，或不在你的可见范围内"
NOT_REVIEWER = "你不能审这条贡献：审核人要能写这个目录，且不能审自己提交的（只有你能写时由 admin 审）"
NO_WRITE_GRANT = "你对这个目录没有写权限，不能处理这条待修复"
#: 审核权 = 写权限（token 分权）：只读 token 不能做任何审核 / 待修复动作，admin 也一样
READ_ONLY_REVIEW = "正在用只读 token：审核与处理待修复都是写操作，要用网页登录或可写 token"
#: 采纳落库期间的占位：pending 行上的 claimed_by 平时不用，采纳时写成审核人、
#: claim_expires_at = 现在 + 10 分钟（进程崩了占位也会自己过期）；别人离开 pending 的转换一律等它落完。
#: 同一个时长也是「刚认领 / 刚续过的认领 admin 不能抢着释放」的窗口（修复先认领再落库）
LANDING_HOLD_MINUTES = 10
LANDING_BUSY = "另一位审核人正在采纳这条贡献，刷新后再看"
CLAIM_FRESH = "认领人刚刚动过这条待修复（可能正在落库修复），过几分钟再释放"


class ContributionError(ValueError):
    """贡献上的拒绝。``code`` 是 HTTP 状态码，``payload`` 并进响应体（闸门报告、冲突清单）。

    ``kind`` 是 MCP 工具对外的字符串拒绝 code（``refusals.CODES`` 里的一个），跟 ``code`` 不是一回事；
    子类各有默认值，抛出处可以用 ``kind=`` 换成更细的（如 ``Conflict(..., kind="landing_busy")``）。
    """

    code = 422
    kind = "invalid"

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        payload: dict[str, Any] | None = None,
        kind: str | None = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        if kind is not None:
            self.kind = kind
        self.payload: dict[str, Any] = dict(payload or {})


class Invalid(ContributionError):
    code = 422
    kind = "invalid"


class NotFound(ContributionError):
    code = 404
    kind = "not_found"


class Forbidden(ContributionError):
    code = 403
    kind = "forbidden"


class Conflict(ContributionError):
    code = 409
    kind = "wrong_status"


class RateLimited(ContributionError):
    code = 429
    kind = "rate_limited"


@dataclass(frozen=True, slots=True)
class Contribution:
    id: int
    created_at: str
    updated_at: str
    author: str
    channel: str
    agent_name: str | None
    type: str
    target_basename: str | None
    target_dir: str
    quote: str | None
    quote_section: str | None
    quote_found: bool | None
    description: str
    suggestion: str | None
    evidence_refs: list[dict[str, Any]]
    base_version: str | None
    status: str
    triage_status: str
    triage_result: dict[str, Any] | None
    triage_attempts: int
    reviewed_by: str | None
    reviewed_at: str | None
    review_note: str | None
    claimed_by: str | None
    claimed_at: str | None
    claim_expires_at: str | None
    resolved_by: str | None
    resolved_at: str | None
    commit_sha: str | None
    author_seen: bool
    reopen_count: int
    #: 机器人提的（Lark 报告缺陷）：``author`` 是 ``bot:<名称>``，这里是机器人的 id、报告人的 open_id 与当时的姓名；
    #: 网页与 MCP 提的三项都是 ``None``
    bot_id: int | None = None
    reporter_id: str | None = None
    reporter_name: str | None = None

    @property
    def is_open(self) -> bool:
        return self.status in OPEN

    def fields(self) -> dict[str, Any]:
        """详情里原样给出的那些列。预处理结果另由 triage 按查看人过滤后给。"""
        return {name: getattr(self, name) for name in _DETAIL_FIELDS}


_DETAIL_FIELDS = (
    "id",
    "created_at",
    "updated_at",
    "author",
    "channel",
    "agent_name",
    "type",
    "target_basename",
    "target_dir",
    "quote",
    "quote_section",
    "quote_found",
    "description",
    "suggestion",
    "evidence_refs",
    "base_version",
    "status",
    "triage_status",
    "reviewed_by",
    "reviewed_at",
    "review_note",
    "claimed_by",
    "claimed_at",
    "claim_expires_at",
    "resolved_by",
    "resolved_at",
    "commit_sha",
    "reopen_count",
    "bot_id",
    "reporter_id",
    "reporter_name",
)


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


def _row(r: sqlite3.Row) -> Contribution:
    refs = _loads(r["evidence_refs"], [])
    result = _loads(r["triage_result"], None)
    return Contribution(
        id=r["id"],
        created_at=r["created_at"],
        updated_at=r["updated_at"],
        author=r["author"],
        channel=r["channel"],
        agent_name=r["agent_name"],
        type=r["type"],
        target_basename=r["target_basename"],
        target_dir=r["target_dir"],
        quote=r["quote"],
        quote_section=r["quote_section"],
        quote_found=None if r["quote_found"] is None else bool(r["quote_found"]),
        description=r["description"],
        suggestion=r["suggestion"],
        evidence_refs=refs if isinstance(refs, list) else [],
        base_version=r["base_version"],
        status=r["status"],
        triage_status=r["triage_status"],
        triage_result=result if isinstance(result, dict) else None,
        triage_attempts=r["triage_attempts"],
        reviewed_by=r["reviewed_by"],
        reviewed_at=r["reviewed_at"],
        review_note=r["review_note"],
        claimed_by=r["claimed_by"],
        claimed_at=r["claimed_at"],
        claim_expires_at=r["claim_expires_at"],
        resolved_by=r["resolved_by"],
        resolved_at=r["resolved_at"],
        commit_sha=r["commit_sha"],
        author_seen=bool(r["author_seen"]),
        reopen_count=r["reopen_count"],
        bot_id=r["bot_id"],
        reporter_id=r["reporter_id"],
        reporter_name=r["reporter_name"],
    )


def get(conn: sqlite3.Connection, contribution_id: int) -> Contribution | None:
    row = conn.execute(
        "SELECT * FROM contribution WHERE id = ?", (int(contribution_id),)
    ).fetchone()
    return None if row is None else _row(row)


# ── 谁能看、谁能审 ─────────────────────────────────────────────────


def can_see(viewer: Viewer, c: Contribution) -> bool:
    """admin 不靠 ``is_admin`` 整体绕过 ``can_see_dir``——admin 的目录范围也可能
    被收窄（``dir_allowlist``，给预处理 agent 用的那种；或者角色规则本身被改窄，A-16），不然按 id
    能打开、列表（``list_view`` 走的 ``write_granted``，同样先过 ``can_see_dir``）里却看不到，
    两边对不上。``write_granted`` 已经把「看得见 ∧（admin ∨ 写规则放行）」这两层都判了，这里
    不用再单独问 ``is_admin``。"""
    if viewer.user_id is None:
        return False
    return c.author == viewer.user_id or viewer.write_granted(c.target_dir)


def can_review(viewer: Viewer, c: Contribution) -> bool:
    """pending 上的决定：能写这个目录，且不是自己提的（admin 可自批）。"""
    if viewer.user_id is None or not viewer.write_granted(c.target_dir):
        return False
    return c.author != viewer.user_id or viewer.is_admin


def can_work(viewer: Viewer, c: Contribution) -> bool:
    """todo 池：能写这个目录就能认领、修、判定无需修改。"""
    return viewer.user_id is not None and viewer.write_granted(c.target_dir)


def visible(conn: sqlite3.Connection, viewer: Viewer, contribution_id: int) -> Contribution:
    c = get(conn, contribution_id)
    if c is None or not can_see(viewer, c):
        raise NotFound(NOT_FOUND)
    return c


def require_writable(viewer: Viewer) -> None:
    """审核 / 待修复动作的第一道：只读 token 一律 403，admin 也一样。

    放在「看得见」之后（看不见的仍是 404，不泄露存在）、一切状态判断与写库之前。
    """
    if not viewer.write_allowed:
        raise Forbidden(READ_ONLY_REVIEW, kind="read_only_token")


def _now(now: datetime.datetime | None) -> datetime.datetime:
    """统一成带 CST 时区的那一刻。

    ``now`` 为 naive（没有 tzinfo）时按 **CST 的挂钟时间**处理，不借道 ``astimezone`` 在
    self 是 naive 时「按系统本地时区」那条隐式规则——服务器系统时区不一定是 CST（比如部署在
    UTC 的机器），借那条隐式规则换算就会悄悄错开 8 小时。调用方传一个 naive datetime 进来时，
    多半是把它当成「已经是北京时间」在用（测试、CLI 都这么写），这里就该照这个意思来。"""
    if now is None:
        return datetime.datetime.now(CST)
    if now.tzinfo is None:
        return now.replace(tzinfo=CST)
    return now.astimezone(CST)


def claim_holder(c: Contribution, *, now: datetime.datetime | None = None) -> str | None:
    """这一刻谁认领着。过期的认领（worker 还没来得及释放）当作没人认领。"""
    if not c.claimed_by:
        return None
    if c.claim_expires_at and c.claim_expires_at < now_iso(_now(now)):
        return None
    return c.claimed_by


def within_reopen(c: Contribution, *, now: datetime.datetime | None = None) -> bool:
    stamp = c.resolved_at or c.reviewed_at or c.updated_at
    try:
        when = datetime.datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return False
    return _now(now) - when <= datetime.timedelta(days=REOPEN_DAYS)


def _claim_fresh(c: Contribution, *, now: datetime.datetime | None = None) -> bool:
    """这条待修复是不是刚被认领 / 续过（``LANDING_HOLD_MINUTES`` 之内，**含恰好到点的那一刻**）——
    ``release`` 与 ``actions_for`` 共用同一个判法，不要走岔。边界取闭区间
    是跟 ``release`` 原子核验那句 ``claimed_at < now − 窗口`` 对齐：恰好十分钟时那句 UPDATE 打不中
    （会按 CLAIM_FRESH 报回），这里也判「新鲜」，按钮不画、快照预判先拦，三处同一条边。"""
    if not c.claimed_at:
        return False
    try:
        since = datetime.datetime.fromisoformat(c.claimed_at)
    except (TypeError, ValueError):
        return False
    return _now(now) - since <= datetime.timedelta(minutes=LANDING_HOLD_MINUTES)


def actions_for(
    viewer: Viewer,
    c: Contribution,
    *,
    layout: Layout,
    triage_available: bool = True,
    now: datetime.datetime | None = None,
) -> list[str]:
    """调用者此刻能对这条贡献做的动作（顺序固定为 VERBS 的顺序）。

    只读 token 一个审核 / 待修复动作都没有（``require_writable``），只剩提交人自己的撤回、重新打开。

    ``adopt`` / ``fix`` 另外还要过路径闸门的硬墙：``target_dir`` 若是
    ``gates.never_writable`` 永远拦着的目录（如 ``sensitive/``），哪怕 ``can_write_dir`` 放行（写规则
    配成了全库放行、或调用者是 admin），也不画出这两个动词——跟 plan 1「能写」的口径一致
    （``writeback.counts.can_write_somewhere`` 同样排除这类目录），点了也只会收到引擎的 422。
    """
    me = viewer.user_id
    writer = viewer.write_allowed
    out: set[str] = set()
    if c.status == "pending":
        if writer and can_review(viewer, c):
            if viewer.can_write_dir(c.target_dir) and not never_writable(c.target_dir, layout):
                out.add("adopt")
            out |= {"todo", "reject"}
            if triage_available:
                out.add("retriage")
        if me is not None and c.author == me:
            out.add("withdraw")
    elif c.status == "todo" and writer and can_work(viewer, c):
        holder = claim_holder(c, now=now)
        if holder is None:
            out.add("claim")
        if holder in (None, me):
            out.add("close")
            if viewer.can_write_dir(c.target_dir) and not never_writable(c.target_dir, layout):
                out.add("fix")
        if holder == me:
            out.add("release")
        elif holder is not None and viewer.is_admin and not _claim_fresh(c, now=now):
            # admin 释放别人的认领：刚认领 / 刚续过的那几分钟窗口里点了只会撞
            # CLAIM_FRESH 的 409，不该画出这个按钮；持有人自己释放
            # 随时可以，不受这个窗口限制（跟 ``release`` 自己的判法一致）。
            out.add("release")
    elif c.status in CLOSED and me is not None and c.author == me and within_reopen(c, now=now):
        out.add("reopen")
    return [v for v in VERBS if v in out]


# ── 提交 ─────────────────────────────────────────────────────────

#: 「引文在当前版本里找没找到」：页面上选中的是渲染后的文字，反引号、方括号、强调符号、表格竖线都
#: 没了，空白也可能变了——两边都去掉这些再比（「空白归一后比」）。对不上不拒收，只标出来。
_MARKUP = re.compile(r"[\s*_`#>|\[\]~]+")


def _norm(text: str | None) -> str:
    return _MARKUP.sub("", text or "")


def _limit(label: str, text: str | None, maximum: int) -> None:
    if text and len(text) > maximum:
        raise Invalid(f"{label}最多 {maximum} 字（这次 {len(text)} 字）")


def _directory(conn: sqlite3.Connection, viewer: Viewer, directory: str | None) -> str:
    raw = (directory or "").strip()
    if not raw:
        raise Invalid("「缺了什么」要给 basename，或者给 directory（挂在哪个目录）")
    try:
        folder = normalize_dir("" if raw in (".", "/", "./") else raw) or ROOT
    except BadPath as exc:
        raise Invalid(str(exc)) from exc
    if folder != ROOT and any(seg.startswith(".") for seg in folder.split("/")):
        raise Invalid("目录里不许有以 . 开头的段")
    if not viewer.can_see_dir(folder):
        raise NotFound(f"目录 {folder} 不存在，或不在你的可见范围内")
    # 改用 gates.never_writable 而不是只认 sensitive/ 这一种硬墙——路径闸门
    # 永远拦着的目录不止它一个（比如顶层 user/，本地专用、同样不入库），都该在这里一并挡住，
    # 不能靠侥幸漏过去、最后被引擎的 422 打回来。
    if never_writable(folder, layout_of(conn)):
        raise Invalid(f"{folder} 不入库，不能往那里挂贡献")
    return folder


def _initial_triage(settings: Any) -> str:
    return "queued" if triage_on(settings) else "skipped"


def submitted_today(
    conn: sqlite3.Connection, username: str, *, now: datetime.datetime | None = None
) -> int:
    """这个人今天（北京时间的自然日）已经提了几条。"""
    start = _now(now).replace(hour=0, minute=0, second=0, microsecond=0)
    return conn.execute(
        "SELECT count(*) FROM contribution WHERE author = ? AND created_at >= ?",
        (username, start.isoformat(timespec="seconds")),
    ).fetchone()[0]


def submit(
    conn: sqlite3.Connection,
    settings: Any,
    viewer: Viewer,
    *,
    type: str,  # noqa: A002 —— 与 HTTP / MCP 的参数同名
    description: str,
    basename: str | None = None,
    directory: str | None = None,
    quote: str | None = None,
    quote_section: str | None = None,
    suggestion: str | None = None,
    evidence: Any = None,
    channel: str = "web",
    agent_name: str | None = None,
    bot_id: int | None = None,
    reporter_id: str | None = None,
    reporter_name: str | None = None,
    now: datetime.datetime | None = None,
) -> Contribution:
    """提一条贡献。任何登录用户，针对自己看得见的文档或目录；只读 token 也能提。

    ``bot_id`` / ``reporter_id`` / ``reporter_name``：Lark 机器人代人提的（``viewer`` 是机器人署名的 Viewer）——
    机器人的 id、报告人的 open_id、当时的姓名；原样记下，不参与任何判断。网页与 MCP 不给，三列留空。"""
    if viewer.user_id is None:
        raise Forbidden("提交贡献要先登录", kind="unauthenticated")
    if channel not in ("web", "mcp"):
        raise ValueError(f"未知的 channel：{channel}")
    kind = (type or "").strip()
    if kind not in TYPES:
        raise Invalid(f"type 只能是 {' / '.join(TYPES)}")
    desc = (description or "").strip()
    if not desc:
        raise Invalid("description 必填：说清哪里不对")
    _limit("说明", desc, DESCRIPTION_MAX)
    quote_text = (quote or "").strip() or None
    _limit("引文", quote_text, QUOTE_MAX)
    section = (quote_section or "").strip() or None
    _limit("小节标题", section, SECTION_MAX)
    sugg = (suggestion or "").strip() or None
    _limit("建议写法", sugg, SUGGESTION_MAX)
    refs = normalize_evidence(evidence if isinstance(evidence, list) else None)[:MAX_EVIDENCE]
    for ref in refs:
        _limit("证据的 value", ref.get("value"), EVIDENCE_TEXT_MAX)
        _limit("证据的 note", ref.get("note"), EVIDENCE_TEXT_MAX)

    name = (basename or "").strip()
    target: str | None = None
    base_version: str | None = None
    found: bool | None = None
    if name:
        doc = get_doc(conn, viewer=viewer, basename=name)
        if doc is None:
            raise NotFound(f"{name} 不存在，或不在你的可见范围内")
        target, target_dir, base_version = doc.basename, dir_for_path(doc.path), doc.version
        if quote_text:
            found = _norm(quote_text) in _norm(doc.body)
    else:
        if kind != "missing":
            raise Invalid("要指出是哪一篇（basename）；只有「缺了什么」可以不挂文档、只给目录")
        target_dir = _directory(conn, viewer, directory)

    if submitted_today(conn, viewer.user_id, now=now) >= DAILY_LIMIT:
        raise RateLimited(f"每人每天最多提 {DAILY_LIMIT} 条贡献，明天再来")

    stamp = now_iso(_now(now))
    triage = _initial_triage(settings)
    with rebuild_transaction(conn):  # 一起成或一起不成：收了却报失败，对方会再提一遍
        cur = conn.execute(
            "INSERT INTO contribution (created_at, updated_at, author, channel, agent_name, type, "
            "target_basename, target_dir, quote, quote_section, quote_found, description, suggestion, "
            "evidence_refs, base_version, triage_status, bot_id, reporter_id, reporter_name) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                stamp,
                stamp,
                viewer.user_id,
                channel,
                agent_name,
                kind,
                target,
                target_dir,
                quote_text,
                section,
                None if found is None else int(found),
                desc,
                sugg,
                json.dumps(refs, ensure_ascii=False),
                base_version,
                triage,
                bot_id,
                reporter_id,
                reporter_name,
            ),
        )
        cid = int(cur.lastrowid)
        record_event(conn, cid, viewer.user_id, "submit", {"channel": channel}, now=now)
        if triage == "skipped":
            record_event(conn, cid, SYSTEM, "triage_skipped", {}, now=now)
        audit.record(
            conn,
            actor=viewer.user_id,
            action="contribution_submit",
            detail={
                "id": cid,
                "type": kind,
                "channel": channel,
                "target": target,
                "dir": target_dir,
                "description_len": len(desc),
            },
            now=now,
        )
    got = get(conn, cid)
    assert got is not None
    return got


# ── 时间线与未读 ─────────────────────────────────────────────────


def record_event(
    conn: sqlite3.Connection,
    contribution_id: int,
    actor: str,
    action: str,
    detail: dict[str, Any] | None = None,
    *,
    now: datetime.datetime | None = None,
) -> None:
    conn.execute(
        "INSERT INTO contribution_event (contribution_id, ts, actor, action, detail) VALUES (?,?,?,?,?)",
        (
            int(contribution_id),
            now_iso(_now(now)),
            actor,
            action,
            json.dumps(detail or {}, ensure_ascii=False, default=str),
        ),
    )


def events(conn: sqlite3.Connection, contribution_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, ts, actor, action, detail FROM contribution_event "
        "WHERE contribution_id = ? ORDER BY id",
        (int(contribution_id),),
    ).fetchall()
    out = []
    for r in rows:
        detail = _loads(r["detail"], {})
        out.append(
            {
                "id": r["id"],
                "ts": r["ts"],
                "actor": r["actor"],
                "action": r["action"],
                "detail": detail if isinstance(detail, dict) else {},
            }
        )
    return out


def mark_seen(conn: sqlite3.Connection, viewer: Viewer, c: Contribution) -> None:
    """提交人打开详情即已读。别人打开不算。

    带上调用者手里那份快照的 ``updated_at`` / ``status`` 做条件 UPDATE：
    这期间要是这条贡献又被别的动作改过（比如刚好转去了待修复），就不拿一份过时的「已读」去盖掉
    它——宁可这次不标，下次打开最新版本时自然会再标一次。
    """
    if viewer.user_id is None or c.author != viewer.user_id or c.author_seen:
        return
    conn.execute(
        "UPDATE contribution SET author_seen = 1 WHERE id = ? AND updated_at = ? AND status = ?",
        (c.id, c.updated_at, c.status),
    )


# ── 状态转换 ─────────────────────────────────────────────────────


def _change(
    conn: sqlite3.Connection,
    c: Contribution,
    *,
    expect: tuple[str, ...],
    assignments: str,
    params: tuple[Any, ...],
    actor: str,
    action: str,
    detail: dict[str, Any] | None = None,
    now: datetime.datetime | None = None,
    extra_where: str = "",
    extra_params: tuple[Any, ...] = (),
) -> Contribution:
    """条件 UPDATE：状态还是 expect 之一才改；改成了记一笔时间线，动手的不是提交人就标未读。

    ``assignments`` 只来自本模块的字面量，从不拼用户输入。``extra_where`` 同样只能是本模块拼好的
    字面量 SQL 片段（形如 ``" AND claimed_by = ?"``），绑定值一律走 ``extra_params``，不拼进字符串
    ——给需要在**同一句** UPDATE 里原子核验更多条件的调用方（比如 ``release`` 的持有人 / 新鲜度
    判断）：先读一份快照判完条件、隔了几行代码才真正 UPDATE，中间就有机会被
    另一个请求抢先改掉，判断的和改的不是同一时刻的数据。
    """
    stamp = now_iso(_now(now))
    marks = ", ".join("?" * len(expect))
    seen = ", author_seen = 0" if actor != c.author else ""
    # 别人正在采纳落库（hold_for_landing 的占位没过期）：离开 pending 的转换一律不动
    held = " AND NOT (status = 'pending' AND claimed_by IS NOT NULL AND claimed_by <> ? AND claim_expires_at >= ?)"
    cur = conn.execute(
        f"UPDATE contribution SET {assignments}, updated_at = ?{seen} "
        f"WHERE id = ? AND status IN ({marks}){held}{extra_where}",
        (*params, stamp, c.id, *expect, actor, stamp, *extra_params),
    )
    if cur.rowcount != 1:
        fresh = get(conn, c.id)
        if fresh is not None and fresh.status == "pending" and fresh.claimed_by not in (None, actor):
            raise Conflict(LANDING_BUSY, kind="landing_busy")
        current = fresh.status if fresh is not None else "已删除"
        raise Conflict(f"这条贡献的状态已经变了（现在是 {current}），刷新后再看")
    record_event(conn, c.id, actor, action, detail, now=now)
    got = get(conn, c.id)
    assert got is not None
    return got


def _expiry(settings: Any, now: datetime.datetime | None) -> str:
    days = int(getattr(settings, "claim_days", 7) or 7)
    return now_iso(_now(now) + datetime.timedelta(days=days))


def _reviewable(conn: sqlite3.Connection, viewer: Viewer, contribution_id: int) -> Contribution:
    c = visible(conn, viewer, contribution_id)
    require_writable(viewer)
    if c.status != "pending":
        raise Conflict(f"只有待审核的贡献能这么处理，当前是 {c.status}")
    if not can_review(viewer, c):
        raise Forbidden(NOT_REVIEWER, kind="not_reviewer")
    return c


def _workable(conn: sqlite3.Connection, viewer: Viewer, contribution_id: int) -> Contribution:
    c = visible(conn, viewer, contribution_id)
    require_writable(viewer)
    if c.status != "todo":
        raise Conflict(f"只有待修复的贡献能这么处理，当前是 {c.status}")
    if not can_work(viewer, c):
        raise Forbidden(NO_WRITE_GRANT, kind="no_write_grant")
    return c


def withdraw(
    conn: sqlite3.Connection, viewer: Viewer, contribution_id: int, *, now: datetime.datetime | None = None
) -> Contribution:
    c = visible(conn, viewer, contribution_id)
    if c.author != viewer.user_id:
        raise Forbidden("只有提交人能撤回")
    if c.status != "pending":
        raise Conflict("只能撤回还没审的贡献")
    return _change(
        conn,
        c,
        expect=("pending",),
        assignments=(
            "status = 'withdrawn', "
            "triage_status = CASE WHEN triage_status = 'queued' THEN 'skipped' ELSE triage_status END, "
            # 顺带清掉落库占位（hold_for_landing 留下、已经过期或是自己的那种，
            # 不会是别人没过期的——见 _change 的 held 子句）——不然撤回之后这一行还挂着一个
            # 早就没意义的 claimed_by，跟 mark_landed 成功路径清它的做法不一致。
            "claimed_by = NULL, claimed_at = NULL, claim_expires_at = NULL"
        ),
        params=(),
        actor=viewer.user_id or "?",
        action="withdraw",
        now=now,
    )


def reopen(
    conn: sqlite3.Connection,
    settings: Any,
    viewer: Viewer,
    contribution_id: int,
    note: str,
    *,
    now: datetime.datetime | None = None,
) -> Contribution:
    c = visible(conn, viewer, contribution_id)
    if c.author != viewer.user_id:
        raise Forbidden("只有提交人能重新打开")
    if c.status not in CLOSED:
        raise Conflict("只有已落库、已修复、已驳回的贡献能重新打开")
    text = (note or "").strip()
    if not text:
        raise Invalid("重新打开要写理由")
    _limit("重新打开理由", text, DESCRIPTION_MAX)
    if not within_reopen(c, now=now):
        raise Conflict(f"处理完已超过 {REOPEN_DAYS} 天，不能再重新打开；有新问题请另提一条")
    triage = _initial_triage(settings)
    got = _change(
        conn,
        c,
        expect=CLOSED,
        assignments=(
            "status = 'pending', triage_status = ?, triage_result = NULL, triage_attempts = 0, "
            "reviewed_by = NULL, reviewed_at = NULL, review_note = NULL, "
            "claimed_by = NULL, claimed_at = NULL, claim_expires_at = NULL, "
            "resolved_by = NULL, resolved_at = NULL, commit_sha = NULL, "
            "reopen_count = reopen_count + 1"
        ),
        params=(triage,),
        actor=viewer.user_id or "?",
        action="reopen",
        detail={"note": text},
        now=now,
    )
    if triage == "skipped":
        record_event(conn, c.id, SYSTEM, "triage_skipped", {}, now=now)
    audit.record(
        conn,
        actor=viewer.user_id or "?",
        action="contribution_reopen",
        detail={"id": c.id, "note_len": len(text)},
        now=now,
    )
    return got


def send_to_todo(
    conn: sqlite3.Connection,
    settings: Any,
    viewer: Viewer,
    contribution_id: int,
    *,
    note: str = "",
    claim: bool = False,
    now: datetime.datetime | None = None,
) -> Contribution:
    """转入待修复：问题成立，要核实或要改。``claim`` 同时由自己认领（MCP 上改草稿就走这条）。"""
    c = _reviewable(conn, viewer, contribution_id)
    me = viewer.user_id or "?"
    text = (note or "").strip()
    _limit("转待修复备注", text, DESCRIPTION_MAX)
    stamp = now_iso(_now(now))
    if claim:
        assignments = (
            "status = 'todo', reviewed_by = ?, reviewed_at = ?, review_note = ?, "
            "claimed_by = ?, claimed_at = ?, claim_expires_at = ?"
        )
        params: tuple[Any, ...] = (me, stamp, text or None, me, stamp, _expiry(settings, now))
    else:
        assignments = (
            "status = 'todo', reviewed_by = ?, reviewed_at = ?, review_note = ?, "
            "claimed_by = NULL, claimed_at = NULL, claim_expires_at = NULL"
        )
        params = (me, stamp, text or None)
    got = _change(
        conn,
        c,
        expect=("pending",),
        assignments=assignments,
        params=params,
        actor=me,
        action="todo",
        detail={"note": text} if text else {},
        now=now,
    )
    audit.record(
        conn, actor=me, action="contribution_review", detail={"id": c.id, "action": "todo", "claim": claim}, now=now
    )
    if claim:
        record_event(conn, c.id, me, "claim", {}, now=now)
        audit.record(conn, actor=me, action="todo_claim", detail={"id": c.id, "auto": False}, now=now)
    return got


def reject(
    conn: sqlite3.Connection,
    viewer: Viewer,
    contribution_id: int,
    note: str,
    *,
    now: datetime.datetime | None = None,
) -> Contribution:
    c = _reviewable(conn, viewer, contribution_id)
    text = (note or "").strip()
    if not text:
        raise Invalid("驳回必须写理由，提交人会看到")
    _limit("驳回理由", text, DESCRIPTION_MAX)
    me = viewer.user_id or "?"
    stamp = now_iso(_now(now))
    got = _change(
        conn,
        c,
        expect=("pending",),
        assignments=(
            "status = 'rejected', reviewed_by = ?, reviewed_at = ?, review_note = ?, "
            "resolved_by = ?, resolved_at = ?, "
            # 同 withdraw，离开 pending 时顺带清掉落库占位，不留给已驳回的行。
            "claimed_by = NULL, claimed_at = NULL, claim_expires_at = NULL"
        ),
        params=(me, stamp, text, me, stamp),
        actor=me,
        action="reject",
        detail={"note": text},
        now=now,
    )
    audit.record(conn, actor=me, action="contribution_review", detail={"id": c.id, "action": "reject"}, now=now)
    return got


def retriage(
    conn: sqlite3.Connection,
    settings: Any,
    viewer: Viewer,
    contribution_id: int,
    *,
    now: datetime.datetime | None = None,
) -> Contribution:
    """重新排队预处理。不是状态变化：不置未读。"""
    c = _reviewable(conn, viewer, contribution_id)
    if not triage_on(settings):
        raise Conflict(
            "预处理没开（「系统设置 → 其它」里没打开，或没有配置模型），不能预处理"
            "（可以直接转待修复，或在编辑器里改好再采纳）"
        )
    if c.triage_status in ("queued", "running"):
        raise Conflict("已经在排队或正在预处理，稍后再看")
    cur = conn.execute(
        "UPDATE contribution SET triage_status = 'queued', triage_attempts = 0, triage_result = NULL, "
        "updated_at = ? WHERE id = ? AND status = 'pending' AND triage_status NOT IN ('queued', 'running')",
        (now_iso(_now(now)), c.id),
    )
    if cur.rowcount != 1:
        raise Conflict("这条贡献的状态已经变了，刷新后再看")
    me = viewer.user_id or "?"
    record_event(conn, c.id, me, "retriage", {}, now=now)
    audit.record(conn, actor=me, action="contribution_review", detail={"id": c.id, "action": "retriage"}, now=now)
    got = get(conn, c.id)
    assert got is not None
    return got


def claim(
    conn: sqlite3.Connection,
    settings: Any,
    viewer: Viewer,
    contribution_id: int,
    *,
    now: datetime.datetime | None = None,
    auto: bool = False,
) -> Contribution:
    """认领一条待修复。自己已经认领着就原样返回；别人认领着（没过期）就拒。

    ``auto=True``：修复 / 判定无需修改时顺带认领，时间线记 ``{auto: true}``；自己已经认领着就**续一下**
    （``claimed_at`` 记成现在、到期往后顺延），落库那几分钟里 admin 释放不了它（``release`` 的
    ``CLAIM_FRESH``）。
    """
    c = _workable(conn, viewer, contribution_id)
    me = viewer.user_id or "?"
    holder = claim_holder(c, now=now)
    stamp = now_iso(_now(now))
    if holder == me:
        if auto:
            cur = conn.execute(
                "UPDATE contribution SET claimed_at = ?, claim_expires_at = ? "
                "WHERE id = ? AND status = 'todo' AND claimed_by = ?",
                (stamp, _expiry(settings, now), c.id, me),
            )
            # 这句续认领的 UPDATE 以前不看 rowcount——如果这一刻之前它已经被
            # 别人释放了（或刚好被 worker 判定过期后释放），续期会悄悄打在 0 行上，却还是把
            # 这份（没续成的）旧快照原样还给调用者，让它以为续上了。rowcount 不是 1 就说明
            # 认领已经不在了，老老实实报冲突，不装作成功。
            if cur.rowcount != 1:
                raise Conflict("续认领时发现这条待修复已经不是你的了，刷新后再看", kind="claimed_by_other")
            got = get(conn, c.id)
            assert got is not None
            return got
        return c
    if holder is not None:
        raise Conflict(f"这条待修复已被 {holder} 认领", kind="claimed_by_other")
    seen = ", author_seen = 0" if me != c.author else ""
    cur = conn.execute(
        f"UPDATE contribution SET claimed_by = ?, claimed_at = ?, claim_expires_at = ?, updated_at = ?{seen} "
        "WHERE id = ? AND status = 'todo' AND (claimed_by IS NULL OR claimed_by = ? OR claim_expires_at < ?)",
        (me, stamp, _expiry(settings, now), stamp, c.id, me, stamp),
    )
    if cur.rowcount != 1:
        raise Conflict("这条待修复刚被别人认领了，刷新后再看", kind="claimed_by_other")
    record_event(conn, c.id, me, "claim", {"auto": True} if auto else {}, now=now)
    audit.record(conn, actor=me, action="todo_claim", detail={"id": c.id, "auto": auto}, now=now)
    got = get(conn, c.id)
    assert got is not None
    return got


def release(
    conn: sqlite3.Connection,
    viewer: Viewer,
    contribution_id: int,
    *,
    note: str = "",
    now: datetime.datetime | None = None,
) -> Contribution:
    """释放认领：认领者自己随时能放；admin 释放别人的，但刚认领 / 刚续过（``LANDING_HOLD_MINUTES``
    之内）的不行——修复是先认领再落库，那几分钟里被释放、别人随即判定无需修改，就会「落了库又标成驳回」
    。"""
    c = visible(conn, viewer, contribution_id)
    require_writable(viewer)
    if c.status != "todo":
        raise Conflict(f"只有待修复的贡献能释放认领，当前是 {c.status}")
    if not c.claimed_by:
        raise Conflict("这条待修复还没人认领")
    me = viewer.user_id or "?"
    holder = c.claimed_by
    if holder != me and not viewer.is_admin:
        raise Forbidden("只有认领者或 admin 能释放认领", kind="not_claimer")
    # 这里的「快照先判一遍」只是给个痛快的错误信息（不用白等一次 UPDATE）；真正说了算的是下面
    # _change 里原子核验的 extra_where——旧写法只在这一刻的快照上判「新鲜不新鲜」，
    # 判完到真正 UPDATE 之间如果持有人刚好续了认领（或者这条早就过期、已经被别人重新认领），
    # 快照已经不是当下的事实，UPDATE 还是会照旧把它清空、而且把 holder 记成快照里那个旧名字——
    # 该拦的没拦住，还可能张冠李戴。
    if holder != me and _claim_fresh(c, now=now):
        raise Conflict(CLAIM_FRESH, kind="claim_fresh")
    text = (note or "").strip()
    _limit("释放备注", text, DESCRIPTION_MAX)
    detail: dict[str, Any] = {"note": text, "holder": holder} if text else {"holder": holder}
    extra_where = " AND claimed_by = ?"
    extra_params: tuple[Any, ...] = (holder,)
    if holder != me:
        # admin 释放别人的：claimed_at 必须比「现在 − LANDING_HOLD_MINUTES」更早，跟上面的快照
        # 判断同一个口径，但这次是绑进这句 UPDATE 自己的 WHERE，跟「清空」原子生效。
        threshold = now_iso(_now(now) - datetime.timedelta(minutes=LANDING_HOLD_MINUTES))
        extra_where += " AND claimed_at < ?"
        extra_params += (threshold,)
    try:
        got = _change(
            conn,
            c,
            expect=("todo",),
            assignments="claimed_by = NULL, claimed_at = NULL, claim_expires_at = NULL",
            params=(),
            actor=me,
            action="release",
            detail=detail,
            now=now,
            extra_where=extra_where,
            extra_params=extra_params,
        )
    except Conflict:
        fresh = get(conn, c.id)
        if fresh is not None and fresh.status == "todo" and fresh.claimed_by:
            if fresh.claimed_by == holder:
                # 还是原来那个人持有，只是 claimed_at 比核验的那一刻更新——跟 UPDATE 同一时刻
                # 重新读到的事实都这么说，就是刚续过，不是快照过时的误判。
                raise Conflict(CLAIM_FRESH, kind="claim_fresh") from None
            raise Conflict(f"这条待修复已被 {fresh.claimed_by} 认领，刷新后再看", kind="claimed_by_other") from None
        raise
    audit.record(conn, actor=me, action="todo_release", detail={"id": c.id, "holder": holder}, now=now)
    return got


def close(
    conn: sqlite3.Connection,
    settings: Any,
    viewer: Viewer,
    contribution_id: int,
    note: str,
    *,
    now: datetime.datetime | None = None,
) -> Contribution:
    """判定无需修改（todo → rejected）。理由必填；未认领就先自动认领。"""
    c = _workable(conn, viewer, contribution_id)
    text = (note or "").strip()
    if not text:
        raise Invalid("判定无需修改要写理由，例如「核实 acme.crm@3f9c 后库里是对的」")
    _limit("判定理由", text, DESCRIPTION_MAX)
    c = claim(conn, settings, viewer, c.id, now=now, auto=True)
    me = viewer.user_id or "?"
    stamp = now_iso(_now(now))
    got = _change(
        conn,
        c,
        expect=("todo",),
        assignments="status = 'rejected', review_note = ?, resolved_by = ?, resolved_at = ?",
        params=(text, me, stamp),
        actor=me,
        action="close",
        detail={"note": text},
        now=now,
    )
    audit.record(conn, actor=me, action="contribution_review", detail={"id": c.id, "action": "close"}, now=now)
    return got


def hold_for_landing(
    conn: sqlite3.Connection, c: Contribution, actor: str, *, now: datetime.datetime | None = None
) -> None:
    """采纳落库之前给这条贡献占位：同一时刻只有一位审核人在落它，别人的驳回 / 转待修复 /
    撤回等它落完。占位带过期（``LANDING_HOLD_MINUTES``），进程崩了也会自己放开。"""
    stamp = now_iso(_now(now))
    until = now_iso(_now(now) + datetime.timedelta(minutes=LANDING_HOLD_MINUTES))
    cur = conn.execute(
        "UPDATE contribution SET claimed_by = ?, claimed_at = ?, claim_expires_at = ? "
        "WHERE id = ? AND status = 'pending' AND (claimed_by IS NULL OR claimed_by = ? OR claim_expires_at < ?)",
        (actor, stamp, until, c.id, actor, stamp),
    )
    if cur.rowcount != 1:
        fresh = get(conn, c.id)
        if fresh is None or fresh.status != "pending":
            current = fresh.status if fresh is not None else "已删除"
            raise Conflict(f"这条贡献的状态已经变了（现在是 {current}），刷新后再看")
        raise Conflict(LANDING_BUSY, kind="landing_busy")


def release_landing(conn: sqlite3.Connection, contribution_id: int, actor: str) -> None:
    """落库没成：把占位还回去（只还自己的）。"""
    conn.execute(
        "UPDATE contribution SET claimed_by = NULL, claimed_at = NULL, claim_expires_at = NULL "
        "WHERE id = ? AND status = 'pending' AND claimed_by = ?",
        (int(contribution_id), actor),
    )


def mark_landed(
    conn: sqlite3.Connection,
    contribution_id: int,
    *,
    reviewer: str,
    commit: str | None,
    note: str = "",
    draft_edited: bool = False,
    now: datetime.datetime | None = None,
) -> Contribution:
    """采纳落库成功之后收尾（pending → landed），顺带清掉落库占位。落库本身在 review.adopt。"""
    c = get(conn, contribution_id)
    if c is None:
        raise NotFound(NOT_FOUND)
    text = (note or "").strip()
    _limit("采纳备注", text, DESCRIPTION_MAX)
    stamp = now_iso(_now(now))
    got = _change(
        conn,
        c,
        expect=("pending",),
        assignments=(
            "status = 'landed', reviewed_by = ?, reviewed_at = ?, review_note = ?, "
            "resolved_by = ?, resolved_at = ?, commit_sha = ?, "
            "claimed_by = NULL, claimed_at = NULL, claim_expires_at = NULL"
        ),
        params=(reviewer, stamp, text or None, reviewer, stamp, commit),
        actor=reviewer,
        action="adopt",
        detail={"note": text, "commit": commit, "draft_edited": draft_edited},
        now=now,
    )
    audit.record(
        conn,
        actor=reviewer,
        action="contribution_review",
        detail={"id": c.id, "action": "adopt", "commit": commit},
        now=now,
    )
    return got


def mark_fixed(
    conn: sqlite3.Connection,
    contribution_id: int,
    *,
    fixer: str,
    commit: str | None,
    note: str = "",
    files: Any = (),
    touched_target: bool = True,
    now: datetime.datetime | None = None,
) -> Contribution:
    """修复落库成功之后收尾（todo → fixed）。修复可能落在别的文档上，记下来。"""
    c = get(conn, contribution_id)
    if c is None:
        raise NotFound(NOT_FOUND)
    text = (note or "").strip()
    _limit("修复备注", text, DESCRIPTION_MAX)
    stamp = now_iso(_now(now))
    got = _change(
        conn,
        c,
        expect=("todo",),
        assignments="status = 'fixed', resolved_by = ?, resolved_at = ?, commit_sha = ?",
        params=(fixer, stamp, commit),
        actor=fixer,
        action="fix",
        detail={"note": text, "commit": commit, "files": list(files), "touched_target": touched_target},
        now=now,
    )
    audit.record(
        conn,
        actor=fixer,
        action="contribution_review",
        detail={"id": c.id, "action": "fix", "commit": commit},
        now=now,
    )
    return got


def settle(
    conn: sqlite3.Connection, mark: Callable[..., Contribution], c: Contribution, **kwargs: Any
) -> tuple[str, str | None]:
    """落库之后的收尾：跑 ``mark``（``mark_landed`` / ``mark_fixed``），返回（贡献现在的状态, 没收成时要告诉人的话）。

    commit 已经推上去了。收不了尾（库正忙、那几秒里贡献被别人处理了）也不能报成落库失败：不然人会再改一遍，
    agent 会再写一遍。
    """
    try:
        with rebuild_transaction(conn):
            return mark(conn, c.id, **kwargs).status, None
    except Exception as exc:  # noqa: BLE001
        log.exception("贡献 #%s 的改动已落库，但没能收尾", c.id)
        why = str(exc) if isinstance(exc, ContributionError) else "没写进数据库，请稍后手动处理"
        fresh = get(conn, c.id) or c
        return fresh.status, f"文档已落库，不用再改一遍。贡献 #{c.id} 没能标成已处理：{why}"


def expire_claims(conn: sqlite3.Connection, *, now: datetime.datetime | None = None) -> int:
    """认领到期自动释放（worker 调）。返回释放了几条。"""
    stamp = now_iso(_now(now))
    rows = conn.execute(
        "SELECT * FROM contribution WHERE status = 'todo' AND claimed_by IS NOT NULL "
        "AND claim_expires_at IS NOT NULL AND claim_expires_at < ?",
        (stamp,),
    ).fetchall()
    n = 0
    for r in rows:
        c = _row(r)
        cur = conn.execute(
            "UPDATE contribution SET claimed_by = NULL, claimed_at = NULL, claim_expires_at = NULL, "
            "updated_at = ?, author_seen = 0 "
            "WHERE id = ? AND status = 'todo' AND claimed_by = ? AND claim_expires_at < ?",
            (stamp, c.id, c.claimed_by, stamp),
        )
        if cur.rowcount != 1:
            continue
        record_event(conn, c.id, SYSTEM, "expire", {"holder": c.claimed_by}, now=now)
        audit.record(conn, actor=SYSTEM, action="todo_expire", detail={"id": c.id, "holder": c.claimed_by}, now=now)
        n += 1
    return n


# ── 列表 ─────────────────────────────────────────────────────────


def list_view(
    conn: sqlite3.Connection, viewer: Viewer, view: str, *, limit: int = 200
) -> list[Contribution]:
    """mine 我提的；review 我能审的待审；todo 我能修的待修复；done 我这个目录处理过的。"""
    if view not in VIEWS:
        raise Invalid(f"view 只能是 {' / '.join(VIEWS)}")
    if viewer.user_id is None:
        return []
    limit = max(1, min(int(limit), 500))
    if view == "mine":
        rows = conn.execute(
            "SELECT * FROM contribution WHERE author = ? ORDER BY id DESC LIMIT ?",
            (viewer.user_id, limit),
        ).fetchall()
        return [_row(r) for r in rows]
    if view == "review":
        sql, keep = "SELECT * FROM contribution WHERE status = 'pending' ORDER BY id DESC", can_review
    elif view == "todo":
        sql, keep = "SELECT * FROM contribution WHERE status = 'todo' ORDER BY id DESC", can_work
    else:
        sql, keep = (
            "SELECT * FROM contribution WHERE status IN ('landed', 'fixed', 'rejected') "
            "ORDER BY updated_at DESC, id DESC",
            can_work,
        )
    out: list[Contribution] = []
    for r in conn.execute(sql):
        c = _row(r)
        if keep(viewer, c):
            out.append(c)
            if len(out) >= limit:
                break
    return out


def triage_brief(c: Contribution) -> dict[str, Any] | None:
    if c.triage_status == "none":
        return None
    done = c.triage_status == "done"
    result = c.triage_result or {}
    return {
        "status": c.triage_status,
        "route": result.get("route") if done else None,
        "confidence": result.get("confidence") if done else None,
    }


def item(c: Contribution, *, mine: bool = False) -> dict[str, Any]:
    """列表里的一行。字段名与 MCP list_queue 的贡献条目一致。"""
    row: dict[str, Any] = {
        "kind": "contribution",
        "id": c.id,
        "type": c.type,
        "status": c.status,
        "target": c.target_basename,
        "dir": c.target_dir,
        "summary": c.description[:SUMMARY_CHARS],
        "author": c.author,
        "created_at": c.created_at,
        "claimed_by": c.claimed_by,
        "triage": triage_brief(c),
        "bot_id": c.bot_id,
        "reporter_id": c.reporter_id,
        "reporter_name": c.reporter_name,
    }
    if mine:
        row["author_seen"] = c.author_seen
    return row


def open_on_doc(
    conn: sqlite3.Connection,
    basename: str | None,
    *,
    exclude: int | None = None,
    viewer: Viewer | None = None,
) -> list[dict[str, Any]]:
    """这篇尚未关闭的贡献（文档页与反馈对话框里列出，提交前就能看到别人是不是提过）。

    ``viewer``：给了就按它的 ``can_see_dir`` 再筛一遍，看不见 ``target_dir``
    的行滤掉——默认 ``None`` 保持现在的行为（调用方自己先判过 basename 的可见性，不筛）；后面
    的任务传 viewer 进来时，这里再把关一道。这是「这篇文档上已经有人提过」的轻量预览，门槛只是
    「看得见这个目录」，不是 ``can_see``/审核权那一套——同一个 basename 下的行 target_dir 都一样，
    这里按行筛是为了不对调用方的用法做假设（哪天换成跨目录查询也不会漏）。
    """
    if not basename:
        return []
    rows = conn.execute(
        "SELECT id, type, description, status, target_dir FROM contribution "
        "WHERE target_basename = ? AND status IN ('pending', 'todo') ORDER BY id",
        (basename,),
    ).fetchall()
    out = []
    for r in rows:
        if r["id"] == exclude:
            continue
        if viewer is not None and not viewer.can_see_dir(r["target_dir"]):
            continue
        out.append(
            {
                "id": r["id"],
                "type": r["type"],
                "description": r["description"][:SUMMARY_CHARS],
                "status": r["status"],
            }
        )
    return out
