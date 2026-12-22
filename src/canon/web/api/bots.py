"""机器人（Lark / 飞书）管理接口：列表、增、改、删、重连、使用者、群名单。

**仅 admin，非 admin 一律 404**；改动类接口（增、改、删、重连、开通 / 移除群）另要**网页会话**——token 是给工具用的，哪怕可写也是
403。**不看写回开关**。除 ``AdminWriteDep`` 自己的 401 / 404 / 只读 403 之外，错误的 ``detail`` 都是 ``{"reason": 一句话}``。

改动类的检查顺序：``AdminWriteDep`` → 只认网页会话 → 机器人存不存在（404）→ 请求体 → 业务。请求体不交给 pydantic 的
默认 422：它是列表形状、还会把提交上来的值原样回显（粘错位置的 Secret 就回出去了），而且发生在会话检查之前。这里
只认「顶层是对象」，再用 ``extra="forbid"`` 的模型解析，报错只说哪个字段、什么问题。

**不留半截状态**：建机器人时，字段、角色、主密钥、重名都先过 ``store.validate_new``（不写库、不发请求），过了才去 Lark
验凭据（换 token，再取一次连接地址——后者验平台有没有选错，见 ``_verify``），验过了才写库；改 Secret 同理。所以 Lark 验过了而库里没存上，只可能是「验完那一瞬间被别人抢先建了同名」，
这时 ``create_bot`` 照样 409、什么都没写。

处理函数取的是 **base**（``app.state.settings``，启动时那份）；要看模型配没配时再 ``appconfig.effective``。
任何响应、日志、审计里都没有 Secret 与密文；运行时对账出了错只在日志里留异常的类型名。
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from canon.core import appconfig, audit
from canon.core.config import Settings
from canon.larkbot import cards
from canon.larkbot import state as larkstate
from canon.larkbot import store, wire
from canon.larkbot.api import BotClient
from canon.notify.lark import LarkError
from canon.query.docs import scope_clause
from canon.web.deps import AdminDep, AdminWriteDep, ConnDep, PrincipalDep

router = APIRouter(prefix="/api/admin/bots", tags=["admin"])

log = logging.getLogger("canon.larkbot")

_NOT_SESSION = "改机器人要网页登录：token 是给工具用的，不是给浏览器里的你用的"
_NO_RUNTIME = "Lark 机器人没生效，没有连接可以重连"
_UNREADABLE_SECRET = "密钥解不开，请重新填写 App Secret"
_NO_MASTER_KEY = "缺主密钥 CANON_SECRET_KEY：在部署里配上它，已存的 App Secret 才解得开（不要另生成新的，旧密文会作废）"
#: 使用者名单能选的区间（天）
RANGES = (7, 30, 90)
#: 改动类接口的请求体：不交给 pydantic 默认的 422（见模块说明），顶层是什么形状在 ``_parse`` 里看
Payload = Annotated[Any, Body()]


class BotCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str
    platform: str
    app_id: str
    app_secret: str = Field(repr=False)  # Secret 不进 repr（日志、断言失败的回显、异常里都可能印出模型）
    roles: list[str]
    group_enabled: bool = False
    link_sources: bool = True
    keep_context: bool = False
    idle_minutes: int = store.IDLE_DEFAULT_MINUTES
    help_text: str = Field(default="", repr=False)  # 两段文字不进 repr（同 Secret：日志、断言失败的回显里都可能印出模型）
    extra_prompt: str = Field(default="", repr=False)


class BotUpdate(BaseModel):
    """名称、平台、App ID 没有改的入口（要改就删了重建）：带上它们是 422。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    roles: list[str] | None = None
    enabled: bool | None = None
    group_enabled: bool | None = None
    link_sources: bool | None = None
    keep_context: bool | None = None
    idle_minutes: int | None = None
    help_text: str | None = Field(default=None, repr=False)  # 同 BotCreate：不进 repr
    extra_prompt: str | None = Field(default=None, repr=False)
    app_secret: str | None = Field(default=None, repr=False)


