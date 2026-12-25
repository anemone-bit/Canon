"""FastAPI 应用装配。"""

from __future__ import annotations

from pathlib import Path

from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

from canon.core.config import Settings
from canon.identity.access import Viewer
from canon.web.api.activity import router as api_activity_router
from canon.web.api.admin import router as api_admin_router
from canon.web.api.admin_settings import router as api_admin_settings_router
from canon.web.api.agent import router as api_agent_router
from canon.web.api.assets import router as assets_router
from canon.web.api.auth_lark import router as api_auth_lark_router
from canon.web.api.bots import router as api_bots_router
from canon.web.api.contributions import router as api_contributions_router
from canon.web.api.doc_writeback import router as api_doc_writeback_router
from canon.web.api.doc_writeback import save_router as api_save_router
from canon.web.api.gaps import router as api_gaps_router
from canon.web.api.proposals import router as api_proposals_router
from canon.web.api.reading import router as api_router
from canon.web.api.session import router as api_session_router
from canon.web.api.skills import router as api_skills_router
from canon.web.api.tokens import router as api_tokens_router
from canon.web.git_http import make_git_app
from canon.web.middleware import Compress, SafeHeaders
from canon.web.probes import router as probes_router
from canon.web.spa import HashedStatic, mount_spa

STATIC_DIR = Path(__file__).with_name("static")


def create_app(settings: Settings | None = None, viewer: Viewer | None = None) -> FastAPI:
    """装配应用。

    ``viewer`` 只在测试与单人模式下显式传入，平时从会话解析，见 ``web.deps.get_viewer``。
    """
    mcp_app = None
    try:
        from canon.agent.mcp_server import mcp_asgi_app

        mcp_app = mcp_asgi_app(settings or Settings.from_env())
    except Exception as exc:  # pragma: no cover —— 缺 mcp 依赖时阅读端照常可用
        mcp_error = str(exc)
    else:
        mcp_error = None

    started = {"mcp": False}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # 挂载的 ASGI 子应用不会自动收到 lifespan 事件，MCP 的 session manager
        # 必须手动接进来，否则第一个请求就会炸。
        #
        # 只接一次：MCP 的 session manager 每个实例只能 run 一次，同一个 app 被
        # 第二次进 lifespan（比如同时开两个 TestClient）会直接抛异常把应用带崩。
        async with AsyncExitStack() as stack:
            if mcp_app is not None and mcp_app.lifespan is not None and not started["mcp"]:
                started["mcp"] = True
                await stack.enter_async_context(mcp_app.lifespan(_app))
            yield

    app = FastAPI(
        title="Canon",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.add_middleware(Compress)
    app.add_middleware(SafeHeaders)
    app.state.settings = settings or Settings.from_env()
    app.state.mcp_error = mcp_error
    if viewer is not None:
        app.state.viewer = viewer
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", HashedStatic(directory=STATIC_DIR), name="static")
    if mcp_app is not None:
        # endpoint 是 /mcp/（带尾斜杠）。Starlette 的 Mount 不匹配裸 /mcp，
        # 但会 307 过去——307 保留方法与 body，MCP 客户端照常工作。
        app.mount("/mcp", mcp_app)
    # 知识库的 git smart HTTP 入口：必须在 SPA 的 catch-all 之前挂
    app.mount("/git", make_git_app(app.state.settings))
    app.include_router(probes_router)
    app.include_router(api_session_router)
    app.include_router(api_auth_lark_router)
    # 必须在阅读 router 之前：/api/doc/{basename:path} 是贪心的，会把 /raw、/history 吞进 basename
    app.include_router(api_doc_writeback_router)
    app.include_router(api_save_router)
    # 同理必须在阅读 router 之前：/api/health/{report} 是路径参数，会把 /api/health/missing-targets 吞成未知报告 404
    app.include_router(api_gaps_router)
    app.include_router(api_router)
    app.include_router(api_proposals_router)
    app.include_router(api_contributions_router)
    app.include_router(api_admin_router)
    app.include_router(api_admin_settings_router)
    app.include_router(api_bots_router)
    app.include_router(api_activity_router)
    app.include_router(api_tokens_router)
    app.include_router(api_agent_router)
    app.include_router(api_skills_router)
    app.include_router(assets_router)
    # catch-all 必须最后注册：它会吃掉一切没被上面认领的 GET。
    mount_spa(app)
    return app
