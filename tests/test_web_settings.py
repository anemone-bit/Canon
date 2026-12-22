# 系统设置的四个接口：看、存、恢复、测试（任务 6）。
import json
import threading
import time

import pytest
from conftest import ScriptedProvider, text_turn
from settings_helpers import ENV_KEY, ENV_LLM, HOOK2, LLM_VALUES, NEW_KEY, RAW_KEY
from test_web_notify import BOT, HOOK, Net, SECRETS, _login
from canon.agent.llm.base import ProviderError
from canon.core import appconfig
from canon.core.db import connect

ALL_SECRETS = (*SECRETS, "ENVKEYSENTINEL", "NEWKEYSENTINEL", "HOOK2SENTINEL", RAW_KEY)


@pytest.fixture
def site(wb_live):
    wb_live.boss_ro = wb_live.account("boss", ["admin"])
    wb_live.lisi = wb_live.account("lisi", ["dev"], can_write=True)
    return wb_live


def boss(site, **overrides):
    return _login(site, "boss", **{"secret_key": RAW_KEY, **overrides})


def rows(site, sql, *args):
    conn = connect(site.db)
    try:
        return [tuple(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


def audits(site, action):
    return [json.loads(d) for (d,) in rows(site, "SELECT detail FROM audit WHERE action = ? ORDER BY id", action)]


def test_get_lists_the_six_groups_and_no_secret(site):
    r = boss(site, llm=ENV_LLM, lark=BOT).get("/api/admin/settings")
    assert r.status_code == 200 and r.json()["secret_store"] is True
    assert [g["key"] for g in r.json()["groups"]] == ["llm", "bots", "lark_login", "lark_group", "notify", "misc"]
    assert r.json()["groups"][0]["secrets"] == {"api_key": True}
    assert not [s for s in ALL_SECRETS if s in r.text]


def test_who_may_do_what(site):
    anon = site(secret_key=RAW_KEY)
    assert anon.get("/api/admin/settings").status_code in (401, 404)
    lisi = {"Authorization": f"Bearer {site.lisi}"}
    assert anon.get("/api/admin/settings", headers=lisi).status_code == 404
    assert anon.put("/api/admin/settings/misc", headers=lisi, json={"values": {}}).status_code == 404
    ro = {"Authorization": f"Bearer {site.boss_ro}"}
    assert anon.get("/api/admin/settings", headers=ro).status_code == 200, "只读 token 也能看"
    body = {"values": {"triage_enabled": True}}
    r = anon.put("/api/admin/settings/misc", headers=ro, json=body)
    assert r.status_code == 403 and "只读" in r.json()["detail"]
    from canon.identity.auth import issue_api_token
    conn = connect(site.db); rw = {"Authorization": f"Bearer {issue_api_token(conn, 'boss', 'rw', can_write=True)}"}; conn.close()
    for call in (lambda: anon.put("/api/admin/settings/misc", headers=rw, json=body),
                 lambda: anon.delete("/api/admin/settings/misc", headers=rw),
                 lambda: anon.post("/api/admin/settings/llm/test", headers=rw, json={})):
        r = call()
        assert r.status_code == 403 and "网页登录" in r.json()["detail"]["reason"]
    assert rows(site, "SELECT count(*) FROM app_setting") == [(0,)]
    assert boss(site).put("/api/admin/settings/misc", json=body).status_code == 200


def test_saving_the_model_takes_effect_at_once_and_keeps_the_env_key(site):
    c = boss(site, llm=ENV_LLM)
    r = c.put("/api/admin/settings/llm", json={"values": {**LLM_VALUES, "model": "deepseek-reasoner"}})
    assert r.status_code == 200 and (r.json()["source"], r.json()["updated_by"], r.json()["secrets"]) == ("db", "boss", {"api_key": True})
    assert c.get("/api/agent/status").json()["model"] == "deepseek-reasoner"
    assert audits(site, "settings_update")[0]["secrets_copied"] == ["api_key"]


def test_the_errors_have_the_right_codes(site):
    c = boss(site, llm=ENV_LLM)
    r = c.put("/api/admin/settings/llm", json={"values": {**LLM_VALUES, "base_url": "https://evil.example"}})
    assert r.status_code == 409 and "重新填写" in r.json()["detail"]["reason"]
    r = c.put("/api/admin/settings/notify", json={"values": {"digest_at": "9:30"}})
    assert r.status_code == 422 and r.json()["detail"]["reason"]
    r = c.put("/api/admin/settings/notify", json={"values": {"digest_at": "09:30", "skill_releases": True}})
    assert r.status_code == 422 and r.json()["detail"]["reason"], "skill_releases 已不在系统设置里：当不认识的字段"
    assert c.put("/api/admin/settings/nope", json={"values": {}}).status_code == 404
    assert c.delete("/api/admin/settings/nope").status_code == 404
    assert c.post("/api/admin/settings/misc/test", json={}).status_code == 404
    assert rows(site, "SELECT count(*) FROM app_setting") == [(0,)]


@pytest.mark.parametrize("group", ["lark_admin", "lark_app"])
def test_the_removed_lark_groups_are_404_for_save_reset_and_test(site, group):
    """管理员群与 Lark 应用（私信）都已删掉、不在系统设置里：写、恢复、测试都 404，什么也没写、没发。"""
    net = Net()
    c = boss(site, lark=BOT, public_url="https://canon.example")
    c.app.state.lark_transport = net
    base = f"/api/admin/settings/{group}"
    assert c.put(base, json={"secrets": {"webhook": HOOK2}}).status_code == 404
    assert c.delete(base).status_code == 404
    assert c.post(base + "/test", json={}).status_code == 404
    assert [g["key"] for g in c.get("/api/admin/settings").json()["groups"]] == ["llm", "bots", "lark_login", "lark_group", "notify", "misc"]
    assert rows(site, "SELECT count(*) FROM app_setting") == [(0,)] and net.calls == []
    assert audits(site, "settings_test") == [] and audits(site, "settings_update") == []


def test_a_leftover_removed_group_row_is_ignored_by_the_page(site):
    """库里万一留着 lark_admin / lark_app 的行（这个功能没上线过，只可能是手工放的）：列表不带它、别的组照常。"""
    c = boss(site, llm=ENV_LLM, lark=BOT)
    conn = connect(site.db)
    conn.execute("INSERT INTO app_setting VALUES ('lark_admin', '{}', NULL, 't', 'u')")
    conn.execute("INSERT INTO app_setting VALUES ('lark_app', '{\"platform\": \"lark\", \"app_id\": \"x\"}', 'junk', 't', 'u')")
    conn.close()
    r = c.get("/api/admin/settings")
    assert r.status_code == 200 and [g["key"] for g in r.json()["groups"]] == ["llm", "bots", "lark_login", "lark_group", "notify", "misc"]
    assert c.put("/api/admin/settings/misc", json={"values": {"triage_enabled": True}}).status_code == 200
    assert c.get("/api/admin/writeback").json()["notify"]["channels"] == {"group": True}


def test_without_a_master_key_secret_groups_are_read_only(site):
    c = boss(site, llm=ENV_LLM, secret_key="")
    assert c.get("/api/admin/settings").json()["secret_store"] is False
    for r in (c.put("/api/admin/settings/llm", json={"values": LLM_VALUES}), c.post("/api/admin/settings/llm/test", json={})):
        assert r.status_code == 409 and "CANON_SECRET_KEY" in r.json()["detail"]["reason"]
    assert c.put("/api/admin/settings/notify", json={"values": {"digest_at": ""}}).status_code == 200


def test_a_malformed_body_is_a_reason_422_that_never_echoes_it_and_the_guards_come_first(site):
    """形状不对的请求体：422 是 {reason}、不回显提交上来的值；会话与组名的检查仍排在前面。"""
    from canon.identity.auth import issue_api_token
    c = boss(site, llm=ENV_LLM)
    bad = ({"secrets": "sk-PASTEDKEYSENTINEL"}, {"values": "x", "secrets": ["sk-PASTEDKEYSENTINEL"]}, [], "sk-PASTEDKEYSENTINEL", 5)
    for body in bad:
        for r in (c.put("/api/admin/settings/llm", json=body), c.post("/api/admin/settings/llm/test", json=body)):
            assert r.status_code == 422 and r.json()["detail"]["reason"], (body, r.text)
            assert "PASTEDKEYSENTINEL" not in r.text
    r = c.post("/api/admin/settings/llm/test", json={"values": "x"})
    assert r.status_code == 422 and r.json()["detail"]["reason"] and "x" != r.json()["detail"]["reason"]
    assert c.put("/api/admin/settings/nope", json=[]).status_code == 404, "组名先于形状"
    conn = connect(site.db); rw = {"Authorization": f"Bearer {issue_api_token(conn, 'boss', 'rw', can_write=True)}"}; conn.close()
    anon = site(secret_key=RAW_KEY, llm=ENV_LLM)  # 没有会话 cookie：只靠 token
    for call in (lambda: anon.put("/api/admin/settings/llm", headers=rw, json={"secrets": "sk-PASTEDKEYSENTINEL"}),
                 lambda: anon.post("/api/admin/settings/llm/test", headers=rw, json=[])):
        r = call()
        assert r.status_code == 403 and "网页登录" in r.json()["detail"]["reason"] and "PASTEDKEYSENTINEL" not in r.text
    assert rows(site, "SELECT count(*) FROM app_setting") == [(0,)]


def test_delete_goes_back_to_the_deploy_config_and_is_recorded_once(site):
    c = boss(site, llm=ENV_LLM)
    c.put("/api/admin/settings/llm", json={"values": {**LLM_VALUES, "model": "other"}})
    for _ in range(2):
        r = c.delete("/api/admin/settings/llm")
        assert r.status_code == 200 and r.json()["source"] == "env"
    assert audits(site, "settings_reset") == [{"group": "llm"}]


def test_the_model_test_tries_the_form_without_saving(site):
    c = boss(site)
    c.app.state.llm_provider = ScriptedProvider(text_turn("ok"))
    r = c.post("/api/admin/settings/llm/test", json={"values": {**LLM_VALUES, "model": "m9"}, "secrets": {"api_key": NEW_KEY}})
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["model"] == "m9" and isinstance(r.json()["ms"], int)
    assert rows(site, "SELECT count(*) FROM app_setting") == [(0,)]
    assert audits(site, "settings_test") == [{"group": "llm", "ok": True}]
    assert c.post("/api/admin/settings/llm/test", json={}).status_code == 409, "现在生效的这一组没配模型"


def test_a_failed_model_test_is_502_with_a_kind_and_never_the_key(site):
    class Refuses:
        def stream(self, **kw):
            raise ProviderError(f"模型请求失败：no such model, key was {ENV_KEY}", status=404, kind="rejected")
            yield
    c = boss(site, llm=ENV_LLM)
    c.app.state.llm_provider = Refuses()
    r = c.post("/api/admin/settings/llm/test", json={})            # 试当前生效的；用的是沿用来的 key
    assert r.status_code == 502 and (r.json()["detail"]["kind"], r.json()["detail"]["status"]) == ("rejected", 404)
    assert "no such model" in r.json()["detail"]["reason"] and "ENVKEYSENTINEL" not in r.text
    assert audits(site, "settings_test") == [{"group": "llm", "ok": False, "kind": "rejected", "status": 404}]


def test_a_group_test_goes_to_the_webhook_in_the_form_not_the_saved_one(site):
    net = Net()
    c = boss(site, lark=BOT, public_url="https://canon.example")
    c.app.state.lark_transport = net
    assert c.post("/api/admin/settings/lark_group/test", json={"secrets": {"webhook": HOOK2}}).json() == {"ok": True}
    assert [url for url, *_ in net.calls] == [HOOK2] and rows(site, "SELECT count(*) FROM app_setting") == [(0,)]
    assert c.post("/api/admin/settings/lark_group/test", json={}).status_code == 200 and net.calls[-1][0] == HOOK


def test_the_group_test_with_nothing_configured_is_409_and_sends_nothing(site):
    net = Net()
    c = boss(site)
    c.app.state.lark_transport = net
    assert c.post("/api/admin/settings/lark_group/test", json={}).status_code == 409 and net.calls == []


def test_a_lark_refusal_is_502_and_never_shows_the_webhook(site):
    net = Net(); net.hook = (200, b'{"code":19021,"msg":"sign match fail or timestamp is not within one hour"}')
    c = boss(site, lark=BOT)
    c.app.state.lark_transport = net
    r = c.post("/api/admin/settings/lark_group/test", json={})
    assert r.status_code == 502 and r.json()["detail"]["kind"] == "rejected" and r.json()["detail"]["status"] is None
    assert not [s for s in ALL_SECRETS if s in r.text]
    assert audits(site, "settings_test") == [{"group": "lark_group", "ok": False, "kind": "rejected", "status": None}]


def test_everything_works_with_writeback_off(site):
    c = boss(site, writeback_enabled=False, llm=ENV_LLM)
    c.app.state.llm_provider = ScriptedProvider(text_turn("ok"))
    assert c.get("/api/admin/settings").status_code == 200
    assert c.put("/api/admin/settings/misc", json={"values": {"triage_enabled": False}}).status_code == 200
    assert c.post("/api/admin/settings/llm/test", json={}).status_code == 200
    assert c.delete("/api/admin/settings/misc").status_code == 200


def test_bots_group_over_the_api(site):
    c = boss(site)
    r = c.put("/api/admin/settings/bots", json={"values": {"enabled": True, "stream": False, "max_steps": 20}})
    assert r.status_code == 200 and r.json()["source"] == "db" and r.json()["values"] == {"enabled": True, "stream": False, "max_steps": 20}
    bad = c.put("/api/admin/settings/bots", json={"values": {"enabled": True, "stream": True, "max_steps": 0}})
    assert bad.status_code == 422 and "max_steps" in bad.json()["detail"]["reason"]
    assert c.post("/api/admin/settings/bots/test").status_code == 404        # 这一组没有可测试的
    assert c.delete("/api/admin/settings/bots").json()["source"] == "none"


BOTS_ON = {"values": {"enabled": True, "stream": True, "max_steps": 16}}


def test_saving_or_resetting_the_bots_group_calls_the_apply_hook(site):
    c = boss(site)
    calls = []
    c.app.state.larkbot_apply = lambda: calls.append(1)
    assert c.put("/api/admin/settings/bots", json=BOTS_ON).status_code == 200 and calls == [1]
    assert c.put("/api/admin/settings/bots", json=BOTS_ON).status_code == 200 and calls == [1, 1], "接口上同样的值再存一次（noop）也调"
    assert c.delete("/api/admin/settings/bots").status_code == 200 and calls == [1, 1, 1]
    assert c.put("/api/admin/settings/misc", json={"values": {"triage_enabled": True}}).status_code == 200
    assert c.delete("/api/admin/settings/misc").status_code == 200 and calls == [1, 1, 1], "别的组不调"
    bad = c.put("/api/admin/settings/bots", json={"values": {"enabled": True, "stream": True, "max_steps": 0}})
    assert bad.status_code == 422 and calls == [1, 1, 1], "校验不过：什么都没存，不调"


def test_a_failing_apply_hook_does_not_fail_the_save(site, caplog):
    c = boss(site)

    def boom():
        raise RuntimeError("HOOKTEXTSENTINEL")

    c.app.state.larkbot_apply = boom
    assert c.put("/api/admin/settings/bots", json=BOTS_ON).status_code == 200
    (bots,) = [g for g in c.get("/api/admin/settings").json()["groups"] if g["key"] == "bots"]
    assert bots["source"] == "db", "设置已经存下了"
    assert c.delete("/api/admin/settings/bots").status_code == 200
    assert "RuntimeError" in caplog.text and "HOOKTEXTSENTINEL" not in caplog.text, "日志只有异常的类型名"


def test_the_hook_sees_the_saved_values(site):
    c = boss(site)
    seen = []

    def hook():                                        # apply 用的是另一条连接：调它的时候这一行得已经提交
        conn = connect(site.db)
        try:
            seen.append(appconfig.effective(conn, c.app.state.settings).lark_bots_enabled)
        finally:
            conn.close()

    c.app.state.larkbot_apply = hook
    assert c.put("/api/admin/settings/bots", json=BOTS_ON).status_code == 200 and seen == [True]
    assert c.delete("/api/admin/settings/bots").status_code == 200 and seen == [True, False]
    plain = boss(site)                                 # 没挂钩子（测试、别的入口）：照存，不起任何线程
    assert not hasattr(plain.app.state, "larkbot_apply")
    assert plain.put("/api/admin/settings/bots", json=BOTS_ON).status_code == 200
    assert not [t for t in threading.enumerate() if t.name == "larkbot-loop"]


def test_get_is_a_pure_read(site):
    """别的连接占着写锁，GET 照常回来（tests/test_read_path_no_write.py 的口径）。"""
    c = boss(site, llm=ENV_LLM)
    holder = connect(site.db)
    holder.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        r = c.get("/api/admin/settings")
        elapsed = time.monotonic() - started
    finally:
        holder.rollback()
        holder.close()
    assert r.status_code == 200 and elapsed < 2


def test_nothing_anywhere_shows_a_stored_secret(site):
    """第 5 条：两个带密钥的组（问答模型、通知机器人）都存上带特征串的值，然后到处搜；
    部署配置里的机器人地址与签名密钥（BOT）也不该出现在任何地方。"""
    c = boss(site, llm=ENV_LLM, lark=BOT, public_url="https://canon.example")
    puts = [
        c.put("/api/admin/settings/llm", json={"values": LLM_VALUES, "secrets": {"api_key": NEW_KEY}}),
        c.put("/api/admin/settings/lark_group", json={"secrets": {"webhook": HOOK2, "webhook_secret": "hook-secret-ABC"}}),
    ]
    assert [r.status_code for r in puts] == [200] * 2
    assert c.get("/api/admin/settings").json()["groups"][0]["source"] == "db"
    pages = [c.get(p).text for p in ("/api/admin/settings", "/api/session", "/api/agent/status", "/api/admin/writeback", "/api/admin/audit")]
    stored = rows(site, "SELECT group_concat(data || coalesce(secrets, '')) FROM app_setting")[0][0]
    logged = " ".join(d or "" for (d,) in rows(site, "SELECT detail FROM audit"))
    for text in (*pages, stored, logged):
        assert not [s for s in ALL_SECRETS if s in text]
    assert c.get("/api/admin/writeback").json()["notify"]["channels"] == {"group": True}


# ── 第六组「Lark 登录」 ─────────────────────────────────────────────
LOGIN_VALUES = {"enabled": True, "platform": "lark", "app_id": "cli_a1b2", "tenant_key": "", "self_provision": False,
                "provision_roles": [], "read_email": False}
LOGIN_SECRET = "APPSECRETSENTINEL-0001"
TOKEN_OK = (200, b'{"code":0,"msg":"ok","tenant_access_token":"t-TOKENSENTINEL","expire":7200}')
TOKEN_URL = "https://open.larksuite.com/open-apis/auth/v3/tenant_access_token/internal"


def test_lark_login_extras_in_get(site):
    from canon.identity.users import create_user
    c = boss(site, public_url="https://canon.example")
    j = c.get("/api/admin/settings").json()
    assert j["lark_login"] == {"callback_url": "https://canon.example/api/auth/lark/callback", "effective": False,
                               "missing": [], "passwordless": 0}
    assert j["roles"] == ["dev", "qa", "product", "ops"], "可选角色：不含 admin，按角色表的顺序"

    conn = connect(site.db)
    create_user(conn, "larkonly", None, roles=["dev"], created_by="test")
    conn.close()
    assert c.get("/api/admin/settings").json()["lark_login"]["passwordless"] == 1

    # 开关开着、缺 App ID 与 Secret：逐条说缺什么
    r = c.put("/api/admin/settings/lark_login", json={"values": {**LOGIN_VALUES, "app_id": ""}})
    assert r.status_code == 200
    j = c.get("/api/admin/settings").json()
    assert j["lark_login"]["effective"] is False and j["lark_login"]["missing"] == ["App ID", "App Secret"]
    r = c.put("/api/admin/settings/lark_login", json={"values": LOGIN_VALUES, "secrets": {"app_secret": LOGIN_SECRET}})
    assert r.status_code == 200 and r.json()["secrets"] == {"app_secret": True}
    r = c.get("/api/admin/settings")
    assert r.json()["lark_login"]["effective"] is True and r.json()["lark_login"]["missing"] == []
    assert next(g for g in r.json()["groups"] if g["key"] == "lark_login")["values"]["app_id"] == "cli_a1b2"
    assert LOGIN_SECRET not in r.text and "APPSECRET" not in r.text


def test_lark_login_without_a_public_url_says_so(site):
    c = boss(site)
    c.put("/api/admin/settings/lark_login", json={"values": LOGIN_VALUES, "secrets": {"app_secret": LOGIN_SECRET}})
    j = c.get("/api/admin/settings").json()["lark_login"]
    assert j["callback_url"] is None and j["effective"] is False and j["missing"] == ["对外地址（CANON_PUBLIC_URL）"]


def test_lark_login_group_save_errors(site):
    c = boss(site)
    r = c.put("/api/admin/settings/lark_login", json={"values": {**LOGIN_VALUES, "provision_roles": ["admin"]}})
    assert r.status_code == 422 and r.json()["detail"]["reason"]
    r = c.put("/api/admin/settings/lark_login", json={"values": LOGIN_VALUES, "secrets": {"app_secret": LOGIN_SECRET}})
    assert r.status_code == 200
    r = c.put("/api/admin/settings/lark_login", json={"values": {**LOGIN_VALUES, "app_id": "cli_other"}})
    assert r.status_code == 409 and r.json()["detail"]["reason"] == "改了平台或 App ID，要重新填写 App Secret"
    assert audits(site, "settings_update")[0]["group"] == "lark_login"


def test_lark_login_check_app(site):
    net = Net(); net.hook = TOKEN_OK
    c = boss(site, transport=net)
    form = {"values": LOGIN_VALUES, "secrets": {"app_secret": LOGIN_SECRET}}
    r = c.post("/api/admin/settings/lark_login/test", json=form)
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert [url for url, *_ in net.calls] == [TOKEN_URL]
    assert json.loads(net.calls[0][2]) == {"app_id": "cli_a1b2", "app_secret": LOGIN_SECRET}
    assert "TOKENSENTINEL" not in r.text and "APPSECRET" not in r.text
    assert audits(site, "settings_test") == [{"group": "lark_login", "ok": True}]
    assert rows(site, "SELECT count(*) FROM app_setting") == [(0,)], "只试不存"

    # 飞书：开放接口换成 open.feishu.cn
    r = c.post("/api/admin/settings/lark_login/test", json={**form, "values": {**LOGIN_VALUES, "platform": "feishu"}})
    assert r.status_code == 200 and net.calls[-1][0] == TOKEN_URL.replace("larksuite.com", "feishu.cn")

    # 什么都没给：试当前生效的（先存起来）
    assert c.put("/api/admin/settings/lark_login", json=form).status_code == 200
    n = len(net.calls)
    assert c.post("/api/admin/settings/lark_login/test", json={}).status_code == 200
    assert len(net.calls) == n + 1 and json.loads(net.calls[-1][2])["app_secret"] == LOGIN_SECRET


def test_lark_login_check_app_refused_is_502_and_never_shows_the_secret(site):
    net = Net(); net.hook = (200, f'{{"code":10003,"msg":"invalid app_secret {LOGIN_SECRET}"}}'.encode())
    c = boss(site, transport=net)
    r = c.post("/api/admin/settings/lark_login/test", json={"values": LOGIN_VALUES, "secrets": {"app_secret": LOGIN_SECRET}})
    assert r.status_code == 502 and r.json()["detail"]["kind"] == "rejected" and r.json()["detail"]["status"] is None
    assert "invalid app_secret" in r.json()["detail"]["reason"] and "APPSECRET" not in r.text
    assert audits(site, "settings_test") == [{"group": "lark_login", "ok": False, "kind": "rejected", "status": None}]
    net.error = OSError("boom")
    r = c.post("/api/admin/settings/lark_login/test", json={"values": LOGIN_VALUES, "secrets": {"app_secret": LOGIN_SECRET}})
    assert r.status_code == 502 and r.json()["detail"]["kind"] == "unreachable" and "APPSECRET" not in r.text


@pytest.mark.parametrize("values,secrets", [
    ({**LOGIN_VALUES, "app_id": ""}, {"app_secret": LOGIN_SECRET}),
    (LOGIN_VALUES, {}),
    (LOGIN_VALUES, {"app_secret": ""}),
])
def test_lark_login_check_app_needs_both_the_id_and_the_secret(site, values, secrets):
    net = Net(); net.hook = TOKEN_OK
    c = boss(site, transport=net)
    r = c.post("/api/admin/settings/lark_login/test", json={"values": values, "secrets": secrets})
    assert r.status_code == 409 and r.json()["detail"]["reason"] == "App ID 与 App Secret 都要有才能检查"
    assert net.calls == [] and audits(site, "settings_test") == []
    assert c.post("/api/admin/settings/lark_login/test", json={}).status_code == 409 and net.calls == []


def test_lark_login_check_app_is_admin_only(site):
    net = Net(); net.hook = TOKEN_OK
    anon = site(secret_key=RAW_KEY)
    anon.app.state.lark_transport = net
    lisi = {"Authorization": f"Bearer {site.lisi}"}
    assert anon.post("/api/admin/settings/lark_login/test", headers=lisi, json={}).status_code == 404
    assert anon.get("/api/admin/settings", headers=lisi).status_code == 404
    assert net.calls == []
