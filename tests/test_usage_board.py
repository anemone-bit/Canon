"""使用看板的取数（query/usage_board.py）。直接往两张聚合表插行，``today`` 注入。

只读：``board`` 里没有 INSERT / UPDATE / DELETE，也不开事务。
"""

from __future__ import annotations

import dataclasses
import datetime

import pytest

from canon.identity.access import viewer_for
from canon.identity.auth import issue_api_token, list_api_tokens
from canon.identity.users import create_user, set_status
from canon.query import usage_board

TODAY = datetime.date(2026, 11, 12)
ADMIN = viewer_for("boss", ("admin",))


def _use(conn, day, user, channel, what, status="成功", n=1, ms=0):
    conn.execute(
        "INSERT INTO usage_daily (day, user, channel, what, status, n, ms_sum) VALUES (?,?,?,?,?,?,?) "
        "ON CONFLICT (day, user, channel, what, status) DO UPDATE SET n = n + excluded.n, ms_sum = ms_sum + excluded.ms_sum",
        (day, user, channel, what, status, n, ms),
    )


def _doc_use(conn, day, basename, channel, n=1):
    conn.execute(
        "INSERT INTO usage_doc_daily (day, basename, channel, n) VALUES (?,?,?,?) "
        "ON CONFLICT (day, basename, channel) DO UPDATE SET n = n + excluded.n",
        (day, basename, channel, n),
    )


def _user(conn, name, roles=("dev",), display_name=""):
    create_user(conn, name, "pw-123456", roles=list(roles), display_name=display_name, created_by="test")


def _day(offset: int) -> str:
    return (TODAY - datetime.timedelta(days=offset)).isoformat()


def _board(conn, days=30, viewer=ADMIN):
    return usage_board.board(conn, viewer, days=days, today=TODAY)


def test_empty_tables_give_an_empty_but_complete_board(conn):
    out = _board(conn, days=7)
    assert out == {
        "days": 7,
        "since": "2026-11-06",
        "until": "2026-11-12",
        "tracking_since": None,
        "totals": {"active_users": 0, "calls": 0, "refused": 0, "failed": 0, "unauthenticated": 0, "asks": 0},
        "channels": [],
        "daily": [{"day": _day(i), "by_channel": {}} for i in range(6, -1, -1)],
        "users": [],
        "tools": [],
        "docs": [],
    }


def test_only_the_three_ranges_are_allowed(conn):
    assert usage_board.RANGES == (7, 30, 90)
    for days in (0, 1, 8, 31, 365, -7):
        with pytest.raises(usage_board.BadRange) as exc:
            _board(conn, days=days)
        assert "7" in str(exc.value) and "30" in str(exc.value) and "90" in str(exc.value)
    for days in usage_board.RANGES:
        assert _board(conn, days=days)["days"] == days


def test_zero_activity_users_are_listed(conn):
    _user(conn, "amy", ["dev"], display_name="艾米")
    _user(conn, "bob", ["qa", "dev"])
    _use(conn, _day(1), "amy", "网页", "读文档", n=4)
    _use(conn, _day(2), "amy", "mcp", "search_kb", n=2)

    users = {u["username"]: u for u in _board(conn, days=7)["users"]}
    assert users["amy"] == {
        "username": "amy",
        "display_name": "艾米",
        "roles": ["dev"],
        "status": "active",
        "last_active": _day(1),
        "calls": 6,
        "by_channel": {"网页": 4, "mcp": 2},
        "tokens": 0,
    }
    assert users["bob"] == {
        "username": "bob",
        "display_name": "bob",  # create_user 不给显示名就用用户名
        "roles": ["dev", "qa"],
        "status": "active",
        "last_active": None,
        "calls": 0,
        "by_channel": {},
        "tokens": 0,
    }


