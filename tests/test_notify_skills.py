"""技能区的 Lark 通知：收集、复核、渲染。

只有「新技能待审」发进通知机器人的群；审核结果、新版上架、版本撤回原来发私信，现在都不通知。
人物：alice（dev，上传者）、bob / carol（dev，装了技能的人）、dave（ops，没有可见角色）、boss（admin）。
夹具照 tests/test_notify_collect.py：配通知机器人、``public_url``、写回开着；先跑一轮 ``collect`` 让游标落位再造事件。
"""

from __future__ import annotations

import datetime
import json
from types import SimpleNamespace

import pytest

from canon.core.audit import CST
from canon.core.config import LarkSettings
from canon.identity.access import viewer_from_db
from canon.identity.users import create_user
from canon.notify import events, outbox, render
from canon.notify.collect import collect
from canon.skills import package, store

HOOK = "https://open.larksuite.com/open-apis/bot/v2/hook/abc"
LARK = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK})
NOW = datetime.datetime.now(CST)
MIB = 1024 * 1024
ZERO = {"enqueued": 0, "skipped": 0}


@pytest.fixture(autouse=True)
def users(conn, monkeypatch):
    monkeypatch.setattr("canon.identity.users.hash_password", lambda password: "x")  # argon2 太慢，这里用不上
    for name, roles in (("boss", ["admin"]), ("alice", ["dev"]), ("bob", ["dev"]), ("carol", ["dev"]), ("dave", ["ops"])):
        create_user(conn, name, "pw-for-tests-1", roles=roles)


@pytest.fixture
def root(tmp_path):
    return tmp_path / "skills"


def S(**overrides):
    values = dict(writeback_enabled=True, public_url="https://canon.example", lark=LARK)
    return SimpleNamespace(**{**values, **overrides})


def viewer(conn, name):
    v = viewer_from_db(conn, name, write_allowed=True)
    assert v is not None
    return v


def pkg(name="my-tester"):
    skill_md = f"---\nname: {name}\ndescription: 打 beta 接口\n---\n# {name}\n"
    return package.precheck(
        [package.Entry("SKILL.md", skill_md.encode()), package.Entry("scripts/run.py", b"print('hi')\n")],
        max_bytes=MIB,
    )


def submitted(conn, root, user, version, *, changes=None):
    v = viewer(conn, user)
    d = store.create_draft(conn, v, pkg(), root=root, now=NOW)
    card = {"changes": changes or f"改动 {version}"}
    store.update_draft(conn, v, d.id, version=version, card=card, findings_ack=True, now=NOW)
    return store.submit(conn, v, d.id, root=root, now=NOW)


def listed(conn, root, version, *, changes=None):
    """alice 上传、boss 通过：一个已上架的版本。"""
    submitted(conn, root, "alice", version, changes=changes)
    return store.review(conn, viewer(conn, "boss"), "my-tester", version, decision="approve", now=NOW)


def installed(conn, **versions):
    for name, version in versions.items():
        store.record_install(conn, name, "my-tester", version, via="report", now=NOW)


def armed(conn, settings=None):
    settings = settings or S()
    assert collect(conn, settings) == ZERO
    return settings


def rows(conn, **where):
    sql = "SELECT * FROM notification"
    if where:
        sql += " WHERE " + " AND ".join(f"{k} = ?" for k in where)
    return conn.execute(sql + " ORDER BY id", tuple(where.values())).fetchall()


def sent(conn):
    """(kind, channel, recipient) 的集合，状态不是 skipped 的。"""
    return {(r["kind"], r["channel"], r["recipient"]) for r in rows(conn) if r["status"] != "skipped"}


def vid(conn, version):
    return store.get_version(conn, "my-tester", version).id


# ── 收集 ─────────────────────────────────────────────────────────


def test_user_submit_queues_a_group_card(conn, root):
    listed(conn, root, "1.0.0")
    s = armed(conn)
    submitted(conn, root, "alice", "1.0.1")
    assert collect(conn, s) == {"enqueued": 1, "skipped": 0}
    [row] = rows(conn)
    assert (row["channel"], row["kind"], row["recipient"], row["status"]) == ("group", "skill_pending", "", "pending")
    assert (row["subject_kind"], row["subject_id"]) == ("skill_version", vid(conn, "1.0.1"))
    assert json.loads(row["payload"]) == {"skill": "my-tester", "version": "1.0.1", "uploader": "alice"}
    assert row["dedup_key"] == f"sk:{vid(conn, '1.0.1')}:skill_pending:group:"
    assert collect(conn, s) == ZERO


