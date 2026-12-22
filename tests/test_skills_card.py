"""技能包的版本号、SKILL.md frontmatter、canon-skill.toml、安装卡：纯函数。"""

from __future__ import annotations

import pytest

from canon.skills.card import (
    CHANGES_MAX,
    ITEM_MAX,
    LIST_MAX,
    NAME_RE,
    RESERVED_NAMES,
    SETUP_MAX,
    CardError,
    normalize,
    parse_semver,
    parse_toml,
    prefill,
    skill_md_meta,
    suggest_version,
    validate,
    version_file,
)


def test_constants():
    assert RESERVED_NAMES == {"upload", "uploads", "dl", "install-prompt"}
    assert (CHANGES_MAX, ITEM_MAX, SETUP_MAX, LIST_MAX) == (500, 200, 4000, 20)
    assert NAME_RE.fullmatch("my-tester") and not NAME_RE.fullmatch("-x")


def test_semver():
    assert parse_semver("1.2.0") == (1, 2, 0)
    assert parse_semver("0.0.0") == (0, 0, 0)
    assert parse_semver("10.20.30") == (10, 20, 30)
    for bad in ("1.2", "v1.2.0", "01.2.0", "1.2.0-beta", "1.2.0\n", " 1.2.0", "１.２.０", "", None, 3, ["1.2.0"]):
        assert parse_semver(bad) is None, bad


def test_suggest_version():
    assert suggest_version([]) == "1.0.0"
    assert suggest_version(["1.0.0", "1.2.3", "1.1.9"]) == "1.2.4"
    assert suggest_version(["1.9.9", "1.10.0"]) == "1.10.1"
    assert suggest_version(iter(["0.1.0"])) == "0.1.1"
    # 不合格的串不参与
    assert suggest_version(["junk", "2.0.0", ""]) == "2.0.1"
    assert suggest_version(["junk"]) == "1.0.0"


_GOOD = "---\nname: my-tester\ndescription: 描述\n---\n# 正文\n\n内容\n"


def test_skill_md_meta_ok_and_failures():
    assert skill_md_meta(_GOOD) == ("my-tester", "描述", "# 正文\n\n内容\n")
    assert skill_md_meta(_GOOD.replace("\n", "\r\n"))[:2] == ("my-tester", "描述")
    assert skill_md_meta("﻿" + _GOOD)[0] == "my-tester"
    bad = [
        "# 没有 frontmatter\n",
        "---\ndescription: 描述\n---\nx",
        "---\nname: FM_Tester\ndescription: 描述\n---\nx",
        "---\nname: " + "a" * 65 + "\ndescription: 描述\n---\nx",
        "---\nname: uploads\ndescription: 描述\n---\nx",
        "---\nname: dl\ndescription: 描述\n---\nx",
        "---\nname: my-tester\n---\nx",
        "---\nname: my-tester\ndescription: \"  \"\n---\nx",
        "---\nname: 123\ndescription: 描述\n---\nx",
        "---\nname: my-tester\ndescription: [1, 2]\n---\nx",
        "---\nname: -bad\ndescription: 描述\n---\nx",
    ]
    for text in bad:
        with pytest.raises(CardError):
            skill_md_meta(text)
    assert skill_md_meta("---\nname: " + "a" * 64 + "\ndescription: d\n---\n")[0] == "a" * 64
    assert skill_md_meta("---\nname: 0day\ndescription: d\n---\n")[0] == "0day"


def test_skill_md_error_messages_say_what_is_missing():
    with pytest.raises(CardError, match="name"):
        skill_md_meta("---\ndescription: d\n---\n")
    with pytest.raises(CardError, match="description"):
        skill_md_meta("---\nname: ok\n---\n")
    with pytest.raises(CardError, match="frontmatter"):
        skill_md_meta("hello")
    with pytest.raises(CardError, match="uploads"):
        skill_md_meta("---\nname: uploads\ndescription: d\n---\n")


def test_toml_ok_returns_only_known_fields():
    text = (
        'version = "1.1.0"\nchanges = "改了"\nneeds_canon = true\nrequires = ["Python ≥ 3.11"]\n'
        'setup = """\n步骤\n"""\ncheck = "mytest envs"\nuser_todo = ["去拿凭据"]\nrecommends = ["my-datafinder"]\n'
    )
    assert parse_toml(text) == {
        "version": "1.1.0", "changes": "改了", "needs_canon": True, "requires": ["Python ≥ 3.11"],
        "setup": "步骤\n", "check": "mytest envs", "user_todo": ["去拿凭据"], "recommends": ["my-datafinder"],
    }
    assert parse_toml("") == {}
    assert parse_toml('changes = "x"') == {"changes": "x"}


def test_toml_unknown_keys_are_ignored():
    assert parse_toml('version = "1.0.0"\nfoo = 3\n[extra]\nbar = 1\n') == {"version": "1.0.0"}


def test_toml_syntax_error_reports_line():
    with pytest.raises(CardError) as info:
        parse_toml('version = "1.0.0"\nchanges = "ok"\nrequires = [\n')
    assert info.value.line is not None
    with pytest.raises(CardError) as info:
        parse_toml('version = "1.0.0"\nchanges = "ok"\nthis is not toml\n')
    assert info.value.line == 3
    assert "3" in str(info.value) or info.value.line == 3