def test_users_carry_status_and_only_live_token_counts(conn):
    _user(conn, "amy")
    _user(conn, "bob")
    issue_api_token(conn, "amy", "a1")
    issue_api_token(conn, "amy", "a2", can_write=True)
    issue_api_token(conn, "amy", "a3")
    issue_api_token(conn, "bob", "b1")
    victim = [t for t in list_api_tokens(conn, "amy") if t["name"] == "a3"][0]["token_hash"]
    conn.execute("UPDATE api_token SET revoked = 1 WHERE token_hash = ?", (victim,))
    set_status(conn, "bob", "disabled")  # 停号会连带吊销他的 token

    users = {u["username"]: u for u in _board(conn)["users"]}
    assert users["amy"]["tokens"] == 2
    assert users["bob"]["status"] == "disabled" and users["bob"]["tokens"] == 0


def test_users_sort_by_last_active_then_name_with_never_used_last(conn):
    for name in ("zed", "amy", "cat", "dan", "eve"):
        _user(conn, name)
    _use(conn, _day(5), "zed", "网页", "读文档")
    _use(conn, _day(1), "cat", "网页", "读文档")
    _use(conn, _day(1), "amy", "网页", "读文档")
    # dan、eve 从没用过
    assert [u["username"] for u in _board(conn)["users"]] == ["amy", "cat", "zed", "dan", "eve"]


def test_deleted_users_history_does_not_add_a_row(conn):
    _user(conn, "amy")
    _user(conn, "ghost")
    _use(conn, _day(1), "amy", "网页", "读文档", n=2)
    _use(conn, _day(1), "ghost", "mcp", "search_kb", n=5)
    conn.execute("DELETE FROM user WHERE username = 'ghost'")  # 账号删了，聚合表里的历史还在

    out = _board(conn)
    assert [u["username"] for u in out["users"]] == ["amy"]
    assert out["totals"]["active_users"] == 1, "只数 user 表里的账号"
    assert out["totals"]["calls"] == 7, "调用次数是区间内全部，已删账号的也算"


def test_anonymous_question_mark_counts_as_calls_but_never_as_a_user(conn):
    _user(conn, "amy")
    _use(conn, _day(0), "amy", "网页", "读文档", n=1)
    _use(conn, _day(0), "?", "mcp", "-", status="未认证", n=3)

    out = _board(conn)
    assert [u["username"] for u in out["users"]] == ["amy"]
    assert out["totals"]["active_users"] == 1
    assert out["totals"]["calls"] == 4 and out["totals"]["unauthenticated"] == 3


def test_failed_logins_and_unauthenticated_rows_do_not_make_an_account_look_active(conn):
    """有人拿真实用户名试错密码（登录被拒、git / MCP 未认证）：那个账号不算活跃——
    不进 active_users，不刷新 last_active，calls 与 by_channel 里没有这些。整体口径照旧全算。"""
    _user(conn, "henry", ["admin"])
    _user(conn, "amy")
    _use(conn, _day(1), "henry", "网页", "登录", status="被拒", n=3)  # 密码错
    _use(conn, _day(1), "henry", "网页", "登录", status="被拒", n=1, ms=0)  # 试错太多被锁，同样是 登录 + 被拒
    _use(conn, _day(1), "henry", "git", "拉取", status="未认证", n=2)
    _use(conn, _day(2), "henry", "mcp", "-", status="未认证", n=1)
    _use(conn, _day(1), "amy", "网页", "读文档", n=5)  # 对照：真在用的人

    out = _board(conn, days=7)
    users = {u["username"]: u for u in out["users"]}
    assert users["henry"]["calls"] == 0 and users["henry"]["by_channel"] == {}
    assert users["henry"]["last_active"] is None
    assert users["amy"]["calls"] == 5 and users["amy"]["last_active"] == _day(1)
    assert out["totals"]["active_users"] == 1, "只有 amy"
    # 整体口径、趋势、工具排行照旧把这些都算上
    assert out["totals"]["calls"] == 3 + 1 + 2 + 1 + 5
    assert out["totals"]["refused"] == 4 and out["totals"]["unauthenticated"] == 3
    assert sum(sum(d["by_channel"].values()) for d in out["daily"]) == 12
    assert {(t["channel"], t["what"]): t["n"] for t in out["tools"]} == {
        ("网页", "读文档"): 5,
        ("网页", "登录"): 4,
        ("git", "拉取"): 2,
        ("mcp", "-"): 1,
    }
    assert out["channels"] == ["网页", "mcp", "git"], "渠道清单也是整体口径"


