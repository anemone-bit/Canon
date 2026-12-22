"""贡献的 HTTP 端点：形状、状态码、写回开关。真 git + bare 远端 + 真身份系统。"""

from __future__ import annotations

import json

import pytest

from conftest import commit_file, git, parse_trailers
from canon.core.audit import now_iso
from canon.core.config import LlmSettings
from canon.core.db import connect, init_schema
from canon.core.version import content_version

API = "program/apis/crm/crm-Customer.md"
OLD = "# crm · CustomerController"
NEW = "# crm · CustomerController（客户接口）"
SITE = "https://kb.example.com"
CONTRACT = {
    "id", "created_at", "updated_at", "author", "channel", "agent_name", "type", "target_basename",
    "target_dir", "target_exists", "quote", "quote_section", "quote_found", "description", "suggestion",
    "evidence_refs", "base_version", "status", "triage_status", "triage", "draft_diff", "draft_content",
    "draft_base_version", "draft_stale", "reviewed_by", "reviewed_at", "review_note", "claimed_by",
    "claimed_at", "claim_expires_at", "resolved_by", "resolved_at", "commit_sha", "reopen_count",
    "bot_id", "reporter_id", "reporter_name", "events", "actions",
}


@pytest.fixture
def web(wb_live):
    rules = {"dev": [("program", True), ("business_documentation", True)]}
    # account() 顺带签一枚只读 token 并返回明文：留着给「只读 token 一律不能审」那组测试用
    wb_live.ro = {
        "zhangsan": wb_live.account("zhangsan", ["qa"], display_name="张三"),
        "lisi": wb_live.account("lisi", ["dev"], display_name="李四", write_rules=rules),
        "wangwu": wb_live.account("wangwu", ["dev"], display_name="王五"),
        "qian": wb_live.account("qian", ["qa"], display_name="钱七"),
        "petra": wb_live.account("petra", ["product"], display_name="佩特拉"),
        "boss": wb_live.account("boss", ["admin"], display_name="老板"),
    }
    return wb_live


def _login(make, name, **overrides):
    client = make(**overrides)
    r = client.post("/api/session", json={"username": name, "password": "pw-123456"})
    assert r.status_code == 200, r.text[:300]
    return client


def _submit(client, **kw):
    body = {"type": "error", "description": "标题少了中文名", "basename": "crm-Customer", "quote": OLD}
    body.update(kw)
    r = client.post("/api/contributions", json=body)
    assert r.status_code == 201, r.text[:300]
    return r.json()


def _db(web):
    conn = connect(web.db)
    init_schema(conn)
    return conn


def _draft(web, cid):
    conn = _db(web)
    result = {
        "route": "text", "summary": "标题缺中文名", "located": None, "reasoning": "纯文字",
        "duplicate_of": None, "draft": {"replacements": [{"old": OLD, "new": NEW}]},
        "suggested_location": None, "confidence": "high",
        "base_version": content_version((web.repo / API).read_bytes()),
        "gate_report": [], "warnings": [], "refs": ["crm-Customer"], "model": "fake-model",
        "steps": 2, "usage": {"prompt_tokens": 1, "completion_tokens": 1}, "error": None,
    }
    conn.execute(
        "UPDATE contribution SET triage_status = 'done', triage_result = ? WHERE id = ?",
        (json.dumps(result, ensure_ascii=False), cid),
    )
    conn.close()


def _reason(r):
    return r.json()["detail"]["reason"]


# ── 开关与登录 ───────────────────────────────────────────────────


def test_everything_is_404_when_writeback_is_off(web):
    c = _login(web, "lisi", writeback_enabled=False)
    for method, path in (
        ("GET", "/api/contributions"),
        ("POST", "/api/contributions"),
        ("GET", "/api/contributions/1"),
        ("POST", "/api/contributions/1/adopt"),
        ("POST", "/api/contributions/1/claim"),
        ("GET", "/api/doc/crm-Customer/contributions"),
        ("GET", "/api/doc/crm-Customer/raw"),
    ):
        r = c.request(method, path, json={} if method == "POST" else None)
        assert r.status_code == 404, (method, path, r.status_code)


def test_signed_out_is_401(web):
    anon = web()
    assert anon.get("/api/contributions").status_code == 401
    assert anon.get("/api/doc/crm-Customer/raw").status_code == 401


# ── 提交 ─────────────────────────────────────────────────────────


def test_submitting_returns_the_submit_contribution_shape(web):
    c = _login(web, "zhangsan", public_url=SITE)
    first = _submit(c)
    assert set(first) == {"accepted", "id", "status", "triage", "url", "open_on_same_doc"}
    assert (first["accepted"], first["status"], first["triage"]) == (True, "pending", "skipped")
    assert first["url"] == f"{SITE}/contributions/{first['id']}"
    second = _submit(c, description="标题里还少了一个空格")
    assert [o["id"] for o in second["open_on_same_doc"]] == [first["id"]], "提交后就能看到别人提过没有"


