"""管理后台的 JSON 端点。仅 admin，非 admin 一律 404。"""

import pytest

from canon.core.db import connect, init_schema

ADMIN_ENDPOINTS = [
    ("get", "/api/admin/users", None),
    ("post", "/api/admin/users", {"username": "x", "password": "pw-123456"}),
    ("put", "/api/admin/users/x/roles", {"roles": ["dev"]}),
    ("put", "/api/admin/users/x/status", {"status": "disabled"}),
    ("put", "/api/admin/users/x/password", {"password": "pw-123456"}),
    ("post", "/api/admin/users/x/tokens", {"name": "t"}),
    ("delete", "/api/admin/tokens/deadbeef", None),
    ("delete", "/api/admin/users/x/lark", None),
]


@pytest.mark.parametrize("role", ["dev", "qa", "product", "ops"])
@pytest.mark.parametrize("method,path,body", ADMIN_ENDPOINTS)
def test_non_admin_gets_404_not_403(make_account, login, role, method, path, body):
    """403 会告诉对方「这里有个后台」。"""
    make_account("u", [role])
    c = login("u")
    r = getattr(c, method)(path, **({"json": body} if body is not None else {}))
    assert r.status_code == 404, (role, method, path)


def test_signed_out_admin_api_is_401(live_app):
    assert live_app().get("/api/admin/users").status_code == 401


def test_admin_sees_users_roles_and_their_scopes(make_account, login):
    make_account("boss", ["admin"])
    make_account("petra", ["product"])
    body = login("boss").get("/api/admin/users").json()
    assert "admin" in body["roles"]
    assert body["suggested_password"]
    petra = next(u for u in body["users"] if u["username"] == "petra")
    assert "business_documentation" in petra["scopes"]
    assert "program/databases" not in petra["scopes"]


def test_creating_a_user_returns_the_password_exactly_once(make_account, login):
    make_account("boss", ["admin"])
    c = login("boss")
    r = c.post(
        "/api/admin/users",
        json={"username": "newbie", "password": "hunter2222", "roles": ["product"]},
    )
    assert r.status_code == 201
    assert r.json() == {"username": "newbie", "secret": "hunter2222", "secret_kind": "password"}
    # 再拉一次用户列表，明文不该还在任何地方
    assert "hunter2222" not in c.get("/api/admin/users").text


def test_created_user_can_log_in_with_that_password(live_app, make_account, login):
    make_account("boss", ["admin"])
    login("boss").post(
        "/api/admin/users", json={"username": "newbie", "password": "hunter2222"}
    )
    fresh = live_app()
    r = fresh.post("/api/session", json={"username": "newbie", "password": "hunter2222"})
    assert r.status_code == 200


def test_duplicate_username_is_422_not_a_crash(make_account, login):
    make_account("boss", ["admin"])
    c = login("boss")
    payload = {"username": "dup", "password": "pw-123456"}
    assert c.post("/api/admin/users", json=payload).status_code == 201
    assert c.post("/api/admin/users", json=payload).status_code == 422


def test_creating_a_user_with_an_unknown_role_is_422_and_creates_nobody(make_account, login):
    make_account("boss", ["admin"])
    c = login("boss")
    r = c.post("/api/admin/users", json={"username": "newbie", "password": "hunter2222", "roles": ["edtor"]})
    assert r.status_code == 422 and "edtor" in r.json()["detail"]
    assert "newbie" not in [u["username"] for u in c.get("/api/admin/users").json()["users"]]


def test_changing_roles_changes_what_that_user_sees(live_app, make_account, login):
    make_account("boss", ["admin"])
    make_account("u", ["product"])
    theirs = live_app()
    theirs.post("/api/session", json={"username": "u", "password": "pw-123456"})
    assert theirs.get("/api/doc/crm-库表结构").status_code == 404

    login("boss").put("/api/admin/users/u/roles", json={"roles": ["dev"]})
    assert theirs.get("/api/doc/crm-库表结构").status_code == 200


def test_disabling_kicks_the_user_out_immediately(live_app, make_account, login):
    make_account("boss", ["admin"])
    make_account("u", ["dev"])
    theirs = live_app()
    theirs.post("/api/session", json={"username": "u", "password": "pw-123456"})
    assert theirs.get("/api/stats").status_code == 200

    login("boss").put("/api/admin/users/u/status", json={"status": "disabled"})
    assert theirs.get("/api/stats").status_code == 401


def test_resetting_a_password_shows_it_once_and_logs_the_user_out(live_app, make_account, login):
    make_account("boss", ["admin"])
    make_account("u", ["dev"])
    theirs = live_app()
    theirs.post("/api/session", json={"username": "u", "password": "pw-123456"})

    r = login("boss").put("/api/admin/users/u/password", json={"password": "brand-new-1"})
    assert r.json()["secret"] == "brand-new-1"
    assert theirs.get("/api/stats").status_code == 401


def test_unknown_user_is_404_on_every_mutation(make_account, login):
    make_account("boss", ["admin"])
    c = login("boss")
    assert c.put("/api/admin/users/ghost/roles", json={"roles": []}).status_code == 404
    assert c.put("/api/admin/users/ghost/status", json={"status": "active"}).status_code == 404
    assert c.put("/api/admin/users/ghost/password", json={"password": "x"}).status_code == 404
    assert c.put("/api/admin/users/ghost/password", json={"password": "x", "unbind_lark": True}).status_code == 404
    assert c.delete("/api/admin/users/ghost/lark").status_code == 404


def _bind_lark(live_app, username, union="on_u1", name="张三", how="login"):
    from canon.identity import larkbind

    conn = connect(live_app.db)
    init_schema(conn)
    larkbind.bind(conn, username, union, lark_name=name, how=how)
    conn.close()


