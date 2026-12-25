import pytest

from canon.identity.access import viewer_for
from canon.agent.tools import (
    MAX_LIMIT,
    TOOL_NAMES,
    call,
    find_api,
    find_table,
    get_doc,
    get_index,
    get_service_facts,
    list_related,
    list_services,
    search_kb,
)

ADMIN = viewer_for("boss", ["admin"])
PRODUCT = viewer_for("petra", ["product"])
PROV = {
    "layer",
    "verified",
    "path",
    "evidence",
    "baseline_date",
    "updated",
    "commit_sha",
    "stale",
}


# ── search_kb ───────────────────────────────────────────────────


def test_search_kb_returns_summaries_only(indexed_mini):
    conn, _ = indexed_mini
    out = search_kb(conn, ADMIN, "库表结构")
    assert out["count"] >= 1
    for hit in out["results"]:
        assert set(hit) == {
            "basename",
            "title",
            "zone",
            "service",
            "snippet",
            "bytes",
            "provenance",
        }
        assert "body" not in hit, "search_kb 绝不回正文——这是上下文预算的闸门"
        assert set(hit["provenance"]) == PROV


def test_search_kb_hint_points_at_section_retrieval(indexed_mini):
    conn, _ = indexed_mini
    assert "get_doc" in search_kb(conn, ADMIN, "crm")["hint"]


def test_search_kb_says_so_when_there_are_more_than_it_listed(indexed_mini):
    """列不下的要说出来，不然模型会以为库里只有这几篇；列全了就不多带字段（省 token）。"""
    conn, _ = indexed_mini
    everything = search_kb(conn, ADMIN, "crm", limit=50)
    assert "total" not in everything and everything["count"] > 2
    page = search_kb(conn, ADMIN, "crm", limit=2)
    assert page["count"] == 2 and page["total"] == everything["count"]
    assert f"共 {page['total']} 篇" in page["hint"]


def test_search_kb_filters(indexed_mini):
    conn, _ = indexed_mini
    assert search_kb(conn, ADMIN, "crm", zone="program/databases")["count"] >= 1
    assert search_kb(conn, ADMIN, "crm", zone="investigation_reports")["count"] == 0
    assert search_kb(conn, ADMIN, "crm", evidence="实库提取(自动)")["count"] >= 1
    assert search_kb(conn, ADMIN, "crm", service="crm")["count"] >= 1


def test_search_kb_obeys_the_hard_wall(indexed_mini):
    conn, _ = indexed_mini
    got = {h["basename"] for h in search_kb(conn, PRODUCT, "crm", limit=50)["results"]}
    assert "crm-库表结构" not in got
    assert "crm-Customer" not in got


def test_search_kb_zone_argument_cannot_widen(indexed_mini):
    conn, _ = indexed_mini
    assert search_kb(conn, PRODUCT, "crm", zone="program/databases")["count"] == 0


def test_search_kb_limit_is_clamped(indexed_mini):
    conn, _ = indexed_mini
    assert search_kb(conn, ADMIN, "crm", limit=99999)["count"] <= MAX_LIMIT
    assert search_kb(conn, ADMIN, "crm", limit=0)["count"] <= 1


# ── get_doc ─────────────────────────────────────────────────────


def test_get_doc_whole_and_section(indexed_mini):
    conn, _ = indexed_mini
    whole = get_doc(conn, ADMIN, "crm-业务与数据流转")
    assert "表结构见" in whole["body"]
    assert [s["heading"] for s in whole["outline"]] == ["crm 业务与数据流转"]
    assert set(whole["provenance"]) == PROV

    part = get_doc(conn, ADMIN, "crm-业务与数据流转", section="待确认")
    assert part["section"] == "待确认"
    assert part["body"].startswith("## 待确认")
    assert "表结构见" not in part["body"]


def test_get_doc_unknown_section_lists_the_options(indexed_mini):
    conn, _ = indexed_mini
    out = get_doc(conn, ADMIN, "crm-业务与数据流转", section="没有这节")
    assert "error" in out
    assert [s["heading"] for s in out["outline"]] == ["crm 业务与数据流转"]


