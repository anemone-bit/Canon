"""阅读端 JSON API。

SPA 上线后，「页面上有没有这句话」不再是该钉住的东西——该钉住的是
**API 有没有把判断依据给出来**：provenance、evidence 分档、断链、超期。
前端怎么画由组件测试管（frontend/src/**/*.spec.ts）。
"""

import os
import re
from pathlib import Path

import pytest


def test_home_gives_the_three_health_counts(app_client):
    body = app_client.get("/api/home").json()
    assert body["total"] > 0
    assert body["broken_count"] >= 1
    assert body["frontmatter_count"] >= 0
    assert body["stale_count"] >= 1
    assert body["stale_days"] == 90
    assert any(d["basename"] for d in body["recent"])


def test_home_counts_match_the_health_report(app_client):
    home = app_client.get("/api/home").json()
    health = app_client.get("/api/health/all").json()
    assert home["broken_count"] == len(health["broken"])
    assert home["frontmatter_count"] == len(health["frontmatter"])
    assert home["stale_count"] == len(health["stale"])


def test_document_carries_the_whole_baseline(app_client):
    body = app_client.get("/api/doc/crm-业务与数据流转").json()
    for field in ("repo", "branch"):
        assert field in body["frontmatter"]
    prov = body["provenance"]
    assert prov["layer"] == "kb"
    assert prov["commit_sha"] == "deadbeef"
    assert prov["path"].endswith(".md")
    assert body["frontmatter"]["repo"] == "acme.crm"


def test_source_verified_document_is_marked_verified(app_client):
    prov = app_client.get("/api/doc/crm-业务与数据流转").json()["provenance"]
    assert prov["evidence"].startswith("源码核实")
    assert prov["verified"] is True


def test_auto_extracted_document_is_not_verified(app_client):
    prov = app_client.get("/api/doc/crm-库表结构").json()["provenance"]
    assert prov["verified"] is False
    assert prov["evidence"]


def test_stale_document_is_flagged(app_client):
    assert app_client.get("/api/doc/crm-管理端界面地图").json()["provenance"]["stale"] is True


def test_fresh_document_is_not_flagged(app_client, monkeypatch):
    # 样例文档 updated 2026-08-27；不钉住「今天」的话，过 90 天这条就自己变红了
    import datetime
    import types

    from canon.core import provenance

    class _Aug28(datetime.date):
        @classmethod
        def today(cls):
            return cls(2026, 8, 28)

    monkeypatch.setattr(provenance, "datetime", types.SimpleNamespace(date=_Aug28))
    assert app_client.get("/api/doc/crm-业务与数据流转").json()["provenance"]["stale"] is False


def test_unverified_section_is_greyed_out_in_the_html(app_client):
    """「待确认」小节整节标灰——这条硬提示由后端渲染，前端只负责上样式。"""
    html = app_client.get("/api/doc/crm-业务与数据流转", params={"html": True}).json()["html"]
    assert '<section class="unverified">' in html
    assert "未核实断言，不可作事实引用" in html


def test_broken_link_is_red_not_clickable_and_listed(app_client):
    body = app_client.get("/api/doc/crm-业务与数据流转", params={"html": True}).json()
    assert 'class="link-broken"' in body["html"]
    assert 'href="/doc/根本没有这篇"' not in body["html"]
    assert len(body["broken_links"]) == 1
    assert body["broken_links"][0]["target"] == "根本没有这篇"


def test_document_gives_outline_and_backlinks(app_client):
    doc = app_client.get("/api/doc/crm-库表结构").json()
    assert doc["sections"], "大纲不能是空的"
    rel = app_client.get("/api/doc/crm-库表结构/related").json()
    assert any(r["basename"] == "crm-业务与数据流转" for r in rel["backlinks"])


def test_invisible_document_is_404_not_403(client_factory):
    """不可见与不存在是同一个答案。"""
    assert client_factory(["product"]).get("/api/doc/crm-库表结构").status_code == 404


def test_invisible_zone_is_404(client_factory):
    assert client_factory(["product"]).get("/api/zone/program/databases").status_code == 404


def test_nav_hides_invisible_dirs(client_factory):
    docs = client_factory(["product"]).get("/api/nav").json()["docs"]
    paths = {d["path"] for d in docs}
    assert any(p.startswith("business_documentation/") for p in paths), "product 应能看见 business_documentation/ 目录下的文档"
    assert not any(p.startswith("program/databases/") for p in paths), "product 不应能看见 program/databases/ 目录下的文档"



def test_search_returns_provenance_on_every_hit(app_client):
    body = app_client.get("/api/search", params={"q": "库表结构"}).json()
    assert body["count"] >= 1
    hit = body["results"][0]
    assert hit["provenance"]["path"]
    assert "verified" in hit["provenance"]
    assert hit["snippet"]


def test_search_says_nothing_rather_than_guessing(app_client):
    """之后这条的口径变了：乱打的查询若与库内常用子词（「存在」「的」）
    相撞，会降级出结果——但必须明确标注 match=subset 与被删的词；
    真全词打空则 match=any 且为空。两条路都仍然是精确匹配，不做模糊猜测。"""
    body = app_client.get("/api/search", params={"q": "绝对不存在的词组"}).json()
    if body["count"]:
        assert body["match"] == "subset"
        assert body["dropped"], "降级了就必须说删了哪些词"
    else:
        assert body["match"] == "any"
        assert body["results"] == []


def test_facets_only_offer_visible_zones(client_factory):
    facets = client_factory(["product"]).get("/api/facets").json()
    assert "program/databases" not in facets["zones"]


def test_graph_is_cytoscape_shaped(app_client):
    body = app_client.get("/api/graph/global").json()
    assert "nodes" in body["elements"] and "edges" in body["elements"]
    assert body["counts"]["nodes"] == len(body["elements"]["nodes"])


