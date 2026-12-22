"""落库署名：作者身份、commit 正文与 git 标准署名行。"""

from __future__ import annotations

import pytest

from conftest import parse_trailers
from canon.identity.users import create_user
from canon.writeback.attribution import CHANGE_TYPES, Attribution, commit_message, identity


def _msg(conn, attribution, **kw):
    args = {"subject": "改一笔", "body": "", "sources": [], "domain": "canon.local"}
    args.update(kw)
    return commit_message(conn, attribution=attribution, **args)


def test_identity_uses_the_display_name_and_the_configured_domain(conn):
    create_user(conn, "lisi", "pw", roles=["dev"], display_name="李四")
    assert identity(conn, "lisi", "canon.local") == "李四 <lisi@canon.local>"
    assert identity(conn, "ghost", "corp.example") == "ghost <ghost@corp.example>"


def test_an_empty_display_name_falls_back_to_the_username(conn):
    create_user(conn, "wang", "pw", roles=["dev"])
    conn.execute("UPDATE user SET display_name = '' WHERE username = 'wang'")
    assert identity(conn, "wang", "canon.local") == "wang <wang@canon.local>"


def test_names_that_would_break_the_header_are_cleaned(conn):
    create_user(conn, "zhang san", "pw", roles=["dev"], display_name="张三 <boss>\n")
    assert identity(conn, "zhang san", "canon.local") == "张三 boss <zhang_san@canon.local>"


def test_the_spec_example_round_trips_through_git_interpret_trailers(conn):
    create_user(conn, "zhangsan", "pw", roles=["dev"], display_name="张三")
    create_user(conn, "lisi", "pw", roles=["dev"], display_name="李四")
    msg = _msg(
        conn,
        Attribution(
            change_type="contribution",
            author="lisi",
            contribution_id=42,
            reported_by="zhangsan",
            reviewed_by="lisi",
            edited_by="lisi",
            agent="canon-triage (deepseek-chat)",
            draft_edited=True,
        ),
        subject="修正 crm-业务与数据流转 的状态枚举说明（贡献 #42）",
        body="状态枚举少了一个值",
        sources=[
            {"kind": "source", "value": "acme.crm@3f9c21a src/main/java/OrderStatus.java:18", "note": ""},
            {"kind": "commit", "value": "3f9c21a", "note": ""},
        ],
    )
    assert msg.startswith("kb: 修正 crm-业务与数据流转 的状态枚举说明（贡献 #42）\n\n状态枚举少了一个值\n\n")
    assert (
        "依据：\n  - source: acme.crm@3f9c21a src/main/java/OrderStatus.java:18\n  - commit: 3f9c21a"
        in msg
    )
    assert parse_trailers(msg) == {
        "Change-Type": ["contribution"],
        "Contribution": ["42"],
        "Reported-by": ["张三 <zhangsan@canon.local>"],
        "Reviewed-by": ["李四 <lisi@canon.local>"],
        "Edited-by": ["李四 <lisi@canon.local>"],
        "Agent": ["canon-triage (deepseek-chat)"],
        "Draft-Edited": ["true"],
    }


@pytest.mark.parametrize("change_type", CHANGE_TYPES)
def test_change_type_is_always_there(conn, change_type):
    assert parse_trailers(_msg(conn, Attribution(change_type=change_type, author="u")))["Change-Type"] == [
        change_type
    ]


def test_an_unknown_change_type_is_a_programming_error(conn):
    with pytest.raises(ValueError):
        _msg(conn, Attribution(change_type="sneaky", author="u"))


def test_the_trailer_order_is_fixed(conn):
    msg = _msg(
        conn,
        Attribution(
            change_type="proposal",
            author="a",
            edited_by="e",
            reported_by="r",
            proposed_by="p",
            reviewed_by="v",
            agent="claude-code/2.0 (token: t)",
            contribution_id=1,
            proposal_id=2,
            draft_edited=True,
        ),
        overridden=("frontmatter_fields",),
    )
    assert list(parse_trailers(msg)) == [
        "Change-Type",
        "Contribution",
        "Proposal",
        "Reported-by",
        "Proposed-by",
        "Reviewed-by",
        "Edited-by",
        "Agent",
        "Draft-Edited",
        "Gates-Overridden",
    ]


def test_overridden_gates_are_recorded(conn):
    msg = _msg(
        conn,
        Attribution(change_type="admin", author="boss", edited_by="boss"),
        overridden=("frontmatter_fields", "links_resolve"),
    )
    assert parse_trailers(msg)["Gates-Overridden"] == ["frontmatter_fields, links_resolve"]


def test_a_body_with_a_dash_line_does_not_hide_the_trailers(conn):
    msg = _msg(conn, Attribution(change_type="direct", author="u", edited_by="u"), body="上面\n---\n下面")
    assert parse_trailers(msg)["Change-Type"] == ["direct"]
    assert "\n ---\n" in msg, "正文里的 --- 前面补了一个空格"


def test_an_agent_value_cannot_smuggle_another_trailer(conn):
    msg = _msg(conn, Attribution(change_type="direct", author="u", agent="evil\nChange-Type: admin"))
    got = parse_trailers(msg)
    assert got["Change-Type"] == ["direct"]
    assert got["Agent"] == ["evil Change-Type: admin"]


def test_the_subject_gets_exactly_one_kb_prefix_and_one_line(conn):
    msg = _msg(conn, Attribution(change_type="direct", author="u"), subject="kb: 第一行\n第二行")
    assert msg.splitlines()[0] == "kb: 第一行 第二行"
    long = _msg(conn, Attribution(change_type="direct", author="u"), subject="长" * 300)
    head = long.splitlines()[0]
    assert len(head) <= len("kb: ") + 120 and head.endswith("…")


def test_no_sources_means_no_evidence_paragraph(conn):
    msg = _msg(conn, Attribution(change_type="direct", author="u"))
    assert "依据" not in msg
    assert msg == "kb: 改一笔\n\nChange-Type: direct\n"
