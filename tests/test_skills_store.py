"""技能区的状态机、可见范围、安装记录与更新提醒。"""

from __future__ import annotations

import datetime
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

from canon.core.audit import CST, now_iso
from canon.identity.access import viewer_from_db
from canon.identity.auth import issue_api_token
from canon.identity.users import create_user
from canon.skills import package, store
from canon.skills.card import prefill
from canon.skills.store import Forbidden, NotFound, SkillError, WrongStatus
from canon.writeback.refusals import CODES

NOW = datetime.datetime(2026, 12, 9, 10, 0, tzinfo=CST)
DAY = datetime.timedelta(days=1)
MIB = 1024 * 1024


@pytest.fixture
def root(tmp_path):
    return tmp_path / "skills"


@pytest.fixture(autouse=True)
def users(conn, monkeypatch):
    monkeypatch.setattr("canon.identity.users.hash_password", lambda password: "x")  # argon2 太慢，这里用不上
    # ops 是内置角色，不用再建
    for name, roles in (("boss", ["admin"]), ("alice", ["dev"]), ("bob", ["dev"]), ("carol", ["ops"])):
        create_user(conn, name, "pw-for-tests-1", roles=roles)


def viewer(conn, name, *, write=True):
    v = viewer_from_db(conn, name, write_allowed=write)
    assert v is not None
    return v


def pkg(name="my-tester", *, desc="打 beta 接口", toml="", findings=False, files=None):
    skill_md = f"---\nname: {name}\ndescription: {desc}\n---\n# {name}\n"
    entries = [
        package.Entry("SKILL.md", skill_md.encode()),
        package.Entry("scripts/run.py", b"print('hi')\n"),
    ]
    if toml:
        entries.append(package.Entry("canon-skill.toml", toml.encode()))
    if findings:
        entries.append(package.Entry("bin/x.py", b'password = "Abcd1234xyz"\n'))
    entries += [package.Entry(p, d) for p, d in (files or {}).items()]
    return package.precheck(entries, max_bytes=MIB)


def audits(conn, action):
    return [
        {"actor": r["actor"], "detail": json.loads(r["detail"])}
        for r in conn.execute("SELECT actor, detail FROM audit WHERE action = ? ORDER BY id", (action,))
    ]


def last_audit(conn, action):
    rows = audits(conn, action)
    assert rows, f"没有 {action} 的审计行"
    return rows[-1]


def draft_of(conn, root, user, version, *, changes="改了点东西", name="my-tester", desc="打 beta 接口", now=NOW, **kw):
    """上传 + 填好表单：返回草稿。"""
    v = viewer(conn, user)
    d = store.create_draft(conn, v, pkg(name, desc=desc, **kw), root=root, now=now)
    return store.update_draft(conn, v, d.id, version=version, card={"changes": changes}, findings_ack=True, now=now)


def submitted(conn, root, user, version, **kw):
    d = draft_of(conn, root, user, version, **kw)
    return store.submit(conn, viewer(conn, user), d.id, root=root, now=kw.get("now", NOW))


def listed(conn, root, version, *, name="my-tester", changes=None, desc="打 beta 接口", user="alice", now=NOW):
    """alice 上传、boss 通过：一个已上架的版本。"""
    v = submitted(conn, root, user, version, changes=changes or f"c{version.replace('.', '')}", name=name, desc=desc, now=now)
    return store.review(conn, viewer(conn, "boss"), name, v.version, decision="approve", now=now)


# ── 草稿 ─────────────────────────────────────────────────────────────────


def test_refusal_codes_are_in_the_vocabulary():
    for exc in (SkillError("x"), NotFound(), Forbidden("x"), WrongStatus("x")):
        assert exc.code in CODES
    assert (SkillError("x").status, NotFound().status, Forbidden("x").status, WrongStatus("x").status) == (
        422,
        404,
        403,
        409,
    )
    assert str(NotFound()) == "不存在，或不在你的可见范围内"


def test_create_draft_claims_the_name_and_saves_the_file(conn, root):
    pre = pkg(toml='needs_canon = true\nrequires = ["python"]\n')
    d = store.create_draft(conn, viewer(conn, "alice"), pre, root=root, now=NOW)

    skill = store.get_skill(conn, "my-tester")
    assert (skill.owner, skill.created_by, skill.status, skill.roles) == ("alice", "alice", "active", ())
    assert skill.description == "打 beta 接口"

    assert (d.status, d.version, d.uploaded_by, d.skill) == ("draft", None, "alice", "my-tester")
    draft_file = package.draft_path(root, d.id)
    assert draft_file.is_file()
    assert [e.path for e in package.load_entries(draft_file)] == [e.path for e in pre.entries]
    assert d.card == prefill(toml=pre.toml_card, version_file=None, previous=None, suggested="1.0.0")
    assert d.card["version"] == "1.0.0" and d.card["needs_canon"] is True and d.card["requires"] == ["python"]
    assert d.files == list(pre.files) and d.skill_md == pre.skill_md and d.description == "打 beta 接口"
    assert d.expires_at == now_iso(NOW + 7 * DAY)
    assert d.findings_ack is False

    assert last_audit(conn, "skill_upload") == {
        "actor": "alice",
        "detail": {"skill": "my-tester", "version": None, "version_id": d.id, "files": 3, "stripped": 0, "findings": 0},
    }


def test_new_draft_for_an_existing_skill_carries_the_latest_card_and_suggests_the_next_version(conn, root):
    first = listed(conn, root, "1.0.0")
    assert first.status == "listed"
    # 给上架版换一份带 setup 的卡
    conn.execute(
        "UPDATE skill_version SET card = ? WHERE id = ?",
        (json.dumps({"version": "1.0.0", "changes": "旧", "setup": "pip install x", "user_todo": ["填 token"]}), first.id),
    )
    d = store.create_draft(conn, viewer(conn, "alice"), pkg(), root=root, now=NOW)
    assert d.card["version"] == "1.0.1"
    assert d.card["setup"] == "pip install x" and d.card["user_todo"] == ["填 token"]
    assert d.card["changes"] == ""  # changes 不从上一版带


def test_other_owners_name_is_refused_but_admin_may_add_a_version(conn, root):
    listed(conn, root, "1.0.0")  # 上架了，bob 看得见，才会点出负责人
    with pytest.raises(SkillError) as info:
        store.create_draft(conn, viewer(conn, "bob"), pkg(), root=root, now=NOW)
    assert info.value.status == 422
    assert "alice" in str(info.value) and "admin" in str(info.value)

    d = store.create_draft(conn, viewer(conn, "boss"), pkg(), root=root, now=NOW)
    assert store.get_skill(conn, "my-tester").owner == "alice"  # 负责人不变
    assert d.uploaded_by == "boss"
    store.create_draft(conn, viewer(conn, "alice"), pkg(), root=root, now=NOW)  # 自己的名字当然可以


