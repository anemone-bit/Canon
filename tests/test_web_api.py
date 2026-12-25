import pytest

PROV_FIELDS = {
    "layer",
    "verified",
    "path",
    "evidence",
    "baseline_date",
    "updated",
    "commit_sha",
    "stale",
}


def test_stats(app_client):
    r = app_client.get("/api/stats")
    assert r.status_code == 200
    body = r.json()
    assert body["docs"] == 9
    assert body["services"] == 2
    assert body["broken_links"] == 1
    assert body["index"]["commit_sha"] == "deadbeef"
    assert body["viewer"]["roles"] == ["admin"]


def test_nav_returns_all_visible_docs_with_dirs(app_client):
    docs = app_client.get("/api/nav").json()["docs"]
    assert len(docs) == 9
    dirs = {d["dir"] for d in docs}
    assert {".", "program/apis/crm", "llm/services"} <= dirs


def test_nav_no_longer_takes_expand(app_client):
    """expand 参数取消了；多给的查询参数被忽略，响应不变。"""
    plain = app_client.get("/api/nav").json()
    assert app_client.get("/api/nav", params={"expand": "llm"}).json() == plain


def test_search_results_carry_full_provenance(app_client):
    body = app_client.get("/api/search", params={"q": "库表结构"}).json()
    assert body["count"] >= 1
    for hit in body["results"]:
        assert set(hit["provenance"]) == PROV_FIELDS
        assert hit["provenance"]["layer"] == "kb"


def test_search_says_how_many_matched_beyond_this_page(app_client):
    get = lambda **kw: app_client.get("/api/search", params={"q": "crm", **kw}).json()
    everything = get(limit=200)
    assert everything["total"] == everything["count"] > 2
    first, second = get(limit=2), get(limit=2, offset=2)
    assert first["count"] == 2 and first["total"] == second["total"] == everything["total"]
    names = [h["provenance"]["path"] for h in first["results"] + second["results"]]
    assert names == [h["provenance"]["path"] for h in everything["results"]][: len(names)]


def test_search_requires_a_query(app_client):
    assert app_client.get("/api/search", params={"q": ""}).status_code == 422


def test_search_limit_is_capped(app_client):
    assert app_client.get("/api/search", params={"q": "crm", "limit": 9999}).status_code == 422
    assert app_client.get("/api/search", params={"q": "crm", "limit": 200}).status_code == 200


def test_search_zone_filter_can_only_narrow(client_factory):
    """product 传 zone=program/databases 不能因此看到它。"""
    c = client_factory(["product"])
    body = c.get("/api/search", params={"q": "crm", "zone": "program/databases"}).json()
    assert body["results"] == []


def test_doc_returns_body_sections_and_provenance(app_client):
    body = app_client.get("/api/doc/crm-业务与数据流转").json()
    assert body["basename"] == "crm-业务与数据流转"
    assert set(body["provenance"]) == PROV_FIELDS
    assert [s["heading"] for s in body["sections"]] == ["crm 业务与数据流转", "待确认"]
    assert "表结构见" in body["body"]


def test_doc_section_returns_only_that_section(app_client):
    body = app_client.get("/api/doc/crm-业务与数据流转", params={"section": "待确认"}).json()
    assert body["section"] == "待确认"
    assert body["body"].startswith("## 待确认")
    assert "表结构见" not in body["body"]


def test_doc_unknown_section_is_404(app_client):
    r = app_client.get("/api/doc/crm-业务与数据流转", params={"section": "没有这节"})
    assert r.status_code == 404


def test_doc_html_renders_the_document(app_client):
    body = app_client.get("/api/doc/crm-业务与数据流转", params={"html": True}).json()
    assert 'class="wikilink"' in body["html"]
    assert 'class="unverified"' in body["html"]


def test_invisible_document_is_404_not_403(client_factory):
    """403 会泄露存在性，硬墙必须回 404。"""
    c = client_factory(["product"])
    r = c.get("/api/doc/crm-库表结构")
    assert r.status_code == 404
    assert r.json()["detail"] == "not found"
    assert client_factory(["admin"]).get("/api/doc/crm-库表结构").status_code == 200


