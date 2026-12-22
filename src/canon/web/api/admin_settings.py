"""系统设置的四个接口：看、存、恢复、测试（第六组「Lark 登录」）。

**仅 admin，非 admin 一律 404**；三个改动类接口另要**网页会话**——token 是给工具用的，哪怕可写也是 403。
**不看写回开关**：写回关着，管理员照样能改设置、测连接。

处理函数取的是 **base**（``app.state.settings``，启动时那份环境变量配置），不是 ``SettingsDep``（那是叠加之后的）：
「库里的行盖在 base 上」这件事由 ``appconfig`` 自己做，在已经叠过的配置上再叠一次，会把「沿用部署配置」判错。

任何响应、日志、审计里都没有密钥原文：502 的原因走 ``appconfig.scrub``，审计不带原因。

存 / 恢复「机器人问答」（``bots``）这一组之后调 ``app.state.larkbot_apply``（``serve`` 挂上的，让运行时按新设置起停；
没挂就什么都不做）。接口上同样的值再存一次（noop）也调；设置页上来源是「后台设置」且没改动的卡片，保存按钮是禁用的，
没法原样再存——在设置页上要重试，把开关关掉保存、再打开保存。钩子另开连接读设置，所以调它之前这一行
必须已经提交：请求的连接是自动提交模式、外面没有事务，``save`` / ``reset`` 自己开的事务在返回前就提交了。钩子出错只记
一行日志（异常的类型名），不把这次请求变成失败——设置已经存下了。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from canon.agent.llm.probe import probe
from canon.core import appconfig, audit
from canon.core.config import Settings
from canon.identity import larkbind, lark_login
from canon.identity.access import ADMIN_ROLE, role_names
from canon.notify import deliver
from canon.notify.lark import AppClient, LarkError
from canon.web.deps import AdminDep, AdminWriteDep, ConnDep, PrincipalDep

router = APIRouter(prefix="/api/admin/settings", tags=["admin"])

log = logging.getLogger("canon.larkbot")

_NOT_SESSION = "改系统设置要网页登录：token 是给工具用的，不是给浏览器里的你用的"


def _parts(payload: Any) -> tuple[Any, Any]:
    """从请求体里取 ``(values, secrets)``。

    ``values``：PUT 必给全；测试接口不给 = 试当前生效的。``secrets``：不带 / ``null`` = 沿用；``""`` = 清掉；非空 = 换。
    **形状不交给 pydantic**：它的 422 是列表形状、还会把提交上来的值原样回显（粘错位置的密钥就回出去了），
    而且发生在会话与组名的检查之前。这里只认「顶层是对象」，``values`` / ``secrets`` 的形状与取值交给 ``plan_save``，
    它报的 ``{"reason"}`` 不含提交上来的任何值。
    """
    if payload is None:
        return None, None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail={"reason": "请求体要是一个 JSON 对象"})
    return payload.get("values"), payload.get("secrets")


def _base(request: Request) -> Settings:
    return request.app.state.settings


def _session_only(principal: Any, group: str) -> None:
    """改动类接口的第二道门：只认网页会话；然后才轮到组名（不认识的组 404）。"""
    if principal.via != "session":
        raise HTTPException(status_code=403, detail={"reason": _NOT_SESSION})
    if group not in appconfig.GROUPS:
        raise HTTPException(status_code=404, detail={"reason": "没有这一组设置"})


def _apply_bots(request: Request, group: str) -> None:
    """存 / 恢复了 ``bots`` 这一组：让机器人运行时按新设置起停（``app.state.larkbot_apply``；没挂、不是可调用的就什么都不做）。
    设置已经存下了，钩子出什么错都不把请求变成失败：只在日志里留异常的类型名。"""
    if group != "bots":
        return
    hook = getattr(request.app.state, "larkbot_apply", None)
    if not callable(hook):
        return
    try:
        hook()
    except Exception as exc:  # noqa: BLE001 —— 设置已存；文本只留类型名，不留 str(exc)
        log.warning("机器人运行时没能按新设置起停：%s", type(exc).__name__)


def _planned(conn: Any, base: Settings, group: str, values: Any, secrets: Any) -> appconfig.Change:
    """校验并算出「如果保存会是什么样」；校验不过 / 冲突换成对应的状态码。"""
    try:
        return appconfig.plan_save(conn, base, group, values, secrets)
    except appconfig.UnknownGroup:
        raise HTTPException(status_code=404, detail={"reason": "没有这一组设置"}) from None
    except appconfig.SettingsError as exc:
        raise HTTPException(status_code=exc.status, detail={"reason": str(exc)}) from None


@router.get("")
def list_settings(conn: ConnDep, viewer: AdminDep, request: Request) -> dict[str, Any]:
    """六组当前生效的样子。纯读：不建表、不写库；密钥只给「有没有」。

    另带「Lark 登录」卡片要的几样：``roles``（自助开通时可选的角色，不含 admin）与 ``lark_login``
    （回调地址、生效与否、缺什么、没有密码的账号数）。
    """
    base = _base(request)
    login = lark_login.login_state(conn, base)
    return {
        "secret_store": appconfig.secret_store_ready(base),
        "groups": [v.as_dict() for v in appconfig.views(conn, base)],
        "roles": [r for r in role_names(conn) if r != ADMIN_ROLE],
        "lark_login": {
            "callback_url": lark_login.callback_url(base),
            "effective": login.effective,
            "missing": list(login.missing),
            "passwordless": larkbind.passwordless_count(conn),
        },
    }


@router.put("/{group}")
def save_group(
    group: str,
    conn: ConnDep,
    viewer: AdminWriteDep,
    principal: PrincipalDep,
    request: Request,
    payload: Any = Body(default=None),
) -> dict[str, Any]:
    _session_only(principal, group)
    values, secrets = _parts(payload)
    base = _base(request)
    change = _planned(conn, base, group, values, secrets)
    saved = appconfig.save(conn, base, change, actor=viewer.user_id or "?")
    _apply_bots(request, group)  # 什么都没变（noop）也调
    return saved.as_dict()


@router.delete("/{group}")
def reset_group(
    group: str, conn: ConnDep, viewer: AdminWriteDep, principal: PrincipalDep, request: Request
) -> dict[str, Any]:
    """删掉这一组存的，回到部署配置。本来就没存也是 200（幂等）。"""
    _session_only(principal, group)
    base = _base(request)
    appconfig.reset(conn, base, group, actor=viewer.user_id or "?")
    _apply_bots(request, group)
    return appconfig.view(conn, base, group).as_dict()


def _lark_kind(exc: LarkError) -> str:
    """Lark 回了话（带 code）= 不认；文本里有 timeout = 超时；其余当连不上。"""
    if exc.code is not None:
        return "rejected"
    return "timeout" if "timeout" in str(exc).lower() else "unreachable"


def _check_login_app(
    conn: Any, request: Request, actor: str, values: dict[str, Any], secrets: dict[str, str], used: list[str]
) -> dict[str, Any]:
    """「Lark 登录」的测试：拿 App ID / App Secret 换一次 tenant_access_token，换得到就是这两项对。"""
    app_id, secret = values["app_id"], secrets["app_secret"]
    if not app_id or not secret:
        raise HTTPException(status_code=409, detail={"reason": "App ID 与 App Secret 都要有才能检查"})
    client = AppClient(
        appconfig.PLATFORMS[values["platform"]], app_id, secret, transport=getattr(request.app.state, "lark_transport", None)
    )
    try:
        client.token()
    except LarkError as exc:
        failure = {"kind": _lark_kind(exc), "status": None}
        _audit_test(conn, actor, "lark_login", failure)
        raise HTTPException(
            status_code=502, detail={**failure, "reason": appconfig.scrub(str(exc), used)}
        ) from None
    _audit_test(conn, actor, "lark_login", None)
    return {"ok": True}


def _audit_test(conn: Any, actor: str, group: str, failure: dict[str, Any] | None) -> None:
    """真发了请求的测试记一笔。**不带原因**：原因里可能夹着上游回的东西。"""
    detail: dict[str, Any] = {"group": group, "ok": failure is None}
    if failure is not None:
        detail.update(kind=failure["kind"], status=failure["status"])
    audit.record(conn, actor=actor, action="settings_test", detail=detail)


@router.post("/{group}/test")
def test_group(
    group: str,
    conn: ConnDep,
    viewer: AdminWriteDep,
    principal: PrincipalDep,
    request: Request,
    payload: Any = Body(default=None),
) -> dict[str, Any]:
    """试一次这一组的配置，**不保存**。表单里给了值就试表单里的，什么都没给就试当前生效的。

    通了 200；没得测（没配主密钥、缺模型名、通知机器人没配、Lark 登录缺 App ID 或 App Secret）409；上游不认或连不上 502。
    「Lark 登录」只验 App ID 与 App Secret（换一次 tenant_access_token）：重定向地址有没有登记，服务端测不出来。
    """
    _session_only(principal, group)
    if group not in ("llm", "lark_group", "lark_login"):
        raise HTTPException(status_code=404, detail={"reason": "这一组没有可测试的"})
    values, secrets = _parts(payload)
    base = _base(request)
    if not appconfig.secret_store_ready(base):
        raise HTTPException(status_code=409, detail={"reason": appconfig._NEED_KEY})
    if values is None and (secrets is None or secrets == {}):
        cand = appconfig.effective(conn, base)
        tried = appconfig.resolve(conn, base)[group]
        tried_values, tried_secrets = tried.values, tried.secrets
    else:
        change = _planned(conn, base, group, values, secrets)
        cand = appconfig.candidate(conn, base, change)
        tried_values, tried_secrets = change.values, change.secrets
    used = list(tried_secrets.values())
    actor = viewer.user_id or "?"

    if group == "lark_login":
        return _check_login_app(conn, request, actor, tried_values, tried_secrets, used)

    if group == "llm":
        if cand.llm is None:
            raise HTTPException(status_code=409, detail={"reason": "API key 与模型名都要有才能测试"})
        result = probe(cand.llm, provider=getattr(request.app.state, "llm_provider", None))
        if result.ok:
            _audit_test(conn, actor, group, None)
            return {"ok": True, "model": result.model, "ms": result.ms}
        failure = {"kind": result.kind, "status": result.status}
        _audit_test(conn, actor, group, failure)
        raise HTTPException(
            status_code=502, detail={**failure, "reason": appconfig.scrub(result.reason, used)}
        )

    transport = getattr(request.app.state, "lark_transport", None)
    try:
        deliver.send_test(cand, transport=transport, actor=actor)
    except ValueError as exc:  # 通知机器人没配：什么都没发，不记审计
        raise HTTPException(status_code=409, detail={"reason": str(exc)}) from None
    except LarkError as exc:
        failure = {"kind": _lark_kind(exc), "status": None}
        _audit_test(conn, actor, group, failure)
        raise HTTPException(
            status_code=502, detail={**failure, "reason": appconfig.scrub(str(exc), used)}
        ) from None
    _audit_test(conn, actor, group, None)
    return {"ok": True}
