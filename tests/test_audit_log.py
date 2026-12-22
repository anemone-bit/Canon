"""审计流水的读：query/audit_log.py 的 search 与 facets。"""

from __future__ import annotations

import datetime

import pytest

from canon.core import audit
from canon.core.audit_vocab import GROUPS, VOCAB
from canon.query import audit_log

CST = audit.CST
TODAY = datetime.date(2026, 11, 12)


def at(day: str, clock: str = "12:00:00") -> datetime.datetime:
    """北京时间的某天某刻——审计的 ts 就是这样带 +08:00 写进去的。"""
    return datetime.datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=CST)


def put(conn, actor="alice", action="login", detail=None, day="2026-11-10", clock="12:00:00") -> int:
    return audit.record(conn, actor, action, detail, now=at(day, clock))


def ids(result) -> list[int]:
    return [r["id"] for r in result["rows"]]


def test_newest_first_and_limit(conn):
    made = [put(conn, detail={"n": n}) for n in range(5)]
    out = audit_log.search(conn, limit=3, today=TODAY)
    assert ids(out) == made[::-1][:3]
    assert out["next_before"] == made[2]  # 取满了：下一页从最后一行往前
    everything = audit_log.search(conn, today=TODAY)
    assert ids(everything) == made[::-1]
    assert everything["next_before"] is None  # 没取满：到底了
    assert everything["defaulted_since"] is None


def test_row_shape_has_label_group_and_parsed_detail(conn):
    put(conn, actor="boss", action="role_scopes", detail={"role": "dev", "n": 3})
    (row,) = audit_log.search(conn, today=TODAY)["rows"]
    assert set(row) == {"id", "ts", "actor", "action", "label", "group", "detail"}
    assert row["ts"] == "2026-11-10T12:00:00+08:00"
    assert (row["actor"], row["action"]) == ("boss", "role_scopes")
    assert (row["group"], row["label"]) == ("账号与权限", "改角色可见范围")
    assert row["detail"] == {"role": "dev", "n": 3}


def test_limit_is_clamped_to_one_and_max(conn):
    conn.executemany(
        "INSERT INTO audit (ts, actor, action, detail) VALUES (?,?,?,?)",
        [("2026-11-10T12:00:00+08:00", "a", "login", "{}")] * (audit_log.MAX_LIMIT + 50),
    )
    assert audit_log.DEFAULT_LIMIT == 50 and audit_log.MAX_LIMIT == 200
    assert len(audit_log.search(conn, limit=0, today=TODAY)["rows"]) == 1
    assert len(audit_log.search(conn, limit=-7, today=TODAY)["rows"]) == 1
    assert len(audit_log.search(conn, limit=10_000, today=TODAY)["rows"]) == audit_log.MAX_LIMIT
    assert len(audit_log.search(conn, today=TODAY)["rows"]) == audit_log.DEFAULT_LIMIT


def test_before_pages_without_gaps_or_repeats(conn):
    made = [put(conn, detail={"n": n}) for n in range(120)]
    seen: list[int] = []
    before = None
    pages = 0
    while True:
        out = audit_log.search(conn, before=before, limit=50, today=TODAY)
        seen += ids(out)
        pages += 1
        before = out["next_before"]
        if before is None:
            break
    assert pages == 3
    assert seen == made[::-1]  # 恰好是全部、按 id 倒序、无重复
    # 翻页期间又来了新行：从旧游标往后翻，既不重复也不漏
    first = audit_log.search(conn, limit=50, today=TODAY)
    newer = put(conn, detail={"late": True})
    second = audit_log.search(conn, before=first["next_before"], limit=50, today=TODAY)
    assert newer not in ids(second)
    assert set(ids(first)).isdisjoint(ids(second))
    assert ids(first) + ids(second) == made[::-1][:100]


def test_filter_actor_action_group_combined(conn):
    a_login = put(conn, "alice", "login")
    a_scopes = put(conn, "alice", "role_scopes")
    b_login = put(conn, "bob", "login")
    b_token = put(conn, "bob", "token_issue")
    a_token = put(conn, "alice", "token_issue")

    def got(**kw):
        return ids(audit_log.search(conn, today=TODAY, **kw))

    assert got(actor="alice") == [a_token, a_scopes, a_login]
    assert got(actor="nobody") == []
    assert got(actions=("login",)) == [b_login, a_login]
    assert got(actions=["login", "token_issue"]) == [a_token, b_token, b_login, a_login]
    assert got(group="token") == [a_token, b_token]
    assert got(group="账号与权限") == [a_scopes]
    # 动作与分组同时给：取交集
    assert got(group="登录", actions=("login", "role_scopes")) == [b_login, a_login]
    assert got(group="token", actions=("login",)) == []
    # 再叠上 actor
    assert got(actor="bob", group="token") == [b_token]
    assert got(actor="bob", actions=("login", "token_issue"), group="登录") == [b_login]
    # 空串当没给（接口里空的筛选框就是空串）
    assert got(actor="", q="") == [a_token, b_token, b_login, a_scopes, a_login]


