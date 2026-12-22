import json
import sqlite3

import pytest

from canon.parse.structure import extract_routes, extract_tables, rebuild_structure


def _row(**kw) -> sqlite3.Row:
    """造一个像 doc 行的对象——extract_* 只按列名取值。"""

    class Row(dict):
        def __getitem__(self, key):
            return dict.__getitem__(self, key)

    base = {
        "id": 1,
        "basename": "x",
        "kind": "api",
        "body": "",
        "frontmatter": "{}",
    }
    base.update(kw)
    return Row(base)  # type: ignore[return-value]


def test_extract_routes_reads_method_path_and_name():
    row = _row(
        body="## POST /balance/ib/list — IBBalanceOrderList 【evidence: 源码核实】\n内容\n",
        frontmatter=json.dumps({"route_prefix": "balance", "service": "crm", "controller": "BalanceController"}),
    )
    (route,) = extract_routes(row)
    assert route["method"] == "POST"
    assert route["path"] == "/balance/ib/list"
    assert route["full_path"] == "/balance/balance/ib/list"
    assert route["name"] == "IBBalanceOrderList"
    assert route["service"] == "crm"
    assert route["controller"] == "BalanceController"
    assert route["heading"].startswith("POST /balance/ib/list")


def test_full_path_without_a_prefix_is_the_path_itself():
    row = _row(body="## GET /list — List\n", frontmatter="{}")
    assert extract_routes(row)[0]["full_path"] == "/list"


def test_route_path_parameters_survive():
    row = _row(body="## GET /detail/{orderId} — GetDepositDetailV2　付款详情（现行）\n")
    (route,) = extract_routes(row)
    assert route["path"] == "/detail/{orderId}"
    assert route["name"] == "GetDepositDetailV2"


def test_route_without_a_name_is_still_captured():
    (route,) = extract_routes(_row(body="## DELETE /thing\n"))
    assert route["method"] == "DELETE"
    assert route["name"] is None


@pytest.mark.parametrize(
    "heading",
    [
        "## service CrmSrv",
        "## 表清单",
        "## POSTMAN 用法",
        "## 概述 GET 说明",
        "### POST /nested — 三级标题不算",
    ],
)
def test_non_route_headings_are_not_extracted(heading):
    assert extract_routes(_row(body=f"{heading}\n内容\n")) == []


def test_routes_only_come_from_the_apis_zone():
    row = _row(kind="doc", body="## GET /x — X\n")
    assert extract_routes(row) == []


def test_extract_tables_reads_backticked_level_three_headings():
    row = _row(
        kind="table",
        basename="captcha-库表结构",
        body="## 表结构\n\n### `verification_generate_history`\n\n字段…\n",
        frontmatter=json.dumps({"db": "pro_captcha", "service": "captcha"}),
    )
    (table,) = extract_tables(row)
    assert table["table_name"] == "verification_generate_history"
    assert table["db"] == "pro_captcha"
    assert table["service"] == "captcha"


def test_table_service_falls_back_to_the_filename_prefix():
    row = _row(
        kind="table",
        basename="activitycenter-库表结构",
        body="### `activity`\n",
        frontmatter=json.dumps({"db": "activity_center"}),
    )
    assert extract_tables(row)[0]["service"] == "activitycenter"


@pytest.mark.parametrize(
    "heading",
    ["### 表清单", "### `带 空格`", "## `top_level`", "### `1bad`", "### customers"],
)
def test_non_table_headings_are_not_extracted(heading):
    row = _row(kind="table", body=f"{heading}\n")
    assert extract_tables(row) == []


def test_tables_only_come_from_the_databases_zone():
    assert extract_tables(_row(kind="api", body="### `t`\n")) == []


# ── 落库 ────────────────────────────────────────────────────────


def test_rebuild_populates_both_tables(indexed_mini):
    conn, _ = indexed_mini
    routes = conn.execute("SELECT method, full_path, name FROM api_route ORDER BY line").fetchall()
    assert [(r["method"], r["full_path"], r["name"]) for r in routes] == [
        ("POST", "/customer/customer/list", "CustomerList"),
        ("POST", "/customer/customer/detail", "CustomerDetail"),
        ("GET", "/customer/customer/{id:int}", "GetCustomer"),
    ]
    tables = conn.execute("SELECT table_name, db FROM db_table ORDER BY table_name").fetchall()
    assert [(t["table_name"], t["db"]) for t in tables] == [
        ("customer_tags", "crm_db"),
        ("customers", "crm_db"),
    ]


def test_rebuild_is_idempotent(conn, mini_kb):
    from canon.indexing.indexer import Indexer

    Indexer(conn).full_rebuild(mini_kb)
    before = conn.execute("SELECT count(*) FROM api_route").fetchone()[0]
    Indexer(conn).full_rebuild(mini_kb)
    assert conn.execute("SELECT count(*) FROM api_route").fetchone()[0] == before


def test_rebuild_returns_counts(indexed_mini):
    conn, _ = indexed_mini
    assert rebuild_structure(conn, "public") == (3, 2)


def test_deleting_a_doc_cascades_its_routes(indexed_mini):
    conn, _ = indexed_mini
    conn.execute("DELETE FROM doc WHERE basename = 'crm-Customer'")
    assert conn.execute("SELECT count(*) FROM api_route").fetchone()[0] == 0


def test_controller_route_template_is_resolved_deterministically():
    """`api/[controller]` + DepositController → api/deposit，这是 ASP.NET 的约定。"""
    row = _row(
        body="## GET /list — List\n",
        frontmatter=json.dumps(
            {"route_prefix": "api/[controller]", "controller": "DepositController"}
        ),
    )
    route = extract_routes(row)[0]
    assert route["full_path"] == "/api/deposit/list"
    assert route["path_complete"] == 1
    assert route["route_prefix"] == "api/[controller]"


def test_convention_prefix_is_not_invented():
    """route_prefix 写成 `(convention)`：重建不出来就不重建。"""
    row = _row(
        body="## POST /AccountToAccount — TransferToAccount\n",
        frontmatter=json.dumps(
            {"route_prefix": "(convention)", "controller": "TransferController"}
        ),
    )
    route = extract_routes(row)[0]
    assert route["full_path"] == "/AccountToAccount", "只放相对路径，不拼假前缀"
    assert route["path_complete"] == 0, "必须标出来这不是完整路径"
    assert route["route_prefix"] == "(convention)"


def test_controller_template_without_a_controller_is_incomplete():
    row = _row(body="## GET /x — X\n", frontmatter=json.dumps({"route_prefix": "[controller]"}))
    assert extract_routes(row)[0]["path_complete"] == 0


def test_controller_template_inside_the_path_is_also_resolved():
    """标题本身可能写成 `## GET /[controller]/all`，占位符不能残留到 full_path。"""
    row = _row(
        body="## GET /[controller]/all — All\n",
        frontmatter=json.dumps(
            {"route_prefix": "jobconfig", "controller": "JobConfigController"}
        ),
    )
    route = extract_routes(row)[0]
    assert route["full_path"] == "/jobconfig/jobconfig/all"
    assert "[controller]" not in route["full_path"]


def test_no_extracted_path_keeps_a_template_placeholder(indexed_mini):
    conn, _ = indexed_mini
    rows = conn.execute("SELECT full_path FROM api_route").fetchall()
    assert all("[controller]" not in r["full_path"] for r in rows)


def test_full_path_records_whether_it_is_complete(indexed_mini):
    conn, _ = indexed_mini
    rows = conn.execute("SELECT full_path, path_complete FROM api_route").fetchall()
    assert all(r["path_complete"] == 1 for r in rows)