def test_noise_rows_never_move_last_active_but_real_use_does(conn):
    _user(conn, "henry")
    _use(conn, _day(40), "henry", "网页", "登录", n=1)  # 成功的登录是真的用过
    _use(conn, _day(3), "henry", "网页", "读文档", n=1)
    _use(conn, _day(1), "henry", "网页", "登录", status="被拒", n=9)  # 比真实使用更新，但不算
    _use(conn, _day(0), "henry", "git", "拉取", status="未认证", n=9)
    henry = _board(conn, days=7)["users"][0]
    assert henry["last_active"] == _day(3)
    assert henry["calls"] == 1 and henry["by_channel"] == {"网页": 1}
    assert _board(conn, days=7)["totals"]["active_users"] == 1

    # 全部历史里只有试错记录 → 一次也没用过
    _user(conn, "zed")
    _use(conn, _day(200), "zed", "网页", "登录", status="被拒", n=2)
    zed = {u["username"]: u for u in _board(conn, days=90)["users"]}["zed"]
    assert zed["last_active"] is None


def test_other_refusals_and_failures_still_count_for_a_logged_in_person(conn):
    """被拒 / 出错只在「登录」与「未认证」上不算人的活动；已登录的人调工具被拒、出错是他真的在用。"""
    _user(conn, "amy")
    _use(conn, _day(1), "amy", "mcp", "write_kb", status="被拒", n=2)
    _use(conn, _day(1), "amy", "mcp", "get_doc", status="出错", n=1)
    _use(conn, _day(1), "amy", "网页", "登录", status="成功", n=1)
    amy = _board(conn)["users"][0]
    assert amy["calls"] == 4 and amy["last_active"] == _day(1)
    assert _board(conn)["totals"]["active_users"] == 1


def test_totals_and_status_breakdown(conn):
    for name in ("amy", "bob", "cat"):
        _user(conn, name)
    _use(conn, _day(0), "amy", "网页", "读文档", n=10)
    _use(conn, _day(0), "amy", "mcp", "search_kb", n=5)
    _use(conn, _day(1), "amy", "mcp", "search_kb", status="被拒", n=2)
    _use(conn, _day(1), "bob", "mcp", "get_doc", status="出错", n=3)
    _use(conn, _day(2), "bob", "问答", "提问", n=4)
    _use(conn, _day(2), "bob", "问答", "提问", status="出错", n=1)
    _use(conn, _day(3), "?", "mcp", "-", status="未认证", n=7)
    _use(conn, _day(3), "bob", "git", "推送", status="未更新", n=1)  # 别的结果：只进总次数
    _use(conn, _day(40), "cat", "网页", "读文档", n=100)  # 区间外

    assert _board(conn, days=30)["totals"] == {
        "active_users": 2,
        "calls": 10 + 5 + 2 + 3 + 4 + 1 + 7 + 1,
        "refused": 2,
        "failed": 3 + 1,
        "unauthenticated": 7,
        "asks": 4 + 1,
    }
    # 区间换成 90 天，40 天前的那批和 cat 也进来
    wide = _board(conn, days=90)["totals"]
    assert wide["active_users"] == 3 and wide["calls"] == 133