def test_get_doc_respects_the_wall(indexed_mini):
    conn, _ = indexed_mini
    assert get_doc(conn, PRODUCT, "crm-库表结构") is None
    assert get_doc(conn, ADMIN, "crm-库表结构") is not None
    assert get_doc(conn, ADMIN, "不存在") is None


# ── get_service_facts ───────────────────────────────────────────


def test_get_service_facts(indexed_mini):
    conn, _ = indexed_mini
    out = get_service_facts(conn, ADMIN, "crm")
    assert out["domain"] == "platform"
    assert out["external"] is False
    assert out["profile"]["basename"] == "crm"
    assert set(out["profile"]["provenance"]) == PROV
    assert set(out["docs_by_zone"]) == {
        "business_documentation",
        "program/apis",
        "program/databases",
        "llm/services",
    }
    assert out["route_count"] == 3
    assert out["table_count"] == 2


def test_get_service_facts_is_clipped_by_role(indexed_mini):
    conn, _ = indexed_mini
    out = get_service_facts(conn, PRODUCT, "crm")
    assert out["profile"] is None
    assert "program/apis" not in out["docs_by_zone"]
    assert out["route_count"] == 0
    assert out["table_count"] == 0


def test_route_and_table_counts_go_past_one_hundred(indexed_mini):
    """数目不能拿「最多列 100 条」的清单去数：有 150 条接口的服务，问它有多少会答成 100。"""
    conn, _ = indexed_mini
    doc = conn.execute("SELECT id FROM doc WHERE basename = 'crm-Customer'").fetchone()[0]
    conn.executemany(
        "INSERT INTO api_route (doc, method, path, full_path, service, heading, line) VALUES (?,?,?,?,?,?,?)",
        [(doc, "GET", f"/r{i}", f"/r{i}", "crm", "h", 1) for i in range(150)],
    )
    conn.executemany(
        "INSERT INTO db_table (doc, table_name, service, heading, line) VALUES (?,?,?,?,?)",
        [(doc, f"t{i}", "crm", "h", 1) for i in range(120)],
    )
    facts = get_service_facts(conn, ADMIN, "crm")
    assert (facts["route_count"], facts["table_count"]) == (153, 122)
    listed = next(s for s in list_services(conn, ADMIN) if s["name"] == "crm")
    assert (listed["routes"], listed["tables"]) == (153, 122)


def test_a_dossier_over_the_budget_comes_back_as_an_outline(indexed_mini, mini_kb, tmp_path):
    """说明里让 agent「先来这里」：一篇很长的档案不能绕开 get_doc 那条预算，整篇灌进上下文。"""
    from canon.core.config import Settings

    conn, _ = indexed_mini
    whole = get_service_facts(conn, ADMIN, "crm")["profile"]
    assert "# crm 服务档案" in whole["body"] and "outline" not in whole

    tight = Settings(kb_root=mini_kb, db_path=tmp_path / "x.db", max_body_bytes=10, outline_budget=10)
    # 请求体里自己带的上限不算数：预算由运维配的说了算
    profile = call(conn, ADMIN, "get_service_facts", tight, service="crm", max_body_bytes=10_000_000)["profile"]
    assert "body" not in profile and profile["body_omitted"] is True
    assert [e["heading"] for e in profile["outline"]] == ["crm 服务档案"]
    assert profile["bytes"] > 10 and "get_doc" in profile["hint"]
    assert profile["basename"] == "crm" and set(profile["provenance"]) == PROV


def test_unknown_service_returns_none(indexed_mini):
    conn, _ = indexed_mini
    assert get_service_facts(conn, ADMIN, "nope") is None


# ── find_api ────────────────────────────────────────────────────


def test_find_api_lists_routes_with_a_way_back_to_the_source(indexed_mini):
    conn, _ = indexed_mini
    routes = find_api(conn, ADMIN, service="crm")
    assert len(routes) == 3
    one = routes[0]
    assert set(one) == {
        "method",
        "full_path",
        "path_complete",
        "route_prefix",
        "name",
        "service",
        "controller",
        "area",
        "basename",
        "section",
        "provenance",
    }
    # section 必须能直接喂回 get_doc
    assert get_doc(conn, ADMIN, one["basename"], section=one["section"])["body"].startswith("## ")