def test_submission_errors_carry_a_reason(web):
    petra = _login(web, "petra")
    r = petra.post("/api/contributions", json={"type": "error", "description": "x", "basename": "crm-Customer"})
    assert r.status_code == 404 and "不存在" in _reason(r)
    c = _login(web, "zhangsan")
    r = c.post("/api/contributions", json={"type": "bug", "description": "x", "basename": "crm-Customer"})
    assert r.status_code == 422 and "type 只能是" in _reason(r)
    conn = _db(web)
    stamp = now_iso()
    for _ in range(50):
        conn.execute(
            "INSERT INTO contribution (created_at, updated_at, author, channel, type, target_dir, description) "
            "VALUES (?, ?, 'zhangsan', 'web', 'error', 'program/apis/crm', 'x')",
            (stamp, stamp),
        )
    conn.close()
    r = c.post("/api/contributions", json={"type": "error", "description": "x", "basename": "crm-Customer"})
    assert r.status_code == 429 and "每天最多" in _reason(r)


# ── 列表与详情 ───────────────────────────────────────────────────


def test_the_lists(web):
    mine = _submit(_login(web, "zhangsan"))
    body = _login(web, "zhangsan").get("/api/contributions", params={"view": "mine"}).json()
    assert body["view"] == "mine"
    (row,) = body["items"]
    assert row["id"] == mine["id"] and row["kind"] == "contribution" and row["author_seen"] is True
    review = _login(web, "lisi").get("/api/contributions", params={"view": "review"}).json()["items"]
    assert [x["id"] for x in review] == [mine["id"]] and "author_seen" not in review[0]
    r = _login(web, "lisi").get("/api/contributions", params={"view": "all"})
    assert r.status_code == 422 and "view 只能是" in _reason(r)


def test_the_detail(web):
    cid = _submit(_login(web, "zhangsan"))["id"]
    lisi = _login(web, "lisi")
    body = lisi.get(f"/api/contributions/{cid}").json()
    assert set(body) == CONTRACT
    assert body["actions"] == ["adopt", "todo", "reject"], "没配模型就没有重新预处理"
    assert _login(web, "qian").get(f"/api/contributions/{cid}").status_code == 404
    lisi.post(f"/api/contributions/{cid}/todo", json={"note": "对一下源码"})
    author = _login(web, "zhangsan")
    assert author.get("/api/session").json()["counts"]["mine_unseen"] == 1
    author.get(f"/api/contributions/{cid}")
    assert author.get("/api/session").json()["counts"]["mine_unseen"] == 0, "提交人打开即已读"


# ── 不落库的动作 ─────────────────────────────────────────────────


def test_the_review_and_todo_actions_return_the_fresh_detail(web):
    cid = _submit(_login(web, "zhangsan"))["id"]
    lisi = _login(web, "lisi")
    r = lisi.post(f"/api/contributions/{cid}/todo", json={"note": "对一下源码"})
    assert r.status_code == 200 and r.json()["status"] == "todo"
    assert lisi.post(f"/api/contributions/{cid}/claim", json={}).json()["claimed_by"] == "lisi"
    assert lisi.post(f"/api/contributions/{cid}/release", json={}).json()["claimed_by"] is None
    r = lisi.post(f"/api/contributions/{cid}/close", json={"note": " "})
    assert r.status_code == 422 and "理由" in _reason(r)
    assert lisi.post(f"/api/contributions/{cid}/close", json={"note": "库里是对的"}).json()["status"] == "rejected"
    r = _login(web, "zhangsan").post(f"/api/contributions/{cid}/reopen", json={"note": "还是不对"})
    assert r.status_code == 200 and r.json()["status"] == "pending"


def test_withdrawing(web):
    c = _login(web, "zhangsan")
    cid = _submit(c)["id"]
    assert _login(web, "lisi").post(f"/api/contributions/{cid}/withdraw", json={}).status_code == 403
    assert c.post(f"/api/contributions/{cid}/withdraw", json={}).json()["status"] == "withdrawn"


def test_forbidden_and_conflict_codes(web):
    cid = _submit(_login(web, "zhangsan"))["id"]
    r = _login(web, "zhangsan").post(f"/api/contributions/{cid}/reject", json={"note": "算了"})
    assert r.status_code == 403 and "不能审" in _reason(r)
    lisi = _login(web, "lisi")
    assert lisi.post(f"/api/contributions/{cid}/reject", json={"note": "库里是对的"}).status_code == 200
    r = lisi.post(f"/api/contributions/{cid}/todo", json={})
    assert r.status_code == 409 and "只有待审核的贡献" in _reason(r)
    assert lisi.post("/api/contributions/9999/todo", json={}).status_code == 404


