import pytest

from canon.identity.access import Viewer, viewer_for
from canon.query.dashboard import top_entities
from canon.query.graph import global_graph, local_graph, related, service_graph
from canon.query.services import docs_for_service, public_services, rebuild_services, service_doc_counts, service_names

ADMIN = viewer_for("boss", ["admin"])
#: 只看得见 open/ 的人
OUTSIDER = Viewer(user_id=None, roles=("reader",), scopes=(("reader", (("open", True),)),))


def test_mini_kb_service_nodes(indexed_mini):
    conn, stats = indexed_mini
    assert set(service_names(conn)) == {"crm", "price-watcher（外部 Go 服务）"}
    assert stats.services == 2


def test_profile_doc_is_linked_for_services_with_a_dossier(indexed_mini):
    conn, _ = indexed_mini
    row = conn.execute(
        "SELECT s.external, d.path FROM service s LEFT JOIN doc d ON d.id = s.profile_doc "
        "WHERE s.name = 'crm'"
    ).fetchone()
    assert row["external"] == 0
    assert row["path"] == "llm/services/crm.md"


def test_service_without_a_dossier_is_marked_external(indexed_mini):
    conn, _ = indexed_mini
    row = conn.execute(
        "SELECT external, profile_doc FROM service WHERE name LIKE 'price-watcher%'"
    ).fetchone()
    assert row["external"] == 1
    assert row["profile_doc"] is None


def test_domain_comes_from_the_dossier_frontmatter(indexed_mini):
    conn, _ = indexed_mini
    assert conn.execute("SELECT domain FROM service WHERE name='crm'").fetchone()[0] == "platform"


def test_all_four_derivations_are_produced(indexed_mini):
    conn, _ = indexed_mini
    got = {
        (r["derivation"], r["path"])
        for r in conn.execute(
            "SELECT e.derivation, d.path FROM service_edge e JOIN doc d ON d.id = e.doc "
            "WHERE e.service = 'crm'"
        )
    }
    assert ("frontmatter", "llm/services/crm.md") in got
    assert ("frontmatter", "program/apis/crm/crm-Customer.md") in got
    assert ("directory", "program/apis/crm/crm-Customer.md") in got
    assert ("directory", "business_documentation/platform/crm/crm-业务与数据流转.md") not in got, "没写 by_service 的分区，目录名不当服务名"
    assert ("filename_prefix", "program/databases/crm-库表结构.md") in got
    assert (
        "profile_sources",
        "business_documentation/platform/crm/crm-业务与数据流转.md",
    ) in got


def test_no_edge_is_invented_from_prose(indexed_mini):
    """crm-管理端界面地图 正文提到 crm，但既无 frontmatter 也不在 crm 目录下，不该有边。"""
    conn, _ = indexed_mini
    n = conn.execute(
        "SELECT count(*) FROM service_edge e JOIN doc d ON d.id = e.doc "
        "WHERE d.basename = 'crm-管理端界面地图'"
    ).fetchone()[0]
    assert n == 0


def test_pending_sources_do_not_create_edges(indexed_mini):
    """llm/services/crm.md 的 sources.pending 列了 crm-库表结构，不能算 profile_sources 边。"""
    conn, _ = indexed_mini
    n = conn.execute(
        "SELECT count(*) FROM service_edge e JOIN doc d ON d.id = e.doc "
        "WHERE e.derivation = 'profile_sources' AND d.basename = 'crm-库表结构'"
    ).fetchone()[0]
    assert n == 0


def test_docs_for_service_groups_by_zone(indexed_mini):
    conn, _ = indexed_mini
    rows = docs_for_service(conn, "crm", viewer=ADMIN)
    zones = [r["zone"] for r in rows]
    assert zones == sorted(zones)
    assert {r["path"] for r in rows} == {
        "business_documentation/platform/crm/crm-业务与数据流转.md",
        "program/apis/crm/crm-Customer.md",
        "program/databases/crm-库表结构.md",
        "llm/services/crm.md",
    }


def test_public_services_is_the_service_table_when_the_index_is_clean(indexed_mini):
    """库干净时，public_services 与直接读 service 表逐字段相同——只有旧行还在时两者才有区别。"""
    conn, _ = indexed_mini
    table = [
        {
            "name": r["name"],
            "domain": r["domain"],
            "external": bool(r["external"]),
            "profile_doc": r["profile_doc"],
            "profile": r["profile"],
        }
        for r in conn.execute(
            "SELECT s.name, s.domain, s.external, s.profile_doc, d.basename AS profile "
            "FROM service s LEFT JOIN doc d ON d.id = s.profile_doc ORDER BY s.name"
        )
    ]
    assert [t["name"] for t in table] == sorted(service_names(conn))
    assert {t["external"] for t in table} == {False, True}  # 有档案的 crm 与外部服务都在
    assert public_services(conn, viewer=ADMIN) == table
    assert public_services(conn, "crm", viewer=ADMIN) == [t for t in table if t["name"] == "crm"]
    assert public_services(conn, "没有这个服务", viewer=ADMIN) == []


