# ruff: noqa: F403, F405
"""系统设置的写侧：校验、沿用、去向、保存、恢复。"""

import json

import pytest
from settings_helpers import *  # noqa: F403 —— 常量与 base / put

from canon.core import appconfig, secretbox
from canon.core.config import LarkSettings


def audits(conn, action):
    return [json.loads(r["detail"]) for r in conn.execute("SELECT detail FROM audit WHERE action = ? ORDER BY id", (action,))]


def do(conn, b, group, values, secrets=None, actor="henry"):
    return appconfig.save(conn, b, appconfig.plan_save(conn, b, group, values, secrets), actor=actor)


def test_changing_only_the_model_keeps_the_env_key(conn, tmp_path):
    b = base(tmp_path, llm=ENV_LLM)
    change = appconfig.plan_save(conn, b, "llm", {**LLM_VALUES, "model": "deepseek-reasoner"}, {})
    assert (change.source_before, change.secrets_copied, change.noop) == ("env", ("api_key",), False)
    assert change.changed == ({"field": "model", "old": "deepseek-chat", "new": "deepseek-reasoner"},)
    assert conn.execute("SELECT count(*) FROM app_setting").fetchone()[0] == 0, "plan_save 不写库"
    v = appconfig.save(conn, b, change, actor="henry")
    assert (v.source, v.updated_by, v.secrets) == ("db", "henry", {"api_key": True})
    e = appconfig.effective(conn, b)
    assert (e.llm.api_key, e.llm.model, e.llm.provider) == (ENV_KEY, "deepseek-reasoner", "openai")
    assert "ENVKEYSENTINEL" not in conn.execute("SELECT data || secrets FROM app_setting").fetchone()[0]


def test_saving_an_env_group_unchanged_is_a_takeover(conn, tmp_path):
    """D-AS16。provider 的别名、地址结尾的 / 都不算「变了」。"""
    b = base(tmp_path, llm=ENV_LLM)
    change = appconfig.plan_save(conn, b, "llm", LLM_VALUES, None)
    assert (change.changed, change.noop) == ((), False)
    appconfig.save(conn, b, change, actor="henry")
    assert appconfig.view(conn, b, "llm").source == "db"
    assert audits(conn, "settings_update") == [{"group": "llm", "from": "env", "changed": [], "secrets_replaced": [],
                                                 "secrets_cleared": [], "secrets_copied": ["api_key"]}]


def test_saving_a_backend_group_unchanged_writes_nothing(conn, tmp_path):
    b = base(tmp_path, llm=ENV_LLM)
    first = do(conn, b, "llm", LLM_VALUES)
    again = appconfig.plan_save(conn, b, "llm", LLM_VALUES, {"api_key": None})
    assert again.noop is True
    assert appconfig.save(conn, b, again, actor="other").updated_at == first.updated_at
    assert len(audits(conn, "settings_update")) == 1 and appconfig.view(conn, b, "llm").updated_by == "henry"


def test_three_ways_to_write_a_secret(conn, tmp_path):
    b = base(tmp_path, llm=ENV_LLM)
    do(conn, b, "llm", LLM_VALUES, {"api_key": NEW_KEY})
    assert appconfig.effective(conn, b).llm.api_key == NEW_KEY
    assert audits(conn, "settings_update")[-1]["secrets_replaced"] == ["api_key"]
    do(conn, b, "llm", {**LLM_VALUES, "max_steps": 30})                       # 不带 = 沿用
    assert appconfig.effective(conn, b).llm.api_key == NEW_KEY
    do(conn, b, "llm", {**LLM_VALUES, "max_steps": 30}, {"api_key": ""})      # 空串 = 清掉
    assert appconfig.effective(conn, b).llm is None
    assert audits(conn, "settings_update")[-1]["secrets_cleared"] == ["api_key"]


@pytest.mark.parametrize("group,values,secret", [
    ("llm", {**LLM_VALUES, "base_url": "https://evil.example/v1"}, "api_key"),
    ("llm", {**LLM_VALUES, "provider": "anthropic"}, "api_key")])
def test_a_changed_destination_needs_the_secret_again(conn, tmp_path, group, values, secret):
    b = base(tmp_path, llm=ENV_LLM, lark=ENV_LARK)
    with pytest.raises(appconfig.SettingsError) as err:
        appconfig.plan_save(conn, b, group, values, {})
    assert err.value.status == 409 and "重新填写" in str(err.value)
    assert appconfig.plan_save(conn, b, group, values, {secret: "fresh-SECRET-0001"}).secrets[secret] == "fresh-SECRET-0001"


