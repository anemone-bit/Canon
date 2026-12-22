"""k8s 探针：不鉴权、不碰会话；ready 要求索引库打得开。"""

from __future__ import annotations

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