def test_doc_related(app_client):
    body = app_client.get("/api/doc/crm-业务与数据流转/related").json()
    assert {r["basename"] for r in body["outgoing"]} == {"crm-库表结构", "crm-管理端界面地图"}
    assert {r["basename"] for r in body["backlinks"]} == {"crm-库表结构", "REQ-1-示例-PRD"}


def test_service_list_and_detail(app_client):
    listing = app_client.get("/api/service").json()["services"]
    assert {s["name"] for s in listing} >= {"crm"}
    crm = next(s for s in listing if s["name"] == "crm")
    assert crm["domain"] == "platform"
    assert crm["docs"] == 4

    detail = app_client.get("/api/service/crm").json()
    assert detail["external"] is False
    assert detail["profile"]["basename"] == "crm"
    assert set(detail["docs_by_zone"]) == {
        "business_documentation",
        "program/apis",
        "program/databases",
        "llm/services",
    }


def test_service_detail_is_clipped_by_role(client_factory):
    detail = client_factory(["product"]).get("/api/service/crm").json()
    assert "program/databases" not in detail["docs_by_zone"]
    assert detail["profile"] is None


def test_unknown_service_is_404(app_client):
    assert app_client.get("/api/service/nope").status_code == 404


def test_graph_endpoints(app_client):
    g = app_client.get("/api/graph/global").json()
    assert g["counts"]["nodes"] == 9
    assert g["truncated"] is False

    local = app_client.get("/api/graph/local/crm-业务与数据流转").json()
    assert any(n["data"]["focus"] for n in local["elements"]["nodes"])

    svc = app_client.get("/api/graph/service/crm").json()
    assert any(n["data"]["kind"] == "service" for n in svc["elements"]["nodes"])


def test_global_graph_omits_invisible_nodes(client_factory):
    g = client_factory(["product"]).get("/api/graph/global").json()
    zones = {n["data"]["zone"] for n in g["elements"]["nodes"]}
    assert "program/databases" not in zones
    ids = {n["data"]["id"] for n in g["elements"]["nodes"]}
    for e in g["elements"]["edges"]:
        assert e["data"]["source"] in ids and e["data"]["target"] in ids


def test_graph_local_of_invisible_doc_is_404(client_factory):
    assert client_factory(["product"]).get("/api/graph/local/crm-库表结构").status_code == 404


def test_health_reports(app_client):
    body = app_client.get("/api/health/all").json()
    assert len(body["broken"]) == 1
    assert body["broken"][0]["target"] == "根本没有这篇"
    # 只剩 crm-Customer 那篇 YAML 解析失败：两个 README 属规则类文档，已被豁免
    assert [f["path"] for f in body["frontmatter"]] == ["program/apis/crm/crm-Customer.md"]
    assert any(s["path"] == "program/pages/crm-管理端界面地图.md" for s in body["stale"])
    assert not [s for s in body["stale"] if s["path"].endswith("README.md")]

    assert set(app_client.get("/api/health/broken").json()) == {"broken"}
    assert app_client.get("/api/health/nope").status_code == 404


def test_health_marks_files_that_have_no_page(app_client):
    from canon.core.db import META_SKIPPED, connect, set_meta

    conn = connect(app_client.app_settings.db_path)
    set_meta(conn, META_SKIPPED, '[["program/坏.md", "解析出错"]]')
    conn.close()
    rows = app_client.get("/api/health/frontmatter").json()["frontmatter"]
    assert {"path": "program/坏.md", "zone": "program", "reason": "解析出错", "indexed": False} in rows
    assert [r["indexed"] for r in rows if r["path"] != "program/坏.md"] == [True]


def test_health_is_clipped_by_role(client_factory):
    body = client_factory(["product"]).get("/api/health/all").json()
    assert all(f["zone"] in ("business_documentation", "requirements", "program/pages") for f in body["frontmatter"])


