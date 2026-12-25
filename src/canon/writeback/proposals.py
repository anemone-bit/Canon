"""提案队列。

agent 走 ``propose_edit`` 工具，人走网页「提交补充」按钮；两者产出**同一种提案
对象**，进**同一条待审队列**。

两条不对称的门槛，都是刻意的：

- **无依据直接拒收**（人和 agent 一样）；
- **agent 提案必须带可验证的源码位置或 commit**，人工提案可只写文字理由——
  agent 最易犯的错是把推测写成事实。
"""

from __future__ import annotations

import datetime
import difflib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Sequence

from canon.core import audit
from canon.core.audit import now_iso
from canon.core.db import get_meta, rebuild_transaction
from canon.core.scopes import ROOT, dir_for_path
from canon.core.zones import BadPath, normalize_dir, path_in_zone
from canon.identity.access import Viewer
from canon.query.docs import known_zones
from canon.writeback import refusals
from canon.writeback.gates import (
    NOT_OVERRIDABLE,
    GateContext,
    GateItem,
    GateResult,
    blocking,
    item_from_proposal,
    run_gates,
    run_item,
)

STATUSES = ("pending", "approved_pending_push", "merged", "rejected", "conflict")
# edit/create 改内容，delete/move 只动路径。四种共用一条队列、一个审核台、
# 一条写回路径——多开一条写口就多一个绕过闸门的地方。
KINDS = ("edit", "create", "delete", "move")
# 这两种不主张任何事实，只是搬动/删除既有文档，所以不适用「无依据拒收」。
# 它们要过的是另一道闸门：谁还在链接它（gate_inbound_links）。
KINDS_WITHOUT_EVIDENCE = ("delete", "move")
EVIDENCE_KINDS = ("source", "commit", "db", "note")
# agent 的依据里至少要有一条是这两类之一——可验证，而不是「我觉得」。
VERIFIABLE_KINDS = ("source", "commit", "db")


