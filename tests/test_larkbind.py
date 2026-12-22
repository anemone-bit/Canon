"""Lark 绑定仓储（identity/larkbind.py）：绑定表的读写、两头各只许一条、挪绑、无密码账号计数。"""

import datetime
import sqlite3

import pytest

from canon.identity import larkbind
from canon.identity.larkbind import AlreadyBound, Binding
from canon.identity.users import create_user, set_status

T0 = datetime.datetime(2026, 12, 11, 10, 0, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
T1 = T0 + datetime.timedelta(hours=1)


@pytest.fixture
def two_users(conn):
    create_user(conn, "zhangsan", "pw-1234567890")
    create_user(conn, "lisi", "pw-1234567890")


def test_bind_and_lookup_both_ways(conn, two_users):
    b = larkbind.bind(conn, "zhangsan", "on_aaa", tenant_key="tk1", lark_name="张三", how="login", now=T0)
    assert b == Binding(
        username="zhangsan",
        union_id="on_aaa",
        tenant_key="tk1",
        lark_name="张三",
        how="login",
        bound_at="2026-12-11T10:00:00+08:00",
    )
    assert larkbind.binding_for_user(conn, "zhangsan") == b
    assert larkbind.binding_for_union(conn, "on_aaa") == b
    assert larkbind.binding_for_user(conn, "lisi") is None
    assert larkbind.binding_for_union(conn, "on_zzz") is None


def test_bind_defaults_leave_tenant_and_name_blank(conn, two_users):
    b = larkbind.bind(conn, "zhangsan", "on_aaa", how="session")
    assert (b.tenant_key, b.lark_name, b.how) == ("", "", "session")


def test_bind_refuses_either_side_taken(conn, two_users):
    larkbind.bind(conn, "zhangsan", "on_aaa", how="login", now=T0)
    with pytest.raises(AlreadyBound) as e:
        larkbind.bind(conn, "zhangsan", "on_bbb", how="session")
    assert e.value.side == "user", "这个账号已经绑了别的 Lark"
    with pytest.raises(AlreadyBound) as e:
        larkbind.bind(conn, "lisi", "on_aaa", how="session")
    assert e.value.side == "union", "这个 Lark 已经绑了别的账号"
    # 两次被拒都没动原来那条，也没多出新行
    assert larkbind.binding_for_user(conn, "zhangsan").union_id == "on_aaa"
    assert larkbind.binding_for_user(conn, "lisi") is None
    assert conn.execute("SELECT count(*) FROM user_lark").fetchone()[0] == 1


def test_bind_refuses_an_unknown_how_without_touching_the_table(conn, two_users):
    with pytest.raises(ValueError):
        larkbind.bind(conn, "zhangsan", "on_aaa", how="magic")
    assert conn.execute("SELECT count(*) FROM user_lark").fetchone()[0] == 0


def test_bind_does_not_swallow_other_integrity_errors(conn):
    # 账号不存在是外键失败，既不是「账号已绑」也不是「Lark 已绑」——不能被改写成 AlreadyBound
    with pytest.raises(sqlite3.IntegrityError):
        larkbind.bind(conn, "ghost", "on_aaa", how="login")


def test_unbind_returns_the_row_then_none(conn, two_users):
    b = larkbind.bind(conn, "zhangsan", "on_aaa", how="login", now=T0)
    assert larkbind.unbind(conn, "zhangsan") == b
    assert larkbind.binding_for_user(conn, "zhangsan") is None
    assert larkbind.binding_for_union(conn, "on_aaa") is None
    assert larkbind.unbind(conn, "zhangsan") is None
    # 解绑之后两头都空出来，可以重新绑
    larkbind.bind(conn, "lisi", "on_aaa", how="session")


def test_move_keeps_union_and_marks_move(conn, two_users):
    larkbind.bind(conn, "zhangsan", "on_aaa", tenant_key="tk1", lark_name="张三", how="provision", now=T0)
    moved = larkbind.move(conn, "zhangsan", "lisi", now=T1)
    assert moved == Binding(
        username="lisi",
        union_id="on_aaa",
        tenant_key="tk1",
        lark_name="张三",
        how="move",
        bound_at="2026-12-11T11:00:00+08:00",
    )
    assert larkbind.binding_for_user(conn, "zhangsan") is None
    assert larkbind.binding_for_user(conn, "lisi") == moved
    assert larkbind.binding_for_union(conn, "on_aaa") == moved


def test_move_refuses_a_target_that_is_already_bound(conn, two_users):
    larkbind.bind(conn, "zhangsan", "on_aaa", how="provision", now=T0)
    larkbind.bind(conn, "lisi", "on_bbb", how="login", now=T0)
    with pytest.raises(AlreadyBound) as e:
        larkbind.move(conn, "zhangsan", "lisi", now=T1)
    assert e.value.side == "user"
    # 原样没动
    assert larkbind.binding_for_user(conn, "zhangsan").union_id == "on_aaa"
    assert larkbind.binding_for_user(conn, "lisi").union_id == "on_bbb"
    assert larkbind.binding_for_user(conn, "lisi").how == "login"


def test_move_needs_something_to_move(conn, two_users):
    with pytest.raises(LookupError):
        larkbind.move(conn, "zhangsan", "lisi")
    larkbind.bind(conn, "zhangsan", "on_aaa", how="provision")
    with pytest.raises(AlreadyBound):
        larkbind.move(conn, "zhangsan", "zhangsan")  # 挪给自己：目标已有绑定


def test_passwordless_count_counts_active_only(conn):
    assert larkbind.passwordless_count(conn) == 0
    create_user(conn, "lark-a1b2c3", None, created_by="lark")  # 无密码、在用
    create_user(conn, "lark-d4e5f6", None, created_by="lark")  # 无密码、停用
    create_user(conn, "henry", "pw-1234567890")  # 有密码
    set_status(conn, "lark-d4e5f6", "disabled")
    assert larkbind.passwordless_count(conn) == 1


def test_this_module_writes_no_audit_rows(conn, two_users):
    larkbind.bind(conn, "zhangsan", "on_aaa", how="login")
    larkbind.move(conn, "zhangsan", "lisi")
    larkbind.unbind(conn, "lisi")
    assert conn.execute("SELECT count(*) FROM audit").fetchone()[0] == 0