# ── 小工具 ──


def _base(request: Request) -> Settings:
    return request.app.state.settings


def _runtime(request: Request) -> Any:
    """运行时（``app.state.larkbot``）；没起（「机器人问答」开关关着、缺主密钥……）就是 ``None``。系统设置里改了开关，
    它会随之起停（``runtime.apply``）：每次现取，别存下来。"""
    return getattr(request.app.state, "larkbot", None)


def _reconcile(request: Request) -> None:
    """让运行时照库对账。改动已经存进库了，对账出错不该把这次请求变成 500：只在日志里留异常的类型名。"""
    rt = _runtime(request)
    if rt is None:
        return
    try:
        rt.reconcile()
    except Exception as exc:  # noqa: BLE001 —— 数据已存；文本只留类型名，不留 str(exc)
        log.warning("机器人运行时对账失败：%s", type(exc).__name__)


def _reason(status: int, text: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"reason": text})


def _refuse(exc: store.BotError) -> HTTPException:
    return _reason(exc.status, str(exc))


def _session_only(principal: Any) -> None:
    if principal.via != "session":
        raise _reason(403, _NOT_SESSION)


def _found(conn: Any, bot_id: int) -> store.Bot:
    bot = store.get_bot(conn, bot_id)
    if bot is None:
        raise _reason(404, "没有这个机器人")
    return bot


def _parse(model: type[BaseModel], payload: Any) -> Any:
    if not isinstance(payload, dict):
        raise _reason(422, "请求体要是一个 JSON 对象")
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        problems = []
        for err in exc.errors():
            field = ".".join(str(p) for p in err["loc"])[:40]
            kind = err["type"]
            if kind == "extra_forbidden":
                problems.append(f"不能带字段 {field}（名称、平台、App ID 建好后改不了，要改就删了重建）")
            elif kind == "missing":
                problems.append(f"缺字段 {field}")
            else:
                problems.append(f"字段 {field} 的类型或取值不对")
        raise _reason(422, "；".join(problems) or "请求体不对") from None  # 只用 loc / type，不碰 input：提交的值不回显


def _verify(request: Request, platform: str, base_url: str, app_id: str, app_secret: str) -> None:
    """拿这组凭据去 Lark 验一遍。建机器人与改 Secret 共用。

    1. 换一次 token：Lark 明确不认（有 code）→ 422；连不上 / 回的看不懂 → 502。
    2. 再取一次连接地址（运行时连接前做的同一个调用，只回一个地址、不连接）：Lark 国际版的 token 接口会接受飞书应用的凭据，
       只有这一步才验得出「平台选错了」→ 422，原因是 ``wire.reason_for`` 给那个平台的那句话。
       这一步的**别的**失败（连接数超限、被禁止长连接、网络、没给地址）不挡保存：保存的是凭据与平台，
       连不连得上由连接状态去说。
    任何文本里的 Secret 都擦掉。"""
    client = BotClient(base_url, app_id, app_secret, request=getattr(request.app.state, "lark_request", None))
    try:
        client.token()
    except LarkError as exc:
        text = appconfig.scrub(str(exc), [app_secret])  # 错误文本本不该带 Secret；万一 Lark 的 msg 回显了也擦掉
        if exc.code is not None:
            raise _reason(422, f"Lark 不认这组凭据：{text}") from None
        raise _reason(502, f"连不上 Lark，没法验证凭据：{text}") from None
    try:
        client.ws_endpoint()  # 地址的查询串里有连接凭证：返回值不留、不打印
    except Exception as exc:  # noqa: BLE001 —— 这一步只为认出「平台选错了」，别的毛病一概不挡保存
        if wire.is_wrong_platform(exc):
            raise _reason(422, wire.reason_for(exc, platform)[0]) from None
        log.info("存机器人前取连接地址没成（不挡保存）：%s", type(exc).__name__)


# ── 列表 ──


