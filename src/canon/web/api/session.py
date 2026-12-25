"""会话与页面聚合端点。

SPA 把「我是谁、我能看到什么」当成第一个请求；这里是那个请求。
登录失败的口径与 SSR 时代一字不差：**不区分用户名错 / 密码错 / 已停用**，
分开提示等于给出一个「用户名是否存在」的探测接口。
"""

from __future__ import annotations

import collections
import datetime
import threading
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from canon.core import audit, usage
from canon.core.config import WRITEBACK_OFF
from canon.core.db import get_meta
from canon.core.layout import ROOT_ZONE, layout_of
from canon.core.provenance import STALE_DAYS
from canon.core.zones import zone_dir
from canon.identity import auth as identity_auth
from canon.identity import lark_login
from canon.identity.auth import (
    create_session,
    purge_expired_sessions,
    revoke_session,
    token_hash,
)
from canon.identity.users import (
    authenticate,
    get_user,
    password_problem,
    set_password,
)
from canon.query.dashboard import (
    activity_timeline,
    overview,
    tag_distribution,
    term_cloud,
    top_entities,
)
from canon.query.docs import known_zones, recently_updated, scope_clause, uses_evidence, zone_counts, zone_directories
from canon.query.graph import global_graph
from canon.query.health import (
    broken_links,
    missing_frontmatter,
    orphan_docs,
    stale_docs,
)
from canon.query.services import public_services
from canon.skills import store as skills_store
from canon.web.deps import (
    SESSION_COOKIE,
    ApiViewerDep,
    ConnDep,
    PrincipalDep,
    SettingsDep,
    StatusDep,
)
from canon.writeback import readiness
from canon.writeback.counts import can_write_somewhere, counts_for

router = APIRouter(prefix="/api", tags=["session"])

LOGIN_FAILED = "用户名或密码不正确，或账号已停用。"
LOGIN_LOCKED = "登录试错太多次了，10 分钟后再试。"
SESSION_MAX_AGE = 14 * 24 * 3600


def _cookie_secure(request: Request, settings) -> bool:
    """会话 cookie 要不要带 ``Secure``：这一次访问对浏览器来说是不是 https。

    请求本身是 https 就带。TLS 常在前面的反代 / 网关上就卸了，到应用这里是 http，所以再认
    一条：访问的域名就是 ``CANON_PUBLIC_URL`` 那个、而它写的是 https。别的情况不带——
    本机 ``http://127.0.0.1``、``kubectl port-forward`` 带了 ``Secure`` 浏览器不回传，登不进去。
    """
    if request.url.scheme == "https":
        return True
    public = urlsplit(settings.public_url or "")
    return public.scheme == "https" and bool(public.hostname) and (
        request.url.hostname == public.hostname
    )


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


def _viewer_payload(
    conn,
    viewer,
    status,
    llm_ready: bool = False,
    writeback: dict[str, Any] | None = None,
    counts: dict[str, int] | None = None,
    skills: dict[str, Any] | None = None,
) -> dict[str, Any]:
    writeback = writeback or {"enabled": False, "ready": False, "reason": WRITEBACK_OFF}
    return {
        # 技能区的角标：开没开、可更新数、待审数（admin）。``store.counts`` 的形状
        "skills": skills if skills is not None else {"enabled": False, "updates": 0, "pending_review": 0},
        # 站内 agent 配好了没。**只是个布尔**——密钥、base_url、模型名都不下发。
        "llm_ready": llm_ready,
        # 写回：开没开、就绪没有、为什么——写入口与侧栏都按它。非 admin 看到的
        # reason 已经是 readiness.state 换过的通用提示，这里不用再处理一遍。
        "writeback": writeback,
        # 这一次会话能不能写点什么：可写 ∧ 看得见 ∧ 没被路径闸门拦死（交集口径，
        # 补上可见性那一环）。token 页的「允许写入」靠它。**不是** ``viewer.can_write_any``——
        # 那个只看写规则放行没有，不管规则扣的目录看不看得见、是不是受保护目录。
        "can_write_any": can_write_somewhere(conn, viewer),
        # 角标。
        "counts": counts
        if counts is not None
        else {"review": 0, "todo": 0, "todo_claimed_by_me": 0, "mine_unseen": 0},
        "user_id": viewer.user_id,
        "roles": list(viewer.roles),
        "scopes": [{"prefix": p, "allow": a} for p, a in viewer.flat_scopes],
        "is_admin": viewer.is_admin,
        "index": status.as_dict(),
        "stale_days": STALE_DAYS,
        # 规范（canon.toml）里给界面用的那部分：库名、分区。看不到的分区不下发
        "layout": _layout_payload(conn, viewer),
    }


