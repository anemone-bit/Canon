"""技能区的表读写：状态机（带审计）、可见范围、安装记录与更新提醒。

约定：

- **状态机函数**（``create_draft`` … ``sweep``）各在一个 ``BEGIN IMMEDIATE`` 事务里改表并写审计，
  审计与状态同生共死——通知收集器不会看到「审计有了、状态没变」。文件落盘夹在事务里（先写文件、后提交），
  要删的草稿文件在提交**之后**才删：提交失败时草稿还在。
- **读函数**（``get_*`` / ``can_*`` / ``visible_skills`` / ``install_state`` / ``summary`` / ``counts`` …）一律只读，
  不写库——重建索引占着写锁时，列表、详情照常。
- 时间一律北京时间（``audit.CST``）；可测的函数都收 ``now``。
- 每个技能审计的 detail 都带 ``skill`` / ``version`` / ``version_id``（``version`` 在还没有版本号时是 None），
  通知收集器靠 ``version_id`` 找到那一行。
"""

from __future__ import annotations

import datetime
import hashlib
import json
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from canon.core import audit
from canon.core.audit import CST
from canon.core.db import rebuild_transaction
from canon.identity import access
from canon.identity.access import Viewer
from canon.skills import card as card_mod
from canon.skills import package

DRAFT, PENDING, LISTED, REJECTED, WITHDRAWN, YANKED, EXPIRED = (
    "draft",
    "pending",
    "listed",
    "rejected",
    "withdrawn",
    "yanked",
    "expired",
)
ACTIVE, ARCHIVED = "active", "archived"

DRAFT_DAYS = 7
MAX_DRAFTS = 5
CONNECTED_DAYS = 14

#: 只读 token 做写动作时的拒绝文案（网页层也引用它）
READ_ONLY = "正在用只读 token：技能的上传、提交、审核与设置只能用网页登录或可写 token"
NOT_FOUND_TEXT = "不存在，或不在你的可见范围内"

#: 这些状态的版本算「活着」：名字不能释放
_ALIVE = (PENDING, LISTED, REJECTED, WITHDRAWN, YANKED)


#: 顺手记账（下载记录、报上来的已装版本）愿意等写锁的毫秒数：重建索引 / 写回占着锁时别让读请求干等默认的 5 秒
BOOKKEEPING_WAIT_MS = 200


def best_effort(conn: sqlite3.Connection, fn: Callable[[], None], *, wait_ms: int = BOOKKEEPING_WAIT_MS) -> bool:
    """在一个事务里跑 ``fn``（顺手记账），写锁被占着、等了 ``wait_ms`` 毫秒还写不进去就放弃，返回是否记上了。

    等锁时间只在这一次里收短，``finally`` 里**还原**成原来的值——同一条连接上后面的写（比如 MCP 的 ``mcp_tool`` 审计）
    不能因此只肯等 200 毫秒。"""
    previous = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    try:
        conn.execute(f"PRAGMA busy_timeout = {int(wait_ms)}")
        with rebuild_transaction(conn):
            fn()
    except sqlite3.OperationalError:
        return False
    finally:
        conn.execute(f"PRAGMA busy_timeout = {int(previous)}")
    return True


# ── 错误 ─────────────────────────────────────────────────────────────────


class SkillError(Exception):
    """技能区的拒绝。``status`` 是 HTTP 状态码，``code`` 取自 ``writeback.refusals.CODES``。"""

    def __init__(
        self,
        message: str,
        *,
        status: int = 422,
        code: str = "invalid",
        problems: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.problems = list(problems or [])


class NotFound(SkillError):
    def __init__(self, message: str = NOT_FOUND_TEXT) -> None:
        super().__init__(message, status=404, code="not_found")


class Forbidden(SkillError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status=403, code="forbidden")


class WrongStatus(SkillError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status=409, code="wrong_status")


# ── 行与数据类 ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    owner: str
    description: str
    roles: tuple[str, ...]
    status: str
    created_at: str
    created_by: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class Version:
    id: int
    skill: str
    version: str | None
    status: str
    uploaded_by: str
    uploaded_at: str
    description: str
    card: dict
    files: list[dict]
    stripped: list[dict]
    findings: list[dict]
    findings_ack: bool
    package_sha256: str | None
    package_size: int | None
    skill_md: str
    reviewed_by: str | None
    reviewed_at: str | None
    review_note: str | None
    yanked_by: str | None
    yanked_at: str | None
    yank_note: str | None
    listed_at: str | None

    @property
    def expires_at(self) -> str | None:
        """草稿：``uploaded_at`` 加 ``DRAFT_DAYS`` 天；其余 None。"""
        if self.status != DRAFT:
            return None
        return _iso(_parse(self.uploaded_at) + datetime.timedelta(days=DRAFT_DAYS))


def _now(now: datetime.datetime | None) -> datetime.datetime:
    return (now or datetime.datetime.now(CST)).astimezone(CST)


def _iso(moment: datetime.datetime) -> str:
    return moment.astimezone(CST).isoformat(timespec="seconds")


def _parse(text: str) -> datetime.datetime:
    moment = datetime.datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=CST)