class Rejected(ValueError):
    """提交时就被打回，不入队。"""

    def __init__(self, message: str, gate_report: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.gate_report = gate_report or []


#: 原话
EDIT_VIA = "改内容不走提案：有写权限就直接保存（网页「编辑」或 MCP 的 write_kb），没有就提一条贡献"
NEED_WRITER = "删除和移动要由该目录的写权限者发起，可以先提一条贡献说明理由"
NOT_REVIEWER = "没有审核这条提案的权限：审核人要能写涉及的目录（移动要两头都能写），且不能审自己发起的"
COMMITTED_CANNOT_REJECT = "这条提案已经落库、只是还没推上去，不能再拒绝；要撤销请再提一条删除 / 移动，或请 admin 处理"


class NotAllowed(Rejected):
    """发起人不对：HTTP 回 403，MCP 回 ``{accepted: false, reason}``。"""


class ReadOnlyReview(PermissionError):
    """审核人看得见、也有审核权，但这一次请求是只读 token（admin 也一样）。

    审核是写（审核权 = 写权限，token 分权）。HTTP 回 403——
    不像「没有审核权」那样回 404，因为他本来就审得了，要告诉他换凭据。
    """


def _require_writable(viewer: Viewer) -> None:
    # 话术与贡献共用一句；contributions 在模块顶上 import 了本模块（normalize_evidence），只能在这里取
    from canon.writeback.contributions import READ_ONLY_REVIEW

    if not viewer.write_allowed:
        raise refusals.tag(ReadOnlyReview(READ_ONLY_REVIEW), "read_only_token")


@dataclass(frozen=True, slots=True)
class Proposal:
    id: int
    created_at: str
    updated_at: str
    author: str
    author_kind: str
    agent_name: str | None
    kind: str
    target_basename: str | None
    target_zone: str | None
    target_dir: str | None
    target_filename: str | None
    content: str
    rationale: str
    evidence_refs: list[dict[str, Any]]
    base_commit: str | None
    status: str
    gate_report: list[dict[str, Any]]
    review_note: str | None
    reviewed_by: str | None
    reviewed_at: str | None
    commit_sha: str | None
    #: 提交时目标文档的版本，落库时在锁内比对；没有这一列的旧行退回 base_commit
    base_version: str | None = None
    #: 从哪条贡献转来的删除 / 移动提案（schema v8）
    contribution_id: int | None = None
    #: 移动时在同一个 commit 里一起改写指向它的链接
    rewrite_links: bool = False
    #: 首次落库用的 Change-Type；None = 没记过，按 "proposal" 当默认
    change_type: str | None = None

    @property
    def target_path(self) -> str | None:
        """新落点。create 是新文件的位置，move 是搬过去的位置。

        edit / delete 动的是既有文件，路径要查库——见 publish.target_path_for。
        """
        if self.kind in ("create", "move"):
            if not self.target_zone or not self.target_filename:
                return None
            return path_in_zone(self.target_zone, self.target_dir, self.target_filename)
        return None

    def _safe_target_path(self) -> str | None:
        """给界面用：路径拼不出来就返回 None，不让一条坏数据把整个列表打挂。"""
        try:
            return self.target_path
        except BadPath:
            return None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "created_at": self.created_at,
            "author": self.author,
            "author_kind": self.author_kind,
            "agent_name": self.agent_name,
            "kind": self.kind,
            "target": self.target_basename or self.target_filename,
            "target_zone": self.target_zone,
            "target_dir": self.target_dir,
            "target_path": self._safe_target_path(),
            "rationale": self.rationale,
            "evidence_refs": self.evidence_refs,
            "base_commit": self.base_commit,
            "status": self.status,
            "gate_report": self.gate_report,
            "review_note": self.review_note,
            "reviewed_by": self.reviewed_by,
            "commit_sha": self.commit_sha,
            "base_version": self.base_version,
            "contribution_id": self.contribution_id,
            "rewrite_links": self.rewrite_links,
            "change_type": self.change_type,
        }


def _row(r: sqlite3.Row) -> Proposal:
    return Proposal(
        id=r["id"],
        created_at=r["created_at"],
        updated_at=r["updated_at"],
        author=r["author"],
        author_kind=r["author_kind"],
        agent_name=r["agent_name"],
        kind=r["kind"],
        target_basename=r["target_basename"],
        target_zone=r["target_zone"],
        target_dir=r["target_dir"],
        target_filename=r["target_filename"],
        content=r["content"],
        rationale=r["rationale"],
        evidence_refs=json.loads(r["evidence_refs"]),
        base_commit=r["base_commit"],
        status=r["status"],
        gate_report=json.loads(r["gate_report"]),
        review_note=r["review_note"],
        reviewed_by=r["reviewed_by"],
        reviewed_at=r["reviewed_at"],
        commit_sha=r["commit_sha"],
        base_version=r["base_version"],
        contribution_id=r["contribution_id"],
        rewrite_links=bool(r["rewrite_links"]),
        change_type=r["change_type"],
    )