def _layout_payload(conn, viewer) -> dict[str, Any]:
    layout = layout_of(conn)
    declared = {s.path: s for s in layout.sections}
    zones = [p for p in declared if viewer.can_see_dir(p)]
    zones += [z for z in known_zones(conn, viewer=viewer) if z not in declared]
    return {
        "name": layout.name,
        "evidence": uses_evidence(conn, viewer=viewer),
        "sections": [
            {
                "path": z,
                "label": declared[z].label if z in declared else "",
                "kind": declared[z].kind if z in declared else "doc",
                "declared": z in declared,
                "protected": layout.is_protected(z),
            }
            for z in zones
        ],
    }


def _payload_for(conn, viewer, status, settings) -> dict[str, Any]:
    """两个 ``/session`` 端点（读会话、登录）要的是同一份东西，拼装只在这一处。"""
    return _viewer_payload(
        conn,
        viewer,
        status,
        settings.llm is not None,
        readiness.state(conn, settings, is_admin=viewer.is_admin),
        counts_for(conn, viewer),
        skills_store.counts(conn, viewer, settings),  # 纯读
    )


@router.get("/session")
def read_session(
    request: Request, conn: ConnDep, viewer: ApiViewerDep, status: StatusDep, settings: SettingsDep
) -> dict[str, Any]:
    return {
        **_payload_for(conn, viewer, status, settings),
        # 侧栏「登录方式」要的：Lark 登录开没开、这个账号绑没绑、有没有密码。
        # 只在读会话里给；``POST /api/session`` 的响应不带它（不带口令登录时逐字节不变）
        "lark": lark_login.session_info(conn, request.app.state.settings, viewer.user_id),
    }


def issue_session(
    request: Request,
    response: Response,
    conn,
    settings,
    username: str,
    *,
    via: str = "password",
    tenant_key: str = "",
) -> None:
    """给 ``username`` 开一个网页会话：清过期会话、签发、记审计与使用日志、把会话 cookie 种到 ``response`` 上。

    密码登录与 Lark 登录共用这一处。``via == "password"`` 时审计 detail 仍是 ``{"ip", "roles"}``；
    ``"lark"`` 时多 ``via`` 与 ``tenant_key``，使用日志多记一笔「方式：Lark」。账号得是在用的（``create_session`` 会拒）。
    """
    ip = request.client.host if request.client else None
    # 顺手扫掉过期会话：它们早就不认了，只是没人删；登录本来就要写库，不多占一次写锁。
    purge_expired_sessions(conn)
    token = create_session(conn, username)
    user = get_user(conn, username)
    detail: dict[str, Any] = {"ip": ip, "roles": list(user.roles) if user is not None else []}
    if via != "password":
        detail |= {"via": via, "tenant_key": tenant_key}
    audit.record(conn, actor=username, action="login", detail=detail)
    if via == "lark":
        usage.record(user=username, ip=ip, channel="网页", what="登录", status=usage.OK, detail={"方式": "Lark"})
    else:
        usage.record(user=username, ip=ip, channel="网页", what="登录", status=usage.OK)
    response.set_cookie(
        SESSION_COOKIE, token, httponly=True, samesite="lax",
        max_age=SESSION_MAX_AGE, path="/", secure=_cookie_secure(request, settings),
    )