def _json(text: str | None, default):
    try:
        value = json.loads(text) if text else default
    except ValueError:
        return default
    return value if isinstance(value, type(default)) else default


def _skill(row: sqlite3.Row) -> Skill:
    return Skill(
        name=row["name"],
        owner=row["owner"],
        description=row["description"],
        roles=tuple(str(r) for r in _json(row["roles"], [])),
        status=row["status"],
        created_at=row["created_at"],
        created_by=row["created_by"],
        updated_at=row["updated_at"],
    )


def _version(row: sqlite3.Row) -> Version:
    return Version(
        id=row["id"],
        skill=row["skill"],
        version=row["version"],
        status=row["status"],
        uploaded_by=row["uploaded_by"],
        uploaded_at=row["uploaded_at"],
        description=row["description"],
        card=_json(row["card"], {}),
        files=_json(row["files"], []),
        stripped=_json(row["stripped"], []),
        findings=_json(row["findings"], []),
        findings_ack=bool(row["findings_ack"]),
        package_sha256=row["package_sha256"],
        package_size=row["package_size"],
        skill_md=row["skill_md"],
        reviewed_by=row["reviewed_by"],
        reviewed_at=row["reviewed_at"],
        review_note=row["review_note"],
        yanked_by=row["yanked_by"],
        yanked_at=row["yanked_at"],
        yank_note=row["yank_note"],
        listed_at=row["listed_at"],
    )


def _sort_key(v: Version) -> tuple:
    """有版本号的按版本号升序，草稿（NULL）按 id 排在后面。"""
    sem = card_mod.parse_semver(v.version)
    return (0, sem, v.id) if sem is not None else (1, (), v.id)


def get_skill(conn: sqlite3.Connection, name: str) -> Skill | None:
    row = conn.execute("SELECT * FROM skill WHERE name = ?", (name,)).fetchone()
    return _skill(row) if row else None


def get_version(conn: sqlite3.Connection, skill: str, version: str) -> Version | None:
    row = conn.execute(
        "SELECT * FROM skill_version WHERE skill = ? AND version = ?", (skill, version)
    ).fetchone()
    return _version(row) if row else None


def get_version_by_id(conn: sqlite3.Connection, vid: int) -> Version | None:
    row = conn.execute("SELECT * FROM skill_version WHERE id = ?", (vid,)).fetchone()
    return _version(row) if row else None


def versions(conn: sqlite3.Connection, skill: str) -> list[Version]:
    """有版本号的按版本号升序，草稿（NULL）按 id 排在后面。"""
    rows = conn.execute("SELECT * FROM skill_version WHERE skill = ?", (skill,)).fetchall()
    return sorted((_version(r) for r in rows), key=_sort_key)


def latest_listed(conn: sqlite3.Connection, skill: str) -> Version | None:
    """已上架版本里版本号最大的。"""
    listed = [v for v in versions(conn, skill) if v.status == LISTED and v.version is not None]
    return listed[-1] if listed else None


# ── 可见范围 ──────────────────────────────────────────────────────────────


def can_manage(viewer: Viewer, skill: Skill) -> bool:
    """admin 或负责人。"""
    return viewer.is_admin or (viewer.user_id is not None and viewer.user_id == skill.owner)


def _roles_allow(viewer: Viewer, skill: Skill) -> bool:
    return not skill.roles or bool(set(skill.roles) & set(viewer.roles))


def _was_listed(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM skill_version WHERE skill = ? AND status IN (?, ?) LIMIT 1", (name, LISTED, YANKED)
    ).fetchone()
    return row is not None


def can_see(conn: sqlite3.Connection, viewer: Viewer, skill: Skill, *, include_archived: bool = False) -> bool:
    """负责人 / admin 永远看得见；别人要 active（或 ``include_archived``）、上过架、且角色放行。"""
    if can_manage(viewer, skill):
        return True
    if skill.status != ACTIVE and not include_archived:
        return False
    return _was_listed(conn, skill.name) and _roles_allow(viewer, skill)