def normalize_evidence(refs: Sequence[Any] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for ref in refs or []:
        if isinstance(ref, str):
            out.append({"kind": "note", "value": ref, "note": ""})
            continue
        if not isinstance(ref, dict):
            continue
        kind = str(ref.get("kind", "note")).strip().lower()
        value = str(ref.get("value", "")).strip()
        if not value:
            continue
        out.append(
            {
                "kind": kind if kind in EVIDENCE_KINDS else "note",
                "value": value,
                "note": str(ref.get("note", "")).strip(),
            }
        )
    return out


def _check_landing(
    conn: sqlite3.Connection, viewer: Viewer, zone: str | None, sub: str | None, filename: str | None
) -> tuple[str, str, str]:
    """校验「放到哪儿」。返回规范化后的 (zone, 子目录, 文件名)。

    硬墙延伸到写入侧：看不到的地方也不能往里写。判据是**目录前缀**，不是分区——落点精确到子目录，
    能不能写就按那个子目录判。
    """
    if zone not in known_zones(conn, viewer=viewer):
        if zone and not viewer.can_see_dir(zone):
            raise refusals.tag(Rejected("不能往你看不到的目录里提案"), "not_found")
        raise Rejected(f"未知的分区：{zone}（要放进新的顶层目录，zone 写 \".\"、directory 写那个目录）")
    name = (filename or "").strip()
    if not name:
        raise Rejected("要给出文件名")
    if not name.endswith(".md"):
        name = f"{name}.md"
    try:
        full = path_in_zone(zone, sub, name)
    except BadPath as exc:
        raise Rejected(str(exc)) from exc
    landing = full.rsplit("/", 1)[0] if "/" in full else ""
    if not viewer.can_see_dir(landing or ROOT):
        raise refusals.tag(Rejected("不能往你看不到的目录里提案"), "not_found")
    return zone, normalize_dir(sub), name


def submit(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    kind: str,
    content: str = "",
    rationale: str,
    evidence_refs: Sequence[Any] | None = None,
    target_basename: str | None = None,
    target_zone: str | None = None,
    target_dir: str | None = None,
    target_filename: str | None = None,
    author_kind: str = "human",
    agent_name: str | None = None,
    rewrite_links: bool = False,
    contribution_id: int | None = None,
    override_gates: bool = False,
    seen_version: str | None = None,
    now: datetime.datetime | None = None,
) -> Proposal:
    """提交提案。闸门未过或依据不足则**当场拒收，不落 pending**。

    ``seen_version`` 是提交人打开这篇时的版本：给了就要和现在的一致，否则拒收——
    他是照着旧的那一版改的，收下就会盖掉中间别人的改动。

    ``override_gates`` 只给 admin 的直接操作用：闸门照跑、结论照记，但不拦。
    调用方要自己确认权限并写审计——这个参数本身不检查身份，它只是个开关。
    """
    if viewer.user_id is None:
        raise refusals.tag(Rejected("提案必须署名，先登录"), "unauthenticated")
    if kind not in KINDS:
        raise Rejected(f"未知的提案类型：{kind}")
    if not (rationale or "").strip():
        raise Rejected("rationale 必填——说明为什么要改")

    evidence = normalize_evidence(evidence_refs)
    if kind in KINDS_WITHOUT_EVIDENCE:
        # 删除/移动不主张任何事实，「给出源码位置」在这里没有意义。
        # 它们要过的是反链那道闸门。
        pass
    elif not evidence:
        raise Rejected("无依据直接拒收：给出源码位置 / commit hash / 库内实测数据")
    elif author_kind == "agent" and not any(e["kind"] in VERIFIABLE_KINDS for e in evidence):
        raise Rejected(
            "agent 提案必须带可验证的依据（source / commit / db）——"
            "文字理由不够，最易犯的错就是把推测写成事实"
        )

    if rewrite_links and kind != "move":
        raise Rejected("只有移动（改名）能勾「一起改写反链」")
    if contribution_id is not None:
        _check_contribution(conn, viewer, contribution_id)

    base_version: str | None = None
    if kind == "create":
        target_zone, target_dir, target_filename = _check_landing(
            conn, viewer, target_zone, target_dir, target_filename
        )
    else:
        if not (target_basename or "").strip():
            raise Rejected("要改哪一篇？给出 basename")
        row = conn.execute(
            "SELECT path, zone, dir, content_sha FROM doc WHERE basename = ? AND visibility = 'public'",
            (target_basename,),
        ).fetchone()
        if row is None or not viewer.can_see_dir(row["dir"]):
            raise refusals.tag(Rejected("目标文档不存在，或不在你的可见范围内"), "not_found")
        zone = row["zone"]
        if seen_version and seen_version != row["content_sha"]:
            raise refusals.tag(Rejected("你打开之后，这篇已经被别人改过了。重新打开，在新的一版上改"), "conflict")
        # 提交时看到的那一版：落库时在锁内与磁盘比，不一致就是冲突
        base_version = row["content_sha"]
        if kind == "move":
            # 不给新落点就当成「原地改名」，不给新名字就当成「纯搬目录」。
            target_zone = target_zone or zone
            if target_filename is None:
                target_filename = row["path"].rsplit("/", 1)[-1]
            target_zone, target_dir, target_filename = _check_landing(
                conn, viewer, target_zone, target_dir, target_filename
            )
        else:
            target_zone = target_zone or zone
        if kind in ("delete", "move"):
            content = ""

    payload = {
        "kind": kind,
        "content": content,
        "target_basename": target_basename,
        "target_zone": target_zone,
        "target_dir": target_dir,
        "target_filename": target_filename,
    }
    if kind == "move" and rewrite_links:
        results = _move_with_rewrites(conn, viewer, payload)
    else:
        results = run_gates(conn, payload, viewer)
    report = [r.as_dict() for r in results]
    hard = blocking(results)
    # override_gates 是管理员提交时的开关，但它绝不能盖过 NOT_OVERRIDABLE
    # （眼下只有 path_allowed——sensitive/ 那道硬墙）。哪怕 override_gates=True，
    # 这几道闸门没过照样当场拒收，不入队；admin 真正能覆盖的只是其余那几道。
    unoverridable = [r for r in hard if r.gate in NOT_OVERRIDABLE] if override_gates else hard
    if unoverridable:
        raise refusals.tag(Rejected("；".join(r.message for r in unoverridable), report), "rejected")

    stamp = now_iso(now)
    with rebuild_transaction(conn):  # 一起成或一起不成：收了却报失败，对方会再提一遍
        cur = conn.execute(
            "INSERT INTO proposal (created_at, updated_at, author, author_kind, agent_name, kind, "
            "target_basename, target_zone, target_dir, target_filename, content, rationale, "
            "evidence_refs, base_commit, base_version, contribution_id, rewrite_links, status, gate_report) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'pending',?)",
            (
                stamp,
                stamp,
                viewer.user_id,
                author_kind,
                agent_name,
                kind,
                target_basename,
                target_zone,
                target_dir,
                target_filename,
                content,
                rationale,
                json.dumps(evidence, ensure_ascii=False),
                get_meta(conn, "commit_sha"),
                base_version,
                None if contribution_id is None else int(contribution_id),
                int(bool(rewrite_links)),
                json.dumps(report, ensure_ascii=False),
            ),
        )
        audit.record(
            conn,
            actor=viewer.user_id,
            action="proposal_submit",
            detail={"id": cur.lastrowid, "kind": kind, "author_kind": author_kind},
            now=now,
        )
    got = get(conn, int(cur.lastrowid))
    assert got is not None
    return got


def _move_with_rewrites(
    conn: sqlite3.Connection, viewer: Viewer, payload: dict[str, Any]
) -> list[GateResult]:
    """勾了 rewrite_links 的移动：反链所在文档都要是提案人能写的；闸门按「移动 + 改写后的反链」整组判。

    报告以移动那一项的八道为主（与别的提案同形）；改写后的反链文档自己过不了的 error 另加在后面，
    写清是哪一篇——admin 覆盖闸门时这些也在覆盖范围里，留痕照旧。
    """
    from canon.writeback import linkrewrite  # linkrewrite 依赖引擎；本模块被 contributions / direct 在模块顶上 import

    move = item_from_proposal(conn, payload)
    if move.path is None or move.new_path is None:
        return run_gates(conn, payload, viewer)  # 落点拼不出来：照常由闸门报
    plan = linkrewrite.plan_from_index(conn, move.basename, new_path=move.new_path)
    blocked = linkrewrite.unwritable(viewer, plan)
    if blocked:
        raise refusals.tag(NotAllowed(linkrewrite.blocked_message(viewer, blocked)), "links_blocked")
    edits = [GateItem("edit", r.basename, r.path, content=r.new_text, old_text=r.old_text) for r in plan]
    ctx = GateContext(viewer=viewer, items=(move, *edits), check_write=False)
    results = list(run_item(conn, move, ctx))
    for edit in edits:
        for r in blocking(run_item(conn, edit, ctx)):
            results.append(
                GateResult(r.gate, False, "error", f"改写反链后 [[{edit.basename}]] 过不了：{r.message}")
            )
    return results


def get(conn: sqlite3.Connection, proposal_id: int) -> Proposal | None:
    row = conn.execute("SELECT * FROM proposal WHERE id = ?", (proposal_id,)).fetchone()
    return None if row is None else _row(row)


def list_proposals(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    author: str | None = None,
    limit: int = 100,
) -> list[Proposal]:
    where, params = [], []
    if status:
        where.append("status = ?")
        params.append(status)
    if author:
        where.append("author = ?")
        params.append(author)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    rows = conn.execute(
        f"SELECT * FROM proposal {clause} ORDER BY id DESC LIMIT ?", [*params, limit]
    ).fetchall()
    return [_row(r) for r in rows]


def _set_status(
    conn: sqlite3.Connection,
    proposal_id: int,
    status: str,
    *,
    reviewer: str | None = None,
    note: str | None = None,
    commit_sha: str | None = None,
    change_type: str | None = None,
    guard_status: str | Sequence[str] | None = None,
    now: datetime.datetime | None = None,
) -> Proposal:
    """``guard_status`` 给了就只在「当前状态恰好是它（或者是它们当中的一个）」时才真的更新
    并发的两次重推／落库 race 到一起时，后到的那次不许把先到的
    那次已经改好的状态（比如 ``merged``）再改回去——WHERE 里加一道 ``AND status IN (...)``，
    对不上就是静默的空操作，下面重新 ``get`` 回来的就是（可能被别人改过的）当前真实状态，
    不是本来想设的那个；调用方（``publish.py``）靠比对返回的 ``status`` 发现这件事，没生效
    时记一笔 ``proposal_state_skipped`` 审计，不能装作什么都没发生。
    """
    if status not in STATUSES:
        raise ValueError(status)
    stamp = now_iso(now)
    sql = (
        "UPDATE proposal SET status = ?, updated_at = ?, "
        "reviewed_by = COALESCE(?, reviewed_by), reviewed_at = COALESCE(?, reviewed_at), "
        "review_note = COALESCE(?, review_note), commit_sha = COALESCE(?, commit_sha), "
        "change_type = COALESCE(?, change_type) "
        "WHERE id = ?"
    )
    params: list[object] = [
        status,
        stamp,
        reviewer,
        stamp if reviewer else None,
        note,
        commit_sha,
        change_type,
        proposal_id,
    ]
    if guard_status is not None:
        guards = (guard_status,) if isinstance(guard_status, str) else tuple(guard_status)
        sql += f" AND status IN ({', '.join('?' for _ in guards)})"
        params.extend(guards)
    conn.execute(sql, params)
    got = get(conn, proposal_id)
    if got is None:
        raise KeyError(proposal_id)
    return got


def _check_contribution(conn: sqlite3.Connection, viewer: Viewer, contribution_id: Any) -> None:
    from canon.writeback.contributions import can_see as can_see_contribution
    from canon.writeback.contributions import get as get_contribution

    try:
        c = get_contribution(conn, int(contribution_id))
    except (TypeError, ValueError):
        c = None
    if c is None or not can_see_contribution(viewer, c):
        raise Rejected("关联的贡献不存在，或不在你的可见范围内")


def _source_row(conn: sqlite3.Connection, basename: str | None) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT path, zone, dir FROM doc WHERE basename = ? AND visibility = 'public' ORDER BY path LIMIT 1",
        ((basename or "").strip(),),
    ).fetchone()


