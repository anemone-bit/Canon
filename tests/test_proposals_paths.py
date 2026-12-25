"""落点、删除、移动：提案能动的三件新事。

盯两条线：

1. **落点不能跨 zone**。库里 92% 的文档在两层以上，所以提案必须能指定子目录；
   而一旦能指定路径，就必须证明它构造不出跨 zone 的落点——那等于绕过硬墙写入。
2. **删除与改名要先问「谁还指着它」**。前六道闸门问的都是「新内容合不合规」，
   对没有新内容的提案无从下手；漏掉第七道，一次删除就是一次批量制造断链。
"""

from __future__ import annotations

import pytest

from canon.core.zones import BadPath, path_in_zone
from canon.identity.access import viewer_for
from canon.query.docs import zone_directories
from canon.writeback.proposals import Rejected, diff_for, submit

ADMIN = viewer_for("boss", ["admin"])
DEV = viewer_for("dev1", ["dev"])
PRODUCT = viewer_for("petra", ["product"])

GOOD_FM = (
    "---\nservice: crm\ncontroller: NewController\n"
    "evidence: 源码核实\nupdated: 2026-08-28\n---\n"
)
EVID = [{"kind": "source", "value": "src/Controllers/NewController.cs:42"}]
# 夹具里唯一一篇没有反链的普通文档。删除/移动的「顺利路径」都拿它试，
# 免得测的其实是反链闸门。
CLEAN = "crm-Customer"


def _create(conn, viewer=DEV, **kw):
    args = dict(
        kind="create",
        target_zone="program/apis",
        target_filename="crm-NewThing.md",
        content=GOOD_FM + "\n# 新东西\n",
        rationale="补一份漏掉的契约",
        evidence_refs=EVID,
    )
    args.update(kw)
    return submit(conn, viewer, **args)


# ── 落点 ──────────────────────────────────────────────────────


def test_create_lands_in_the_requested_subdirectory(indexed_mini):
    conn, _ = indexed_mini
    p = _create(conn, target_dir="member/profile")
    assert p.target_path == "program/apis/member/profile/crm-NewThing.md"
    assert p.target_dir == "member/profile"


def test_no_directory_means_straight_under_the_zone(indexed_mini):
    conn, _ = indexed_mini
    assert _create(conn).target_path == "program/apis/crm-NewThing.md"
    assert _create(conn, target_filename="crm-Other.md", target_dir="").target_path == (
        "program/apis/crm-Other.md"
    )


def test_the_md_suffix_is_added_for_you(indexed_mini):
    conn, _ = indexed_mini
    assert _create(conn, target_filename="crm-NoSuffix").target_path.endswith(
        "crm-NoSuffix.md"
    )


@pytest.mark.parametrize(
    "sub",
    ["..", "../..", "../../sensitive", "member/../../sensitive", "./..", "a/../../b"],
)
def test_a_directory_cannot_climb_out_of_its_zone(indexed_mini, sub):
    """能指定路径就必须证明指定不出别的 zone——否则等于绕过硬墙写入。"""
    conn, _ = indexed_mini
    with pytest.raises(Rejected):
        _create(conn, target_dir=sub)


def test_the_zone_is_verified_by_the_same_function_that_reads_paths(indexed_mini):
    """落点校验用的是 zone_for_path 的反向断言，不是另写一套字符串规则。"""
    with pytest.raises(BadPath):
        # program/xxx 不在 _PROGRAM_SUB 里，zone_for_path 判成 other
        path_in_zone("program/apis", "../xxx", "a.md")
    assert path_in_zone("program/apis", "member", "a.md") == "program/apis/member/a.md"


