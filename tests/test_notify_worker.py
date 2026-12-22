"""通知接进 worker（任务 2）：没启用时 tick 一个键都不多；启用后每轮先收集再投递；Lark 出事不连累别的活。"""

from __future__ import annotations

import dataclasses
import datetime
import json

import pytest

from conftest import commit_file, git
from canon.core.audit import CST
from canon.core.config import LarkSettings
from canon.core.db import get_meta, set_meta
from canon.identity.access import set_role_write_scopes, viewer_from_db
from canon.identity.users import create_user
from canon.notify import collect as collect_mod
from canon.notify import alerts, deliver, digest
from canon.writeback import contributions as C
from canon.writeback import engine, readiness
from canon.writeback import worker as W

HOOK = "https://open.larksuite.com/open-apis/bot/v2/hook/SECRET-TOKEN"
LARK = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK})
OK = (200, b'{"code":0,"msg":"success"}')
OLD = "# crm · CustomerController"


class Net:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, body))
        if self.error is not None:
            raise self.error
        return OK


@pytest.fixture
def kb(wb):
    for name, roles, display in (("zhangsan", ["qa"], "张三"), ("lisi", ["dev"], "李四"), ("boss", ["admin"], "老板")):
        create_user(wb.conn, name, "pw-123456", roles=roles, display_name=display)
    set_role_write_scopes(wb.conn, "dev", [("program", True)])
    return wb


def _worker(kb, transport=None, **settings):
    return W.Worker(kb.conn, dataclasses.replace(kb.settings, **settings), transport=transport)


def _live(kb, transport=None, **settings):
    # 每日摘要默认关：不然测试结果会随「现在是不是工作日 09:30–10:30」飘；要测摘要的用例自己打开
    settings = {"notify_digest_at": "", **settings}
    return _worker(kb, transport, public_url="https://canon.example", lark=LARK, **settings)


def _submit(kb):
    viewer = viewer_from_db(kb.conn, "zhangsan", write_allowed=True)
    return C.submit(kb.conn, kb.settings, viewer, type="error", description="标题少了中文名", basename="crm-Customer", quote=OLD)


def test_tick_without_lark_has_no_notify_keys(kb):
    w = _worker(kb, public_url="https://canon.example")  # 没配 Lark
    _submit(kb)
    for now in (0, 5, 70):
        done = w.tick(now=now)
        assert not {"notify_collect", "notify_clock", "notify_deliver"} & set(done)
    assert get_meta(kb.conn, collect_mod.CURSOR_EVENT) is None, "游标一个字节都没碰"
    assert kb.conn.execute("SELECT count(*) FROM notification").fetchone()[0] == 0
    # 配了 Lark 但没有对外地址：同样不生效
    done = _worker(kb, lark=LARK).tick(now=0)
    assert not {"notify_collect", "notify_clock", "notify_deliver"} & set(done)


def test_tick_collects_and_delivers(kb):
    net = Net()
    w = _live(kb, net)
    first = w.tick(now=0)
    assert first["notify_collect"] == {"enqueued": 0, "skipped": 0}, "第一轮只落游标，不重放历史"
    assert first["notify_deliver"] == {"sent": 0, "retry": 0, "skipped": 0}
    c = _submit(kb)
    second = w.tick(now=5)
    assert second["notify_collect"] == {"enqueued": 1, "skipped": 0}
    assert second["notify_deliver"] == {"sent": 1, "retry": 0, "skipped": 0}
    [(url, body)] = net.calls
    assert url == HOOK
    assert f"新贡献待审 #{c.id}".encode("utf-8") in body
    w.tick(now=10)
    assert len(net.calls) == 1, "一张卡片，不重复"


def test_notify_runs_after_triage_and_after_the_other_jobs(kb):
    w = _live(kb, Net())
    keys = list(w.tick(now=0))
    assert keys[-4:] == ["triage", "notify_collect", "notify_clock", "notify_deliver"]
    assert keys.index("push") < keys.index("triage")


def test_lark_failure_does_not_break_other_jobs(kb):
    net = Net(error=OSError(f"cannot reach {HOOK}"))
    w = _live(kb, net)
    w.tick(now=0)
    _submit(kb)
    done = w.tick(now=61)
    assert done["notify_deliver"] == {"sent": 0, "retry": 1, "skipped": 0}
    assert "push" in done and "claims" in done, "该跑的活都跑了"
    assert "triage" in done
    assert "SECRET-TOKEN" not in json.dumps(done, default=str)