def test_daily_has_every_day_in_range(conn):
    _user(conn, "amy")
    _use(conn, _day(0), "amy", "网页", "读文档", n=3)
    _use(conn, _day(0), "amy", "mcp", "search_kb", n=1)
    _use(conn, _day(2), "amy", "网页", "搜索", n=2)
    _use(conn, _day(7), "amy", "网页", "搜索", n=99)  # 第 8 天，区间外

    out = _board(conn, days=7)
    assert len(out["daily"]) == 7
    assert out["since"] == _day(6) and out["until"] == _day(0)
    assert [d["day"] for d in out["daily"]] == [_day(i) for i in range(6, -1, -1)], "按日期从早到晚"
    by_day = {d["day"]: d["by_channel"] for d in out["daily"]}
    assert by_day[_day(0)] == {"网页": 3, "mcp": 1}
    assert by_day[_day(2)] == {"网页": 2}
    assert by_day[_day(1)] == {} and by_day[_day(6)] == {}, "没数据的天是空对象，不是缺项"
    assert len(_board(conn, days=30)["daily"]) == 30
    assert len(_board(conn, days=90)["daily"]) == 90


def test_channels_follow_the_fixed_order_and_only_those_in_range(conn):
    _use(conn, _day(1), "amy", "git", "拉取")
    _use(conn, _day(1), "amy", "zeta", "x")
    _use(conn, _day(1), "amy", "问答", "提问")
    _use(conn, _day(1), "amy", "mcp", "search_kb")
    _use(conn, _day(1), "amy", "alpha", "x")
    _use(conn, _day(1), "amy", "网页", "读文档")
    _use(conn, _day(60), "amy", "别的", "x")  # 区间外的渠道不出现
    assert _board(conn, days=30)["channels"] == ["网页", "mcp", "问答", "git", "alpha", "zeta"]


def test_lark_asks_count_as_asks_but_lark_reports_do_not(conn):
    _user(conn, "henry")
    _use(conn, _day(0), "henry", "问答", "提问", n=2)
    _use(conn, _day(0), "bot:客服助手", "Lark", "提问", n=3)
    _use(conn, _day(0), "bot:客服助手", "Lark", "提问", status="出错", n=1)
    _use(conn, _day(0), "bot:客服助手", "Lark", "报告缺陷", n=5)  # Lark 渠道里的别的动作：不算提问
    _use(conn, _day(0), "henry", "git", "拉取", n=1)
    out = _board(conn)
    assert out["totals"]["asks"] == 6 and out["totals"]["calls"] == 12
    assert out["channels"] == ["问答", "Lark", "git"], "Lark 在问答之后、git 之前（改之前它是表外渠道，排在 git 后面）"
    assert [u["username"] for u in out["users"]] == ["henry"], "机器人不是账号：人员表里没有 bot:"
    assert out["totals"]["active_users"] == 1 and out["totals"]["failed"] == 1


def test_tracking_since_is_the_earliest_day_in_the_whole_table(conn):
    _use(conn, _day(200), "amy", "网页", "读文档")
    _use(conn, _day(1), "amy", "网页", "读文档")
    assert _board(conn, days=7)["tracking_since"] == _day(200)


def test_tools_ranked_with_avg_ms(conn):
    _use(conn, _day(1), "amy", "mcp", "search_kb", n=3, ms=300)
    _use(conn, _day(2), "bob", "mcp", "search_kb", n=1, ms=130)
    _use(conn, _day(2), "bob", "mcp", "search_kb", status="被拒", n=2)
    _use(conn, _day(2), "bob", "mcp", "search_kb", status="出错", n=1, ms=10)
    _use(conn, _day(1), "amy", "网页", "搜索", n=20, ms=2000)
    _use(conn, _day(1), "amy", "网页", "search_kb", n=1)  # 同名工具、不同渠道 → 另一行
    _use(conn, _day(1), "amy", "mcp", "get_doc", n=0)  # n 为 0：平均耗时 0，不除零
    _use(conn, _day(50), "amy", "mcp", "write_kb", n=99)  # 区间外

    tools = _board(conn, days=30)["tools"]
    assert tools[0] == {"channel": "网页", "what": "搜索", "n": 20, "refused": 0, "failed": 0, "avg_ms": 100}
    assert tools[1] == {"channel": "mcp", "what": "search_kb", "n": 7, "refused": 2, "failed": 1, "avg_ms": 63}
    assert [(t["channel"], t["what"]) for t in tools[2:]] == [("网页", "search_kb"), ("mcp", "get_doc")]
    assert all(t["what"] != "write_kb" for t in tools)
    # 没有耗时 → 0；n 为 0 → 0
    assert [t["avg_ms"] for t in tools[2:]] == [0, 0]


