"""保存之后，不重启，各条路上用的就是新值；恢复之后也不会卡在旧值上（8、9、12）。"""
import dataclasses, inspect
import pytest
from conftest import mcp_call
from settings_helpers import ENV_LLM, LLM_VALUES, NEW_KEY, RAW_KEY
from test_notify_worker import Net, _submit, kb  # noqa: F401 —— kb 是夹具：在 wb 上建三个账号
from canon.core import appconfig
from canon.core.config import triage_on
from canon.core.db import connect

HOOK = "https://open.larksuite.com/open-apis/bot/v2/hook/LIVEHOOKSENTINEL"

def change(db, base, group, values, secrets=None):
    conn = connect(db)
    try:
        return appconfig.save(conn, base, appconfig.plan_save(conn, base, group, values, secrets), actor="boss")
    finally:
        conn.close()

def undo(db, base, group):
    conn = connect(db)
    try:
        return appconfig.reset(conn, base, group, actor="boss")
    finally:
        conn.close()

def test_get_settings_takes_only_the_request():
    from canon.web import deps
    assert list(inspect.signature(deps.get_settings).parameters) == ["request"]

def test_the_next_request_uses_the_saved_model_and_reset_goes_back(wb_live):
    wb_live.account("boss", ["admin"])
    client = wb_live(secret_key=RAW_KEY)
    base = client.app.state.settings
    assert client.post("/api/session", json={"username": "boss", "password": "pw-123456"}).status_code == 200
    assert client.get("/api/session").json()["llm_ready"] is False
    change(wb_live.db, base, "llm", LLM_VALUES, {"api_key": NEW_KEY})
    assert client.get("/api/session").json()["llm_ready"] is True
    assert client.get("/api/agent/status").json()["model"] == "deepseek-chat"
    assert client.app.state.settings is base, "app.state 上仍然是启动时那份"
    undo(wb_live.db, base, "llm")
    assert client.get("/api/session").json()["llm_ready"] is False

def test_mcp_requests_see_it_too(wb_live):
    token = wb_live.account("boss", ["admin"], can_write=True)
    client = wb_live(secret_key=RAW_KEY, llm=ENV_LLM)
    assert "triage" not in mcp_call(client, token, "whoami")["server"]["features"]
    change(wb_live.db, client.app.state.settings, "misc", {"triage_enabled": True})
    assert "triage" in mcp_call(client, token, "whoami")["server"]["features"]

def test_the_worker_picks_up_a_webhook_on_its_next_round_without_replaying_history(kb):  # noqa: F811
    from canon.writeback import worker as W
    base = dataclasses.replace(kb.settings, public_url="https://canon.example", notify_digest_at="", secret_key=RAW_KEY)
    net = Net()
    worker = W.Worker(kb.conn, base, transport=net)
    _submit(kb)                                                    # 配上 Lark 之前就有的一条贡献
    assert "notify_collect" not in worker.tick(now=0.0)
    change(kb.settings.db_path, base, "lark_group", None, {"webhook": HOOK})
    first = worker.tick(now=10.0)
    assert first["notify_collect"] == {"enqueued": 0, "skipped": 0} and net.calls == [], "第一次启用：只落游标，不重放"
    _submit(kb)
    worker.tick(now=20.0)
    assert [url for url, *_ in net.calls] == [HOOK]

def test_the_worker_hands_the_live_settings_to_triage(wb, monkeypatch):
    from canon.writeback import triage, worker as W
    seen = []
    monkeypatch.setattr(triage, "process_one", lambda conn, settings, provider=None: seen.append(settings))
    base = dataclasses.replace(wb.settings, llm=ENV_LLM, secret_key=RAW_KEY)
    worker = W.Worker(wb.conn, base)
    worker.tick(now=0.0)
    change(wb.settings.db_path, base, "misc", {"triage_enabled": True})
    worker.tick(now=10.0)
    assert [triage_on(s) for s in seen] == [False, True]

def test_a_failed_settings_read_skips_triage_and_notify_instead_of_using_the_startup_copy(wb, monkeypatch):
    from canon.writeback import triage, worker as W
    monkeypatch.setattr(appconfig, "effective", lambda conn, base: (_ for _ in ()).throw(RuntimeError("db gone")))
    monkeypatch.setattr(triage, "process_one", lambda *a, **k: pytest.fail("不该用启动时那份去跑"))
    done = W.Worker(wb.conn, dataclasses.replace(wb.settings, llm=ENV_LLM, triage_enabled=True)).tick(now=0.0)
    assert "error" in done["settings"] and "triage" not in done and "notify_collect" not in done