def test_find_api_filters(indexed_mini):
    conn, _ = indexed_mini
    assert len(find_api(conn, ADMIN, method="get")) == 1
    assert len(find_api(conn, ADMIN, method="POST")) == 2
    assert len(find_api(conn, ADMIN, path_pattern="detail")) == 1
    assert len(find_api(conn, ADMIN, controller="CustomerController")) == 3
    assert find_api(conn, ADMIN, service="nope") == []


def test_find_api_is_empty_for_roles_without_the_apis_zone(indexed_mini):
    conn, _ = indexed_mini
    assert find_api(conn, PRODUCT) == []


# ── find_table ──────────────────────────────────────────────────


def test_find_table(indexed_mini):
    conn, _ = indexed_mini
    tables = find_table(conn, ADMIN)
    assert {t["table"] for t in tables} == {"customers", "customer_tags"}
    one = tables[0]
    assert one["db"] == "crm_db"
    assert set(one["provenance"]) == PROV
    assert get_doc(conn, ADMIN, one["basename"], section=one["section"]) is not None


def test_find_table_filters(indexed_mini):
    conn, _ = indexed_mini
    assert [t["table"] for t in find_table(conn, ADMIN, table="tags")] == ["customer_tags"]
    assert len(find_table(conn, ADMIN, db="crm_db")) == 2
    assert find_table(conn, ADMIN, db="nope") == []
    assert len(find_table(conn, ADMIN, service="crm")) == 2


def test_find_table_is_empty_without_the_databases_zone(indexed_mini):
    conn, _ = indexed_mini
    assert find_table(conn, PRODUCT) == []


# ── list_related / list_services / get_index ───────────────────


def test_list_related(indexed_mini):
    conn, _ = indexed_mini
    out = list_related(conn, ADMIN, "crm-业务与数据流转")
    assert {r["basename"] for r in out["outgoing"]} == {"crm-库表结构", "crm-管理端界面地图"}
    assert list_related(conn, PRODUCT, "crm-库表结构") is None


def test_list_services_counts_are_role_aware(indexed_mini):
    conn, _ = indexed_mini
    admin_crm = next(s for s in list_services(conn, ADMIN) if s["name"] == "crm")
    assert admin_crm["docs"] == 4 and admin_crm["routes"] == 3 and admin_crm["tables"] == 2
    product_crm = next(s for s in list_services(conn, PRODUCT) if s["name"] == "crm")
    assert product_crm["routes"] == 0 and product_crm["tables"] == 0


def test_get_index_gives_navigation_and_the_citation_rule(indexed_mini):
    conn, _ = indexed_mini
    out = get_index(conn, ADMIN)
    assert out["docs"] == 9
    assert out["commit_sha"] == "deadbeef"
    assert out["viewer"]["roles"] == ["admin"]
    assert "verified=false" in out["hint"], "工具面必须把未核实材料的引用规则说清楚"


def test_get_index_is_role_scoped(indexed_mini):
    conn, _ = indexed_mini
    assert get_index(conn, PRODUCT)["docs"] < get_index(conn, ADMIN)["docs"]


# ── 分发与纪律 ──────────────────────────────────────────────────