def test_for_name_mismatch_and_draft_limit(conn, root):
    alice = viewer(conn, "alice")
    with pytest.raises(SkillError, match="包里的名字是 my-tester，不是 other") as info:
        store.create_draft(conn, alice, pkg(), root=root, for_name="other", now=NOW)
    assert info.value.status == 422
    assert store.get_skill(conn, "my-tester") is None  # 拒绝不留半截

    ok = store.create_draft(conn, alice, pkg(), root=root, for_name="my-tester", now=NOW)
    assert ok.status == "draft"
    for _ in range(store.MAX_DRAFTS - 1):
        store.create_draft(conn, alice, pkg(), root=root, now=NOW)
    with pytest.raises(SkillError) as info:
        store.create_draft(conn, alice, pkg(), root=root, now=NOW)
    assert info.value.status == 422 and "5" in str(info.value)
    # 别人的草稿不占我的名额；过期的草稿也不占
    store.create_draft(conn, viewer(conn, "boss"), pkg(), root=root, now=NOW)
    store.create_draft(conn, alice, pkg(), root=root, now=NOW + 8 * DAY)


def test_read_only_viewer_cannot_upload_update_submit_discard(conn, root):
    ro = viewer(conn, "alice", write=False)
    with pytest.raises(Forbidden) as info:
        store.create_draft(conn, ro, pkg(), root=root, now=NOW)
    assert str(info.value) == store.READ_ONLY and info.value.status == 403
    assert store.get_skill(conn, "my-tester") is None

    d = draft_of(conn, root, "alice", "1.0.0")
    for call in (
        lambda: store.update_draft(conn, ro, d.id, version="1.0.1"),
        lambda: store.submit(conn, ro, d.id, root=root),
        lambda: store.discard(conn, ro, d.id, root=root),
    ):
        with pytest.raises(Forbidden):
            call()
    assert store.get_version_by_id(conn, d.id).status == "draft"


def test_update_draft_rules(conn, root):
    alice, bob, boss = viewer(conn, "alice"), viewer(conn, "bob"), viewer(conn, "boss")
    d = store.create_draft(conn, alice, pkg(), root=root, now=NOW)

    with pytest.raises(NotFound):  # 别人的草稿当它不存在
        store.update_draft(conn, bob, d.id, version="1.0.1")
    with pytest.raises(NotFound):
        store.update_draft(conn, alice, 999, version="1.0.1")
    with pytest.raises(SkillError) as info:
        store.update_draft(conn, alice, d.id, version="v1")
    assert info.value.status == 422
    with pytest.raises(SkillError) as info:
        store.update_draft(conn, alice, d.id, card={"needs_canon": "yes", "requires": "x"})
    assert info.value.status == 422 and len(info.value.problems) == 2

    out = store.update_draft(conn, alice, d.id, version="2.0.0", card={"changes": "新", "setup": "s", "bogus": 1}, findings_ack=True)
    assert out.card["version"] == "2.0.0" and out.card["changes"] == "新" and out.card["setup"] == "s"
    assert "bogus" not in out.card and out.findings_ack is True
    again = store.update_draft(conn, alice, d.id, card={"check": "ok"})  # 只改一项，别的不丢
    assert again.card["changes"] == "新" and again.card["check"] == "ok" and again.card["version"] == "2.0.0"

    # 可见角色：只有 admin 能给
    with pytest.raises(Forbidden):
        store.update_draft(conn, alice, d.id, roles=["ops"])
    with pytest.raises(SkillError) as info:
        store.update_draft(conn, boss, d.id, roles=["ops", "nope"])
    assert info.value.status == 422
    assert store.get_skill(conn, "my-tester").roles == ()
    store.update_draft(conn, boss, d.id, roles=["ops"])  # admin 也能改别人的草稿
    assert store.get_skill(conn, "my-tester").roles == ("ops",)
    assert last_audit(conn, "skill_settings") == {"actor": "boss", "detail": {"skill": "my-tester", "roles": ["ops"]}}

    store.create_draft(conn, alice, pkg(), root=root, now=NOW)  # 技能还有别的草稿，丢掉 d 后它的 expired 行还在
    store.discard(conn, alice, d.id, root=root, now=NOW)
    with pytest.raises(WrongStatus):
        store.update_draft(conn, alice, d.id, version="1.0.1")


# ── 提交 ─────────────────────────────────────────────────────────────────


def test_submit_problems_are_reported_together(conn, root):
    alice = viewer(conn, "alice")
    d = store.create_draft(conn, alice, pkg(findings=True), root=root, now=NOW)
    store.update_draft(conn, alice, d.id, card={"version": "", "changes": ""})
    with pytest.raises(SkillError) as info:
        store.submit(conn, alice, d.id, root=root, now=NOW)
    assert info.value.status == 422 and info.value.code == "invalid"
    assert len(info.value.problems) == 3, info.value.problems
    joined = "\n".join(info.value.problems)
    assert "版本号" in joined and "改了什么" in joined and "凭据" in joined
    # 什么都没动
    still = store.get_version_by_id(conn, d.id)
    assert still.status == "draft" and still.version is None
    assert package.draft_path(root, d.id).is_file()
    assert not audits(conn, "skill_submit")


def test_submit_reports_bad_card_fields_too(conn, root):
    alice = viewer(conn, "alice")
    d = store.create_draft(conn, alice, pkg(), root=root, now=NOW)
    with pytest.raises(SkillError):  # 表单阶段就拒了
        store.update_draft(conn, alice, d.id, version="1.0.0", card={"changes": "x" * 501})
    # 库里的卡万一有问题（别的写入路径留下的），提交时仍然拦
    conn.execute("UPDATE skill_version SET card = ? WHERE id = ?", (json.dumps({"version": "1.0.0", "changes": "x" * 501}), d.id))
    with pytest.raises(SkillError) as info:
        store.submit(conn, alice, d.id, root=root, now=NOW)
    assert any("changes" in p and "500" in p for p in info.value.problems)


def test_versions_must_increase_and_are_never_reused(conn, root):
    first = submitted(conn, root, "alice", "1.0.0")
    store.review(conn, viewer(conn, "boss"), "my-tester", "1.0.0", decision="reject", note="不行", now=NOW)
    assert store.get_version_by_id(conn, first.id).status == "rejected"

    for bad in ("1.0.0", "0.9.0"):
        alice = viewer(conn, "alice")
        d = store.create_draft(conn, alice, pkg(), root=root, now=NOW)
        store.update_draft(conn, alice, d.id, version=bad, card={"changes": "x"})
        with pytest.raises(SkillError) as info:
            store.submit(conn, alice, d.id, root=root, now=NOW)
        assert info.value.status == 422 and "1.0.0" in "\n".join(info.value.problems)
        store.discard(conn, alice, d.id, root=root, now=NOW)

    ok = submitted(conn, root, "alice", "1.0.1")
    assert ok.status == "pending" and ok.version == "1.0.1"


