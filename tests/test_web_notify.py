"""写回总览里的通知块与测试消息端点（任务 2）。夹具与登录方式同 tests/test_worker.py 的总览那一段；传输函数挂在
``app.state.lark_transport`` 上，一律是假的。

通知只剩一个群机器人：私信、管理员群、Lark 邮箱整套删了，这里也只测那一个通道，外加「删掉的端点真的没了」。"""

from __future__ import annotations

import json
import time

import pytest

from canon.core import audit
from canon.core.config import LarkSettings
from canon.core.db import connect
from canon.notify import outbox

HOOK = "https://open.larksuite.com/open-apis/bot/v2/hook/SECRET-TOKEN"
HOOK_SECRET = "hook-secret-ABC"
BOT = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK, "CANON_LARK_WEBHOOK_SECRET": HOOK_SECRET})
GROUP_ONLY = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK})
OK = (200, b'{"code":0,"msg":"success"}')
PUBLIC = "https://canon.example"
SECRETS = ("SECRET-TOKEN", HOOK_SECRET)


class Net:
    def __init__(self):
        self.calls = []
        self.hook = OK
        self.error = None

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, dict(headers), body))
        if self.error is not None:
            raise self.error
        return self.hook


def _login(make, name, *, transport=None, **overrides):
    client = make(**overrides)
    if transport is not None:
        client.app.state.lark_transport = transport
    assert client.post("/api/session", json={"username": name, "password": "pw-123456"}).status_code == 200
    return client


def _audit_rows(accounts, action):
    conn = connect(accounts.db)
    try:
        return [(r["actor"], json.loads(r["detail"])) for r in audit.recent(conn, limit=20, action=action)]
    finally:
        conn.close()


@pytest.fixture
def accounts(wb_live):
    token = wb_live.account("boss", ["admin"], display_name="老板")
    wb_live.lisi_token = wb_live.account("lisi", ["dev"])
    wb_live.boss_token = token
    return wb_live


# ── 总览 ─────────────────────────────────────────────────────────


def test_overview_has_notify_block_and_no_secrets(accounts):
    boss = _login(accounts, "boss", public_url=PUBLIC, lark=BOT)
    r = boss.get("/api/admin/writeback")
    body = r.json()
    assert body["notify"] == {
        "enabled": True,
        "missing": [],
        "channels": {"group": True},
        "digest_at": "09:30",
        "pending": 0,
        "failed": 0,
        "last_sent_at": None,
        "last_error": None,
    }
    for secret in SECRETS:
        assert secret not in r.text, "地址与密钥不进任何返回"
    assert {"enabled", "ready", "reason", "unpushed", "last_sync_at", "last_sync_error", "triage"} <= set(body)


def test_overview_without_lark_says_so_and_counts_zero(accounts):
    boss = _login(accounts, "boss")
    assert boss.get("/api/admin/writeback").json()["notify"] == {
        "enabled": False,
        "missing": ["CANON_PUBLIC_URL", "Lark 通道"],
        "channels": {"group": False},
        "digest_at": "09:30",
        "pending": 0,
        "failed": 0,
        "last_sent_at": None,
        "last_error": None,
    }
    # 配了机器人、缺对外地址：说缺什么，通道照实报
    block = _login(accounts, "boss", lark=GROUP_ONLY).get("/api/admin/writeback").json()["notify"]
    assert (block["enabled"], block["missing"]) == (False, ["CANON_PUBLIC_URL"])
    assert block["channels"] == {"group": True}