def test_dispatch_covers_every_declared_tool(indexed_mini):
    conn, _ = indexed_mini
    assert len(TOOL_NAMES) == 21
    for name in TOOL_NAMES:
        kwargs = {}
        if name in ("get_doc", "list_related"):
            kwargs = {"basename": "crm-业务与数据流转"}
        elif name == "search_kb":
            kwargs = {"query": "crm"}
        elif name == "get_service_facts":
            kwargs = {"service": "crm"}
        elif name == "docs_for_repo":
            kwargs = {"repo": "acme.crm"}
        elif name == "write_kb":
            kwargs = {"message": "试", "changes": []}  # 没有 MCP 上下文：回可读的拒绝，不是 None
        elif name == "submit_triage":
            kwargs = {"route": "verify", "summary": "试"}  # 不在 triage 面上：回可读的拒绝
        elif name == "submit_contribution":
            kwargs = {"type": "error", "description": "试"}  # 下面 6 个没有 MCP 上下文：都回可读的拒绝
        elif name == "list_queue":
            kwargs = {"view": "review"}
        elif name == "get_contribution":
            kwargs = {"id": 1}
        elif name == "review_contribution":
            kwargs = {"id": 1, "action": "todo"}
        elif name == "update_todo":
            kwargs = {"id": 1, "action": "claim"}
        elif name == "review_proposal":
            kwargs = {"id": 1, "action": "approve"}
        elif name == "skill_package":
            kwargs = {"name": "my-tester"}  # 没有 MCP 上下文：list_skills / skill_package 都回可读的拒绝
        elif name == "propose_edit":
            kwargs = {
                "kind": "create",
                "zone": "program/apis",
                "filename": "crm-ToolMade.md",
                "content": (
                    "---" + chr(10) + "service: crm" + chr(10) + "controller: ToolMade"
                    + chr(10) + "evidence: 源码核实" + chr(10) + "updated: 2026-08-28"
                    + chr(10) + "---" + chr(10) + chr(10) + "# 工具建的" + chr(10)
                ),
                "rationale": "补契约",
                "evidence": [{"kind": "source", "value": "a.cs:1"}],
            }
        assert call(conn, ADMIN, name, **kwargs) is not None


@pytest.mark.parametrize(
    ("name", "kwargs", "key"),
    [
        ("write_kb", {"message": "试", "changes": []}, "ok"),
        ("submit_contribution", {"type": "error", "description": "试"}, "accepted"),
        ("list_queue", {"view": "review"}, "ok"),
        ("get_contribution", {"id": 1}, "ok"),
        ("review_contribution", {"id": 1, "action": "todo"}, "ok"),
        ("update_todo", {"id": 1, "action": "claim"}, "ok"),
        ("review_proposal", {"id": 1, "action": "approve"}, "ok"),
    ],
)
def test_the_mcp_only_tools_refuse_other_surfaces_with_an_invalid_code(indexed_mini, name, kwargs, key):
    """第二道：不是 MCP 面的调用，工具函数自己也拒——这是调用方用错了面，code 是 invalid。"""
    conn, _ = indexed_mini
    out = call(conn, ADMIN, name, **kwargs)  # 没有 ctx = 没有 MCP 面
    assert out[key] is False and "只在 MCP 上开放" in out["reason"], out
    assert out["code"] == "invalid", out


def test_propose_edit_refuses_an_agent_without_verifiable_evidence(indexed_mini):
    """agent 提案必须带可验证的源码位置或 commit。"""
    from canon.agent.tools import propose_edit

    conn, _ = indexed_mini
    out = propose_edit(
        conn,
        ADMIN,
        kind="create",
        zone="program/apis",
        filename="crm-Guess.md",
        content="---" + chr(10) + "updated: 2026-08-28" + chr(10) + "---" + chr(10) + "# x" + chr(10),
        rationale="我觉得应该这样",
        evidence=["凭感觉"],
        agent_name="my-code",
    )
    assert out["accepted"] is False
    assert "可验证的依据" in out["reason"]
    assert out["code"] == "invalid"


def test_propose_edit_reports_the_gate_that_stopped_it(indexed_mini):
    from canon.agent.tools import propose_edit

    conn, _ = indexed_mini
    out = propose_edit(
        conn,
        ADMIN,
        kind="create",
        zone="program/apis",
        filename="crm-Thing-v2.md",
        content=(
            "---" + chr(10) + "service: crm" + chr(10) + "controller: T" + chr(10)
            + "evidence: 源码核实" + chr(10) + "updated: 2026-08-28" + chr(10) + "---" + chr(10)
        ),
        rationale="r",
        evidence=[{"kind": "commit", "value": "abc1234"}],
        agent_name="my-code",
    )
    assert out["accepted"] is False
    assert "版本号" in out["reason"]
    assert out["code"] == "rejected" and out["gate_report"] and "hint" in out


