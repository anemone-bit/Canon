"""目录前缀判定：递归、最长前缀说话、deny、多角色并集。

与其测试节的 1/2/3/4 条。
"""

from canon.core.scopes import (
    ALL,
    RESERVED,
    ROOT,
    decide,
    dir_for_path,
    explain,
    normalize_prefix,
    visible_dirs,
    visible_dirs_multi,
)

DIRS = [
    ROOT,
    "business_documentation/platform/crm",
    "business_documentation/platform/ekyc",
    "program/apis/crm",
    "program/apis/beta自测",
    "program/databases",
    "program/pages",
    "requirements/analysis",
    "llm/services",
    "sensitive",
]


def test_dir_for_path_puts_root_docs_in_the_root_bucket():
    assert dir_for_path("00-目录细则.md") == ROOT
    assert dir_for_path("AGENTS.md") == ROOT
    assert dir_for_path("program/apis/crm/crm-Customer.md") == "program/apis/crm"
    assert dir_for_path("./program/pages/x.md") == "program/pages"
    assert dir_for_path("program\\apis\\crm\\x.md") == "program/apis/crm"


def test_normalize_prefix_keeps_reserved_and_strips_the_rest():
    assert normalize_prefix(" * ") == ALL
    assert normalize_prefix("") == ROOT
    assert normalize_prefix(".") == ROOT
    assert normalize_prefix("program/apis/") == "program/apis"
    assert normalize_prefix("./program\\apis") == "program/apis"


def test_parent_prefix_covers_children_recursively():
    got = visible_dirs(DIRS, [("program", True)])
    assert got == {
        "program/apis/crm",
        "program/apis/beta自测",
        "program/databases",
        "program/pages",
    }


def test_new_subdirectory_is_covered_without_touching_config():
    """与旧 zone 模型最大的行为差异：父目录授权自动罩住后来新建的子目录。"""
    rules = [("business_documentation", True)]
    before = visible_dirs(DIRS, rules)
    after = visible_dirs([*DIRS, "business_documentation/platform/新服务"], rules)
    assert after - before == {"business_documentation/platform/新服务"}


def test_root_prefix_does_not_recurse():
    assert visible_dirs(DIRS, [(ROOT, True)]) == {ROOT}


def test_star_covers_everything_including_root():
    assert visible_dirs(DIRS, [(ALL, True)]) == set(DIRS)


def test_longest_prefix_wins_so_deny_can_carve_out():
    rules = [("program", True), ("program/databases", False)]
    got = visible_dirs(DIRS, rules)
    assert "program/databases" not in got
    assert {"program/apis/crm", "program/pages"} <= got


def test_a_deeper_allow_flips_a_deny_back():
    rules = [
        ("program", True),
        ("program/apis", False),
        ("program/apis/beta自测", True),
    ]
    got = visible_dirs(DIRS, rules)
    assert "program/apis/beta自测" in got
    assert "program/apis/crm" not in got


def test_nothing_matches_means_invisible():
    assert visible_dirs(DIRS, [("requirements", True)]) == {"requirements/analysis"}
    ok, rule = decide("sensitive", [("requirements", True)])
    assert (ok, rule) == (False, None)


def test_multiple_roles_take_the_union_so_deny_never_wins_across_roles():
    """一个人挂两个角色：A 扣掉库表结构、B 放行整个 program → 仍然可见。"""
    rules_by_role = {
        "a": [("program", True), ("program/databases", False)],
        "b": [("program", True)],
    }
    got = visible_dirs_multi(DIRS, rules_by_role)
    assert "program/databases" in got


def test_private_is_just_an_ordinary_directory_name_now():
    """私有区移除后，private 不再是保留前缀：它就是一个叫 private 的目录。"""
    assert "private" not in RESERVED
    assert normalize_prefix("private/") == "private"
    assert visible_dirs(["private/notes", "program/apis"], [("private", True)]) == {"private/notes"}


def test_explain_says_which_rule_decided_it():
    rules = {"dev": [("program", True), ("program/databases", False)]}
    assert "继承自 `program`" in explain("program/apis/crm", rules)
    assert "扣掉" in explain("program/databases", rules)
    assert "不可见" in explain("sensitive", rules)
    assert "没有任何规则命中" in explain("sensitive", rules)
    assert "全库" in explain("sensitive", {"admin": [(ALL, True)]})
