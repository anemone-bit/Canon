"""后台 worker：tick 单步——各活的节拍、一件出错不连累别的、重启恢复、同步、重推与
提案收尾、认领过期、后台线程；`/api/admin/writeback`；以及「贡献 → 预处理 → 审核 → 落库」全链路。"""

from __future__ import annotations

import dataclasses
import datetime
import shutil
import sqlite3
import threading

import pytest

from conftest import ScriptedProvider, commit_file, git, tool_turn
from canon.core.audit import CST
from canon.core.config import LlmSettings, Settings
from canon.core.db import connect, get_meta
from canon.core.version import content_version
from canon.identity.access import set_role_write_scopes, viewer_for, viewer_from_db
from canon.identity.users import create_user
from canon.query.docs import get_doc
from canon.writeback import contributions as C
from canon.writeback import engine, publish
from canon.writeback import proposals as P
from canon.writeback import worker as W
from canon.writeback.attribution import Attribution
from canon.writeback.sync import META_SYNCED_AT

LLM = LlmSettings(provider="openai", base_url=None, api_key="sk-test", model="fake-model")
API = "program/apis/crm/crm-Customer.md"
OLD = "# crm · CustomerController"
NEW = "# crm · CustomerController（客户接口）"
BOSS = viewer_for("boss", ["admin"], write_allowed=True)
VERDICT = {"route": "verify", "summary": "要对一下源码", "confidence": "medium", "reasoning": "要看 CustomerController.cs"}
TEXT = {
    **VERDICT,
    "route": "text",
    "summary": "标题缺中文名",
    "confidence": "high",
    "reasoning": "纯文字补充",
    "located": {"basename": "crm-Customer", "section": None, "excerpt": OLD},
    "draft": {"replacements": [{"old": OLD, "new": NEW}]},
}
JOBS = ("check_readiness", "sync_once", "push_once", "expire_claims", "triage_once")


@pytest.fixture
def kb(wb):
    for name, roles, display in (("zhangsan", ["qa"], "张三"), ("lisi", ["dev"], "李四"), ("boss", ["admin"], "老板")):
        create_user(wb.conn, name, "pw-123456", roles=roles, display_name=display)
    set_role_write_scopes(wb.conn, "dev", [("program", True)])
    return wb


def V(kb, name):
    return viewer_from_db(kb.conn, name, write_allowed=True)


def _worker(kb, provider=None, **settings):
    return W.Worker(kb.conn, dataclasses.replace(kb.settings, **settings), provider=provider)


def _submit(kb, settings=None):
    return C.submit(
        kb.conn, settings or kb.settings, V(kb, "zhangsan"),
        type="error", description="标题少了中文名", basename="crm-Customer", quote=OLD,
    )


# ── 节拍 ─────────────────────────────────────────────────────────


def test_each_job_keeps_its_own_beat(kb, monkeypatch):
    w = _worker(kb, sync_interval=300)
    ran: list[str] = []
    for job in JOBS:
        monkeypatch.setattr(w, job, lambda job=job: ran.append(job))

    def beat(now):
        ran.clear()
        w.tick(now=now)
        return set(ran)

    assert beat(0) == set(JOBS), "第一轮全都跑"
    assert beat(5) == {"triage_once"}, "预处理每轮一条"
    assert beat(61) == {"push_once", "expire_claims", "triage_once"}, "推送重试与认领过期每分钟"
    assert beat(100) == {"triage_once"}
    assert beat(300) == {"sync_once", "push_once", "expire_claims", "triage_once"}, "定时同步按 CANON_SYNC_INTERVAL"
    assert beat(3600) == set(JOBS), "就绪自检每小时"


def test_a_sync_interval_of_zero_turns_the_timed_sync_off(kb, monkeypatch):
    w = _worker(kb, sync_interval=0)
    monkeypatch.setattr(w, "sync_once", lambda: pytest.fail("不该同步"))
    assert "sync" not in w.tick(now=0)


def test_one_failing_job_does_not_stop_the_others(kb, monkeypatch):
    w = _worker(kb)
    monkeypatch.setattr(w, "sync_once", lambda: 1 / 0)
    done = w.tick(now=0)
    assert "ZeroDivisionError" in done["sync"]["error"]
    assert {"readiness", "push", "claims", "triage"} <= set(done)


# ── 重启恢复与预处理 ─────────────────────────────────────────────


