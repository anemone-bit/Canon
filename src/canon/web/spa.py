"""SPA 壳子。

前端是 Vue 3 单页应用，构建产物在 ``static/dist/``。这里只做两件事：

1. 把 ``dist/`` 挂成静态目录；
2. 一个 catch-all，把所有**不是 API、不是静态资源**的 GET 请求交给 ``index.html``，
   由前端路由接管。

catch-all 必须最后注册，而且**绝不能吃 /api**——脚本拿到一坨 HTML 会以为成功，
这种 bug 极难排查。所以这里显式列出保留前缀并返回 JSON 404。
"""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path, PurePath

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

DIST_DIR = Path(__file__).with_name("static") / "dist"
INDEX = DIST_DIR / "index.html"

# 这些前缀由别的路由负责；catch-all 不许碰。
RESERVED = ("api", "static", "mcp", "asset")

NOT_BUILT = """<!doctype html>
<meta charset="utf-8">
<title>前端尚未构建 · Canon</title>
<body style="font:15px/1.7 system-ui,sans-serif;max-width:44rem;margin:6rem auto;padding:0 1.5rem">
<h1>前端尚未构建</h1>
<p>后端起来了，但找不到 <code>static/dist/index.html</code>。构建一次即可：</p>
<pre style="background:#f4f5f7;padding:1rem;border-radius:8px">cd frontend
npm install
npm run build</pre>
<p>开发时也可以跑 <code>npm run dev</code>，Vite 会把 <code>/api</code> 代理到本服务。</p>
<p>JSON API 不受影响：<a href="/api/docs">/api/docs</a></p>
</body>
"""


#: ``dist/assets/`` 下是 Vite 的构建产物，文件名里带内容 hash：内容变了名字就变，
#: 所以可以让浏览器一直缓存、连条件请求都不必发。
IMMUTABLE = "public, max-age=31536000, immutable"
_HASHED_DIR = ("dist", "assets")


class HashedStatic(StaticFiles):
    """``/static`` 的挂载点：给带 hash 的构建产物加长缓存头，别的文件照旧。

    只认 ``dist/assets/`` 下的成功响应。``dist/index.html`` 不在此列（它由 SPA 的 catch-all
    以 ``no-store`` 发出去，缓存住它等于卡在旧版本）；404 也不带——缓存一个「没有」没有意义。
    """

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304) and PurePath(path).parts[:2] == _HASHED_DIR:
            response.headers["Cache-Control"] = IMMUTABLE
        return response


def shell_csp(html: str) -> str:
    """页面的内容策略：脚本只认自己站上的文件，外加页面里那段定外观的内联脚本（按哈希放行）。

    渲染 Markdown 的地方都各自转义过；这一层是兜底——哪处漏了，注入的脚本也跑不起来。
    样式放行内联：mermaid 与 Vue 的 ``:style`` 要用。图片放行站外的：文档里可以贴外链图。
    """
    inline = re.findall(r"<script>(.*?)</script>", html.replace("\r\n", "\n"), re.S)
    hashes = "".join(
        f" 'sha256-{base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()}'" for s in inline
    )
    return "; ".join(
        (
            "default-src 'self'",
            f"script-src 'self'{hashes}",
            "style-src 'self' 'unsafe-inline'",
            "img-src 'self' data: blob: http: https:",
            "font-src 'self' data:",
            "object-src 'none'",
            "base-uri 'self'",
            "form-action 'self'",
            "frame-ancestors 'self'",
        )
    )


def mount_spa(app: FastAPI) -> None:
    router = APIRouter(include_in_schema=False)

    @router.get("/{path:path}")
    def spa(path: str):
        head = path.split("/", 1)[0]
        if head in RESERVED:
            raise HTTPException(status_code=404, detail="not found")
        if not INDEX.is_file():
            return HTMLResponse(NOT_BUILT, status_code=503)
        # no-store：index.html 里嵌着带 hash 的资源名，缓存住它等于卡在旧版本。
        html = INDEX.read_text(encoding="utf-8")
        return HTMLResponse(html, headers={"Cache-Control": "no-store", "Content-Security-Policy": shell_csp(html)})

    # dist/ 就在 static/ 里，已经由 /static 那个挂载点服务，不必再挂一次。
    app.include_router(router)