def test_overview_reports_the_queue_and_the_digest_setting(accounts):
    conn = connect(accounts.db)
    for i, kind in enumerate(("pending", "pending", "failed", "sent")):
        nid = outbox.enqueue(conn, channel="group", kind="contribution_pending", subject_kind="contribution",
                             subject_id=i + 1, payload={}, dedup_key=f"k{i}")
        if kind == "failed":
            for _ in range(5):
                outbox.mark_error(conn, nid, "Lark 返回 19021：sign match fail")
        elif kind == "sent":
            outbox.mark_sent(conn, nid)
    conn.close()
    boss = _login(accounts, "boss", public_url=PUBLIC, lark=GROUP_ONLY, notify_digest_at="")
    block = boss.get("/api/admin/writeback").json()["notify"]
    assert (block["pending"], block["failed"]) == (2, 1)
    assert block["last_error"] == "Lark 返回 19021：sign match fail"
    assert block["last_sent_at"] and block["digest_at"] == ""


def test_overview_is_a_pure_read(accounts):
    """GET 端点不拿写锁（tests/test_read_path_no_write.py 的口径）：别的连接占着写锁时，总览照常回来。"""
    boss = _login(accounts, "boss", public_url=PUBLIC, lark=BOT)
    holder = connect(accounts.db)
    holder.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        r = boss.get("/api/admin/writeback")
        elapsed = time.monotonic() - started
    finally:
        holder.rollback()
        holder.close()
    assert r.status_code == 200 and r.json()["notify"]["enabled"] is True
    assert elapsed < 2, f"总览等了 {elapsed:.1f} 秒写锁"


def test_overview_is_still_404_when_writeback_is_off_or_for_non_admins(accounts):
    assert _login(accounts, "boss", writeback_enabled=False, lark=BOT).get("/api/admin/writeback").status_code == 404
    assert _login(accounts, "lisi", lark=BOT).get("/api/admin/writeback").status_code == 404


# ── 测试消息 ─────────────────────────────────────────────────────


def _card_lines(call):
    body = json.loads(call[2].decode("utf-8"))
    return body["card"]["elements"][0]["text"]["content"].split("\n")


def test_notify_test_endpoint_admin_only_and_session_only(accounts):
    net = Net()
    # 未登录
    anon = accounts()
    anon.app.state.lark_transport = net
    assert anon.post("/api/admin/notify/test").status_code == 401
    # 非 admin：404（不告诉对方这里有个后台）
    lisi = _login(accounts, "lisi", transport=net, public_url=PUBLIC, lark=BOT)
    assert lisi.post("/api/admin/notify/test").status_code == 404
    # admin 的 token（不是网页会话）：只读 token 在守卫那一层就 403；可写 token 过了守卫，也还是 403
    ro = accounts(public_url=PUBLIC, lark=BOT)
    ro.app.state.lark_transport = net
    ro.headers["Authorization"] = f"Bearer {accounts.boss_token}"
    r = ro.post("/api/admin/notify/test")
    assert r.status_code == 403 and "只读" in r.json()["detail"]
    rw_token = accounts.account("root", ["admin"], can_write=True)
    rw = accounts(public_url=PUBLIC, lark=BOT)
    rw.app.state.lark_transport = net
    rw.headers["Authorization"] = f"Bearer {rw_token}"
    r = rw.post("/api/admin/notify/test")
    assert r.status_code == 403 and "网页" in r.json()["detail"]["reason"]
    assert net.calls == [], "前几种都没发出去"
    # admin 的网页会话：发出去
    boss = _login(accounts, "boss", transport=net, public_url=PUBLIC, lark=BOT)
    r = boss.post("/api/admin/notify/test")
    assert r.status_code == 200 and r.json() == {"ok": True}
    [(url, _, body)] = net.calls
    assert url == HOOK
    assert json.loads(body.decode("utf-8"))["card"]["header"]["title"]["content"] == "测试消息"


def test_notify_test_goes_to_the_group_and_records_the_audit(accounts):
    net = Net()
    boss = _login(accounts, "boss", transport=net, public_url=PUBLIC, lark=BOT)
    assert boss.post("/api/admin/notify/test").json() == {"ok": True}
    assert [c[0] for c in net.calls] == [HOOK]
    assert "由 boss 触发" in _card_lines(net.calls[0]), "收到的人看得出是谁发起的"
    assert _audit_rows(accounts, "notify_test") == [("boss", {"channel": "group", "ok": True})]


