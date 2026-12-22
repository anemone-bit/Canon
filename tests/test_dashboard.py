"""首页看板聚合。**每个函数都必须有一条可见范围收口的测试**。"""

from __future__ import annotations

import datetime
import json

import pytest

from canon.identity.access import Viewer
from canon.parse.tags import rebuild_tags
from canon.parse.terms import rebuild_terms
from canon.query.dashboard import (
    activity_timeline,
    overview,
    tag_distribution,
    term_cloud,
    top_entities,
    week_start,
)

ADMIN = Viewer(user_id=None, roles=("admin",), scopes=(("admin", (("*", True),)),))
#: 只看得见 llm/ 一棵子树的人。看板里任何一块都不许漏出别处的内容。
NARROW = Viewer(user_id=None, roles=("reader",), scopes=(("reader", (("llm", True),)),))
BLIND = Viewer(user_id=None, roles=("reader",), scopes=(("reader", ()),))


@pytest.fixture
def board(indexed_mini):
    """索引好、并且把两张派生表也建好的连接。"""
    conn, _ = indexed_mini
    conn.execute(
        "UPDATE doc SET frontmatter = ? WHERE path = ?",
        (json.dumps({"tags": ["team/crm"]}), "llm/services/crm.md"),
    )
    conn.execute(
        "UPDATE doc SET frontmatter = ? WHERE path = ?",
        (json.dumps({"tags": ["team/prd"]}), "requirements/PRD/REQ-1-示例-PRD.md"),
    )
    rebuild_tags(conn, "public")
    rebuild_terms(conn, "public")
    return conn


def test_week_start_snaps_to_monday():
    assert week_start("2026-08-31T10:00:00+00:00") == "2026-08-31"   # 周一
    assert week_start("2026-09-06T23:59:59+00:00") == "2026-08-31"   # 周日
    assert week_start("2026-09-07") == "2026-09-07"


def test_overview_counts_everything(board):
    got = overview(board, viewer=ADMIN)
    assert set(got) == {"docs", "services", "routes", "tables", "links", "tags"}
    assert got["docs"] > 0
    assert got["tags"] == 2


def test_overview_respects_scope(board):
    wide = overview(board, viewer=ADMIN)
    narrow = overview(board, viewer=NARROW)
    assert narrow["docs"] < wide["docs"]
    assert narrow["tags"] == 1, "只看得见 llm/ 的人只该数到 llm 下那一个标签"
    assert overview(board, viewer=BLIND) == dict.fromkeys(
        ("docs", "services", "routes", "tables", "links", "tags"), 0
    )


def test_term_cloud_returns_weighted_terms(board):
    cloud = term_cloud(board, viewer=ADMIN, limit=10)
    assert cloud and set(cloud[0]) == {"term", "weight"}
    assert cloud == sorted(cloud, key=lambda x: -x["weight"])