def test_retriage_without_a_model_is_a_409(web):
    cid = _submit(_login(web, "zhangsan"))["id"]
    r = _login(web, "lisi").post(f"/api/contributions/{cid}/retriage", json={})
    assert r.status_code == 409 and "预处理没开" in _reason(r)


# ── 落库的动作 ───────────────────────────────────────────────────


def test_adopting_over_http_lands_and_reports_the_commit(web):
    cid = _submit(_login(web, "zhangsan"))["id"]
    _draft(web, cid)
    r = _login(web, "lisi", public_url=SITE).post(f"/api/contributions/{cid}/adopt", json={})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["ok"] is True and body["contribution"] == {"id": cid, "status": "landed"}
    assert body["files"][0]["url"] == f"{SITE}/doc/crm-Customer"
    assert git(web.origin, "rev-parse", "main").strip() == body["commit"]
    t = parse_trailers(git(web.repo, "log", "-1", "--format=%B"))
    assert t["Reported-by"] == ["张三 <zhangsan@canon.local>"] and t["Reviewed-by"] == ["李四 <lisi@canon.local>"]


def test_a_stale_adoption_is_a_409_with_a_reason(web):
    cid = _submit(_login(web, "zhangsan"))["id"]
    _draft(web, cid)
    text = (web.repo / API).read_text(encoding="utf-8")
    commit_file(web.repo, API, text.replace("## service CrmSrv", "## service X"), push=True)
    r = _login(web, "lisi").post(f"/api/contributions/{cid}/adopt", json={})
    assert r.status_code == 409 and "草稿基于的版本已过期" in _reason(r)


def test_an_edited_adoption_that_breaks_a_gate_is_a_422_with_the_report(web):
    cid = _submit(_login(web, "zhangsan"))["id"]
    lisi = _login(web, "lisi")
    raw = lisi.get("/api/doc/crm-Customer/raw").json()
    content = raw["raw"].replace("controller: CustomerController", "controller:")
    r = lisi.post(f"/api/contributions/{cid}/adopt", json={"content": content, "base_version": raw["version"]})
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail["reason"] and detail["gate_report"], "按文件分组的闸门报告一起回来"


def test_fixing_over_http(web):
    cid = _submit(_login(web, "zhangsan"))["id"]
    _login(web, "wangwu").post(f"/api/contributions/{cid}/todo", json={"note": "对一下"})
    lisi = _login(web, "lisi")
    raw = lisi.get("/api/doc/crm-Customer/raw").json()
    r = lisi.post(
        f"/api/contributions/{cid}/fix",
        json={"content": raw["raw"].replace(OLD, NEW), "base_version": raw["version"], "note": "补上中文名"},
    )
    assert r.status_code == 200, r.text[:300]
    assert r.json()["contribution"] == {"id": cid, "status": "fixed"}
    r = lisi.post(f"/api/contributions/{cid}/fix", json={"content": "# x\n", "base_version": raw["version"]})
    assert r.status_code == 409


# ── 只读 token：审核与待修复的每个动作都是写 ──
#: (前置状态, 动作, 请求体)。"EDIT" = 运行时换成「在当前原文上补中文名」的 {content, base_version}
HTTP_REVIEW_ACTIONS = [
    ("pending", "adopt", {}),
    ("pending", "adopt", "EDIT"),
    ("pending", "todo", {"note": "核实"}),
    ("pending", "reject", {"note": "库里是对的"}),
    ("pending", "retriage", {}),
    ("todo", "claim", {}),
    ("claimed", "release", {"note": "放手"}),
    ("todo", "fix", "EDIT"),
    ("todo", "close", {"note": "库里是对的"}),
    ("claimed", "close", {"note": "库里是对的"}),
]
LLM = LlmSettings(provider="openai", base_url=None, api_key="sk-test", model="fake-model")


def _prepare(web, state):
    cid = _submit(_login(web, "zhangsan"))["id"]
    _draft(web, cid)
    if state in ("todo", "claimed"):
        assert _login(web, "wangwu").post(f"/api/contributions/{cid}/todo", json={}).status_code == 200
    if state == "claimed":
        assert _login(web, "lisi").post(f"/api/contributions/{cid}/claim", json={}).status_code == 200
    return cid


def _bearer(web, token):
    client = web(llm=LLM, triage_enabled=True)
    client.headers["Authorization"] = f"Bearer {token}"
    return client


