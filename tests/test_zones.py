"""分区就是目录：名字怎么来、落点怎么拼。"""

import pytest

from canon.core.layout import FREE, parse_layout
from canon.core.zones import BadPath, path_in_zone

DECLARED = parse_layout('[[section]]\npath = "program"\n[[section]]\npath = "program/apis"\nkind = "api"\n')


@pytest.mark.parametrize(
    ("path", "free", "declared"),
    [
        ("README.md", ".", "."),
        ("guides/快速上手.md", "guides", "guides"),
        ("program/apis/crm/a.md", "program", "program/apis"),
        ("program/apis2/a.md", "program", "program"),
        ("program/a.md", "program", "program"),
    ],
)
def test_a_zone_is_the_declared_directory_or_the_top_level_one(path, free, declared):
    assert FREE.zone_for(path) == free
    assert DECLARED.zone_for(path) == declared


@pytest.mark.parametrize(
    ("zone", "sub", "expected"),
    [
        (".", None, "a.md"),
        (".", "新目录/子目录", "新目录/子目录/a.md"),
        ("program/apis", "crm", "program/apis/crm/a.md"),
        ("guides", "", "guides/a.md"),
    ],
)
def test_a_landing_is_zone_plus_directory_plus_name(zone, sub, expected):
    assert path_in_zone(zone, sub, "a.md") == expected


@pytest.mark.parametrize(
    ("zone", "sub", "name"),
    [("guides", "../secret", "a.md"), ("../x", "", "a.md"), ("guides", "a//b", "a.md"), ("guides", "", "../a.md"), ("guides", "", "")],
)
def test_a_landing_never_leaves_the_zone(zone, sub, name):
    with pytest.raises(BadPath):
        path_in_zone(zone, sub, name)