def test_recent_and_zone_listing(app_client):
    recent = app_client.get("/api/recent", params={"limit": 3}).json()["docs"]
    assert len(recent) == 3
    assert "body" not in recent[0]

    zone = app_client.get("/api/zone/program/databases").json()
    assert [d["basename"] for d in zone["docs"]] == ["crm-库表结构"]


def test_zone_listing_of_invisible_zone_is_404(client_factory):
    assert client_factory(["product"]).get("/api/zone/program/databases").status_code == 404


@pytest.mark.parametrize("role", ["dev", "qa", "product", "ops"])
def test_no_role_can_reach_the_sensitive_zone_through_any_endpoint(client_factory, role):
    c = client_factory([role])
    assert c.get("/api/zone/sensitive").status_code == 404
    assert c.get("/api/dir", params={"path": "sensitive"}).status_code == 404
    hits = c.get("/api/search", params={"q": "敏感区"}).json()["results"]
    assert all(h["zone"] != "sensitive" for h in hits)
    nav_paths = {d["path"] for d in c.get("/api/nav").json()["docs"]}
    assert not any(p.startswith("sensitive/") for p in nav_paths)


# ── 在网页端 ──────────────────────────────────────


def test_doc_section_on_a_parent_heading_returns_the_whole_chapter(app_client):
    """点大纲里的父级标题该看到整章，「只显示一行标题」在页面上同样是缺陷。"""
    body = app_client.get(
        "/api/doc/crm-库表结构", params={"section": "表结构"}
    ).json()
    assert "`customers`" in body["body"]
    assert "`customer_tags`" in body["body"]
    assert "## 表清单" not in body["body"]


def test_doc_endpoint_carries_no_context_budget(app_client):
    """预算是工具层的策略——漏到网页端只会让页面变成半截。"""
    body = app_client.get("/api/doc/crm-库表结构").json()
    assert "body" in body and "# crm 库表结构" in body["body"]
    for marker in ("truncated", "body_omitted", "returned_bytes", "total_bytes"):
        assert marker not in body
    # 网页端要的是带 anchor 的扁平大纲，不是工具层那份带 bytes 的自适应大纲
    assert [s["heading"] for s in body["sections"]][0] == "crm 库表结构"
    assert "anchor" in body["sections"][0]


def test_home_carries_the_dashboard_payload(app_client):
    body = app_client.get("/api/home").json()
    for key in ("total", "zones", "broken_count", "recent", "index"):
        assert key in body, "原有字段一个都不许丢"
    for key in ("overview", "terms", "tag_dist", "entities", "timeline", "graph"):
        assert key in body
    assert set(body["overview"]) == {
        "docs", "services", "routes", "tables", "links", "tags"
    }
    assert set(body["entities"]) == {"service", "route", "table"}
    assert isinstance(body["timeline"], list)
    assert "elements" in body["graph"]
    assert "nodes" in body["graph"]["elements"] and "edges" in body["graph"]["elements"]


def test_search_accepts_tag_only(app_client):
    r = app_client.get("/api/search", params={"tag": "team/crm"})
    assert r.status_code == 200
    assert r.json()["query"] == ""


def test_search_without_q_or_tag_is_422(app_client):
    assert app_client.get("/api/search").status_code == 422


def test_facets_lists_tags(app_client):
    assert "tags" in app_client.get("/api/facets").json()