def test_discarded_draft_version_is_not_used(conn, root):
    """没提交就丢弃的草稿不占版本号。"""
    alice = viewer(conn, "alice")
    d = draft_of(conn, root, "alice", "1.0.5")
    store.discard(conn, alice, d.id, root=root, now=NOW)
    assert submitted(conn, root, "alice", "1.0.0").status == "pending"


def test_user_submit_goes_pending_with_a_fixed_package(conn, root):
    d = draft_of(conn, root, "alice", "1.0.0", desc="新说明")
    v = store.submit(conn, viewer(conn, "alice"), d.id, root=root, site="https://canon.example", now=NOW)

    assert (v.status, v.version, v.listed_at, v.reviewed_by) == ("pending", "1.0.0", None, None)
    path = root / "my-tester" / "1.0.0.zip"
    assert path == package.package_path(root, "my-tester", "1.0.0") and path.is_file()
    data = path.read_bytes()
    assert v.package_sha256 == hashlib.sha256(data).hexdigest() and v.package_size == len(data)
    assert not package.draft_path(root, d.id).exists()
    manifest = json.loads(package.read_member(path, package.MANIFEST))
    assert manifest["name"] == "my-tester" and manifest["version"] == "1.0.0" and manifest["site"] == "https://canon.example"
    assert manifest["built_at"] == now_iso(NOW)
    assert set(manifest["files"]) == {"SKILL.md", "scripts/run.py"}
    assert v.card["version"] == "1.0.0" and v.card["changes"] == "改了点东西"

    assert last_audit(conn, "skill_submit") == {
        "actor": "alice",
        "detail": {"skill": "my-tester", "version": "1.0.0", "version_id": d.id},
    }
    assert not audits(conn, "skill_publish")
    # 从没上架过：说明跟这一版；还没有最新上架版
    assert store.get_skill(conn, "my-tester").description == "新说明"
    assert store.latest_listed(conn, "my-tester") is None


def test_submit_only_accepts_drafts_from_the_owner_or_admin(conn, root):
    d = draft_of(conn, root, "alice", "1.0.0")
    with pytest.raises(NotFound):
        store.submit(conn, viewer(conn, "bob"), d.id, root=root, now=NOW)
    store.submit(conn, viewer(conn, "alice"), d.id, root=root, now=NOW)
    with pytest.raises(WrongStatus):
        store.submit(conn, viewer(conn, "alice"), d.id, root=root, now=NOW)


def test_submit_with_a_lost_draft_file_fails_cleanly(conn, root):
    d = draft_of(conn, root, "alice", "1.0.0")
    package.draft_path(root, d.id).unlink()
    with pytest.raises(SkillError) as info:
        store.submit(conn, viewer(conn, "alice"), d.id, root=root, now=NOW)
    assert info.value.status == 422
    assert store.get_version_by_id(conn, d.id).status == "draft"


def test_admin_submit_lists_directly(conn, root):
    later = NOW + 3 * DAY
    d = draft_of(conn, root, "boss", "1.0.0", desc="管理员的说明", now=later)
    v = store.submit(conn, viewer(conn, "boss"), d.id, root=root, now=later)

    assert (v.status, v.reviewed_by, v.listed_at, v.reviewed_at) == ("listed", "boss", now_iso(later), now_iso(later))
    skill = store.get_skill(conn, "my-tester")
    assert skill.description == "管理员的说明" and skill.updated_at == now_iso(later)
    assert last_audit(conn, "skill_publish") == {
        "actor": "boss",
        "detail": {"skill": "my-tester", "version": "1.0.0", "version_id": d.id},
    }
    assert not audits(conn, "skill_submit")
    assert store.latest_listed(conn, "my-tester").id == d.id


# ── 审核、撤回 ────────────────────────────────────────────────────────────


def test_review_rules(conn, root):
    submitted(conn, root, "alice", "1.0.0")
    boss, ro_boss = viewer(conn, "boss"), viewer(conn, "boss", write=False)

    with pytest.raises(NotFound):  # 非 admin：当它不存在
        store.review(conn, viewer(conn, "bob"), "my-tester", "1.0.0", decision="approve", now=NOW)
    with pytest.raises(NotFound):
        store.review(conn, viewer(conn, "alice"), "my-tester", "1.0.0", decision="approve", now=NOW)
    with pytest.raises(Forbidden) as info:
        store.review(conn, ro_boss, "my-tester", "1.0.0", decision="approve", now=NOW)
    assert str(info.value) == store.READ_ONLY
    with pytest.raises(SkillError) as info:
        store.review(conn, boss, "my-tester", "1.0.0", decision="reject", note="  ", now=NOW)
    assert info.value.status == 422
    with pytest.raises(SkillError):
        store.review(conn, boss, "my-tester", "1.0.0", decision="maybe", now=NOW)
    with pytest.raises(NotFound):
        store.review(conn, boss, "my-tester", "9.9.9", decision="approve", now=NOW)
    assert store.get_version(conn, "my-tester", "1.0.0").status == "pending"  # 上面都没动它

    v = store.review(conn, boss, "my-tester", "1.0.0", decision="approve", note="可以", now=NOW + DAY)
    assert (v.status, v.reviewed_by, v.reviewed_at, v.listed_at, v.review_note) == (
        "listed",
        "boss",
        now_iso(NOW + DAY),
        now_iso(NOW + DAY),
        "可以",
    )
    assert store.get_skill(conn, "my-tester").updated_at == now_iso(NOW + DAY)
    assert last_audit(conn, "skill_approve") == {
        "actor": "boss",
        "detail": {"skill": "my-tester", "version": "1.0.0", "version_id": v.id},
    }
    with pytest.raises(WrongStatus) as info:
        store.review(conn, boss, "my-tester", "1.0.0", decision="approve", now=NOW)
    assert info.value.status == 409 and info.value.code == "wrong_status"


def test_reject_records_the_reason(conn, root):
    v = submitted(conn, root, "alice", "1.0.0")
    out = store.review(conn, viewer(conn, "boss"), "my-tester", "1.0.0", decision="reject", note="有凭据", now=NOW)
    assert (out.status, out.review_note, out.reviewed_by, out.listed_at) == ("rejected", "有凭据", "boss", None)
    assert last_audit(conn, "skill_reject")["detail"] == {"skill": "my-tester", "version": "1.0.0", "version_id": v.id}
    assert package.package_path(root, "my-tester", "1.0.0").is_file()  # 驳回的文件保留
    assert store.latest_listed(conn, "my-tester") is None