def check_initiator(
    conn: sqlite3.Connection,
    viewer: Viewer,
    *,
    kind: str,
    target_basename: str | None = None,
    target_zone: str | None = None,
    target_dir: str | None = None,
    target_filename: str | None = None,
) -> None:
    """谁能发起什么提案。在两个入口（HTTP、propose_edit）调，``submit`` 本身不判。

    admin 什么都能提；其余人只能提删除 / 移动，且要能写源目录（移动还要能写目标目录）。
    看不见的文档这里**一个字都不说**，留给 ``submit`` 报「不存在」——说「你没有写权限」等于告诉他有这篇。
    """
    if viewer.is_admin:
        return
    if kind in ("edit", "create"):
        raise refusals.tag(NotAllowed(EDIT_VIA), "wrong_tool")
    if kind not in ("delete", "move"):
        return
    row = _source_row(conn, target_basename)
    if row is None or not viewer.can_see_dir(row["dir"]):
        return
    if not viewer.write_granted(row["dir"]):
        raise refusals.tag(NotAllowed(NEED_WRITER), "no_write_grant")
    if kind == "move":
        name = (target_filename or row["path"].rsplit("/", 1)[-1]).strip()
        if not name.endswith(".md"):
            name = f"{name}.md"
        try:
            landing = path_in_zone(target_zone or row["zone"], target_dir, name)
        except BadPath:
            return  # 落点不合法由 submit 报
        if not viewer.write_granted(dir_for_path(landing)):
            raise refusals.tag(NotAllowed(NEED_WRITER), "no_write_grant")