def _status(conn: Any, base: Settings, bot: store.Bot, rt: Any) -> dict[str, Any]:
    """按这个顺序判：停用 → 密钥解不开（运行时没起也照样显示）→ 运行时不在 → 运行时说了算。"""
    if not bot.enabled:
        return {"state": "disabled", "reason": "", "since": None}
    if not store.secret_ok(conn, base, bot.id):
        # 没配主密钥（或格式不对）时每个机器人都解不开：真正的原因要说清（与 ``canon bots status`` 同一口径），
        # 别让管理员以为是 Secret 的毛病、更别去生成一把新主密钥——那样旧密文才真的解不开了
        reason = _UNREADABLE_SECRET if appconfig.secret_store_ready(base) else _NO_MASTER_KEY
        return {"state": "error", "reason": reason, "since": None}
    if rt is None:
        return {"state": "off", "reason": "", "since": None}
    return rt.status(bot.id)


def _visible_docs(conn: Any, bot: store.Bot) -> int:
    """这个机器人（按它的角色，不是任何人）能看到多少篇；数法同 ``admin._role_payload``。"""
    viewer = store.viewer_for(conn, bot)
    scope = None if viewer is None else scope_clause(conn, viewer)
    if scope is None:
        return 0
    clause, params = scope
    return int(conn.execute(f"SELECT count(*) FROM doc d WHERE {clause}", params).fetchone()[0])


def _item(conn: Any, base: Settings, bot: store.Bot, rt: Any) -> dict[str, Any]:
    live = store.live_roles(conn, bot)
    pending = conn.execute("SELECT count(*) FROM bot_chat WHERE bot_id = ? AND status = 'pending'", (bot.id,)).fetchone()[0]
    return {
        "id": bot.id,
        "name": bot.name,
        "platform": bot.platform,
        "app_id": bot.app_id,
        "has_secret": True,  # Secret 只以密文存在库里；接口永远只说「有」
        "roles": list(bot.roles),
        "dead_roles": [r for r in bot.roles if r not in live],
        "enabled": bot.enabled,
        "group_enabled": bot.group_enabled,
        "link_sources": bot.link_sources,
        "keep_context": bot.keep_context,
        "idle_minutes": bot.idle_minutes,
        "help_text": bot.help_text,
        "extra_prompt": bot.extra_prompt,
        "status": _status(conn, base, bot, rt),
        "visible_docs": _visible_docs(conn, bot),
        "pending_chats": int(pending),
    }


@router.get("")
def list_bots(conn: ConnDep, viewer: AdminDep, request: Request) -> dict[str, Any]:
    """总状态 + 每个机器人一项。纯读：不建表、不写库；Secret 只给「有没有」。"""
    base = _base(request)
    current = larkstate.state(appconfig.effective(conn, base))
    rt = _runtime(request)
    return {
        "state": {
            "enabled": current.enabled,
            "runnable": current.runnable,
            "switch_on": current.switch_on,
            "missing": list(current.missing),
            "secret_store": appconfig.secret_store_ready(base),
            "writeback": base.writeback_enabled,
        },
        "help_default": cards.USAGE_BODY,  # 帮助文案留空时机器人用的默认正文，后台拿它当占位与「恢复默认」
        "bots": [_item(conn, base, bot, rt) for bot in store.list_bots(conn)],
    }


# ── 增、改、删、重连 ──