def test_no_group_bot_means_no_card(conn, root):
    s = armed(conn, S(lark=None))
    submitted(conn, root, "alice", "1.0.0")
    assert collect(conn, s) == ZERO
    assert rows(conn) == []


def test_review_publish_and_yank_notify_nobody(conn, root):
    """通过 / 驳回 / 管理员直接上架 / 撤回版本，原来各发一批私信（上传者、装着旧版或这一版的人）；现在一条都不发。"""
    listed(conn, root, "1.0.0")
    listed(conn, root, "1.0.1")
    installed(conn, alice="1.0.0", bob="1.0.0", carol="1.0.1", dave="1.0.1")
    submitted(conn, root, "alice", "1.1.0")
    submitted(conn, root, "alice", "1.2.0")
    s = armed(conn)
    store.review(conn, viewer(conn, "boss"), "my-tester", "1.1.0", decision="approve", now=NOW)
    store.review(conn, viewer(conn, "boss"), "my-tester", "1.2.0", decision="reject", note="脚本里有写死的账号", now=NOW)
    store.yank(conn, viewer(conn, "boss"), "my-tester", "1.0.1", note="打错环境", now=NOW)
    submitted(conn, root, "boss", "1.3.0")  # 管理员直接上架（skill_publish）
    assert collect(conn, s) == ZERO
    assert rows(conn) == []


def test_a_version_that_is_gone_is_skipped(conn, root):
    submitted(conn, root, "alice", "1.0.0")
    s = armed(conn)
    submitted(conn, root, "alice", "1.0.1")
    conn.execute("DELETE FROM skill_version")
    assert collect(conn, s) == ZERO
    assert rows(conn) == []


def test_a_status_that_moved_on_is_queued_as_skipped(conn, root):
    s = armed(conn)
    submitted(conn, root, "alice", "1.0.0")
    store.review(conn, viewer(conn, "boss"), "my-tester", "1.0.0", decision="approve", now=NOW)
    collect(conn, s)
    [row] = rows(conn)
    assert (row["kind"], row["status"], row["error"]) == ("skill_pending", "skipped", "状态已变")


# ── 词表 ─────────────────────────────────────────────────────────


def test_kind_label_and_vocabulary_for_the_pending_card():
    assert events.KIND_LABELS["skill_pending"] == "新技能待审"
    assert events.SKILL_AUDIT_ACTIONS == ("skill_submit",)
    for gone in ("skill_approved", "skill_rejected", "skill_released", "skill_yanked"):
        assert gone not in events.KIND_LABELS
    for action in ("skill_publish", "skill_approve", "skill_reject", "skill_yank", "skill_withdraw"):
        assert events.for_audit(action) == []
    assert events.for_audit("skill_submit") == [events.Target("skill_pending", ("pending",))]


# ── 渲染 ─────────────────────────────────────────────────────────


def card_text(card):
    return json.dumps(card, ensure_ascii=False)


def test_render_pending_card_carries_no_content(conn, root):
    s = armed(conn)
    submitted(conn, root, "alice", "1.0.0", changes="这是改动说明 ZZZ")
    # 扫描命中、文件都在库里，卡片里不该出现
    hit = [{"path": "bin/x.py", "line": 1, "rule": "password", "masked": "Abcd****"}]
    conn.execute("UPDATE skill_version SET findings = ? WHERE skill = 'my-tester'", (json.dumps(hit),))
    collect(conn, s)
    [row] = [outbox.get(conn, r["id"]) for r in rows(conn, kind="skill_pending")]
    card = render.render(conn, s, row)
    assert card["header"]["title"]["content"] == "新技能待审：my-tester 1.0.0"
    text = card_text(card)
    assert "alice" in text
    assert "ZZZ" not in text and "findings" not in text and "Abcd" not in text and "run.py" not in text
    [button] = card["elements"][-1]["actions"]
    assert button["text"]["content"] == "去审核"
    assert button["url"] == "https://canon.example/skills/my-tester/review/1.0.0"


def test_render_pending_skips_once_it_is_no_longer_pending(conn, root):
    submitted(conn, root, "alice", "1.0.0")
    s = armed(conn)
    submitted(conn, root, "alice", "1.0.1")
    collect(conn, s)
    [row] = [outbox.get(conn, r["id"]) for r in rows(conn, kind="skill_pending")]
    assert render.render(conn, s, row) is not None
    store.review(conn, viewer(conn, "boss"), "my-tester", "1.0.1", decision="approve", now=NOW)
    assert render.render(conn, s, row) is None
