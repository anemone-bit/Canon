"""请求级依赖：数据库连接、Viewer、索引新鲜度。

路由与查询都从 ``get_viewer`` 拿可见范围，自己绝不构造分区列表。
"""

from __future__ import annotations

import datetime
import sqlite3
from dataclasses import dataclass
from typing import Annotated, Iterator

from urllib.parse import quote

from fastapi import Depends, HTTPException, Request

from canon.core import appconfig
from canon.core.audit import CST
from canon.core.config import Settings
from canon.core.db import connect, ensure_schema, get_meta
from canon.identity import auth as auth_mod
from canon.identity.access import Viewer, viewer_for_principal
from canon.identity.auth import resolve_api_token, resolve_session

BEHIND_MINUTES = 60


@dataclass(frozen=True, slots=True)
class IndexStatus:
    commit_sha: str | None
    indexed_at: str | None
    age_minutes: int | None
    behind: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "commit_sha": self.commit_sha,
            "indexed_at": self.indexed_at,
            "age_minutes": self.age_minutes,
            "behind": self.behind,
        }


def get_settings(request: Request) -> Settings:
    """这一次请求用的配置：启动时那份（环境变量）叠上后台存的，每次现取，保存之后不用重启。

    只收 ``request``、自己开一条短连接——不依赖 ``ConnDep``：流式问答端点特意不走请求级连接。
    ``app.state.settings`` 仍是启动时的底，不被改写。库里出错不吞：``effective`` 只在「还没有这张表」
    时当没存过，别的错误照常抛（吞了就是悄悄用回环境变量）。
    """
    base = request.app.state.settings
    if not isinstance(base, Settings):  # 个别测试塞的是替身：原样用
        return base
    conn = connect(base.db_path)
    try:
        return appconfig.effective(conn, base)
    finally:
        conn.close()


def get_conn(request: Request) -> Iterator[sqlite3.Connection]:
    """每个请求一条连接。SQLite 连接不能跨线程共享，FastAPI 的线程池会换线程。"""
    conn = connect(request.app.state.settings.db_path)
    ensure_schema(conn)
    try:
        yield conn
    finally:
        conn.close()


SESSION_COOKIE = "canon_session"


def _principal(request: Request, conn: sqlite3.Connection):
    """会话 cookie 优先，其次 Bearer token（MCP 与脚本用）。"""
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        found = resolve_session(conn, token)
        if found is not None:
            return found
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return resolve_api_token(conn, header[7:].strip())
    return None


def get_viewer(request: Request) -> Viewer:
    """当前请求的可见范围——所有数据出口的唯一来源。

    优先级：显式注入（测试与单人模式）→ 会话 cookie → Bearer token → 未认证。
    未认证时返回一个**什么都看不到**的 Viewer，而不是抛异常：这样即使某个路由
    忘了挂鉴权依赖，它也只会返回空结果，不会漏数据。
    """
    injected = getattr(request.app.state, "viewer", None)
    if injected is not None:
        return injected
    conn = connect(request.app.state.settings.db_path)
    try:
        ensure_schema(conn)
        found = _principal(request, conn)
        if found is None:
            return ANONYMOUS
        # 会话可写、token 看自己的 can_write——同一个人拿只读 token 进来就是只读。
        viewer = viewer_for_principal(conn, found)
        return ANONYMOUS if viewer is None else viewer
    finally:
        conn.close()


# 未认证：零角色、零目录规则。任何漏挂鉴权的路由拿到它也只会返回空。
ANONYMOUS = Viewer(user_id=None, roles=(), scopes=())


def require_login(request: Request) -> Viewer:
    """HTML 路由用：未登录跳登录页。"""
    viewer = get_viewer(request)
    if viewer.user_id is None and getattr(request.app.state, "viewer", None) is None:
        raise HTTPException(
            status_code=302,
            headers={"Location": f"/login?next={quote(str(request.url.path))}"},
        )
    return viewer


def require_api_login(request: Request) -> Viewer:
    """/api/* 用：未认证回 401，不跳转。"""
    viewer = get_viewer(request)
    if viewer.user_id is None and getattr(request.app.state, "viewer", None) is None:
        raise HTTPException(status_code=401, detail="authentication required")
    return viewer


def require_principal(request: Request, conn: ConnDep) -> auth_mod.Principal:
    """要拿到「怎么认证进来的」 Principal——自助改密等身份敏感端点用。

    与 ``ApiViewerDep`` 的差别：Viewer 是可见范围、不带 via；改密码必须区分
    会话与 token（token 一律 403）。
    注入 Viewer 的单人模式没有 Principal 可言，这类端点本来就该走真实登录。
    """
    found = _principal(request, conn)
    if found is None:
        raise HTTPException(status_code=401, detail="authentication required")
    return found


def require_admin(request: Request) -> Viewer:
    """管理后台。未认证 401（与其它 /api/* 一致），**已登录但非 admin 一律 404**。

    对已登录的非 admin 用 404 而不是 403：403 会告诉对方「这里有个后台」。
    """
    viewer = require_api_login(request)
    if not viewer.is_admin:
        raise HTTPException(status_code=404, detail="not found")
    return viewer


#: 只读 token 碰管理后台改动类端点时的 403 文案
ADMIN_READ_ONLY = "正在用只读 token：管理后台只能查看，改动要用网页登录或可写 token"


def require_admin_write(request: Request) -> Viewer:
    """管理后台的**改动类**端点（建号、改角色、启停、改密码、签发 / 吊销 token、改可见与可写范围）。

    先过 ``require_admin``（未认证 401、非 admin 404），再要求**这一次请求本身可写**：只读 token
    一律 403，网页会话与可写 token 照常。「只读」token 能建 admin、改可见范围，token
    分级就白分了。挂成依赖而不是每个端点自己判——新加的
    改动类端点用 ``AdminWriteDep``，``tests/test_web_admin.py`` 的兜底测试会查它挂没挂。
    """
    viewer = require_admin(request)
    if not viewer.write_allowed:
        raise HTTPException(status_code=403, detail=ADMIN_READ_ONLY)
    return viewer


def index_status(conn: sqlite3.Connection, now: datetime.datetime | None = None) -> IndexStatus:
    """索引落后多久。页面上要明说，而不是默默端旧数据。"""
    indexed_at = get_meta(conn, "indexed_at")
    commit_sha = get_meta(conn, "commit_sha")
    age: int | None = None
    if indexed_at:
        try:
            when = datetime.datetime.fromisoformat(indexed_at)
        except ValueError:
            when = None
        if when is not None:
            now = now or datetime.datetime.now(when.tzinfo or CST)
            age = max(0, int((now - when).total_seconds() // 60))
    return IndexStatus(
        commit_sha=commit_sha,
        indexed_at=indexed_at,
        age_minutes=age,
        behind=age is None or age > BEHIND_MINUTES,
    )


def get_index_status(conn: Annotated[sqlite3.Connection, Depends(get_conn)]) -> IndexStatus:
    return index_status(conn)


ConnDep = Annotated[sqlite3.Connection, Depends(get_conn)]
ViewerDep = Annotated[Viewer, Depends(require_login)]
ApiViewerDep = Annotated[Viewer, Depends(require_api_login)]
AdminDep = Annotated[Viewer, Depends(require_admin)]
#: 管理后台改动类端点一律用它（只读 token → 403）
AdminWriteDep = Annotated[Viewer, Depends(require_admin_write)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
StatusDep = Annotated[IndexStatus, Depends(get_index_status)]
#: 要区分「会话还是 token」的身份敏感端点用（如自助改密）
PrincipalDep = Annotated[auth_mod.Principal, Depends(require_principal)]