def test_tools_keep_only_the_top_thirty(conn):
    for i in range(35):
        _use(conn, _day(1), "amy", "mcp", f"tool{i:02d}", n=100 - i)
    tools = _board(conn)["tools"]
    assert len(tools) == 30
    assert tools[0]["what"] == "tool00" and tools[-1]["what"] == "tool29"


def test_last_active_uses_all_history_not_just_range(conn):
    _user(conn, "amy")
    _user(conn, "bob")
    _use(conn, _day(100), "amy", "网页", "读文档", n=3)  # 90 天之外
    _use(conn, _day(3), "bob", "网页", "读文档")
    _use(conn, _day(100), "bob", "网页", "读文档")

    out = _board(conn, days=7)
    users = {u["username"]: u for u in out["users"]}
    assert users["amy"]["last_active"] == _day(100), "区间内零活动，但最近活跃日照实报"
    assert users["amy"]["calls"] == 0 and users["amy"]["by_channel"] == {}
    assert users["bob"]["last_active"] == _day(3)
    assert out["totals"]["active_users"] == 1


# ── 热门文档：可见范围 + 已删除 ───────────────────────────────────


def test_hot_docs_ranked_with_title_and_dir(indexed_mini):
    conn, _ = indexed_mini
    _doc_use(conn, _day(1), "crm-Customer", "mcp", 5)
    _doc_use(conn, _day(2), "crm-Customer", "网页", 2)  # 渠道合并
    _doc_use(conn, _day(1), "crm-库表结构", "网页", 3)
    _doc_use(conn, _day(50), "crm-库表结构", "网页", 100)  # 区间外

    docs = _board(conn, days=30)["docs"]
    assert [(d["basename"], d["n"]) for d in docs] == [("crm-Customer", 7), ("crm-库表结构", 3)]
    first = docs[0]
    assert set(first) == {"basename", "title", "dir", "n"}
    assert first["dir"] == "program/apis/crm" and first["title"]
    assert [d["n"] for d in _board(conn, days=90)["docs"]] == [103, 7]


def test_hot_docs_keep_only_the_top_twenty(indexed_mini):
    conn, _ = indexed_mini
    rows = conn.execute("SELECT DISTINCT basename FROM doc ORDER BY basename").fetchall()
    assert len(rows) >= 5
    for i, r in enumerate(rows):
        _doc_use(conn, _day(1), r["basename"], "mcp", 10 + i)
    assert len(_board(conn)["docs"]) == min(20, len(rows))
    # 凑够 25 个不同的名字：只留前 20
    for i in range(25):
        conn.execute(
            "INSERT INTO doc (path, basename, title, zone, dir, body) VALUES (?,?,?,?,?,?)",
            (f"program/apis/crm/extra-{i:02d}.md", f"extra-{i:02d}", f"extra {i}", "program", "program/apis/crm", ""),
        )
        _doc_use(conn, _day(1), f"extra-{i:02d}", "mcp", 100 + i)
    docs = _board(conn)["docs"]
    assert len(docs) == 20
    assert docs[0]["basename"] == "extra-24" and docs[-1]["basename"] == "extra-05"


