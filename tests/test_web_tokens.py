"""自助 MCP token：/api/tokens。

盯三件事：上限真的挡得住、吊销之后列表里再也看不到、以及**动不了别人的**。
"""

import pytest

from canon.identity.auth import MAX_API_TOKENS, QUICKSTART_TOKEN_NAME


def _issue(client, name=""):
    r = client.post("/api/tokens", json={"name": name})
    assert r.status_code == 201, r.text[:400]
    return r.json()


def test_signed_out_gets_401_not_a_token(live_app):
    c = live_app()
    assert c.get("/api/tokens").status_code == 401
    assert c.post("/api/tokens", json={"name": "x"}).status_code == 401


def test_anyone_can_issue_their_own_token(make_account, login):
    """不是 admin 也能签——这就是这组端点存在的理由。"""
    make_account("petra", ["product"])
    c = login("petra")
    body = _issue(c, "claude-code")
    assert len(body["secret"]) > 30
    assert body["max"] == MAX_API_TOKENS
    assert body["remaining"] == MAX_API_TOKENS - 1
    assert [t["name"] for t in body["tokens"]] == ["claude-code"]


def test_the_plaintext_is_returned_once_and_never_again(make_account, login):
    make_account("petra", ["product"])
    c = login("petra")
    secret = _issue(c, "laptop")["secret"]
    listed = c.get("/api/tokens").json()["tokens"]
    assert secret not in str(listed), "明文只在签发那一刻存在，列表里绝不能有"
    assert len(listed[0]["short"]) == 12


def test_the_token_actually_authenticates_as_its_owner(make_account, login, live_app):
    make_account("petra", ["product"])
    secret = _issue(login("petra"))["secret"]
    r = live_app().get("/api/session", headers={"Authorization": f"Bearer {secret}"})
    assert r.status_code == 200
    assert r.json()["user_id"] == "petra"


def test_the_sixth_token_is_refused(make_account, login):
    make_account("petra", ["product"])
    c = login("petra")
    for i in range(MAX_API_TOKENS):
        _issue(c, f"t{i}")
    r = c.post("/api/tokens", json={"name": "one-too-many"})
    assert r.status_code == 409
    assert str(MAX_API_TOKENS) in r.json()["detail"]
    assert len(c.get("/api/tokens").json()["tokens"]) == MAX_API_TOKENS


def test_revoking_frees_a_slot(make_account, login):
    """上限只数有效的，否则轮换五次之后就永远签不出来了。"""
    make_account("petra", ["product"])
    c = login("petra")
    first = None
    for i in range(MAX_API_TOKENS):
        body = _issue(c, f"t{i}")
        first = first or body["tokens"][-1]["hash"]
    assert c.post("/api/tokens", json={"name": "x"}).status_code == 409
    assert c.delete(f"/api/tokens/{first}").status_code == 204
    assert _issue(c, "x")["remaining"] == 0


def test_a_revoked_token_disappears_from_the_list(make_account, login):
    make_account("petra", ["product"])
    c = login("petra")
    body = _issue(c, "gone-soon")
    hash_ = body["tokens"][0]["hash"]
    assert c.delete(f"/api/tokens/{hash_}").status_code == 204
    after = c.get("/api/tokens").json()
    assert after["tokens"] == []
    assert after["remaining"] == MAX_API_TOKENS


def test_a_revoked_token_stops_authenticating(make_account, login, live_app):
    make_account("petra", ["product"])
    c = login("petra")
    body = _issue(c, "gone-soon")
    secret, hash_ = body["secret"], body["tokens"][0]["hash"]
    c.delete(f"/api/tokens/{hash_}")
    r = live_app().get("/api/home", headers={"Authorization": f"Bearer {secret}"})
    assert r.status_code == 401