def test_a_crashing_collector_is_contained_and_delivery_still_runs(kb, monkeypatch):
    w = _live(kb, Net())
    monkeypatch.setattr(collect_mod, "collect", lambda *a, **k: 1 / 0)
    done = w.tick(now=0)
    assert "ZeroDivisionError" in done["notify_collect"]["error"]
    assert done["notify_deliver"] == {"sent": 0, "retry": 0, "skipped": 0}
    assert "triage" in done

    monkeypatch.undo()
    monkeypatch.setattr(deliver, "run", lambda *a, **k: 1 / 0)
    done = w.tick(now=5)
    assert "ZeroDivisionError" in done["notify_deliver"]["error"] and "notify_collect" in done


def test_the_injected_wall_clock_and_transport_reach_the_notify_jobs(kb, monkeypatch):
    seen = {}

    def fake_collect(conn, settings, now=None):
        seen["collect"] = now
        return {}

    def fake_run(conn, settings, transport=None, now=None, **kw):
        seen.update(deliver=now, transport=transport)
        return {}

    monkeypatch.setattr(collect_mod, "collect", fake_collect)
    monkeypatch.setattr(deliver, "run", fake_run)
    net = Net()
    wall = datetime.datetime(2026, 11, 12, 9, 30, tzinfo=CST)
    _live(kb, net).tick(now=0, wall=wall)
    assert seen == {"collect": wall, "deliver": wall, "transport": net}
    seen.clear()
    _live(kb).tick(now=0)
    assert seen == {"collect": None, "deliver": None, "transport": None}, "wall 不给 = 现在的北京时间（由下游取）"


# ── 定时的那件活（摘要、到期提醒、告警、清理） ──────────────────────
THU_0931 = datetime.datetime(2026, 11, 12, 9, 31, tzinfo=CST)


def test_the_clock_job_runs_once_a_minute(kb, monkeypatch):
    calls = []
    monkeypatch.setattr(digest, "clock_jobs", lambda conn, settings, now=None: calls.append(now) or {})
    w = _live(kb, Net())
    assert "notify_clock" in w.tick(now=0)
    for now in (5, 30, 59.9):
        assert "notify_clock" not in w.tick(now=now)
    assert "notify_clock" in w.tick(now=60)
    assert "notify_clock" not in w.tick(now=65)
    assert len(calls) == 2


def test_the_clock_job_reaches_the_wall_clock_and_result_is_reported(kb, monkeypatch):
    seen = []

    def fake(conn, settings, now=None):
        seen.append((conn, settings, now))
        return {"digest": False, "alerts": 0, "purged": 0}

    monkeypatch.setattr(digest, "clock_jobs", fake)
    w = _live(kb, Net())
    done = w.tick(now=0, wall=THU_0931)
    assert done["notify_clock"] == {"digest": False, "alerts": 0, "purged": 0}
    assert seen == [(kb.conn, w.settings, THU_0931)]
    seen.clear()
    _live(kb, Net()).tick(now=0)
    assert seen[0][2] is None, "wall 不给 = 现在的北京时间（由下游取）"


def test_the_digest_is_enqueued_and_delivered_in_the_same_tick(kb):
    net = Net()
    w = _live(kb, net, notify_digest_at="09:30")
    _submit(kb)  # 一条待审
    done = w.tick(now=0, wall=THU_0931)
    assert done["notify_clock"]["digest"] is True
    contents = [body.decode("utf-8") for _, body in net.calls]
    assert any("知识库待办摘要 · 11-12" in c for c in contents), "时钟在收集与投递之间：摘要当轮就发出去"
    w.tick(now=60, wall=THU_0931 + datetime.timedelta(minutes=1))
    assert sum("知识库待办摘要" in c for c in (b.decode("utf-8") for _, b in net.calls)) == 1, "同一天只一条"


