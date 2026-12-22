"""Lark / 飞书 OAuth 客户端：授权地址、PKCE、换 token、取用户信息。

只管「跟 Lark 说话」，不碰库、不碰会话；``lark_login`` 的回调流程在它上面。

- **PKCE（S256）**：``pkce_pair`` 给一对 ``(verifier, challenge)``，verifier 留在服务端的内存表里，challenge 带去授权页。
- **换 token** 打 ``{开放接口域名}/open-apis/authen/v2/oauth/token``：它的回复**不一定有 ``code``**，
  所以这里自己解析，不走 ``notify.lark`` 里「必须有 code」的那套。
- **取用户信息**打 ``authen/v1/user_info``，``name`` / ``open_id`` / ``union_id`` / ``tenant_key`` 不用额外权限，
  ``email`` 要 ``contact:user.email:readonly``。拿到用户信息后 token 当场丢弃，不存、不续期。

**错误里不许带密钥**：``LarkError`` 的文本只由「Lark 的 code + msg」或「异常的类型名」组成——
App Secret、授权 code、verifier、user_access_token 都不进异常文本——Lark 回的 ``msg`` / ``error_description`` 万一把它们
回显出来，也先换成 ``***`` 再放进去。请求函数可注入，测试不碰网络。
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from canon.core.appconfig import PLATFORMS
from canon.notify import lark
from canon.notify.lark import LarkError, Request, encode

#: 读邮箱要的权限；管理员没打开这一项时授权页不带 scope
EMAIL_SCOPE = "contact:user.email:readonly"
#: 换 token 时 Lark 报「企业没装这个应用」（20009）/「没有应用使用权限」（用户不在可用范围，20010）
NO_ACCESS_CODES = frozenset({20009, 20010})
#: Lark 请求单次超时（秒）
TIMEOUT = 5.0


@dataclass(frozen=True, slots=True)
class LarkUser:
    """Lark 回的人。取不到的字符串字段是 ``""``。"""

    union_id: str
    open_id: str
    tenant_key: str
    name: str
    en_name: str
    email: str


def pkce_pair() -> tuple[str, str]:
    """``(verifier, challenge)``：verifier 是 64 个 URL 安全字符，challenge = 不带 ``=`` 的 base64url(sha256(verifier))。"""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return verifier, base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def authorize_url(
    platform: str, app_id: str, redirect_uri: str, state: str, challenge: str, *, read_email: bool
) -> str:
    """授权页地址（人在这里点「授权」）。``read_email`` 时多要邮箱权限。"""
    # 懒导入：lark_login 在模块顶部要用本模块的 LarkUser，这里顶部再导它会成环
    from canon.identity.lark_login import ACCOUNTS

    query = {
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if read_email:
        query["scope"] = EMAIL_SCOPE
    return f"{ACCOUNTS[platform]}/open-apis/authen/v1/authorize?{urlencode(query)}"


def _scrub(text: str, *secrets: str) -> str:
    """把 ``text`` 里出现的每个密值换成 ``***``（空串不算：``"".replace`` 会在每个字符之间插一串）。

    先换长的：一个密值是另一个的子串时，不会把长的拆成残片留下。
    """
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        text = text.replace(secret, "***")
    return text


def _msg(data: dict[str, Any], *secrets: str) -> str:
    """Lark 回的说明：``error_description`` / ``msg`` / ``error`` 里第一个有内容的，抹掉 ``secrets`` 再截 ``lark.MSG_MAX`` 字。

    **先抹再截**：先截的话，密值正好跨在截断处时会留下它的前半截。
    """
    for key in ("error_description", "msg", "error"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return _scrub(value, *secrets)[: lark.MSG_MAX]
    return ""


def exchange_code(
    platform: str,
    app_id: str,
    app_secret: str,
    code: str,
    verifier: str,
    redirect_uri: str,
    *,
    request: Request | None = None,
    timeout: float = TIMEOUT,
) -> str:
    """用授权 code 换 user_access_token。失败抛 ``LarkError``（文本里没有 secret / code / verifier）。

    回复不一定带 ``code``：有整数 ``code`` 且非 0 → 按 Lark 的错误报；HTTP 非 2xx → 报状态码；
    最后 ``access_token`` 得是非空字符串。
    """
    body = {
        "grant_type": "authorization_code",
        "client_id": app_id,
        "client_secret": app_secret,
        "code": code,
        "redirect_uri": redirect_uri,
        "code_verifier": verifier,
    }
    send = request or lark.urllib_request
    try:
        status, raw = send(
            "POST",
            f"{PLATFORMS[platform]}/open-apis/authen/v2/oauth/token",
            dict(lark._JSON_HEADERS),
            encode(body),
            timeout,
        )
    except Exception as exc:  # noqa: BLE001 —— 任何网络层的错都收成 LarkError；文本只留类型名，不留 str(exc)
        raise LarkError(f"连不上 Lark：{type(exc).__name__}") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, AttributeError):
        data = None
    if not isinstance(data, dict):
        raise LarkError(f"Lark 返回了看不懂的内容（HTTP {status}）")
    lark_code = data.get("code")
    if isinstance(lark_code, int) and not isinstance(lark_code, bool) and lark_code != 0:
        raise LarkError(f"Lark 返回 {lark_code}：{_msg(data, app_secret, code, verifier)}", lark_code)
    if not 200 <= status < 300:
        msg = _msg(data, app_secret, code, verifier)
        raise LarkError(f"Lark 返回 HTTP {status}" + (f"：{msg}" if msg else ""))
    token = data.get("access_token")
    if not isinstance(token, str) or not token:
        raise LarkError("Lark 没有给出 token")
    return token


def _text(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    return value if isinstance(value, str) else ""


def fetch_user(
    platform: str, access_token: str, *, request: Request | None = None, timeout: float = TIMEOUT
) -> LarkUser:
    """用 user_access_token 取这个人的信息。没有 ``union_id`` 就当取不到（``LarkError``）。

    Lark 回的 ``msg`` 里若带着这枚 token，抛出的 ``LarkError`` 文本里它已换成 ``***``（``.code`` 不变）。
    """
    clean: LarkError | None = None
    try:
        reply = lark.call(
            request,
            "GET",
            f"{PLATFORMS[platform]}/open-apis/authen/v1/user_info",
            {"Authorization": f"Bearer {access_token}"},
            None,
            timeout,
        )
    except LarkError as exc:
        text = _scrub(str(exc), access_token)
        if text == str(exc):
            raise
        clean = LarkError(text, exc.code)  # 在 except 外面抛：带着原文的原异常不进 __context__
    if clean is not None:
        raise clean
    data = reply.get("data")
    if not isinstance(data, dict) or not _text(data, "union_id"):
        raise LarkError("Lark 没有给出用户标识")
    return LarkUser(
        union_id=data["union_id"],
        open_id=_text(data, "open_id"),
        tenant_key=_text(data, "tenant_key"),
        name=_text(data, "name"),
        en_name=_text(data, "en_name"),
        email=_text(data, "email"),
    )
