"""站内 agent 的 SSE 端点。

**只做鉴权、参数校验与事件序列化，循环逻辑一行不写**——那在 `agent/chat.py`，
它产出事件、不碰 HTTP，所以循环能在没有 HTTP 的情况下测完。

无状态：没有会话的增删改查。会话的新建 / 切换 / 改名 / 删除全在浏览器里
，服务端每次只看到一串消息。
"""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import asdict, is_dataclass
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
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
#: 同时在答的上限：全站 / 每人。一个回答从头到尾占着一条工作线程，等模型吐字时也占着，而网页、检索、MCP
#: 用的是同一池 40 条——模型端一卡住，不设上限就会把池子占满，全站跟着没有响应。
MAX_ANSWERS = 16
MAX_ANSWERS_PER_USER = 3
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
    content: str = ""
    tool: str | None = None
    tool_call_id: str | None = None
    args: dict[str, Any] | None = None


class AskRequest(BaseModel):
    # 上限在 _too_long 里查：校验器自带的 422 是一个列表，前端给不出人看得懂的原因
    messages: list[HistoryItem] = Field(min_length=1)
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


def _too_long(messages: list[HistoryItem]) -> str | None:
    if len(messages) > MAX_HISTORY:
        return f"这段对话太长了（超过 {MAX_HISTORY} 条），请点「新会话」重新开一段再问"
    if any(len(m.content) > MAX_TEXT for m in messages):
        return f"有一条消息超过 {MAX_TEXT} 字，请点「新会话」，缩短后再问"
    return None


_answering: Counter[str | None] = Counter()
_answering_lock = threading.Lock()


def _take_place(user: str | None) -> str | None:
    """占一个位置；占不到就返回给提问人看的原因。"""
    with _answering_lock:
        if _answering[user] >= MAX_ANSWERS_PER_USER:
            return f"你还有 {MAX_ANSWERS_PER_USER} 个回答没结束（刚停掉的也要等模型收尾），请稍后再问"
        if _answering.total() >= MAX_ANSWERS:
            return "现在同时提问的人太多，请稍后再问"
        _answering[user] += 1
        return None


def _leave_place(user: str | None) -> None:
    with _answering_lock:
        _answering[user] -= 1
        if not _answering[user]:
            del _answering[user]


class _Answer(StreamingResponse):
    """占到位置才开始流，占不到回 429。

    占和还都在这一个协程里：答完、出错、对方中途挂断、一个字都没来得及发，都从 ``finally`` 走。写在
    ``_events`` 的 ``finally`` 里不行——没开始过的生成器，它的 ``finally`` 不会跑。对方挂断时线程可能还卡在
    模型那边，这里要等它回来才算完，所以位置和线程是一起还的。
    """

    def __init__(self, user: str | None, content: Iterator[str], **kwargs: Any) -> None:
        super().__init__(content, **kwargs)
        self.user = user

    async def __call__(self, scope, receive, send) -> None:
        full = _take_place(self.user)
        if full is not None:
            await JSONResponse({"detail": full}, status_code=429)(scope, receive, send)
            return
        try:
            await super().__call__(scope, receive, send)
        finally:
            _leave_place(self.user)


@router.post("/ask")
def ask(
    request: Request, payload: AskRequest, settings: SettingsDep, viewer: ApiViewerDep
) -> StreamingResponse:
    too_long = _too_long(payload.messages)
    if too_long:
        raise HTTPException(status_code=422, detail=too_long)
    if settings.llm is None:
        raise HTTPException(
            status_code=503,
            detail="服务端没有配置模型：请管理员在「系统设置」里配置",
        )
    history = [item.model_dump() for item in payload.messages]
    ip = request.client.host if request.client else ""
    return _Answer(
        viewer.user_id,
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
