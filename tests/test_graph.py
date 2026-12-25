import pytest

from canon.identity.access import viewer_for
from canon.query.graph import (
    doc_node_id,
    global_graph,
    local_graph,
    related,
    service_graph,
    service_node_id,
)

ADMIN = viewer_for(None, ["admin"])
PRODUCT = viewer_for(None, ["product"])


def _id(conn, basename):
    return conn.execute("SELECT id FROM doc WHERE basename = ?", (basename,)).fetchone()["id"]


def test_local_graph_centres_on_the_document(indexed_mini):
    conn, _ = indexed_mini
    g = local_graph(conn, _id(conn, "crm-业务与数据流转"), viewer=ADMIN, depth=1)
    focus = [n for n in g.nodes if n.focus]
    assert len(focus) == 1
    assert focus[0].label == "crm 业务与数据流转"
    assert focus[0].href == "/doc/crm-业务与数据流转"


def test_local_graph_walks_both_directions(indexed_mini):
    conn, _ = indexed_mini
    g = local_graph(conn, _id(conn, "crm-业务与数据流转"), viewer=ADMIN, depth=1)
    labels = {n.label for n in g.nodes}
    assert "crm 库表结构" in labels, "出链邻居"
    assert "示例 PRD" in labels, "反链邻居"


def test_local_graph_depth_limits_the_neighbourhood(indexed_mini):
    conn, _ = indexed_mini
    centre = _id(conn, "crm-管理端界面地图")
    one = local_graph(conn, centre, viewer=ADMIN, depth=1)
    two = local_graph(conn, centre, viewer=ADMIN, depth=2)
    assert len(one.nodes) < len(two.nodes)
    assert local_graph(conn, centre, viewer=ADMIN, depth=0).nodes == [
        n for n in one.nodes if n.focus
    ]


def test_local_graph_of_an_invisible_document_is_empty(indexed_mini):
    conn, _ = indexed_mini
    g = local_graph(conn, _id(conn, "crm-库表结构"), viewer=PRODUCT)
    assert g.nodes == [] and g.edges == []


def test_edges_never_reference_a_node_outside_the_graph(indexed_mini):
    """核心不变量：任何一端不在节点集里的边必须已被丢弃。"""
    conn, _ = indexed_mini
    for viewer in (ADMIN, PRODUCT, viewer_for(None, ["dev"])):
        for g in (
            local_graph(conn, _id(conn, "crm-业务与数据流转"), viewer=viewer, depth=3),
            global_graph(conn, viewer=viewer),
            service_graph(conn, "crm", viewer=viewer),
        ):
            ids = {n.id for n in g.nodes}
            for e in g.edges:
                assert e.source in ids, f"{e} 的源端不在节点集里"
                assert e.target in ids, f"{e} 的目标端不在节点集里"


def test_invisible_neighbour_leaves_no_node_and_no_placeholder_edge(indexed_mini):
    """crm-业务与数据流转 链到 crm-库表结构；product 看不见后者。

    图里既不能有那个节点，也不能有指向它的边——灰色占位就是存在性泄露。
    """
    conn, _ = indexed_mini
    target = doc_node_id(_id(conn, "crm-库表结构"))
    g = local_graph(conn, _id(conn, "crm-业务与数据流转"), viewer=PRODUCT, depth=2)
    assert target not in {n.id for n in g.nodes}
    assert all(target not in (e.source, e.target) for e in g.edges)


def test_service_graph_hubs_the_service(indexed_mini):
    conn, _ = indexed_mini
    g = service_graph(conn, "crm", viewer=ADMIN)
    hub = [n for n in g.nodes if n.kind == "service"]
    assert len(hub) == 1
    assert hub[0].id == service_node_id("crm")
    assert hub[0].focus is True
    members = {n.label for n in g.nodes if n.kind == "doc"}
    assert "crm 库表结构" in members
    assert "crm 服务档案" in members


def test_service_graph_edges_carry_their_derivation(indexed_mini):
    conn, _ = indexed_mini
    g = service_graph(conn, "crm", viewer=ADMIN)
    derivations = {e.derivation for e in g.edges if e.kind == "service"}
    assert derivations <= {"frontmatter", "directory", "filename_prefix", "profile_sources"}
    assert "filename_prefix" in derivations


def test_service_graph_is_clipped_by_visibility(indexed_mini):
    conn, _ = indexed_mini
    g = service_graph(conn, "crm", viewer=PRODUCT)
    labels = {n.label for n in g.nodes}
    assert "crm 库表结构" not in labels
    assert "crm 服务档案" not in labels


def test_unknown_service_graph_is_empty(indexed_mini):
    conn, _ = indexed_mini
    assert service_graph(conn, "不存在的服务", viewer=ADMIN).nodes == []


def test_global_graph_has_every_visible_document(indexed_mini):
    conn, _ = indexed_mini
    g = global_graph(conn, viewer=ADMIN)
    assert len(g.nodes) == 9
    assert g.truncated is False


