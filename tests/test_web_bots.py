"""机器人管理接口（任务 5）：增改删、先验凭据、只认网页会话；读请求不写库；密钥与密文不出服务端。"""

import contextlib
import dataclasses
import json
import time

import pytest
from larkbot_helpers import RAW_KEY, SECRET, FakeLarkHttp, ensure_role

from canon.core import secretbox
from canon.core.db import connect
from canon.larkbot import store

NEW = {"name": "客服助手", "platform": "lark", "app_id": "cli_test0001", "app_secret": SECRET, "roles": ["support"]}
SESSION_ONLY = "改机器人要网页登录"


def reconfigure(client, **changes):
    """换这个 client 背后那个应用的配置。处理函数每次请求都现读 request.app.state.settings，换了立即生效；
    给 live_app 的 make 函数挂属性（live_app.settings = …）不生效——make() 用的是闭包里的 settings。"""
    client.app.state.settings = dataclasses.replace(client.app.state.settings, **changes)


class FakeRuntime:
    """顶替 app.state.larkbot：只记被叫了什么，状态由测试塞。"""

    def __init__(self):
        self.reconciles = 0
        self.reconnects = []
        self.states = {}
        self.boom = None

    def reconcile(self):
        self.reconciles += 1
        if self.boom is not None:
            raise self.boom

    def reconnect(self, bot_id):
        self.reconnects.append(bot_id)

    def status(self, bot_id):
        return self.states.get(bot_id, {"state": "connected", "reason": "", "since": "2026-12-10T09:00:00+08:00"})


@pytest.fixture
def site(live_app, make_account, login):
    """带主密钥与总开关的站：admin 已登录的 client、假 Lark、直连库的函数。"""
    c = connect(live_app.db); ensure_role(c, "support", ["program"]); ensure_role(c, "dev", ["services"]); c.close()   # mini_kb 没有 support/ 目录
    make_account("henry", ["admin"]); make_account("bob", ["support"])
    admin = login("henry"); reconfigure(admin, secret_key=RAW_KEY, lark_bots_enabled=True)
    http = FakeLarkHttp(); admin.app.state.lark_request = http
    def q(sql, *a):
        with contextlib.closing(connect(live_app.db)) as c:      # 用完就关：Windows 上开着的连接会让 tmp_path 删不掉
            return c.execute(sql, a).fetchall()
    return admin, http, q


def bot_audits(q):
    return [x["action"] for x in q("SELECT action FROM audit WHERE action LIKE 'bot\\_%' ESCAPE '\\' ORDER BY id")]


def test_create_verifies_with_lark_then_lists_without_any_secret(site):
    admin, http, q = site
    r = admin.post("/api/admin/bots", json=NEW)
    assert r.status_code == 201 and http.token_requests == 1
    body = admin.get("/api/admin/bots").json()
    (bot,) = body["bots"]
    assert bot["has_secret"] is True and bot["roles"] == ["support"] and bot["dead_roles"] == [] and bot["status"]["state"] == "off"
    assert bot["visible_docs"] > 0 and body["state"]["secret_store"] is True
    raw = q("SELECT secret_enc FROM bot")[0][0]
    for text in (r.text, json.dumps(body, ensure_ascii=False), json.dumps([dict(x) for x in q("SELECT * FROM audit")], ensure_ascii=False)):
        assert "SENTINEL" not in text and raw not in text
    assert [x["action"] for x in q("SELECT action FROM audit WHERE action LIKE 'bot_%'")] == ["bot_create"]


def test_create_returns_the_item_shape_and_writes_the_audit_detail(site):
    admin, _, q = site
    r = admin.post("/api/admin/bots", json={**NEW, "group_enabled": True, "link_sources": False})
    item = r.json()
    assert set(item) == {"id", "name", "platform", "app_id", "has_secret", "roles", "dead_roles", "enabled", "group_enabled",
                         "link_sources", "status", "visible_docs", "pending_chats", "keep_context", "idle_minutes", "help_text", "extra_prompt"}
    assert item["group_enabled"] is True and item["link_sources"] is False and item["enabled"] is True
    assert item["status"] == {"state": "off", "reason": "", "since": None} and item["pending_chats"] == 0
    (row,) = q("SELECT actor, detail FROM audit WHERE action = 'bot_create'")
    assert row["actor"] == "henry"
    assert json.loads(row["detail"]) == {"id": item["id"], "name": "客服助手", "platform": "lark", "app_id": "cli_test0001", "roles": ["support"]}


@pytest.mark.parametrize("code,status,word", [(10014, 422, "不认这组凭据"), (None, 502, "连不上 Lark")])
def test_bad_credentials_are_refused_before_anything_is_stored(site, code, status, word):
    admin, http, q = site
    if code is None: http.explode = TimeoutError("t")
    else: http.fail("tenant_access_token", code, "app secret invalid")
    r = admin.post("/api/admin/bots", json=NEW)
    assert r.status_code == status and word in r.json()["detail"]["reason"] and q("SELECT count(*) FROM bot")[0][0] == 0
    assert bot_audits(q) == []


def test_lark_error_text_never_carries_the_secret_back(site):
    admin, http, _ = site
    http.fail("tenant_access_token", 10014, f"bad secret {SECRET} given")
    r = admin.post("/api/admin/bots", json=NEW)
    assert r.status_code == 422 and SECRET not in r.text and "SENTINEL" not in r.text


def test_invalid_fields_never_reach_lark(site):
    admin, http, _ = site
    for patch in ({"name": "a b"}, {"roles": ["admin"]}, {"roles": []}, {"platform": "x"}, {"app_secret": "含 空白"}):
        assert admin.post("/api/admin/bots", json={**NEW, **patch}).status_code == 422
    assert http.token_requests == 0


