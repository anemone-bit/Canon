"""给 k8s 探针用的两个端点：不鉴权、不走 /api 前缀、不碰会话。

- ``/healthz/live``：进程活着就 200——liveness 与 startupProbe 用，什么都不查；
- ``/healthz/ready``：索引库打得开才 200——readinessProbe 用。打不开回 503，原因写在 ``reason`` 里。
"""

from __future__ import annotations

import logging
import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from canon.core.db import connect

router = APIRouter()

PROBE_PREFIX = "/healthz/"


class ProbeLogFilter(logging.Filter):
    """把探针的成功请求从 uvicorn 的访问日志里拿掉。

    就绪探针 10 秒一次、存活探针 20 秒一次，一天一万三千行 ``GET /healthz/… 200``，
    ``kubectl logs`` 里真正的请求被淹得找不着。**只丢 2xx**：就绪探针回 503 的那些行
    正是出事时要看的，照常记。

    uvicorn 访问日志那条记录的 ``args`` 是（来源, 方法, 路径, HTTP 版本, 状态码）；
    形状对不上的记录一律放行。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) < 5:
            return True
        path, status = args[2], args[4]
        if not isinstance(path, str) or not isinstance(status, int):
            return True
        return not (path.startswith(PROBE_PREFIX) and 200 <= status < 300)


def quiet_probe_logs() -> None:
    """给 uvicorn 的访问日志装上 ``ProbeLogFilter``。可以重复调，只装一个。"""
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, ProbeLogFilter) for f in access.filters):
        access.addFilter(ProbeLogFilter())


@router.get("/healthz/live")
async def live() -> dict[str, bool]:  # async：不进线程池。池子被占满时进程还活着，别让 k8s 当成死了去重启
    return {"ok": True}


@router.get("/healthz/ready")
def ready(request: Request):
    try:
        conn = connect(request.app.state.settings.db_path)
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        return JSONResponse({"ok": False, "reason": f"索引库打不开：{exc}"}, status_code=503)
    return {"ok": True}