def test_toml_type_error_reports_line():
    with pytest.raises(CardError) as info:
        parse_toml('version = "1.0.0"\nneeds_canon = "yes"\n')
    assert info.value.line == 2 and "needs_canon" in str(info.value)
    with pytest.raises(CardError) as info:
        parse_toml('requires = "not a list"\n')
    assert info.value.line == 1 and "requires" in str(info.value)
    with pytest.raises(CardError) as info:
        parse_toml('\n\nrecommends = [1, 2]\n')
    assert info.value.line == 3
    with pytest.raises(CardError) as info:
        parse_toml("changes = 5\n")
    assert info.value.line == 1


def test_toml_too_long_reports_line():
    with pytest.raises(CardError) as info:
        parse_toml('version = "1.0.0"\n# 注释\nchanges = "' + "改" * (CHANGES_MAX + 1) + '"\n')
    assert info.value.line == 3 and "changes" in str(info.value)
    with pytest.raises(CardError) as info:
        parse_toml('requires = ["' + "x" * (ITEM_MAX + 1) + '"]\n')
    assert info.value.line == 1
    # 恰好在上限上是好的
    assert parse_toml('changes = "' + "改" * CHANGES_MAX + '"\n')["changes"] == "改" * CHANGES_MAX


def test_toml_bad_version_and_names():
    with pytest.raises(CardError) as info:
        parse_toml('changes = "x"\nversion = "v1"\n')
    assert info.value.line == 2 and "version" in str(info.value)
    with pytest.raises(CardError) as info:
        parse_toml('recommends = ["Bad_Name"]\n')
    assert info.value.line == 1


def test_toml_too_many_items():
    items = ", ".join(f'"a{i}"' for i in range(LIST_MAX + 1))
    with pytest.raises(CardError) as info:
        parse_toml(f"user_todo = [{items}]\n")
    assert info.value.line == 1


def test_version_file():
    assert version_file("1.3.0\n") == "1.3.0"
    assert version_file("  1.3.0  \r\n") == "1.3.0"
    assert version_file("﻿1.3.0") == "1.3.0"
    for bad in ("v1.3.0", "1.3", "", "1.3.0\n1.4.0", "hello"):
        assert version_file(bad) is None, bad


def test_validate_form_card():
    assert validate({}) == []
    assert validate(normalize(None)) == []
    assert len(validate({"requires": "abc"})) == 1
    assert len(validate({"requires": ["x" * (ITEM_MAX + 1)]})) == 1
    assert len(validate({"recommends": ["Bad_Name"]})) == 1
    assert len(validate({"needs_canon": "yes"})) == 1
    assert len(validate({"needs_canon": 1})) == 1  # 整数不是布尔
    assert len(validate({"changes": "x" * (CHANGES_MAX + 1)})) == 1
    assert len(validate({"setup": "x" * (SETUP_MAX + 1)})) == 1
    assert len(validate({"check": "x" * 501})) == 1
    assert len(validate({"user_todo": ["x" * 501]})) == 1
    assert len(validate({"user_todo": ["a"] * (LIST_MAX + 1)})) == 1
    assert len(validate({"requires": [1]})) == 1
    # 各一条
    assert len(validate({"requires": "abc", "recommends": ["Bad_Name"], "needs_canon": "x"})) == 3
    # 认不得的键忽略
    assert validate({"foo": object()}) == []
    # 刚好在上限上
    assert validate({"changes": "x" * CHANGES_MAX, "requires": ["x" * ITEM_MAX] * LIST_MAX}) == []


def test_prefill_priority():
    toml = {"version": "2.0.0", "setup": "来自 toml", "needs_canon": True}
    previous = {"version": "1.0.0", "changes": "上一版的改动", "setup": "上一版的 setup", "check": "上一版自检",
                "requires": ["上一版"], "needs_canon": False, "user_todo": [], "recommends": ["x"]}
    got = prefill(toml=toml, version_file="1.5.0", previous=previous, suggested="1.0.1")
    assert got["version"] == "2.0.0"
    assert got["setup"] == "来自 toml" and got["needs_canon"] is True
    assert got["check"] == "上一版自检" and got["requires"] == ["上一版"] and got["recommends"] == ["x"]
    assert got["changes"] == ""  # changes 不从上一版来
    assert set(got) == set(normalize(None))

    got = prefill(toml={}, version_file="1.5.0", previous=None, suggested="1.0.1")
    assert got["version"] == "1.5.0"
    got = prefill(toml=None, version_file=None, previous=None, suggested="1.0.1")
    assert got == {**normalize(None), "version": "1.0.1"}
    # toml 的 changes 要
    assert prefill(toml={"changes": "新"}, version_file=None, previous={"changes": "旧"}, suggested="1.0.0")["changes"] == "新"


def test_prefill_does_not_share_lists_with_inputs():
    previous = {"requires": ["a"]}
    got = prefill(toml=None, version_file=None, previous=previous, suggested="1.0.0")
    got["requires"].append("b")
    assert previous["requires"] == ["a"]


def test_normalize_fills_defaults():
    assert normalize(None) == {"version": "", "changes": "", "needs_canon": False, "requires": [],
                               "setup": "", "check": "", "user_todo": [], "recommends": []}
    got = normalize({"version": "1.0.0", "requires": ["a"], "needs_canon": True, "foo": 1})
    assert got["version"] == "1.0.0" and got["requires"] == ["a"] and got["needs_canon"] is True
    assert "foo" not in got and got["setup"] == ""
    # 类型不对的值退回默认，不抛
    assert normalize({"requires": "abc", "needs_canon": "yes", "changes": 3})["requires"] == []
    assert normalize({"needs_canon": "yes"})["needs_canon"] is False