def _involved(conn: sqlite3.Connection, p: Proposal) -> list[str] | None:
    """一份提案涉及的目录：删除 / 改内容 = 源目录；移动 = 源 + 目标；新建 = 落点。源文档已不在 → None。"""
    dirs: list[str] = []
    if p.kind in ("edit", "delete", "move"):
        row = _source_row(conn, p.target_basename)
        if row is None:
            return None
        dirs.append(row["dir"])
    if p.kind in ("create", "move"):
        path = p._safe_target_path()
        if path is None:
            return None
        dirs.append(dir_for_path(path))
    return dirs


def can_review(conn: sqlite3.Connection, viewer: Viewer, p: Proposal) -> bool:
    """审核人：admin 能审一切（含自己发起的）；其余人只审**别人发起的**删除 / 移动，
    且要能写涉及的全部目录。改内容 / 新建的提案只有 admin 审（非 admin 已经提不了）。"""
    if viewer.user_id is None:
        return False
    if viewer.is_admin:
        return True
    if p.author == viewer.user_id or p.kind not in ("delete", "move"):
        return False
    dirs = _involved(conn, p)
    return bool(dirs) and all(viewer.write_granted(d) for d in dirs)


def can_see(conn: sqlite3.Connection, viewer: Viewer, p: Proposal) -> bool:
    """能打开一份提案的：提案人、涉及目录的写权限者、admin。"""
    if viewer.user_id is None:
        return False
    if viewer.is_admin or p.author == viewer.user_id:
        return True
    return any(viewer.write_granted(d) for d in _involved(conn, p) or [])