def _binding(live_app, username):
    from canon.identity import larkbind

    conn = connect(live_app.db)
    init_schema(conn)
    try:
        return larkbind.binding_for_user(conn, username)
    finally:
        conn.close()


def _audit_rows(live_app, action):
    import json

    conn = connect(live_app.db)
    init_schema(conn)
    try:
        rows = conn.execute("SELECT actor, detail FROM audit WHERE action = ? ORDER BY id", (action,)).fetchall()
    finally:
        conn.close()
    return [(r["actor"], json.loads(r["detail"])) for r in rows]


def test_users_payload_has_lark_and_password_flags(live_app, make_account, login):
    from canon.identity.users import create_user

    make_account("boss", ["admin"])
    make_account("petra", ["product"])
    conn = connect(live_app.db)
    init_schema(conn)
    create_user(conn, "zhangsan", None, roles=["dev"], created_by="lark")  # Lark 自助开通的：没有密码
    conn.close()
    _bind_lark(live_app, "petra", "on_u1", "张三", "login")
    _bind_lark(live_app, "zhangsan", "on_u2", "李四", "provision")

    r = login("boss").get("/api/admin/users")
    assert r.status_code == 200
    by_name = {u["username"]: u for u in r.json()["users"]}
    petra = by_name["petra"]
    assert petra["lark"]["bound"] is True and petra["lark"]["name"] == "张三" and petra["lark"]["how"] == "login"
    assert petra["lark"]["bound_at"] == _binding(live_app, "petra").bound_at
    assert set(petra["lark"]) == {"bound", "name", "bound_at", "how"}
    assert petra["has_password"] is True and by_name["boss"]["has_password"] is True
    assert by_name["boss"]["lark"] == {"bound": False, "name": None, "bound_at": None, "how": None}
    lark_made = by_name["zhangsan"]
    assert lark_made["has_password"] is False and lark_made["created_by"] == "lark"
    assert lark_made["lark"]["how"] == "provision"
    assert "on_u1" not in r.text and "on_u2" not in r.text, "union_id 不出后端"


def test_admin_unbind_and_reset_with_unbind(live_app, make_account, login):
    make_account("boss", ["admin"])
    make_account("petra", ["product"])
    _bind_lark(live_app, "petra")
    c = login("boss")

    r = c.delete("/api/admin/users/petra/lark")
    assert r.status_code == 200 and r.json() == {"username": "petra", "unbound": True}
    assert _binding(live_app, "petra") is None
    assert _audit_rows(live_app, "user_lark_unbound") == [("boss", {"username": "petra", "by": "admin"})]
    assert c.delete("/api/admin/users/petra/lark").status_code == 404, "没绑了"
    assert len(_audit_rows(live_app, "user_lark_unbound")) == 1

    # 重置密码时顺手解绑：默认不解
    _bind_lark(live_app, "petra")
    r = c.put("/api/admin/users/petra/password", json={"password": "brand-new-1"})
    body = r.json()
    assert r.status_code == 200 and body["lark_unbound"] is False
    assert body["secret"] == "brand-new-1" and body["secret_kind"] == "password" and body["username"] == "petra"
    assert set(body) == {"username", "secret", "secret_kind", "sessions_revoked", "lark_unbound"}, "只多这一个键"
    assert _binding(live_app, "petra") is not None
    assert len(_audit_rows(live_app, "user_lark_unbound")) == 1

    # 勾上：一并解绑并记审计
    theirs = live_app()
    assert theirs.post("/api/session", json={"username": "petra", "password": "brand-new-1"}).status_code == 200
    r = c.put("/api/admin/users/petra/password", json={"password": "brand-new-2", "unbind_lark": True})
    assert r.status_code == 200 and r.json()["lark_unbound"] is True
    assert _binding(live_app, "petra") is None
    assert _audit_rows(live_app, "user_lark_unbound")[-1] == ("boss", {"username": "petra", "by": "admin"})
    assert theirs.get("/api/stats").status_code == 401, "密码照样重置、人照样踢下线"
    assert [d for _, d in _audit_rows(live_app, "user_password")] == [{"username": "petra"}] * 2

    # 勾上但本来没绑：lark_unbound 为假，不记审计
    r = c.put("/api/admin/users/petra/password", json={"password": "brand-new-3", "unbind_lark": True})
    assert r.status_code == 200 and r.json()["lark_unbound"] is False
    assert len(_audit_rows(live_app, "user_lark_unbound")) == 2