def payload_after_login(conn, username: str, status, settings) -> dict[str, Any]:
    """刚登录的人的会话载荷（新会话的可见范围要立刻算出来给前端，省一次往返）。"""
    from canon.identity.access import viewer_from_db

    # 刚登录的是网页会话：可写（写什么仍由写规则管）。
    viewer = viewer_from_db(conn, username, write_allowed=True)
    if viewer is None:  # pragma: no cover —— 调用方已经保证账号在用
        raise HTTPException(status_code=401, detail=LOGIN_FAILED)
    return _payload_for(conn, viewer, status, settings)


@router.post("/session")
def open_session(
    request: Request,
    response: Response,
    conn: ConnDep,
    status: StatusDep,
    creds: Credentials,
    settings: SettingsDep,
) -> dict[str, Any]:
    ip = request.client.host if request.client else None
    # 试错限流：先看锁没锁，再验密码——锁住期间连对的密码也不放，不然猜中的那一次照样进得来。
    # 只按用户名计（与自助改密同一个考虑：办公网整层 NAT，按 IP 会把一起办公的人锁在一起）。
    try:
        user = identity_auth.login_attempt(
            creds.username, lambda: authenticate(conn, creds.username, creds.password)
        )
    except identity_auth.TooManyAttempts:
        audit.record(
            conn, actor=creds.username or "?", action="login_failed",
            detail={"ip": ip, "locked": True},
        )
        usage.record(
            user=creds.username, ip=ip, channel="网页", what="登录", status=usage.REFUSED,
            detail={"原因": "试错太多，暂时锁定"},
        )
        raise HTTPException(status_code=429, detail=LOGIN_LOCKED) from None
    if user is None:
        audit.record(
            conn, actor=creds.username or "?", action="login_failed", detail={"ip": ip}
        )
        usage.record(
            user=creds.username, ip=ip, channel="网页", what="登录", status=usage.REFUSED,
            detail={"原因": "用户名或密码不对，或账号已停用"},
        )
        raise HTTPException(status_code=401, detail=LOGIN_FAILED)
    identity_auth.clear_login_failures(user.username)
    issue_session(request, response, conn, settings, user.username)
    payload = payload_after_login(conn, user.username, status, settings)
    # 带着「待绑定」口令来的（先用 Lark 授权、没有对应账号，回登录页输了密码）：密码对了才绑。
    # 密码错的上面已经 401 走了，口令原样留着；没带口令的人，下面一行都不走——响应与 cookie 逐字节不变
    from canon.web.api import auth_lark  # 放在函数里：auth_lark 反过来要用本模块的 issue_session

    pending_token = request.cookies.get(auth_lark.PENDING_COOKIE)
    if pending_token:
        pending = lark_login.PENDINGS.take(pending_token)  # 用后即删；两个请求抢同一个口令，后到的当没带
        auth_lark._clear(response, auth_lark.PENDING_COOKIE, auth_lark.PENDING_PATH)
        if pending is not None and lark_login.login_state(conn, request.app.state.settings).effective:
            payload["lark_bind"] = lark_login.bind_pending(conn, user.username, pending, how="login")
    return payload


class PasswordChangeBody(BaseModel):
    old_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


@router.put("/session/password")
def change_my_password(
    request: Request, conn: ConnDep, principal: PrincipalDep, body: PasswordChangeBody
) -> dict[str, Any]:
    """自助修改密码。

    三道闸：必须是**网页会话**（Bearer token 一律 403——token 被偷时不该能顺势锁死
    真主人）、必须知道**旧密码**（知识因素）、**5 次 / 10 分钟**的试错限流
    （这个端点等于给在线爆破开了个口子，不能裸奔）。成功后踢掉其他设备、保留当前
    会话；**不吊销 API token**（独立凭据，有自己的吊销入口）。

    端点没有 username 参数：只作用于当前登录者，想改别人走 admin 端点——从根上
    不存在越权面。
    """
    if principal.via != "session":
        raise HTTPException(
            status_code=403,
            detail={"reason": "改密码要网页登录：token 是给工具用的，不是给浏览器里的你用的"},
        )
    username = principal.username
    try:
        verified = identity_auth.password_attempt(
            username, lambda: authenticate(conn, username, body.old_password)
        )
    except identity_auth.TooManyAttempts:
        raise HTTPException(
            status_code=429,
            detail={"reason": "旧密码试错太多次了，10 分钟后再试"},
        ) from None
    if verified is None:
        # 旧密码错用 403 而不是 401：前端的 401 全局处理器会清会话踢回登录页
        # （main.ts），输错一次旧密码不该把人登出。
        raise HTTPException(status_code=403, detail={"reason": "旧密码不对"})
    problem = password_problem(
        body.new_password, old_password=body.old_password, username=username
    )
    if problem is not None:
        raise HTTPException(status_code=422, detail={"reason": problem})
    identity_auth.clear_password_failures(username)
    current = request.cookies.get(SESSION_COOKIE)
    revoked = set_password(
        conn,
        username,
        body.new_password,
        keep_session_hash=token_hash(current) if current else None,
    )
    audit.record(conn, actor=username, action="password_changed", detail={"via": "session"})
    return {"ok": True, "sessions_revoked": revoked}


