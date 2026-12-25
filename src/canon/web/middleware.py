"""整站的响应头：压缩与安全头。都是裸 ASGI，不碰请求体、不缓冲流。"""

from __future__ import annotations

from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.gzip import GZipMiddleware


class Compress:
    """文本响应 gzip。默认的 ``docker compose up`` 前面没有反代，不在这里压就是原样发：首屏脚本与样式
    449 KB（压后 158 KB），千篇文档的目录清单 116 KB，关系图 700 多 KB。

    图片、zip、woff2 在 Starlette 的排除名单里，原样送出去。事件流（流式问答、MCP）从响应头起就绕开它：
    名单里虽有 ``text/event-stream``，响应头还是会被扣到第一片正文才送。``/git`` 整个绕开——pack 本来就压过，
    几十 MB 再压一遍只费 CPU。
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope["path"].startswith("/git/"):
            await self.app(scope, receive, send)
            return

        async def unless_stream(scope, receive, compressed_send):
            out = compressed_send

            async def pick(message):
                nonlocal out
                if message["type"] == "http.response.start":
                    kind = Headers(raw=message["headers"]).get("content-type", "")
                    if kind.partition(";")[0].strip().lower() == "text/event-stream":
                        out = send
                await out(message)

            await self.app(scope, receive, pick)

        await GZipMiddleware(unless_stream, minimum_size=1024, compresslevel=5)(scope, receive, send)


class SafeHeaders:
    """每个响应都带的两条：不许浏览器猜类型；站外链接不带上站内地址（地址里有文档路径与搜索词）。

    页面自己的内容策略在 ``spa.py``，附件的在 ``api/assets.py``：各自放行的东西不一样。
    """

    HEADERS = {"x-content-type-options": "nosniff", "referrer-policy": "same-origin"}

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in self.HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, with_headers)
