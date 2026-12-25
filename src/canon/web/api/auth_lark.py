"""用 Lark / 飞书账号登录：发起、回调、登录页要的信息。

这一层只管 HTTP：cookie、重定向、审计与使用日志。判定、开通、绑定在 ``identity.lark_login``，跟 Lark 说话在
``identity.lark_oauth``；生效与否**只认** ``lark_login.login_state``（没生效的 ``start`` 与 ``pending`` 一律 404，
``methods`` 回 ``lark: false``，回调例外——人正走到一半时管理员关了，回登录页的 ``state`` 提示，不对着一页 404）。

两个 cookie 里都只有随机句柄，真东西在 ``lark_login`` 的内存表里：``canon_oauth``（发起，``Path=/api/auth/lark``）、
``canon_lark_pending``（待绑定，``Path=/api``，密码登录那头也要带）。都是 HttpOnly、SameSite=Lax、10 分钟，
Secure 的口径同会话 cookie。回调读会话**只认 cookie**，不认 Bearer token：绑定是网页上的事。

待绑定之后与登录之后的几件事在文件后半：``provision``（撞名后另起名开通，不要会话）、``bind``（已登录绑定，验会话本人的密码）、
``move``（改用老账号）、``DELETE /lark/binding``（本人解绑）。后三个只认**网页会话**（token 一律 403 ``这一步要网页登录``）；
已登录时的密码错一律 403、不用 401——401 会让前端的全局处理把人踢回登录页。

App Secret、授权 code、user_access_token 不进审计、日志与任何响应；审计里不记邮箱，union_id 只记前 8 位。
"""

from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from canon.core import audit, usage
from canon.core.config import Settings
from canon.identity import auth as identity_auth
from canon.identity import larkbind, lark_login, lark_oauth, users
from canon.identity.auth import Principal, resolve_session
from canon.identity.lark_login import FLOWS, PENDINGS, Flow, LoginConfig, Pending
from canon.notify.lark import LarkError
from canon.web.api.session import (
    LOGIN_FAILED,
    LOGIN_LOCKED,
    Credentials,
    _cookie_secure,
    issue_session,
    payload_after_login,
)
from canon.web.deps import SESSION_COOKIE, ConnDep, PrincipalDep, SettingsDep, StatusDep

router = APIRouter(prefix="/api/auth", tags=["auth"])

OAUTH_COOKIE = "canon_oauth"
OAUTH_PATH = "/api/auth/lark"
PENDING_COOKIE = "canon_lark_pending"
PENDING_PATH = "/api"

# 接口二的固定文案
NOT_SESSION = "这一步要网页登录"
PENDING_EXPIRED = "绑定已过期，请重新用 Lark 登录"
CANNOT_PROVISION = "开通不了，请联系管理员"
ACCOUNT_BOUND = "这个账号已经绑定了另一个 Lark 账号；要换绑请找管理员解绑"
LARK_BOUND = "这个 Lark 账号已经绑定了另一个知识库账号；要换绑请找管理员解绑"
BIND_LOCKED = "试错太多次了，10 分钟后再试。"
BIND_WRONG = "密码不对"
NOT_PROVISIONED = "只有用 Lark 自助开通、还没有密码的账号才能改用老账号"
SAME_ACCOUNT = "这就是你现在的账号"
UNBIND_NEEDS_PASSWORD = "你的账号没有密码，解绑后就登不进来了；请找管理员"


# ── cookie 与重定向 ─────────────────────────────────────────────────────


def _set_cookie(response: Response, request: Request, settings: Settings, name: str, value: str, path: str) -> None:
    response.set_cookie(
        name, value, httponly=True, samesite="lax", max_age=lark_login.TTL_SECONDS, path=path,
        secure=_cookie_secure(request, settings),
    )


def _set_pending(response: Response, request: Request, settings: Settings, pending: Pending) -> None:
    """记一条「待绑定」，把它的口令种到 ``response`` 上；请求里带来的旧口令连记录一起换掉，不留着占位置。"""
    stale = request.cookies.get(PENDING_COOKIE)
    if stale:
        PENDINGS.drop(stale)
    _set_cookie(response, request, settings, PENDING_COOKIE, PENDINGS.put(pending), PENDING_PATH)


def _clear(response: Response, name: str, path: str) -> None:
    response.delete_cookie(name, path=path)


def _redirect(url: str) -> RedirectResponse:
    """302，带 ``Cache-Control: no-store``：发起与回调的响应都不许被缓存。"""
    return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})


