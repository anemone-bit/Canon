"""k8s 探针：不鉴权、不碰会话；ready 要求索引库打得开。"""

from __future__ import annotations

import threading

import anyio
import httpx
from fastapi.testclient import TestClient

from canon.core.config import Settings
from canon.web.app import create_app


def _client(tmp_path, db=None):
    settings = Settings(kb_root=tmp_path / "kb", db_path=db or tmp_path / "var" / "index.db")
    return TestClient(create_app(settings))


def test_live_needs_no_login(tmp_path):
    with _client(tmp_path) as c:
        r = c.get("/healthz/live")
    assert r.status_code == 200 and r.json() == {"ok": True}


def test_live_answers_while_every_worker_thread_is_busy(tmp_path):
    """线程池被占满（比如模型端卡住）不等于进程死了：存活探针排不上线程就超时的话，k8s 会把好好的 pod 重启掉。"""
    app = create_app(Settings(kb_root=tmp_path / "kb", db_path=tmp_path / "var" / "index.db"))
    gate = threading.Event()

    async def go():
        anyio.to_thread.current_default_thread_limiter().total_tokens = 1
        async with anyio.create_task_group() as tg:
            tg.start_soon(anyio.to_thread.run_sync, gate.wait)
            await anyio.sleep(0.05)
            try:
                with anyio.fail_after(3):
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
                        return await c.get("/healthz/live")
            finally:
                gate.set()

    r = anyio.run(go)
    assert r.status_code == 200 and r.json() == {"ok": True}


def test_ready_opens_the_index_db(tmp_path):
    with _client(tmp_path) as c:
        r = c.get("/healthz/ready")
    assert r.status_code == 200 and r.json() == {"ok": True}


def test_ready_says_503_when_the_db_cannot_be_opened(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    # 索引库的父目录是个文件：connect 建不了目录 → 打不开
    with _client(tmp_path, db=blocker / "index.db") as c:
        r = c.get("/healthz/ready")
    assert r.status_code == 503
    assert r.json()["ok"] is False and "索引库打不开" in r.json()["reason"]


def test_probes_are_not_swallowed_by_the_spa(tmp_path):
    with _client(tmp_path) as c:
        r = c.get("/healthz/live", headers={"Accept": "text/html"})
    assert r.headers["content-type"].startswith("application/json")