def test_an_alert_goes_out_through_the_worker(kb):
    net = Net()
    w = _live(kb, net)
    minute = datetime.timedelta(minutes=1)
    w.tick(now=0, wall=THU_0931)  # 第一轮会顺带跑就绪自检（每小时一次），让它先过去，下面再注入「未就绪」
    readiness._store(kb.conn, readiness.Readiness(False, "工作树不干净", "2026-11-12T09:00:00+08:00", 0))
    done = w.tick(now=60, wall=THU_0931 + minute)
    assert done["notify_clock"]["alerts"] == 0, "第一次看到未就绪：只记起点，持续满 10 分钟才报"
    assert done["notify_deliver"]["sent"] == 0 and net.calls == []
    done = w.tick(now=660, wall=THU_0931 + 11 * minute)
    assert done["notify_clock"]["alerts"] == 1
    assert done["notify_deliver"]["sent"] == 1
    [(url, body)] = net.calls
    assert url == HOOK
    assert "写回不可用".encode("utf-8") in body
    assert "工作树不干净".encode("utf-8") not in body, "只配了审核群：原因是通用话"
    set_meta(kb.conn, readiness.META_READY, "1")
    done = w.tick(now=720, wall=THU_0931 + 12 * minute)
    assert done["notify_clock"]["alerts"] == 1
    assert "写回已恢复".encode("utf-8") in net.calls[-1][1]


def test_a_crashing_clock_job_does_not_stop_collect_or_deliver(kb, monkeypatch):
    net = Net()
    w = _live(kb, net)
    w.tick(now=0)
    _submit(kb)
    monkeypatch.setattr(digest, "clock_jobs", lambda *a, **k: 1 / 0)
    done = w.tick(now=61)
    assert "ZeroDivisionError" in done["notify_clock"]["error"]
    assert done["notify_collect"] == {"enqueued": 1, "skipped": 0}
    assert done["notify_deliver"]["sent"] == 1
    assert "triage" in done and "push" in done


def test_a_failing_job_inside_the_clock_is_contained_by_clock_jobs_itself(kb, monkeypatch):
    from canon.notify import alerts

    monkeypatch.setattr(alerts, "check", lambda *a, **k: 1 / 0)
    w = _live(kb, Net())
    done = w.tick(now=0, wall=THU_0931)
    assert done["notify_clock"] == {"digest": False, "alerts": 0, "purged": 0}
    assert "notify_deliver" in done


# ── 推送告警吃的是 worker 每分钟写的 notify_unpushed（不是每小时一次的就绪自检） ──────────
MIN = datetime.timedelta(minutes=1)


def _unpushed_commit(kb):
    """工作副本里留一个还没推上去的提交（站内落库、推送失败留下的那种：提交者是 Canon Bot）。"""
    commit_file(kb.repo, "program/x.md", "# x" + chr(10), as_bot=True)


def _origin_down(kb, tmp_path):
    git(kb.repo, "remote", "set-url", "origin", str(tmp_path / "nowhere.git"))


def _origin_up(kb):
    git(kb.repo, "remote", "set-url", "origin", str(kb.origin))


def _states(kb, kind):
    """这种告警各行的 state，按入队先后。"""
    return [
        json.loads(r["payload"])["state"]
        for r in kb.conn.execute("SELECT payload FROM notification WHERE kind = ? ORDER BY id", (kind,))
    ]


def _minute(w, minute):
    """第 ``minute`` 分钟的一轮：节拍时钟走 60 秒一格，挂钟从 THU_0931 起算。"""
    return w.tick(now=60 * minute, wall=THU_0931 + minute * MIN)


def test_a_push_failure_that_starts_after_a_healthy_check_is_alerted_within_minutes(kb, tmp_path):
    """就绪自检只在第 0 分钟跑过一次（健康、未推送 0）；之后推送开始失败——不必等下一次小时自检。"""
    net = Net()
    w = _live(kb, net, sync_interval=0)
    _minute(w, 0)
    assert get_meta(kb.conn, alerts.META_UNPUSHED) == "0"
    _unpushed_commit(kb)
    _origin_down(kb, tmp_path)
    for minute in range(1, 10):
        _minute(w, minute)
        assert get_meta(kb.conn, alerts.META_UNPUSHED) == "1", "push_once 每分钟把当时的数写回去"
    assert _states(kb, "alert_push") == [], "第一次看到是第 1 分钟，持续不到 10 分钟"
    for minute in range(10, 13):
        _minute(w, minute)
    assert _states(kb, "alert_push") == ["bad"], "满 10 分钟：报，且只报一条"
    bodies = [body.decode("utf-8") for _, body in net.calls]
    assert any("推送持续失败" in b for b in bodies)
    for minute in range(13, 20):
        _minute(w, minute)
    assert _states(kb, "alert_push") == ["bad"], "一直失败：不重复报"