def test_a_new_webhook_drops_the_old_signing_secret(conn, tmp_path):
    b = base(tmp_path, lark=ENV_LARK)
    change = appconfig.plan_save(conn, b, "lark_group", {}, {"webhook": HOOK2})
    assert (change.secrets, change.secrets_replaced, change.secrets_cleared) == (
        {"webhook": HOOK2, "webhook_secret": ""}, ("webhook",), ("webhook_secret",))
    same = appconfig.plan_save(conn, b, "lark_group", None, {"webhook": HOOK})
    assert same.secrets["webhook_secret"] == "SIGNSENTINEL-1" and same.secrets_copied == ("webhook_secret",)
    gone = appconfig.plan_save(conn, b, "lark_group", {}, {"webhook": ""})
    assert gone.secrets == {"webhook": "", "webhook_secret": ""}


@pytest.mark.parametrize("group,values,secrets", [
    ("llm", {**LLM_VALUES, "provider": "gemini"}, {}),
    ("llm", {**LLM_VALUES, "base_url": "ftp://x"}, {"api_key": NEW_KEY}),
    ("llm", {**LLM_VALUES, "base_url": "https://u:p@x.example"}, {"api_key": NEW_KEY}),
    ("llm", {**LLM_VALUES, "max_steps": 0}, {}),
    ("llm", {**LLM_VALUES, "max_steps": True}, {}),
    ("llm", {**LLM_VALUES, "context_tokens": -1}, {}),
    ("llm", {**LLM_VALUES, "keep_recent_tokens": "16000"}, {}),
    ("llm", {k: v for k, v in LLM_VALUES.items() if k != "model"}, {}),
    ("llm", {**LLM_VALUES, "extra": 1}, {}),
    ("llm", LLM_VALUES, {"webhook": HOOK}),
    ("llm", "not an object", {}),
    ("lark_group", {}, {"webhook": "http://open.larksuite.com/open-apis/bot/v2/hook/x"}),
    ("lark_group", {}, {"webhook": "https://hooks.evil.example/open-apis/bot/v2/hook/x"}),
    ("lark_group", {}, {"webhook": "https://open.larksuite.com.evil.example/hook/x"}),
    ("lark_group", {}, {"webhook": "", "webhook_secret": "orphan-secret"}),
    ("lark_group", {"extra": 1}, {}),
    ("lark_group", {}, {"admin_webhook": HOOK2}),
    ("lark_group", {}, {"app_secret": "only-a-secret"}),
    ("notify", {"digest_at": "9:30"}, None),
    ("notify", {"digest_at": "09:30", "skill_releases": True}, None),
    ("misc", {"triage_enabled": 1}, None),
    ("misc", {"triage_enabled": True, "skill_repo": ""}, None)])
def test_each_field_rule_has_a_422(conn, tmp_path, group, values, secrets):
    with pytest.raises(appconfig.SettingsError) as err:
        appconfig.plan_save(conn, base(tmp_path, llm=ENV_LLM, lark=ENV_LARK), group, values, secrets)
    assert err.value.status == 422 and str(err.value)


@pytest.mark.parametrize("values", [
    {"enabled": 1, "stream": True, "max_steps": 16},
    {"enabled": True, "stream": "yes", "max_steps": 16},
    {"enabled": True, "stream": True, "max_steps": 0},
    {"enabled": True, "stream": True, "max_steps": -3},
    {"enabled": True, "stream": True, "max_steps": True},
    {"enabled": True, "stream": True, "max_steps": 2.5},
    {"enabled": True, "stream": True, "max_steps": "16"},
    {"enabled": True, "stream": True},
    {"enabled": True, "stream": True, "max_steps": 16, "x": 1},
])
def test_bots_group_rejects_bad_values(conn, tmp_path, values):
    with pytest.raises(appconfig.SettingsError):
        appconfig.plan_save(conn, base(tmp_path), "bots", values, None)