def visible_skills(conn: sqlite3.Connection, viewer: Viewer) -> list[Skill]:
    """列表用：active ∧ 有过 listed / yanked 版本 ∧ ``can_see``；``updated_at`` 倒序。"""
    rows = conn.execute(
        "SELECT * FROM skill s WHERE s.status = ? AND EXISTS ("
        "SELECT 1 FROM skill_version v WHERE v.skill = s.name AND v.status IN (?, ?)) "
        "ORDER BY s.updated_at DESC, s.name",
        (ACTIVE, LISTED, YANKED),
    ).fetchall()
    skills = [_skill(r) for r in rows]
    return [s for s in skills if can_manage(viewer, s) or _roles_allow(viewer, s)]


def can_download(conn: sqlite3.Connection, viewer: Viewer, skill: Skill, v: Version) -> bool:
    """已上架且看得见；或待审且是负责人 / admin（装给自己试）。撤回的版本谁也不给。"""
    if v.status == LISTED:
        return can_see(conn, viewer, skill)
    if v.status == PENDING:
        return can_manage(viewer, skill)
    return False


# ── 状态机的公共零件 ───────────────────────────────────────────────────────


def _user(viewer: Viewer) -> str:
    if viewer.user_id is None:
        raise Forbidden("需要登录")
    return viewer.user_id


def _need_write(viewer: Viewer) -> None:
    if not viewer.write_allowed:
        raise Forbidden(READ_ONLY)


def _detail(v_skill: str, version: str | None, vid: int, **extra) -> dict:
    return {"skill": v_skill, "version": version, "version_id": vid, **extra}


def _used_versions(conn: sqlite3.Connection, skill: str) -> list[str]:
    """任一行 ``version`` 列非空即「已用」（驳回、撤回、作废的也算：版本号不复用）。"""
    return [r[0] for r in conn.execute("SELECT version FROM skill_version WHERE skill = ? AND version IS NOT NULL", (skill,))]


def _can_touch(viewer: Viewer, v: Version) -> bool:
    """草稿 / 待审的上传者与 admin。"""
    return viewer.is_admin or (viewer.user_id is not None and viewer.user_id == v.uploaded_by)


def _check_roles(conn: sqlite3.Connection, roles: Sequence[str]) -> list[str]:
    known = set(access.role_names(conn))
    unknown = [r for r in roles if r not in known]
    if unknown:
        raise SkillError(f"没有这些角色：{'、'.join(unknown)}", problems=[f"角色「{r}」不存在" for r in unknown])
    seen: list[str] = []
    for role in roles:
        if role not in seen:
            seen.append(role)
    return seen


def _sync_description(conn: sqlite3.Connection, name: str, moment: datetime.datetime, *, bump: bool) -> None:
    """skill.description 跟最新上架版；``bump`` 为真时 updated_at 也跟上（有新版上架）。

    技能从没上架过时（没有 listed / yanked 版本）description 跟最近交上来的那一版，这样「我的」与审核页有说明可看。
    """
    latest = latest_listed(conn, name)
    if latest is not None:
        if bump:
            conn.execute(
                "UPDATE skill SET description = ?, updated_at = ? WHERE name = ?",
                (latest.description, _iso(moment), name),
            )
        else:
            conn.execute("UPDATE skill SET description = ? WHERE name = ?", (latest.description, name))


def _release_names(conn: sqlite3.Connection, names: Sequence[str] | None = None) -> list[str]:
    """删掉「没有任何活着的版本、也没有活着的草稿」的技能（连同 expired 行与安装记录）：名字释放。"""
    marks = ",".join("?" for _ in _ALIVE)
    sql = (
        "SELECT s.name FROM skill s WHERE NOT EXISTS ("
        f"SELECT 1 FROM skill_version v WHERE v.skill = s.name AND (v.status IN ({marks}) OR v.status = ?))"
    )
    params: list = [*_ALIVE, DRAFT]
    if names is not None:
        if not names:
            return []
        sql += f" AND s.name IN ({','.join('?' for _ in names)})"
        params += list(names)
    gone = [r[0] for r in conn.execute(sql, params)]
    for name in gone:
        conn.execute("DELETE FROM skill WHERE name = ?", (name,))  # 版本与安装记录靠 ON DELETE CASCADE
    return gone


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass  # 删不掉不影响状态；残留的草稿文件下次覆盖或手工清


# ── 状态机 ────────────────────────────────────────────────────────────────