def test_yank_moves_latest_back(conn, root):
    old = listed(conn, root, "1.0.0", desc="旧说明")
    new = listed(conn, root, "1.0.1", desc="新说明")
    assert store.latest_listed(conn, "my-tester").version == "1.0.1"
    assert store.get_skill(conn, "my-tester").description == "新说明"

    with pytest.raises(NotFound):
        store.yank(conn, viewer(conn, "alice"), "my-tester", "1.0.1", note="x", now=NOW)
    with pytest.raises(Forbidden):
        store.yank(conn, viewer(conn, "boss", write=False), "my-tester", "1.0.1", note="x", now=NOW)
    with pytest.raises(SkillError) as info:
        store.yank(conn, viewer(conn, "boss"), "my-tester", "1.0.1", note="", now=NOW)
    assert info.value.status == 422

    v = store.yank(conn, viewer(conn, "boss"), "my-tester", "1.0.1", note="有 bug", now=NOW + DAY)
    assert (v.status, v.yanked_by, v.yanked_at, v.yank_note) == ("yanked", "boss", now_iso(NOW + DAY), "有 bug")
    assert store.latest_listed(conn, "my-tester").id == old.id
    assert store.get_skill(conn, "my-tester").description == "旧说明"
    assert last_audit(conn, "skill_yank") == {
        "actor": "boss",
        "detail": {"skill": "my-tester", "version": "1.0.1", "version_id": new.id},
    }
    with pytest.raises(WrongStatus):
        store.yank(conn, viewer(conn, "boss"), "my-tester", "1.0.1", note="再来", now=NOW)

    # 撤回的是唯一一个：技能还在，说明不动
    store.yank(conn, viewer(conn, "boss"), "my-tester", "1.0.0", note="都不行", now=NOW)
    assert store.latest_listed(conn, "my-tester") is None
    assert store.get_skill(conn, "my-tester").description == "旧说明"


def test_yank_refuses_a_pending_version(conn, root):
    submitted(conn, root, "alice", "1.0.0")
    with pytest.raises(WrongStatus):
        store.yank(conn, viewer(conn, "boss"), "my-tester", "1.0.0", note="x", now=NOW)


def test_discard_draft_and_withdraw_pending(conn, root):
    # 草稿：→ expired，删文件；这个名字没别的版本，技能也跟着释放
    d = draft_of(conn, root, "alice", "1.0.0")
    store.discard(conn, viewer(conn, "alice"), d.id, root=root, now=NOW)
    assert not package.draft_path(root, d.id).exists()
    assert store.get_skill(conn, "my-tester") is None
    assert last_audit(conn, "skill_withdraw") == {
        "actor": "alice",
        "detail": {"skill": "my-tester", "version": None, "version_id": d.id, "draft": True},
    }

    # 待审：→ withdrawn，文件保留，名字还在
    p = submitted(conn, root, "alice", "1.0.0")
    with pytest.raises(NotFound):
        store.discard(conn, viewer(conn, "bob"), p.id, root=root, now=NOW)
    store.discard(conn, viewer(conn, "alice"), p.id, root=root, now=NOW)
    assert store.get_version_by_id(conn, p.id).status == "withdrawn"
    assert package.package_path(root, "my-tester", "1.0.0").is_file()
    assert store.get_skill(conn, "my-tester") is not None
    assert last_audit(conn, "skill_withdraw")["detail"] == {"skill": "my-tester", "version": "1.0.0", "version_id": p.id}
    with pytest.raises(WrongStatus):
        store.discard(conn, viewer(conn, "alice"), p.id, root=root, now=NOW)

    # 已上架的不能这样撤；admin 可以丢别人的草稿
    done = listed(conn, root, "1.0.1")
    with pytest.raises(WrongStatus):
        store.discard(conn, viewer(conn, "alice"), done.id, root=root, now=NOW)
    other = draft_of(conn, root, "alice", "1.0.2")
    store.discard(conn, viewer(conn, "boss"), other.id, root=root, now=NOW)
    assert store.get_version_by_id(conn, other.id).status == "expired"


def test_sweep_expires_old_drafts_and_releases_unlisted_names(conn, root):
    old = store.create_draft(conn, viewer(conn, "alice"), pkg("ghost"), root=root, now=NOW - 8 * DAY)
    fresh = store.create_draft(conn, viewer(conn, "alice"), pkg("fresh"), root=root, now=NOW - 6 * DAY)
    # 有过上架版本的技能：旧草稿作废，技能留着
    listed(conn, root, "1.0.0")
    stale = store.create_draft(conn, viewer(conn, "alice"), pkg(), root=root, now=NOW - 8 * DAY)
    # 只有待审版本的技能，加一个过期草稿：技能留着
    submitted(conn, root, "carol", "1.0.0", name="pend")
    pend_old = store.create_draft(conn, viewer(conn, "carol"), pkg("pend"), root=root, now=NOW - 9 * DAY)
    before = len(audits(conn, "skill_upload")) + len(audits(conn, "skill_withdraw"))

    assert store.sweep(conn, root, now=NOW) == 3

    assert not package.draft_path(root, old.id).exists()
    assert not package.draft_path(root, stale.id).exists()
    assert package.draft_path(root, fresh.id).is_file()
    assert store.get_version_by_id(conn, fresh.id).status == "draft"
    assert store.get_skill(conn, "ghost") is None  # 名字释放，连 expired 行
    assert store.get_version_by_id(conn, old.id) is None
    assert store.get_skill(conn, "fresh") is not None  # 还有活着的草稿
    assert store.get_skill(conn, "my-tester") is not None
    assert store.get_version_by_id(conn, stale.id).status == "expired"
    assert store.get_skill(conn, "pend") is not None
    assert store.get_version_by_id(conn, pend_old.id).status == "expired"
    assert len(audits(conn, "skill_upload")) + len(audits(conn, "skill_withdraw")) == before  # 不写审计

    # 名字释放后 bob 可以用同名
    d = store.create_draft(conn, viewer(conn, "bob"), pkg("ghost"), root=root, now=NOW)
    assert store.get_skill(conn, "ghost").owner == "bob" and d.status == "draft"
    assert store.sweep(conn, root, now=NOW) == 0


def test_sweep_also_drops_install_records_of_a_released_skill(conn, root):
    d = store.create_draft(conn, viewer(conn, "alice"), pkg("ghost"), root=root, now=NOW - 8 * DAY)
    store.record_install(conn, "bob", "ghost", "1.0.0", via="report", now=NOW)
    assert store.sweep(conn, root, now=NOW) == 1
    assert conn.execute("SELECT COUNT(*) FROM skill_install").fetchone()[0] == 0
    assert store.get_version_by_id(conn, d.id) is None