def test_bots_group_saves_and_resets_without_a_master_key(conn, tmp_path):
    b = base(tmp_path, secret_key="")
    change = appconfig.plan_save(conn, b, "bots", {"enabled": True, "stream": False, "max_steps": 20}, None)
    v = appconfig.save(conn, b, change, actor="henry")
    assert (v.source, v.values) == ("db", {"enabled": True, "stream": False, "max_steps": 20})
    assert appconfig.effective(conn, b).lark_bot_max_steps == 20
    assert appconfig.reset(conn, b, "bots", actor="henry") is True
    assert appconfig.view(conn, b, "bots").source == "none"
    assert audits(conn, "settings_update")[-1]["group"] == "bots" and audits(conn, "settings_reset") == [{"group": "bots"}]


def test_pasted_secrets_are_trimmed_and_bad_ones_are_refused_without_an_echo(conn, tmp_path):
    b = base(tmp_path)
    assert appconfig.plan_save(conn, b, "llm", LLM_VALUES, {"api_key": f"  {NEW_KEY}\r\n"}).secrets["api_key"] == NEW_KEY
    for bad in ("sk-PASTED SENTINEL", "sk-PASTED\tSENTINEL", "sk-PASTED密钥SENTINEL"):
        with pytest.raises(appconfig.SettingsError) as err:
            appconfig.plan_save(conn, b, "llm", LLM_VALUES, {"api_key": bad})
        assert err.value.status == 422 and "PASTED" not in str(err.value) and "SENTINEL" not in str(err.value)


def test_oversized_input_is_refused(conn, tmp_path):
    b = base(tmp_path)
    for values, secrets in (({**LLM_VALUES, "model": "m" * 2049}, {}), (LLM_VALUES, {"api_key": "k" * 4097})):
        with pytest.raises(appconfig.SettingsError) as err:
            appconfig.plan_save(conn, b, "llm", values, secrets)
        assert err.value.status == 422
    assert appconfig.plan_save(conn, b, "llm", {**LLM_VALUES, "model": "m" * 2048}, {"api_key": "k" * 4096})


def test_env_values_that_break_the_backend_rules_can_still_be_taken_over(conn, tmp_path):
    odd = LarkSettings.from_env({"CANON_LARK_WEBHOOK": "https://hooks.corp.example/ODDSENTINEL"})
    b = base(tmp_path, lark=odd)
    assert appconfig.plan_save(conn, b, "lark_group", {}, {}).secrets_copied == ("webhook",), "沿用的不重新校验"


def test_without_a_master_key_the_two_secret_groups_are_read_only(conn, tmp_path):
    b = base(tmp_path, llm=ENV_LLM, secret_key="")
    for group, values in (("llm", LLM_VALUES), ("lark_group", {})):
        with pytest.raises(appconfig.SettingsError) as err:
            appconfig.plan_save(conn, b, group, values, {})
        assert err.value.status == 409 and "CANON_SECRET_KEY" in str(err.value)
    assert do(conn, b, "notify", {"digest_at": ""}).source == "db"
    assert do(conn, b, "misc", {"triage_enabled": True}).source == "db"


def test_an_unreadable_group_can_be_refilled_or_saved_empty(conn, tmp_path):
    put(conn, "llm", {**LLM_VALUES, "provider": "openai"}, {"api_key": DB_KEY}, raw_key=secretbox.generate_key())
    b = base(tmp_path)
    blank = appconfig.plan_save(conn, b, "llm", LLM_VALUES, {})
    assert (blank.noop, blank.secrets_cleared, blank.secrets["api_key"]) == (False, ("api_key",), "")
    v = do(conn, b, "llm", LLM_VALUES, {"api_key": NEW_KEY})
    assert (v.state, v.secrets) == ("ok", {"api_key": True}) and appconfig.effective(conn, b).llm.api_key == NEW_KEY


def test_reset_goes_back_to_the_deploy_config_once(conn, tmp_path):
    b = base(tmp_path, llm=ENV_LLM)
    do(conn, b, "llm", {**LLM_VALUES, "model": "other"})
    assert appconfig.reset(conn, b, "llm", actor="cli") is True and appconfig.effective(conn, b) is b
    assert appconfig.reset(conn, b, "llm", actor="cli") is False
    assert audits(conn, "settings_reset") == [{"group": "llm"}]
    with pytest.raises(appconfig.UnknownGroup):
        appconfig.reset(conn, b, "nope", actor="cli")


def test_reset_works_without_a_master_key(conn, tmp_path):
    put(conn, "llm", LLM_VALUES, {"api_key": DB_KEY})
    assert appconfig.reset(conn, base(tmp_path, secret_key=""), "llm", actor="cli") is True


