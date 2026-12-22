"""写权限的穷举矩阵（100%，这是安全边界）。

维度：角色读规则 × 写规则 × token 类型 × 目录，外加「是不是 admin」。口径：

    能写 = 这次请求可写 ∧ 看得见 ∧（admin ∨ 写规则最长前缀放行）

期望值由本文件里**另写的一份**最长前缀判定（``_longest``）算出来，不调 ``core.scopes.decide``
——拿实现去验实现，错了也是一起错。
"""

from __future__ import annotations

import itertools

import pytest

from canon.core.scopes import ALL, ROOT
from canon.identity.access import Viewer, viewer_for

DIRS = (
    ROOT,
    "program",
    "program/apis",
    "program/apis/crm",
    "program/databases",
    "business_documentation/platform/crm",
    "llm/services",
    "sensitive",
    "将来/新目录",
)

READS = {
    "全库": ((ALL, True),),
    "program": (("program", True),),
    "program 扣 databases": (("program", True), ("program/databases", False)),
    "业务": ((ROOT, True), ("business_documentation", True)),
    "无": (),
}
WRITES = {
    "无": (),
    "全库": ((ALL, True),),
    "program": (("program", True),),
    "apis": (("program/apis", True),),
    "program 扣 apis": (("program", True), ("program/apis", False)),
    "业务": (("business_documentation", True),),
    # triage 第 34 行：根级 `.` 写规则——根级、不递归（和读规则 core.scopes.matches 对
    # ROOT 的语义一致），补全写权限矩阵的这一行。
    "根级": ((ROOT, True),),
}
#: token 类型 → 这一次请求能不能写
TOKENS = {"网页会话": True, "可写 token": True, "只读 token": False}


def _longest(directory: str, rules) -> bool:
    """独立实现的单角色最长前缀判定：``*`` 最弱，``.`` 只管根级、不递归，其余按段数。"""
    best, verdict = -1, False
    for prefix, allow in rules:
        if prefix == ALL:
            score = 0
        elif prefix == ROOT:
            if directory != ROOT:
                continue
            score = 1
        else:
            if directory == ROOT or not (
                directory == prefix or directory.startswith(prefix + "/")
            ):
                continue
            score = prefix.count("/") + 2
        if score > best:
            best, verdict = score, allow
    return verdict


def _viewer(read, write, allowed, *, admin=False, allowlist=None):
    role = "admin" if admin else "r"
    return Viewer(
        user_id="u",
        roles=(role,),
        scopes=((role, READS[read]),),
        write_scopes=((role, WRITES[write]),),
        write_allowed=allowed,
        dir_allowlist=allowlist,
    )


@pytest.mark.parametrize("admin", [False, True], ids=["非admin", "admin"])
@pytest.mark.parametrize("token", sorted(TOKENS))
@pytest.mark.parametrize("write", sorted(WRITES))
@pytest.mark.parametrize("read", sorted(READS))
def test_write_is_request_allowed_and_visible_and_granted(read, write, token, admin):
    viewer = _viewer(read, write, TOKENS[token], admin=admin)
    for d in DIRS:
        visible = _longest(d, READS[read])
        granted = visible and (admin or _longest(d, WRITES[write]))
        assert viewer.can_see_dir(d) is visible, (read, d)
        assert viewer.write_granted(d) is granted, (read, write, admin, d)
        assert viewer.can_write_dir(d) is (TOKENS[token] and granted), (read, write, token, admin, d)


@pytest.mark.parametrize("write", sorted(WRITES))
@pytest.mark.parametrize("read", sorted(READS))
def test_an_invisible_directory_is_never_writable(read, write):
    for admin in (False, True):
        viewer = _viewer(read, write, True, admin=admin)
        for d in DIRS:
            if not viewer.can_see_dir(d):
                assert viewer.can_write_dir(d) is False, (read, write, admin, d)
                assert viewer.write_granted(d) is False, (read, write, admin, d)


def test_a_read_only_token_cannot_write_anywhere_even_for_admin():
    viewer = _viewer("全库", "全库", False, admin=True)
    assert viewer.has_write_grant is True
    assert viewer.can_write_any is False
    assert not any(viewer.can_write_dir(d) for d in DIRS)


def test_admin_writes_everything_it_sees_without_any_write_rule():
    viewer = _viewer("全库", "无", True, admin=True)
    assert all(viewer.can_write_dir(d) for d in DIRS)


def test_a_write_rule_outside_the_read_scope_grants_nothing():
    viewer = _viewer("program", "业务", True)
    assert viewer.can_see_dir("business_documentation/platform/crm") is False
    assert viewer.can_write_dir("business_documentation/platform/crm") is False


def test_write_rules_take_the_union_across_roles():
    viewer = Viewer(
        user_id="u",
        roles=("a", "b"),
        scopes=(("a", (("program", True),)), ("b", (("program", True),))),
        write_scopes=(
            ("a", (("program", True), ("program/apis", False))),
            ("b", (("program/apis", True),)),
        ),
        write_allowed=True,
    )
    assert viewer.can_write_dir("program/apis/crm"), "a 扣掉的，b 放行了照样能写（并集）"
    assert viewer.can_write_dir("program/databases")


def test_visibility_from_one_role_and_a_write_rule_from_another_combine():
    """公式：看得见（任一角色）且任一角色的写规则放行。"""
    viewer = Viewer(
        user_id="u",
        roles=("a", "b"),
        scopes=(("a", (("business_documentation", True),)), ("b", (("program", True),))),
        write_scopes=(("a", (("program/apis", True),)), ("b", ())),
        write_allowed=True,
    )
    assert viewer.can_write_dir("program/apis/crm") is True
    assert viewer.can_write_dir("business_documentation/platform/crm") is False