@pytest.mark.parametrize("old_body", [{"channel": "dm"}, {"channel": "admin"}, {"channel": "pigeon"}, {}])
def test_an_old_frontend_body_is_ignored_and_the_message_still_goes_to_the_group(accounts, old_body):
    """旧前端还会带 {"channel": …}：没有私信、没有管理员群了，一律当作往通知机器人发，不报错也不私信。"""
    net = Net()
    boss = _login(accounts, "boss", transport=net, public_url=PUBLIC, lark=BOT)
    assert boss.post("/api/admin/notify/test", json=old_body).json() == {"ok": True}
    assert [c[0] for c in net.calls] == [HOOK]
    assert _audit_rows(accounts, "notify_test") == [("boss", {"channel": "group", "ok": True})]


def test_notify_test_without_the_group_bot_409(accounts):
    net = Net()
    boss = _login(accounts, "boss", transport=net, public_url=PUBLIC)  # 没配 Lark
    r = boss.post("/api/admin/notify/test")
    assert r.status_code == 409
    assert any("一" <= ch <= "鿿" for ch in r.json()["detail"]["reason"])
    assert net.calls == []


def test_notify_test_lark_error_502_without_url(accounts):
    net = Net()
    net.hook = (200, b'{"code":19021,"msg":"sign match fail"}')
    boss = _login(accounts, "boss", transport=net, public_url=PUBLIC, lark=BOT)
    r = boss.post("/api/admin/notify/test")
    assert r.status_code == 502
    assert r.json()["detail"] == {"reason": "Lark 返回 19021：sign match fail"}

    net.error = OSError(f"cannot reach {HOOK} {HOOK_SECRET}")
    r = boss.post("/api/admin/notify/test")
    assert r.status_code == 502 and r.json()["detail"] == {"reason": "连不上 Lark：OSError"}
    for secret in SECRETS:
        assert secret not in r.text

    conn = connect(accounts.db)
    details = [json.loads(x["detail"]) for x in audit.recent(conn, limit=10, action="notify_test")]
    conn.close()
    assert details == [{"channel": "group", "ok": False}, {"channel": "group", "ok": False}]
    assert all(s not in json.dumps(details) for s in SECRETS)


def test_notify_test_is_404_when_writeback_is_off(accounts):
    net = Net()
    boss = _login(accounts, "boss", transport=net, writeback_enabled=False, public_url=PUBLIC, lark=BOT)
    assert boss.post("/api/admin/notify/test").status_code == 404
    assert net.calls == []


# ── 私信与 Lark 邮箱：端点和字段都没了 ──────────────────────────────


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("put", "/api/session/lark", {"email": "lisi@example.com"}),
        ("post", "/api/session/lark/test", None),
        ("put", "/api/admin/users/lisi/lark", {"email": "lisi@example.com"}),
    ],
)
def test_the_removed_endpoints_are_gone(accounts, method, path, body):
    net = Net()
    admin = _login(accounts, "boss", transport=net, public_url=PUBLIC, lark=BOT)
    r = getattr(admin, method)(path, **({"json": body} if body is not None else {}))
    assert r.status_code in (404, 405), (path, r.status_code)
    conn = connect(accounts.db)
    try:
        assert "lark_email" not in {c["name"] for c in conn.execute("PRAGMA table_info(user)")}
    finally:
        conn.close()
    assert net.calls == []
    assert _audit_rows(accounts, "user_lark_set") == [], "不再有谁会写这条审计"


