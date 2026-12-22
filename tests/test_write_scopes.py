"""写权限规则的落库：结构与规范化全抄 role_scope。"""

from __future__ import annotations

import pytest

from canon.identity.access import (
    UnknownRole,
    create_role,
    delete_role,
    load_role_scopes,
    load_role_write_scopes,
    set_role_scopes,
    set_role_write_scopes,
    viewer_for_roles_db,
    viewer_from_db,
    write_rules_for_roles_db,
)
from canon.identity.users import create_user


def test_no_role_can_write_anything_until_an_admin_says_so(conn):
    assert load_role_write_scopes(conn) == {}
    for role in ("dev", "qa", "product", "ops"):
        assert viewer_for_roles_db(conn, [role]).has_write_grant is False


def test_write_rules_are_normalized_like_read_rules(conn):
    got = set_role_write_scopes(
        conn,
        "dev",
        [("program/apis/", True), ("./program\\apis", True), ("program/apis/crm", False)],
    )
    assert got == (("program/apis/crm", False), ("program/apis", True))
    assert load_role_write_scopes(conn) == {"dev": (("program/apis", True), ("program/apis/crm", False))}


def test_a_repeated_prefix_lets_deny_win(conn):
    assert set_role_write_scopes(conn, "dev", [("program", True), ("program", False)]) == (
        ("program", False),
    )


def test_unknown_roles_are_refused(conn):
    with pytest.raises(UnknownRole):
        set_role_write_scopes(conn, "ceo", [("program", True)])


def test_write_rules_and_read_rules_are_separate_tables(conn):
    before = load_role_scopes(conn)
    set_role_write_scopes(conn, "dev", [("program", True)])
    assert load_role_scopes(conn) == before
    set_role_scopes(conn, "dev", [("llm", True)])
    assert load_role_write_scopes(conn)["dev"] == (("program", True),)


def test_the_viewer_from_the_database_carries_write_rules_and_is_read_only_by_default(conn):
    create_user(conn, "lisi", "pw", roles=["dev"])
    set_role_write_scopes(conn, "dev", [("program/apis", True)])
    viewer = viewer_from_db(conn, "lisi")
    assert viewer.write_scopes == (("dev", (("program/apis", True),)),)
    assert viewer.write_allowed is False and viewer.token_name is None
    assert viewer.write_granted("program/apis/crm") is True
    assert viewer.can_write_dir("program/apis/crm") is False, "没说能写就是只读"

    rw = viewer_from_db(conn, "lisi", write_allowed=True, token_name="lisi-laptop")
    assert rw.can_write_dir("program/apis/crm") is True
    assert rw.can_write_dir("program/databases") is False
    assert rw.token_name == "lisi-laptop"


def test_write_rules_for_roles_db_fills_missing_roles_with_nothing(conn):
    set_role_write_scopes(conn, "dev", [("program", True)])
    assert write_rules_for_roles_db(conn, ["dev", "qa"]) == {"dev": (("program", True),), "qa": ()}


def test_the_admin_preview_viewer_carries_write_rules(conn):
    set_role_write_scopes(conn, "qa", [("program/apis", True)])
    preview = viewer_for_roles_db(conn, ["qa"])
    assert preview.write_granted("program/apis/crm") is True
    assert preview.can_write_dir("program/apis/crm") is False, "预览只读"


def test_deleting_a_role_drops_its_write_rules_too(conn):
    create_role(conn, "analyst")
    set_role_write_scopes(conn, "analyst", [("llm", True)])
    delete_role(conn, "analyst")
    assert (
        conn.execute("SELECT count(*) FROM role_write_scope WHERE role = 'analyst'").fetchone()[0]
        == 0
    )