def _login_url(next_: str, **query: str) -> str:
    """登录页地址：``query`` 是固定代码（``error=state`` / ``lark=pending``），``next`` 是 ``/`` 时不带。"""
    parts = [f"{key}={value}" for key, value in query.items()]
    if next_ != "/":
        parts.append(f"next={quote(next_, safe='')}")
    return "/login?" + "&".join(parts)


def _require_effective(request: Request, conn: sqlite3.Connection) -> LoginConfig:
    state = lark_login.login_state(conn, request.app.state.settings)
    if not state.effective or state.config is None:
        raise HTTPException(status_code=404, detail="not found")
    return state.config


def _can_provision(conn: sqlite3.Connection, cfg: LoginConfig, pending: Pending) -> bool:
    """「用别的用户名开通」现在开得成吗：只在撞名时给，而且开着自助开通、默认角色还有剩。

    每次现算：设置可能在这十分钟里变过。没撞名的待绑定（比如已登录的人从侧栏来绑）没有这个选项。
    """
    return pending.clash is not None and cfg.self_provision and bool(lark_login.usable_roles(conn, cfg))


def _web_session(principal: Principal) -> str:
    """只认网页会话（token 不行）：返回会话本人的用户名。绑定、改用老账号、解绑都是网页上的事。"""
    if principal.via != "session":
        raise HTTPException(status_code=403, detail=NOT_SESSION)
    return principal.username


def _live_pending(request: Request) -> tuple[str, Pending]:
    """这次请求带的待绑定口令与它对应的记录；口令没带、不认得、过期了一律 404。"""
    token = request.cookies.get(PENDING_COOKIE)
    pending = PENDINGS.peek(token) if token else None
    if token is None or pending is None:
        raise HTTPException(status_code=404, detail=PENDING_EXPIRED)
    return token, pending


def _claim_pending(token: str) -> Pending:
    """把待绑定记录取走（取出即删）。两个请求抢同一个口令（双击、两个标签页），只有一个取得到，后到的 404。"""
    pending = PENDINGS.take(token)
    if pending is None:
        raise HTTPException(status_code=404, detail=PENDING_EXPIRED)
    return pending


def _login_failed(conn: sqlite3.Connection, ip: str | None, username: str, *, locked: bool) -> None:
    """「改用老账号」验老账号的密码失败或被锁：记审计与使用日志，口径同 ``POST /api/session``（审计多一个 ``via`` 记号）。"""
    detail: dict[str, Any] = {"ip": ip}
    if locked:
        detail["locked"] = True
    audit.record(conn, actor=username or "?", action="login_failed", detail=detail | {"via": "lark_move"})
    usage.record(
        user=username, ip=ip, channel="网页", what="登录", status=usage.REFUSED,
        detail={"原因": "试错太多，暂时锁定" if locked else "用户名或密码不对，或账号已停用"},
    )


# ── 登录页要的信息 ──────────────────────────────────────────────────────


@router.get("/methods")
def methods(request: Request, response: Response, conn: ConnDep) -> dict[str, Any]:
    """登录页挂载时取一次：能不能用 Lark 登录、开没开自助开通；带着有效的待绑定口令时多一个 ``pending``。

    登录页显示不显示「待绑定」那一块**看这里**（也就是看 cookie），不看地址栏里的 ``lark=pending``。
    口令认不出来（过期、服务重启、Lark 登录已经关了）就顺手把 cookie 删掉。
    """
    response.headers["Cache-Control"] = "no-store"  # 内容随 cookie 变
    cfg = lark_login.login_state(conn, request.app.state.settings).config
    body: dict[str, Any] = {
        "password": True,
        "lark": cfg is not None,
        "self_provision": cfg is not None and cfg.self_provision,
    }
    token = request.cookies.get(PENDING_COOKIE)
    if token:
        pending = PENDINGS.peek(token) if cfg is not None else None
        if pending is None:
            PENDINGS.drop(token)
            _clear(response, PENDING_COOKIE, PENDING_PATH)
        else:
            body["pending"] = {
                "name": pending.name,
                "clash": pending.clash,
                "can_provision": _can_provision(conn, cfg, pending),
            }
    return body


@router.delete("/lark/pending", status_code=204)
def drop_pending(request: Request, conn: ConnDep) -> Response:
    """「不绑了」：删记录、清 cookie。"""
    _require_effective(request, conn)
    token = request.cookies.get(PENDING_COOKIE)
    if token:
        PENDINGS.drop(token)
    out = Response(status_code=204)
    _clear(out, PENDING_COOKIE, PENDING_PATH)
    return out


# ── 发起 ────────────────────────────────────────────────────────────────