def _dir_of(conn, label: str) -> str:
    """按 label（basename 或标题）反查该文档所在目录。查不到当根级看。"""
    row = conn.execute(
        "SELECT dir FROM doc WHERE basename = ? OR title = ?", (label, label)
    ).fetchone()
    return row["dir"] if row else "."


def test_global_graph_is_filtered_by_role(indexed_mini):
    conn, _ = indexed_mini
    g = global_graph(conn, viewer=PRODUCT)
    zones = {n.zone for n in g.nodes}
    assert "program/databases" not in zones
    assert all(PRODUCT.can_see_dir(_dir_of(conn, n.label)) for n in g.nodes)


def test_global_graph_truncates_and_says_so(indexed_mini):
    conn, _ = indexed_mini
    g = global_graph(conn, viewer=ADMIN, limit=3)
    assert len(g.nodes) == 3
    assert g.truncated is True


def test_graph_as_dict_is_cytoscape_shaped(indexed_mini):
    conn, _ = indexed_mini
    d = global_graph(conn, viewer=ADMIN).as_dict()
    assert set(d) == {"elements", "counts", "truncated"}
    assert set(d["elements"]) == {"nodes", "edges"}
    assert set(d["elements"]["nodes"][0]["data"]) == {
        "id",
        "label",
        "kind",
        "zone",
        "href",
        "focus",
    }
    if d["elements"]["edges"]:
        assert set(d["elements"]["edges"][0]["data"]) == {
            "id",
            "source",
            "target",
            "kind",
            "derivation",
        }


def test_related_splits_outgoing_backlinks_and_siblings(indexed_mini):
    conn, _ = indexed_mini
    rel = related(conn, _id(conn, "crm-业务与数据流转"), viewer=ADMIN)
    assert {r["basename"] for r in rel["outgoing"]} == {
        "crm-库表结构",
        "crm-管理端界面地图",
    }
    assert {r["basename"] for r in rel["backlinks"]} == {"crm-库表结构", "REQ-1-示例-PRD"}
    assert "crm" in {r["basename"] for r in rel["siblings"]}


def test_related_of_an_invisible_document_is_empty(indexed_mini):
    conn, _ = indexed_mini
    rel = related(conn, _id(conn, "crm-库表结构"), viewer=PRODUCT)
    assert rel == {"outgoing": [], "backlinks": [], "siblings": []}


def test_related_hides_invisible_neighbours(indexed_mini):
    conn, _ = indexed_mini
    rel = related(conn, _id(conn, "crm-业务与数据流转"), viewer=PRODUCT)
    assert all(r["basename"] != "crm-库表结构" for r in rel["outgoing"])
    assert all(
        PRODUCT.can_see_dir(_dir_of(conn, r["basename"]))
        for group in rel.values()
        for r in group
    )


@pytest.mark.parametrize("role", ["admin", "dev", "qa", "product", "ops"])
def test_no_graph_ever_exposes_a_zone_the_role_cannot_see(indexed_mini, role):
    conn, _ = indexed_mini
    viewer = viewer_for(None, [role])
    for g in (
        global_graph(conn, viewer=viewer),
        service_graph(conn, "crm", viewer=viewer),
        local_graph(conn, _id(conn, "crm-业务与数据流转"), viewer=viewer, depth=3),
    ):
        for n in g.nodes:
            if n.kind == "doc":
                assert viewer.can_see_dir(_dir_of(conn, n.label))


# ── 全局图的服务枢纽 ────────────────────────────────────────────


def test_service_hubs_are_stars_not_cliques(indexed_mini):
    """同服务两两相连是 O(n²)：真实库一个 200 篇的服务就是两万条边。"""
    from canon.identity.access import SINGLE_USER_VIEWER
    from canon.query.graph import global_graph

    conn, _ = indexed_mini
    plain = global_graph(conn, viewer=SINGLE_USER_VIEWER)
    withhubs = global_graph(conn, viewer=SINGLE_USER_VIEWER, service_hubs=True)

    hubs = [n for n in withhubs.nodes if n.kind == "service"]
    assert hubs, "该有服务枢纽节点"
    assert all(n.href.startswith("/service/") for n in hubs)

    service_edges = [e for e in withhubs.edges if e.kind == "service"]
    hub_ids = {n.id for n in hubs}
    # 每条服务边必有一端是枢纽——否则就是退回两两相连了
    assert all(e.source in hub_ids for e in service_edges)
    # 链接边一条不少
    assert len([e for e in plain.edges if e.kind == "link"]) == len(
        [e for e in withhubs.edges if e.kind == "link"]
    )