def test_facets_tags_respect_scope(tmp_path, mini_kb):
    """tags 会画到首页标签环、检索页筛选器上——和 zones 一样，只能是这个人
    看得见的那些，漏出去就是漏目录名（展示分面原则）。"""
    import json
    import shutil

    from fastapi.testclient import TestClient

    from canon.core.config import Settings
    from canon.core.db import connect, init_schema
    from canon.identity.access import Viewer
    from canon.indexing.indexer import Indexer
    from canon.parse.tags import rebuild_tags
    from canon.web.app import create_app

    kb = tmp_path / "kb"
    shutil.copytree(mini_kb, kb)
    db = tmp_path / "web.db"
    conn = connect(db)
    init_schema(conn)
    Indexer(conn).full_rebuild(kb, commit_sha="deadbeef")
    # llm/ 下打一个标签，requirements/ 下打另一个——只看得见 llm/ 的人不该
    # 看到 requirements/ 那个。
    conn.execute(
        "UPDATE doc SET frontmatter = ? WHERE path = ?",
        (json.dumps({"tags": ["team/crm"]}), "llm/services/crm.md"),
    )
    conn.execute(
        "UPDATE doc SET frontmatter = ? WHERE path = ?",
        (json.dumps({"tags": ["team/prd"]}), "requirements/PRD/REQ-1-示例-PRD.md"),
    )
    rebuild_tags(conn, "public")
    conn.close()

    settings = Settings(
        kb_root=kb, db_path=db, writeback_enabled=True
    )
    narrow = Viewer(user_id=None, roles=("reader",), scopes=(("reader", (("llm", True),)),))
    with TestClient(create_app(settings, viewer=narrow)) as client:
        tags = client.get("/api/facets").json()["tags"]
    assert tags == ["team/crm"], "只看得见 llm/ 的人不该看到 requirements/ 下的标签"


def test_dir_listing_covers_subdirectories(app_client):
    body = app_client.get("/api/dir", params={"path": "program"}).json()
    assert body["dir"] == "program"
    paths = {d["provenance"]["path"] for d in body["docs"]}
    assert paths == {
        "program/apis/crm/crm-Customer.md",
        "program/databases/crm-库表结构.md",
        "program/pages/crm-管理端界面地图.md",
    }


def test_dir_listing_without_path_gives_root_level_docs_only(app_client):
    """根级不递归——与 `.` 保留值同一口径。"""
    body = app_client.get("/api/dir").json()
    assert body["dir"] == "."
    assert {d["provenance"]["path"] for d in body["docs"]} == {"README.md"}


def test_unknown_dir_is_not_found(app_client):
    assert app_client.get("/api/dir", params={"path": "没有这个目录"}).status_code == 404


def test_dir_listing_rejects_sql_like_wildcards(app_client):
    """`%` 是 SQLite LIKE 的通配符，而 path 是外部输入。

    不转义的话 `?path=%` 会走 `d.dir LIKE '%/%'`，把上面那条「没有这个目录 → 404」
    的契约一个字符绕过去，变成「列出我能看见的一切」。
    """
    assert app_client.get("/api/dir", params={"path": "%"}).status_code == 404
    assert app_client.get("/api/dir", params={"path": "program/%"}).status_code == 404


def test_dir_listing_still_works_for_dirs_containing_underscore(app_client):
    """转义写过头的典型症状是把正常目录也挡掉——真实库 90 个目录里 39 个含 `_`。"""
    body = app_client.get("/api/dir", params={"path": "investigation_reports"}).json()
    assert body["dir"] == "investigation_reports"
    assert {d["provenance"]["path"] for d in body["docs"]} == {
        "investigation_reports/2026-01-01-示例排查报告.md"
    }


def test_dir_listing_of_invisible_directory_is_404(client_factory, app_client):
    """受限角色访问看不见的目录应该返回 404，而不是空列表。"""
    # 先确认 admin 能看到这个目录（这是权限测试的前提）
    admin_response = app_client.get("/api/dir", params={"path": "program/databases"})
    assert admin_response.status_code == 200, "admin 应该能看到 program/databases"
    docs = admin_response.json()["docs"]
    assert any(d["provenance"]["path"] == "program/databases/crm-库表结构.md" for d in docs), \
        "admin 应该在 program/databases 下看到具体的文档"

    # 现在验证 product 看不到
    assert client_factory(["product"]).get("/api/dir", params={"path": "program/databases"}).status_code == 404


def test_dir_listing_of_invisible_dir_with_pagination_is_still_404(client_factory):
    """硬墙判定与分页无关：即使带 offset > 0，看不见的目录也应该 404。

    这条直接钉死 Important 1 的漏洞——不带它，`?path=program/databases&offset=5` 可能漏网。
    """
    c = client_factory(["product"])
    assert c.get("/api/dir", params={"path": "program/databases", "offset": 5}).status_code == 404