@router.get("/lark/start")
def start(request: Request, conn: ConnDep, next_: str = Query("/", alias="next")) -> RedirectResponse:
    """记一条「发起」（state、PKCE verifier、校验过的 next），302 到 Lark 的授权页。没生效 404。"""
    cfg = _require_effective(request, conn)
    base = request.app.state.settings
    stale = request.cookies.get(OAUTH_COOKIE)
    if stale:  # 同一个浏览器又点了一次：上一条没用了
        FLOWS.drop(stale)
    verifier, challenge = lark_oauth.pkce_pair()
    state = secrets.token_urlsafe(32)
    handle = FLOWS.put(Flow(state=state, verifier=verifier, next=lark_login.safe_next(next_)))
    url = lark_oauth.authorize_url(
        cfg.platform, cfg.app_id, lark_login.callback_url(base) or "", state, challenge, read_email=cfg.read_email
    )
    out = _redirect(url)
    _set_cookie(out, request, base, OAUTH_COOKIE, handle, OAUTH_PATH)
    return out


# ── 回调 ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _Done:
    """回调的结论：去哪儿；要不要给 ``login`` 里的账号开会话（账号, tenant_key）；要不要记一条「待绑定」。"""

    url: str
    login: tuple[str, str] | None = None
    pending: Pending | None = None


def _session_user(request: Request, conn: sqlite3.Connection) -> str | None:
    """这次请求带的**网页会话**是谁（只认 cookie，不认 Bearer）。"""
    found = resolve_session(conn, request.cookies.get(SESSION_COOKIE) or "")
    return None if found is None else found.username


def _failure_url(code: str, next_: str, session_user: str | None) -> str:
    """失败去哪儿：没会话回登录页，有会话回原来的页面（由页面弹提示）。"""
    if session_user is not None:
        return lark_login.with_param(next_, "lark", code)
    return _login_url(next_, error=code)


def _decide(
    request: Request,
    conn: sqlite3.Connection,
    base: Settings,
    flow: Flow | None,
    code: str | None,
    state: str | None,
    error: str | None,
) -> _Done:
    """``flow`` 是 cookie 句柄取出来的发起记录（取不到是 ``None``）。"""
    cfg = lark_login.login_state(conn, base).config
    if cfg is None:
        # 走到一半管理员关了（或配置缺了）：回登录页的「超时」提示，不留审计——没有「登录」可言
        return _Done(_login_url("/", error="state"))
    ip = request.client.host if request.client else None
    session_user = _session_user(request, conn)
    next_ = lark_login.safe_next(flow.next) if flow is not None else "/"  # 回跳前再校验一次

    def fail(reason: str, detail: str, union: str = "") -> _Done:
        audit.record(
            conn, actor="?", action="login_failed",
            detail={"via": "lark", "reason": reason, "detail": detail, "union": union},
        )
        usage.record(
            user="?", ip=ip, channel="网页", what="登录", status=usage.REFUSED,
            detail={"方式": "Lark", "原因": reason},
        )
        return _Done(_failure_url(reason, next_, session_user))

    if flow is None:
        return fail("state", "no_flow")
    if not state or not secrets.compare_digest(flow.state.encode(), state.encode()):
        return fail("state", "state_mismatch")
    if error:  # 授权页上点了拒绝；错误文本是对方带来的，不进审计
        return fail("denied", "user_denied" if error == "access_denied" else "provider_error")
    if not code:
        return fail("lark", "no_code")

    transport = getattr(request.app.state, "lark_login_request", None)
    try:
        token = lark_oauth.exchange_code(
            cfg.platform, cfg.app_id, cfg.app_secret, code, flow.verifier, lark_login.callback_url(base) or "",
            request=transport,
        )
    except LarkError as exc:  # 文本只有 Lark 的 code + msg 或异常类型名（lark_oauth 保证没有密值）
        reason = "no_access" if exc.code in lark_oauth.NO_ACCESS_CODES else "lark"
        return fail(reason, f"exchange: {exc}")
    try:
        user = lark_oauth.fetch_user(cfg.platform, token, request=transport)
    except LarkError as exc:
        return fail("lark", f"user_info: {exc}")

    union = user.union_id[:8]
    outcome = lark_login.decide(conn, cfg, user, session_user=session_user)
    if outcome.kind == "no_access":  # 租户不符 / 绑的账号停用了：对外同一句话，细分原因只进审计
        return fail("no_access", outcome.reason, union)
    if outcome.kind in ("login", "provisioned") and outcome.username is not None:
        if outcome.kind == "login":
            return _Done(next_, login=(outcome.username, user.tenant_key))
        usage.record(user=outcome.username, ip=ip, channel="网页", what="开通账号", status=usage.OK)
        return _Done(lark_login.with_param(next_, "lark", "welcome"), login=(outcome.username, user.tenant_key))
    if outcome.kind in ("already", "taken"):  # 只有已登录的人会走到
        return _Done(lark_login.with_param(next_, "lark", outcome.kind))
    # 待绑定。开通被拒（默认角色全失效等）另记一条，管理员好查
    if outcome.reason:
        audit.record(
            conn, actor="?", action="lark_provision_refused", detail={"reason": outcome.reason, "union": union}
        )
    pending = Pending(
        union_id=user.union_id,
        tenant_key=user.tenant_key,
        name=user.name,
        clash=outcome.clash,
        next=next_,
    )
    if session_user is not None:  # 从侧栏来的：回页面弹框要密码
        return _Done(lark_login.with_param(next_, "lark", "bind"), pending=pending)
    return _Done(_login_url(next_, lark="pending"), pending=pending)