def test_update_delete_and_their_audit(site):
    admin, http, q = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    assert admin.put(f"/api/admin/bots/{bid}", json={"name": "改名"}).status_code == 422
    assert admin.put(f"/api/admin/bots/{bid}", json={"roles": ["dev"], "enabled": False, "app_secret": "NEWSECRETSENTINEL2"}).status_code == 200
    assert admin.put(f"/api/admin/bots/{bid}", json={"enabled": False}).status_code == 200
    assert [x["action"] for x in q("SELECT action FROM audit WHERE action LIKE 'bot_%' ORDER BY id")] == ["bot_create", "bot_status", "bot_secret", "bot_update"]
    assert "SENTINEL" not in json.dumps([dict(x) for x in q("SELECT detail FROM audit")], ensure_ascii=False)
    assert admin.get("/api/admin/bots").json()["bots"][0]["status"]["state"] == "disabled"
    assert admin.delete(f"/api/admin/bots/{bid}").status_code == 204 and admin.delete(f"/api/admin/bots/{bid}").status_code == 404


def test_update_audit_details(site):
    admin, _, q = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    r = admin.put(f"/api/admin/bots/{bid}", json={"roles": ["dev"], "enabled": False, "group_enabled": True, "app_secret": "NEWSECRET0002"})
    item = r.json()
    assert item["id"] == bid and item["roles"] == ["dev"] and item["enabled"] is False and item["group_enabled"] is True
    detail = {x["action"]: json.loads(x["detail"]) for x in q("SELECT action, detail FROM audit WHERE action LIKE 'bot_%'")}
    assert detail["bot_status"] == {"id": bid, "name": "客服助手", "enabled": False}
    assert detail["bot_secret"] == {"id": bid, "name": "客服助手"}
    assert detail["bot_update"] == {"id": bid, "name": "客服助手", "changed": ["roles", "group_enabled"], "roles": ["dev"]}
    # 只改开关：没有 roles 键
    admin.put(f"/api/admin/bots/{bid}", json={"link_sources": False})
    last = json.loads(q("SELECT detail FROM audit WHERE action = 'bot_update' ORDER BY id DESC")[0]["detail"])
    assert last == {"id": bid, "name": "客服助手", "changed": ["link_sources"]}


def test_an_update_that_changes_nothing_is_200_and_leaves_no_trace(site):
    admin, http, q = site
    rt = FakeRuntime(); admin.app.state.larkbot = rt
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    before_rows, before_audits, reconciles = q("SELECT updated_by, updated_at FROM bot"), bot_audits(q), rt.reconciles
    r = admin.put(f"/api/admin/bots/{bid}", json={"roles": ["support"], "enabled": True, "group_enabled": False, "app_secret": SECRET})
    assert r.status_code == 200 and r.json()["id"] == bid
    assert q("SELECT updated_by, updated_at FROM bot") == before_rows and bot_audits(q) == before_audits and rt.reconciles == reconciles


def test_update_checks_everything_it_can_before_asking_lark(site):
    admin, http, q = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    tokens = http.token_requests
    enc = q("SELECT secret_enc FROM bot")[0][0]
    for patch in ({"app_secret": "含 空白"}, {"roles": ["admin"], "app_secret": "NEWSECRET0003"}, {"roles": ["nope"], "app_secret": "NEWSECRET0003"}):
        assert admin.put(f"/api/admin/bots/{bid}", json=patch).status_code == 422
    assert http.token_requests == tokens
    # Lark 不认新 Secret：什么都没存
    http.fail("tenant_access_token", 10014, "app secret invalid")
    r = admin.put(f"/api/admin/bots/{bid}", json={"roles": ["dev"], "app_secret": "NEWSECRET0003"})
    assert r.status_code == 422 and "不认这组凭据" in r.json()["detail"]["reason"]
    assert q("SELECT secret_enc, roles FROM bot")[0][0] == enc and q("SELECT roles FROM bot")[0][0] == '["support"]'
    assert bot_audits(q) == ["bot_create"]
    http.heal(); http.explode = TimeoutError("t")
    assert admin.put(f"/api/admin/bots/{bid}", json={"app_secret": "NEWSECRET0003"}).status_code == 502


def test_updating_without_a_secret_does_not_call_lark(site):
    admin, http, _ = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    tokens = http.token_requests
    assert admin.put(f"/api/admin/bots/{bid}", json={"roles": ["dev"], "enabled": False}).status_code == 200
    assert http.token_requests == tokens


def test_duplicates_are_409_and_delete_takes_its_rows_along(site):
    admin, http, q = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    assert admin.post("/api/admin/bots", json={**NEW, "app_id": "cli_other"}).status_code == 409     # 名称重复
    assert admin.post("/api/admin/bots", json={**NEW, "name": "另一个"}).status_code == 409          # App ID 重复
    q("INSERT INTO bot_user (bot_id, open_id, first_at, last_at) VALUES (?, 'ou_a', 'x', 'x')", bid)
    q("INSERT INTO bot_usage_daily (day, bot_id, open_id, what, status, n) VALUES ('2026-12-09', ?, 'ou_a', '提问', '成功', 1)", bid)
    q("INSERT INTO bot_chat (bot_id, chat_id, status, first_at, last_at) VALUES (?, 'oc_g', 'pending', 'x', 'x')", bid)
    assert admin.delete(f"/api/admin/bots/{bid}").status_code == 204
    assert [q(f"SELECT count(*) FROM {t}")[0][0] for t in ("bot_user", "bot_usage_daily", "bot_chat")] == [0, 0, 0]


def test_duplicates_are_refused_before_lark_is_asked(site):
    admin, http, _ = site
    admin.post("/api/admin/bots", json=NEW)
    tokens = http.token_requests
    assert admin.post("/api/admin/bots", json={**NEW, "app_id": "cli_other"}).status_code == 409
    assert admin.post("/api/admin/bots", json={**NEW, "name": "另一个"}).status_code == 409
    assert http.token_requests == tokens


