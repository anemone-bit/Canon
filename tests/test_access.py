import dataclasses

import pytest

from conftest import STOCK_ROLES, STOCK_SCOPES, STOCK_WRITE_SCOPES
from canon.identity.access import (
    SINGLE_USER_VIEWER,
    Viewer,
    viewer_for,
)

def test_role_scopes_keep_product_out_of_the_technical_directories():
    """种子换成目录前缀之后，产品仍然只看得到业务口径与需求。"""
    from canon.identity.access import ROLE_SCOPES

    product = viewer_for("p", ["product"])
    assert product.can_see_dir("business_documentation/platform/crm")
    assert product.can_see_dir("requirements/analysis")
    assert not product.can_see_dir("program/apis/crm")
    assert not product.can_see_dir("program/databases")
    assert not product.can_see_dir("llm/services")
    # ops 的种子多一个配置目录（配置项，界面上可摘）
    ops = viewer_for("o", ["ops"])
    assert ops.can_see_dir("program/configurations")
    assert not ops.can_see_dir("program/apis/crm")
    # 根级规则文档人人可读，且不递归
    for role in ROLE_SCOPES:
        v = viewer_for("x", [role])
        assert v.can_see_dir(".")


def test_viewer_can_see_dir_and_is_admin():
    v = viewer_for("p", ["product"])
    assert v.can_see_dir("business_documentation/platform/crm") is True
    assert v.can_see_dir("program/apis/crm") is False
    assert v.is_admin is False
    assert viewer_for("a", ["dev", "admin"]).is_admin is True


def test_multiple_roles_take_the_union_of_directories():
    """并集语义：多挂一个角色只会多看到东西。"""
    v = viewer_for("x", ["product", "dev"])
    assert v.can_see_dir("program/apis/crm")
    assert v.can_see_dir("business_documentation/platform/crm")


def test_admin_is_unrestricted_rather_than_enumerated():
    """全库放行写成一条 ``*``，新增目录自动可见——旧模型那个"新目录静默失权"的坑没了。"""
    admin = viewer_for("a", ["admin"])
    assert admin.unrestricted is True
    assert admin.can_see_dir("将来才会有的目录/子目录") is True
    assert viewer_for("p", ["product"]).unrestricted is False


def test_viewer_is_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        SINGLE_USER_VIEWER.scopes = ()  # type: ignore[misc]


def test_single_user_viewer_is_admin():
    assert isinstance(SINGLE_USER_VIEWER, Viewer)
    assert SINGLE_USER_VIEWER.is_admin is True
    assert SINGLE_USER_VIEWER.unrestricted is True


def test_a_role_held_by_a_bot_cannot_be_deleted(conn, tmp_path):
    from larkbot_helpers import base, ensure_role, make_bot

    from canon.identity import access
    from canon.larkbot import store

    ensure_role(conn, "support", ["support"])
    bot = make_bot(conn, base(tmp_path))
    with pytest.raises(access.RoleInUse, match="客服助手"):
        access.delete_role(conn, "support")
    store.delete_bot(conn, bot.id)
    access.delete_role(conn, "support")
    assert "support" not in access.role_names(conn)


# ── 产品自带的角色 ───────────────────────────────────────────────


@pytest.fixture
def stock_roles(monkeypatch):
    """换回产品自带的种子（conftest 把它换成了测试用的团队）。"""
    from canon.identity import access

    monkeypatch.setattr(access, "ROLES", STOCK_ROLES)
    monkeypatch.setattr(access, "ROLE_SCOPES", STOCK_SCOPES)
    monkeypatch.setattr(access, "ROLE_WRITE_SCOPES", STOCK_WRITE_SCOPES)


def test_a_new_database_has_three_ready_to_use_roles(stock_roles, conn):
    from canon.identity.access import role_names, viewer_for_roles_db

    assert set(role_names(conn)) == {"admin", "editor", "reader"}
    can = {r: viewer_for_roles_db(conn, [r]) for r in ("admin", "editor", "reader")}
    assert all(v.can_see_dir("随便哪个目录/子目录") and v.can_see_dir(".") for v in can.values()), "都看得到全库"
    assert {r: v.write_granted("随便哪个目录") for r, v in can.items()} == {"admin": True, "editor": True, "reader": False}


def test_the_write_seed_never_comes_back_after_an_admin_removes_it(stock_roles, conn):
    """种子每个库只种一次：管理员收回 editor 的写权限之后，重启不能又放开。"""
    from canon.core.db import init_schema
    from canon.identity.access import viewer_for_roles_db

    conn.execute("DELETE FROM role_write_scope")
    init_schema(conn)
    assert viewer_for_roles_db(conn, ["editor"]).write_granted("guides") is False