def test_a_filename_cannot_smuggle_a_path(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(Rejected):
        _create(conn, target_filename="member/crm-Sneaky.md")


def test_you_still_cannot_write_into_a_zone_you_cannot_see(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(Rejected, match="看不到"):
        _create(conn, viewer=PRODUCT, target_zone="program/apis", target_dir="member")


def test_the_directory_picker_only_offers_visible_zones(indexed_mini):
    """这份列表要发到浏览器里去，不能含看不到的目录。"""
    conn, _ = indexed_mini
    for role in ("admin", "dev", "qa", "product", "ops"):
        viewer = viewer_for(f"u-{role}", [role])
        for zone, subs in zone_directories(conn, viewer=viewer).items():
            assert viewer.can_see_dir(zone), f"{role} 拿到了看不见的 {zone}"
            for sub in subs:
                assert viewer.can_see_dir(f"{zone}/{sub}")


# ── 删除 ──────────────────────────────────────────────────────


def _delete(conn, basename, viewer=ADMIN, **kw):
    return submit(
        conn, viewer, kind="delete", target_basename=basename,
        rationale="过时了", **kw
    )


def test_delete_needs_no_evidence_but_still_needs_a_reason(indexed_mini):
    """删除不主张任何事实，「给出源码位置」在这里没有意义。"""
    conn, _ = indexed_mini
    p = _delete(conn, CLEAN)
    assert p.kind == "delete" and p.evidence_refs == []
    with pytest.raises(Rejected, match="rationale"):
        submit(conn, ADMIN, kind="delete", target_basename=CLEAN, rationale="  ")


def test_delete_is_blocked_when_something_still_links_to_it(indexed_mini):
    """一次删除就是一次批量制造断链——闸门 4 拦的正是这个。"""
    conn, _ = indexed_mini
    linked = conn.execute(
        "SELECT t.basename FROM link l JOIN doc t ON t.id = l.target_resolved "
        "JOIN doc s ON s.id = l.src_doc WHERE s.basename <> t.basename LIMIT 1"
    ).fetchone()
    assert linked, "夹具里得有一条真链接，否则这条断言什么都没测"
    with pytest.raises(Rejected) as err:
        _delete(conn, linked["basename"])
    assert "断链" in str(err.value)
    report = {g["gate"]: g for g in err.value.gate_report}
    assert report["inbound_links"]["ok"] is False


def test_delete_content_is_forced_empty(indexed_mini):
    """删除提案不该夹带内容——夹带了也不会被写进去，那就别存着骗人。"""
    conn, _ = indexed_mini
    p = _delete(conn, CLEAN, content="我偷偷塞点东西")
    assert p.content == ""


def test_delete_diff_shows_the_whole_file_going_away(indexed_mini):
    conn, _ = indexed_mini
    p = _delete(conn, CLEAN)
    diff = diff_for(conn, ADMIN, p)
    assert "+++ /dev/null" in diff
    body = diff.split("@@", 2)[-1]
    assert body.count("\n-") > 1
    assert "\n+" not in body, "全删的 diff 里不该有任何一行是新增"


# ── 移动 / 改名 ───────────────────────────────────────────────


def _move(conn, basename, viewer=ADMIN, **kw):
    return submit(
        conn, viewer, kind="move", target_basename=basename, rationale="放错地方了", **kw
    )


def test_moving_without_renaming_keeps_the_name(indexed_mini):
    conn, _ = indexed_mini
    p = _move(conn, CLEAN, target_dir="member")
    assert p.target_path == "program/apis/member/crm-Customer.md"


def test_moving_a_doc_with_only_bare_inbound_links_is_allowed(indexed_mini):
    """裸名链接按 basename 解析，换目录不影响它们——不该拦。"""
    conn, _ = indexed_mini
    row = conn.execute(
        "SELECT t.basename FROM link l JOIN doc t ON t.id = l.target_resolved "
        "JOIN doc s ON s.id = l.src_doc "
        "WHERE l.form = 'bare' AND s.basename <> t.basename LIMIT 1"
    ).fetchone()
    assert row, "夹具里得有裸名链接"
    p = _move(conn, row["basename"], target_dir="搬走了")
    report = {g["gate"]: g for g in p.gate_report}
    assert report["inbound_links"]["ok"] is True
    assert "裸名" in report["inbound_links"]["message"]


def test_renaming_a_linked_doc_is_blocked(indexed_mini):
    """改名动的是解析键，所有反链一起断。"""
    conn, _ = indexed_mini
    row = conn.execute(
        "SELECT t.basename FROM link l JOIN doc t ON t.id = l.target_resolved "
        "JOIN doc s ON s.id = l.src_doc WHERE s.basename <> t.basename LIMIT 1"
    ).fetchone()
    with pytest.raises(Rejected, match="断链"):
        _move(conn, row["basename"], target_filename="全新名字.md")


def test_moving_onto_an_occupied_name_is_blocked(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(Rejected, match="占用"):
        _move(conn, CLEAN, target_filename="crm-库表结构.md")


def test_move_diff_is_just_a_rename_header(indexed_mini):
    """内容没动，摆一屏没变的行只会淹掉真正的信息。"""
    conn, _ = indexed_mini
    p = _move(conn, CLEAN, target_dir="member")
    diff = diff_for(conn, ADMIN, p)
    assert diff.startswith("rename from ")
    assert "rename to program/apis/member/crm-Customer.md" in diff


def test_move_cannot_land_in_a_zone_you_cannot_see(indexed_mini):
    conn, _ = indexed_mini
    with pytest.raises(Rejected, match="看不到"):
        _move(conn, "REQ-1-示例-PRD", viewer=PRODUCT, target_zone="program/apis")


# ── 闸门的适用范围 ─────────────────────────────────────────────


def test_content_gates_do_not_fire_on_delete_or_move(indexed_mini):
    """「缺 frontmatter」对一条删除提案毫无意义，报出来只会淹掉真问题。"""
    conn, _ = indexed_mini
    for p in (
        _delete(conn, CLEAN),
        _move(conn, CLEAN, target_dir="member"),
    ):
        report = {g["gate"]: g for g in p.gate_report}
        for gate in ("frontmatter_fields", "links_resolve", "no_sensitive"):
            assert report[gate]["ok"] is True
            assert "不适用" in report[gate]["message"]


def test_inbound_gate_does_not_fire_on_create_or_edit(indexed_mini):
    conn, _ = indexed_mini
    report = {g["gate"]: g for g in _create(conn).gate_report}
    assert report["inbound_links"]["ok"] is True
    assert "不适用" in report["inbound_links"]["message"]


def test_the_gate_names_only_the_referrers_you_can_see(indexed_mini):
    """引用方可能在你看不到的目录里——点出数量，但不报名字。

    crm-业务与数据流转 被两篇链着：requirements/PRD 里的 PRD（产品看得见）与
    program/databases 里的 crm-库表结构（产品看不见）。
    """
    conn, _ = indexed_mini
    from canon.writeback.gates import run_gates

    blind = viewer_for("nobody", ["product"])
    payload = {"kind": "delete", "target_basename": "crm-业务与数据流转"}
    result = next(r for r in run_gates(conn, payload, blind) if r.gate == "inbound_links")
    assert result.ok is False
    assert "[[REQ-1-示例-PRD]]" in result.message, "看得见的引用方要点名"
    assert "另有 1 处在你看不到的范围内" in result.message, "看不见的只给数量"
    assert "crm-库表结构" not in result.message, "看不见的引用方连名字都不能漏"


# ── 覆盖闸门 ──────────────────────────────────────────────────


def test_override_lets_it_through_but_keeps_the_verdict(indexed_mini):
    """覆盖不是「假装闸门过了」——结论原样记在 gate_report 里，可查。"""
    conn, _ = indexed_mini
    row = conn.execute(
        "SELECT t.basename FROM link l JOIN doc t ON t.id = l.target_resolved "
        "JOIN doc s ON s.id = l.src_doc WHERE s.basename <> t.basename LIMIT 1"
    ).fetchone()
    p = _delete(conn, row["basename"], override_gates=True)
    assert p.status == "pending"
    report = {g["gate"]: g for g in p.gate_report}
    assert report["inbound_links"]["ok"] is False, "闸门结论必须留痕"
