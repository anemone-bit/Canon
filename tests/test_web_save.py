"""网页上的保存（``POST /api/save``）：有写权限就直接落成一个 commit，与 MCP 的 write_kb 同一条写路。"""

from __future__ import annotations

import pytest

from conftest import git

RULES = {"dev": [("program", True)]}
PAGE = "program/apis/crm/crm-Customer.md"
OLD, NEW = "# crm · CustomerController", "# crm · CustomerController（客户接口）"


@pytest.fixture
def site(wb_live):
    wb_live.account("boss", ["admin"])
    wb_live.account("lisi", ["dev"], display_name="李四", write_rules=RULES)
    wb_live.account("reader", ["qa"])
    return wb_live


def _login(site, name, **overrides):
    client = site(**overrides)
    r = client.post("/api/session", json={"username": name, "password": "pw-123456"})
    assert r.status_code == 200, r.text[:300]
    return client


def _raw(client, basename="crm-Customer"):
    return client.get(f"/api/doc/{basename}/raw").json()


def _edit(client, **kw):
    raw = _raw(client)
    body = {"basename": "crm-Customer", "base_version": raw["version"], "content": raw["raw"].replace(OLD, NEW)}
    return client.post("/api/save", json={**body, **kw})


def _create(client, **kw):
    body = {
        "directory": "program/apis/crm", "filename": "crm-Web",
        "content": "---\nservice: crm\ncontroller: Web\nevidence: 源码核实\nupdated: 2026-08-28\n---\n\n看 [[crm-Customer]]\n",
    }
    return client.post("/api/save", json={**body, **kw})


def test_a_writer_saves_straight_to_a_commit(site):
    client = _login(site, "lisi")
    r = _edit(client)
    assert r.status_code == 200, r.text[:400]
    out = r.json()
    assert out["pushed"] is True and out["files"][0]["path"] == PAGE
    assert NEW in client.get("/api/doc/crm-Customer").json()["body"]
    # 没写说明也有一句像样的 commit 主题；署名是本人
    log = git(site.repo, "log", "-1", "--format=%s%n%an%n%b")
    assert "编辑 crm-Customer" in log.splitlines()[0] and "李四" in log


def test_the_message_and_sources_go_into_the_commit(site):
    r = _edit(_login(site, "lisi"), message="补上中文名\n\n和页面对齐", sources=[{"kind": "source", "value": "src/a.cs:12"}])
    assert r.status_code == 200, r.text[:400]
    log = git(site.repo, "log", "-1", "--format=%B")
    assert "补上中文名" in log.splitlines()[0] and "和页面对齐" in log and "src/a.cs:12" in log


def test_creating_a_page(site):
    client = _login(site, "lisi")
    r = _create(client)
    assert r.status_code == 200, r.text[:400]
    assert r.json()["files"][0]["basename"] == "crm-Web"
    assert client.get("/api/doc/crm-Web").status_code == 200


def test_someone_else_saved_first(site):
    client = _login(site, "lisi")
    stale = _raw(client)
    assert _edit(client).status_code == 200
    r = client.post("/api/save", json={
        "basename": "crm-Customer", "base_version": stale["version"], "content": stale["raw"] + "\n晚了一步\n",
    })
    assert r.status_code == 409 and "被改过" in r.json()["detail"]["reason"]
    assert "晚了一步" not in client.get("/api/doc/crm-Customer").json()["body"]


def test_overriding_the_rules_still_never_overwrites_someone_else(site):
    """admin 覆盖写入规则走提案那一条：照着旧版改的同样拒绝。"""
    client = _login(site, "boss")
    old = _raw(client)
    body = {
        "kind": "edit", "target_basename": "crm-Customer", "base_version": old["version"],
        "content": old["raw"] + "\n[[不存在的]]\n", "rationale": "先占个位",
        "evidence": [{"kind": "note", "value": "先占个位"}], "apply": True, "override_gates": True,
    }
    assert _edit(_login(site, "lisi")).status_code == 200
    r = client.post("/api/proposals", json=body)
    assert r.status_code == 409 and "改过" in r.json()["detail"]["reason"]
    assert NEW in _raw(client)["raw"]
    now = _raw(client)
    r = client.post("/api/proposals", json={**body, "base_version": now["version"], "content": now["raw"] + "\n[[不存在的]]\n"})
    assert r.status_code == 201 and r.json()["commit_sha"], r.text[:300]


def test_broken_rules_come_back_one_by_one(site):
    r = _create(_login(site, "lisi"), content="---\nservice: crm\n---\n\n[[不存在的]]\n")
    assert r.status_code == 422
    detail = r.json()["detail"]
    failed = {g["gate"] for f in detail["gate_report"] for g in f["results"] if not g["ok"] and g["level"] == "error"}
    assert failed == {"frontmatter_fields", "links_resolve"}
    assert "不存在的" in detail["reason"]


@pytest.mark.parametrize(
    ("who", "body"),
    [
        ("reader", {}),
        ("lisi", {"directory": "business_documentation"}),
        ("boss", {"directory": "sensitive"}),
        ("boss", {"directory": "../out"}),
    ],
)
def test_places_you_cannot_write(site, who, body):
    before = git(site.repo, "rev-parse", "HEAD")
    r = _create(_login(site, who), **body)
    assert r.status_code in (403, 422), r.text[:300]
    assert r.json()["detail"]["reason"]
    assert git(site.repo, "rev-parse", "HEAD") == before


def test_it_needs_a_session_and_writeback(site):
    assert _create(site()).status_code == 401
    off = _login(site, "boss", writeback_enabled=False)
    assert off.post("/api/save", json={"content": "x"}).status_code == 404


def test_the_new_page_form_knows_the_required_fields(site):
    zones = _login(site, "lisi").get("/api/zones").json()
    assert zones["zone_required"]["program/apis"] == ["updated", "service", "controller", "evidence"]
    assert zones["zone_required"].get(".", []) == []