def test_session_payload_has_no_lark_email_or_notify_dm(accounts):
    lisi = _login(accounts, "lisi", public_url=PUBLIC, lark=BOT)
    body = lisi.get("/api/session").json()
    assert "lark_email" not in body and "notify_dm" not in body
    posted = accounts(public_url=PUBLIC, lark=BOT).post(
        "/api/session", json={"username": "lisi", "password": "pw-123456"}
    ).json()
    assert "lark_email" not in posted and "notify_dm" not in posted
    text = lisi.get("/api/session").text
    assert all(secret not in text for secret in SECRETS), "密钥与地址不在里面"


def test_admin_user_list_has_no_lark_email(accounts):
    boss = _login(accounts, "boss")
    users = boss.get("/api/admin/users").json()["users"]
    assert users and all("lark_email" not in u for u in users)


def test_session_payload_is_a_pure_read(accounts):
    """GET /api/session 是读请求（tests/test_read_path_no_write.py 的口径）：别人占着写锁，照样马上回来。"""
    lisi = _login(accounts, "lisi", public_url=PUBLIC, lark=BOT)
    holder = connect(accounts.db)
    holder.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        r = lisi.get("/api/session")
        elapsed = time.monotonic() - started
    finally:
        holder.rollback()
        holder.close()
    assert r.status_code == 200
    assert elapsed < 2, f"读会话等了 {elapsed:.1f} 秒写锁"


# ── 端到端：提交 → 群里一条待审；采纳 → 谁也不私信 ──────────────────────


def test_group_card_end_to_end_and_the_submitter_is_not_dmed(accounts):
    """配上通知机器人与假传输：提交一条贡献 → worker tick → 群 webhook 收到一张待审卡；
    别人采纳它 → 再 tick → 没有任何新消息（以前这里会私信提交人「已被采纳」）。"""
    from conftest import git
    from canon.writeback.worker import Worker

    accounts.account("zhangsan", ["qa"], display_name="张三")
    accounts.account("wangwu", ["dev"], display_name="王五", write_rules={"dev": [("program", True)]})
    net = Net()
    app = accounts(public_url=PUBLIC, lark=BOT, notify_digest_at="")
    conn = connect(accounts.db)
    worker = Worker(conn, app.app.state.settings, transport=net)
    try:
        assert worker.tick(now=0)["notify_collect"] == {"enqueued": 0, "skipped": 0}, "第一轮只落游标"

        zhang = _login(accounts, "zhangsan")
        old = "# crm · CustomerController"
        r = zhang.post("/api/contributions", json={"type": "error", "description": "标题少了中文名", "basename": "crm-Customer", "quote": old})
        assert r.status_code == 201, r.text[:300]
        cid = r.json()["id"]

        done = worker.tick(now=5)
        assert done["notify_collect"] == {"enqueued": 1, "skipped": 0}
        assert done["notify_deliver"] == {"sent": 1, "retry": 0, "skipped": 0}
        assert [c[0] for c in net.calls] == [HOOK]
        assert "待审" in json.dumps(json.loads(net.calls[0][2].decode("utf-8"))["card"]["header"], ensure_ascii=False)

        wang = _login(accounts, "wangwu")
        raw = wang.get("/api/doc/crm-Customer/raw").json()
        r = wang.post(
            f"/api/contributions/{cid}/adopt",
            json={"content": raw["raw"].replace(old, old + "（客户接口）"), "base_version": raw["version"]},
        )
        assert r.status_code == 200, r.text[:300]
        assert git(accounts.origin, "rev-parse", "main").strip() == r.json()["commit"]

        done = worker.tick(now=10)
        assert done["notify_collect"] == {"enqueued": 0, "skipped": 0}, "采纳的结果不再私信提交人"
        assert done["notify_deliver"] == {"sent": 0, "retry": 0, "skipped": 0}
    finally:
        conn.close()
    assert len(net.calls) == 1, "整个过程只往群里发了那一张待审卡"
    check = connect(accounts.db)
    try:
        rows = check.execute("SELECT channel, recipient, status FROM notification").fetchall()
    finally:
        check.close()
    assert [tuple(r) for r in rows] == [("group", "", "sent")]