@router.post("", status_code=201)
def create_bot(
    conn: ConnDep, viewer: AdminWriteDep, principal: PrincipalDep, request: Request, payload: Payload = None
) -> dict[str, Any]:
    _session_only(principal)
    body = _parse(BotCreate, payload)
    base = _base(request)
    secret = body.app_secret.strip()
    try:
        # 不写库、不发请求：不合规 422、没主密钥 409、撞名 / 撞 App ID 409，都在去 Lark 之前拒掉
        store.validate_new(
            conn,
            base,
            name=body.name,
            platform=body.platform,
            app_id=body.app_id,
            app_secret=body.app_secret,
            roles=body.roles,
            idle_minutes=body.idle_minutes,
            help_text=body.help_text,
            extra_prompt=body.extra_prompt,
        )
    except store.BotError as exc:
        raise _refuse(exc) from None
    _verify(request, body.platform, appconfig.PLATFORMS[body.platform], body.app_id, secret)
    try:
        bot = store.create_bot(
            conn,
            base,
            name=body.name,
            platform=body.platform,
            app_id=body.app_id,
            app_secret=body.app_secret,
            roles=body.roles,
            group_enabled=body.group_enabled,
            link_sources=body.link_sources,
            keep_context=body.keep_context,
            idle_minutes=body.idle_minutes,
            help_text=body.help_text,
            extra_prompt=body.extra_prompt,
            actor=viewer.user_id or "?",
        )
    except store.BotError as exc:  # 验完凭据那一瞬间被别人抢先建了同名：什么都没写
        raise _refuse(exc) from None
    audit.record(
        conn,
        actor=viewer.user_id or "?",
        action="bot_create",
        detail={"id": bot.id, "name": bot.name, "platform": bot.platform, "app_id": bot.app_id, "roles": list(bot.roles)},
    )
    _reconcile(request)
    return _item(conn, base, bot, _runtime(request))


@router.put("/{bot_id}")
def update_bot(
    bot_id: int,
    conn: ConnDep,
    viewer: AdminWriteDep,
    principal: PrincipalDep,
    request: Request,
    payload: Payload = None,
) -> dict[str, Any]:
    _session_only(principal)
    bot = _found(conn, bot_id)
    body = _parse(BotUpdate, payload)
    base = _base(request)
    try:
        # 能在发请求前拒掉的先拒掉：闲置时长与两段文字不合规、角色不合规、Secret 不合规 / 没主密钥
        store.validate_options(idle_minutes=body.idle_minutes, help_text=body.help_text, extra_prompt=body.extra_prompt)
        if body.roles is not None:
            store.check_roles(conn, body.roles)
        if body.app_secret is not None:
            store.validate_secret(base, body.app_secret)
    except store.BotError as exc:
        raise _refuse(exc) from None
    if body.app_secret is not None:
        _verify(request, bot.platform, bot.base_url, bot.app_id, body.app_secret.strip())
    actor = viewer.user_id or "?"
    try:
        updated, changed = store.update_bot(
            conn,
            base,
            bot_id,
            roles=body.roles,
            enabled=body.enabled,
            group_enabled=body.group_enabled,
            link_sources=body.link_sources,
            keep_context=body.keep_context,
            idle_minutes=body.idle_minutes,
            help_text=body.help_text,
            extra_prompt=body.extra_prompt,
            app_secret=body.app_secret,
            actor=actor,
        )
    except store.BotError as exc:
        raise _refuse(exc) from None
    if changed:
        who = {"id": updated.id, "name": updated.name}
        if "enabled" in changed:
            audit.record(conn, actor=actor, action="bot_status", detail={**who, "enabled": updated.enabled})
        if "app_secret" in changed:
            audit.record(conn, actor=actor, action="bot_secret", detail=who)
        rest = [field for field in changed if field not in ("enabled", "app_secret")]
        if rest:
            detail: dict[str, Any] = {**who, "changed": rest}
            if "roles" in rest:
                detail["roles"] = list(updated.roles)
            if "keep_context" in rest:  # 勾选与数字记新值；两段文字只出现在 changed 里，不记内容
                detail["keep_context"] = updated.keep_context
            if "idle_minutes" in rest:
                detail["idle_minutes"] = updated.idle_minutes
            audit.record(conn, actor=actor, action="bot_update", detail=detail)
        _reconcile(request)
    return _item(conn, base, updated, _runtime(request))


@router.delete("/{bot_id}", status_code=204)
def delete_bot(
    bot_id: int, conn: ConnDep, viewer: AdminWriteDep, principal: PrincipalDep, request: Request
) -> None:
    _session_only(principal)
    _found(conn, bot_id)
    try:
        bot = store.delete_bot(conn, bot_id)
    except store.BotError as exc:
        raise _refuse(exc) from None
    audit.record(
        conn,
        actor=viewer.user_id or "?",
        action="bot_delete",
        detail={"id": bot.id, "name": bot.name, "app_id": bot.app_id},
    )
    _reconcile(request)