def test_candidate_shows_what_saving_would_give_without_saving(conn, tmp_path):
    b = base(tmp_path, llm=ENV_LLM, lark=ENV_LARK)
    change = appconfig.plan_save(conn, b, "lark_group", {}, {"webhook": HOOK2})
    cand = appconfig.candidate(conn, b, change)
    assert (cand.lark.webhook, cand.lark.webhook_secret, cand.llm) == (HOOK2, "", b.llm)
    assert appconfig.effective(conn, b) is b


def test_scrub_replaces_whole_secrets_and_the_tail_of_a_webhook():
    out = appconfig.scrub(f"POST {HOOK} -> 400; token HOOKSENTINEL; key {NEW_KEY}; ab", [HOOK, NEW_KEY, "", "ab"])
    assert "HOOKSENTINEL" not in out and "NEWKEYSENTINEL" not in out and out.endswith("; ab")


def test_no_secret_ever_reaches_the_audit_log_or_a_repr(conn, tmp_path):
    b = base(tmp_path, llm=ENV_LLM, lark=ENV_LARK)
    do(conn, b, "llm", LLM_VALUES, {"api_key": NEW_KEY})
    do(conn, b, "lark_group", {}, {"webhook": HOOK2, "webhook_secret": "SIGNSENTINEL-9"})
    text = " ".join(r["detail"] or "" for r in conn.execute("SELECT detail FROM audit")) + repr(appconfig.plan_save(conn, b, "llm", LLM_VALUES, {"api_key": NEW_KEY}))
    assert not [s for s in (*SENTINELS, "NEWKEYSENTINEL", "HOOK2SENTINEL") if s in text]
    assert '"group": "llm"' in text and '"group": "lark_group"' in text, "审计里记了组名，只是没有密钥"


@pytest.mark.parametrize("group", ["lark_admin", "lark_app"])
def test_the_removed_lark_groups_are_unknown_to_every_write(conn, tmp_path, group):
    """管理员群与 Lark 应用（私信）都已下线、不在系统设置里：写、恢复都当不认识的组。"""
    b = base(tmp_path, lark=ENV_LARK)
    with pytest.raises(appconfig.UnknownGroup):
        appconfig.plan_save(conn, b, group, {}, {"webhook": HOOK2})
    with pytest.raises(appconfig.UnknownGroup):
        appconfig.reset(conn, b, group, actor="cli")
    assert group not in appconfig.GROUPS and group not in appconfig.GROUP_LABELS


LOGIN_VALUES = {"enabled": True, "platform": "lark", "app_id": "cli_a1b2", "tenant_key": "", "self_provision": False,
                "provision_roles": [], "read_email": False}


@pytest.mark.parametrize("patch", [
    {"platform": "wechat"},
    {"app_id": "cli x"},
    {"app_id": "cli\tx"},
    {"app_id": "应用ID"},
    {"app_id": "a" * 2049},
    {"tenant_key": "tenant key"},
    {"provision_roles": ["admin"]},
    {"provision_roles": ["dev", "admin"]},
    {"provision_roles": ["nope"]},
    {"provision_roles": "dev"},
    {"provision_roles": ["dev", 1]},
    {"provision_roles": None},
    {"self_provision": True, "provision_roles": []},
    {"enabled": "yes"},
    {"self_provision": 1},
    {"read_email": None},
    {"extra": "x"},
])
def test_lark_login_rejects_bad_values(conn, tmp_path, patch):
    values = {**LOGIN_VALUES, **patch}
    with pytest.raises(appconfig.SettingsError) as err:
        appconfig.plan_save(conn, base(tmp_path), "lark_login", values, None)
    assert err.value.status == 422 and str(err.value)
    for submitted in patch.values():
        for text in (submitted if isinstance(submitted, list) else [submitted]):
            if isinstance(text, str) and len(text) >= 3:
                assert text not in str(err.value), "错误里不带提交上来的值"
    assert conn.execute("SELECT count(*) FROM app_setting").fetchone()[0] == 0


def test_lark_login_rejects_missing_fields(conn, tmp_path):
    for values in ({k: v for k, v in LOGIN_VALUES.items() if k != "app_id"}, None, [], "x"):
        with pytest.raises(appconfig.SettingsError):
            appconfig.plan_save(conn, base(tmp_path), "lark_login", values, None)