def create_draft(
    conn: sqlite3.Connection,
    viewer: Viewer,
    pre: package.Precheck,
    *,
    root: Path,
    for_name: str | None = None,
    now: datetime.datetime | None = None,
) -> Version:
    """预检通过的包 → 草稿。名字不存在就认领（负责人 = 上传者）。"""
    _need_write(viewer)
    user = _user(viewer)
    moment = _now(now)
    if for_name is not None and for_name != pre.name:
        raise SkillError(f"包里的名字是 {pre.name}，不是 {for_name}")
    with rebuild_transaction(conn):
        skill = get_skill(conn, pre.name)
        if skill is not None and skill.owner != user and not viewer.is_admin:
            if can_see(conn, viewer, skill):
                raise SkillError(f"这个名字是 {skill.owner} 的技能，要传新版本请联系 {skill.owner} 或 admin")
            # 上传者看不见这个技能（限了角色、或还没公开）：不透露它存在、更不透露负责人
            raise SkillError("这个名字已被占用，换个名字或联系 admin")
        live = conn.execute(
            "SELECT COUNT(*) FROM skill_version WHERE uploaded_by = ? AND status = ? AND uploaded_at >= ?",
            (user, DRAFT, _iso(moment - datetime.timedelta(days=DRAFT_DAYS))),
        ).fetchone()[0]
        if live >= MAX_DRAFTS:
            raise SkillError(f"同时最多 {MAX_DRAFTS} 个未提交的草稿，先提交或丢弃一个")
        previous = None
        used: list[str] = []
        if skill is None:
            conn.execute(
                "INSERT INTO skill (name, owner, description, roles, status, created_at, created_by, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (pre.name, user, pre.description, "[]", ACTIVE, _iso(moment), user, _iso(moment)),
            )
        else:
            used = _used_versions(conn, pre.name)
            latest = latest_listed(conn, pre.name)
            previous = latest.card if latest else None
        form = card_mod.prefill(
            toml=pre.toml_card,
            version_file=pre.version_file,
            previous=previous,
            suggested=card_mod.suggest_version(used),
        )
        cur = conn.execute(
            "INSERT INTO skill_version (skill, version, status, uploaded_by, uploaded_at, description, card, "
            "files, stripped, findings, skill_md) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                pre.name,
                None,
                DRAFT,
                user,
                _iso(moment),
                pre.description,
                json.dumps(form, ensure_ascii=False),
                json.dumps(list(pre.files), ensure_ascii=False),
                json.dumps(list(pre.stripped), ensure_ascii=False),
                json.dumps(list(pre.findings), ensure_ascii=False),
                pre.skill_md,
            ),
        )
        vid = int(cur.lastrowid)
        package.write_atomic(package.draft_path(root, vid), package.build_zip(pre.entries))
        audit.record(
            conn,
            actor=user,
            action="skill_upload",
            detail=_detail(
                pre.name,
                None,
                vid,
                files=len(pre.files),
                stripped=len(pre.stripped),
                findings=len(pre.findings),
            ),
            now=moment,
        )
    draft = get_version_by_id(conn, vid)
    assert draft is not None
    return draft


def _draft_for(conn: sqlite3.Connection, viewer: Viewer, vid: int) -> Version:
    """上传者与 admin 才拿得到；别人当它不存在。"""
    v = get_version_by_id(conn, vid)
    if v is None or not _can_touch(viewer, v):
        raise NotFound()
    return v


def update_draft(
    conn: sqlite3.Connection,
    viewer: Viewer,
    vid: int,
    *,
    version: str | None = None,
    card: Mapping | None = None,
    findings_ack: bool | None = None,
    roles: Sequence[str] | None = None,
    now: datetime.datetime | None = None,
) -> Version:
    """填草稿的表单。``roles`` 只有 admin 能给（直接写到技能上）。"""
    moment = _now(now)
    with rebuild_transaction(conn):
        v = _draft_for(conn, viewer, vid)
        if v.status != DRAFT:
            raise WrongStatus(f"这一版已经是「{v.status}」，不能再改草稿")
        _need_write(viewer)
        if roles is not None and not viewer.is_admin:
            raise Forbidden("只有管理员能设置可见角色")
        merged = card_mod.normalize(v.card)
        if card is not None:
            problems = card_mod.validate(card)
            if problems:
                raise SkillError("安装卡有问题", problems=problems)
            merged = card_mod.normalize({**merged, **{k: card[k] for k in card if k in merged}})
        if version is not None:
            if card_mod.parse_semver(version) is None:
                raise SkillError(f"版本号「{str(version)[:40]}」不是 主.次.修订 三段数字（如 1.2.0）")
            merged["version"] = version
        conn.execute(
            "UPDATE skill_version SET card = ? WHERE id = ?", (json.dumps(merged, ensure_ascii=False), vid)
        )
        if findings_ack is not None:
            conn.execute("UPDATE skill_version SET findings_ack = ? WHERE id = ?", (int(bool(findings_ack)), vid))
        if roles is not None:
            wanted = _check_roles(conn, roles)
            conn.execute("UPDATE skill SET roles = ? WHERE name = ?", (json.dumps(wanted, ensure_ascii=False), v.skill))
            audit.record(
                conn,
                actor=_user(viewer),
                action="skill_settings",
                detail={"skill": v.skill, "roles": wanted},
                now=moment,
            )
    fresh = get_version_by_id(conn, vid)
    assert fresh is not None
    return fresh