def test_a_dossier_nobody_mentions_still_counts_as_a_service(conn, tmp_path):
    """档案没写 ``service``、也没有别的文档提到它：一条边都没有，但看得见档案就看得见这个服务。"""
    from canon.indexing.indexer import Indexer

    kb = tmp_path / "kb"
    (kb / "svc").mkdir(parents=True)
    (kb / "canon.toml").write_text(
        'version = 1\n[[section]]\npath = "svc"\nlabel = "档案"\nkind = "service"\n', encoding="utf-8"
    )
    (kb / "svc" / "孤零零.md").write_text("# 档案\n", encoding="utf-8")
    Indexer(conn).full_rebuild(kb)
    assert conn.execute("SELECT count(*) FROM service_edge").fetchone()[0] == 0
    assert [s["name"] for s in public_services(conn, viewer=ADMIN)] == ["孤零零"]


@pytest.fixture
def pay(conn, tmp_path):
    """服务 pay：open/ 里甲、丙自己写着它；乙只被 secret/ 里那份档案的 ``sources`` 点到，丙两样都占。
    返回连接和「文件名 → 文档 id」。"""
    from canon.indexing.indexer import Indexer

    kb = tmp_path / "kb"
    files = {
        "canon.toml": 'version = 1\n[[section]]\npath = "secret"\nlabel = "档案"\nkind = "service"\n',
        "open/甲.md": "---\nservice: pay\n---\n\n# 甲\n\n[[乙]] [[丙]]\n",
        "open/乙.md": "# 乙\n",
        "open/丙.md": "---\nservice: pay\n---\n\n# 丙\n",
        "secret/pay.md": "---\nsources: [乙, 丙]\n---\n\n# 档案\n",
    }
    for path, text in files.items():
        (kb / path).parent.mkdir(parents=True, exist_ok=True)
        (kb / path).write_text(text, encoding="utf-8")
    Indexer(conn).full_rebuild(kb)
    return conn, {r["basename"]: r["id"] for r in conn.execute("SELECT id, basename FROM doc")}


@pytest.mark.parametrize("sees_the_dossier", [True, False])
def test_sources_of_a_hidden_dossier_link_nothing(pay, sees_the_dossier):
    """「pay 名下有乙」只写在档案里：看不见档案的人，哪个出口都不能把乙算到 pay 名下。"""
    conn, ids = pay
    viewer = ADMIN if sees_the_dossier else OUTSIDER
    own = {("甲", "frontmatter"), ("丙", "frontmatter")}
    listed = {("乙", "profile_sources"), ("丙", "profile_sources")} if sees_the_dossier else set()
    members = {name for name, _ in own | listed}

    assert {d["basename"] for d in docs_for_service(conn, "pay", viewer=viewer)} == members
    assert service_doc_counts(conn, viewer=viewer) == {"pay": len(members)}
    assert top_entities(conn, viewer=viewer)["service"] == [{"name": "pay", "count": len(members)}]
    for name in ("甲", "乙", "丙"):
        siblings = {d["basename"] for d in related(conn, ids[name], viewer=viewer)["siblings"]}
        assert siblings == (members - {name} if name in members else set()), name

    names = {f"doc:{i}": name for name, i in ids.items()}
    for graph in (
        service_graph(conn, "pay", viewer=viewer),
        global_graph(conn, viewer=viewer, service_hubs=True),
        local_graph(conn, ids["甲"], viewer=viewer),
    ):
        assert {n.label for n in graph.nodes} >= {"pay", *members}
        assert {(names[e.target], e.derivation) for e in graph.edges if e.kind == "service"} == own | listed


@pytest.mark.parametrize("services", ["一个", "很多"])
@pytest.mark.parametrize(
    "ask",
    [
        lambda conn, last: related(conn, last, viewer=OUTSIDER),
        lambda conn, last: global_graph(conn, viewer=OUTSIDER, service_hubs=True),
        lambda conn, last: top_entities(conn, viewer=OUTSIDER),
        lambda conn, last: public_services(conn, viewer=OUTSIDER),
    ],
    ids=["related", "global_graph", "top_entities", "public_services"],
)
def test_the_cost_does_not_grow_with_the_square_of_the_library(conn, ask, services):
    """文档翻倍，活也只该翻倍，不管它们归一个服务还是各归各的。数 SQLite 走的步数，不掐表。"""

    def steps(n):
        conn.execute("DELETE FROM doc")
        conn.executemany(
            "INSERT INTO doc (id, path, basename, title, zone, dir, service, body) VALUES (?,?,?,?,?,?,?,'')",
            # 一半在看不见的目录里，id 在前：挨个找看得见的那篇时，得先把它们走完
            [
                (i, f"{d}/{i}.md", str(i), str(i), d, d, "pay" if services == "一个" else f"s{i}")
                for i, d in enumerate(["secret"] * n + ["open"] * n, start=1)
            ],
        )
        rebuild_services(conn)
        ticks = []
        conn.set_progress_handler(lambda: ticks.append(1), 100)
        try:
            ask(conn, 2 * n)
        finally:
            conn.set_progress_handler(None, 0)
        return len(ticks)

    assert steps(400) < 3 * steps(200)
