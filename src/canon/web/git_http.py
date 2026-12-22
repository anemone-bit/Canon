"""知识库的 git smart HTTP 入口：``git clone`` / ``push`` 直接对着站点来，服务器自己不连任何 git 远端。

- 只认 ``/git/canon.git`` 下 smart 协议的四个端点，其余 404；``CANON_BARE_REPO`` 没配也 404。
  不受写回开关控制：它是把已有的库送进来的途径。
- 只认 HTTP Basic（用户名 + API token）与 Bearer。**不认会话 cookie**（浏览器里的 CSRF 推不了库），
  **不认登录密码**（不给爆破开口子）。拉取要 admin（拉下来的是全库），推送要 admin 的可写 token。
- 写成裸 ASGI 而不是 FastAPI 路由：git 的 http-backend 先回响应头、后读请求体，Starlette 的
  StreamingResponse 在 ASGI spec 2.3 下（uvicorn 报的就是 2.3）会另起一路 ``receive()`` 等断开，
  把还没读完的请求体抢走。
- 子进程用 ``Popen`` + 线程搬运（``anyio.to_thread``），不依赖事件循环支不支持子进程。请求体流式写进
  子进程、响应流式回给客户端，几十 MB 的推送不进内存；没有 ``Content-Length``（git 的 chunked 推送）
  时不设 ``CONTENT_LENGTH``，http-backend 读到 EOF 为止。
"""

from __future__ import annotations

import base64
import binascii
import os
import subprocess
import time
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import anyio

from canon.core import usage
from canon.core.db import connect, ensure_schema
from canon.identity.auth import Principal, resolve_api_token
from canon.indexing.gitsync import git_run

REPO = "canon.git"
#: 服务名 → 动作
SERVICES = {"git-upload-pack": "fetch", "git-receive-pack": "push"}
CHUNK = 64 * 1024
#: 请求体留前面这么多字节给使用日志认 protocol v2 的命令（「0014command=ls-refs」在最前面）
HEAD_PEEK = 64
REALM = 'Basic realm="canon", charset="UTF-8"'
NEED_AUTH = "要登录：用户名填站内账号，密码填 API token（不是登录密码）"
NEED_ADMIN = "拉取、推送知识库都要 admin 账号的 token"
NEED_WRITE = "推送要 admin 的可写 token：canon user token <名> --write 签一枚"
NOT_ENABLED = "这个部署没开 git 同步（CANON_BARE_REPO 未设）"


def route(method: str, path: str, query: str) -> str | None:
    """``/git`` 之下的路径 → 服务名；不是 smart 协议的四个端点之一就 None。"""
    prefix = f"/{REPO}/"
    if not path.startswith(prefix):
        return None
    rest = path[len(prefix) :]
    if method == "GET" and rest == "info/refs":
        service = (parse_qs(query).get("service") or [""])[0]
        return service if service in SERVICES else None
    if method == "POST" and rest in SERVICES:
        return rest
    return None