def _footprint(web, cid):
    conn = _db(web)
    try:
        row = tuple(conn.execute("SELECT * FROM contribution WHERE id = ?", (cid,)).fetchone())
        events = conn.execute("SELECT count(*) FROM contribution_event WHERE contribution_id = ?", (cid,)).fetchone()[0]
        audits = conn.execute("SELECT count(*) FROM audit").fetchone()[0]
    finally:
        conn.close()
    return row, events, audits, git(web.repo, "rev-parse", "HEAD").strip(), git(web.origin, "rev-parse", "main").strip()


@pytest.mark.parametrize("who", ["lisi", "boss"])
@pytest.mark.parametrize("state,action,body", HTTP_REVIEW_ACTIONS)
def test_a_read_only_token_is_refused_every_review_and_todo_action(web, who, state, action, body):
    cid = _prepare(web, state)
    if body == "EDIT":
        raw = _login(web, "lisi").get("/api/doc/crm-Customer/raw").json()
        body = {"content": raw["raw"].replace(OLD, NEW), "base_version": raw["version"]}
    before = _footprint(web, cid)
    r = _bearer(web, web.ro[who]).post(f"/api/contributions/{cid}/{action}", json=body)
    assert r.status_code == 403, (action, r.status_code, r.text[:200])
    assert _reason(r) == "正在用只读 token：审核与处理待修复都是写操作，要用网页登录或可写 token"
    assert _footprint(web, cid) == before, "库、时间线、审计、工作副本、远端，一个字节都不动"
    if who == "lisi":
        conn = _db(web)
        from canon.identity.auth import issue_api_token

        rw = issue_api_token(conn, "lisi", "lisi-rw", can_write=True)
        conn.close()
        ok = _bearer(web, rw).post(f"/api/contributions/{cid}/{action}", json=body)
        assert ok.status_code == 200, ("同一个人换可写 token 就能做", action, ok.text[:300])


@pytest.mark.parametrize("action,body", [("todo", {}), ("reject", {"note": "算了"}), ("adopt", {}), ("retriage", {})])
def test_a_writer_cannot_review_their_own_contribution_over_http(web, action, body):
    """有写权限的提交人经 HTTP 也审不了自己提的；详情只给撤回。"""
    lisi = _login(web, "lisi", llm=LLM, triage_enabled=True)
    cid = _submit(lisi)["id"]
    _draft(web, cid)
    r = lisi.post(f"/api/contributions/{cid}/{action}", json=body)
    assert r.status_code == 403 and "不能审" in _reason(r), (action, r.text[:200])
    detail = lisi.get(f"/api/contributions/{cid}").json()
    assert (detail["status"], detail["actions"]) == ("pending", ["withdraw"])


def test_a_read_only_token_still_reads_its_queue_and_details(web):
    cid = _submit(_login(web, "zhangsan"))["id"]
    ro = _bearer(web, web.ro["lisi"])
    assert [x["id"] for x in ro.get("/api/contributions", params={"view": "review"}).json()["items"]] == [cid]
    body = ro.get(f"/api/contributions/{cid}").json()
    assert body["status"] == "pending" and body["actions"] == [], "只读 token 看得到、动不了"
    author = _bearer(web, web.ro["zhangsan"])
    assert author.post(f"/api/contributions/{cid}/withdraw", json={}).json()["status"] == "withdrawn", "撤回自己的不算审核"


# ── 文档附属 ─────────────────────────────────────────────────────


def test_the_open_contributions_of_a_document(web):
    cid = _submit(_login(web, "zhangsan"))["id"]
    body = _login(web, "lisi").get("/api/doc/crm-Customer/contributions").json()
    assert body == {
        "basename": "crm-Customer",
        "can_write": True,
        "items": [{"id": cid, "type": "error", "description": "标题少了中文名", "status": "pending"}],
    }
    assert _login(web, "zhangsan").get("/api/doc/crm-Customer/contributions").json()["can_write"] is False
    assert _login(web, "petra").get("/api/doc/crm-Customer/contributions").status_code == 404


def test_raw_returns_the_original_text_and_its_version(web):
    body = _login(web, "lisi").get("/api/doc/crm-Customer/raw").json()
    raw = (web.repo / API).read_bytes()
    assert body["path"] == API and body["version"] == content_version(raw)
    # 原样换行：磁盘上是什么就回什么——夹具在 Windows 上是 CRLF、Linux 上是 LF，不断言哪一种
    assert body["raw"] == raw.decode("utf-8")
    assert _login(web, "petra").get("/api/doc/crm-Customer/raw").status_code == 404


def test_the_reading_route_still_serves_the_document(web):
    lisi = _login(web, "lisi")
    assert lisi.get("/api/doc/crm-Customer").json()["basename"] == "crm-Customer"
    assert lisi.get("/api/doc/crm-Customer/source").status_code == 200
