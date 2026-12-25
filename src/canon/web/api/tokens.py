"""自助 MCP token。

每个人自己签发、自己吊销，不必找管理员。三条口径：

- **明文只在签发那一刻返回一次**，之后库里只有 sha256，谁都换不回来；
- 上限 ``MAX_API_TOKENS`` 个**有效** token，吊销一个就腾出一个位置；
- 只能动自己的。别人的 token 连"存在与否"都问不出来——查不到就是 404，
  不是 403，与 zone 硬墙同一口径；
- 签发与吊销只认**网页会话**，拿 token 来一律 403：token 泄露后，拿到的人不能再给自己签一枚
  （主人吊销了原来那枚也没用），也不能把主人的全吊销。看列表不限。
  **例外是 admin 的可写 token**：它能走 ``/api/admin``，给任何人签发、吊销，也能建账号、改口令。

token 继承的是签发者**当下**的角色，不是签发时的快照；停号会立刻
让它失效（``resolve_api_token`` 在解析这一层就查 ``user.status``）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from canon.core import audit
from canon.core.site import site_url
from canon.identity.auth import (
    MAX_API_TOKENS,
    QUICKSTART_TOKEN_NAME,
    TokenLimit,
    issue_api_token,
    list_api_tokens,
    revoke_api_token,
)
from canon.skills import prompt as skill_prompt
from canon.skills import store as skill_store
from canon.web.deps import ApiViewerDep, ConnDep, PrincipalDep, SettingsDep

router = APIRouter(prefix="/api/tokens", tags=["tokens"])


class TokenRequest(BaseModel):
    name: str = Field(default="", max_length=64)
    #: 允许写入。这个人自己有写权限才收。
    can_write: bool = False


class QuickstartRequest(BaseModel):
    can_write: bool = False


NEED_SESSION = "签发和吊销 token 要网页登录：token 是给工具用的，不能用来管理 token"
NO_WRITE_GRANT = "你没有任何目录的写权限，不能签可写 token"


def _require_session(principal: PrincipalDep) -> None:
    if principal.via != "session":
        raise HTTPException(status_code=403, detail=NEED_SESSION)


#: 改动类端点一律挂上（理由见模块说明）
SESSION_ONLY = [Depends(_require_session)]


def _check_can_write(viewer, wanted: bool) -> None:
    """要可写 token 的人，自己得有写权限。"""
    if wanted and not viewer.can_write_any:
        raise HTTPException(status_code=403, detail=NO_WRITE_GRANT)


def _row(row) -> dict[str, Any]:
    # 只给前 12 位。完整 hash 换不出明文，但它是吊销的句柄，没必要到处散。
    return {
        "hash": row["token_hash"],
        "short": row["token_hash"][:12],
        "name": row["name"],
        "created_at": row["created_at"],
        "last_used": row["last_used"],
        "can_write": bool(row["can_write"]),
    }


def _payload(conn, username: str) -> dict[str, Any]:
    rows = [_row(r) for r in list_api_tokens(conn, username)]
    return {
        "tokens": rows,
        "max": MAX_API_TOKENS,
        "remaining": max(0, MAX_API_TOKENS - len(rows)),
    }


@router.get("")
def my_tokens(conn: ConnDep, viewer: ApiViewerDep) -> dict[str, Any]:
    return _payload(conn, viewer.user_id or "")


@router.post("", status_code=201, dependencies=SESSION_ONLY)
def issue(conn: ConnDep, viewer: ApiViewerDep, body: TokenRequest) -> dict[str, Any]:
    username = viewer.user_id or ""
    _check_can_write(viewer, body.can_write)
    try:
        plain = issue_api_token(conn, username, body.name.strip(), can_write=body.can_write)
    except TokenLimit as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PermissionError as exc:  # pragma: no cover —— 认证过的人必然是 active
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    # 审计里只留备注，绝不留明文，也不留 hash 全文。
    audit.record(
        conn,
        actor=username,
        action="token_issue",
        detail={
            "username": username,
            "name": body.name.strip(),
            "self_service": True,
            "can_write": body.can_write,
        },
    )
    return {"secret": plain, **_payload(conn, username)}


@router.delete("/{token_hash}", status_code=204, dependencies=SESSION_ONLY)
def revoke(conn: ConnDep, viewer: ApiViewerDep, token_hash: str) -> None:
    username = viewer.user_id or ""
    if not revoke_api_token(conn, token_hash, username=username):
        # 不是你的、不存在、或者已经吊销过了——一律 404，不区分。
        raise HTTPException(status_code=404, detail="not found")
    audit.record(
        conn,
        actor=username,
        action="token_revoke",
        detail={"username": username, "token_hash": token_hash[:12], "self_service": True},
    )


# ── 一键接入 ──────────────────────────────────────────────────────
#
# 右下角那个球点一下就要给出一段能直接粘给 agent 的接入提示词，里面得有一枚
# **能用的明文 token**。可是明文取不回来（这是整套设计的地基，不动），所以
# 「用第一个可用的 token」这件事在密码学上就做不到。
#
# 退而求其次，也更干净：认准一个固定名字的槽位反复**轮换**——有就撤掉旧的、
# 发一枚新的，没有就发一枚。额度永远只占一格，重复点一百次也不会把 5 枚撑爆。
# 代价是上一次复制出去的那份配置会失效，界面上必须把这句话说在按钮旁边。


def _companion_skill(conn, viewer, settings, request: Request) -> str | None:
    """「一键接入」的第二部分：从技能区装 ``CANON_COMPANION_SKILL`` 指定的技能（带「第一部分接入」的开头）。
    没指定、技能区关着、没有上架版本、这个人看不见 → None（提示词里就没有装技能的一节）。
    装没装过都给：已经是最新就是「重装」。"""
    if not settings.skills_enabled or not settings.companion_skill:
        return None
    latest = skill_store.latest_listed(conn, settings.companion_skill)
    if latest is None or latest.version is None:
        return None
    site = site_url(settings.public_url, request.headers, request.url.scheme)
    try:
        text, _, _ = skill_prompt.issue_prompt(
            conn, viewer, [(settings.companion_skill, latest.version)], site=site, via="web", with_connect=True
        )
    except skill_store.SkillError:
        return None
    return text


@router.post("/quickstart", status_code=201, dependencies=SESSION_ONLY)
def quickstart(
    request: Request,
    conn: ConnDep,
    viewer: ApiViewerDep,
    settings: SettingsDep,
    body: QuickstartRequest | None = None,
) -> dict[str, Any]:
    """给「一键接入」发一枚 token：有就换新的，没有就发一枚。可勾「允许写入」。"""
    username = viewer.user_id or ""
    wanted = bool(body and body.can_write)
    # 先判能不能签可写的，再去撤旧的——顺序反了就会「撤掉了旧的又发不出新的」。
    _check_can_write(viewer, wanted)
    live = list_api_tokens(conn, username)
    mine = [r for r in live if r["name"] == QUICKSTART_TOKEN_NAME]
    # 先确认真能发得出来再去撤——顺序反了就会出现「撤掉了旧的又发不出新的」，
    # 那是把人从有 token 变成没 token。
    if len(live) - len(mine) >= MAX_API_TOKENS:
        raise HTTPException(
            status_code=409,
            detail=f"你手签的 token 已经占满 {MAX_API_TOKENS} 枚了，去 /tokens 吊销一枚再来",
        )
    for row in mine:
        revoke_api_token(conn, row["token_hash"], username=username)
    try:
        plain = issue_api_token(conn, username, QUICKSTART_TOKEN_NAME, can_write=wanted)
    except TokenLimit as exc:  # pragma: no cover —— 上面已经腾出位置了
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit.record(
        conn,
        actor=username,
        action="token_issue",
        detail={
            "username": username,
            "name": QUICKSTART_TOKEN_NAME,
            "quickstart": True,
            "rotated": bool(mine),
            "can_write": wanted,
        },
    )
    return {
        "secret": plain,
        "rotated": bool(mine),
        "name": QUICKSTART_TOKEN_NAME,
        # 配套技能的安装提示词（含「先接入」的开头）；没有就是 None，提示词里不写装技能那一节
        "skill_install": _companion_skill(conn, viewer, settings, request),
        **_payload(conn, username),
    }