def test_the_first_tick_puts_stuck_triage_back_and_runs_it(kb):
    llm = dataclasses.replace(kb.settings, llm=LLM, triage_enabled=True)
    c = _submit(kb, llm)
    kb.conn.execute("UPDATE contribution SET triage_status = 'running', triage_attempts = 1 WHERE id = ?", (c.id,))
    w = W.Worker(kb.conn, llm, provider=ScriptedProvider(tool_turn("submit_triage", VERDICT)))
    done = w.tick(now=0)
    assert done["recovered"] == 1 and done["triage"] == c.id
    got = C.get(kb.conn, c.id)
    assert (got.triage_status, got.triage_result["route"]) == ("done", "verify")
    assert "recovered" not in w.tick(now=5), "重启恢复只在第一轮"


def test_without_a_queue_the_triage_job_is_a_no_op(kb):
    assert _worker(kb).triage_once() is None


# ── 同步、重推、认领 ─────────────────────────────────────────────


def test_the_timed_sync_brings_in_what_landed_elsewhere(kb, clone_of):
    other = clone_of()
    page = "---\nservice: crm\ncontroller: NewController\nevidence: 源码核实\nupdated: 2026-10-01\n---\n\n# 新\n"
    commit_file(other, "program/apis/crm/crm-New.md", page, "别处推来的", push=True)
    out = _worker(kb).sync_once()
    assert out["after"] == git(other, "rev-parse", "HEAD").strip()
    assert get_doc(kb.conn, viewer=V(kb, "lisi"), basename="crm-New") is not None
    assert get_meta(kb.conn, META_SYNCED_AT)


def test_a_push_left_behind_goes_out_and_its_proposal_is_settled(kb):
    p = P.approve(kb.conn, BOSS, P.submit(kb.conn, BOSS, kind="delete", target_basename="crm-Customer", rationale="下线").id, "好")
    landed = engine.land(
        kb.conn,
        kb.settings,
        engine.Changeset(
            subject=f"删除 crm-Customer.md（提案 #{p.id}）",
            changes=(engine.Change("delete", API, base_version=content_version((kb.repo / API).read_bytes())),),
        ),
        Attribution(change_type="proposal", author="boss", proposed_by="boss", reviewed_by="boss", proposal_id=p.id),
        viewer=BOSS,
        push=False,  # 站内落库、推送失败留下的：提交者是 Canon Bot
    )
    assert landed.ok and not landed.pushed
    P.mark_committed(kb.conn, p.id, landed.commit)
    out = _worker(kb).push_once()
    assert (out["pushed"], out["unpushed"], out["merged"]) == (True, 0, [p.id])
    assert git(kb.origin, "rev-parse", "main").strip() == landed.commit
    assert P.get(kb.conn, p.id).status == "merged"


DROP = {"kind": "delete", "target_basename": "crm-Customer", "rationale": "下线"}


def _locked(*args, **kwargs):
    raise sqlite3.OperationalError("database is locked")


def test_a_landed_proposal_whose_status_was_not_saved_is_settled(kb, monkeypatch):
    """已经推上去了，只是那一刻库正忙、状态没写进去：话要说对，下一轮自己补上，补上之后不能再拒绝。"""
    lisi = V(kb, "lisi")
    p = P.approve(kb.conn, lisi, P.submit(kb.conn, BOSS, **DROP).id, "好")
    with monkeypatch.context() as m:
        m.setattr(P, "mark_merged", _locked)
        code, reason = publish.publish_or_refusal(kb.conn, kb.settings, p, lisi)
    assert code == "pending_push" and "已通过并落库" in reason and "推送还没完成" not in reason, reason
    stuck = P.get(kb.conn, p.id)
    assert (stuck.status, stuck.commit_sha) == ("approved_pending_push", None)

    assert _worker(kb).push_once()["merged"] == [p.id]
    got = P.get(kb.conn, p.id)
    assert (got.status, got.commit_sha) == ("merged", git(kb.origin, "rev-parse", "main").strip())
    with pytest.raises(ValueError, match="merged"):
        P.reject(kb.conn, BOSS, p.id, "算了")