def test_group_other_matches_unknown_actions(conn):
    put(conn, action="login")
    old1 = put(conn, action="legacy_thing")
    put(conn, action="role_scopes")
    old2 = put(conn, action="another_old_one")
    assert "legacy_thing" not in VOCAB

    def got(**kw):
        return ids(audit_log.search(conn, today=TODAY, **kw))

    assert got(group="其他") == [old2, old1]
    assert got(group="其他", actions=("legacy_thing", "login")) == [old1]
    assert got(actions=("legacy_thing",)) == [old1]
    row = audit_log.search(conn, group="其他", limit=1, today=TODAY)["rows"][0]
    assert (row["group"], row["label"]) == ("其他", "another_old_one")


def test_since_until_inclusive_in_beijing_dates(conn):
    before_mid = put(conn, day="2026-11-10", clock="23:59:59")
    day_start = put(conn, day="2026-11-11", clock="00:00:00")
    day_end = put(conn, day="2026-11-11", clock="23:59:59")  # 23:59:59+08:00 那行属于当天
    next_day = put(conn, day="2026-11-12", clock="00:00:00")

    def got(**kw):
        return ids(audit_log.search(conn, today=TODAY, **kw))

    assert got(since="2026-11-11", until="2026-11-11") == [day_end, day_start]
    assert got(since="2026-11-11") == [next_day, day_end, day_start]
    assert got(until="2026-11-10") == [before_mid]
    assert got(until="2026-11-11") == [day_end, day_start, before_mid]
    assert got(since="2026-11-12", until="2026-11-10") == []
    # 月末、年末的次日要进位
    eoy = put(conn, day="2026-12-31", clock="23:59:59")
    assert got(since="2026-12-31", until="2026-12-31") == [eoy]


def test_q_substring_and_default_30_days(conn):
    old = put(conn, detail={"note": "needle"}, day="2026-10-03")  # 40 天前
    edge = put(conn, detail={"note": "needle"}, day="2026-10-13")  # 刚好 30 天前：含
    recent = put(conn, detail={"note": "a needle here"}, day="2026-11-07")
    put(conn, detail={"note": "haystack"}, day="2026-11-08")

    only_q = audit_log.search(conn, q="needle", today=TODAY)
    assert ids(only_q) == [recent, edge]
    assert only_q["defaulted_since"] == "2026-10-13"
    # 同时给了 since：用它，不再默认，也不说默认过
    with_since = audit_log.search(conn, q="needle", since="2026-01-01", today=TODAY)
    assert ids(with_since) == [recent, edge, old]
    assert with_since["defaulted_since"] is None
    # 给了 until 没给 since：同样默认 since（q 不走索引，必须有下界）
    assert audit_log.search(conn, q="needle", until="2026-11-30", today=TODAY)["defaulted_since"] == "2026-10-13"
    # 没给 q：不默认，一切照旧
    plain = audit_log.search(conn, today=TODAY)
    assert plain["defaulted_since"] is None and len(plain["rows"]) == 4
    # 中文也是字面子串
    zh = put(conn, detail={"note": "导出了一次全库"}, day="2026-11-09")
    assert ids(audit_log.search(conn, q="全库", today=TODAY)) == [zh]


def test_q_default_window_uses_the_real_today_when_not_injected(conn):
    out = audit_log.search(conn, q="x")
    assert out["defaulted_since"] == (datetime.datetime.now(CST).date() - datetime.timedelta(days=30)).isoformat()
    assert audit_log.Q_DEFAULT_DAYS == 30


def test_q_treats_percent_and_underscore_literally(conn):
    pct = put(conn, detail={"note": "discount 100% off"})
    put(conn, detail={"note": "100 percent"})
    us = put(conn, detail={"note": "a_b"})
    put(conn, detail={"note": "axb"})
    bs = put(conn, detail={"path": "C:\\dir"})  # JSON 里是 C:\\dir

    def got(q):
        return ids(audit_log.search(conn, q=q, since="2026-01-01", today=TODAY))

    assert got("100%") == [pct]
    assert got("a_b") == [us]  # 不匹配 "axb"
    assert got("%") == [pct]
    assert got("_") == [us]
    assert got("\\") == [bs]  # 转义字符本身也得是字面
    assert got("100 % off") == []  # 通配符没被偷偷放开


def test_broken_detail_json_does_not_crash(conn):
    for text in ("not json", "[1, 2]", '"just a string"', "42", "x" * 500):
        conn.execute(
            "INSERT INTO audit (ts, actor, action, detail) VALUES (?,?,?,?)",
            ("2026-11-10T12:00:00+08:00", "a", "login", text),
        )
    rows = audit_log.search(conn, today=TODAY)["rows"][::-1]  # 按插入顺序
    assert rows[0]["detail"] == {"raw": "not json"}
    assert rows[1]["detail"] == {"raw": "[1, 2]"}  # 合法 JSON 但不是对象
    assert rows[2]["detail"] == {"raw": '"just a string"'}
    assert rows[3]["detail"] == {"raw": "42"}
    assert rows[4]["detail"] == {"raw": "x" * 200}  # 只留前 200 字
    # 正常的对象照常解析
    put(conn, detail={"ok": 1})
    assert audit_log.search(conn, limit=1, today=TODAY)["rows"][0]["detail"] == {"ok": 1}