def test_update_settings_rules(conn, root):
    listed(conn, root, "1.0.0")
    boss = viewer(conn, "boss")
    with pytest.raises(NotFound):
        store.update_settings(conn, viewer(conn, "alice"), "my-tester", status="archived", now=NOW)
    with pytest.raises(Forbidden):
        store.update_settings(conn, viewer(conn, "boss", write=False), "my-tester", status="archived", now=NOW)
    with pytest.raises(NotFound):
        store.update_settings(conn, boss, "nope", status="archived", now=NOW)
    for bad in ({"roles": ["nope"]}, {"owner": "ghost"}, {"status": "gone"}):
        with pytest.raises(SkillError) as info:
            store.update_settings(conn, boss, "my-tester", now=NOW, **bad)
        assert info.value.status == 422
    create_user(conn, "dave", "pw-for-tests-1", roles=["dev"])
    conn.execute("UPDATE user SET status = 'disabled' WHERE username = 'dave'")
    with pytest.raises(SkillError):
        store.update_settings(conn, boss, "my-tester", owner="dave", now=NOW)
    assert not audits(conn, "skill_settings")

    out = store.update_settings(conn, boss, "my-tester", roles=["ops", "dev"], owner="bob", status="archived", now=NOW)
    assert (out.roles, out.owner, out.status) == (("ops", "dev"), "bob", "archived")
    assert last_audit(conn, "skill_settings") == {
        "actor": "boss",
        "detail": {"skill": "my-tester", "roles": ["ops", "dev"], "owner": "bob", "status": "archived"},
    }
    store.update_settings(conn, boss, "my-tester", status="active", now=NOW)
    assert last_audit(conn, "skill_settings")["detail"] == {"skill": "my-tester", "status": "active"}
    # 什么都没改：不写审计
    n = len(audits(conn, "skill_settings"))
    store.update_settings(conn, boss, "my-tester", now=NOW)
    assert len(audits(conn, "skill_settings")) == n


def test_every_skill_audit_carries_skill_version_and_version_id(conn, root):
    """通知收集器靠 version_id 找到版本行。"""
    d = draft_of(conn, root, "alice", "1.0.0")
    store.discard(conn, viewer(conn, "alice"), d.id, root=root, now=NOW)
    p = submitted(conn, root, "alice", "1.0.0")
    store.review(conn, viewer(conn, "boss"), "my-tester", "1.0.0", decision="reject", note="x", now=NOW)
    submitted(conn, root, "alice", "1.0.1")
    store.review(conn, viewer(conn, "boss"), "my-tester", "1.0.1", decision="approve", now=NOW)
    store.yank(conn, viewer(conn, "boss"), "my-tester", "1.0.1", note="x", now=NOW)
    submitted(conn, root, "boss", "1.0.2")  # skill_publish
    for action in ("skill_upload", "skill_submit", "skill_withdraw", "skill_approve", "skill_reject", "skill_publish", "skill_yank"):
        rows = audits(conn, action)
        assert rows, action
        for row in rows:
            assert {"skill", "version", "version_id"} <= row["detail"].keys(), (action, row)
            vid = row["detail"]["version_id"]
            if vid == d.id:  # 丢弃的草稿连带被级联删掉；它的 id 不会被别人复用（AUTOINCREMENT）
                assert store.get_version_by_id(conn, vid) is None
            else:
                assert store.get_version_by_id(conn, vid) is not None
    assert p.id in [r["detail"]["version_id"] for r in audits(conn, "skill_submit")]


# ── 可见范围 ──────────────────────────────────────────────────────────────


def test_versions_are_ordered_by_version_number_then_drafts(conn, root):
    listed(conn, root, "1.0.1")
    for version in ("1.0.10", "1.0.2"):  # id 与版本号的顺序故意反着来
        conn.execute(
            "INSERT INTO skill_version (skill, version, status, uploaded_by, uploaded_at) VALUES (?,?,?,?,?)",
            ("my-tester", version, "withdrawn", "alice", now_iso(NOW)),
        )
    d = store.create_draft(conn, viewer(conn, "alice"), pkg(), root=root, now=NOW)
    assert [v.version for v in store.versions(conn, "my-tester")] == ["1.0.1", "1.0.2", "1.0.10", None]
    assert store.versions(conn, "my-tester")[-1].id == d.id
    assert store.versions(conn, "nope") == []


def test_visibility_roles_owner_admin_archived(conn, root):
    listed(conn, root, "1.0.0")
    boss = viewer(conn, "boss")
    alice, bob, carol = (viewer(conn, n) for n in ("alice", "bob", "carol"))

    skill = store.get_skill(conn, "my-tester")  # 角色空 = 所有登录用户
    assert all(store.can_see(conn, v, skill) for v in (alice, bob, carol, boss))

    store.update_settings(conn, boss, "my-tester", roles=["ops"], now=NOW)
    skill = store.get_skill(conn, "my-tester")
    assert [store.can_see(conn, v, skill) for v in (carol, alice, boss, bob)] == [True, True, True, False]
    assert [s.name for s in store.visible_skills(conn, carol)] == ["my-tester"]
    assert [s.name for s in store.visible_skills(conn, bob)] == []
    assert [s.name for s in store.visible_skills(conn, alice)] == ["my-tester"]

    # 没上过架的：别人看不见，负责人与 admin 看得见（但不进列表）
    submitted(conn, root, "alice", "1.0.0", name="pending-only")
    other = store.get_skill(conn, "pending-only")
    assert [store.can_see(conn, v, other) for v in (alice, boss, bob, carol)] == [True, True, False, False]
    assert "pending-only" not in [s.name for s in store.visible_skills(conn, alice)]
    assert "pending-only" not in [s.name for s in store.visible_skills(conn, boss)]

    # archived：只有 include_archived 才见（负责人 / admin 不受影响）
    store.update_settings(conn, boss, "my-tester", status="archived", now=NOW)
    skill = store.get_skill(conn, "my-tester")
    assert [store.can_see(conn, v, skill) for v in (carol, bob)] == [False, False]
    assert store.can_see(conn, carol, skill, include_archived=True) is True
    assert store.can_see(conn, bob, skill, include_archived=True) is False  # 角色仍然不放行
    assert store.can_see(conn, alice, skill) and store.can_see(conn, boss, skill)
    assert store.visible_skills(conn, carol) == [] and store.visible_skills(conn, boss) == []


def test_a_skill_with_only_yanked_versions_is_still_visible(conn, root):
    listed(conn, root, "1.0.0")
    store.yank(conn, viewer(conn, "boss"), "my-tester", "1.0.0", note="x", now=NOW)
    skill = store.get_skill(conn, "my-tester")
    assert store.can_see(conn, viewer(conn, "bob"), skill)
    assert [s.name for s in store.visible_skills(conn, viewer(conn, "bob"))] == ["my-tester"]