@router.get("/lark/callback")
def callback(
    request: Request,
    conn: ConnDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Lark 授权完回跳到这里。发起记录取出即删（同一个口令只能用一次，重放是 ``state`` 错误）。"""
    base = request.app.state.settings
    handle = request.cookies.get(OAUTH_COOKIE)
    flow = FLOWS.take(handle) if handle else None
    done = _decide(request, conn, base, flow, code, state, error)
    out = _redirect(done.url)
    _clear(out, OAUTH_COOKIE, OAUTH_PATH)
    if done.login is not None:
        username, tenant_key = done.login
        issue_session(request, out, conn, base, username, via="lark", tenant_key=tenant_key)
        stale = request.cookies.get(PENDING_COOKIE)  # 已经登进去了，先前没绑成的待绑定作废
        if stale:
            PENDINGS.drop(stale)
            _clear(out, PENDING_COOKIE, PENDING_PATH)
    if done.pending is not None:
        _set_pending(out, request, base, done.pending)
    return out


# ── 待绑定之后：另起名开通、已登录绑定 ──────────────────────────────────


@router.post("/lark/provision")
def provision(
    request: Request, response: Response, conn: ConnDep, status: StatusDep, settings: SettingsDep
) -> dict[str, Any]:
    """撞名后选「不是我的」：用别的用户名（``-2`` … ``-9``，都被占就 ``lark-`` 加随机串）开通，登录，清待绑定。

    不要会话（人在登录页上），要待绑定口令。现在开不了（没撞名 / 自助开通关了 / 默认角色没了）→ 409。
    建号与绑定在一个事务里（``lark_login.provision``），被拒就整个回滚。判定开得成之后才把口令**取走**（取出即删，
    两个请求抢同一个口令只有一个往下走，后到的 404）：预检不过的 409 不动口令，还能用密码绑；开通时被拒的 409 口令已经用掉了。
    """
    cfg = _require_effective(request, conn)
    token, pending = _live_pending(request)
    if not _can_provision(conn, cfg, pending):
        raise HTTPException(status_code=409, detail=CANNOT_PROVISION)
    pending = _claim_pending(token)
    username = lark_login.suffixed_username(conn, pending.clash, pending.union_id)
    try:
        lark_login.provision(conn, cfg, pending, username)
    except lark_login.ProvisionRefused as refused:  # 判定之后设置变了、名字被占了、这个 Lark 被别处绑走了
        audit.record(
            conn, actor="?", action="lark_provision_refused",
            detail={"reason": refused.reason, "union": pending.union_id[:8]},
        )
        out = JSONResponse(status_code=409, content={"detail": CANNOT_PROVISION})
        _clear(out, PENDING_COOKIE, PENDING_PATH)  # 记录已经取走了，cookie 留着没用
        return out
    ip = request.client.host if request.client else None
    usage.record(user=username, ip=ip, channel="网页", what="开通账号", status=usage.OK)
    _clear(response, PENDING_COOKIE, PENDING_PATH)
    issue_session(request, response, conn, request.app.state.settings, username, via="lark", tenant_key=pending.tenant_key)
    return payload_after_login(conn, username, status, settings)


class BindBody(BaseModel):
    password: str = Field(min_length=1, max_length=256)


@router.post("/lark/bind", response_model=None)
def bind(
    request: Request, response: Response, conn: ConnDep, principal: PrincipalDep, body: BindBody
) -> dict[str, Any] | JSONResponse:
    """已登录的人把待绑定的 Lark 绑到自己账号上：要网页会话、待绑定口令，验**会话本人**的密码。

    密码错 403（不是 401：前端的全局 401 处理会把人踢回登录页），计入自助改密那本账（5 次 / 10 分钟）。
    绑成功与撞车（账号已绑别的 Lark / 这个 Lark 已绑别的账号）都清待绑定；密码错、被锁则保留，可以再试。
    密码验过之后才把口令**取走**（取出即删）：两个请求抢同一个口令只有一个往下走，后到的 404（不是 409）。
    """
    _require_effective(request, conn)
    username = _web_session(principal)
    token, pending = _live_pending(request)
    try:
        verified = identity_auth.password_attempt(
            username, lambda: users.authenticate(conn, username, body.password)
        )
    except identity_auth.TooManyAttempts:
        raise HTTPException(status_code=429, detail=BIND_LOCKED) from None
    if verified is None:
        raise HTTPException(status_code=403, detail=BIND_WRONG)
    identity_auth.clear_password_failures(username)
    pending = _claim_pending(token)
    outcome = lark_login.bind_pending(conn, username, pending, how="session")
    if outcome == "bound":
        _clear(response, PENDING_COOKIE, PENDING_PATH)
        return {"lark_bind": "bound", "name": pending.name}
    # 账号那头优先报（同 ``larkbind.bind``）：它已经有绑定就是账号侧，否则就是这个 Lark 被别的账号占了
    own = larkbind.binding_for_user(conn, username) is not None
    out = JSONResponse(status_code=409, content={"detail": ACCOUNT_BOUND if own else LARK_BOUND})
    _clear(out, PENDING_COOKIE, PENDING_PATH)
    return out


# ── 改用老账号、本人解绑 ────────────────────────────────────────────────

#: ``MoveRefused.reason`` → (状态码, 文案)。老账号不存在 / 已停用与「密码不对」一个口径：不透露它在不在
_MOVE_REFUSED = {
    "not_provisioned": (409, NOT_PROVISIONED),
    "old_bound": (409, ACCOUNT_BOUND),
    "same": (409, SAME_ACCOUNT),
    "old_inactive": (403, LOGIN_FAILED),
}


@router.post("/lark/move")
def move(
    request: Request,
    response: Response,
    conn: ConnDep,
    principal: PrincipalDep,
    status: StatusDep,
    settings: SettingsDep,
    creds: Credentials,
) -> dict[str, Any]:
    """改用老账号：Lark 自助开通、还没有密码的账号，把 Lark 绑定挪到自己的老账号上。

    验老账号的用户名密码，走登录口那一套试错限流（``login_attempt``，429）；错了 403（不是 401）。
    成功后新号停用（它的会话与 token 随之作废），给老账号发新会话，返回老账号的会话载荷。
    密码错与被锁都记 ``login_failed`` 审计与使用日志（口径同 ``POST /api/session``），好让盯暴力猜密码的人看得到。
    """
    _require_effective(request, conn)
    fresh = _web_session(principal)
    ip = request.client.host if request.client else None
    try:
        verified = identity_auth.login_attempt(
            creds.username, lambda: users.authenticate(conn, creds.username, creds.password)
        )
    except identity_auth.TooManyAttempts:
        _login_failed(conn, ip, creds.username, locked=True)
        raise HTTPException(status_code=429, detail=LOGIN_LOCKED) from None
    if verified is None:
        _login_failed(conn, ip, creds.username, locked=False)
        raise HTTPException(status_code=403, detail=LOGIN_FAILED)
    identity_auth.clear_login_failures(creds.username)
    try:
        lark_login.move_to(conn, fresh, creds.username)
    except lark_login.MoveRefused as refused:
        code, detail = _MOVE_REFUSED[refused.reason]
        raise HTTPException(status_code=code, detail=detail) from None
    binding = larkbind.binding_for_user(conn, creds.username)
    issue_session(
        request, response, conn, request.app.state.settings, creds.username,
        via="lark", tenant_key="" if binding is None else binding.tenant_key,
    )
    return payload_after_login(conn, creds.username, status, settings)


@router.delete("/lark/binding", status_code=204)
def unbind_self(request: Request, conn: ConnDep, principal: PrincipalDep) -> Response:
    """本人解绑：要网页会话，而且账号有密码才行（没有密码的账号解了就再也登不进来，要找管理员）。"""
    _require_effective(request, conn)
    username = _web_session(principal)
    if larkbind.binding_for_user(conn, username) is None:
        raise HTTPException(status_code=404, detail="这个账号没有绑定 Lark")
    if not users.has_password(conn, username):
        raise HTTPException(status_code=409, detail=UNBIND_NEEDS_PASSWORD)
    if lark_login.unbind(conn, username, by="self", actor=username) is None:  # 刚被管理员解了
        raise HTTPException(status_code=404, detail="这个账号没有绑定 Lark")
    return Response(status_code=204)