def test_term_cloud_respects_scope(board):
    """词云是最容易漏东西的一块：只看得见 llm/ 的人不该看到别处目录的词。

    真正泄漏时漏进来的词未必躲得过下面这条差集断言——它的检测窗口被两个它不
    控制的过滤器夹窄了：对 NARROW，df 上限 ``ceiling = max(1, docs * 0.5)`` 在
    这份夹具里恒为 1（NARROW 只看得见 1 篇），高权重的泄漏词往往 ``docs >= 2``
    会被直接挡掉；剩下的低权重词又可能排不进 ``limit=200`` 的切片。所以这里另
    外插一条确定性的哨兵词，``docs=1`` 保证过 ceiling、``n=9999`` 保证排进
    limit，过滤只要失效就必然被抓到——不依赖夹具本身的词频分布。
    """
    outside = {
        r["term"]
        for r in board.execute("SELECT term FROM dir_term WHERE dir NOT LIKE 'llm%'")
    }
    inside = {
        r["term"] for r in board.execute("SELECT term FROM dir_term WHERE dir LIKE 'llm%'")
    }
    assert outside - inside, "夹具本身要有 llm/ 之外的词，否则这条测试是空的"
    leaked = {t["term"] for t in term_cloud(board, viewer=NARROW, limit=200)} - inside
    assert not leaked, f"漏出了看不见的目录里的词：{sorted(leaked)[:5]}"

    board.execute(
        "INSERT INTO dir_term (dir, visibility, zone, term, n, docs) VALUES "
        "('requirements/PRD', 'public', 'requirements', 'zzz_越界哨兵', 9999, 1)"
    )
    narrow_terms = {t["term"] for t in term_cloud(board, viewer=NARROW, limit=200)}
    assert narrow_terms, "NARROW 的词云不该是空的，否则上面的差集断言是空转"
    assert "zzz_越界哨兵" in {
        t["term"] for t in term_cloud(board, viewer=ADMIN, limit=200)
    }, "哨兵词本身要能被 ADMIN 看到，否则这条测试测的不是可见范围"
    assert "zzz_越界哨兵" not in narrow_terms, "越界目录的哨兵词不该出现在 NARROW 的词云里"

    assert term_cloud(board, viewer=BLIND) == []


def test_term_cloud_merges_case_variants_across_directories(board):
    """dir_term 只保证目录内部大小写归并，不同目录可能选了不同的
    书写形式（如 CRM / crm）。term_cloud 跨目录聚合
    时必须按 ``lower(term)`` 再归并一次，否则同一个词会在词云里裂成两块。
    """
    board.execute("DELETE FROM dir_term WHERE lower(term) = 'crm'")
    board.execute(
        "INSERT INTO dir_term (dir, visibility, zone, term, n, docs) VALUES "
        "('llm/services', 'public', 'llm', 'CRM', 30, 1), "
        "('business_documentation/platform/crm', 'public', 'business_documentation', "
        "'crm', 50, 1)"
    )
    cloud = term_cloud(board, viewer=ADMIN, limit=200)
    rows = [c for c in cloud if c["term"].lower() == "crm"]
    assert len(rows) == 1, "同一个词在两个目录里写法不同，跨目录聚合应合并成一行"
    assert rows[0]["weight"] == 80, "权重应是两边 n 之和"
    assert rows[0]["term"] == "crm", "展示形式取该词各书写形式里加权最高的那个"


def test_tag_distribution_splits_zones_and_tags(board):
    got = tag_distribution(board, viewer=ADMIN)
    assert {z["name"] for z in got["zones"]}
    assert {t["name"] for t in got["tags"]} == {"team/crm", "team/prd"}


def test_tag_distribution_respects_scope(board):
    got = tag_distribution(board, viewer=NARROW)
    assert {t["name"] for t in got["tags"]} == {"team/crm"}
    assert {z["name"] for z in got["zones"]} == {"llm/services"}
    assert tag_distribution(board, viewer=BLIND) == {"zones": [], "tags": []}


def test_tag_distribution_folds_the_tail_into_other(board):
    got = tag_distribution(board, viewer=ADMIN, limit=1)
    assert got["tags"][-1]["name"] == "其他"
    assert len(got["tags"]) == 2


def test_top_entities_uses_deterministic_sources_only(board):
    got = top_entities(board, viewer=ADMIN)
    assert set(got) == {"service", "route", "table"}
    assert any(e["name"] == "crm" for e in got["service"])
    assert all(e["name"].startswith("/") for e in got["route"]), "接口按一级路径段聚合"


def test_top_entities_respects_scope(board):
    narrow = top_entities(board, viewer=NARROW)
    assert {e["name"] for e in narrow["service"]} == {"crm"}, "llm/services 下的 crm 服务档案该看得见，别的服务不该混进来"
    assert narrow["route"] == [], "接口文档在 program/apis 下，llm/ 的人看不到任何接口"
    assert narrow["table"] == [], "库表文档在 program/databases 下，llm/ 的人看不到"
    assert top_entities(board, viewer=BLIND) == {"service": [], "route": [], "table": []}