def _problems_for_submit(conn: sqlite3.Connection, v: Version) -> list[str]:
    problems: list[str] = []
    form = card_mod.normalize(v.card)
    version = form["version"]
    if not version:
        problems.append("版本号还没填")
    elif card_mod.parse_semver(version) is None:
        problems.append(f"版本号「{version[:40]}」不是 主.次.修订 三段数字（如 1.2.0）")
    else:
        used = [(card_mod.parse_semver(u), u) for u in _used_versions(conn, v.skill)]
        used = [(s, u) for s, u in used if s is not None]
        if used:
            top_sem, top = max(used)
            if card_mod.parse_semver(version) <= top_sem:  # type: ignore[operator]
                problems.append(f"版本号要大于这个技能已用过的最大版本号 {top}（用过的版本号不复用）")
    if not form["changes"].strip():
        problems.append("「这一版改了什么」还没写")
    if v.findings and not v.findings_ack:
        problems.append(f"扫描命中了 {len(v.findings)} 处疑似凭据，要先逐条核对并勾选「都不是真实凭据」")
    problems += card_mod.validate(form)
    return problems


def submit(
    conn: sqlite3.Connection,
    viewer: Viewer,
    vid: int,
    *,
    root: Path,
    site: str = "",
    now: datetime.datetime | None = None,
) -> Version:
    """草稿定稿：加清单、打包、算 sha256。admin → 直接上架；别人 → 待审。"""
    moment = _now(now)
    draft_file = package.draft_path(root, vid)
    with rebuild_transaction(conn):
        v = _draft_for(conn, viewer, vid)
        if v.status != DRAFT:
            raise WrongStatus(f"这一版已经是「{v.status}」，不能再提交")
        _need_write(viewer)
        user = _user(viewer)
        problems = _problems_for_submit(conn, v)
        if problems:
            raise SkillError(f"还有 {len(problems)} 处要先改好", problems=problems)
        try:
            entries = package.load_entries(draft_file)
        except (OSError, ValueError) as exc:
            raise SkillError("草稿文件不在了，请重新上传") from exc
        form = card_mod.normalize(v.card)
        version = form["version"]
        data, _ = package.finalize(entries, name=v.skill, version=version, built_at=audit.now_iso(moment), site=site)
        package.write_atomic(package.package_path(root, v.skill, version), data)
        direct = viewer.is_admin
        was_listed = _was_listed(conn, v.skill)
        conn.execute(
            "UPDATE skill_version SET version = ?, status = ?, card = ?, package_sha256 = ?, package_size = ?, "
            "reviewed_by = ?, reviewed_at = ?, listed_at = ? WHERE id = ?",
            (
                version,
                LISTED if direct else PENDING,
                json.dumps(form, ensure_ascii=False),
                hashlib.sha256(data).hexdigest(),
                len(data),
                user if direct else None,
                _iso(moment) if direct else None,
                _iso(moment) if direct else None,
                vid,
            ),
        )
        if direct:
            _sync_description(conn, v.skill, moment, bump=True)
        elif not was_listed:
            conn.execute("UPDATE skill SET description = ? WHERE name = ?", (v.description, v.skill))
        detail = _detail(v.skill, version, vid)
        if direct:
            audit.record(conn, actor=user, action="skill_publish", detail=detail, now=moment)
        else:
            audit.record(conn, actor=user, action="skill_submit", detail=detail, now=moment)
    _unlink(draft_file)
    fresh = get_version_by_id(conn, vid)
    assert fresh is not None
    return fresh