@pytest.mark.parametrize(
    "bad",
    ["2026/11/12", "yesterday", "2026-13-01", "2026-02-30", "20261112", "2026-1-1", "2026-11-12T00:00:00", " 2026-11-12"],
)
def test_bad_date_raises(conn, bad):
    with pytest.raises(ValueError):
        audit_log.search(conn, since=bad, today=TODAY)
    with pytest.raises(ValueError):
        audit_log.search(conn, until=bad, today=TODAY)


def test_unknown_group_raises(conn):
    with pytest.raises(ValueError):
        audit_log.search(conn, group="不存在的分组", today=TODAY)


def _accounts(conn, *names):
    from canon.identity.users import create_user

    for name in names:
        create_user(conn, name, "pw-123456", roles=["dev"], created_by="test")


def test_facets_lists_groups_actors_total_earliest(conn):
    empty = audit_log.facets(conn)
    assert empty["total"] == 0 and empty["earliest"] is None
    assert empty["actors"] == sorted(audit_log.SYSTEM_ACTORS), "没有账号、没有流水：只有固定的系统名"
    assert [g["group"] for g in empty["groups"]] == list(GROUPS)

    _accounts(conn, "alice", "bob")
    put(conn, "bob", "login", day="2026-11-10")
    put(conn, "alice", "token_issue", day="2026-11-08", clock="09:30:00")
    put(conn, "alice", "legacy_thing", day="2026-11-11")
    put(conn, "system", "login", day="2026-11-12")
    out = audit_log.facets(conn)
    assert out["total"] == 4
    assert out["earliest"] == "2026-11-08T09:30:00+08:00"
    assert out["actors"] == ["alice", "bob", "cli", "system"]

    groups = {g["group"]: g["actions"] for g in out["groups"]}
    assert [g["group"] for g in out["groups"]] == list(GROUPS)
    # 词表里的动作全在，不管库里出现过没有
    assert {"action": "login", "label": "登录"} in groups["登录"]
    assert {"action": "token_issue", "label": "签发 token"} in groups["token"]
    listed = {a["action"] for acts in groups.values() for a in acts}
    assert set(VOCAB) <= listed
    # 库里出现过、词表外的动作进「其他」，label 是原名——下拉里才选得到
    assert groups["其他"] == [{"action": "legacy_thing", "label": "legacy_thing"}]


def test_facets_actors_are_accounts_and_system_names_not_whatever_was_typed_into_a_login_box(conn):
    """「人」下拉只列 user 表里的账号加固定的系统名：``login_failed`` 记下的是填进用户名框的原文
    （可能是误填的密码，谁都能刷），不能进下拉；但它仍可用 ``actor=`` 精确查到。"""
    _accounts(conn, "alice")
    typed = "Hunter2-misfiled-password"
    junk = put(conn, typed, "login_failed", detail={"ip": "10.0.0.9"})
    put(conn, "alice", "login")
    put(conn, "system", "todo_expire")
    put(conn, "ghost", "export")  # 审计里出现过、但现在 user 表里没有的名字：同样不列

    out = audit_log.facets(conn)
    assert out["actors"] == ["alice", "cli", "system"]
    assert typed not in out["actors"] and "ghost" not in out["actors"]
    assert out["total"] == 4, "总行数照旧是整张审计表"

    found = audit_log.search(conn, actor=typed, today=TODAY)
    assert ids(found) == [junk], "不在下拉里，但 actor= 仍能精确查到"


def test_until_at_the_end_of_time_is_a_bad_filter_not_an_overflow(conn):
    put(conn)
    with pytest.raises(audit_log.BadFilter, match="until"):
        audit_log.search(conn, until="9999-12-31", today=TODAY)
    assert ids(audit_log.search(conn, until="9999-12-30", today=TODAY)), "前一天不溢出，照常查"
    assert ids(audit_log.search(conn, since="9999-12-31", today=TODAY)) == [], "since 没有这个问题"


@pytest.mark.parametrize("before", [2**63, 2**70, -1, -(2**63) - 1])
def test_before_outside_the_row_id_range_is_a_bad_filter(conn, before):
    put(conn)
    with pytest.raises(audit_log.BadFilter, match="before"):
        audit_log.search(conn, before=before, today=TODAY)


def test_before_at_the_limits_is_fine(conn):
    made = put(conn)
    assert ids(audit_log.search(conn, before=2**63 - 1, today=TODAY)) == [made]
    assert ids(audit_log.search(conn, before=0, today=TODAY)) == []