def test_service_hubs_only_list_services_with_visible_docs(indexed_mini):
    """一个服务全是你看不见的文档，它对你就不存在。"""
    from canon.identity.access import viewer_for
    from canon.query.graph import global_graph

    conn, _ = indexed_mini
    admin = global_graph(conn, viewer=viewer_for("a", ["admin"]), service_hubs=True)
    product = global_graph(conn, viewer=viewer_for("p", ["product"]), service_hubs=True)
    seen = {n.label for n in product.nodes if n.kind == "service"}
    everything = {n.label for n in admin.nodes if n.kind == "service"}
    assert seen <= everything
    # product 看不到的文档不该以任何形式出现在边里
    ids = {n.id for n in product.nodes}
    assert all(e.source in ids and e.target in ids for e in product.edges)


def test_single_direction_links_still_draw_an_edge(conn, tmp_path):
    """连线不要求双向：A 里写了 [[B]]，B 没回链，照样连。"""
    from canon.identity.access import SINGLE_USER_VIEWER
    from canon.query.graph import global_graph
    from canon.indexing.indexer import Indexer

    kb = tmp_path / "kb"
    (kb / "llm" / "services").mkdir(parents=True)
    head = "---\nupdated: 2026-08-28\n---\n\n"
    (kb / "llm" / "services" / "a.md").write_text(head + "见 [[b]]\n", encoding="utf-8")
    (kb / "llm" / "services" / "b.md").write_text(head + "什么都不链\n", encoding="utf-8")
    Indexer(conn).full_rebuild(kb, commit_sha="x")

    graph = global_graph(conn, viewer=SINGLE_USER_VIEWER)
    links = [e for e in graph.edges if e.kind == "link"]
    assert len(links) == 1, "单向链接就该有一条边"


# ── 局部图的规模 ────────────────────────────────────────────────


@pytest.fixture
def star(conn, tmp_path):
    """一篇目录页链到 30 篇，它们都写着同一个 service；第 15 篇被另外 3 篇多链了几次，另有一篇只链着第 1 篇。"""
    from synonym_helpers import make_kb, reindex

    docs = {f"docs/d{i:02}.md": f"---\nservice: pay\n---\n# d{i:02}\n" for i in range(30)}
    docs["docs/hub.md"] = "# hub\n\n" + " ".join(f"[[d{i:02}]]" for i in range(30))
    for i in (5, 6, 7):
        docs[f"docs/d{i:02}.md"] += "\n[[d15]]\n"
    docs["docs/far.md"] = "---\nservice: solo\n---\n# far\n\n[[d01]]\n"
    reindex(conn, make_kb(tmp_path, docs))
    return conn


def test_local_graph_draws_a_shared_service_as_a_star(star):
    g = local_graph(star, _id(star, "d01"), viewer=ADMIN)
    service = [e for e in g.edges if e.kind == "service"]
    assert {e.source for e in service} == {service_node_id("pay")} and len(service) == 30, "30 篇连一个枢纽，不是两两相连"
    assert service_node_id("solo") not in {n.id for n in g.nodes}, "只有一篇的服务连不起谁，不画"
    assert g.truncated is False


def test_local_graph_keeps_the_nearest_and_best_connected_when_it_is_too_big(star):
    g = local_graph(star, _id(star, "hub"), viewer=ADMIN, limit=5)
    labels = {n.label for n in g.nodes if n.kind == "doc"}
    assert g.truncated is True and len(labels) == 5
    assert {"hub", "d15"} <= labels and "far" not in labels, "近的在前，同样近的看谁的链接多"


def test_local_graph_full_after_the_first_hop_still_says_truncated(star):
    whole = local_graph(star, _id(star, "hub"), viewer=ADMIN)
    docs = [n for n in whole.nodes if n.kind == "doc"]
    assert len(docs) == 32 and whole.truncated is False
    assert local_graph(star, _id(star, "hub"), viewer=ADMIN, limit=31).truncated is True
    assert local_graph(star, _id(star, "hub"), viewer=ADMIN, limit=32).truncated is False


def test_graphs_do_not_name_a_service_through_a_profile_the_viewer_cannot_see(conn, tmp_path):
    """服务名写在档案上、这篇只是被档案列为来源：看不见档案的人，也不该从图里看到这个名字。"""
    from canon.identity.access import Viewer
    from synonym_helpers import make_kb, reindex

    docs = {
        "secret/hush.md": "---\nkind: service\nsources: [a, b]\n---\n# hush\n",
        "open/a.md": "# a\n\n[[b]]\n",
        "open/b.md": "# b\n",
    }
    reindex(conn, make_kb(tmp_path, docs))
    outsider = Viewer(user_id=None, roles=("r",), scopes=(("r", (("open", True),)),))
    for viewer, seen in ((ADMIN, True), (outsider, False)):
        for g in (
            local_graph(conn, _id(conn, "a"), viewer=viewer),
            global_graph(conn, viewer=viewer, service_hubs=True),
            service_graph(conn, "hush", viewer=viewer),
        ):
            assert (service_node_id("hush") in {n.id for n in g.nodes}) is seen
        assert bool(related(conn, _id(conn, "a"), viewer=viewer)["siblings"]) is seen