def test_you_cannot_revoke_someone_elses_token(make_account, login, live_app):
    """别人的 token 连「存在与否」都问不出来——404，不是 403。"""
    make_account("petra", ["product"])
    make_account("bob", ["product"])
    victim = _issue(login("petra"), "petra-laptop")
    hash_ = victim["tokens"][0]["hash"]

    thief = login("bob")
    assert thief.delete(f"/api/tokens/{hash_}").status_code == 404
    # 还活着
    r = live_app().get("/api/session", headers={"Authorization": f"Bearer {victim['secret']}"})
    assert r.status_code == 200 and r.json()["user_id"] == "petra"


def test_admin_is_not_special_here_either(make_account, login, live_app):
    """admin 想动别人的 token 有 /api/admin/tokens；自助这条路只认自己。"""
    make_account("petra", ["product"])
    make_account("henry", ["admin"])
    hash_ = _issue(login("petra"))["tokens"][0]["hash"]
    assert login("henry").delete(f"/api/tokens/{hash_}").status_code == 404


def test_revoking_the_same_hash_twice_is_404(make_account, login):
    make_account("petra", ["product"])
    c = login("petra")
    hash_ = _issue(c)["tokens"][0]["hash"]
    assert c.delete(f"/api/tokens/{hash_}").status_code == 204
    assert c.delete(f"/api/tokens/{hash_}").status_code == 404


def test_each_user_gets_their_own_five(make_account, login):
    make_account("petra", ["product"])
    make_account("bob", ["product"])
    petra = login("petra")
    for i in range(MAX_API_TOKENS):
        _issue(petra, f"t{i}")
    assert _issue(login("bob"), "mine")["remaining"] == MAX_API_TOKENS - 1


def test_issue_and_revoke_are_audited(make_account, login, live_app):
    from canon.core.db import connect

    make_account("petra", ["product"])
    c = login("petra")
    hash_ = _issue(c, "audited")["tokens"][0]["hash"]
    c.delete(f"/api/tokens/{hash_}")

    conn = connect(live_app.db)
    rows = conn.execute(
        "SELECT action, actor, detail FROM audit WHERE action LIKE 'token_%' ORDER BY id"
    ).fetchall()
    conn.close()
    assert [r["action"] for r in rows] == ["token_issue", "token_revoke"]
    assert all(r["actor"] == "petra" for r in rows)
    assert "audited" in rows[0]["detail"]


def test_no_plaintext_ever_reaches_the_audit_log(make_account, login, live_app):
    from canon.core.db import connect

    make_account("petra", ["product"])
    secret = _issue(login("petra"), "quiet")["secret"]
    conn = connect(live_app.db)
    blob = "".join(r["detail"] for r in conn.execute("SELECT detail FROM audit"))
    conn.close()
    assert secret not in blob


@pytest.mark.parametrize("path", ["/api/tokens"])
def test_tokens_endpoint_is_in_the_signed_out_401_set(live_app, path):
    assert live_app().get(path).status_code == 401


# ── 一键接入 ──────────────────────────────────────────────────────


def _quickstart(client):
    r = client.post("/api/tokens/quickstart")
    assert r.status_code == 201, r.text[:400]
    return r.json()


def test_quickstart_issues_a_working_token(make_account, login, live_app):
    make_account("petra", ["product"])
    body = _quickstart(login("petra"))
    assert body["rotated"] is False
    assert body["name"] == QUICKSTART_TOKEN_NAME
    r = live_app().get("/api/session", headers={"Authorization": f"Bearer {body['secret']}"})
    assert r.status_code == 200 and r.json()["user_id"] == "petra"


def test_quickstart_rotates_instead_of_piling_up(make_account, login, live_app):
    """点一百次也只占一格——明文取不回来，所以只能换新的，但不能越换越多。"""
    make_account("petra", ["product"])
    c = login("petra")
    first = _quickstart(c)
    second = _quickstart(c)
    assert second["rotated"] is True
    assert second["secret"] != first["secret"]
    assert len(second["tokens"]) == 1, "槽位只有一个"
    # 上一份配置立刻失效——界面上说了这句话，这里盯着它是真的
    old = live_app().get("/api/home", headers={"Authorization": f"Bearer {first['secret']}"})
    assert old.status_code == 401
    new = live_app().get("/api/home", headers={"Authorization": f"Bearer {second['secret']}"})
    assert new.status_code == 200


