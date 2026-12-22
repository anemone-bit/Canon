"""写回总开关（Settings.writeback_enabled；当前默认关）。

关掉时要守住每一个入口：REST 端点、提案表单用的 /api/zones、
工具分发口（MCP 与 /api/tools 镜像共用）。都按「不存在」处理（404），
不给外面留探测信号；session 里带布尔让前端隐藏入口。
"""

import pytest


@pytest.fixture
def disabled_client(tmp_path, mini_kb):
    """默认 Settings（提案关着）+ 注入 admin Viewer 的应用。"""
    from fastapi.testclient import TestClient

    from canon.core.config import Settings
    from canon.core.db import connect, init_schema
    from canon.identity.access import SINGLE_USER_VIEWER
    from canon.indexing.indexer import Indexer
    from canon.web.app import create_app

    db = tmp_path / "web.db"
    c = connect(db)
    init_schema(c)
    Indexer(c).full_rebuild(mini_kb, commit_sha="deadbeef")
    c.close()
    settings = Settings(kb_root=mini_kb, db_path=db)
    assert settings.writeback_enabled is False, "当前默认应是关"
    with TestClient(create_app(settings, viewer=SINGLE_USER_VIEWER)) as client:
        yield client


BODY = {
    "kind": "create",
    "target_zone": "llm",
    "target_filename": "试试.md",
    "content": "# 试\n",
    "rationale": "试",
    "evidence": [{"kind": "source", "value": "a.cs:1"}],
}


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/proposals"),
        ("POST", "/api/proposals"),
        ("GET", "/api/proposals/1"),
        ("POST", "/api/proposals/1/approve"),
        ("POST", "/api/proposals/1/reject"),
        ("POST", "/api/proposals/1/retry"),
        ("GET", "/api/zones"),
    ],
)
def test_every_proposal_endpoint_is_gone(disabled_client, method, path):
    r = disabled_client.request(method, path, json=BODY if method == "POST" else None)
    assert r.status_code == 404


def test_session_says_writeback_is_off(disabled_client):
    body = disabled_client.get("/api/session").json()
    assert body["writeback"]["enabled"] is False
    assert "proposals_enabled" not in body, "没有这个字段"


def test_the_tool_mirror_refuses_propose_edit(disabled_client):
    r = disabled_client.post(
        "/api/tools/propose_edit",
        json={"content": "# x\n", "rationale": "试", "kind": "create",
              "zone": "llm", "filename": "试试.md",
              "evidence": [{"kind": "source", "value": "a.cs:1"}]},
    )
    assert r.status_code == 422
    assert "写回未开启" in r.json()["detail"]


def test_reading_stays_untouched(disabled_client):
    assert disabled_client.get("/api/nav").status_code == 200
    assert disabled_client.get("/api/search", params={"q": "crm"}).status_code == 200


def test_call_dispatch_blocks_propose_edit_when_disabled(indexed_mini, mini_kb, tmp_path):
    from canon.agent.tools import call
    from canon.core.config import Settings
    from canon.identity.access import viewer_for

    conn, _ = indexed_mini
    settings = Settings(kb_root=mini_kb, db_path=tmp_path / "i.db")
    with pytest.raises(ValueError, match="写回未开启"):
        call(
            conn, viewer_for("boss", ["admin"]), "propose_edit", settings,
            content="# x\n", rationale="试", kind="create", zone="llm",
            filename="试试.md", evidence=[{"kind": "source", "value": "a.cs:1"}],
        )