@router.post("/{bot_id}/reconnect")
def reconnect_bot(
    bot_id: int, conn: ConnDep, viewer: AdminWriteDep, principal: PrincipalDep, request: Request
) -> dict[str, bool]:
    """让这个机器人的连接断了重连。不改任何数据，所以不记审计。"""
    _session_only(principal)
    bot = _found(conn, bot_id)
    rt = _runtime(request)
    if rt is None:
        raise _reason(409, _NO_RUNTIME)
    rt.reconnect(bot.id)
    return {"ok": True}


# ── 使用者 ──


@router.get("/{bot_id}/users")
def bot_users(bot_id: int, conn: ConnDep, viewer: AdminDep, days: str = "30") -> dict[str, Any]:
    """谁用过这个机器人，与区间内的提问 / 报告次数。区间只许 7 / 30 / 90 天。纯读。"""
    _found(conn, bot_id)
    if days not in {str(n) for n in RANGES}:
        raise _reason(422, "days 只能是 " + "、".join(str(n) for n in RANGES))
    return {"days": int(days), "users": store.users(conn, bot_id, days=int(days))}


# ── 群名单 ──


def _chat_row(conn: Any, bot_id: int, chat_id: str) -> dict[str, Any] | None:
    return next((c for c in store.list_chats(conn, bot_id) if c["chat_id"] == chat_id), None)


@router.get("/{bot_id}/chats")
def bot_chats(bot_id: int, conn: ConnDep, viewer: AdminDep) -> dict[str, Any]:
    """这个机器人的群名单：待开通的在前，各自按最近一次被 @ 倒序。纯读。"""
    _found(conn, bot_id)
    return {"chats": store.list_chats(conn, bot_id)}


@router.put("/{bot_id}/chats/{chat_id}")
def allow_chat(
    bot_id: int, chat_id: str, conn: ConnDep, viewer: AdminWriteDep, principal: PrincipalDep, request: Request
) -> dict[str, Any]:
    """开通一个群：只能开通已经有人 @ 过机器人、记在名单里的群（没这一行 404）。"""
    _session_only(principal)
    bot = _found(conn, bot_id)
    already = store.chat_status(conn, bot_id, chat_id) == "allowed"
    try:
        store.allow_chat(conn, bot_id, chat_id, actor=viewer.user_id or "?")
    except store.BotError as exc:
        raise _refuse(exc) from None
    if not already:  # 本来就是开通的：不重复记审计、不动当初的决定人与时间
        audit.record(
            conn,
            actor=viewer.user_id or "?",
            action="bot_chat_allow",
            detail={"id": bot.id, "name": bot.name, "chat_id": chat_id},
        )
        _reconcile(request)  # 刷新运行时内存里的已开通群
    row = _chat_row(conn, bot_id, chat_id)
    if row is None:  # 刚开通就被别人删了
        raise _reason(404, "没有这个群")
    return row


@router.delete("/{bot_id}/chats/{chat_id}", status_code=204)
def remove_chat(
    bot_id: int, chat_id: str, conn: ConnDep, viewer: AdminWriteDep, principal: PrincipalDep, request: Request
) -> None:
    """取消开通 / 忽略待开通：删这一行。下次有人再 @，会重新记成待开通。"""
    _session_only(principal)
    bot = _found(conn, bot_id)
    if store.chat_status(conn, bot_id, chat_id) is None:
        raise _reason(404, "没有这个群")
    store.remove_chat(conn, bot_id, chat_id)
    audit.record(
        conn,
        actor=viewer.user_id or "?",
        action="bot_chat_remove",
        detail={"id": bot.id, "name": bot.name, "chat_id": chat_id},
    )
    _reconcile(request)