def discard(
    conn: sqlite3.Connection,
    viewer: Viewer,
    vid: int,
    *,
    root: Path,
    now: datetime.datetime | None = None,
) -> None:
    """丢弃草稿（→ expired，删文件），或撤回待审的版本（→ withdrawn，文件保留）。"""
    moment = _now(now)
    draft_file = package.draft_path(root, vid)
    drop = False
    with rebuild_transaction(conn):
        v = _draft_for(conn, viewer, vid)
        if v.status not in (DRAFT, PENDING):
            raise WrongStatus(f"这一版已经是「{v.status}」，不能丢弃或撤回")
        _need_write(viewer)
        user = _user(viewer)
        if v.status == DRAFT:
            drop = True
            conn.execute("UPDATE skill_version SET status = ? WHERE id = ?", (EXPIRED, vid))
            audit.record(
                conn,
                actor=user,
                action="skill_withdraw",
                detail=_detail(v.skill, None, vid, draft=True),
                now=moment,
            )
        else:
            conn.execute("UPDATE skill_version SET status = ? WHERE id = ?", (WITHDRAWN, vid))
            audit.record(
                conn,
                actor=user,
                action="skill_withdraw",
                detail=_detail(v.skill, v.version, vid),
                now=moment,
            )
        _release_names(conn, [v.skill])
    if drop:
        _unlink(draft_file)


def _admin_op(viewer: Viewer) -> str:
    """后台操作：非 admin 当它不存在；admin 的请求要可写。"""
    if not viewer.is_admin:
        raise NotFound()
    _need_write(viewer)
    return _user(viewer)


def _row_of(conn: sqlite3.Connection, skill: str, version: str) -> Version:
    v = get_version(conn, skill, version)
    if v is None:
        raise NotFound()
    return v


def review(
    conn: sqlite3.Connection,
    viewer: Viewer,
    skill: str,
    version: str,
    *,
    decision: str,
    note: str = "",
    now: datetime.datetime | None = None,
) -> Version:
    """admin 审待审的版本：通过 → 上架；驳回（要写原因）→ rejected。"""
    moment = _now(now)
    if not viewer.is_admin:
        raise NotFound()
    _need_write(viewer)
    user = _user(viewer)
    if decision not in ("approve", "reject"):
        raise SkillError("decision 只能是 approve 或 reject")
    note = (note or "").strip()
    with rebuild_transaction(conn):
        v = _row_of(conn, skill, version)
        if v.status != PENDING:
            raise WrongStatus(f"这一版现在是「{v.status}」，只有待审的版本能审核")
        if decision == "reject":
            if not note:
                raise SkillError("驳回要写原因")
            conn.execute(
                "UPDATE skill_version SET status = ?, reviewed_by = ?, reviewed_at = ?, review_note = ? WHERE id = ?",
                (REJECTED, user, _iso(moment), note, v.id),
            )
            audit.record(conn, actor=user, action="skill_reject", detail=_detail(skill, version, v.id), now=moment)
        else:
            conn.execute(
                "UPDATE skill_version SET status = ?, reviewed_by = ?, reviewed_at = ?, review_note = ?, "
                "listed_at = ? WHERE id = ?",
                (LISTED, user, _iso(moment), note or None, _iso(moment), v.id),
            )
            _sync_description(conn, skill, moment, bump=True)
            audit.record(conn, actor=user, action="skill_approve", detail=_detail(skill, version, v.id), now=moment)
    fresh = get_version_by_id(conn, v.id)
    assert fresh is not None
    return fresh


def yank(
    conn: sqlite3.Connection,
    viewer: Viewer,
    skill: str,
    version: str,
    *,
    note: str,
    now: datetime.datetime | None = None,
) -> Version:
    """admin 撤回已上架的版本（要写原因）：最新版退到上一个已上架版本。"""
    moment = _now(now)
    if not viewer.is_admin:
        raise NotFound()
    _need_write(viewer)
    user = _user(viewer)
    note = (note or "").strip()
    with rebuild_transaction(conn):
        v = _row_of(conn, skill, version)
        if v.status != LISTED:
            raise WrongStatus(f"这一版现在是「{v.status}」，只有已上架的版本能撤回")
        if not note:
            raise SkillError("撤回要写原因")
        conn.execute(
            "UPDATE skill_version SET status = ?, yanked_by = ?, yanked_at = ?, yank_note = ? WHERE id = ?",
            (YANKED, user, _iso(moment), note, v.id),
        )
        _sync_description(conn, skill, moment, bump=False)
        audit.record(conn, actor=user, action="skill_yank", detail=_detail(skill, version, v.id), now=moment)
    fresh = get_version_by_id(conn, v.id)
    assert fresh is not None
    return fresh