def list_reviewable(conn: sqlite3.Connection, viewer: Viewer, *, limit: int = 100) -> list[Proposal]:
    """我能审的待审提案（``/api/proposals?scope=review``、MCP list_queue、角标）。"""
    if viewer.user_id is None:
        return []
    out = [p for p in list_proposals(conn, status="pending", limit=1000) if can_review(conn, viewer, p)]
    return out[: max(1, int(limit))]


@contextmanager
def _deciding(conn: sqlite3.Connection, seen: Proposal) -> Iterator[None]:
    """审核落笔：审计和状态在一个事务里写。拿到写锁先核对提案还是刚才看到的 ``seen``——两个人差一瞬审同一条时，
    后到的不许盖掉已经落库的结果。"""
    with rebuild_transaction(conn):
        now = get(conn, seen.id)
        if now is None or (now.status, now.commit_sha) != (seen.status, seen.commit_sha):
            what = f"现在是 {now.status}" if now else "已经不在了"
            raise refusals.tag(ValueError(f"这条提案刚刚被别人处理过，{what}，刷新后再看"), "wrong_status")
        yield


def approve(
    conn: sqlite3.Connection,
    viewer: Viewer,
    proposal_id: int,
    note: str = "",
    *,
    change_type: str | None = None,
) -> Proposal:
    """审核通过：涉及目录的另一位写权限者，或 admin；这一次请求还要可写（只读 token → ReadOnlyReview）。

    ``change_type``：管理员直接落库（``_apply_now``）传 ``"admin"``，把这条记死在提案行上
    ——重推时才认得出第一次落库用的是 ``Change-Type: admin``，不会滑回
    默认的 ``proposal``。走普通审核流程的调用不传，列保持 NULL（= "proposal"）。
    """
    current = get(conn, proposal_id)
    if current is None:
        raise KeyError(proposal_id)
    if not can_review(conn, viewer, current):
        raise refusals.tag(PermissionError(NOT_REVIEWER), "not_reviewer")
    _require_writable(viewer)
    if current.status != "pending":
        raise refusals.tag(ValueError(f"只有 pending 的提案能通过，当前是 {current.status}"), "wrong_status")
    if current.kind == "move" and current.rewrite_links and current.target_path:
        # 审核人批准时再按审核人的写权限验一遍：落库人就是他，写不了的反链落不下去
        from canon.writeback import linkrewrite

        plan = linkrewrite.plan_from_index(conn, current.target_basename or "", new_path=current.target_path)
        blocked = linkrewrite.unwritable(viewer, plan)
        if blocked:
            raise refusals.tag(
                ValueError(f"审核人也要能写全部要改写的反链。{linkrewrite.blocked_message(viewer, blocked)}"),
                "links_blocked",
            )
    with _deciding(conn, current):
        audit.record(
            conn,
            actor=viewer.user_id or "?",
            action="proposal_approve",
            detail={"id": proposal_id, "note": note},
        )
        return _set_status(
            conn,
            proposal_id,
            "approved_pending_push",
            reviewer=viewer.user_id,
            note=note,
            change_type=change_type,
        )