def test_visible_skills_are_newest_update_first(conn, root):
    listed(conn, root, "1.0.0", name="aaa", now=NOW)
    listed(conn, root, "1.0.0", name="bbb", now=NOW + DAY)
    assert [s.name for s in store.visible_skills(conn, viewer(conn, "bob"))] == ["bbb", "aaa"]
    listed(conn, root, "1.0.1", name="aaa", now=NOW + 2 * DAY)
    assert [s.name for s in store.visible_skills(conn, viewer(conn, "bob"))] == ["aaa", "bbb"]


def test_can_download_pending_only_for_manager_and_never_yanked(conn, root):
    alice, bob, carol, boss = (viewer(conn, n) for n in ("alice", "bob", "carol", "boss"))
    pending = submitted(conn, root, "alice", "1.0.0")
    skill = store.get_skill(conn, "my-tester")
    assert [store.can_download(conn, v, skill, pending) for v in (alice, boss, bob, carol)] == [True, True, False, False]

    approved = store.review(conn, boss, "my-tester", "1.0.0", decision="approve", now=NOW)
    assert all(store.can_download(conn, v, skill, approved) for v in (alice, boss, bob, carol))

    store.update_settings(conn, boss, "my-tester", roles=["ops"], now=NOW)
    skill = store.get_skill(conn, "my-tester")
    assert [store.can_download(conn, v, skill, approved) for v in (carol, alice, bob)] == [True, True, False]

    store.update_settings(conn, boss, "my-tester", roles=[], status="archived", now=NOW)
    skill = store.get_skill(conn, "my-tester")
    assert [store.can_download(conn, v, skill, approved) for v in (bob, alice, boss)] == [False, True, True]

    store.update_settings(conn, boss, "my-tester", status="active", now=NOW)
    yanked = store.yank(conn, boss, "my-tester", "1.0.0", note="x", now=NOW)
    skill = store.get_skill(conn, "my-tester")
    assert not any(store.can_download(conn, v, skill, yanked) for v in (alice, boss, bob, carol))

    rejected = submitted(conn, root, "alice", "1.0.1")
    rejected = store.review(conn, boss, "my-tester", "1.0.1", decision="reject", note="x", now=NOW)
    assert not store.can_download(conn, alice, skill, rejected)


def test_can_manage(conn, root):
    listed(conn, root, "1.0.0")
    skill = store.get_skill(conn, "my-tester")
    assert [store.can_manage(viewer(conn, n), skill) for n in ("alice", "boss", "bob")] == [True, True, False]


# ── 安装记录与提醒 ─────────────────────────────────────────────────────────


def state_of(conn, user, *, reported=None, name="my-tester"):
    return store.install_state(conn, viewer(conn, user), store.get_skill(conn, name), reported=reported)


def test_install_state_matrix(conn, root):
    boss = viewer(conn, "boss")
    listed(conn, root, "1.0.0")
    store.record_install(conn, "bob", "my-tester", "1.0.0", via="download", now=NOW)
    base = {"installed": "1.0.0", "skipped": None, "action": "none", "target": None, "withdrawn_note": None, "changes_since": []}
    assert state_of(conn, "bob") == base

    # 上架 1.0.1 → update
    listed(conn, root, "1.0.1")
    assert state_of(conn, "bob") == {
        **base,
        "action": "update",
        "target": "1.0.1",
        "changes_since": [{"version": "1.0.1", "changes": "c101"}],
    }
    # 跳过 1.0.1 → none
    store.record_skip(conn, "bob", "my-tester", "1.0.1", now=NOW)
    assert state_of(conn, "bob") == {**base, "skipped": "1.0.1"}
    # 上架 1.0.2 → 又提醒
    listed(conn, root, "1.0.2")
    assert state_of(conn, "bob") == {
        **base,
        "skipped": "1.0.1",
        "action": "update",
        "target": "1.0.2",
        "changes_since": [{"version": "1.0.1", "changes": "c101"}, {"version": "1.0.2", "changes": "c102"}],
    }
    # 装 1.0.2，再撤回 1.0.2 → rollback；跳过不管用
    store.record_install(conn, "bob", "my-tester", "1.0.2", via="report", now=NOW)
    assert state_of(conn, "bob")["action"] == "none"
    store.yank(conn, boss, "my-tester", "1.0.2", note="数据写错", now=NOW)
    rolled = {
        "installed": "1.0.2",
        "skipped": "1.0.1",
        "action": "rollback",
        "target": "1.0.1",
        "withdrawn_note": "数据写错",
        "changes_since": [],
    }
    assert state_of(conn, "bob") == rolled
    store.record_skip(conn, "bob", "my-tester", "1.0.2", now=NOW)
    assert state_of(conn, "bob") == {**rolled, "skipped": "1.0.2"}
    # agent 报上来的版本盖过记录
    assert state_of(conn, "bob", reported="1.0.1") == {**base, "installed": "1.0.1", "skipped": "1.0.2"}
    # 装着被驳回的版本 → unlisted（目标是最新上架版）
    submitted(conn, root, "alice", "1.0.3")
    store.review(conn, boss, "my-tester", "1.0.3", decision="reject", note="x", now=NOW)
    store.record_install(conn, "bob", "my-tester", "1.0.3", via="report", now=NOW)
    assert state_of(conn, "bob") == {
        "installed": "1.0.3",
        "skipped": "1.0.2",
        "action": "unlisted",
        "target": "1.0.1",
        "withdrawn_note": None,
        "changes_since": [],
    }
    # 版本号不存在 / 格式不对 → unlisted
    assert state_of(conn, "bob", reported="abc")["action"] == "unlisted"
    assert state_of(conn, "bob", reported="abc")["changes_since"] == []
    assert state_of(conn, "bob", reported="9.9.9")["action"] == "unlisted"
    # 没装过 → install（目标是最新上架版）
    assert state_of(conn, "carol") == {
        "installed": None,
        "skipped": None,
        "action": "install",
        "target": "1.0.1",
        "withdrawn_note": None,
        "changes_since": [],
    }
    # 技能下架：装过的 → archived，没装过的 → none
    store.update_settings(conn, boss, "my-tester", status="archived", now=NOW)
    assert state_of(conn, "bob")["action"] == "archived"
    assert state_of(conn, "carol")["action"] == "none"