def test_a_proposal_still_being_landed_is_not_settled(kb, monkeypatch):
    """落库正做到「提交了、还没推」：这个提交可能还会撤回，不能先说成已合入。"""
    p = P.approve(kb.conn, BOSS, P.submit(kb.conn, BOSS, **DROP).id, "好")
    with monkeypatch.context() as m:
        m.setattr(P, "mark_merged", _locked)
        with pytest.raises(publish.PushFailed):
            publish.publish(kb.conn, kb.settings, p, BOSS, push=False)
    monkeypatch.setattr(W, "rev_count", lambda *a, **kw: 0)  # 数的那一刻还没提交
    assert _worker(kb).push_once()["merged"] == []
    assert P.get(kb.conn, p.id).status == "approved_pending_push"


@pytest.mark.parametrize("decide", [P.approve, P.reject])
def test_a_reused_number_does_not_pick_up_an_old_commit(kb, decide):
    """换了索引库，提案编号从头来过：历史里同号、又动过同一篇的旧提交，不是这一条落的。"""
    content = (kb.repo / API).read_text(encoding="utf-8").replace(OLD, NEW)
    old = engine.land(
        kb.conn,
        kb.settings,
        engine.Changeset(
            subject="以前的 #1",
            changes=(engine.Change("edit", API, content=content, base_version=content_version((kb.repo / API).read_bytes())),),
        ),
        Attribution(change_type="proposal", author="boss", proposed_by="boss", reviewed_by="boss", proposal_id=1),
        viewer=BOSS,
    )
    assert old.ok and old.pushed, old
    p = decide(kb.conn, BOSS, P.submit(kb.conn, BOSS, **DROP).id, "看过了")
    assert p.id == 1 and publish.find_landed_commit(kb.conn, kb.settings, p) is None
    unsure = dataclasses.replace(p, base_commit=None)
    assert publish.find_landed_commit(kb.conn, kb.settings, unsure) == old.commit, "旧提交要真的撞上"
    for i, base in enumerate((p.base_commit, None, "deadbeef" * 5)):  # 基准没记下、认不出来的也不能算
        kb.conn.execute("UPDATE proposal SET base_commit = ? WHERE id = ?", (base, p.id))
        commit_file(kb.repo, f"llm/services/x{i}.md", "# x\n", "站内留下的", as_bot=True)
        out = _worker(kb).push_once()
        assert (out["pushed"], out["merged"]) == (True, []), base
        assert P.get(kb.conn, p.id).status == p.status


def test_a_proposal_rejected_while_landing_is_settled_once_pushed(kb, tmp_path, monkeypatch):
    p = P.approve(kb.conn, BOSS, P.submit(kb.conn, BOSS, **DROP).id, "好")
    real = engine.land

    def land(*args, **kwargs):
        P.reject(kb.conn, BOSS, p.id, "正好这时候拒了")
        return real(*args, **kwargs)

    monkeypatch.setattr(engine, "land", land)
    git(kb.repo, "remote", "set-url", "origin", str(tmp_path / "no-such-remote"))
    with pytest.raises(publish.PushFailed):
        publish.publish(kb.conn, kb.settings, p, BOSS)
    git(kb.repo, "remote", "set-url", "origin", str(kb.origin))
    assert P.get(kb.conn, p.id).status == "rejected"
    assert _worker(kb).push_once()["merged"] == [p.id], "内容真的推上去了"


def test_with_nothing_to_push_the_push_job_stays_quiet(kb):
    assert _worker(kb).push_once() == {"pushed": False, "unpushed": 0, "reason": None, "merged": []}


def test_claims_past_their_deadline_are_released(kb):
    c = C.send_to_todo(
        kb.conn, kb.settings, V(kb, "lisi"), _submit(kb).id, claim=True, now=datetime.datetime(2026, 1, 1, tzinfo=CST)
    )
    assert c.claimed_by == "lisi"
    assert _worker(kb).expire_claims() == 1
    assert C.get(kb.conn, c.id).claimed_by is None


# ── 后台线程与 serve ─────────────────────────────────────────────


def test_the_background_thread_ticks_until_told_to_stop(kb, monkeypatch):
    ticked = threading.Event()
    monkeypatch.setattr(W.Worker, "tick", lambda self, now=None: ticked.set() or {})
    thread, stop = W.start_background(kb.settings, interval=0.01)
    assert ticked.wait(5) and thread.daemon
    stop.set()
    thread.join(5)
    assert not thread.is_alive()


