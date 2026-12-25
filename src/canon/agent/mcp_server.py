"""MCP endpoint。

streamable HTTP，认证用管理员后台签发的 **per-user token**。token 绑用户身份，
继承其角色，所以**同一个 endpoint 对不同用户返回不同的世界**——天然
多租户，工具本身不写一行权限代码。

实现要点：ASGI 中间件在进入 MCP 协议层之前把 Bearer token 解析成 Viewer，
放进 ContextVar；工具函数从 ContextVar 取。解不出 token 直接 401，请求根本
到不了工具。
"""

from __future__ import annotations

import contextvars
import json
import re
import sqlite3
import time
from typing import Any

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from canon.core import appconfig, audit, usage

from canon.agent import tools, toolspec
from canon.core.config import Settings
from canon.core.db import connect, ensure_schema
from canon.core.site import site_url
from canon.identity.access import Viewer, viewer_for_principal
from canon.identity.auth import resolve_api_token
from canon.writeback import refusals

_request_ctx: contextvars.ContextVar[
    tuple[Settings, Viewer, toolspec.ToolContext] | None
] = contextvars.ContextVar("canon_mcp_ctx", default=None)

INSTRUCTIONS = """Canon 知识库工具面。

先看自己：
0. 会话开头先 whoami()：这枚 token 能不能写（token.can_write）、能写哪些目录（write.rules）、
   写回开没开 / 就绪没有（writeback）、有几条待审 / 待修复（counts）。rule_docs 是库规则文档，
   第一次写库之前按它们读一遍相关的规矩；site 拼文档链接用。装了这个库的配套技能，就按技能里的流程走。

检索：
1. 先 get_index() 看全貌，或 get_service_facts(service) 拿服务事实档案；
   手上是某个代码仓库，就 docs_for_repo(仓库名或 git 地址) 一次拿到写它的那批文档；
2. 要接口契约用 find_api，要库表用 find_table——别用全文搜找这两类；
3. search_kb 只回摘要与路径，每条带 bytes（整篇多大）。正文用 get_doc 取：
   - 小文档直接 get_doc(basename) 拿整篇；
   - 大文档 get_doc(basename) 只回 outline 不回正文（body_omitted=true），
     照 outline 里的 heading 发 get_doc(basename, section=…)，
     每条的 bytes 就是那一节多大；
   - **section 取到的是整章**：父级标题连它下面的子小节一起回来，
     不用再逐个子标题分开取；
   - 已经知道要往一篇里钻，就 search_kb(..., outline=True) 连目录一起拿，
     一次往返到正文；
4. 每个返回都带 provenance。引用前看它：
   - verified=false 表示未经人工源码核实，引用时必须说明这是未核实材料，
     不得与知识库事实并列陈述；
   - stale=true 表示超过 90 天没有核对过，引用前先核实；
   - 「待确认」小节里的内容是未核实断言，不可当事实引用。
5. 检索不到就说检索不到，不要编；
6. 你看到的东西由**调用这枚 token 的人的角色**决定。搜不到不等于不存在，
   也可能是不在他的可见范围内——别替他猜，也别声称库里没有。

写入：
7. 有写权限（token.can_write 且目标目录可写）就用 write_kb 直接改：先 get_doc(basename, raw=True)
   拿原文与 version，带上 base_version，用 replacements 只改需要改的地方（长文档别整篇重写）。
   一次 write_kb 是一个变更集、一个 commit，全部通过才落库；版本对不上就整组拒绝——
   重新读取、在新版本上重做，不要硬覆盖；
8. 没有写权限，就用 submit_contribution 说清哪里不对，由审核人处理；
9. 删除和移动只能用 propose_edit（kind=delete / move），由另一位写权限者或 admin 审；
10. message 第一行写清改了什么、后面写为什么；sources 写依据（源码位置 / commit / 库内实测），
    推测不入库。

技能：
11. whoami 的 skills.updates 大于 0：告诉用户有几个技能可以更新，问要不要更新（一个会话只问一次）。用户同意后，先找出本机
    从技能区装的技能（各 skills 目录下带 .canon-skill.json 的子目录），调 list_skills(installed=[{name, version}…]) 核对，
    再对要更新的逐个 skill_package(name) 拿下载地址与步骤，照步骤做。用户说这次不更新：调 list_skills(installed=…, skip=[…])
    记下跳过的版本。不要替用户决定。
"""


def current() -> tuple[sqlite3.Connection, Viewer, Settings, toolspec.ToolContext]:
    ctx = _request_ctx.get()
    if ctx is None:
        raise PermissionError("未认证")
    settings, viewer, tool_ctx = ctx
    conn = connect(settings.db_path)
    ensure_schema(conn)
    return conn, viewer, settings, tool_ctx


#: 审计与使用日志共用同一份参数脱敏（挪到了 core.usage，网页上的工具调用也要用，那边不能为它去 import MCP）
_audit_args = usage.digest_args