def reject(conn: sqlite3.Connection, viewer: Viewer, proposal_id: int, note: str) -> Proposal:
    current = get(conn, proposal_id)
    if current is None:
        raise KeyError(proposal_id)
    if not can_review(conn, viewer, current):
        raise refusals.tag(PermissionError(NOT_REVIEWER), "not_reviewer")
    _require_writable(viewer)
    if not note.strip():
        raise ValueError("拒绝必须附理由")
    if current.status in ("merged", "rejected"):
        raise refusals.tag(ValueError(f"{current.status} 的提案不能再拒绝"), "wrong_status")
    if current.status == "approved_pending_push" and current.commit_sha:
        # 已经 commit 在线上副本里、等着重推——拒绝撤不掉它，worker 照样推上去，记录却成了「已拒绝」
        raise refusals.tag(ValueError(COMMITTED_CANNOT_REJECT), "committed_cannot_reject")
    with _deciding(conn, current):
        audit.record(
            conn,
            actor=viewer.user_id or "?",
            action="proposal_reject",
            detail={"id": proposal_id, "note": note},
        )
        return _set_status(conn, proposal_id, "rejected", reviewer=viewer.user_id, note=note)


#: 这三个只会从「已通过待推送」转出去／在它上面记一笔（见 publish.py 的全部调用点）；
#: 带上这道状态守卫，并发的两次 publish / retry_push 竞争同一条提案时，后到的
#: 那次不会把先到的那次已经落定的状态（比如 merged）又改回去。
_PENDING = "approved_pending_push"


