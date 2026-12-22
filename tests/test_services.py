from canon.query.services import docs_for_service, public_services, service_names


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
    rows = docs_for_service(conn, "crm")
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
    assert public_services(conn) == table
    assert public_services(conn, "crm") == [t for t in table if t["name"] == "crm"]
    assert public_services(conn, "没有这个服务") == []