def _run(name: str, /, **kwargs: Any) -> str:
    """跑一个工具并把结果序列化。每次调用写一条审计，并打一行使用日志（成功、被拒、出错都打）。

    工具名是仅位置参数：skill_package 自己就有一个叫 ``name`` 的参数，不然会撞车。
    """
    conn, viewer, settings, tool_ctx = current()
    started = time.monotonic()
    shown = _audit_args(kwargs)  # 在补 agent_name 之前取：那是服务端加的，不是调用方给的参数

    def used(status: str, reason: Any = None, doc: str | None = None) -> None:
        usage.record(
            user=viewer.user_id,
            ip=tool_ctx.ip,
            channel="mcp",
            what=name,
            status=status,
            seconds=time.monotonic() - started,
            detail={**shown, "原因": reason},
            doc=doc,
        )

    if name == "propose_edit":
        # 提案要记来源是哪个 agent：签名载体里不带这个参数——它是消费者的事，不是工具的事。
        # 标签 = User-Agent 产品名/版本 + token 备注。
        kwargs["agent_name"] = tool_ctx.agent
    try:
        try:
            result = tools.call(conn, viewer, name, settings, tool_ctx, **kwargs)
        except (ValueError, PermissionError) as exc:
            # 参数不对、越权、写回关着——都是 agent 能自己改好的事。
            # 让它变成一条可读的结果，而不是一个协议层异常：异常那条路
            # 客户端通常只显示「tool failed」，agent 拿不到该改什么。
            used(usage.REFUSED, str(exc))
            # code：异常自己挂了 kind（比如写回关着的 writeback_off）就用它；没挂的，
            # 越权给 forbidden，其余（参数不对）给 invalid。reason 文案照旧
            code = refusals.code_of(exc, "forbidden" if isinstance(exc, PermissionError) else "invalid")
            return json.dumps(refusals.refuse(code, str(exc)), ensure_ascii=False)
        except Exception as exc:
            used(usage.FAILED, f"{type(exc).__name__}: {exc}")
            raise
        audit.record_done(  # 工具已经跑完了：write_kb 落了库再报失败，agent 会重写一遍
            conn,
            actor=viewer.user_id or "?",
            action="mcp_tool",
            detail={"tool": name, "args": _audit_args(kwargs)},
        )
    finally:
        conn.close()
    if isinstance(result, dict) and result.get("ok") is False:
        used(usage.REFUSED, result.get("reason") or result.get("code"))
    else:
        # 成功的 get_doc 顺带记「这篇被读了」（热门文档）；别的工具不带 doc
        used(usage.OK, "不存在或看不见" if result is None else None, doc=usage.doc_read(name, result, kwargs))
    if result is None:
        return json.dumps({"found": False, "detail": "不存在，或不在你的可见范围内"}, ensure_ascii=False)
    return json.dumps(result, ensure_ascii=False, default=str)


def build_server() -> MCPServer:
    """工具签名全部来自 ``toolspec``——本模块不再自己写一遍。

    注册的是 ``toolspec.names("mcp")``，即 mcp 面上开放的那些；不是不过滤地
    把全部工具都注册上去。当前 mcp 面恰好是 ``toolspec`` 里定义的全部工具都开，但那是
    ``SURFACES`` 那张表决定的事实，不是本函数的行为——哪天 mcp 面收窄或加了 mcp-only
    的新工具，这里不用改一行。
    """
    server = MCPServer(name="canon", instructions=INSTRUCTIONS)
    wrappers = toolspec.build_wrappers(_run)
    for name in toolspec.names("mcp"):
        # 结果就是一段 JSON 文本。不关掉的话 SDK 会按 ``-> str`` 再把它整段放一份进 structuredContent
        server.add_tool(wrappers[name], name=name, structured_output=False)
    return server


#: User-Agent 与 token 备注都是不可信输入（前者是客户端自报的请求头）；标签会流进
#: commit 的 ``Agent:`` trailer 与审计行，所以这里先折叠成单行、去控制字符、截断——
#: trailer 那边 ``attribution.clean`` 还会再做一次尖括号消毒，这里保证的是不出现
#: 换行/控制字符，也不被一个几 KB 的恶意头把这两处撑爆。
#:
#: 除 C0 控制符（0x00-0x1f）、DEL（0x7f）、空白外，还收 C1 控制符（0x80-0x9f）；以及
#: 几类看不见但能**改变文本显示顺序/隐藏内容**的格式字符——ZWSP/LRM/RLM 一类
#: （U+200B-U+200F）、显式双向嵌入/覆盖含 RLO（U+202A-U+202E）、双向隔离符
#: （U+2066-U+2069）、BOM/ZWNBSP（U+FEFF）。不挡的话一个 RLO 就能让终端 / 审计页面
#: 把标签的显示顺序倒过来，肉眼看到的和实际字节完全对不上。
#:
#: 这几个码位在本文件里只以十六进制数字出现（``_unsafe_range`` 在运行时用 ``chr()``
#: 拼出真正的字符）——不直接把那几个字符本身贴进源码：它们正是「肉眼看不出、
#: 还能让显示顺序偏移」的东西，贴进源码只会把同一个坑挖进这个文件自己，diff /
#: 代码审查也看不出这几行实际改了什么。
def _unsafe_range(lo: int, hi: int) -> str:
    return f"{chr(lo)}-{chr(hi)}"


