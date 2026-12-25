"""管理后台的 JSON 端点。

**仅 admin，非 admin 一律 404**——403 等于告诉对方「这里有个后台」。
明文密码与 token 只在响应体里回一次，绝不写进审计日志。
"""

from __future__ import annotations

import secrets
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from canon.core import audit
from canon.identity import lark_login
from canon.identity.access import (
    ProtectedRole,
    RoleExists,
    RoleInUse,
    UnknownRole,
    create_role,
    delete_role,
    load_role_scopes,
    load_role_write_scopes,
    load_roles,
    role_names,
    set_role_scopes,
    set_role_write_scopes,
    viewer_for_roles_db,
)
from canon.core.layout import layout_of
from canon.core.scopes import ALL, ROOT, decide, normalize_prefix
from canon.query.docs import index_dirs, scope_clause
from canon.writeback.gates import never_writable
from canon.identity.auth import (
    MAX_API_TOKENS,
    TokenLimit,
    issue_api_token,
    list_api_tokens,
    revoke_api_token,
)
from canon.identity.users import (
    NO_PASSWORD,
    UnknownUser,
    UserExists,
    create_user,
    list_users,
    set_password,
    set_roles,
    set_status,
)
from canon.web.deps import AdminDep, AdminWriteDep, ConnDep, PrincipalDep, SettingsDep

router = APIRouter(prefix="/api/admin", tags=["admin"])


def suggest_password() -> str:
    return secrets.token_urlsafe(12)


class NewUser(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    display_name: str = ""
    roles: list[str] = Field(default_factory=list)


class RoleChange(BaseModel):
    roles: list[str] = Field(default_factory=list)


class StatusChange(BaseModel):
    status: str


class PasswordChange(BaseModel):
    password: str = Field(min_length=1, max_length=256)
    #: 怀疑账号被盗时一并解绑 Lark：光重置密码挡不住已经被别人绑上的 Lark
    unbind_lark: bool = False


class TokenRequest(BaseModel):
    name: str = ""
    #: 允许写入。目标账号没有任何写权限时不收。
    can_write: bool = False


class ScopeGrant(BaseModel):
    """一次覆盖式设置。``allow`` 是放行的目录前缀，``deny`` 是从里面扣掉的。"""

    allow: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)


class NewRole(BaseModel):
    role: str = Field(min_length=1, max_length=32)
    label: str = ""
    allow: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)


class RuleIn(BaseModel):
    prefix: str = Field(min_length=1, max_length=512)
    allow: bool = True


class WriteScopeGrant(BaseModel):
    """一次覆盖式设置一个角色的写规则。形状：``{rules: [{prefix, allow}]}``。"""

    rules: list[RuleIn] = Field(default_factory=list)


def _lark_view(row) -> dict[str, Any]:
    """一个账号的 Lark 绑定摘要（``user_lark`` 的一行，没绑是 ``None``）。"""
    if row is None:
        return {"bound": False, "name": None, "bound_at": None, "how": None}
    return {"bound": True, "name": row["lark_name"], "bound_at": row["bound_at"], "how": row["bound_how"]}


@router.get("/users")
def users(conn: ConnDep, viewer: AdminDep) -> dict[str, Any]:
    everyone = list_users(conn)
    rules_by_role = load_role_scopes(conn)
    # 绑定只取要给界面看的几列：union_id 不出后端
    lark = {
        r["username"]: r
        for r in conn.execute("SELECT username, lark_name, bound_how, bound_at FROM user_lark")
    }
    passwordless = {
        r["username"] for r in conn.execute("SELECT username FROM user WHERE password_hash = ?", (NO_PASSWORD,))
    }
    return {
        "roles": list(role_names(conn)),
        "role_scopes": {
            r: [{"prefix": p, "allow": a} for p, a in rules] for r, rules in rules_by_role.items()
        },
        "suggested_password": suggest_password(),
        # 每人最多几个 token。界面拿它画 3/5，省得点了签发才知道满了。
        "token_max": MAX_API_TOKENS,
        "users": [
            {
                **u.as_dict(),
                # 用 Lark 登录：绑没绑、绑的 Lark 显示名、什么时候怎么绑的；
                # 没有密码的（Lark 自助开通、管理员还没重置过的）账号 has_password 为假
                "lark": _lark_view(lark.get(u.username)),
                "has_password": u.username not in passwordless,
                "scopes": sorted(
                    {p for r in u.roles for p, a in rules_by_role.get(r, ()) if a}
                ),
                # 只列有效的——吊销掉的 token 已经什么都不是了，摆在这里只会
                # 让人分不清哪个还在用。翻旧账去看审计流水的 token_revoke。
                "tokens": [
                    {
                        "hash": t["token_hash"],
                        "short": t["token_hash"][:12],
                        "name": t["name"],
                        "created_at": t["created_at"],
                        "last_used": t["last_used"],
                        "can_write": bool(t["can_write"]),
                    }
                    for t in list_api_tokens(conn, u.username)
                ],
            }
            for u in everyone
        ],
    }