@router.delete("/session", status_code=204)
def close_session(request: Request, conn: ConnDep) -> Response:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        revoke_session(conn, token)
    out = Response(status_code=204)
    out.delete_cookie(SESSION_COOKIE, path="/")
    # 待绑定等于「这个浏览器里下一个输对密码的账号会被绑上 Lark 身份 X」：登出时手上还留着的一并删掉，
    # 免得下一个人用密码登录被绑上前一个人的 Lark。只在带着口令时才动——没带的登出，响应与从前逐字节一样。
    from canon.web.api import auth_lark  # 放在函数里：auth_lark 反过来要用本模块的 issue_session

    pending_token = request.cookies.get(auth_lark.PENDING_COOKIE)
    if pending_token:
        lark_login.PENDINGS.drop(pending_token)
        auth_lark._clear(out, auth_lark.PENDING_COOKIE, auth_lark.PENDING_PATH)
    return out


#: 首页聚合的缓存：键见 ``_home_key``。进程内、留最近 ``_HOME_CACHE_MAX`` 份——键里带着
#: 「索引是哪一版」，索引一动旧的自然没人再取，不用另写失效逻辑。
_HOME_CACHE: collections.OrderedDict[tuple, dict[str, Any]] = collections.OrderedDict()
_HOME_CACHE_MAX = 32
_HOME_CACHE_LOCK = threading.Lock()


def _home_key(conn, viewer, settings, today: datetime.date) -> tuple:
    """首页聚合取决于什么，键里就有什么：

    - 哪个库、索引是哪一版（``index_gen`` 每轮索引加一；再带上时间与 commit，库文件被换成
      另一份时也认得出）；
    - 看的人能看到哪些目录（角色、目录规则、白名单）——**不是** user_id：可见范围一样的人
      看到的首页一样；
    - 今天几号：超期文档数按天变。
    """
    return (
        str(settings.db_path),
        get_meta(conn, "index_gen"),
        get_meta(conn, "indexed_at"),
        get_meta(conn, "commit_sha"),
        today.isoformat(),
        viewer.roles,
        viewer.scopes,
        viewer.dir_allowlist,
    )


@router.get("/home")
def home(
    conn: ConnDep, viewer: ApiViewerDep, status: StatusDep, settings: SettingsDep
) -> dict[str, Any]:
    """首页要的一切，一个请求拿完。

    九块看板的聚合按 ``_home_key`` 缓存（一千篇的库现算一遍要一百多毫秒，是最慢的读接口）；
    索引状态与日期每次现取——「索引落后多久」是按分钟变的。
    """
    today = datetime.date.today()
    key = _home_key(conn, viewer, settings, today)
    with _HOME_CACHE_LOCK:
        body = _HOME_CACHE.get(key)
        if body is not None:
            _HOME_CACHE.move_to_end(key)
    if body is None:
        body = _home_body(conn, viewer)
        with _HOME_CACHE_LOCK:
            _HOME_CACHE[key] = body
            while len(_HOME_CACHE) > _HOME_CACHE_MAX:
                _HOME_CACHE.popitem(last=False)
    return {**body, "index": status.as_dict(), "today": today.isoformat()}