def test_quickstart_does_not_touch_hand_signed_tokens(make_account, login, live_app):
    """轮换只认自己那个名字的槽位，别人手签的一枚都不许动。"""
    make_account("petra", ["product"])
    c = login("petra")
    mine = _issue(c, "办公室台式机")["secret"]
    _quickstart(c)
    _quickstart(c)
    names = {t["name"] for t in c.get("/api/tokens").json()["tokens"]}
    assert names == {"办公室台式机", QUICKSTART_TOKEN_NAME}
    r = live_app().get("/api/session", headers={"Authorization": f"Bearer {mine}"})
    assert r.status_code == 200, "手签的那枚照常能用"


def test_quickstart_still_works_when_hand_signed_tokens_fill_the_rest(make_account, login):
    """4 枚手签 + 1 枚一键 = 满额，但轮换是先撤后发，不该被上限挡住。"""
    make_account("petra", ["product"])
    c = login("petra")
    for i in range(MAX_API_TOKENS - 1):
        _issue(c, f"t{i}")
    _quickstart(c)
    assert len(c.get("/api/tokens").json()["tokens"]) == MAX_API_TOKENS
    _quickstart(c)  # 满额了照样能换
    assert len(c.get("/api/tokens").json()["tokens"]) == MAX_API_TOKENS


def test_quickstart_refuses_when_hand_signed_tokens_alone_fill_the_cap(make_account, login):
    """5 枚全是手签的——撤了也发不出来，所以一枚都别撤，直接说清楚。"""
    make_account("petra", ["product"])
    c = login("petra")
    for i in range(MAX_API_TOKENS):
        _issue(c, f"t{i}")
    r = c.post("/api/tokens/quickstart")
    assert r.status_code == 409
    assert "/tokens" in r.json()["detail"]
    after = c.get("/api/tokens").json()["tokens"]
    assert len(after) == MAX_API_TOKENS, "失败不该顺手撤掉谁的 token"


def test_quickstart_needs_a_session(live_app):
    assert live_app().post("/api/tokens/quickstart").status_code == 401


def test_quickstart_is_audited_as_such(make_account, login, live_app):
    from canon.core.db import connect

    make_account("petra", ["product"])
    c = login("petra")
    _quickstart(c)
    _quickstart(c)
    conn = connect(live_app.db)
    rows = conn.execute(
        "SELECT detail FROM audit WHERE action = 'token_issue' ORDER BY id"
    ).fetchall()
    conn.close()
    assert '"quickstart": true' in rows[0]["detail"]
    assert '"rotated": false' in rows[0]["detail"]
    assert '"rotated": true' in rows[1]["detail"]


# ── 可写 token ──────────────────────────────────────
def _grant(live_app, role, rules):
    from canon.core.db import connect, init_schema
    from canon.identity.access import set_role_write_scopes

    c = connect(live_app.db)
    init_schema(c)
    set_role_write_scopes(c, role, rules)
    c.close()


def test_tokens_are_read_only_by_default(make_account, login):
    make_account("petra", ["product"])
    assert _issue(login("petra"), "x")["tokens"][0]["can_write"] is False


def test_someone_without_any_write_rule_cannot_ask_for_a_writable_token(make_account, login):
    make_account("petra", ["product"])
    c = login("petra")
    r = c.post("/api/tokens", json={"name": "x", "can_write": True})
    assert r.status_code == 403
    assert "写权限" in r.json()["detail"]
    assert c.get("/api/tokens").json()["tokens"] == [], "被拒了就一枚都不发"