def update_settings(
    conn: sqlite3.Connection,
    viewer: Viewer,
    name: str,
    *,
    roles: Sequence[str] | None = None,
    owner: str | None = None,
    status: str | None = None,
    now: datetime.datetime | None = None,
) -> Skill:
    """admin 改可见角色、负责人、上下架。"""
    moment = _now(now)
    user = _admin_op(viewer)
    with rebuild_transaction(conn):
        skill = get_skill(conn, name)
        if skill is None:
            raise NotFound()
        changed: dict = {}
        if roles is not None:
            changed["roles"] = _check_roles(conn, roles)
        if owner is not None:
            row = conn.execute("SELECT status FROM user WHERE username = ?", (owner,)).fetchone()
            if row is None or row["status"] != "active":
                raise SkillError(f"「{owner}」不是可用账号，不能当负责人")
            changed["owner"] = owner
        if status is not None:
            if status not in (ACTIVE, ARCHIVED):
                raise SkillError("status 只能是 active 或 archived")
            changed["status"] = status
        if changed:
            sets = {k: json.dumps(v, ensure_ascii=False) if k == "roles" else v for k, v in changed.items()}
            conn.execute(
                f"UPDATE skill SET {', '.join(f'{k} = ?' for k in sets)} WHERE name = ?",
                [*sets.values(), name],
            )
            audit.record(conn, actor=user, action="skill_settings", detail={"skill": name, **changed}, now=moment)
    fresh = get_skill(conn, name)
    assert fresh is not None
    return fresh


def sweep(conn: sqlite3.Connection, root: Path, *, now: datetime.datetime | None = None) -> int:
    """作废过期的草稿（→ expired，删文件）；再释放没有活着版本的技能名。返回作废的草稿数。不写审计。"""
    moment = _now(now)
    cutoff = _iso(moment - datetime.timedelta(days=DRAFT_DAYS))
    with rebuild_transaction(conn):
        old = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM skill_version WHERE status = ? AND uploaded_at < ?", (DRAFT, cutoff)
            )
        ]
        for vid in old:
            conn.execute("UPDATE skill_version SET status = ? WHERE id = ?", (EXPIRED, vid))
        _release_names(conn)
    for vid in old:
        _unlink(package.draft_path(root, vid))
    return len(old)


# ── 安装记录与更新提醒 ─────────────────────────────────────────────────────


def record_install(
    conn: sqlite3.Connection,
    username: str,
    skill: str,
    version: str,
    *,
    via: str,
    now: datetime.datetime | None = None,
) -> None:
    """记下这个人最近一次知道的版本（upsert）；``skipped_version`` 不动。"""
    conn.execute(
        "INSERT INTO skill_install (username, skill, version, at, via) VALUES (?,?,?,?,?) "
        "ON CONFLICT (username, skill) DO UPDATE SET version = excluded.version, at = excluded.at, via = excluded.via",
        (username, skill, version, audit.now_iso(_now(now)), via),
    )


def record_skip(
    conn: sqlite3.Connection, username: str, skill: str, version: str, *, now: datetime.datetime | None = None
) -> None:
    """「这一版先不更新」：有安装记录才写。"""
    conn.execute(
        "UPDATE skill_install SET skipped_version = ? WHERE username = ? AND skill = ?",
        (version, username, skill),
    )


@dataclass(frozen=True, slots=True)
class _Row:
    """算提醒用的版本行：只取要用的列。"""

    version: str
    sem: tuple[int, int, int]
    status: str
    changes: str
    needs_canon: bool
    yank_note: str | None


def _light(conn: sqlite3.Connection, names: Sequence[str]) -> dict[str, list[_Row]]:
    """各技能带版本号且版本号合格的行，按版本号升序。"""
    out: dict[str, list[_Row]] = {n: [] for n in names}
    if not names:
        return out
    marks = ",".join("?" for _ in names)
    rows = conn.execute(
        f"SELECT skill, version, status, card, yank_note FROM skill_version "
        f"WHERE version IS NOT NULL AND skill IN ({marks})",
        list(names),
    ).fetchall()
    for r in rows:
        sem = card_mod.parse_semver(r["version"])
        if sem is None:
            continue
        form = card_mod.normalize(_json(r["card"], {}))
        out[r["skill"]].append(
            _Row(r["version"], sem, r["status"], form["changes"], form["needs_canon"], r["yank_note"])
        )
    for rows_ in out.values():
        rows_.sort(key=lambda x: x.sem)
    return out


def _record(conn: sqlite3.Connection, username: str | None, skill: str) -> sqlite3.Row | None:
    if username is None:
        return None
    return conn.execute(
        "SELECT version, skipped_version FROM skill_install WHERE username = ? AND skill = ?", (username, skill)
    ).fetchone()


