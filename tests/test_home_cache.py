"""首页聚合按「索引那一版 + 可见范围」缓存。

``/api/home`` 一个请求拿九块看板，一千篇的库要一百多毫秒，是最慢的读接口——而它只取决于索引内容
和看的人能看到哪些目录。索引没动就不必重算；索引一动、换个可见范围，都必须是新的。
"""

from __future__ import annotations

from canon.core.db import connect
from canon.indexing.indexer import Indexer


def _count_calls(monkeypatch, name: str) -> list[int]:
    """给 ``/api/home`` 用到的一个聚合函数套上计数器；函数本身照常算。"""
    from canon.web.api import session as session_api

    real = getattr(session_api, name)
    calls: list[int] = []

    def counted(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(session_api, name, counted)
    return calls


def test_home_is_aggregated_once_while_the_index_stays_the_same(app_client, monkeypatch):
    calls = _count_calls(monkeypatch, "term_cloud")

    first = app_client.get("/api/home").json()
    second = app_client.get("/api/home").json()

    assert len(calls) == 1, "索引没动，第二次不该再聚合一遍"
    assert second == first


def test_home_follows_a_reindex(app_client):
    settings = app_client.app_settings
    before = app_client.get("/api/home").json()["total"]

    (settings.kb_root / "新文档.md").write_text("# 新\n", encoding="utf-8")
    c = connect(settings.db_path)
    try:
        # commit 号没变、多半还在同一秒里：只有「索引换了一版」能把它和上一份区分开
        Indexer(c).full_rebuild(settings.kb_root, commit_sha="deadbeef")
    finally:
        c.close()

    assert app_client.get("/api/home").json()["total"] == before + 1


def test_home_follows_an_incremental_reindex(tmp_path, mini_kb, monkeypatch):
    import shutil
    import subprocess

    from fastapi.testclient import TestClient

    from canon.core.config import Settings
    from canon.core.db import init_schema
    from canon.identity.access import SINGLE_USER_VIEWER
    from canon.indexing.gitsync import head_sha
    from canon.web.app import create_app

    def git(*args):
        subprocess.run(["git", *args], cwd=kb, check=True, capture_output=True)

    kb = tmp_path / "kb"
    shutil.copytree(mini_kb, kb)
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    git("add", "-A")
    git("commit", "-qm", "init")
    old = head_sha(kb)
    db = tmp_path / "web.db"
    c = connect(db)
    init_schema(c)
    Indexer(c).full_rebuild(kb, commit_sha=old)

    settings = Settings(kb_root=kb, db_path=db)
    with TestClient(create_app(settings, viewer=SINGLE_USER_VIEWER)) as client:
        before = client.get("/api/home").json()["total"]
        (kb / "新文档.md").write_text("# 新\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "add")
        Indexer(c).incremental(kb, old, head_sha(kb))
        c.close()

        assert client.get("/api/home").json()["total"] == before + 1


def test_home_is_not_shared_between_different_visible_scopes(client_factory):
    admin = client_factory(["admin"]).get("/api/home").json()
    product = client_factory(["product"]).get("/api/home").json()

    assert product["total"] < admin["total"], "product 看不到全库，不能拿到 admin 那一份"
    assert client_factory(["admin"]).get("/api/home").json()["total"] == admin["total"]


def test_home_keeps_the_index_status_and_date_fresh(app_client):
    from canon.core.db import set_meta

    settings = app_client.app_settings
    app_client.get("/api/home")
    c = connect(settings.db_path)
    try:
        set_meta(c, "indexed_at", "2020-01-01T00:00:00+08:00")
    finally:
        c.close()

    body = app_client.get("/api/home").json()
    assert body["index"]["behind"] is True
    assert body["index"]["indexed_at"] == "2020-01-01T00:00:00+08:00"
    assert body["today"]