_UNSAFE_RE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\s"
    + _unsafe_range(0x200B, 0x200F)
    + _unsafe_range(0x202A, 0x202E)
    + _unsafe_range(0x2066, 0x2069)
    + chr(0xFEFF)
    + "]+"
)
_MAX_LABEL_PART = 120


def _clean_label_part(text: str | None) -> str:
    return _UNSAFE_RE.sub(" ", text or "").strip()[:_MAX_LABEL_PART]


def agent_label(user_agent: str | None, token_name: str | None) -> str:
    """署名行 ``Agent`` 的值：``<User-Agent 产品名/版本> (token: <备注>)``。

    产品名取 User-Agent 第一个空白之前那段（``claude-code/2.0.31 (darwin)`` → ``claude-code/2.0.31``）；
    取不到写 ``mcp``。token 没备注写「未命名」。
    """
    text = _clean_label_part(user_agent)
    product = text.split(" ")[0] if text else "mcp"
    name = _clean_label_part(token_name) or "未命名"
    return f"{product} (token: {name})"


def _authenticate(settings: Settings, plain: str) -> tuple[Viewer | None, Settings]:
    """token → (谁, 这一次请求用的配置)；认不出是 ``(None, 底配置)``。同步的，在工作线程里跑。"""
    conn = connect(settings.db_path)
    try:
        ensure_schema(conn)
        principal = resolve_api_token(conn, plain)
        if principal is None:
            return None, settings
        # token 的写开关与备注一起进 Viewer；配置每次现取：后台保存之后这一条请求起就是新值
        # （认出身份之后才取，认不出的不多开一次库）
        return viewer_for_principal(conn, principal), appconfig.effective(conn, settings)
    finally:
        conn.close()


class _AuthMiddleware:
    """在进入 MCP 协议层之前把 Bearer token 解析成 Viewer。"""

    def __init__(self, app, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    lifespan = None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # mount 到 /mcp 后，请求 /mcp 的剩余路径是 ""，内层路由匹配不上会被弹去
        # /mcp/。把它补成 "/"，让 /mcp 与 /mcp/ 都能一次命中，不走重定向。
        if not scope.get("path"):
            scope = {**scope, "path": "/"}
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        auth = headers.get("authorization", "")
        viewer = None
        live = self.settings
        if auth.lower().startswith("bearer "):
            # 要查库、偶尔还要写一笔 last_used：在事件循环里做的话，写锁被占多久，全站就一起停多久
            viewer, live = await anyio.to_thread.run_sync(_authenticate, self.settings, auth[7:].strip())
        ip = (scope.get("client") or ("",))[0] or ""
        if viewer is None:
            if auth:
                # 带了 token 却认不出（失效、吊销、拼错）才记；什么都没带的多半是探测，记了只是噪音
                usage.record(user=None, ip=ip, channel="mcp", what=None, status=usage.UNAUTHENTICATED)
            await _unauthorized(send)
            return
        tool_ctx = toolspec.ToolContext(
            surface=toolspec.MCP,
            site=site_url(self.settings.public_url, headers, scope.get("scheme") or "http"),
            agent=agent_label(headers.get("user-agent"), viewer.token_name),
            ip=ip,
        )
        token = _request_ctx.set((live, viewer, tool_ctx))
        try:
            await self.app(scope, receive, send)
        finally:
            _request_ctx.reset(token)


async def _unauthorized(send) -> None:
    body = json.dumps({"detail": "authentication required"}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"www-authenticate", b'Bearer realm="canon"'),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def mcp_asgi_app(settings: Settings):
    """可直接 mount 到 FastAPI 的 ASGI 应用。

    ``stateless_http=True``：每个请求独立、不需要 mcp-session-id。这正合工具
    endpoint 的形态——身份完全由 Bearer token 决定，没有需要跨请求保留的状态。
    """
    hosts = list(settings.allowed_hosts)
    security = TransportSecuritySettings(
        # `*` 表示由反代负责校验 Host，这里不再拦。
        enable_dns_rebinding_protection="*" not in hosts,
        allowed_hosts=hosts + [f"{h}:*" for h in hosts],
        allowed_origins=["*"],
    )
    inner = build_server().streamable_http_app(
        streamable_http_path="/",
        json_response=True,
        stateless_http=True,
        transport_security=security,
    )
    app = _AuthMiddleware(inner, settings)
    app.lifespan = inner.router.lifespan_context  # 供 create_app 接进主 lifespan
    return app