def test_a_push_that_fails_once_and_then_succeeds_never_raises_the_alert(kb, tmp_path):
    """第 0 分钟的就绪自检把「未推送 1」记下来了；第 1 分钟推送失败，第 2 分钟成功。
    以前这个 1 要等下一次小时自检才会变，满 10 分钟就误报；现在每分钟刷新，成功那一分钟就清零。"""
    net = Net()
    _unpushed_commit(kb)
    _origin_down(kb, tmp_path)
    w = _live(kb, net, sync_interval=0)
    _minute(w, 0)
    assert get_meta(kb.conn, alerts.META_UNPUSHED) == "1"
    _minute(w, 1)  # 推送失败
    assert get_meta(kb.conn, alerts.META_UNPUSHED) == "1"
    _origin_up(kb)
    _minute(w, 2)  # 推送成功
    assert get_meta(kb.conn, alerts.META_UNPUSHED) == "0"
    assert git(kb.origin, "rev-list", "--count", "main").strip() == git(kb.repo, "rev-list", "--count", "main").strip()
    for minute in range(3, 25):
        _minute(w, minute)
    assert _states(kb, "alert_push") == [], "没有任何「坏」"
    assert not any("推送持续失败" in body.decode("utf-8") for _, body in net.calls)


def test_a_successful_push_after_the_alert_sends_the_recovery_in_the_same_round(kb, tmp_path):
    net = Net()
    _unpushed_commit(kb)
    _origin_down(kb, tmp_path)
    w = _live(kb, net, sync_interval=0)
    for minute in range(0, 12):
        _minute(w, minute)
    assert _states(kb, "alert_push") == ["bad"]
    _origin_up(kb)
    done = _minute(w, 12)  # 这一轮 push_once 先推成功，随后的时钟那一件活看到未推送数归零
    assert done["push"]["pushed"] is True
    assert done["notify_clock"]["alerts"] >= 1
    assert _states(kb, "alert_push") == ["bad", "ok"]
    assert any("推送已恢复" in body.decode("utf-8") for _, body in net.calls[-3:]), "当轮就发出去"
    for minute in range(13, 20):
        _minute(w, minute)
    assert _states(kb, "alert_push") == ["bad", "ok"]


def test_an_unreadable_unpushed_count_is_not_recorded_as_zero_and_never_looks_like_a_recovery(kb, tmp_path):
    """git 数不出未推送数（这里是没有上游）：``push_once`` 不写 ``notify_unpushed``——写 0 会把已报的推送告警误判成恢复。"""
    net = Net()
    _unpushed_commit(kb)
    _origin_down(kb, tmp_path)
    w = _live(kb, net, sync_interval=0)
    for minute in range(0, 12):
        _minute(w, minute)
    assert _states(kb, "alert_push") == ["bad"]
    assert get_meta(kb.conn, alerts.META_UNPUSHED) == "1"
    git(kb.repo, "branch", "--unset-upstream")  # 从此 @{u}..HEAD 数不出来
    for minute in range(12, 18):
        out = _minute(w, minute)["push"]
        assert out["unpushed"] is None and out["pushed"] is False and out["merged"] == []
    assert get_meta(kb.conn, alerts.META_UNPUSHED) == "1", "没写 0"
    assert _states(kb, "alert_push") == ["bad"], "没有「推送已恢复」"
    assert not any("推送已恢复" in body.decode("utf-8") for _, body in net.calls)


