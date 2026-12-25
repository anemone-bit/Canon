import pytest

from canon.identity.access import UnknownRole, viewer_from_db
from canon.identity.users import (
    UnknownUser,
    UserExists,
    create_user,
    delete_user,
    get_user,
    list_users,
    set_roles,
    set_status,
)


def test_create_and_read_back(conn):
    u = create_user(conn, "henry", "pw", roles=["admin", "dev"], display_name="Henry", created_by="boot")
    assert u.username == "henry"
    assert u.display_name == "Henry"
    assert u.roles == ("admin", "dev")
    assert u.status == "active"
    assert u.created_by == "boot"
    assert u.is_admin is True
    assert get_user(conn, "henry").as_dict()["roles"] == ["admin", "dev"]


def test_display_name_defaults_to_username(conn):
    assert create_user(conn, "bob", "pw").display_name == "bob"


def test_duplicate_username_is_refused(conn):
    create_user(conn, "henry", "pw")
    with pytest.raises(UserExists):
        create_user(conn, "henry", "other")


def test_blank_username_is_refused(conn):
    with pytest.raises(ValueError):
        create_user(conn, "   ", "pw")


def test_an_unknown_role_leaves_no_account_behind(conn):
    """角色拼错：账号不能先落了库——随机密码还没印出来，没人知道它。"""
    with pytest.raises(UnknownRole):
        create_user(conn, "alice", "pw", roles=["dev", "edtor"])
    assert get_user(conn, "alice") is None
    create_user(conn, "alice", "pw", roles=["dev"])


def test_set_roles_replaces_not_appends(conn):
    create_user(conn, "henry", "pw", roles=["admin"])
    set_roles(conn, "henry", ["product", "ops"])
    assert get_user(conn, "henry").roles == ("ops", "product")


def test_role_ops_on_unknown_user_raise(conn):
    with pytest.raises(UnknownUser):
        set_roles(conn, "ghost", ["admin"])
    with pytest.raises(UnknownUser):
        set_status(conn, "ghost", "disabled")


def test_invalid_status_is_refused(conn):
    create_user(conn, "henry", "pw")
    with pytest.raises(ValueError):
        set_status(conn, "henry", "sleeping")


def test_list_and_delete(conn):
    create_user(conn, "a", "pw")
    create_user(conn, "b", "pw")
    assert [u.username for u in list_users(conn)] == ["a", "b"]
    delete_user(conn, "a")
    assert [u.username for u in list_users(conn)] == ["b"]


def test_deleting_a_user_cascades_roles(conn):
    create_user(conn, "a", "pw", roles=["dev"])
    delete_user(conn, "a")
    assert conn.execute("SELECT count(*) FROM user_role").fetchone()[0] == 0


# ── 角色映射落库 ────────────────────────────────────────────────


def test_visible_dirs_come_from_the_table_not_the_constant(conn):
    """改库即改权限——这证明运行期读的是 role_scope 表，不是 access.ROLE_SCOPES。"""
    create_user(conn, "p", "pw", roles=["product"])
    assert viewer_from_db(conn, "p").can_see_dir("program/apis/crm") is False
    conn.execute(
        "INSERT INTO role_scope (role, prefix, allow) VALUES ('product', 'program/apis', 1)"
    )
    assert viewer_from_db(conn, "p").can_see_dir("program/apis/crm") is True


def test_deny_carves_a_hole_out_of_an_allowed_tree(conn):
    """最长前缀说话：放行 program、扣掉 program/databases。"""
    from canon.identity.access import set_role_scopes

    create_user(conn, "d", "pw", roles=["dev"])
    set_role_scopes(conn, "dev", [("program", True), ("program/databases", False)])
    v = viewer_from_db(conn, "d")
    assert v.can_see_dir("program/apis/crm") is True
    assert v.can_see_dir("program/databases") is False
    assert "被 `program/databases` 扣掉" not in v.explain_dir("program/apis/crm")
    assert "扣掉" in v.explain_dir("program/databases")


def test_a_second_role_can_win_back_a_denied_directory(conn):
    """多角色并集压过 deny——多挂一个角色只会多看到东西。"""
    from canon.identity.access import create_role, set_role_scopes

    create_role(conn, "narrow", created_by="test")
    set_role_scopes(conn, "narrow", [("program", True), ("program/databases", False)])
    create_role(conn, "wide", created_by="test")
    set_role_scopes(conn, "wide", [("program", True)])
    create_user(conn, "both", "pw", roles=["narrow", "wide"])
    assert viewer_from_db(conn, "both").can_see_dir("program/databases") is True


def test_empty_role_scope_table_means_no_access_not_fallback(conn):
    """空表是「谁都没权限」，绝不能回退到常量。"""
    conn.execute("DELETE FROM role_scope")
    create_user(conn, "a", "pw", roles=["admin"])
    v = viewer_from_db(conn, "a")
    assert v.scopes == (("admin", ()),)
    assert v.unrestricted is False
    assert v.can_see_dir("business_documentation") is False


def test_viewer_from_db_refuses_disabled_and_unknown(conn):
    create_user(conn, "henry", "pw", roles=["dev"])
    set_status(conn, "henry", "disabled")
    assert viewer_from_db(conn, "henry") is None
    assert viewer_from_db(conn, "ghost") is None


@pytest.mark.parametrize("name", ["bot:x", "Bot:客服助手", " BOT:y "])
def test_usernames_may_not_take_the_bot_prefix(conn, name):
    with pytest.raises(ValueError, match="bot:"):
        create_user(conn, name, "pw-1234567890")
    assert conn.execute("SELECT count(*) FROM user").fetchone()[0] == 0


# ── 没有密码的账号（Lark 自助开通） ────────────────────────────────
def test_create_user_without_password(conn):
    from canon.identity.users import NO_PASSWORD, authenticate, has_password, set_password

    assert NO_PASSWORD == "!lark"
    create_user(conn, "zhangsan", None, roles=["dev"], created_by="lark")
    row = conn.execute("SELECT password_hash FROM user WHERE username = 'zhangsan'").fetchone()
    assert row["password_hash"] == "!lark", "没有密码：存标记值，不哈希"
    assert authenticate(conn, "zhangsan", "!lark") is None, "标记值本身不能当密码登录"
    assert authenticate(conn, "zhangsan", "") is None
    assert has_password(conn, "zhangsan") is False
    assert has_password(conn, "ghost") is False, "账号不存在：当作没有密码"
    set_password(conn, "zhangsan", "pw-1234567890")
    assert has_password(conn, "zhangsan") is True
    assert authenticate(conn, "zhangsan", "pw-1234567890") is not None


def test_has_password_is_true_for_ordinary_accounts(conn):
    from canon.identity.users import has_password

    create_user(conn, "henry", "pw-1234567890")
    assert has_password(conn, "henry") is True