def test_install_state_for_a_single_yanked_version_and_no_listed_ones(conn, root):
    boss = viewer(conn, "boss")
    listed(conn, root, "1.0.0")
    store.record_install(conn, "bob", "my-tester", "1.0.0", via="download", now=NOW)
    store.yank(conn, boss, "my-tester", "1.0.0", note="整个有问题", now=NOW)
    assert state_of(conn, "bob") == {
        "installed": "1.0.0",
        "skipped": None,
        "action": "withdrawn",
        "target": None,
        "withdrawn_note": "整个有问题",
        "changes_since": [],
    }
    assert state_of(conn, "carol")["action"] == "none"  # 没装过、也没有可装的

    # 撤回的版本之上还有新的上架版、之下没有 → update 到最新
    listed(conn, root, "1.0.1")
    got = state_of(conn, "bob")
    assert (got["action"], got["target"], got["withdrawn_note"]) == ("update", "1.0.1", "整个有问题")
    assert got["changes_since"] == [{"version": "1.0.1", "changes": "c101"}]


def test_record_install_upserts_and_keeps_skipped_version(conn, root):
    listed(conn, root, "1.0.0")
    store.record_skip(conn, "bob", "my-tester", "1.0.0", now=NOW)  # 没记录：不写
    assert conn.execute("SELECT COUNT(*) FROM skill_install").fetchone()[0] == 0

    store.record_install(conn, "bob", "my-tester", "1.0.0", via="download", now=NOW)
    store.record_skip(conn, "bob", "my-tester", "1.0.1", now=NOW)
    store.record_install(conn, "bob", "my-tester", "1.0.1", via="report", now=NOW + DAY)
    rows = conn.execute("SELECT * FROM skill_install").fetchall()
    assert len(rows) == 1
    row = dict(rows[0])
    assert (row["version"], row["via"], row["skipped_version"], row["at"]) == ("1.0.1", "report", "1.0.1", now_iso(NOW + DAY))


def test_summary_adds_the_latest_listing_to_the_state(conn, root):
    listed(conn, root, "1.0.0", desc="说明")
    d = store.create_draft(conn, viewer(conn, "alice"), pkg(toml="needs_canon = true\n"), root=root, now=NOW)
    store.update_draft(conn, viewer(conn, "alice"), d.id, version="1.1.0", card={"changes": "新"}, findings_ack=True)
    store.submit(conn, viewer(conn, "boss"), d.id, root=root, now=NOW + DAY)  # admin 提交：直接上架
    store.record_install(conn, "bob", "my-tester", "1.0.0", via="download", now=NOW)
    skill = store.get_skill(conn, "my-tester")
    bob = viewer(conn, "bob")
    out = store.summary(conn, bob, skill)
    assert out["name"] == "my-tester" and out["owner"] == "alice" and out["description"] == "打 beta 接口"
    assert out["latest"] == "1.1.0" and out["needs_canon"] is True and out["updated_at"] == skill.updated_at
    state = store.install_state(conn, bob, skill)
    assert state["action"] == "update" and out | state == out  # 状态的八个键原样在里面
    assert set(out) == set(state) | {"name", "description", "owner", "latest", "needs_canon", "updated_at"}


def test_summary_without_a_listed_version(conn, root):
    submitted(conn, root, "alice", "1.0.0")
    out = store.summary(conn, viewer(conn, "alice"), store.get_skill(conn, "my-tester"))
    assert (out["latest"], out["needs_canon"], out["action"]) == (None, False, "none")


def test_counts_follow_the_matrix_and_pending_is_admin_only(conn, root):
    on, off = SimpleNamespace(skills_enabled=True), SimpleNamespace(skills_enabled=False)
    boss, bob = viewer(conn, "boss"), viewer(conn, "bob")
    listed(conn, root, "1.0.0")
    listed(conn, root, "1.0.0", name="other")
    submitted(conn, root, "alice", "1.0.1")  # 待审
    store.record_install(conn, "bob", "my-tester", "1.0.0", via="download", now=NOW)
    store.record_install(conn, "bob", "other", "1.0.0", via="download", now=NOW)

    assert store.counts(conn, bob, off) == {"enabled": False, "updates": 0, "pending_review": 0}
    assert store.counts(conn, bob, on) == {"enabled": True, "updates": 0, "pending_review": 0}
    assert store.counts(conn, boss, on) == {"enabled": True, "updates": 0, "pending_review": 1}

    store.review(conn, boss, "my-tester", "1.0.1", decision="approve", now=NOW)
    assert store.counts(conn, bob, on)["updates"] == 1  # 有新版
    store.record_skip(conn, "bob", "my-tester", "1.0.1", now=NOW)
    assert store.counts(conn, bob, on)["updates"] == 0  # 跳过了
    store.record_install(conn, "bob", "other", "1.0.0", via="report", now=NOW)
    listed(conn, root, "1.0.1", name="other")
    assert store.counts(conn, bob, on)["updates"] == 1
    store.yank(conn, boss, "other", "1.0.1", note="x", now=NOW)  # 装的 1.0.0 还在，不算
    assert store.counts(conn, bob, on)["updates"] == 0
    store.record_install(conn, "bob", "other", "1.0.1", via="report", now=NOW)
    assert store.counts(conn, bob, on)["updates"] == 1  # 装着被撤回的：回退也算
    store.update_settings(conn, boss, "other", status="archived", now=NOW)
    assert store.counts(conn, bob, on)["updates"] == 0  # 已下架的不数
    assert store.counts(conn, boss, on)["pending_review"] == 0


def test_counts_only_cover_what_the_viewer_can_see(conn, root):
    on = SimpleNamespace(skills_enabled=True)
    listed(conn, root, "1.0.0")
    store.record_install(conn, "bob", "my-tester", "1.0.0", via="download", now=NOW)
    listed(conn, root, "1.0.1")
    assert store.counts(conn, viewer(conn, "bob"), on)["updates"] == 1
    store.update_settings(conn, viewer(conn, "boss"), "my-tester", roles=["ops"], now=NOW)
    assert store.counts(conn, viewer(conn, "bob"), on)["updates"] == 0


def test_connected_hint_last_14_days_only_unrevoked(conn):
    def set_used(when):
        conn.execute("UPDATE api_token SET last_used = ? WHERE username = 'alice'", (when,))

    assert store.connected_hint(conn, "alice", now=NOW) is False  # 没有 token
    issue_api_token(conn, "alice", "笔记本", now=NOW - 30 * DAY)
    assert store.connected_hint(conn, "alice", now=NOW) is False  # 从没用过
    set_used(now_iso(NOW - 13 * DAY))
    assert store.connected_hint(conn, "alice", now=NOW) is True
    set_used(now_iso(NOW - 15 * DAY))
    assert store.connected_hint(conn, "alice", now=NOW) is False
    set_used(now_iso(NOW - DAY))
    conn.execute("UPDATE api_token SET revoked = 1 WHERE username = 'alice'")
    assert store.connected_hint(conn, "alice", now=NOW) is False  # 吊销了
    issue_api_token(conn, "alice", "台式机", now=NOW - 30 * DAY)
    assert store.connected_hint(conn, "alice", now=NOW) is False  # 新的没用过
    assert store.connected_hint(conn, "bob", now=NOW) is False  # 别人的不算