def test_two_roles_combine_exhaustively():
    """多角色的全组合（并集）：两个非 admin 角色各取一套读规则与写规则，
    (READS × WRITES)² = 900 组 × 9 个目录。期望公式：任一角色看得见 ∧ 任一角色的写规则放行。"""
    reads, writes = sorted(READS), sorted(WRITES)
    for ra, wa, rb, wb in itertools.product(reads, writes, reads, writes):
        viewer = Viewer(
            user_id="u",
            roles=("a", "b"),
            scopes=(("a", READS[ra]), ("b", READS[rb])),
            write_scopes=(("a", WRITES[wa]), ("b", WRITES[wb])),
            write_allowed=True,
        )
        for d in DIRS:
            visible = _longest(d, READS[ra]) or _longest(d, READS[rb])
            granted = visible and (_longest(d, WRITES[wa]) or _longest(d, WRITES[wb]))
            assert viewer.can_see_dir(d) is visible, (ra, rb, d)
            assert viewer.can_write_dir(d) is granted, (ra, wa, rb, wb, d)


@pytest.mark.parametrize(
    "write,expected",
    [
        ("无", False),
        ("全库", True),
        ("program", True),
        ("apis", True),
        ("program 扣 apis", True),
        ("业务", True),
        ("根级", True),
    ],
)
def test_has_write_grant_follows_the_rules(write, expected):
    assert _viewer("全库", write, True).has_write_grant is expected
    assert _viewer("全库", write, True).can_write_any is expected
    assert _viewer("全库", write, False).can_write_any is False, "只读请求一律写不了"


def test_a_root_write_rule_is_root_level_and_not_recursive():
    """triage 第 34 行：根级 ``.`` 写规则只管根级文档，不递归到任何子目录——和读规则
    （``core.scopes.matches`` 对 ``ROOT`` 的语义：``directory == ROOT``，不递归）完全一致。
    只给这一条写规则：能写根级文档，写不进任何子目录。"""
    viewer = _viewer("全库", "根级", True)
    assert viewer.can_write_dir(ROOT) is True
    for d in DIRS:
        if d != ROOT:
            assert viewer.can_write_dir(d) is False, d


def test_deny_only_rules_are_no_grant():
    viewer = Viewer(
        user_id="u",
        roles=("r",),
        scopes=(("r", ((ALL, True),)),),
        write_scopes=(("r", (("program", False),)),),
        write_allowed=True,
    )
    assert viewer.has_write_grant is False


def test_flat_write_scopes_for_display():
    assert _viewer("全库", "无", True, admin=True).flat_write_scopes == ((ALL, True),)
    viewer = Viewer(
        user_id="u",
        roles=("a", "b"),
        scopes=(),
        write_scopes=(("a", (("program", True), ("program/apis", False))), ("b", (("program/apis", True),))),
    )
    assert viewer.flat_write_scopes == (("program", True), ("program/apis", True))


def test_viewer_for_is_read_only_unless_told():
    assert viewer_for("u", ["admin"]).can_write_any is False
    rw = viewer_for("u", ["dev"], write_allowed=True, write_rules={"dev": (("program", True),)})
    assert rw.can_write_dir("program/apis/crm") is True
    assert rw.can_write_dir("llm/services") is False


# ── 目录白名单（给预处理 agent 收窄） ────────────────────────
def test_a_dir_allowlist_narrows_even_an_admin(indexed_mini):
    from canon.query.docs import get_doc, list_docs, visible_dirs

    conn, _ = indexed_mini
    narrowed = Viewer(
        user_id="canon-triage",
        roles=("admin",),
        scopes=(("admin", ((ALL, True),)),),
        dir_allowlist=frozenset({"program/apis/crm"}),
    )
    assert narrowed.unrestricted is False, "带白名单就不算不受限，查询层不许省掉那道 WHERE"
    assert visible_dirs(conn, narrowed) == frozenset({"program/apis/crm"})
    assert {d.basename for d in list_docs(conn, viewer=narrowed)} == {"crm-Customer"}
    assert get_doc(conn, viewer=narrowed, basename="crm-库表结构") is None
    assert narrowed.can_see_dir("program/databases") is False
    assert narrowed.can_write_dir("program/apis/crm") is False, "预处理 agent 恒只读"


def test_an_allowlist_never_widens(indexed_mini):
    from canon.query.docs import get_doc

    conn, _ = indexed_mini
    product = viewer_for("p", ["product"])
    narrowed = Viewer(
        user_id=product.user_id,
        roles=product.roles,
        scopes=product.scopes,
        dir_allowlist=frozenset({"program/apis/crm", "business_documentation/platform/crm"}),
    )
    assert narrowed.can_see_dir("program/apis/crm") is False
    assert get_doc(conn, viewer=narrowed, basename="crm-Customer") is None
    assert get_doc(conn, viewer=narrowed, basename="crm-业务与数据流转") is not None


def test_the_allowlist_reaches_search(indexed_mini):
    from canon.query.docs import visible_dirs
    from canon.query.search import Fts5SearchBackend

    conn, _ = indexed_mini
    narrowed = Viewer(
        user_id="t",
        roles=("admin",),
        scopes=(("admin", ((ALL, True),)),),
        dir_allowlist=frozenset({"program/databases"}),
    )
    hits = Fts5SearchBackend(conn).search("crm", dirs=visible_dirs(conn, narrowed), limit=50).hits
    assert hits, "这篇本来就能搜到"
    assert {h.basename for h in hits} == {"crm-库表结构"}