def test_activity_timeline_buckets_by_week(board):
    board.execute(
        "UPDATE doc SET created_at = '2026-08-25T00:00:00+00:00', "
        "git_updated_at = '2026-08-31T00:00:00+00:00'"
    )
    rows = activity_timeline(
        board, viewer=ADMIN, weeks=4, today=datetime.date(2026, 9, 2)
    )
    assert len(rows) == 4
    assert [r["week"] for r in rows] == sorted(r["week"] for r in rows)
    added = {r["week"]: r["added"] for r in rows}
    changed = {r["week"]: r["changed"] for r in rows}
    assert added["2026-08-24"] > 0
    assert changed["2026-08-31"] > 0
    assert changed["2026-08-24"] == 0, "新增那一周不该同时再记一次改动"


def test_activity_timeline_respects_scope(board):
    """「变小了」不等于「不含越界」——过滤只生效一半，总数照样会变小、测试照样绿。
    把新增与改动分别钉进同一周，精确断言 narrow 的桶总和恰好等于它能看到的文档数
    （口径与 ``overview`` 共用同一个 ``scope_clause``，两边应该互相印证）：多一篇
    就是漏了越界目录，少一篇就是把看得见的文档误滤掉了。
    """
    board.execute(
        "UPDATE doc SET created_at = '2026-08-25T00:00:00+00:00', "
        "git_updated_at = '2026-08-31T00:00:00+00:00'"
    )
    narrow_docs = overview(board, viewer=NARROW)["docs"]
    wide_docs = overview(board, viewer=ADMIN)["docs"]
    assert 0 < narrow_docs < wide_docs, "夹具要有 llm/ 之外的文档，否则这条测试测不出漏出"

    wide = activity_timeline(board, viewer=ADMIN, weeks=4, today=datetime.date(2026, 9, 2))
    narrow = activity_timeline(board, viewer=NARROW, weeks=4, today=datetime.date(2026, 9, 2))

    assert sum(r["added"] for r in narrow) == narrow_docs, "不含越界目录：新增总数必须恰好等于 narrow 能看到的文档数"
    assert sum(r["changed"] for r in narrow) == narrow_docs, "不含越界目录：改动总数必须恰好等于 narrow 能看到的文档数"
    assert sum(r["added"] for r in wide) == wide_docs
    assert activity_timeline(board, viewer=BLIND) == []


def test_activity_timeline_tolerates_malformed_timestamps(board):
    """看板是九块聚合挤在一个请求里，一块崩了不该拖累其余八块渲染。一行脏
    ``created_at``（git 历史里没有的文件走 mtime 兜底，格式本就不保证同源）不该让整个首页 500——``week_start`` 本身保持严格
    （有自己的单测），脏数据在 ``activity_timeline`` 这一层被挡住、跳过即可。
    """
    ids = [r["id"] for r in board.execute("SELECT id FROM doc ORDER BY id")]
    bad_id, good_id = ids[0], ids[1]
    board.execute(
        "UPDATE doc SET created_at = '2026/08/25', git_updated_at = '2026/08/25' WHERE id = ?",
        (bad_id,),
    )
    board.execute(
        "UPDATE doc SET created_at = '2026-08-25T00:00:00+00:00', "
        "git_updated_at = '2026-08-25T00:00:00+00:00' WHERE id = ?",
        (good_id,),
    )
    rows = activity_timeline(board, viewer=ADMIN, weeks=4, today=datetime.date(2026, 9, 2))
    assert len(rows) == 4, "格式错的那一行不该让整个函数抛异常"
    added = {r["week"]: r["added"] for r in rows}
    assert added["2026-08-24"] >= 1, "格式对的那一篇该照常计入"