@router.post("/users", status_code=201)
def create(conn: ConnDep, viewer: AdminWriteDep, body: NewUser) -> dict[str, Any]:
    try:
        create_user(
            conn,
            body.username,
            body.password,
            roles=body.roles,
            display_name=body.display_name,
            created_by=viewer.user_id,
        )
    except UnknownRole as exc:
        raise HTTPException(status_code=422, detail=f"没有这个角色：{exc}") from exc
    except (UserExists, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(
        conn, actor=viewer.user_id or "?", action="user_create",
        detail={"username": body.username, "roles": body.roles},
    )
    return {"username": body.username, "secret": body.password, "secret_kind": "password"}


@router.put("/users/{username}/roles")
def roles(conn: ConnDep, viewer: AdminWriteDep, username: str, body: RoleChange) -> dict[str, Any]:
    try:
        set_roles(conn, username, body.roles)
    except UnknownUser as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    except UnknownRole as exc:
        raise HTTPException(status_code=422, detail=f"没有这个角色：{exc}") from exc
    audit.record(
        conn, actor=viewer.user_id or "?", action="user_roles",
        detail={"username": username, "roles": body.roles},
    )
    return {"username": username, "roles": body.roles}


@router.put("/users/{username}/status")
def status(conn: ConnDep, viewer: AdminWriteDep, username: str, body: StatusChange) -> dict[str, Any]:
    try:
        set_status(conn, username, body.status)
    except UnknownUser as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(
        conn, actor=viewer.user_id or "?", action="user_status",
        detail={"username": username, "status": body.status},
    )
    return {"username": username, "status": body.status}


@router.put("/users/{username}/password")
def password(
    conn: ConnDep, viewer: AdminWriteDep, username: str, body: PasswordChange
) -> dict[str, Any]:
    # 勾了「同时解绑 Lark」的先解：解绑失败也不会出现「密码改了、管理员却没拿到新密码」。账号不存在时本来就没有绑定，
    # 这一步什么都不做，下面的 set_password 照样 404
    unbound = (
        lark_login.unbind(conn, username, by="admin", actor=viewer.user_id or "?") if body.unbind_lark else None
    )
    try:
        # set_password 自带「改密即踢下线」：与 CLI 同一口径，目标全部会话都踢
        # （admin 重置的典型场景就是怀疑泄露 / 人员交接）。
        revoked = set_password(conn, username, body.password)
    except UnknownUser as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    audit.record(
        conn, actor=viewer.user_id or "?", action="user_password", detail={"username": username}
    )
    return {
        "username": username,
        "secret": body.password,
        "secret_kind": "password",
        "sessions_revoked": revoked,
        "lark_unbound": unbound is not None,
    }


@router.delete("/users/{username}/lark")
def unbind_lark(conn: ConnDep, viewer: AdminWriteDep, username: str) -> dict[str, Any]:
    """管理员解绑：不踢会话。账号不存在、或本来就没绑都是 404。"""
    if lark_login.unbind(conn, username, by="admin", actor=viewer.user_id or "?") is None:
        raise HTTPException(status_code=404, detail="not found")
    return {"username": username, "unbound": True}


@router.post("/users/{username}/tokens", status_code=201)
def token(conn: ConnDep, viewer: AdminWriteDep, username: str, body: TokenRequest) -> dict[str, Any]:
    # 只读 token 的 admin 在 AdminWriteDep 那一层就 403 了——否则「只读 token 一律不能写，
    # admin 也一样」换个端点就破了（给自己签一枚可写的）。
    if body.can_write:
        from canon.identity.access import viewer_from_db

        target = viewer_from_db(conn, username)
        if target is not None and not target.has_write_grant:
            raise HTTPException(
                status_code=422, detail=f"{username} 没有任何目录的写权限，签不了可写 token"
            )
    try:
        plain = issue_api_token(conn, username, body.name, can_write=body.can_write)
    except TokenLimit as exc:
        # 上限对 admin 也一样：给别人多开一个口子和给自己开没有区别。
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(
        conn, actor=viewer.user_id or "?", action="token_issue",
        detail={"username": username, "name": body.name, "can_write": body.can_write},
    )
    return {"username": username, "secret": plain, "secret_kind": "token", "can_write": body.can_write}


@router.delete("/tokens/{token_hash}", status_code=204)
def revoke(conn: ConnDep, viewer: AdminWriteDep, token_hash: str) -> None:
    revoke_api_token(conn, token_hash)
    audit.record(
        conn, actor=viewer.user_id or "?", action="token_revoke",
        detail={"token_hash": token_hash[:12]},
    )


# ── 角色 → 可见目录 ──────────────────────────────────────────
#
# 这张表就是运行期的硬墙。放到界面上是为了不必为了加一个目录去敲
# SQL；但它**只有 admin 能改**，且每一次改动都记审计。


def _role_payload(conn, role: str, rules) -> dict[str, Any]:
    """一个角色的规则 + 它最终能看到多少篇——改错了当场看得出来。"""
    viewer = viewer_for_roles_db(conn, [role])
    scope = scope_clause(conn, viewer)
    if scope is None:
        count = 0
    else:
        clause, params = scope
        count = conn.execute(
            f"SELECT count(*) FROM doc d WHERE {clause}", params
        ).fetchone()[0]
    return {
        "allow": [p for p, a in rules if a],
        "deny": [p for p, a in rules if not a],
        "doc_count": count,
        "unrestricted": viewer.unrestricted,
    }


def _write_payload(conn, role: str) -> dict[str, Any]:
    """一个角色的写规则 + 它最终能写多少个目录（看得见 ∩ 写规则）。

    和读规则的 ``doc_count`` 一个用意：拼错一个前缀拦不住，界面上至少看得出「罩住 0 个」。
    """
    rules = load_role_write_scopes(conn).get(role, ())
    viewer = viewer_for_roles_db(conn, [role])
    layout = layout_of(conn)
    return {
        "write_allow": [p for p, a in rules if a],
        "write_deny": [p for p, a in rules if not a],
        # 与 PUT …/write-scopes 的请求体同形，前端「可写」页签直接拿去编辑
        "write_rules": [{"prefix": p, "allow": a} for p, a in rules],
        "write_dir_count": sum(
            1 for d in index_dirs(conn) if viewer.write_granted(d) and not never_writable(d, layout)
        ),
    }


@router.get("/roles")
def roles_overview(conn: ConnDep, viewer: AdminDep) -> dict[str, Any]:
    rules_by_role = load_role_scopes(conn)
    counts = {
        r["role"]: r["n"]
        for r in conn.execute("SELECT role, count(*) AS n FROM user_role GROUP BY role")
    }
    return {
        "roles": [
            {
                **row,
                **_role_payload(conn, str(row["role"]), rules_by_role.get(str(row["role"]), ())),
                **_write_payload(conn, str(row["role"])),
                "users": counts.get(str(row["role"]), 0),
            }
            for row in load_roles(conn)
        ],
        # admin 是唯一带特权语义的角色，不可删除
        "protected": ["admin"],
        # 保留值的含义，界面直接拿去做提示
        "reserved": {"all": ALL, "root": ROOT},
    }


@router.get("/scopes/tree")
def scopes_tree(
    conn: ConnDep, viewer: AdminDep, role: str | None = None, kind: str = "read"
) -> dict[str, Any]:
    """目录树 + 每个目录的读者层、文档数，以及（给了 role 时）当前判定与依据。

    ``kind=read``（缺省）：全库视角——管理员要能勾到自己都没在看的目录，否则没法给别人授权。
    ``kind=write``：**只列这个角色看得见的目录**，从界面上就造不出「能写但看不见」的规则；
    判定看写规则，admin 一律可写。
    """
    if kind not in ("read", "write"):
        raise HTTPException(status_code=422, detail="kind 只能是 read 或 write")
    if kind == "write" and not role:
        raise HTTPException(status_code=422, detail="kind=write 要带 role")
    rows = conn.execute(
        "SELECT dir, count(*) AS n FROM doc WHERE visibility = 'public' "
        "GROUP BY dir ORDER BY dir"
    ).fetchall()
    out = []
    layout = layout_of(conn)
    if kind == "write":
        role_viewer = viewer_for_roles_db(conn, [role])
        write_rules = load_role_write_scopes(conn).get(role or "", ())
        for r in rows:
            directory = r["dir"]
            if not role_viewer.can_see_dir(directory):
                continue
            if role_viewer.is_admin:
                ok, rule = True, None
            else:
                ok, rule = decide(directory, write_rules)
            if never_writable(directory, layout):
                ok = False
            out.append(
                {
                    "dir": directory,
                    "docs": r["n"],
                    "tier": layout.tier_for(directory),
                    "writable": ok,
                    "rule": None if rule is None else {"prefix": rule[0], "allow": rule[1]},
                    "inherited": bool(rule and rule[0] != directory),
                }
            )
        return {"role": role, "kind": "write", "dirs": out}
    rules = load_role_scopes(conn).get(role or "", ())
    for r in rows:
        directory = r["dir"]
        item: dict[str, Any] = {
            "dir": directory,
            "docs": r["n"],
            "tier": layout.tier_for(directory),
        }
        if role:
            ok, rule = decide(directory, rules)
            item["visible"] = ok
            item["rule"] = None if rule is None else {"prefix": rule[0], "allow": rule[1]}
            item["inherited"] = bool(rule and rule[0] != directory)
        out.append(item)
    return {"role": role, "kind": "read", "dirs": out}


@router.get("/scopes/explain")
def scopes_explain(conn: ConnDep, viewer: AdminDep, role: str, dir: str) -> dict[str, Any]:
    """他为什么看得见 / 看不见这个目录——deny 的排查出口。"""
    target = normalize_prefix(dir)
    role_viewer = viewer_for_roles_db(conn, [role])
    ok, rule = decide(target, load_role_scopes(conn).get(role, ()))
    return {
        "role": role,
        "dir": target,
        "visible": ok,
        "rule": None if rule is None else {"prefix": rule[0], "allow": rule[1]},
        "why": role_viewer.explain_dir(target),
        "tier": layout_of(conn).tier_for(target),
    }


@router.post("/roles", status_code=201)
def add_role(conn: ConnDep, viewer: AdminWriteDep, body: NewRole) -> dict[str, Any]:
    try:
        created = create_role(conn, body.role, label=body.label, created_by=viewer.user_id)
        rules = set_role_scopes(
            conn,
            body.role,
            [*[(p, True) for p in body.allow], *[(p, False) for p in body.deny]],
        )
    except RoleExists as exc:
        raise HTTPException(status_code=422, detail=f"角色 {exc} 已存在") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    payload = {**created, **_role_payload(conn, body.role, rules)}
    audit.record(
        conn,
        actor=viewer.user_id or "?",
        action="role_create",
        detail={"role": body.role, "allow": payload["allow"], "deny": payload["deny"]},
    )
    return payload


@router.delete("/roles/{role}", status_code=204)
def remove_role(conn: ConnDep, viewer: AdminWriteDep, role: str) -> None:
    try:
        delete_role(conn, role)
    except UnknownRole as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    except (ProtectedRole, RoleInUse) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit.record(conn, actor=viewer.user_id or "?", action="role_delete", detail={"role": role})


@router.put("/roles/{role}/scopes")
def set_scopes(conn: ConnDep, viewer: AdminWriteDep, role: str, body: ScopeGrant) -> dict[str, Any]:
    """覆盖式设置一个角色的可见目录。改完立刻生效（运行期读的就是这张表）。"""
    try:
        rules = set_role_scopes(
            conn,
            role,
            [*[(p, True) for p in body.allow], *[(p, False) for p in body.deny]],
        )
    except UnknownRole as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    payload = {"role": role, **_role_payload(conn, role, rules)}
    audit.record(
        conn,
        actor=viewer.user_id or "?",
        action="role_scopes",
        detail={"role": role, "allow": payload["allow"], "deny": payload["deny"]},
    )
    return payload


@router.put("/roles/{role}/write-scopes")
def set_write_scopes(
    conn: ConnDep, viewer: AdminWriteDep, role: str, body: WriteScopeGrant
) -> dict[str, Any]:
    """覆盖式设置一个角色的可写目录。改完立刻生效；能写的人也能审这个目录。

    改写权限规则就是在交出写权限：挂 ``AdminWriteDep``——admin 拿只读 token 也是 403。
    """
    try:
        set_role_write_scopes(conn, role, [(r.prefix, r.allow) for r in body.rules])
    except UnknownRole as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    payload = {"role": role, **_write_payload(conn, role)}
    audit.record(
        conn,
        actor=viewer.user_id or "?",
        action="role_write_scope_set",
        detail={"role": role, "allow": payload["write_allow"], "deny": payload["write_deny"]},
    )
    return payload


# ── 写回总览：只读，admin 的只读 token 也能看；写回关着 404 ────────


@router.get("/writeback")
def writeback_overview(conn: ConnDep, viewer: AdminDep, settings: SettingsDep) -> dict[str, Any]:
    """开关、就绪、未推送、上次同步、预处理队列。``queued`` 含正在跑的；两个数只数还在待审的贡献。"""
    from pathlib import Path

    from canon.core.db import get_meta
    from canon.indexing.gitsync import GitError
    from canon.web.api.proposals import require_writeback_enabled
    from canon.writeback import readiness
    from canon.writeback.sync import META_SYNC_ERROR, META_SYNCED_AT

    require_writeback_enabled(settings)
    state = readiness.state(conn, settings, is_admin=viewer.is_admin)
    try:
        unpushed = readiness.unpushed_count(Path(settings.kb_root))
    except GitError:
        cached = readiness.cached(conn)
        unpushed = getattr(cached, "unpushed", 0) or 0
    row = conn.execute(
        "SELECT coalesce(sum(triage_status IN ('queued', 'running')), 0) AS queued, "
        "coalesce(sum(triage_status = 'failed'), 0) AS failed "
        "FROM contribution WHERE status = 'pending'"
    ).fetchone()
    return {
        "enabled": state["enabled"],
        "ready": state["ready"],
        "reason": state["reason"],
        "unpushed": max(int(unpushed or 0), 0),
        "last_sync_at": get_meta(conn, META_SYNCED_AT) or None,
        "last_sync_error": get_meta(conn, META_SYNC_ERROR) or None,
        "triage": {"queued": int(row["queued"]), "failed": int(row["failed"])},
        "notify": _notify_block(conn, settings),
    }


def _notify_block(conn, settings) -> dict[str, Any]:
    """Lark 通知的现状：生效没有、缺什么、通知机器人配没配（**只有布尔**，地址与密钥不下发）、
    队列里待发 / 失败几条、最近一次成功、最近一条失败原因。纯读——GET 端点不许写库。

    没配 Lark 时 ``channels.group`` 是 false、数字全是 0（队列里即使有旧行也不报：这个功能对这个站来说不存在）。
    """
    from canon import notify
    from canon.notify import outbox

    enabled, missing = notify.enabled(settings)
    lark = settings.lark
    if lark is None:
        channels = {"group": False}
        queue: dict[str, Any] = {"pending": 0, "failed": 0, "last_sent_at": None, "last_error": None}
    else:
        channels = lark.redacted()
        queue = outbox.stats(conn)
    return {
        "enabled": enabled,
        "missing": missing,
        "channels": channels,
        "digest_at": settings.notify_digest_at,
        **queue,
    }


@router.post("/notify/test")
def notify_test(
    request: Request,
    conn: ConnDep,
    viewer: AdminWriteDep,
    principal: PrincipalDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    """往通知机器人发一条测试消息（不进 ``notification`` 表）。仅 admin、**仅网页会话**——token 是给工具用的，
    不该拿来让服务器往外发消息（所以挂 ``AdminWriteDep`` 之后，可写 token 也还是 403）。

    没配通知机器人 → 409；Lark 不认（签名不对、关键词、限流……）或连不上 → 502，原因里没有地址与密钥。
    """
    from canon.notify import deliver, lark
    from canon.web.api.proposals import require_writeback_enabled

    require_writeback_enabled(settings)
    if principal.via != "session":
        raise HTTPException(
            status_code=403, detail={"reason": "发测试消息要网页登录：token 是给工具用的，不是给浏览器里的你用的"}
        )
    transport = getattr(request.app.state, "lark_transport", None)
    actor = viewer.user_id or "?"
    try:
        deliver.send_test(settings, transport=transport, actor=actor)
    except ValueError as exc:  # 没配通知机器人：什么都没发
        raise HTTPException(status_code=409, detail={"reason": str(exc)}) from exc
    except lark.LarkError as exc:
        audit.record(conn, actor=actor, action="notify_test", detail={"channel": "group", "ok": False})
        raise HTTPException(status_code=502, detail={"reason": str(exc)}) from exc
    audit.record(conn, actor=actor, action="notify_test", detail={"channel": "group", "ok": True})
    return {"ok": True}