def test_a_writer_gets_a_writable_token_that_resolves_as_writable(make_account, login, live_app):
    from canon.core.db import connect, init_schema
    from canon.identity.auth import resolve_api_token

    make_account("lisi", ["dev"])
    _grant(live_app, "dev", [("program", True)])
    r = login("lisi").post("/api/tokens", json={"name": "lisi-laptop", "can_write": True})
    assert r.status_code == 201
    body = r.json()
    assert body["tokens"][0]["can_write"] is True
    c = connect(live_app.db)
    init_schema(c)
    p = resolve_api_token(c, body["secret"])
    c.close()
    assert p.can_write is True and p.token_name == "lisi-laptop"


def test_a_read_only_token_cannot_mint_a_writable_one(make_account, login, live_app):
    """只读 token 拿着 Bearer 去 /api/tokens 给自己签一枚可写的——这是提权，一律 403。"""
    make_account("lisi", ["dev"])
    _grant(live_app, "dev", [("program", True)])
    ro = _issue(login("lisi"), "ro")["secret"]
    r = live_app().post(
        "/api/tokens",
        json={"name": "rw", "can_write": True},
        headers={"Authorization": f"Bearer {ro}"},
    )
    assert r.status_code == 403
    names = [t["name"] for t in login("lisi").get("/api/tokens").json()["tokens"]]
    assert names == ["ro"]


@pytest.mark.parametrize("can_write", [False, True])
def test_a_token_can_neither_issue_nor_revoke_tokens(make_account, login, live_app, can_write):
    """token 泄露后，拿到的人不能再给自己签一枚（主人吊销了原来那枚也没用），也不能把主人的全吊销。
    admin 的可写 token 不在此列：它能走管理接口，见 ``test_who_can_hand_out_write_access``。"""
    from canon.core.db import connect, init_schema
    from canon.identity.auth import issue_api_token

    make_account("lisi", ["dev"])
    _grant(live_app, "dev", [("program", True)])
    c = connect(live_app.db)
    init_schema(c)
    leaked = issue_api_token(c, "lisi", "leaked", can_write=can_write)
    c.close()
    thief, headers = live_app(), {"Authorization": f"Bearer {leaked}"}
    before = login("lisi").get("/api/tokens").json()["tokens"]

    for r in (
        thief.post("/api/tokens", json={"name": "x"}, headers=headers),
        thief.post("/api/tokens/quickstart", headers=headers),
        thief.delete(f"/api/tokens/{before[0]['hash']}", headers=headers),
    ):
        assert r.status_code == 403 and "网页登录" in r.json()["detail"]
    listed = thief.get("/api/tokens", headers=headers)
    assert listed.status_code == 200, "只看列表照旧"
    assert [t["name"] for t in listed.json()["tokens"]] == ["leaked"]


def test_quickstart_can_issue_a_writable_token_for_a_writer(make_account, login, live_app):
    make_account("lisi", ["dev"])
    _grant(live_app, "dev", [("program", True)])
    c = login("lisi")
    r = c.post("/api/tokens/quickstart", json={"can_write": True})
    assert r.status_code == 201 and r.json()["tokens"][0]["can_write"] is True
    again = _quickstart(c)
    assert again["tokens"][0]["can_write"] is False, "不勾就是只读，轮换不继承上一枚的开关"


def test_quickstart_refuses_write_without_a_grant_and_keeps_the_old_slot(make_account, login):
    make_account("petra", ["product"])
    c = login("petra")
    first = _quickstart(c)
    r = c.post("/api/tokens/quickstart", json={"can_write": True})
    assert r.status_code == 403
    left = [t["short"] for t in c.get("/api/tokens").json()["tokens"]]
    assert left == [first["tokens"][0]["short"]], "先判后撤：没发出来就别撤旧的"


def test_the_write_flag_is_audited(make_account, login, live_app):
    from canon.core.db import connect

    make_account("lisi", ["dev"])
    _grant(live_app, "dev", [("program", True)])
    login("lisi").post("/api/tokens", json={"name": "rw", "can_write": True})
    c = connect(live_app.db)
    detail = c.execute(
        "SELECT detail FROM audit WHERE action = 'token_issue' ORDER BY id DESC"
    ).fetchone()["detail"]
    c.close()
    assert '"can_write": true' in detail