def _home_body(conn, viewer) -> dict[str, Any]:
    """首页里只取决于索引与可见范围的那部分（见 ``_home_key``）。"""
    counts = zone_counts(conn, viewer=viewer)
    return {
        "total": sum(n for _, n in counts),
        "zones": [{"zone": z, "count": n} for z, n in counts],
        "broken_count": len(broken_links(conn, viewer)),
        "frontmatter_count": len(missing_frontmatter(conn, viewer)),
        "orphan_count": len(orphan_docs(conn, viewer)),
        "stale_count": len(
            stale_docs(conn, viewer=viewer)
        ),
        "stale_days": STALE_DAYS,
        "recent": [
            d.as_dict(include_body=False)
            for d in recently_updated(conn, viewer=viewer, limit=15)
        ],
        # ── 看板。一屏九块 = 一个请求：分九个端点去拿
        # 只会让首页出现九种加载状态。聚合都是几十到几百行的小数据。
        "overview": overview(conn, viewer=viewer),
        "terms": term_cloud(conn, viewer=viewer, limit=60),
        "tag_dist": tag_distribution(conn, viewer=viewer, limit=8),
        "entities": top_entities(conn, viewer=viewer, limit=10),
        "timeline": activity_timeline(conn, viewer=viewer, weeks=26),
        # 缩略图，节点上限 80——首页那个角落画不下更多，也不该为它等一秒
        "graph": global_graph(
            conn, viewer=viewer, limit=80, service_hubs=True
        ).as_dict(),
    }


@router.get("/facets")
def facets(conn: ConnDep, viewer: ApiViewerDep) -> dict[str, Any]:
    """检索页筛选器的取值域。

    ``zones`` 是**展示分面**：只列这个人实际看得到内容的分区，
    真正的可见范围是 ``scopes`` 那组目录规则。
    """
    seen = {z for z, _ in zone_counts(conn, viewer=viewer)}
    scope = scope_clause(conn, viewer, alias="d")
    seen_clause, seen_params = scope if scope else ("0", [])
    return {
        "zones": [z for z in known_zones(conn, viewer=viewer) if z in seen],
        "scopes": [{"prefix": p, "allow": a} for p, a in viewer.flat_scopes],
        "services": [s["name"] for s in public_services(conn, viewer=viewer)],
        "evidence": [
            r["evidence_cat"]
            for r in conn.execute(
                "SELECT DISTINCT d.evidence_cat FROM doc d "
                f"WHERE d.evidence_cat IS NOT NULL AND {seen_clause} ORDER BY d.evidence_cat",
                seen_params,
            )
        ],
        "tags": [
            r["tag"]
            for r in conn.execute(
                "SELECT dt.tag FROM doc_tag dt JOIN doc d ON d.id = dt.doc "
                f"WHERE {seen_clause} "
                "GROUP BY dt.tag ORDER BY count(*) DESC, dt.tag LIMIT 50",
                seen_params,
            )
        ],
    }


@router.get("/zones")
def proposable_zones(
    conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep
) -> dict[str, Any]:
    """能往里提案的 zone，以及每个 zone 下**已有的子目录**。

    目录从索引现算，所以看不到的分区里的目录也不会出现在这份列表里。
    """
    from canon.web.api.proposals import require_writeback_enabled

    # 这个端点只为提案表单服务，写回关了它也没有存在的理由。
    require_writeback_enabled(settings)
    layout = layout_of(conn)
    usable = [z for z in known_zones(conn, viewer=viewer) if not layout.is_protected(z)]
    dirs = zone_directories(conn, viewer=viewer)
    return {
        "zones": usable,
        "zone_dirs": {z: dirs[z] for z in usable},
        "zone_roots": {z: zone_dir(z) for z in usable},
        # 新建时照着预填 frontmatter；库根的文档不受必填约束
        "zone_required": {z: list(layout.required_for(f"{z}/x.md")) if z != ROOT_ZONE else [] for z in usable},
    }