def mark_merged(conn: sqlite3.Connection, proposal_id: int, commit_sha: str) -> Proposal:
    """守卫比另外两个宽一格——落库这件事真的发生在 git 里的时候，提案可能已经被人
    拒绝了：终态必须跟 git 一致，
    不能让一个「已经落库并推送成功」的东西停在 rejected 这个谎称「没发生」的状态上。所以
    除了 ``approved_pending_push``，也放行从 ``rejected`` 转过来；``mark_conflict`` /
    ``mark_committed`` 不放这一条——它们不代表内容已经落进 git，没有这个对称的理由。
    """
    return _set_status(
        conn, proposal_id, "merged", commit_sha=commit_sha, guard_status=(_PENDING, "rejected")
    )


def mark_conflict(conn: sqlite3.Connection, proposal_id: int, note: str) -> Proposal:
    return _set_status(conn, proposal_id, "conflict", note=note, guard_status=_PENDING)


def mark_committed(conn: sqlite3.Connection, proposal_id: int, commit_sha: str) -> Proposal:
    """已 commit、还没推上去：状态不动（approved_pending_push），先把 commit 记下来。"""
    return _set_status(
        conn, proposal_id, "approved_pending_push", commit_sha=commit_sha, guard_status=_PENDING
    )


def clear_commit(conn: sqlite3.Connection, proposal_id: int) -> Proposal:
    """记下的 commit 已不在历史里（被 repair 丢了）：清掉，重推时整条再落（``_set_status`` 的
    COALESCE 清不掉，单写一条）。"""
    conn.execute(
        "UPDATE proposal SET commit_sha = NULL, updated_at = ? WHERE id = ?",
        (now_iso(), proposal_id),
    )
    got = get(conn, proposal_id)
    if got is None:
        raise KeyError(proposal_id)
    return got


def current_text(conn: sqlite3.Connection, basename: str | None) -> str:
    if not basename:
        return ""
    row = conn.execute(
        "SELECT frontmatter, body, fm_present FROM doc "
        "WHERE basename = ? AND visibility = 'public'",
        (basename,),
    ).fetchone()
    if row is None:
        return ""
    from canon.query.export import _reassemble

    return _reassemble(row)


def _current_path(conn: sqlite3.Connection, basename: str | None) -> str | None:
    if not basename:
        return None
    row = conn.execute(
        "SELECT path FROM doc WHERE basename = ? AND visibility = 'public'", (basename,)
    ).fetchone()
    return None if row is None else row["path"]


def diff_for(conn: sqlite3.Connection, viewer: Viewer, proposal: Proposal) -> str:
    """服务端按 base 现算 diff——不接受客户端算好的 diff，那样错了没人知道。

    四种提案各有各的样子：edit 是两版对比，create 是全新增，delete 是全删除，
    move 只出一个 rename 头（内容没动，摆一屏没变的行只会淹掉真正的信息），换了目录要重算的
    相对链接接在后面——那是正文，看不到源目录的人（只管目标目录的审核人）只给 rename 头。
    """
    old_path = _current_path(conn, proposal.target_basename)
    if proposal.kind == "move":
        new_path = proposal._safe_target_path() or "(落点未定)"
        if old_path == new_path:
            return f"（路径没变：{old_path}）\n"
        header = f"rename from {old_path}\nrename to {new_path}\n"
        if old_path is None or proposal._safe_target_path() is None or not viewer.can_see_dir(dir_for_path(old_path)):
            return header
        from canon.writeback import linkrewrite  # 同 _move_with_rewrites

        return header + linkrewrite.moved_diff(conn, proposal.target_basename or "", old_path=old_path, new_path=new_path)

    before = current_text(conn, proposal.target_basename) if proposal.kind != "create" else ""
    after = "" if proposal.kind == "delete" else (proposal.content or "")
    name = proposal.target_basename or proposal.target_filename or "(新文档)"
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{old_path or name}",
            tofile="/dev/null" if proposal.kind == "delete" else f"b/{name}",
        )
    )