def test_delete_leaves_a_bot_delete_audit(site):
    admin, _, q = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    assert admin.delete(f"/api/admin/bots/{bid}").status_code == 204
    (row,) = q("SELECT detail FROM audit WHERE action = 'bot_delete'")
    assert json.loads(row["detail"]) == {"id": bid, "name": "客服助手", "app_id": "cli_test0001"}


def test_without_the_master_key_the_list_works_but_saving_does_not(site):
    admin, http, q = site
    reconfigure(admin, secret_key="")
    r = admin.get("/api/admin/bots")
    assert r.status_code == 200
    state = r.json()["state"]
    assert state["secret_store"] is False and state["runnable"] is False and state["enabled"] is False
    assert "主密钥 CANON_SECRET_KEY" in state["missing"]
    r = admin.post("/api/admin/bots", json=NEW)
    assert r.status_code == 409 and "CANON_SECRET_KEY" in r.json()["detail"]["reason"]
    assert http.token_requests == 0 and q("SELECT count(*) FROM bot")[0][0] == 0


def test_a_wrong_master_key_shows_as_an_error_status_not_a_500(site):
    admin, _, _ = site
    admin.post("/api/admin/bots", json=NEW)
    reconfigure(admin, secret_key=secretbox.generate_key())
    r = admin.get("/api/admin/bots")
    assert r.status_code == 200
    (bot,) = r.json()["bots"]
    assert bot["status"]["state"] == "error" and "密钥解不开" in bot["status"]["reason"]
    # 运行时挂着也一样：解不开就是 error，不去问运行时
    admin.app.state.larkbot = FakeRuntime()
    assert admin.get("/api/admin/bots").json()["bots"][0]["status"]["state"] == "error"


