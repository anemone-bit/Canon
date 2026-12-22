"""角色的 write_rules、问答提示词里的入口名。"""

from __future__ import annotations

from canon.agent.prompt import SYSTEM


def _login(make, name, **overrides):
    client = make(**overrides)
    assert client.post("/api/session", json={"username": name, "password": "pw-123456"}).status_code == 200
    return client


def test_roles_carry_their_write_rules_in_the_request_shape(make_account, login):
    make_account("boss", ["admin"])
    c = login("boss")
    rules = [{"prefix": "program", "allow": True}, {"prefix": "program/databases", "allow": False}]
    put = c.put("/api/admin/roles/dev/write-scopes", json={"rules": rules}).json()
    assert put["write_rules"] == rules
    roles = {r["role"]: r for r in c.get("/api/admin/roles").json()["roles"]}
    assert roles["dev"]["write_rules"] == rules
    assert roles["dev"]["write_allow"] == ["program"] and roles["dev"]["write_deny"] == ["program/databases"]
    assert roles["qa"]["write_rules"] == [], "没有写规则 = 空列表"


def test_the_chat_prompt_points_at_the_feedback_button():
    assert "文档页点「反馈问题」" in SYSTEM
    assert "提交补充" not in SYSTEM