def test_lark_login_saves_roles_deduped(conn, tmp_path):
    b = base(tmp_path)
    v = do(conn, b, "lark_login", {**LOGIN_VALUES, "self_provision": True, "provision_roles": ["dev", "dev", "product"]})
    assert v.values["provision_roles"] == ["dev", "product"]
    assert appconfig.view(conn, b, "lark_login").values["provision_roles"] == ["dev", "product"]
    assert {"field": "provision_roles", "old": [], "new": ["dev", "product"]} in audits(conn, "settings_update")[-1]["changed"]


def test_lark_login_allows_roles_while_self_provision_is_off_and_no_roles_while_it_is_off(conn, tmp_path):
    """至少一个角色只在开着自助开通时才要求；关着时可以先选好角色，也可以不选。"""
    b = base(tmp_path)
    assert do(conn, b, "lark_login", {**LOGIN_VALUES, "provision_roles": ["dev"]}).values["provision_roles"] == ["dev"]
    assert do(conn, b, "lark_login", {**LOGIN_VALUES, "provision_roles": []}).values["provision_roles"] == []


def test_lark_login_role_must_exist_when_saved(conn, tmp_path):
    """角色清单按保存那一刻的 role 表认：新建的角色马上能勾。"""
    from canon.identity.access import create_role
    b = base(tmp_path)
    with pytest.raises(appconfig.SettingsError):
        appconfig.plan_save(conn, b, "lark_login", {**LOGIN_VALUES, "provision_roles": ["intern"]}, None)
    create_role(conn, "intern", label="实习生")
    assert appconfig.plan_save(conn, b, "lark_login", {**LOGIN_VALUES, "provision_roles": ["intern"]}, None).values["provision_roles"] == ["intern"]


def test_changing_platform_or_app_id_needs_the_secret_again(conn, tmp_path):
    b = base(tmp_path)
    do(conn, b, "lark_login", LOGIN_VALUES, {"app_secret": "APPSECRET-0001"})
    for patch in ({"app_id": "cli_other"}, {"platform": "feishu"}):
        with pytest.raises(appconfig.SettingsError) as err:
            appconfig.plan_save(conn, b, "lark_login", {**LOGIN_VALUES, **patch}, {})
        assert err.value.status == 409 and str(err.value) == appconfig._DESTINATION_MSG["lark_login"]
        assert str(err.value) == "改了平台或 App ID，要重新填写 App Secret"
        change = appconfig.plan_save(conn, b, "lark_login", {**LOGIN_VALUES, **patch}, {"app_secret": "APPSECRET-0002"})
        assert change.secrets == {"app_secret": "APPSECRET-0002"}
    # 不碰去向字段的改动照旧沿用 Secret
    kept = appconfig.plan_save(conn, b, "lark_login", {**LOGIN_VALUES, "tenant_key": "t-1", "read_email": True}, {})
    assert kept.secrets == {"app_secret": "APPSECRET-0001"} and kept.noop is False


def test_lark_login_secret_round_trips_and_never_reaches_the_audit_log(conn, tmp_path):
    b = base(tmp_path)
    v = do(conn, b, "lark_login", LOGIN_VALUES, {"app_secret": "APPSECRET-0001"})
    assert (v.source, v.secrets, v.updated_by) == ("db", {"app_secret": True}, "henry")
    assert appconfig.resolve(conn, b)["lark_login"].secrets == {"app_secret": "APPSECRET-0001"}
    text = " ".join(r["detail"] or "" for r in conn.execute("SELECT detail FROM audit"))
    stored = conn.execute("SELECT data || coalesce(secrets, '') FROM app_setting").fetchone()[0]
    assert "APPSECRET" not in text and "APPSECRET" not in stored
    assert audits(conn, "settings_update")[-1]["secrets_replaced"] == ["app_secret"]


def test_lark_login_needs_the_master_key_to_save_and_the_row_resets_to_the_defaults(conn, tmp_path):
    with pytest.raises(appconfig.SettingsError) as err:
        appconfig.plan_save(conn, base(tmp_path, secret_key=""), "lark_login", LOGIN_VALUES, None)
    assert err.value.status == 409
    b = base(tmp_path)
    do(conn, b, "lark_login", LOGIN_VALUES, {"app_secret": "APPSECRET-0001"})
    assert appconfig.reset(conn, base(tmp_path, secret_key=""), "lark_login", actor="henry") is True
    assert appconfig.view(conn, b, "lark_login").values == appconfig.DEFAULTS["lark_login"]