def test_graph_drops_edges_that_cross_the_wall(client_factory):
    body = client_factory(["product"]).get("/api/graph/global").json()
    labels = " ".join(n["data"]["label"] for n in body["elements"]["nodes"])
    zones = {n["data"]["zone"] for n in body["elements"]["nodes"]}
    assert "crm 库表结构" not in labels
    assert "program/databases" not in zones


def test_health_reports_all_four(app_client):
    body = app_client.get("/api/health/all").json()
    assert set(body) == {"broken", "frontmatter", "stale", "orphan", "synonyms"}
    assert any(b["target"] == "根本没有这篇" for b in body["broken"])


def test_health_orphan_report_is_reachable_on_its_own(app_client):
    body = app_client.get("/api/health/orphan").json()
    assert set(body) == {"orphan"}
    for row in body["orphan"]:
        assert not row["path"].endswith("README.md"), "天然入口该被豁免"


def test_service_page_carries_a_rendered_profile(app_client):
    body = app_client.get("/api/service/crm").json()
    assert body["name"] == "crm"
    assert body["docs_by_zone"]
    if body["profile"]:
        assert body["profile_html"]


def test_doc_source_gives_back_the_original_text(app_client):
    body = app_client.get("/api/doc/crm-库表结构/source").json()
    assert body["source"].startswith("---")
    assert "db: crm_db" in body["source"], "预填的是原文全文，改起来才有基准"


def test_doc_source_404s_on_an_invisible_document(client_factory):
    assert (
        client_factory(["product"]).get("/api/doc/crm-库表结构/source").status_code == 404
    )


# ── 索引新鲜度 ───────────────────────────────────────────────


def test_index_status_reports_lag(tmp_path, mini_kb):
    import datetime

    from fastapi.testclient import TestClient

    from canon.identity.access import SINGLE_USER_VIEWER
    from canon.core.config import Settings
    from canon.core.db import connect, init_schema, set_meta
    from canon.indexing.indexer import Indexer
    from canon.web.app import create_app

    db = tmp_path / "lag.db"
    c = connect(db)
    init_schema(c)
    Indexer(c).full_rebuild(mini_kb, commit_sha="deadbeef")

    settings = Settings(kb_root=mini_kb, db_path=db)
    app = create_app(settings, viewer=SINGLE_USER_VIEWER)
    with TestClient(app) as client:
        assert client.get("/api/session").json()["index"]["behind"] is False
        old = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=5)
        set_meta(c, "indexed_at", old.isoformat())
        c.commit()
        status = client.get("/api/session").json()["index"]
        assert status["behind"] is True
        assert status["age_minutes"] >= 240
    c.close()


# ── 附件 ─────────────────────────────────────────────────────


# httpx 会先把 ../ 规范化掉，所以这里用百分号编码，让路径原样送到 /asset 路由。
@pytest.mark.parametrize(
    "key", ["..%2FREADME.md", "..%2F..%2Fpyproject.toml", "不存在.png", "%2Fetc%2Fpasswd"]
)
def test_asset_refuses_anything_not_in_the_asset_table(app_client, key):
    """``asset`` 表就是白名单：不在表里的路径根本走不到读盘那一步。"""
    assert app_client.get(f"/asset/{key}").status_code == 404


def test_asset_refuses_an_entry_whose_resolved_path_differs_from_the_registered_one(app_client):
    """复审 round 2 item 3：``asset`` 表里登记的路径字面上合规，但磁盘上这个相对路径已经
    被换成了指向**库内别处**的符号链接——旧的 containment 检查（``root not in path.parents``）
    对库内别名完全没用：符号链接解出来的真实位置照样落在 ``root`` 底下，``resolve()`` 之后
    ``root in path.parents`` 仍然成立，``path.is_file()`` 也成立，老代码会把 ``sensitive/``
    底下这篇本来不挂在 ``attachments/`` 下的文件当成这个 key 的合法内容 200 发出去。必须靠
    ``resolved_rel`` 精确核对解出来的相对路径是不是就是注册的那个 ``rel`` 才拦得住。"""
    from canon.core.db import connect

    settings = app_client.app_settings
    root = Path(settings.kb_root)
    link = root / "attachments" / "alias.png"
    try:
        os.symlink(root / "sensitive" / "README.md", link)
    except OSError:
        pytest.skip("本机无法创建符号链接（Windows 未开 Developer Mode）")

    conn = connect(settings.db_path)
    doc_id = conn.execute("SELECT id FROM doc LIMIT 1").fetchone()["id"]
    conn.execute(
        "INSERT INTO asset (path, basename, visibility) VALUES (?, ?, 'public')",
        ("attachments/alias.png", "alias.png"),
    )
    asset_id = conn.execute(
        "SELECT id FROM asset WHERE path = ?", ("attachments/alias.png",)
    ).fetchone()["id"]
    conn.execute(
        "INSERT INTO link (src_doc, target_raw, target_asset, form, line) "
        "VALUES (?, ?, ?, 'path', 0)",
        (doc_id, "alias.png", asset_id),
    )
    conn.close()

    assert app_client.get("/asset/alias.png").status_code == 404


def test_pages_never_reference_the_public_internet():
    """页面不得引用任何公网资源——SPA 时代这条要盯构建产物。"""
    from pathlib import Path

    dist = Path("src/canon/web/static/dist")
    if not dist.is_dir():
        pytest.skip("前端未构建")
    offenders = []
    for path in dist.rglob("*"):
        if path.suffix not in (".html", ".js", ".css"):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for match in re.findall(r'(?:src|href)\s*=\s*["\'](https?://[^"\']+)', text):
            offenders.append((path.name, match))
    assert not offenders, offenders