def test_hot_docs_keep_same_named_docs_apart(indexed_mini):
    """mini_kb 里有两份 README.md（根目录与 sensitive/）：各算各的，看不见的那份不出现。"""
    conn, _ = indexed_mini
    _doc_use(conn, _day(1), "README", "网页", 4)
    _doc_use(conn, _day(1), "sensitive/README", "网页", 2)
    docs = _board(conn)["docs"]
    assert [(d["basename"], d["n"], d["dir"]) for d in docs] == [("README", 4, "."), ("sensitive/README", 2, "sensitive")]
    only_sensitive = dataclasses.replace(ADMIN, dir_allowlist=frozenset({"sensitive"}))
    seen = _board(conn, viewer=only_sensitive)["docs"]
    assert [(d["basename"], d["n"]) for d in seen] == [("sensitive/README", 2)]


def test_hot_docs_respect_viewer_scope(indexed_mini):
    conn, _ = indexed_mini
    _doc_use(conn, _day(1), "crm-Customer", "mcp", 5)
    _doc_use(conn, _day(1), "crm-库表结构", "mcp", 9)
    _doc_use(conn, _day(1), "crm-管理端界面地图", "mcp", 3)

    seeing_all = {d["basename"] for d in _board(conn)["docs"]}
    assert {"crm-Customer", "crm-库表结构", "crm-管理端界面地图"} <= seeing_all

    # 一个看不见 program/databases 的 admin（预处理 agent 式的收窄：目录白名单）
    narrowed = dataclasses.replace(
        ADMIN, dir_allowlist=frozenset({"program/apis/crm", "program/pages"})
    )
    seen = {d["basename"] for d in _board(conn, viewer=narrowed)["docs"]}
    assert "crm-库表结构" not in seen, "看不见的目录下的文档不出现"
    assert {"crm-Customer", "crm-管理端界面地图"} <= seen

    # 空白名单 = 什么都看不见 → 空列表（scope_clause 返回 None）
    nothing = dataclasses.replace(ADMIN, dir_allowlist=frozenset())
    assert _board(conn, viewer=nothing)["docs"] == []


def test_hot_docs_follow_a_narrow_role_rule(indexed_mini):
    """收窄的角色规则（不是白名单）同样生效：dev 看不见的目录里的文档不出现。"""
    from canon.identity.access import Viewer

    conn, _ = indexed_mini
    _doc_use(conn, _day(1), "crm-Customer", "mcp", 5)
    _doc_use(conn, _day(1), "crm-库表结构", "mcp", 9)
    only_apis = Viewer(
        user_id="x", roles=("custom",), scopes=(("custom", (("program/apis", True),)),),
    )
    seen = [d["basename"] for d in _board(conn, viewer=only_apis)["docs"]]
    assert seen == ["crm-Customer"]


def test_hot_docs_drop_deleted_docs(indexed_mini):
    conn, _ = indexed_mini
    _doc_use(conn, _day(1), "crm-Customer", "mcp", 5)
    _doc_use(conn, _day(1), "crm-库表结构", "mcp", 9)
    _doc_use(conn, _day(1), "never-existed", "mcp", 50)  # 库里根本没有这篇

    conn.execute("DELETE FROM doc WHERE basename = 'crm-库表结构'")  # 文档被删了，聚合表里的次数还在
    assert [d["basename"] for d in _board(conn)["docs"]] == ["crm-Customer"]


def test_board_is_read_only(tmp_path):
    """占着写锁时 board 照常返回——它不写库、不开事务。"""
    import sqlite3

    from canon.core.db import connect, init_schema

    db = tmp_path / "i.db"
    c = connect(db)
    init_schema(c)
    _user(c, "amy")
    _use(c, _day(1), "amy", "网页", "读文档")
    blocker = connect(db)
    blocker.execute("BEGIN IMMEDIATE")
    reader = sqlite3.connect(db, timeout=0.05, isolation_level=None)
    reader.row_factory = sqlite3.Row
    try:
        out = usage_board.board(reader, ADMIN, days=7, today=TODAY)
        assert out["totals"]["calls"] == 1 and not reader.in_transaction
    finally:
        blocker.rollback()
        blocker.close()
        reader.close()