def credentials(authorization: str) -> tuple[str | None, str] | None:
    """Authorization 头 → (Basic 的用户名；Bearer 时为 None, token)。认不出就 None。"""
    scheme, _, value = (authorization or "").strip().partition(" ")
    value = value.strip()
    if scheme.lower() == "bearer" and value:
        return None, value
    if scheme.lower() == "basic" and value:
        try:
            raw = base64.b64decode(value, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            return None
        user, sep, secret = raw.partition(":")
        if sep and user and secret:
            return user, secret
    return None


def authenticate(conn, authorization: str) -> Principal | None:
    """只认 API token。Basic 的用户名必须就是 token 的属主——拿别人的 token 冒名一律当无效。"""
    found = credentials(authorization)
    if found is None:
        return None
    user, token = found
    principal = resolve_api_token(conn, token)
    if principal is None or (user is not None and user != principal.username):
        return None
    return principal


def refusal(principal: Principal, service: str) -> str | None:
    """不许就回一句原因（403 的正文），许就 None。"""
    if "admin" not in principal.roles:
        return NEED_ADMIN
    if SERVICES[service] == "push" and not principal.can_write:
        return NEED_WRITE
    return None


def parse_cgi_head(head: bytes) -> tuple[int, list[tuple[bytes, bytes]]]:
    """CGI 响应头 → (状态码, ASGI 头列表)。``Status:`` 行变成状态码，其余原样（名字小写）。"""
    status = 200
    out: list[tuple[bytes, bytes]] = []
    for line in head.decode("latin-1").replace("\r\n", "\n").split("\n"):
        if not line.strip():
            continue
        name, _, value = line.partition(":")
        name, value = name.strip(), value.strip()
        if name.lower() == "status":
            status = int(value.split()[0])
        else:
            out.append((name.lower().encode("latin-1"), value.encode("latin-1")))
    return status, out


def _sub_path(scope: dict[str, Any]) -> str:
    """挂在 /git 下：Starlette 的 Mount 把前缀记进 root_path、path 保持全路径。"""
    path, root = scope.get("path", ""), scope.get("root_path", "")
    return path[len(root) :] if root and path.startswith(root) else path


def _check(settings, authorization: str, service: str) -> tuple[Principal | None, str | None]:
    conn = connect(settings.db_path)
    try:
        ensure_schema(conn)
        principal = authenticate(conn, authorization)
    finally:
        conn.close()
    if principal is None:
        return None, None
    return principal, refusal(principal, service)


def cgi_env(bare: Path, scope: dict[str, Any], headers: dict[str, str], sub_path: str, username: str) -> dict[str, str]:
    """给 git http-backend 的环境。app 自己的 GIT_* 一个都不往下传（免得指错仓库）。"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        {
            "GIT_PROJECT_ROOT": str(Path(bare).parent),
            "GIT_HTTP_EXPORT_ALL": "1",
            "PATH_INFO": f"/{Path(bare).name}{sub_path[len('/' + REPO):]}",
            "REQUEST_METHOD": scope["method"],
            "QUERY_STRING": scope.get("query_string", b"").decode("latin-1"),
            "REMOTE_USER": username,
            "REMOTE_ADDR": (scope.get("client") or ("",))[0] or "",
            "CONTENT_TYPE": headers.get("content-type", ""),
        }
    )
    if "content-length" in headers:
        env["CONTENT_LENGTH"] = headers["content-length"]
    if "content-encoding" in headers:
        env["HTTP_CONTENT_ENCODING"] = headers["content-encoding"]
    if "git-protocol" in headers:
        env["GIT_PROTOCOL"] = headers["git-protocol"]
    return env


async def _plain(send, status: int, text: str, extra: tuple[tuple[bytes, bytes], ...] = ()) -> None:
    body = (text + "\n").encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(body)).encode()),
                *extra,
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def _write(pipe, data: bytes) -> None:
    pipe.write(data)
    pipe.flush()


async def _feed(receive, proc: subprocess.Popen, head: bytearray | None = None) -> None:
    """请求体 → 子进程 stdin。客户端断开就杀子进程；子进程不读了（提前退出）就停。

    ``head`` 给了就把请求体最前面的一小段留一份（使用日志要认 protocol v2 的 ls-refs）。"""
    try:
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                proc.kill()
                return
            body = message.get("body", b"")
            if head is not None and len(head) < HEAD_PEEK:
                head += body[: HEAD_PEEK - len(head)]
            if body:
                await anyio.to_thread.run_sync(_write, proc.stdin, body)
            if not message.get("more_body", False):
                return
    except OSError:
        return
    finally:
        with suppress(OSError):
            proc.stdin.close()


def _head_end(buf: bytes) -> tuple[int, int] | None:
    found = [(i, len(sep)) for sep in (b"\r\n\r\n", b"\n\n") if (i := buf.find(sep)) >= 0]
    return min(found) if found else None


async def _respond(proc: subprocess.Popen, send) -> int:
    """把 CGI 输出转成 HTTP 响应，返回状态码。"""
    buf = b""
    while (end := _head_end(buf)) is None:
        chunk = await anyio.to_thread.run_sync(proc.stdout.read1, CHUNK)
        if not chunk:
            await _plain(send, 502, "git http-backend 没有给出响应")
            return 502
        buf += chunk
    at, size = end
    status, headers = parse_cgi_head(buf[:at])
    await send({"type": "http.response.start", "status": status, "headers": headers})
    rest = buf[at + size :]
    if rest:
        await send({"type": "http.response.body", "body": rest, "more_body": True})
    while chunk := await anyio.to_thread.run_sync(proc.stdout.read1, CHUNK):
        await send({"type": "http.response.body", "body": chunk, "more_body": True})
    await send({"type": "http.response.body", "body": b"", "more_body": False})
    return status


async def _run_backend(env: dict[str, str], receive, send, head: bytearray | None = None) -> int:
    """跑一次 git http-backend，返回 HTTP 状态码。"""
    status = 502
    proc = subprocess.Popen(["git", "http-backend"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(_feed, receive, proc, head)
            status = await _respond(proc, send)
            # 响应完了：子进程已经把输出写完，不必再等请求体（比如 backend 早早报错没读完）
            tg.cancel_scope.cancel()
    finally:
        if proc.poll() is None:
            proc.kill()
        await anyio.to_thread.run_sync(proc.wait)
        for pipe in (proc.stdin, proc.stdout):
            with suppress(OSError):
                pipe.close()
    return status


def _main_sha(bare: Path) -> str:
    proc = git_run(Path(bare), "rev-parse", "-q", "--verify", "refs/heads/main")
    return proc.stdout.strip() if proc.returncode == 0 else ""


def make_git_app(settings):
    """裸 ASGI 应用，挂在 /git 下（web/app.py）。

    使用日志（``core.usage``）只记有意义的那几下：
    - 真正的拉取 / 推送（POST）各一行；GET info/refs 只是广告，不记；protocol v2 的 ls-refs（列引用）也不记；
    - 推送那一行写明站点的 main 有没有真的前进（前后各读一次 main），没前进就是被闸门拒收或没有新提交；
    - 401 只在带了凭据却认不出时记——没带凭据的那一次是 git 的例行试探（先匿名、被 401 后再带凭据）；
    - 403 照记，附原因。
    """

    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        sub = _sub_path(scope)
        service = route(scope["method"], sub, scope.get("query_string", b"").decode("latin-1"))
        if service is None:
            await _plain(send, 404, "not found")
            return
        bare = settings.bare_repo
        if bare is None or not Path(bare).is_dir():
            await _plain(send, 404, NOT_ENABLED)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        authorization = headers.get("authorization", "")
        ip = (scope.get("client") or ("",))[0] or ""
        push = SERVICES[service] == "push"
        verb = "推送" if push else "拉取"
        principal, refused = await anyio.to_thread.run_sync(_check, settings, authorization, service)
        if principal is None:
            if authorization:
                found = credentials(authorization)
                usage.record(
                    user=found[0] if found else None, ip=ip, channel="git", what=verb, status=usage.UNAUTHENTICATED
                )
            await _plain(send, 401, NEED_AUTH, ((b"www-authenticate", REALM.encode()),))
            return
        if refused:
            usage.record(
                user=principal.username, ip=ip, channel="git", what=verb, status=usage.REFUSED, detail={"原因": refused}
            )
            await _plain(send, 403, refused)
            return
        env = cgi_env(Path(bare), scope, headers, sub, principal.username)
        if scope["method"] != "POST":
            await _run_backend(env, receive, send)
            return
        started = time.monotonic()
        before = await anyio.to_thread.run_sync(_main_sha, bare) if push else ""
        head = bytearray()
        status = await _run_backend(env, receive, send, head)
        if not push and b"command=ls-refs" in head:
            return
        detail: dict[str, str] = {}
        if status >= 400:
            outcome = usage.FAILED
            detail["原因"] = f"HTTP {status}"
        elif push:
            after = await anyio.to_thread.run_sync(_main_sha, bare)
            if after != before:
                outcome = usage.OK
                detail["更新"] = f"{before[:8] or '空库'}→{after[:8]}"
            else:
                outcome = "未更新"
                detail["原因"] = "被闸门拒收或没有新提交（细节在推送方看到的 remote: 输出里）"
        else:
            outcome = usage.OK
        usage.record(
            user=principal.username,
            ip=ip,
            channel="git",
            what=verb,
            status=outcome,
            seconds=time.monotonic() - started,
            detail=detail,
        )

    return app
