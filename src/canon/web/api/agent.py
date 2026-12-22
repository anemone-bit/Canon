"""站内 agent 的 SSE 端点。

**只做鉴权、参数校验与事件序列化，循环逻辑一行不写**——那在 `agent/chat.py`，
它产出事件、不碰 HTTP，所以循环能在没有 HTTP 的情况下测完。

无状态：没有会话的增删改查。会话的新建 / 切换 / 改名 / 删除全在浏览器里
，服务端每次只看到一串消息。
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from dataclasses import asdict, is_dataclass
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from canon.agent import chat
from canon.agent.llm.base import ProviderError
from canon.core import usage
from canon.core.config import Settings
from canon.core.db import connect, ensure_schema
from canon.identity.access import Viewer
from canon.web.deps import ApiViewerDep, SettingsDep

router = APIRouter(prefix="/api/agent", tags=["agent"])

MAX_HISTORY = 200
MAX_TEXT = 20_000
#: 使用日志里「用户中途关掉了」的结束方式（流没走到 done 就被关）
INTERRUPTED = "中断"

#: 事件类 → SSE 的 event 名
NAMES = {
    chat.TextEvent: "text",
    chat.ToolEvent: "tool",
    chat.CitationEvent: "citation",
    chat.UnsourcedEvent: "unsourced",
    chat.FallbackEvent: "fallback",
    chat.CompactEvent: "compact",
    chat.DoneEvent: "done",
}


class HistoryItem(BaseModel):
    """浏览器缓存里的一条。

    ``content`` 对 ``tool`` 是**没有意义的**——服务端一律丢弃、按指针重取
    。这里仍然收下它只是为了不让请求因为多一个字段就 422：客户端存了
    什么是它自己的事，服务端不看而已。
    """

    role: Literal["user", "assistant", "tool"]
    content: str = Field(default="", max_length=MAX_TEXT)
    tool: str | None = None
    tool_call_id: str | None = None
    args: dict[str, Any] | None = None


class AskRequest(BaseModel):
    messages: list[HistoryItem] = Field(min_length=1, max_length=MAX_HISTORY)
    doc_context: str | None = Field(default=None, max_length=200)


@router.get("/status")
def status(settings: SettingsDep, viewer: ApiViewerDep) -> dict[str, Any]:
    """模型配好了没。**密钥不下发**，只回一个布尔加缺什么。"""
    llm = settings.llm
    if llm is None:
        return {
            "ready": False,
            "missing": ["API key", "模型名"],
            "hint": (
                "服务端没配模型：管理员可以在「系统设置」里配（或设环境变量 CANON_LLM_API_KEY 与 CANON_LLM_MODEL）。"
                "检索、阅读都不受影响，只是问答发不出去。"
            ),
        }
    return {"ready": True, "missing": [], **llm.redacted()}


@router.post("/ask")
def ask(
    request: Request, payload: AskRequest, settings: SettingsDep, viewer: ApiViewerDep
) -> StreamingResponse:
    if settings.llm is None:
        raise HTTPException(
            status_code=503,
            detail="服务端没有配置模型：请管理员在「系统设置」里配置",
        )
    history = [item.model_dump() for item in payload.messages]
    ip = request.client.host if request.client else ""
    return StreamingResponse(
        _events(settings, viewer, history, payload.doc_context, ip=ip),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            # 通常挂在 nginx 后面，缓冲会把「边跑边流」变成「等 40 秒再一起给」。
            "X-Accel-Buffering": "no",
        },
    )


def _events(
    settings: Settings,
    viewer: Viewer,
    history: list[dict[str, Any]],
    doc_context: str | None,
    *,
    ip: str = "",
) -> Iterator[str]:
    """自己开连接，自己关。

    不走 ``ConnDep``：带 yield 的依赖在流式响应里退出的时机是不确定的，
    而这个生成器会活到整轮问答结束——十几秒到一分钟。连接的生命周期跟着
    生成器走，是这里唯一说得清的做法。

    一轮问答结束（或者用户中途关掉）时打一行使用日志：几步、怎么结束的、用了哪些工具、总耗时。
    """
    started = time.monotonic()
    used: list[str] = []
    stop, steps = INTERRUPTED, 0
    conn = connect(settings.db_path)
    ensure_schema(conn)
    try:
        for event in chat.run(
            conn, viewer, settings, history=history, doc_context=doc_context
        ):
            if isinstance(event, chat.ToolEvent) and event.state == "start" and event.name not in used:
                used.append(event.name)
            elif isinstance(event, chat.DoneEvent):
                stop, steps = event.stop, event.steps
            yield _sse(event)
    except ProviderError as exc:
        # chat.run 内部已经把跑起来之后的失败降级掉了；能漏到这里的是**起不来**
        # （没配、provider 名字不认、缺 SDK 包）。同样不抛 500——前端在同一条流里
        # 拿到一句能读的话，比一个断掉的连接强。
        stop = "error"
        yield _sse(chat.FallbackEvent(reason=str(exc), results=()))
        yield _sse(chat.DoneEvent("error", 0))
    finally:
        conn.close()
        usage.record(
            user=viewer.user_id,
            ip=ip,
            channel="问答",
            what="提问",
            status={"error": usage.FAILED, INTERRUPTED: INTERRUPTED}.get(stop, usage.OK),
            seconds=time.monotonic() - started,
            detail={"步数": steps, "结束": stop, "工具": ",".join(used)},
        )


def _sse(event: Any) -> str:
    name = NAMES.get(type(event), "message")
    body = asdict(event) if is_dataclass(event) else {"value": str(event)}
    return f"event: {name}\ndata: {json.dumps(body, ensure_ascii=False, default=str)}\n\n"