def test_issuing_and_revoking_an_mcp_token(live_app, make_account, login):
    make_account("boss", ["admin"])
    make_account("u", ["product"])
    c = login("boss")
    r = c.post("/api/admin/users/u/tokens", json={"name": "laptop"})
    assert r.status_code == 201
    token = r.json()["secret"]
    assert len(token) > 20

    api = live_app()
    assert api.get("/api/stats", headers={"Authorization": f"Bearer {token}"}).status_code == 200

    listed = c.get("/api/admin/users").json()
    u = next(x for x in listed["users"] if x["username"] == "u")
    assert u["tokens"][0]["name"] == "laptop"
    assert token not in c.get("/api/admin/users").text, "明文 token 不该再出现"

    conn = connect(live_app.db)
    init_schema(conn)
    digest = conn.execute("SELECT token_hash FROM api_token").fetchone()["token_hash"]
    conn.close()
    assert c.delete(f"/api/admin/tokens/{digest}").status_code == 204
    assert api.get("/api/stats", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_admin_actions_are_audited(live_app, make_account, login):
    from canon.core.audit import recent

    make_account("boss", ["admin"])
    c = login("boss")
    c.post("/api/admin/users", json={"username": "n", "password": "pw-123456"})
    c.put("/api/admin/users/n/roles", json={"roles": ["dev"]})
    conn = connect(live_app.db)
    init_schema(conn)
    actions = [r["action"] for r in recent(conn)]
    conn.close()
    assert "user_create" in actions and "user_roles" in actions


# ── CLI ─────────────────────────────────────────────────────────


def test_cli_can_bootstrap_the_first_admin(tmp_path, mini_kb, capsys):
    """第一个管理员必须能在没有 web 的情况下建出来。"""
    from fastapi.testclient import TestClient

    from canon.cli import main
    from canon.core.config import Settings
    from canon.web.app import create_app

    db = tmp_path / "boot.db"
    args = ["--kb-root", str(mini_kb), "--db", str(db)]
    assert main([*args, "user", "add", "henry", "--role", "admin"]) == 0
    out = capsys.readouterr().out
    password = out.strip().rsplit("：", 1)[1]

    assert main([*args, "user", "list"]) == 0
    assert "henry" in capsys.readouterr().out

    app = create_app(Settings(kb_root=mini_kb, db_path=db))
    with TestClient(app, follow_redirects=False) as client:
        r = client.post("/api/session", json={"username": "henry", "password": password})
        assert r.status_code == 200


def test_cli_role_disable_and_token(tmp_path, mini_kb, capsys):
    from canon.cli import main

    db = tmp_path / "c.db"
    args = ["--kb-root", str(mini_kb), "--db", str(db)]
    main([*args, "user", "add", "u", "--password", "pw-123456", "--role", "dev"])
    capsys.readouterr()

    main([*args, "user", "role", "u", "--role", "product"])
    main([*args, "user", "list"])
    assert "product" in capsys.readouterr().out

    main([*args, "user", "token", "u", "--name", "mcp"])
    assert "只显示这一次" in capsys.readouterr().out

    main([*args, "user", "token", "u", "--list"])
    assert "mcp" in capsys.readouterr().out

    main([*args, "user", "disable", "u"])
    capsys.readouterr()
    main([*args, "user", "list"])
    assert "已停用" in capsys.readouterr().out


# ── 角色 → 可见 zone（运行期硬墙） ────────────────────────────────
@pytest.mark.parametrize("role", ["dev", "qa", "product", "ops"])
def test_role_scope_editing_is_admin_only(make_account, login, role):
    make_account("u", [role])
    c = login("u")
    assert c.get("/api/admin/roles").status_code == 404
    assert c.get("/api/admin/scopes/tree").status_code == 404
    assert c.put("/api/admin/roles/product/scopes", json={"allow": []}).status_code == 404


def test_roles_overview_lists_every_role_with_its_scopes(make_account, login):
    make_account("boss", ["admin"])
    make_account("petra", ["product"])
    body = login("boss").get("/api/admin/roles").json()
    assert [r["role"] for r in body["roles"]] == ["admin", "dev", "qa", "product", "ops"]
    product = next(r for r in body["roles"] if r["role"] == "product")
    assert "business_documentation" in product["allow"]
    assert "program" not in product["allow"]
    assert product["users"] == 1
    assert product["doc_count"] > 0, "界面要能显示这个角色最终看得到多少篇"
    assert "always_granted" not in body
    assert body["reserved"] == {"all": "*", "root": "."}
    admin_row = next(r for r in body["roles"] if r["role"] == "admin")
    assert admin_row["unrestricted"] is True


def test_scopes_tree_carries_tier_counts_and_the_deciding_rule(make_account, login):
    make_account("boss", ["admin"])
    body = login("boss").get("/api/admin/scopes/tree", params={"role": "product"}).json()
    by_dir = {d["dir"]: d for d in body["dirs"]}
    biz = by_dir["business_documentation/platform/crm"]
    assert biz["tier"] == "L0" and biz["docs"] >= 1
    assert biz["visible"] is True
    assert biz["rule"] == {"prefix": "business_documentation", "allow": True}
    assert biz["inherited"] is True, "继承自父目录要标出来，别让人以为规则写在这一层"
    db = by_dir["program/databases"]
    assert db["tier"] == "L1" and db["visible"] is False and db["rule"] is None


def test_scopes_explain_answers_why_someone_cannot_see_a_directory(make_account, login):
    make_account("boss", ["admin"])
    c = login("boss")
    c.put(
        "/api/admin/roles/product/scopes",
        json={"allow": ["program"], "deny": ["program/databases"]},
    )
    hit = c.get(
        "/api/admin/scopes/explain",
        params={"role": "product", "dir": "program/databases"},
    ).json()
    assert hit["visible"] is False
    assert hit["rule"] == {"prefix": "program/databases", "allow": False}
    assert "扣掉" in hit["why"]
    ok = c.get(
        "/api/admin/scopes/explain", params={"role": "product", "dir": "program/apis/crm"}
    ).json()
    assert ok["visible"] is True and ok["rule"]["prefix"] == "program"


def test_granting_a_directory_takes_effect_on_a_live_session(live_app, make_account, login):
    """改的是运行期硬墙，不必让人重新登录。"""
    make_account("boss", ["admin"])
    make_account("petra", ["product"])
    theirs = live_app()
    theirs.post("/api/session", json={"username": "petra", "password": "pw-123456"})
    assert theirs.get("/api/doc/crm-库表结构").status_code == 404

    r = login("boss").put(
        "/api/admin/roles/product/scopes",
        json={"allow": ["business_documentation", "program/databases"]},
    )
    assert r.status_code == 200
    assert theirs.get("/api/doc/crm-库表结构").status_code == 200
    # 收窄同样立刻生效
    login("boss").put(
        "/api/admin/roles/product/scopes", json={"allow": ["business_documentation"]}
    )
    assert theirs.get("/api/doc/crm-库表结构").status_code == 404


def test_clearing_a_roles_rules_really_clears_them(make_account, login):
    """private 不再被强塞回去（私有区已移除）：清空就是清空。"""
    make_account("boss", ["admin"])
    r = login("boss").put("/api/admin/roles/ops/scopes", json={"allow": []})
    assert r.json()["allow"] == []
    assert r.json()["doc_count"] == 0


def test_a_typo_in_a_prefix_just_matches_nothing_and_shows_zero_docs(make_account, login):
    """目录前缀不是枚举，拼错了拦不住——所以界面必须显示"这条规则罩住几篇"。"""
    make_account("boss", ["admin"])
    r = login("boss").put(
        "/api/admin/roles/ops/scopes", json={"allow": ["program/apis-typo"]}
    )
    assert r.status_code == 200
    assert r.json()["doc_count"] == 0


def test_unknown_role_is_404(make_account, login):
    make_account("boss", ["admin"])
    assert (
        login("boss").put("/api/admin/roles/ceo/scopes", json={"allow": []}).status_code == 404
    )


def test_role_scope_changes_are_audited(live_app, make_account, login):
    from canon.core.audit import recent

    make_account("boss", ["admin"])
    login("boss").put("/api/admin/roles/ops/scopes", json={"allow": ["llm"]})
    conn = connect(live_app.db)
    init_schema(conn)
    entry = next(r for r in recent(conn) if r["action"] == "role_scopes")
    conn.close()
    assert "ops" in entry["detail"]


def test_cli_can_read_and_set_role_scopes(tmp_path, mini_kb, capsys):
    """页面上把 admin 的规则删光之后，得有条命令能改回来。"""
    from canon.cli import main

    db = tmp_path / "r.db"
    args = ["--kb-root", str(mini_kb), "--db", str(db)]
    assert main([*args, "role", "list"]) == 0
    assert "product" in capsys.readouterr().out

    assert main([*args, "role", "set", "ops", "--dir", "llm"]) == 0
    assert "llm" in capsys.readouterr().out

    # deny 也要能从命令行给，显示成 -前缀
    assert main([*args, "role", "set", "ops", "--dir", "program", "--deny", "program/databases"]) == 0
    out = capsys.readouterr().out
    assert "-program/databases" in out

    assert main([*args, "role", "reset"]) == 0
    assert main([*args, "role", "list"]) == 0
    assert "business_documentation" in capsys.readouterr().out


# ── 新建 / 删除角色 ─────────────────────────────────────────────


def test_creating_a_role_grants_it_immediately(live_app, make_account, login):
    make_account("boss", ["admin"])
    c = login("boss")
    r = c.post(
        "/api/admin/roles",
        json={"role": "analyst", "label": "数据分析", "allow": ["llm", "requirements"]},
    )
    assert r.status_code == 201
    assert set(r.json()["allow"]) == {"llm", "requirements"}

    # 新角色马上能挂到人身上，并决定他看得见什么
    c.post("/api/admin/users", json={"username": "amy", "password": "pw-123456", "roles": ["analyst"]})
    theirs = live_app()
    theirs.post("/api/session", json={"username": "amy", "password": "pw-123456"})
    scopes = {s["prefix"] for s in theirs.get("/api/session").json()["scopes"]}
    assert scopes == {"llm", "requirements"}
    assert theirs.get("/api/doc/crm-库表结构").status_code == 404


def test_new_roles_do_not_get_admin_powers(live_app, make_account, login):
    """admin 是唯一带特权语义的角色——别给权限提升留口子。"""
    make_account("boss", ["admin"])
    c = login("boss")
    c.post("/api/admin/roles", json={"role": "superuser", "allow": ["llm"]})
    c.post(
        "/api/admin/users",
        json={"username": "sneaky", "password": "pw-123456", "roles": ["superuser"]},
    )
    theirs = live_app()
    theirs.post("/api/session", json={"username": "sneaky", "password": "pw-123456"})
    assert theirs.get("/api/session").json()["is_admin"] is False
    assert theirs.get("/api/admin/users").status_code == 404


@pytest.mark.parametrize("bad", ["Admin", "有中文", "with space", "9lead", "x" * 33, ""])
def test_bad_role_names_are_refused(make_account, login, bad):
    make_account("boss", ["admin"])
    r = login("boss").post("/api/admin/roles", json={"role": bad, "allow": []})
    assert r.status_code == 422


def test_duplicate_role_is_refused(make_account, login):
    make_account("boss", ["admin"])
    c = login("boss")
    assert c.post("/api/admin/roles", json={"role": "dev", "allow": []}).status_code == 422


def test_a_bad_role_name_is_refused_and_leaves_nothing_behind(make_account, login):
    make_account("boss", ["admin"])
    r = login("boss").post("/api/admin/roles", json={"role": "Analyst 1", "allow": ["llm"]})
    assert r.status_code == 422
    # 拒收就不该留下半个角色
    roles = [x["role"] for x in login("boss").get("/api/admin/roles").json()["roles"]]
    assert "Analyst 1" not in roles


def test_admin_role_cannot_be_deleted(make_account, login):
    make_account("boss", ["admin"])
    r = login("boss").delete("/api/admin/roles/admin")
    assert r.status_code == 409
    assert "admin" in r.json()["detail"]


def test_a_role_in_use_cannot_be_deleted(make_account, login):
    """静默把一批人的可见范围抽走，事后没人查得出来。"""
    make_account("boss", ["admin"])
    make_account("petra", ["product"])
    r = login("boss").delete("/api/admin/roles/product")
    assert r.status_code == 409
    assert "1 个账号" in r.json()["detail"]


def test_deleting_a_missing_role_is_404(make_account, login):
    make_account("boss", ["admin"])
    assert login("boss").delete("/api/admin/roles/ghost").status_code == 404


@pytest.mark.parametrize("role", ["dev", "qa", "product", "ops"])
def test_role_creation_is_admin_only(make_account, login, role):
    make_account("u", [role])
    c = login("u")
    assert c.post("/api/admin/roles", json={"role": "x", "allow": []}).status_code == 404
    assert c.delete("/api/admin/roles/dev").status_code == 404


def test_role_lifecycle_is_audited(live_app, make_account, login):
    from canon.core.audit import recent

    make_account("boss", ["admin"])
    c = login("boss")
    c.post("/api/admin/roles", json={"role": "analyst", "allow": ["llm"]})
    c.delete("/api/admin/roles/analyst")
    conn = connect(live_app.db)
    init_schema(conn)
    actions = [r["action"] for r in recent(conn)]
    conn.close()
    assert "role_create" in actions and "role_delete" in actions


def test_assigning_an_unknown_role_is_refused(make_account, login):
    """拼错一个字既不报错也不生效，那种问题最难查。"""
    make_account("boss", ["admin"])
    make_account("u", ["dev"])
    r = login("boss").put("/api/admin/users/u/roles", json={"roles": ["dvv"]})
    assert r.status_code == 422


def test_cli_can_add_and_remove_roles(tmp_path, mini_kb, capsys):
    from canon.cli import main

    db = tmp_path / "role.db"
    args = ["--kb-root", str(mini_kb), "--db", str(db)]
    assert main([*args, "role", "add", "analyst", "--dir", "llm"]) == 0
    assert "analyst" in capsys.readouterr().out

    assert main([*args, "role", "add", "analyst"]) == 1
    capsys.readouterr()
    assert main([*args, "role", "rm", "admin"]) == 1
    capsys.readouterr()

    main([*args, "user", "add", "amy", "--password", "pw-123456", "--role", "analyst"])
    capsys.readouterr()
    assert main([*args, "role", "rm", "analyst"]) == 1, "还有人在用，不该删得掉"
    capsys.readouterr()

    main([*args, "user", "role", "amy"])
    capsys.readouterr()
    assert main([*args, "role", "rm", "analyst"]) == 0


# ── 只读 token 碰不了管理后台的任何改动 ──────────
#
# 「只读」token 能建 admin、改可见范围，token 分级就白分了。网页会话不受影响。

#: /api/admin 下**每一个**改动类端点：(方法, 路径模板, 模板参数, 请求体, 可写凭据下的成功码)。
#: 模板参数里的 None = 运行时填 x 那枚 token 的 hash。新加后台改动端点：挂 AdminWriteDep，再在这里加一行
#: ——test_every_admin_mutation_is_listed_and_guarded 兜底。
ADMIN_MUTATIONS = [
    ("post", "/api/admin/users", {}, {"username": "newbie", "password": "pw-123456"}, 201),
    ("put", "/api/admin/users/{username}/roles", {"username": "x"}, {"roles": ["qa"]}, 200),
    ("put", "/api/admin/users/{username}/status", {"username": "x"}, {"status": "disabled"}, 200),
    ("put", "/api/admin/users/{username}/password", {"username": "x"}, {"password": "brand-new-1"}, 200),
    ("post", "/api/admin/users/{username}/tokens", {"username": "x"}, {"name": "t"}, 201),
    ("delete", "/api/admin/tokens/{token_hash}", {"token_hash": None}, None, 204),
    # 解绑 Lark：夹具里 x 绑了一个 Lark，可写凭据下是 200
    ("delete", "/api/admin/users/{username}/lark", {"username": "x"}, None, 200),
    ("post", "/api/admin/roles", {}, {"role": "auditor", "allow": ["llm"]}, 201),
    ("delete", "/api/admin/roles/{role}", {"role": "analyst"}, None, 204),
    ("put", "/api/admin/roles/{role}/scopes", {"role": "ops"}, {"allow": ["llm"]}, 200),
    ("put", "/api/admin/roles/{role}/write-scopes", {"role": "dev"}, {"rules": [{"prefix": "program", "allow": True}]}, 200),
    # 发 Lark 测试消息：只认网页会话，所以可写 token 照样 403（带着「要网页登录」的理由，见 tests/test_web_notify.py）
    ("post", "/api/admin/notify/test", {}, None, 403),
    # 系统设置的三个改动类端点：同样只认网页会话，可写 token 是 403
    ("put", "/api/admin/settings/{group}", {"group": "misc"}, {"values": {"triage_enabled": True}}, 403),
    ("delete", "/api/admin/settings/{group}", {"group": "misc"}, None, 403),
    ("post", "/api/admin/settings/{group}/test", {"group": "llm"}, {}, 403),
    # 机器人的四个改动类端点：同样只认网页会话，可写 token 是 403（门比「机器人存不存在」先到，所以不用先建机器人）
    ("post", "/api/admin/bots", {}, {"name": "客服助手", "platform": "lark", "app_id": "cli_test0001", "app_secret": "SECRET0001", "roles": ["dev"]}, 403),
    ("put", "/api/admin/bots/{bot_id}", {"bot_id": 1}, {"enabled": False}, 403),
    ("delete", "/api/admin/bots/{bot_id}", {"bot_id": 1}, None, 403),
    ("post", "/api/admin/bots/{bot_id}/reconnect", {"bot_id": 1}, None, 403),
    # 群名单的开通与移除：同样只认网页会话
    ("put", "/api/admin/bots/{bot_id}/chats/{chat_id}", {"bot_id": 1, "chat_id": "oc_g"}, None, 403),
    ("delete", "/api/admin/bots/{bot_id}/chats/{chat_id}", {"bot_id": 1, "chat_id": "oc_g"}, None, 403),
    # 知识缺口的四个写动作：夹具里预先有一行 kb_gap（id 1）和一条能看见的 missing 贡献（id 1）
    ("post", "/api/admin/gaps/{gap_id}/dismiss", {"gap_id": 1}, {"note": "别的系统的词"}, 200),
    ("post", "/api/admin/gaps/{gap_id}/track", {"gap_id": 1}, {"contribution_id": 1}, 200),
    ("delete", "/api/admin/gaps/{gap_id}", {"gap_id": 1}, None, 204),
    ("post", "/api/admin/gaps/clear-resolved", {}, None, 200),
]


def _admin_state(conn) -> dict[str, list[tuple]]:
    """管理后台改得到的全部东西。token 不比 last_used：拿 token 发请求本身就会刷新它。"""
    queries = {
        "user": "SELECT username, display_name, password_hash, status FROM user ORDER BY username",
        "user_role": "SELECT username, role FROM user_role ORDER BY username, role",
        "user_lark": "SELECT username, union_id, bound_how FROM user_lark ORDER BY username",
        "role": "SELECT name, label FROM role ORDER BY name",
        "role_scope": "SELECT role, prefix, allow FROM role_scope ORDER BY role, prefix",
        "role_write_scope": "SELECT role, prefix, allow FROM role_write_scope ORDER BY role, prefix",
        "api_token": "SELECT token_hash, username, name, revoked, can_write FROM api_token ORDER BY token_hash",
        "session": "SELECT token_hash, username FROM session ORDER BY token_hash",
        "kb_gap": "SELECT id, kind, text, n, status, contribution_id, note, handled_by FROM kb_gap ORDER BY id",
        "app_setting": "SELECT group_key, data, secrets, updated_by FROM app_setting ORDER BY group_key",
        "bot": "SELECT id, name, platform, app_id, secret_enc, roles, enabled, group_enabled, link_sources, updated_by FROM bot ORDER BY id",
    }
    return {name: [tuple(r) for r in conn.execute(sql)] for name, sql in queries.items()}


@pytest.mark.parametrize("method,path,params,body,ok", ADMIN_MUTATIONS)
def test_a_read_only_admin_token_cannot_change_anything_in_the_admin_backend(
    live_app, make_account, method, path, params, body, ok
):
    """只读 token 的 admin：每个改动类端点都 403、库里一个字节不动；同一个 admin 的可写 token 照常；
    非 admin 拿可写 token 仍是 404（守卫先过 require_admin，不暴露后台）。"""
    from canon.identity import larkbind
    from canon.identity.access import create_role
    from canon.identity.auth import issue_api_token, list_api_tokens

    make_account("boss", ["admin"])
    make_account("x", ["dev"])
    make_account("u", ["dev"])
    conn = connect(live_app.db)
    init_schema(conn)
    create_role(conn, "analyst", created_by="test")  # 没人用的角色，删角色那一行删它
    larkbind.bind(conn, "x", "on_x", lark_name="小叉", how="login")  # 解绑 Lark 那一行解它
    # 知识缺口那四行要有东西可动：一行 kb_gap、一条 boss 看得见的 missing 贡献（同一批 id 都是 1）
    conn.execute(
        "INSERT INTO kb_gap (id, kind, text, n, days, channels, first_at, last_at) "
        "VALUES (1, 'query', 'seed-gap', 2, 2, '网页', '2026-11-01T09:00:00+08:00', '2026-11-02T09:00:00+08:00')"
    )
    conn.execute(
        "INSERT INTO contribution (id, created_at, updated_at, author, channel, type, target_dir, description) "
        "VALUES (1, '2026-11-01T09:00:00+08:00', '2026-11-01T09:00:00+08:00', 'x', 'web', 'missing', '.', 'seed')"
    )
    issue_api_token(conn, "x", "x-laptop")
    x_token = list_api_tokens(conn, "x")[0]["token_hash"]
    ro = issue_api_token(conn, "boss", "ro")
    rw = issue_api_token(conn, "boss", "rw", can_write=True)
    u_rw = issue_api_token(conn, "u", "u-rw", can_write=True)
    before = _admin_state(conn)
    conn.close()
    url = path.format(**{k: (x_token if v is None else v) for k, v in params.items()})

    def call(token):
        kwargs = {"headers": {"Authorization": f"Bearer {token}"}}
        if body is not None:
            kwargs["json"] = body
        return getattr(live_app(), method)(url, **kwargs)

    r = call(ro)
    assert r.status_code == 403 and "只读" in r.json()["detail"], (method, path, r.text[:200])
    conn = connect(live_app.db)
    init_schema(conn)
    assert _admin_state(conn) == before, f"{method} {path}：被拒了库却动了"
    conn.close()
    assert call(u_rw).status_code == 404, "非 admin 拿可写 token 仍然 404"
    assert call(rw).status_code == ok, (method, path)


def _flat_routes(routes, prefix=""):
    """FastAPI 0.141 起 include_router 不再把路由摊平进 app.routes（那里是 _IncludedRouter）：递归展开。
    旧版本没有 original_router、直接就是路由本身——两种都认。"""
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _flat_routes(inner.routes, prefix + route.include_context.prefix)
        else:
            yield prefix, route


def _admin_mutation_problems(app, listed) -> list[str]:
    """/api/admin 下的非 GET 路由：没挂 require_admin_write 的、不在清单里的、清单里有却没有这个路由的。"""
    from canon.web.deps import require_admin_write

    problems, found = [], set()
    for prefix, route in _flat_routes(app.routes):
        path = prefix + getattr(route, "path", "")
        methods = {m for m in (getattr(route, "methods", None) or ()) if m not in ("GET", "HEAD")}
        if not path.startswith("/api/admin/") or not methods:
            continue
        if not any(d.call is require_admin_write for d in route.dependant.dependencies):
            problems.append(f"{path} 没挂 AdminWriteDep")
        found |= {(m.lower(), path) for m in methods}
    wanted = {(m, p) for m, p, *_ in listed}
    problems += [f"{m} {p} 不在 ADMIN_MUTATIONS 里" for m, p in sorted(found - wanted)]
    # 这一条也挡住「路由一条都没找到」：清单不空、found 为空 → 每一行都报
    problems += [f"ADMIN_MUTATIONS 里的 {m} {p} 没有这个路由" for m, p in sorted(wanted - found)]
    return problems


def test_every_admin_mutation_is_listed_and_guarded(live_app):
    """兜底：/api/admin 下每个非 GET 路由都在 ADMIN_MUTATIONS 里，且挂着同一个守卫 require_admin_write。"""
    assert _admin_mutation_problems(live_app().app, ADMIN_MUTATIONS) == []


def test_the_guard_check_catches_unguarded_unlisted_and_stale_routes():
    """反例：兜底检查自己要真能抓到问题——它在 FastAPI 换了路由结构后曾经什么都没查。
    含一个带 include 前缀的嵌套 router，证明递归展开时前缀拼得上。"""
    from fastapi import APIRouter, FastAPI

    from canon.web.deps import AdminDep, AdminWriteDep

    router = APIRouter(prefix="/api/admin")

    @router.post("/guarded")
    def guarded(viewer: AdminWriteDep) -> dict:
        return {}

    @router.delete("/unguarded")
    def unguarded(viewer: AdminDep) -> None:
        return None

    @router.get("/read")
    def read(viewer: AdminDep) -> dict:
        return {}

    nested = APIRouter()

    @nested.put("/nested")
    def nested_put(viewer: AdminDep) -> dict:
        return {}

    app = FastAPI()
    app.include_router(router)
    app.include_router(nested, prefix="/api/admin")
    listed = [("post", "/api/admin/guarded", {}, None, 200), ("put", "/api/admin/gone", {}, None, 200)]
    assert _admin_mutation_problems(app, listed) == [
        "/api/admin/unguarded 没挂 AdminWriteDep",
        "/api/admin/nested 没挂 AdminWriteDep",
        "delete /api/admin/unguarded 不在 ADMIN_MUTATIONS 里",
        "put /api/admin/nested 不在 ADMIN_MUTATIONS 里",
        "ADMIN_MUTATIONS 里的 put /api/admin/gone 没有这个路由",
    ]
    fixed = [("post", "/api/admin/guarded", {}, None, 200)]
    good = FastAPI()
    only = APIRouter(prefix="/api/admin")
    only.post("/guarded")(guarded)
    good.include_router(only)
    assert _admin_mutation_problems(good, fixed) == [], "挂了守卫、进了清单的不报"


# ── 角色 → 可写目录 ────────────────────────────────
@pytest.mark.parametrize("role", ["dev", "qa", "product", "ops"])
def test_write_scope_editing_is_admin_only(make_account, login, role):
    make_account("u", [role])
    c = login("u")
    assert c.put("/api/admin/roles/dev/write-scopes", json={"rules": []}).status_code == 404
    assert (
        c.get("/api/admin/scopes/tree", params={"role": "dev", "kind": "write"}).status_code == 404
    )


def test_roles_start_without_write_rules_and_admin_writes_what_it_sees(make_account, login):
    make_account("boss", ["admin"])
    roles = {r["role"]: r for r in login("boss").get("/api/admin/roles").json()["roles"]}
    assert roles["dev"]["write_allow"] == [] and roles["dev"]["write_deny"] == []
    assert roles["dev"]["write_dir_count"] == 0, "非 admin 默认没有任何写权限"
    assert roles["admin"]["write_dir_count"] == 8, (
        "mini_kb 的 9 个目录里 admin 能写 8 个：sensitive/ 路径闸门永远拦着"
    )


def test_setting_write_rules_reports_how_many_directories_they_cover(make_account, login):
    make_account("boss", ["admin"])
    r = login("boss").put(
        "/api/admin/roles/dev/write-scopes",
        json={
            "rules": [
                {"prefix": "program", "allow": True},
                {"prefix": "program/databases", "allow": False},
            ]
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["role"] == "dev"
    assert body["write_allow"] == ["program"] and body["write_deny"] == ["program/databases"]
    assert body["write_dir_count"] == 2, "program/apis/crm 与 program/pages"


def test_write_rules_outside_what_the_role_sees_cover_nothing(make_account, login):
    """能写 = 看得见 ∩ 写规则：产品看不见 program/apis，给它写 program/apis 也罩不住一个目录。"""
    make_account("boss", ["admin"])
    r = login("boss").put(
        "/api/admin/roles/product/write-scopes",
        json={"rules": [{"prefix": "program/apis", "allow": True}]},
    )
    assert r.json()["write_dir_count"] == 0


def test_a_read_only_admin_token_cannot_change_write_scopes(live_app, make_account):
    """改写权限规则就是在交出写权限：只读 token 的 admin 也不行。"""
    from canon.identity.access import load_role_write_scopes
    from canon.identity.auth import issue_api_token

    make_account("boss", ["admin"])
    conn = connect(live_app.db)
    init_schema(conn)
    ro = issue_api_token(conn, "boss", "ro")
    rw = issue_api_token(conn, "boss", "rw", can_write=True)
    conn.close()
    body = {"rules": [{"prefix": "program", "allow": True}]}
    r = live_app().put("/api/admin/roles/dev/write-scopes", json=body, headers={"Authorization": f"Bearer {ro}"})
    assert r.status_code == 403 and "只读" in r.json()["detail"]
    conn = connect(live_app.db)
    init_schema(conn)
    assert load_role_write_scopes(conn) == {}, "被拒了规则一条不动"
    conn.close()
    ok = live_app().put("/api/admin/roles/dev/write-scopes", json=body, headers={"Authorization": f"Bearer {rw}"})
    assert ok.status_code == 200


def test_the_write_tree_lists_only_what_the_role_can_see(make_account, login):
    make_account("boss", ["admin"])
    c = login("boss")
    c.put(
        "/api/admin/roles/product/write-scopes",
        json={"rules": [{"prefix": "business_documentation", "allow": True}]},
    )
    body = c.get("/api/admin/scopes/tree", params={"role": "product", "kind": "write"}).json()
    assert body["kind"] == "write"
    by_dir = {d["dir"]: d for d in body["dirs"]}
    assert "program/apis/crm" not in by_dir, "看不见的目录不出现在可写树里，界面上就造不出无效规则"
    biz = by_dir["business_documentation/platform/crm"]
    assert biz["writable"] is True and biz["inherited"] is True
    assert biz["rule"] == {"prefix": "business_documentation", "allow": True}
    prd = by_dir["requirements/PRD"]
    assert prd["writable"] is False and prd["rule"] is None


def test_the_admin_write_tree_is_all_writable_except_what_the_path_gate_blocks(make_account, login):
    make_account("boss", ["admin"])
    body = login("boss").get("/api/admin/scopes/tree", params={"role": "admin", "kind": "write"}).json()
    by_dir = {d["dir"]: d for d in body["dirs"]}
    assert by_dir["sensitive"]["writable"] is False, "sensitive/ 不入库，任何人都写不进去"
    assert all(d["writable"] for name, d in by_dir.items() if name != "sensitive")


def test_the_tree_needs_a_role_for_write_and_a_known_kind(make_account, login):
    make_account("boss", ["admin"])
    c = login("boss")
    assert c.get("/api/admin/scopes/tree", params={"kind": "write"}).status_code == 422
    assert c.get("/api/admin/scopes/tree", params={"role": "dev", "kind": "delete"}).status_code == 422
    assert c.get("/api/admin/scopes/tree", params={"role": "product"}).json()["kind"] == "read"


def test_write_rules_on_an_unknown_role_are_404(make_account, login):
    make_account("boss", ["admin"])
    r = login("boss").put("/api/admin/roles/ceo/write-scopes", json={"rules": []})
    assert r.status_code == 404


def test_write_rule_changes_are_audited_and_take_effect(live_app, make_account, login):
    from canon.core.audit import recent
    from canon.identity.access import viewer_from_db

    make_account("boss", ["admin"])
    make_account("lisi", ["dev"])
    login("boss").put(
        "/api/admin/roles/dev/write-scopes",
        json={"rules": [{"prefix": "program/apis", "allow": True}]},
    )
    conn = connect(live_app.db)
    init_schema(conn)
    entry = next(r for r in recent(conn) if r["action"] == "role_write_scope_set")
    viewer = viewer_from_db(conn, "lisi", write_allowed=True)
    conn.close()
    assert "program/apis" in entry["detail"]
    assert viewer.can_write_dir("program/apis/crm") is True
    assert viewer.can_write_dir("program/databases") is False


def test_cli_can_set_and_list_write_rules(tmp_path, mini_kb, capsys):
    from canon.cli import main

    db = tmp_path / "w.db"
    args = ["--kb-root", str(mini_kb), "--db", str(db)]
    assert main([*args, "role", "write-set", "dev", "--dir", "program", "--deny", "program/databases"]) == 0
    out = capsys.readouterr().out
    assert "dev 可写" in out and "-program/databases" in out
    assert main([*args, "role", "list"]) == 0
    listing = capsys.readouterr().out
    assert "可写：program -program/databases" in listing
    assert "可写：（无）" in listing, "没给写规则的角色也要写明"
    assert main([*args, "role", "write-set", "ceo", "--dir", "x"]) == 1
    assert "未知角色" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["bot:x", "Bot:客服助手"])
def test_a_username_with_the_bot_prefix_is_422(make_account, login, name):
    """``bot:`` 前缀留给机器人署名；``create`` 本来就把 ValueError 映射成 422。"""
    make_account("boss", ["admin"])
    c = login("boss")
    r = c.post("/api/admin/users", json={"username": name, "password": "pw-123456"})
    assert r.status_code == 422
    assert "bot:" in r.json()["detail"]
    names = [u["username"] for u in c.get("/api/admin/users").json()["users"]]
    assert name not in names


def test_a_role_held_by_a_bot_is_409_and_names_the_bot(live_app, make_account, login, tmp_path):
    from larkbot_helpers import base, ensure_role, make_bot

    make_account("boss", ["admin"])
    conn = connect(live_app.db)
    init_schema(conn)
    ensure_role(conn, "support", ["support"])
    make_bot(conn, base(tmp_path))
    conn.close()

    c = login("boss")
    r = c.delete("/api/admin/roles/support")
    assert r.status_code == 409
    assert "客服助手" in r.json()["detail"]
    roles = [x["role"] for x in c.get("/api/admin/roles").json()["roles"]]
    assert "support" in roles, "被拦下的角色还在"