def test_the_push_alert_survives_readiness_being_recomputed_without_an_upstream(kb, tmp_path):
    """端到端：推送告警已 bad，上游消失；随后页面访问（``readiness.current``）与每小时的就绪自检都会重算就绪——
    没有上游时它必然把自己缓存里的未推送数写成 0。推送告警不看那个数，时间走过一个多小时也不会报「推送已恢复」。"""
    net = Net()
    _unpushed_commit(kb)
    _origin_down(kb, tmp_path)
    w = _live(kb, net, sync_interval=0)
    for minute in range(0, 12):
        _minute(w, minute)
    assert _states(kb, "alert_push") == ["bad"]
    git(kb.repo, "branch", "--unset-upstream")
    page_view = datetime.datetime.now(CST) + datetime.timedelta(minutes=5)  # 缓存已过期：会真的重算
    got = readiness.current(kb.conn, w.settings, now=page_view)
    assert got.ready is False and got.unpushed == 0, "就绪重算把自己的未推送数写成了 0（没有上游）"
    assert get_meta(kb.conn, readiness.META_UNPUSHED) == "0"
    for minute in (12, 13, 14, 20, 30, 45, 59, 60, 61, 75, 90, 119, 120, 121, 130):  # 60、120 分钟各跑一次就绪自检
        _minute(w, minute)
        readiness.current(kb.conn, w.settings, now=page_view + datetime.timedelta(minutes=minute))
        assert get_meta(kb.conn, readiness.META_UNPUSHED) == "0"
    assert _states(kb, "alert_push") == ["bad"], "告警状态一直是 bad，没有恢复"
    assert not any("推送已恢复" in body.decode("utf-8") for _, body in net.calls)
    assert get_meta(kb.conn, alerts.META_UNPUSHED) == "1", "推送告警的数据源没被动过"


def test_push_once_no_longer_touches_readinesss_unpushed_key(kb, monkeypatch):
    """``readiness.META_UNPUSHED`` 完全归就绪自己管；``push_once`` 只写通知自己的 ``alerts.META_UNPUSHED``。"""
    w = _worker(kb)
    readiness._store(kb.conn, readiness.Readiness(True, None, "2026-11-12T09:00:00+08:00", 5))
    w.push_once()  # 工作副本干净、没有要推的
    assert get_meta(kb.conn, alerts.META_UNPUSHED) == "0"
    assert get_meta(kb.conn, readiness.META_UNPUSHED) == "5", "就绪缓存里的数不动"
    assert readiness.cached(kb.conn).unpushed == 5
    monkeypatch.setattr(W, "rev_count", lambda root, spec: 3)
    monkeypatch.setattr(engine, "push_pending", lambda *a, **k: engine.PushResult(False, 2, "推不上去"))
    out = w.push_once()
    assert out["unpushed"] == 2
    assert get_meta(kb.conn, alerts.META_UNPUSHED) == "2"
    cached = readiness.cached(kb.conn)
    assert cached.unpushed == 5 and cached.ready is True and cached.checked_at == "2026-11-12T09:00:00+08:00"
    assert alerts.META_UNPUSHED != readiness.META_UNPUSHED


def test_the_count_is_written_as_a_plain_decimal_the_alert_reads_back(kb, monkeypatch):
    w = _worker(kb)
    monkeypatch.setattr(W, "rev_count", lambda root, spec: 3)
    monkeypatch.setattr(engine, "push_pending", lambda *a, **k: engine.PushResult(False, 3, "推不上去"))
    w.push_once()
    assert get_meta(kb.conn, alerts.META_UNPUSHED) == "3"
    assert alerts._push_reason(kb.conn) == "有 3 个提交还没推送上去"


def test_push_once_leaves_the_count_alone_when_it_does_not_know(kb, monkeypatch):
    w = _worker(kb)
    set_meta(kb.conn, alerts.META_UNPUSHED, "4")
    monkeypatch.setattr(W, "rev_count", lambda root, spec: 4)
    monkeypatch.setattr(engine, "push_pending", lambda *a, **k: engine.PushResult(False, -1, "等锁超时"))
    assert w.push_once()["unpushed"] == -1
    assert get_meta(kb.conn, alerts.META_UNPUSHED) == "4", "-1 是「不知道」，不能写成数、更不能当成 0"
    # 读不出未推送数（GitError）：什么也不写
    def broken(root, spec):
        raise W.GitError("rev-list 坏了")

    monkeypatch.setattr(W, "rev_count", broken)
    assert w.push_once()["unpushed"] is None
    assert get_meta(kb.conn, alerts.META_UNPUSHED) == "4"
    assert get_meta(kb.conn, readiness.META_UNPUSHED) is None, "就绪那个键从头到尾没被碰"


def test_push_once_does_not_rewrite_an_unchanged_count(kb, monkeypatch):
    w = _worker(kb)
    w.push_once()
    writes = []
    real = W.set_meta
    monkeypatch.setattr(W, "set_meta", lambda conn, key, value: writes.append((key, value)) or real(conn, key, value))
    for _ in range(3):
        w.push_once()
    assert writes == [], "稳态下每分钟零写"