@pytest.mark.parametrize("enabled", [True, False])
def test_serve_starts_the_worker_only_when_writeback_is_on(monkeypatch, tmp_path, mini_kb, enabled):
    import uvicorn

    from canon import cli

    kb_copy = tmp_path / "kb"
    shutil.copytree(mini_kb, kb_copy)
    env = {"CANON_KB_ROOT": str(kb_copy), "CANON_DB_PATH": str(tmp_path / "serve.db")}
    if enabled:
        env["CANON_WRITEBACK_ENABLED"] = "1"
    started = []
    monkeypatch.setattr(cli, "environ", lambda: env)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    monkeypatch.setattr(W, "start_background", lambda settings, **kw: started.append(settings) or (None, None))
    assert cli.main(["serve"]) == 0
    assert len(started) == (1 if enabled else 0)


# ── /api/admin/writeback ─────────────────────────────────────────


def _login(make, name, **overrides):
    client = make(**overrides)
    assert client.post("/api/session", json={"username": name, "password": "pw-123456"}).status_code == 200
    return client


def test_the_writeback_overview_for_admins(wb_live):
    boss_ro = wb_live.account("boss", ["admin"], display_name="老板")  # account() 顺带签一枚只读 token
    wb_live.account("lisi", ["dev"])
    boss = _login(wb_live, "boss")
    body = boss.get("/api/admin/writeback").json()
    assert set(body) == {"enabled", "ready", "reason", "unpushed", "last_sync_at", "last_sync_error", "triage", "notify"}
    assert (body["enabled"], body["unpushed"], body["triage"]) == (True, 0, {"queued": 0, "failed": 0})

    commit_file(wb_live.repo, "llm/services/x.md", "# x\n", "站内留下的", as_bot=True)
    conn = connect(wb_live.db)
    for status in ("queued", "running", "failed", "done"):
        conn.execute(
            "INSERT INTO contribution (created_at, updated_at, author, channel, type, target_dir, description, triage_status) "
            "VALUES ('t', 't', 'lisi', 'web', 'other', 'program/apis/crm', 'x', ?)",
            (status,),
        )
    conn.close()
    body = boss.get("/api/admin/writeback").json()
    assert body["unpushed"] == 1
    assert body["triage"] == {"queued": 2, "failed": 1}, "排队的含正在跑的"

    reader = wb_live()
    reader.headers["Authorization"] = f"Bearer {boss_ro}"
    assert reader.get("/api/admin/writeback").status_code == 200, "读类端点：admin 的只读 token 也能看"
    assert _login(wb_live, "lisi").get("/api/admin/writeback").status_code == 404
    assert _login(wb_live, "boss", writeback_enabled=False).get("/api/admin/writeback").status_code == 404


# ── 全链路：贡献 → 预处理 → 审核 → 落库 ──────────────────────────


def test_a_contribution_goes_all_the_way_into_the_knowledge_base(wb_live):
    wb_live.account("zhangsan", ["qa"], display_name="张三")
    wb_live.account("lisi", ["dev"], display_name="李四", write_rules={"dev": [("program", True)]})
    author = _login(wb_live, "zhangsan", llm=LLM, triage_enabled=True)
    r = author.post("/api/contributions", json={"type": "error", "description": "标题少了中文名", "basename": "crm-Customer", "quote": OLD})
    assert r.status_code == 201 and r.json()["triage"] == "queued"
    cid = r.json()["id"]

    conn = connect(wb_live.db)
    settings = Settings(kb_root=wb_live.repo, db_path=wb_live.db, writeback_enabled=True, llm=LLM, triage_enabled=True)
    worker = W.Worker(conn, settings, provider=ScriptedProvider(tool_turn("submit_triage", TEXT)))
    assert worker.tick(now=0)["triage"] == cid
    conn.close()

    reviewer = _login(wb_live, "lisi", llm=LLM, triage_enabled=True)
    detail = reviewer.get(f"/api/contributions/{cid}").json()
    assert detail["triage"]["route"] == "text" and detail["draft_stale"] is False
    assert NEW in detail["draft_content"] and "adopt" in detail["actions"]
    landed = reviewer.post(f"/api/contributions/{cid}/adopt", json={"note": "照草稿"})
    assert landed.status_code == 200 and landed.json()["pushed"] is True, landed.text[:300]
    assert git(wb_live.origin, "rev-parse", "main").strip() == landed.json()["commit"]
    assert NEW.encode("utf-8") in (wb_live.repo / API).read_bytes()
    assert author.get("/api/session").json()["counts"]["mine_unseen"] == 1
    assert author.get(f"/api/contributions/{cid}").json()["status"] == "landed"