def _state(skill: Skill, rows: Sequence[_Row], rec: sqlite3.Row | None, reported: str | None) -> dict:
    listed = [r for r in rows if r.status == LISTED]
    latest = listed[-1] if listed else None
    installed = reported or (rec["version"] if rec else None)
    state: dict = {
        "installed": installed,
        "skipped": rec["skipped_version"] if rec else None,
        "action": "none",
        "target": None,
        "withdrawn_note": None,
        "changes_since": [],
    }
    if skill.status == ARCHIVED:
        state["action"] = "archived" if installed else "none"
        return state
    if installed is None:
        if latest is not None:
            state["action"], state["target"] = "install", latest.version
        return state

    inst_sem = card_mod.parse_semver(installed)
    row = next((r for r in rows if r.version == installed), None)
    if row is not None and row.status == YANKED:
        lower = [r for r in listed if r.sem < row.sem]
        state["withdrawn_note"] = row.yank_note
        if latest is not None and latest.sem > row.sem:
            # 比被撤回的版本更高的已上架版本在：直接更新过去，不绕一圈先回退
            state["action"], state["target"] = "update", latest.version
        elif lower:
            state["action"], state["target"] = "rollback", lower[-1].version
        else:
            state["action"] = "withdrawn"
    elif row is not None and row.status == LISTED:
        if latest is not None and latest.sem > row.sem and state["skipped"] != latest.version:
            state["action"], state["target"] = "update", latest.version
    else:
        state["action"], state["target"] = "unlisted", latest.version if latest else None

    if inst_sem is not None and state["target"] is not None:
        target_sem = card_mod.parse_semver(state["target"])
        state["changes_since"] = [
            {"version": r.version, "changes": r.changes} for r in listed if inst_sem < r.sem <= target_sem
        ]
    return state


def install_state(
    conn: sqlite3.Connection, viewer: Viewer, skill: Skill, *, reported: str | None = None
) -> dict:
    """这个人对这个技能该有什么动作。``reported`` 是 agent 报上来的本机版本，盖过记录。只读。"""
    rows = _light(conn, [skill.name])[skill.name]
    return _state(skill, rows, _record(conn, viewer.user_id, skill.name), reported)


def _summary(skill: Skill, rows: Sequence[_Row], state: dict) -> dict:
    listed = [r for r in rows if r.status == LISTED]
    latest = listed[-1] if listed else None
    return {
        **state,
        "name": skill.name,
        "description": skill.description,
        "owner": skill.owner,
        "latest": latest.version if latest else None,
        "needs_canon": latest.needs_canon if latest else False,
        "updated_at": skill.updated_at,
    }


def summary(conn: sqlite3.Connection, viewer: Viewer, skill: Skill, *, reported: str | None = None) -> dict:
    """``SkillSummary``：安装状态加技能的最新版摘要。只读。"""
    rows = _light(conn, [skill.name])[skill.name]
    return _summary(skill, rows, _state(skill, rows, _record(conn, viewer.user_id, skill.name), reported))


def counts(conn: sqlite3.Connection, viewer: Viewer, settings) -> dict:
    """``SkillCounts``：可更新数（只用安装记录，不用报告）与待审数（只有 admin 数）。"""
    if not settings.skills_enabled:
        return {"enabled": False, "updates": 0, "pending_review": 0}
    skills = visible_skills(conn, viewer)
    rows = _light(conn, [s.name for s in skills])
    updates = sum(
        1
        for s in skills
        if _state(s, rows[s.name], _record(conn, viewer.user_id, s.name), None)["action"] in ("update", "rollback")
    )
    pending = 0
    if viewer.is_admin:
        pending = conn.execute("SELECT COUNT(*) FROM skill_version WHERE status = ?", (PENDING,)).fetchone()[0]
    return {"enabled": True, "updates": updates, "pending_review": pending}


def connected_hint(conn: sqlite3.Connection, username: str, *, now: datetime.datetime | None = None) -> bool:
    """这个人有一枚没吊销的 token 在过去 ``CONNECTED_DAYS`` 天里用过。"""
    cutoff = _now(now) - datetime.timedelta(days=CONNECTED_DAYS)
    for row in conn.execute(
        "SELECT last_used FROM api_token WHERE username = ? AND revoked = 0 AND last_used IS NOT NULL",
        (username,),
    ):
        try:
            if _parse(row["last_used"]) > cutoff:
                return True
        except ValueError:
            continue
    return False


def install_counts(conn: sqlite3.Connection, skill: str) -> dict[str, int]:
    """版本 → 记录里装着它的人数。"""
    return {
        r["version"]: r["n"]
        for r in conn.execute(
            "SELECT version, COUNT(*) AS n FROM skill_install WHERE skill = ? GROUP BY version", (skill,)
        )
    }