def test_admins_issue_writable_tokens_only_for_writers(make_account, login, live_app):
    make_account("boss", ["admin"])
    make_account("petra", ["product"])
    make_account("lisi", ["dev"])
    _grant(live_app, "dev", [("program", True)])
    c = login("boss")
    r = c.post("/api/admin/users/petra/tokens", json={"name": "x", "can_write": True})
    assert r.status_code == 422 and "写权限" in r.json()["detail"]
    r = c.post("/api/admin/users/lisi/tokens", json={"name": "x", "can_write": True})
    assert r.status_code == 201 and r.json()["can_write"] is True
    lisi = next(u for u in c.get("/api/admin/users").json()["users"] if u["username"] == "lisi")
    assert lisi["tokens"][0]["can_write"] is True


# ── 谁能把写权限交出去：端点 × 账号 × 凭据的穷举（安全边界） ──────────
#: 账号 → 角色。admin 天然有写权限；writer 是 dev，有 program 的写规则；nogrant 是 product，没有
ACTORS = {"admin": ("boss", ["admin"]), "writer": ("lisi", ["dev"]), "nogrant": ("petra", ["product"])}
CREDENTIALS = ("session", "rw_token", "ro_token")
ENDPOINTS = ("self_issue", "quickstart", "admin_issue", "write_scopes")


def _expected(endpoint, actor, credential):
    writable = credential != "ro_token"
    if endpoint in ("admin_issue", "write_scopes"):
        if actor != "admin":
            return 404  # 后台端点：非 admin 连「有这个端点」都问不出来
        if not writable:
            return 403
        return 201 if endpoint == "admin_issue" else 200
    return 201 if (actor != "nogrant" and credential == "session") else 403


@pytest.mark.parametrize("credential", CREDENTIALS)
@pytest.mark.parametrize("actor", sorted(ACTORS))
@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_who_can_hand_out_write_access(live_app, make_account, login, endpoint, actor, credential):
    """给自己签只认网页会话，而且自己得有写权限；只有可写请求（网页会话或可写 token）的 admin
    才能代签可写 token、改写权限规则。被拒时一枚都不发、规则一条不动。"""
    from canon.core.db import connect, init_schema
    from canon.identity.access import load_role_write_scopes
    from canon.identity.auth import issue_api_token

    name, roles = ACTORS[actor]
    make_account(name, roles)
    if name != "lisi":
        make_account("lisi", ["dev"])  # 管理员代签的对象：有写权限的人
    _grant(live_app, "dev", [("program", True)])
    c = connect(live_app.db)
    init_schema(c)
    if credential == "session":
        client, headers = login(name), {}
    else:
        token = issue_api_token(c, name, credential, can_write=(credential == "rw_token"))
        client, headers = live_app(), {"Authorization": f"Bearer {token}"}
    tokens_before = c.execute("SELECT count(*) FROM api_token WHERE revoked = 0").fetchone()[0]
    rules_before = load_role_write_scopes(c)
    c.close()

    if endpoint == "self_issue":
        r = client.post("/api/tokens", json={"name": "x", "can_write": True}, headers=headers)
    elif endpoint == "quickstart":
        r = client.post("/api/tokens/quickstart", json={"can_write": True}, headers=headers)
    elif endpoint == "admin_issue":
        r = client.post("/api/admin/users/lisi/tokens", json={"name": "x", "can_write": True}, headers=headers)
    else:
        r = client.put(
            "/api/admin/roles/dev/write-scopes",
            json={"rules": [{"prefix": "llm", "allow": True}]},
            headers=headers,
        )
    expected = _expected(endpoint, actor, credential)
    assert r.status_code == expected, (endpoint, actor, credential, r.text[:200])
    if expected >= 400:
        c = connect(live_app.db)
        init_schema(c)
        assert c.execute("SELECT count(*) FROM api_token WHERE revoked = 0").fetchone()[0] == tokens_before
        assert load_role_write_scopes(c) == rules_before, "被拒了规则一条不动"
        c.close()