def test_install_counts(conn, root):
    listed(conn, root, "1.0.0")
    listed(conn, root, "1.0.1")
    assert store.install_counts(conn, "my-tester") == {}
    for user, version in (("bob", "1.0.0"), ("carol", "1.0.0"), ("alice", "1.0.1")):
        store.record_install(conn, user, "my-tester", version, via="download", now=NOW)
    assert store.install_counts(conn, "my-tester") == {"1.0.0": 2, "1.0.1": 1}
    assert store.install_counts(conn, "other") == {}


def test_version_expires_at_only_for_drafts(conn, root):
    d = store.create_draft(conn, viewer(conn, "alice"), pkg(), root=root, now=NOW)
    assert d.expires_at == now_iso(NOW + 7 * DAY)
    v = store.get_version_by_id(conn, listed(conn, root, "1.0.0").id)
    assert v.expires_at is None


# ── 读路径不写库 ──────────────────────────────────────────────────────────


def test_read_functions_never_write(conn, root):
    """只读的函数不能有一条 INSERT / UPDATE / DELETE：重建索引占着写锁时，列表、详情照常。"""
    listed(conn, root, "1.0.0")
    store.record_install(conn, "bob", "my-tester", "1.0.0", via="download", now=NOW)
    on = SimpleNamespace(skills_enabled=True)
    issue_api_token(conn, "bob", "t", now=NOW)
    from canon.skills import tickets

    plain, _ = tickets.issue(conn, "bob", now=NOW)

    denied: list[int] = []

    def authorizer(action, *_):
        if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
            denied.append(action)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    bob = viewer(conn, "bob")
    skill = store.get_skill(conn, "my-tester")
    ver = store.get_version(conn, "my-tester", "1.0.0")
    conn.set_authorizer(authorizer)
    try:
        store.get_version_by_id(conn, ver.id)
        store.versions(conn, "my-tester")
        store.latest_listed(conn, "my-tester")
        store.can_see(conn, bob, skill)
        store.visible_skills(conn, bob)
        store.can_download(conn, bob, skill, ver)
        store.install_state(conn, bob, skill, reported="1.0.0")
        store.summary(conn, bob, skill)
        store.counts(conn, bob, on)
        store.counts(conn, viewer(conn, "boss"), on)
        store.connected_hint(conn, "bob", now=NOW)
        store.install_counts(conn, "my-tester")
        assert tickets.resolve(conn, plain, now=NOW) == ("bob", "web")
    finally:
        conn.set_authorizer(None)
    assert denied == []


# ── 终审修复：回退目标、id 不复用、名字被占用的口径、最新上架版 ────────────────


def test_yanked_install_with_a_higher_listed_version_updates_instead_of_rolling_back(conn, root):
    boss = viewer(conn, "boss")
    for v in ("1.0.1", "1.0.2", "1.0.3"):
        listed(conn, root, v)
    store.record_install(conn, "bob", "my-tester", "1.0.2", via="download", now=NOW)
    store.yank(conn, boss, "my-tester", "1.0.2", note="数据写错", now=NOW)
    got = state_of(conn, "bob")
    assert (got["action"], got["target"], got["withdrawn_note"]) == ("update", "1.0.3", "数据写错")
    assert got["changes_since"] == [{"version": "1.0.3", "changes": "c103"}]

    # 撤回的就是最新版：照旧回退到比它低的最新上架版
    store.record_install(conn, "carol", "my-tester", "1.0.3", via="download", now=NOW)
    store.yank(conn, boss, "my-tester", "1.0.3", note="又错了", now=NOW)
    got = state_of(conn, "carol")
    assert (got["action"], got["target"], got["withdrawn_note"]) == ("rollback", "1.0.1", "又错了")


def test_version_ids_are_never_reused_after_a_name_is_released(conn, root):
    alice = viewer(conn, "alice")
    first = store.create_draft(conn, alice, pkg(), root=root, now=NOW)
    store.discard(conn, alice, first.id, root=root, now=NOW)
    assert store.get_skill(conn, "my-tester") is None  # 名字释放了
    second = store.create_draft(conn, alice, pkg(), root=root, now=NOW)
    assert second.id > first.id


def test_name_taken_message_hides_the_owner_from_people_who_cannot_see_the_skill(conn, root):
    boss = viewer(conn, "boss")
    bob = viewer(conn, "bob")
    # 还没上架的草稿 / 待审：bob 看不见 → 中性文案，不出现负责人
    submitted(conn, root, "alice", "1.0.0")
    with pytest.raises(SkillError) as info:
        store.create_draft(conn, bob, pkg(), root=root, now=NOW)
    assert "已被占用" in str(info.value) and "admin" in str(info.value) and "alice" not in str(info.value)

    # 上架但限了角色（bob 是 dev，只放行 ops）：同样看不见
    store.review(conn, boss, "my-tester", "1.0.0", decision="approve", now=NOW)
    store.update_settings(conn, boss, "my-tester", roles=["ops"], now=NOW)
    with pytest.raises(SkillError) as info:
        store.create_draft(conn, bob, pkg(), root=root, now=NOW)
    assert "已被占用" in str(info.value) and "alice" not in str(info.value)

    # 放开角色后 bob 看得见 → 原文案
    store.update_settings(conn, boss, "my-tester", roles=[], now=NOW)
    with pytest.raises(SkillError) as info:
        store.create_draft(conn, bob, pkg(), root=root, now=NOW)
    assert str(info.value) == "这个名字是 alice 的技能，要传新版本请联系 alice 或 admin"


def test_latest_listed_version_is_found_without_install_state(conn, root):
    listed(conn, root, "1.0.0")
    listed(conn, root, "1.1.0")
    assert store.latest_listed(conn, "my-tester").version == "1.1.0"


def test_best_effort_restores_busy_timeout_and_gives_up_on_a_held_lock(conn, tmp_path):
    before = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    assert store.best_effort(conn, lambda: None) is True
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == before

    holder = sqlite3.connect(tmp_path / "index.db", isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    try:
        seen = []

        def write():
            seen.append(conn.execute("PRAGMA busy_timeout").fetchone()[0])

        assert store.best_effort(conn, write, wait_ms=50) is False  # 抢不到锁：放弃
        assert seen == []
    finally:
        holder.rollback()
        holder.close()
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == before  # 放弃了也还原
    seen = []
    assert store.best_effort(conn, lambda: seen.append(conn.execute("PRAGMA busy_timeout").fetchone()[0])) is True
    assert seen == [store.BOOKKEEPING_WAIT_MS]  # 跑的时候是收短的等锁时间