def test_propose_edit_accepts_a_well_formed_agent_proposal(indexed_mini):
    from canon.writeback.proposals import list_proposals
    from canon.agent.tools import propose_edit

    conn, _ = indexed_mini
    out = propose_edit(
        conn,
        ADMIN,
        kind="create",
        zone="program/apis",
        filename="crm-Good.md",
        content=(
            "---" + chr(10) + "service: crm" + chr(10) + "controller: GoodController" + chr(10)
            + "evidence: 源码核实" + chr(10) + "updated: 2026-08-28" + chr(10) + "---" + chr(10)
            + chr(10) + "# 好的" + chr(10)
        ),
        rationale="源码里有这个控制器，库里漏了",
        evidence=[{"kind": "source", "value": "src/GoodController.cs:1"}],
        agent_name="my-code",
    )
    assert out["accepted"] is True
    assert out["status"] == "pending"
    (p,) = [x for x in list_proposals(conn) if x.id == out["proposal_id"]]
    assert p.author_kind == "agent" and p.agent_name == "my-code"


def test_unknown_tool_raises(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(KeyError):
        call(conn, ADMIN, "drop_everything")


def test_tools_module_writes_no_permission_code():
    """工具层不写权限代码——过滤全部继承自 repository 层。"""
    from pathlib import Path

    import canon.agent.tools as tools

    text = Path(tools.__file__).read_text(encoding="utf-8")
    body = text.split('"""', 2)[-1]  # 去掉模块 docstring（里面提到了这条纪律）
    assert "WHERE zone" not in body
    assert "ROLE_ZONES" not in body


# ── 上下文预算 ─────────────────────────────────────────


def test_get_doc_on_a_parent_section_includes_its_subsections(indexed_mini):
    conn, _ = indexed_mini
    out = get_doc(conn, ADMIN, "crm-库表结构", section="表结构")
    assert "`customers`" in out["body"]
    assert "## 表清单" not in out["body"]


def test_get_doc_omits_the_body_when_the_doc_is_over_budget(indexed_mini):
    conn, _ = indexed_mini
    out = get_doc(conn, ADMIN, "crm-库表结构", max_body_bytes=100, outline_budget=100)
    assert out["body_omitted"] is True
    assert "body" not in out
    assert out["bytes"] > 100
    assert [e["heading"] for e in out["outline"]]
    assert all("bytes" in e for e in out["outline"])


def test_get_doc_over_budget_hint_points_at_the_section_route(indexed_mini):
    conn, _ = indexed_mini
    out = get_doc(conn, ADMIN, "crm-库表结构", max_body_bytes=100, outline_budget=100)
    assert "section" in out["hint"]


def test_get_doc_under_budget_still_gives_the_body(indexed_mini):
    conn, _ = indexed_mini
    out = get_doc(conn, ADMIN, "crm-库表结构")
    assert "body_omitted" not in out
    assert "# crm 库表结构" in out["body"]


def test_get_doc_with_a_section_does_not_repeat_the_whole_outline(indexed_mini):
    conn, _ = indexed_mini
    out = get_doc(conn, ADMIN, "crm-库表结构", section="表清单")
    assert "sections" not in out
    # 只回该节内部的下一级，表清单没有子节
    assert out["outline"] == []


def test_get_doc_with_a_section_gives_breadcrumb_and_siblings(indexed_mini):
    conn, _ = indexed_mini
    out = get_doc(conn, ADMIN, "crm-库表结构", section="`customers`")
    assert out["section_path"] == ["crm 库表结构", "表结构", "`customers`"]
    assert out["siblings"] == {"prev": None, "next": "`customer_tags`"}


def test_get_doc_with_a_section_lists_its_child_headings(indexed_mini):
    conn, _ = indexed_mini
    out = get_doc(conn, ADMIN, "crm-库表结构", section="表结构")
    assert [e["heading"] for e in out["outline"]] == [
        "`customers`",
        "`customer_tags`",
        "不是表名的标题",
    ]


def test_get_doc_truncates_an_oversized_section_at_a_line_boundary(indexed_mini):
    conn, _ = indexed_mini
    out = get_doc(
        conn, ADMIN, "crm-库表结构", section="表结构", max_body_bytes=60, outline_budget=60
    )
    assert out["truncated"] is True
    assert out["returned_bytes"] <= 60
    assert out["total_bytes"] > out["returned_bytes"]
    assert len(out["body"].encode("utf-8")) == out["returned_bytes"]
    # 切在行边界上：截出来的每一行都是原文里完整的一行
    whole = get_doc(conn, ADMIN, "crm-库表结构", section="表结构")["body"].split(chr(10))
    assert out["body"].split(chr(10)) == whole[: len(out["body"].split(chr(10)))]


# ── search_kb 的体积与可选大纲 ─────────────────────────


def test_search_kb_gives_byte_size_for_every_hit(indexed_mini):
    conn, _ = indexed_mini
    out = search_kb(conn, ADMIN, "库表结构")
    assert out["count"] >= 1
    for hit in out["results"]:
        assert hit["bytes"] > 0


def test_search_kb_omits_the_outline_by_default(indexed_mini):
    conn, _ = indexed_mini
    for hit in search_kb(conn, ADMIN, "crm")["results"]:
        assert "outline" not in hit


def test_search_kb_outline_is_opt_in(indexed_mini):
    conn, _ = indexed_mini
    out = search_kb(conn, ADMIN, "库表结构", outline=True, outline_budget=120)
    hit = next(h for h in out["results"] if h["basename"] == "crm-库表结构")
    # 120 字节的预算下钻进文档、但「表结构」那 109 字节的子树整块给得下
    assert [e["heading"] for e in hit["outline"]] == [
        "crm 库表结构",
        "表结构",
        "表清单",
    ]


def test_search_kb_skips_an_outline_that_would_be_a_single_entry(indexed_mini):
    conn, _ = indexed_mini
    out = search_kb(conn, ADMIN, "库表结构", outline=True)
    hit = next(h for h in out["results"] if h["basename"] == "crm-库表结构")
    assert "outline" not in hit, "一条的大纲等于没有大纲，不值这个 token"


def test_call_takes_the_budgets_from_settings(indexed_mini, mini_kb, tmp_path):
    """运维配的预算要真的管到工具上，不能只是个躺在 Settings 里的字段。"""
    from canon.core.config import Settings

    conn, _ = indexed_mini
    tight = Settings(
        kb_root=mini_kb,
        db_path=tmp_path / "i.db",
        max_body_bytes=100,
        outline_budget=100,
    )
    out = call(conn, ADMIN, "get_doc", tight, basename="crm-库表结构")
    assert out["body_omitted"] is True


def test_call_does_not_let_the_caller_raise_its_own_budget(indexed_mini, mini_kb, tmp_path):
    """REST 镜像把请求体整个摊成 kwargs，别让请求体里的预算盖过运维配的。"""
    from canon.core.config import Settings

    conn, _ = indexed_mini
    tight = Settings(
        kb_root=mini_kb,
        db_path=tmp_path / "i.db",
        max_body_bytes=100,
        outline_budget=100,
    )
    out = call(
        conn, ADMIN, "get_doc", tight, basename="crm-库表结构", max_body_bytes=10_000_000
    )
    assert out["body_omitted"] is True


def test_call_dispatches_every_tool_with_settings_attached(indexed_mini, mini_kb, tmp_path):
    """MCP 那条路每次都带 settings，所以每个工具都得受得住它。"""
    from canon.core.config import Settings

    conn, _ = indexed_mini
    settings = Settings(
        kb_root=mini_kb, db_path=tmp_path / "i.db"
    )
    assert call(conn, ADMIN, "search_kb", settings, query="crm")["count"] >= 1
    assert call(conn, ADMIN, "get_doc", settings, basename="crm-库表结构") is not None