def test_tokens_cannot_change_bots_and_non_admins_see_nothing(site, login):
    admin, http, _ = site
    token = admin.post("/api/admin/users/henry/tokens", json={"name": "t", "can_write": True}).json()["secret"]   # 字段名照现有签发接口
    anon = admin.__class__(admin.app)
    r = anon.post("/api/admin/bots", json=NEW, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403 and SESSION_ONLY in r.json()["detail"]["reason"]
    assert anon.get("/api/admin/bots", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    bob = login("bob")
    assert bob.get("/api/admin/bots").status_code == 404 and bob.post("/api/admin/bots", json=NEW).status_code == 404


@pytest.mark.parametrize("method,path,body", [
    ("post", "/api/admin/bots", NEW),
    ("put", "/api/admin/bots/{id}", {"enabled": False}),
    ("delete", "/api/admin/bots/{id}", None),
    ("post", "/api/admin/bots/{id}/reconnect", None),
    ("put", "/api/admin/bots/9999", {"enabled": False}),   # 不存在的机器人：门比 404 先到
])
def test_every_changing_endpoint_is_session_only_and_checked_before_the_bot_is_looked_up(site, method, path, body):
    admin, http, q = site
    bid = admin.post("/api/admin/bots", json={**NEW, "name": "另一个", "app_id": "cli_other"}).json()["id"]
    rw = admin.post("/api/admin/users/henry/tokens", json={"name": "rw", "can_write": True}).json()["secret"]
    ro = admin.post("/api/admin/users/henry/tokens", json={"name": "ro"}).json()["secret"]
    anon = admin.__class__(admin.app)
    url = path.format(id=bid)
    kwargs = {} if body is None else {"json": body}
    before = (q("SELECT * FROM bot"), q("SELECT count(*) FROM audit")[0][0], http.token_requests)
    r = getattr(anon, method)(url, headers={"Authorization": f"Bearer {rw}"}, **kwargs)
    assert r.status_code == 403 and SESSION_ONLY in r.json()["detail"]["reason"]
    r = getattr(anon, method)(url, headers={"Authorization": f"Bearer {ro}"}, **kwargs)
    assert r.status_code == 403 and "只读" in r.json()["detail"]
    assert getattr(admin.__class__(admin.app), method)(url, **kwargs).status_code == 401
    assert (q("SELECT * FROM bot"), q("SELECT count(*) FROM audit")[0][0], http.token_requests) == before


def test_request_bodies_are_strict_and_their_errors_never_echo_the_input(site):
    admin, http, q = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    tokens = http.token_requests
    for extra in ({"name": "改名"}, {"platform": "feishu"}, {"app_id": "cli_other"}):
        r = admin.put(f"/api/admin/bots/{bid}", json=extra)
        assert r.status_code == 422 and isinstance(r.json()["detail"]["reason"], str)
    r = admin.put(f"/api/admin/bots/{bid}", json={"enabled": "yes"})                       # 不做类型转换
    assert r.status_code == 422
    r = admin.post("/api/admin/bots", json={**NEW, "name": "x", "app_id": "y", "oops": SECRET})
    assert r.status_code == 422 and SECRET not in r.text
    r = admin.post("/api/admin/bots", json={**NEW, "roles": SECRET})
    assert r.status_code == 422 and SECRET not in r.text
    r = admin.post("/api/admin/bots", json={k: v for k, v in NEW.items() if k != "app_secret"})
    assert r.status_code == 422 and isinstance(r.json()["detail"]["reason"], str)
    assert admin.post("/api/admin/bots", content=b"[1, 2]", headers={"Content-Type": "application/json"}).status_code == 422
    assert admin.post("/api/admin/bots", content=b"not json", headers={"Content-Type": "application/json"}).status_code == 422
    assert http.token_requests == tokens and q("SELECT count(*) FROM bot")[0][0] == 1


def test_put_on_a_missing_bot_is_404(site):
    admin, _, _ = site
    assert admin.put("/api/admin/bots/999", json={"enabled": False}).status_code == 404
    assert admin.delete("/api/admin/bots/999").status_code == 404


def test_users_endpoint_takes_only_three_ranges(site):
    admin, _, _ = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    assert admin.get(f"/api/admin/bots/{bid}/users").json() == {"days": 30, "users": []}
    assert admin.get(f"/api/admin/bots/{bid}/users?days=45").status_code == 422 and admin.get("/api/admin/bots/999/users").status_code == 404


def test_users_endpoint_lists_people_with_counts_for_the_range(site, live_app):
    admin, _, _ = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    import datetime

    from canon.core.audit import CST
    now = datetime.datetime.now(CST)
    old = now - datetime.timedelta(days=20)
    with contextlib.closing(connect(live_app.db)) as c:
        store.touch_user(c, bid, "ou_a", now=now)
        store.set_user_name(c, bid, "ou_a", "张三", now=now)
        store.bump_usage(c, bid, "ou_a", store.ASK, "成功", now=now)
        store.bump_usage(c, bid, "ou_a", store.ASK, "成功", now=old)
        store.bump_usage(c, bid, "ou_a", store.REPORT, "成功", now=now)
    for days, asks in ((7, 1), (30, 2), (90, 2)):
        body = admin.get(f"/api/admin/bots/{bid}/users", params={"days": days}).json()
        assert body["days"] == days
        (u,) = body["users"]
        assert set(u) == {"open_id", "name", "asks", "reports", "first_at", "last_at"}
        assert (u["open_id"], u["name"], u["asks"], u["reports"]) == ("ou_a", "张三", asks, 1)
    for bad in ("0", "1", "8", "abc", ""):
        r = admin.get(f"/api/admin/bots/{bid}/users", params={"days": bad})
        assert r.status_code == 422 and isinstance(r.json()["detail"]["reason"], str)


def test_the_list_reports_dead_roles_pending_chats_and_visible_docs(site, live_app):
    admin, _, q = site
    with contextlib.closing(connect(live_app.db)) as c:
        ensure_role(c, "dev", ["llm"])                        # mini_kb 里没有 services/，换成有文档的目录，两个角色才各有数
    bid = admin.post("/api/admin/bots", json={**NEW, "roles": ["dev", "support"]}).json()["id"]
    both = admin.get("/api/admin/bots").json()["bots"][0]["visible_docs"]
    q("DELETE FROM role WHERE name = 'dev'")                  # role_scope 里 dev 的行还在，但它已不算数
    q("INSERT INTO bot_chat (bot_id, chat_id, status, first_at, last_at) VALUES (?, 'oc_1', 'pending', 'x', 'x')", bid)
    q("INSERT INTO bot_chat (bot_id, chat_id, status, first_at, last_at) VALUES (?, 'oc_2', 'pending', 'x', 'x')", bid)
    q("INSERT INTO bot_chat (bot_id, chat_id, status, first_at, last_at) VALUES (?, 'oc_3', 'allowed', 'x', 'x')", bid)
    (bot,) = admin.get("/api/admin/bots").json()["bots"]
    assert bot["roles"] == ["dev", "support"] and bot["dead_roles"] == ["dev"] and bot["pending_chats"] == 2
    assert 0 < bot["visible_docs"] < both
    q("DELETE FROM role WHERE name = 'support'")
    (bot,) = admin.get("/api/admin/bots").json()["bots"]
    assert bot["dead_roles"] == ["dev", "support"] and bot["visible_docs"] == 0


def test_the_list_state_block_follows_the_deployment(site):
    admin, _, _ = site
    state = admin.get("/api/admin/bots").json()["state"]
    assert set(state) == {"enabled", "runnable", "switch_on", "missing", "secret_store", "writeback"}
    assert state["runnable"] is True and state["secret_store"] is True and state["writeback"] is True
    assert state["enabled"] is False and state["missing"] == ["问答模型"]          # 测试站没配模型
    reconfigure(admin, lark_bots_enabled=False, writeback_enabled=False)
    state = admin.get("/api/admin/bots").json()["state"]
    assert state["runnable"] is False and state["writeback"] is False and "「机器人问答」开关（系统设置里打开）" in state["missing"]


def test_switch_on_follows_the_saved_setting_over_the_env(site):
    admin, _, _ = site
    reconfigure(admin, lark_bots_enabled=False)                                    # 环境变量关着
    state = admin.get("/api/admin/bots").json()["state"]
    assert state["switch_on"] is False and state["runnable"] is False
    assert state["missing"] == ["「机器人问答」开关（系统设置里打开）", "问答模型"]
    body = {"values": {"enabled": True, "stream": True, "max_steps": 16}}
    assert admin.put("/api/admin/settings/bots", json=body).status_code == 200    # 后台打开：后台说了算
    state = admin.get("/api/admin/bots").json()["state"]
    assert state["switch_on"] is True and state["runnable"] is True and state["missing"] == ["问答模型"]


def test_status_comes_from_the_runtime_when_there_is_one(site):
    admin, _, _ = site
    admin.post("/api/admin/bots", json=NEW)
    rt = FakeRuntime(); admin.app.state.larkbot = rt
    (bot,) = admin.get("/api/admin/bots").json()["bots"]
    assert bot["status"] == {"state": "connected", "reason": "", "since": "2026-12-10T09:00:00+08:00"}
    rt.states[bot["id"]] = {"state": "error", "reason": "Lark 不认这组凭据", "since": None}
    assert admin.get("/api/admin/bots").json()["bots"][0]["status"]["state"] == "error"
    admin.put(f"/api/admin/bots/{bot['id']}", json={"enabled": False})
    assert admin.get("/api/admin/bots").json()["bots"][0]["status"]["state"] == "disabled"   # 停用优先，不问运行时


def test_changes_make_the_runtime_reconcile(site):
    admin, _, _ = site
    rt = FakeRuntime(); admin.app.state.larkbot = rt
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    assert rt.reconciles == 1
    admin.put(f"/api/admin/bots/{bid}", json={"enabled": False})
    assert rt.reconciles == 2
    admin.put(f"/api/admin/bots/{bid}", json={"enabled": False})         # 没变：不对账
    assert rt.reconciles == 2
    admin.delete(f"/api/admin/bots/{bid}")
    assert rt.reconciles == 3
    admin.post("/api/admin/bots", json={**NEW, "app_secret": "bad secret"})   # 被拒：不对账
    assert rt.reconciles == 3


def test_a_failing_reconcile_does_not_turn_a_saved_change_into_a_500(site, caplog):
    admin, _, q = site
    rt = FakeRuntime(); rt.boom = RuntimeError(f"oops {SECRET}"); admin.app.state.larkbot = rt
    with caplog.at_level("WARNING"):
        r = admin.post("/api/admin/bots", json=NEW)
    assert r.status_code == 201 and q("SELECT count(*) FROM bot")[0][0] == 1 and bot_audits(q) == ["bot_create"]
    assert SECRET not in caplog.text and "RuntimeError" in caplog.text


def test_reconnect(site):
    admin, _, _ = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    r = admin.post(f"/api/admin/bots/{bid}/reconnect")                    # 运行时不在：没有连接可以重连
    assert r.status_code == 409 and r.json()["detail"] == {"reason": "Lark 机器人没生效，没有连接可以重连"}
    rt = FakeRuntime(); admin.app.state.larkbot = rt
    assert admin.post(f"/api/admin/bots/{bid}/reconnect").json() == {"ok": True} and rt.reconnects == [bid]
    assert admin.post("/api/admin/bots/999/reconnect").status_code == 404 and rt.reconnects == [bid]


def test_reconnect_writes_nothing(site):
    admin, _, q = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    admin.app.state.larkbot = FakeRuntime()
    before = (q("SELECT * FROM bot"), q("SELECT count(*) FROM audit")[0][0])
    admin.post(f"/api/admin/bots/{bid}/reconnect")
    assert (q("SELECT * FROM bot"), q("SELECT count(*) FROM audit")[0][0]) == before


def test_read_requests_do_not_need_the_write_lock(site, live_app):
    """列表与使用者名单是纯读：别的连接占着写锁，照样立刻回来（见 test_read_path_no_write）。"""
    admin, _, _ = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    lock = connect(live_app.db)
    lock.execute("BEGIN IMMEDIATE")
    try:
        for path in ("/api/admin/bots", f"/api/admin/bots/{bid}/users"):
            start = time.perf_counter()
            r = admin.get(path)
            assert r.status_code == 200, r.text[:200]
            assert time.perf_counter() - start < 2, f"{path} 在等写锁"
    finally:
        lock.rollback(); lock.close()


def test_chats_listing_allow_remove_and_audit(site, live_app):
    admin, http, q = site
    rt = FakeRuntime(); admin.app.state.larkbot = rt
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    other = admin.post("/api/admin/bots", json={**NEW, "name": "另一个", "app_id": "cli_other"}).json()["id"]
    with contextlib.closing(connect(live_app.db)) as c:
        store.note_pending_chat(c, bid, "oc_g", asked_by="张三", name="运营日常群")
        store.note_pending_chat(c, other, "oc_g", asked_by="李四")
    (chat,) = admin.get(f"/api/admin/bots/{bid}/chats").json()["chats"]
    assert set(chat) == {"chat_id", "name", "status", "asked_by", "first_at", "last_at"}
    assert (chat["chat_id"], chat["name"], chat["status"], chat["asked_by"]) == ("oc_g", "运营日常群", "pending", "张三")
    assert [b["pending_chats"] for b in admin.get("/api/admin/bots").json()["bots"]] == [1, 1]
    assert admin.get("/api/admin/bots/999/chats").status_code == 404

    reconciles = rt.reconciles
    r = admin.put(f"/api/admin/bots/{bid}/chats/oc_g")
    assert r.status_code == 200 and (r.json()["chat_id"], r.json()["status"]) == ("oc_g", "allowed") and set(r.json()) == set(chat)
    assert tuple(q("SELECT status, decided_by FROM bot_chat WHERE bot_id = ?", bid)[0]) == ("allowed", "henry")
    assert q("SELECT status FROM bot_chat WHERE bot_id = ?", other)[0][0] == "pending", "别的机器人同名的群不受影响"
    assert [b["pending_chats"] for b in admin.get("/api/admin/bots").json()["bots"]] == [0, 1] and rt.reconciles == reconciles + 1
    assert admin.get(f"/api/admin/bots/{bid}/chats").json()["chats"][0]["status"] == "allowed"
    again = q("SELECT decided_by, decided_at FROM bot_chat WHERE bot_id = ?", bid)
    assert admin.put(f"/api/admin/bots/{bid}/chats/oc_g").json()["status"] == "allowed"          # 已经开通的再开通：200、不重复记审计、不对账
    assert q("SELECT decided_by, decided_at FROM bot_chat WHERE bot_id = ?", bid) == again and rt.reconciles == reconciles + 1
    r = admin.put(f"/api/admin/bots/{bid}/chats/oc_nope")
    assert r.status_code == 404 and isinstance(r.json()["detail"]["reason"], str) and rt.reconciles == reconciles + 1
    assert admin.put("/api/admin/bots/999/chats/oc_g").status_code == 404

    assert admin.delete(f"/api/admin/bots/{bid}/chats/oc_g").status_code == 204 and rt.reconciles == reconciles + 2
    assert q("SELECT count(*) FROM bot_chat WHERE bot_id = ?", bid)[0][0] == 0 and q("SELECT count(*) FROM bot_chat WHERE bot_id = ?", other)[0][0] == 1
    assert admin.delete(f"/api/admin/bots/{bid}/chats/oc_g").status_code == 404 and admin.delete("/api/admin/bots/999/chats/oc_g").status_code == 404
    assert admin.get(f"/api/admin/bots/{bid}/chats").json() == {"chats": []}

    assert [a for a in bot_audits(q) if a.startswith("bot_chat")] == ["bot_chat_allow", "bot_chat_remove"]
    detail = {x["action"]: json.loads(x["detail"]) for x in q("SELECT action, detail FROM audit WHERE action LIKE 'bot\\_chat%' ESCAPE '\\'")}
    assert detail == {"bot_chat_allow": {"id": bid, "name": "客服助手", "chat_id": "oc_g"}, "bot_chat_remove": {"id": bid, "name": "客服助手", "chat_id": "oc_g"}}


def test_the_chat_endpoints_are_session_only_and_admin_only(site, live_app, login):
    admin, http, q = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    with contextlib.closing(connect(live_app.db)) as c:
        store.note_pending_chat(c, bid, "oc_g", asked_by="张三")
    rw = admin.post("/api/admin/users/henry/tokens", json={"name": "rw", "can_write": True}).json()["secret"]
    ro = admin.post("/api/admin/users/henry/tokens", json={"name": "ro"}).json()["secret"]
    anon = admin.__class__(admin.app)
    url = f"/api/admin/bots/{bid}/chats/oc_g"
    before = (q("SELECT * FROM bot_chat"), q("SELECT count(*) FROM audit")[0][0])
    for method in ("put", "delete"):
        r = getattr(anon, method)(url, headers={"Authorization": f"Bearer {rw}"})
        assert r.status_code == 403 and SESSION_ONLY in r.json()["detail"]["reason"], method          # 可写 token 也不行：SESSION_ONLY
        r = getattr(anon, method)(url, headers={"Authorization": f"Bearer {ro}"})
        assert r.status_code == 403 and "只读" in r.json()["detail"], method
        assert getattr(admin.__class__(admin.app), method)(url).status_code == 401, method
    assert (q("SELECT * FROM bot_chat"), q("SELECT count(*) FROM audit")[0][0]) == before
    assert anon.get(f"/api/admin/bots/{bid}/chats", headers={"Authorization": f"Bearer {rw}"}).status_code == 200, "读不要求会话"
    bob = login("bob")
    assert bob.get(f"/api/admin/bots/{bid}/chats").status_code == 404
    assert bob.put(url).status_code == 404 and bob.delete(url).status_code == 404
    assert q("SELECT status FROM bot_chat")[0][0] == "pending"


def test_reads_leave_the_database_as_they_found_it(site):
    admin, _, q = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    tables = ("bot", "bot_user", "bot_chat", "bot_usage_daily", "audit", "app_setting")
    before = [q(f"SELECT * FROM {t}") for t in tables]
    admin.get("/api/admin/bots"); admin.get(f"/api/admin/bots/{bid}/users?days=7")
    assert [q(f"SELECT * FROM {t}") for t in tables] == before


# ── 终审 F4：缺主密钥时说缺主密钥，别让管理员去换主密钥 ──────────────

def test_a_missing_master_key_is_named_as_such_not_as_an_unreadable_secret(site):
    admin, _, _ = site
    admin.post("/api/admin/bots", json=NEW)
    reconfigure(admin, secret_key="")
    (bot,) = admin.get("/api/admin/bots").json()["bots"]
    assert bot["status"]["state"] == "error" and bot["status"]["since"] is None
    assert "缺主密钥 CANON_SECRET_KEY" in bot["status"]["reason"] and "重新填写" not in bot["status"]["reason"], "原因在主密钥，不在 Secret：别让人去重填、更别去生成新主密钥"
    admin.app.state.larkbot = FakeRuntime()                                  # 运行时挂着也一样
    assert "缺主密钥 CANON_SECRET_KEY" in admin.get("/api/admin/bots").json()["bots"][0]["status"]["reason"]


def test_a_malformed_master_key_counts_as_missing_too(site):
    admin, _, _ = site
    admin.post("/api/admin/bots", json=NEW)
    reconfigure(admin, secret_key="不是一把密钥")
    (bot,) = admin.get("/api/admin/bots").json()["bots"]
    assert "缺主密钥 CANON_SECRET_KEY" in bot["status"]["reason"]


# ── 终审 F5：请求体模型的 repr 不带 Secret ──────────────

def test_the_request_models_never_print_the_secret():
    from canon.web.api.bots import BotCreate, BotUpdate
    created, updated = BotCreate(**NEW), BotUpdate(app_secret=SECRET, enabled=True)
    for model in (created, updated):
        for text in (repr(model), str(model), f"{model!r}", repr([model]), repr({"body": model})):
            assert SECRET not in text, text
    assert "客服助手" in repr(created) and "enabled=True" in repr(updated), "别的字段照常印"
    assert (created.app_secret, updated.app_secret) == (SECRET, SECRET), "值本身照常能取（只是不进 repr）"
    assert BotUpdate().app_secret is None


# ── 验收修复 A1：存的时候就拒掉选错的平台 ──────────────

WS = "/callback/ws/endpoint"


def ws_calls(http):
    return [c for c in http.calls if c[1] == WS]


@pytest.mark.parametrize("platform,code,msg,sentence", [
    ("lark", 1000040351, "x", "平台选错了：这个应用不在 Lark 国际版"),
    ("feishu", 1000040351, "x", "平台选错了：这个应用不在飞书"),
    ("lark", 99999, f"Incorrect domain name {SECRET}", "平台选错了：这个应用不在 Lark 国际版"),     # 另一种认法：文本里有 Incorrect domain
])
def test_a_wrong_platform_is_refused_at_create_with_a_readable_reason_and_nothing_is_written(site, platform, code, msg, sentence):
    """Lark 国际版的取 token 接口会接受飞书应用的凭据，所以光取 token 验不出平台选错；取一次连接地址才验得出。"""
    admin, http, q = site
    http.fail(WS, code, msg)
    r = admin.post("/api/admin/bots", json={**NEW, "platform": platform})
    assert r.status_code == 422 and r.json()["detail"] == {"reason": sentence}
    assert SECRET not in r.text and "SENTINEL" not in r.text, "Lark 回显的文本不带回去"
    assert http.token_requests == 1 and len(ws_calls(http)) == 1
    assert q("SELECT count(*) FROM bot")[0][0] == 0 and bot_audits(q) == []


def test_a_wrong_platform_is_refused_when_the_secret_is_changed_and_the_old_secret_stays(site):
    admin, http, q = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    enc = q("SELECT secret_enc FROM bot")[0][0]
    http.fail(WS, 1000040351, "Incorrect domain name")
    r = admin.put(f"/api/admin/bots/{bid}", json={"roles": ["dev"], "app_secret": "NEWSECRET0003"})
    assert r.status_code == 422 and r.json()["detail"] == {"reason": "平台选错了：这个应用不在 Lark 国际版"}
    assert q("SELECT secret_enc, roles FROM bot")[0][0] == enc and q("SELECT roles FROM bot")[0][0] == '["support"]'
    assert bot_audits(q) == ["bot_create"]


@pytest.mark.parametrize("code,msg", [
    (1000040350, "exceed conn limit"),      # 连接数超限
    (403, "forbidden"),                     # 应用被禁止使用长连接
    (99999, "something else"),              # 别的 code
])
def test_any_other_failure_of_the_connection_address_call_does_not_block_the_save(site, code, msg):
    admin, http, q = site
    http.fail(WS, code, msg)
    r = admin.post("/api/admin/bots", json=NEW)
    assert r.status_code == 201 and len(ws_calls(http)) == 1 and q("SELECT count(*) FROM bot")[0][0] == 1
    http.fail(WS, code, msg)
    assert admin.put(f"/api/admin/bots/{r.json()['id']}", json={"app_secret": "NEWSECRET0003"}).status_code == 200


def test_a_reply_without_a_connection_address_does_not_block_the_save_either(site):
    admin, http, q = site
    http.ws_url = ""                         # 回复里没有 URL：ws_endpoint 抛「没有给出连接地址」
    assert admin.post("/api/admin/bots", json=NEW).status_code == 201 and q("SELECT count(*) FROM bot")[0][0] == 1


def test_the_normal_path_asks_for_the_connection_address_once_and_never_connects(site):
    admin, http, q = site
    r = admin.post("/api/admin/bots", json=NEW)
    assert r.status_code == 201 and http.token_requests == 1
    ((method, path, body),) = ws_calls(http)
    assert (method, path) == ("POST", WS) and body["AppID"] == "cli_test0001"
    bid = r.json()["id"]
    assert admin.put(f"/api/admin/bots/{bid}", json={"app_secret": "NEWSECRET0003"}).status_code == 200
    assert len(ws_calls(http)) == 2 and http.token_requests == 2, "改 Secret 同样：取一次 token、取一次连接地址"
    assert admin.put(f"/api/admin/bots/{bid}", json={"roles": ["dev"]}).status_code == 200
    assert len(ws_calls(http)) == 2, "不改 Secret 不去问 Lark"


def test_a_bad_credential_is_still_refused_by_the_token_call_before_the_address_is_asked(site):
    admin, http, _ = site
    http.fail("tenant_access_token", 10014, "app secret invalid")
    assert admin.post("/api/admin/bots", json=NEW).status_code == 422 and ws_calls(http) == []


# ── 每个机器人自己的四项设置 ──────────────

HELP = "HELPSENTINEL 先看这条"
PROMPT = "PROMPTSENTINEL 回答要简短"
OPTION_KEYS = {"keep_context", "idle_minutes", "help_text", "extra_prompt"}


def test_list_returns_options_and_help_default(site):
    from canon.larkbot import cards
    admin, _, _ = site
    admin.post("/api/admin/bots", json=NEW)
    body = admin.get("/api/admin/bots").json()
    (bot,) = body["bots"]
    assert OPTION_KEYS <= set(bot) and "context_epoch" not in bot
    assert (bot["keep_context"], bot["idle_minutes"], bot["help_text"], bot["extra_prompt"]) == (False, 30, "", "")
    assert body["help_default"] == cards.USAGE_BODY and "不保存对话内容" not in body["help_default"]


def test_create_with_options(site):
    admin, _, q = site
    r = admin.post("/api/admin/bots", json={**NEW, "keep_context": True, "idle_minutes": 120, "help_text": f"  {HELP}\r\n第二行 ", "extra_prompt": PROMPT})
    assert r.status_code == 201
    item = r.json()
    assert (item["keep_context"], item["idle_minutes"], item["help_text"], item["extra_prompt"]) == (True, 120, HELP + "\n第二行", PROMPT)
    (row,) = q("SELECT keep_context, idle_minutes, help_text, extra_prompt, context_epoch FROM bot")
    assert tuple(row) == (1, 120, HELP + "\n第二行", PROMPT, 0)
    (audit_row,) = q("SELECT detail FROM audit WHERE action = 'bot_create'")
    assert "SENTINEL" not in audit_row["detail"], "建的审计也不记文字"


def test_update_options_via_api_and_audit_has_no_text(site):
    admin, _, q = site
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    r = admin.put(f"/api/admin/bots/{bid}", json={"keep_context": True, "idle_minutes": 120, "help_text": HELP, "extra_prompt": PROMPT})
    assert r.status_code == 200
    item = r.json()
    assert (item["keep_context"], item["idle_minutes"], item["help_text"], item["extra_prompt"]) == (True, 120, HELP, PROMPT)
    (row,) = q("SELECT detail FROM audit WHERE action = 'bot_update'")
    detail = json.loads(row["detail"])
    assert detail == {"id": bid, "name": "客服助手", "changed": ["keep_context", "idle_minutes", "help_text", "extra_prompt"],
                      "keep_context": True, "idle_minutes": 120}
    dump = json.dumps([dict(x) for x in q("SELECT * FROM audit")], ensure_ascii=False)
    assert "SENTINEL" not in dump and HELP not in dump and PROMPT not in dump
    # 只改文字：changed 里有字段名，没有新值
    admin.put(f"/api/admin/bots/{bid}", json={"help_text": "换一句"})
    last = json.loads(q("SELECT detail FROM audit WHERE action = 'bot_update' ORDER BY id DESC")[0]["detail"])
    assert last == {"id": bid, "name": "客服助手", "changed": ["help_text"]}
    # 只改时长
    admin.put(f"/api/admin/bots/{bid}", json={"idle_minutes": 60})
    last = json.loads(q("SELECT detail FROM audit WHERE action = 'bot_update' ORDER BY id DESC")[0]["detail"])
    assert last == {"id": bid, "name": "客服助手", "changed": ["idle_minutes"], "idle_minutes": 60}
    # 关掉存库：记新值 False
    admin.put(f"/api/admin/bots/{bid}", json={"keep_context": False})
    last = json.loads(q("SELECT detail FROM audit WHERE action = 'bot_update' ORDER BY id DESC")[0]["detail"])
    assert last == {"id": bid, "name": "客服助手", "changed": ["keep_context"], "keep_context": False}


def test_changing_roles_or_switching_off_keep_context_clears_stored_sessions_via_the_api(site):
    admin, _, q = site
    bid = admin.post("/api/admin/bots", json={**NEW, "keep_context": True}).json()["id"]
    add = lambda: q("INSERT INTO bot_session (bot_id, chat_id, open_id, epoch, payload, used_at, version) VALUES (?, '', 'ou_a', 0, 'v1:x', 1.0, 1)", bid)
    add()
    assert admin.put(f"/api/admin/bots/{bid}", json={"roles": ["dev"]}).status_code == 200
    assert q("SELECT count(*) FROM bot_session")[0][0] == 0 and q("SELECT context_epoch FROM bot")[0][0] == 1
    add()
    assert admin.put(f"/api/admin/bots/{bid}", json={"keep_context": False}).status_code == 200
    assert q("SELECT count(*) FROM bot_session")[0][0] == 0 and q("SELECT context_epoch FROM bot")[0][0] == 2
    assert admin.get("/api/admin/bots").json()["bots"][0].get("context_epoch") is None


@pytest.mark.parametrize("patch,word", [
    ({"idle_minutes": 3}, "闲置时长要是 5 到 10080 之间的整数（分钟）"),
    ({"idle_minutes": 10081}, "闲置时长要是 5 到 10080 之间的整数（分钟）"),
    ({"help_text": "HELPSENTINEL" + "字" * 2000}, "帮助文案最多 2000 个字"),
    ({"extra_prompt": "PROMPTSENTINEL" + "字" * 2000}, "补充提示词最多 2000 个字"),
    ({"help_text": "HELPSENTINEL\x07"}, "帮助文案不能含控制字符"),
    ({"extra_prompt": "PROMPTSENTINEL\x00"}, "补充提示词不能含控制字符"),
])
def test_bad_options_are_422_without_echo(site, patch, word):
    admin, http, q = site
    r = admin.post("/api/admin/bots", json={**NEW, **patch})
    assert r.status_code == 422 and r.json()["detail"] == {"reason": word} and "SENTINEL" not in r.text
    assert http.token_requests == 0 and q("SELECT count(*) FROM bot")[0][0] == 0, "先于去 Lark 验凭据拒掉、什么都没写"
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    tokens = http.token_requests
    r = admin.put(f"/api/admin/bots/{bid}", json={**patch, "app_secret": "NEWSECRET0004"})
    assert r.status_code == 422 and r.json()["detail"] == {"reason": word} and "SENTINEL" not in r.text
    assert http.token_requests == tokens, "带新 Secret 一起改时，选项不合规也先于去 Lark 验凭据拒掉"
    assert bot_audits(q) == ["bot_create"]


@pytest.mark.parametrize("patch", [
    {"idle_minutes": "30"}, {"idle_minutes": True}, {"idle_minutes": 30.5}, {"keep_context": "yes"}, {"keep_context": 1},
    {"help_text": 123}, {"extra_prompt": ["HELPSENTINEL"]}, {"help_text": {"k": "HELPSENTINEL"}},
])
def test_wrong_typed_options_are_422_and_not_echoed(site, patch):
    admin, _, _ = site
    r = admin.post("/api/admin/bots", json={**NEW, **patch})
    assert r.status_code == 422 and "SENTINEL" not in r.text and set(r.json()["detail"]) == {"reason"}
    bid = admin.post("/api/admin/bots", json=NEW).json()["id"]
    r = admin.put(f"/api/admin/bots/{bid}", json=patch)
    assert r.status_code == 422 and "SENTINEL" not in r.text


def test_the_request_models_never_print_the_two_texts():
    from canon.web.api.bots import BotCreate, BotUpdate
    created, updated = BotCreate(**NEW, help_text=HELP, extra_prompt=PROMPT), BotUpdate(help_text=HELP, extra_prompt=PROMPT, idle_minutes=60)
    for model in (created, updated):
        assert "SENTINEL" not in repr(model) and "SENTINEL" not in str(model)
    assert "idle_minutes=60" in repr(updated) and (created.help_text, updated.extra_prompt) == (HELP, PROMPT)
