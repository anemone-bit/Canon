# ruff: noqa: F403, F405
"""系统设置的读侧：分组登记表、叠加、脱敏视图。"""

import dataclasses
import json
import sqlite3
import types

import pytest
from settings_helpers import *  # noqa: F403 —— 常量与 base / put

from canon.core import appconfig, secretbox
from canon.core.config import LlmSettings
from canon.identity import lark_login


def test_no_rows_returns_the_very_same_object(conn, tmp_path):
    b = base(tmp_path, llm=ENV_LLM, lark=ENV_LARK)
    assert appconfig.effective(conn, b) is b


def test_a_stand_in_settings_object_passes_through(conn):
    fake = types.SimpleNamespace(llm=None)
    assert appconfig.effective(conn, fake) is fake


def test_a_missing_table_counts_as_no_settings(tmp_path):
    bare = sqlite3.connect(tmp_path / "bare.db")
    b = base(tmp_path, llm=ENV_LLM)
    assert appconfig.effective(bare, b) is b


def test_an_llm_row_replaces_the_env_llm_and_nothing_else(conn, tmp_path):
    b = base(tmp_path, llm=ENV_LLM, lark=ENV_LARK, triage_enabled=True)
    put(conn, "llm", LLM_DATA, {"api_key": DB_KEY})
    e = appconfig.effective(conn, b)
    assert e.llm == LlmSettings(provider="anthropic", base_url=None, api_key=DB_KEY, model="claude-x",
                                max_steps=9, context_tokens=200000, keep_recent_tokens=8000)
    assert e.lark is b.lark and dataclasses.replace(e, llm=b.llm) == b


@pytest.mark.parametrize("data,secrets", [(LLM_DATA, None), ({**LLM_DATA, "model": ""}, {"api_key": DB_KEY})])
def test_an_llm_row_missing_key_or_model_turns_ask_off(conn, tmp_path, data, secrets):
    put(conn, "llm", data, secrets)
    assert appconfig.effective(conn, base(tmp_path, llm=ENV_LLM)).llm is None, "后台说了算：不退回环境变量里那把"


def test_an_empty_lark_group_row_beats_the_env_webhook(conn, tmp_path):
    put(conn, "lark_group", {})
    assert appconfig.effective(conn, base(tmp_path, lark=ENV_LARK)).lark is None, "后台说了算：清空了就是没有通知机器人"


def test_a_backend_webhook_works_when_env_has_no_lark_at_all(conn, tmp_path):
    put(conn, "lark_group", {}, {"webhook": HOOK2, "webhook_secret": "SIGNSENTINEL-2"})
    lark = appconfig.effective(conn, base(tmp_path)).lark
    assert (lark.webhook, lark.webhook_secret) == (HOOK2, "SIGNSENTINEL-2")
    assert lark.has_group and lark.redacted() == {"group": True}


def test_a_saved_notification_bot_replaces_the_env_webhook_and_its_signing_secret(conn, tmp_path):
    """后台存了通知机器人：webhook 连同签名密钥整个换掉，不把环境变量里的旧密钥带过来。"""
    put(conn, "lark_group", {}, {"webhook": HOOK2})
    lark = appconfig.effective(conn, base(tmp_path, lark=ENV_LARK)).lark
    assert (lark.webhook, lark.webhook_secret) == (HOOK2, "")


@pytest.mark.parametrize("group,data,secrets", [
    ("lark_admin", {}, {"webhook": HOOK2, "webhook_secret": "SIGNSENTINEL-2"}),
    ("lark_app", {"platform": "feishu", "app_id": "cli_db"}, {"app_secret": "APPSENTINEL-2"}),
])
def test_a_leftover_lark_admin_or_lark_app_row_is_ignored(conn, tmp_path, group, data, secrets):
    """这两组已经不在系统设置里：库里万一有这样的行，读侧当它不存在，也不让任何东西抛。"""
    b = base(tmp_path, llm=ENV_LLM, lark=ENV_LARK)
    put(conn, group, data, secrets)
    assert appconfig.effective(conn, b) is b
    assert [v.key for v in appconfig.views(conn, b)] == ["llm", "bots", "lark_login", "lark_group", "notify", "misc"]
    assert appconfig.resolve(conn, b)["lark_group"].source == "env"
    assert appconfig.startup_notes(conn, b) == []
    with pytest.raises(appconfig.UnknownGroup):
        appconfig.view(conn, b, group)


def test_notify_and_misc_rows(conn, tmp_path):
    put(conn, "notify", {"digest_at": ""})
    put(conn, "misc", {"triage_enabled": True})
    e = appconfig.effective(conn, base(tmp_path))
    assert (e.notify_digest_at, e.triage_enabled) == ("", True)


def test_bots_group_defaults_env_and_backend(conn, tmp_path):
    b = base(tmp_path)
    v = appconfig.view(conn, b, "bots")
    assert (v.source, v.values, v.secrets, v.env_present) == ("none", {"enabled": False, "stream": True, "max_steps": 16}, {}, False)
    live = appconfig.effective(conn, b)
    assert (live.lark_bots_enabled, live.lark_bot_stream, live.lark_bot_max_steps) == (False, True, 16)

    b = base(tmp_path, lark_bots_enabled=True, lark_bot_stream=False, lark_bot_max_steps=9)
    v = appconfig.view(conn, b, "bots")
    assert (v.source, v.values, v.env_present) == ("env", {"enabled": True, "stream": False, "max_steps": 9}, True)

    put(conn, "bots", {"enabled": False, "stream": True, "max_steps": 20})      # 后台存过：后台说了算
    live = appconfig.effective(conn, b)
    assert (live.lark_bots_enabled, live.lark_bot_stream, live.lark_bot_max_steps) == (False, True, 20)
    v = appconfig.view(conn, b, "bots")
    assert (v.source, v.env_present) == ("db", True)


@pytest.mark.parametrize("case", ["another_key", "no_key", "malformed_key"])
def test_an_undecryptable_group_is_unreadable_and_never_falls_back_to_env(conn, tmp_path, case):
    put(conn, "llm", LLM_DATA, {"api_key": DB_KEY})  # 用 RAW_KEY 封的
    secret_key = {"another_key": secretbox.generate_key(), "no_key": "", "malformed_key": "not-a-key"}[case]
    b = base(tmp_path, llm=ENV_LLM, secret_key=secret_key)
    assert appconfig.effective(conn, b).llm is None
    v = appconfig.view(conn, b, "llm")
    assert (v.source, v.state, v.secrets, v.values["model"], v.env_present) == ("db", "unreadable", {"api_key": False}, "claude-x", True)


@pytest.mark.parametrize("data,secrets", [("not json", None), ("[]", None), ('{"max_steps": "many"}', None),
                                          (json.dumps(LLM_DATA), "v1:AAAA"), (json.dumps(LLM_DATA), "garbage")])
def test_a_corrupt_row_never_raises_and_spares_the_other_groups(conn, tmp_path, data, secrets):
    put(conn, "llm", data, secrets)
    put(conn, "misc", {"triage_enabled": True})
    put(conn, "from_the_future", {"x": 1})
    b = base(tmp_path, llm=ENV_LLM)
    e = appconfig.effective(conn, b)
    assert e.triage_enabled is True and e.llm is None
    assert [v.key for v in appconfig.views(conn, b)] == list(appconfig.GROUPS)
    assert appconfig.view(conn, b, "llm").values["max_steps"] == (9 if secrets else 25)


@pytest.mark.parametrize("data,state,values", [
    ("not json", "unreadable", {"enabled": False, "stream": True, "max_steps": 16}),                               # data 不是合法 JSON
    ('{"max_steps": 20}', "ok", {"enabled": False, "stream": True, "max_steps": 20}),                              # 缺字段：缺的取默认
    ('{"enabled": 1, "stream": "no", "max_steps": true}', "ok", {"enabled": False, "stream": True, "max_steps": 16}),  # 类型不对：逐个回默认
])
def test_a_corrupt_bots_row_never_raises_and_goes_by_the_same_rules_as_misc(conn, tmp_path, data, state, values):
    """bots 与 misc 一样没有密钥：行坏了不抛、也不退回环境变量——整行读不出来全取默认值，坏了的字段各自取默认。
    同一段坏数据也放进 misc 那一行，两组的来源、状态、取值规矩一模一样。"""
    put(conn, "bots", data)
    put(conn, "misc", data)
    b = base(tmp_path, lark_bots_enabled=True, lark_bot_stream=False, lark_bot_max_steps=9, triage_enabled=True)
    e = appconfig.effective(conn, b)
    by = {v.key: v for v in appconfig.views(conn, b)}
    assert (by["bots"].source, by["bots"].state, by["bots"].values) == ("db", state, values)
    assert (by["misc"].source, by["misc"].state, by["misc"].values) == ("db", state, {"triage_enabled": False})
    assert (e.lark_bots_enabled, e.lark_bot_stream, e.lark_bot_max_steps) == (values["enabled"], values["stream"], values["max_steps"])
    assert e.triage_enabled is False


def test_views_say_where_each_group_comes_from(conn, tmp_path):
    b = base(tmp_path, llm=ENV_LLM, notify_digest_at="10:00")
    by = {v.key: v for v in appconfig.views(conn, b)}
    assert (by["llm"].source, by["llm"].env_present, by["llm"].secrets) == ("env", True, {"api_key": True})
    assert by["llm"].values == {"provider": "openai", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat",
                                "max_steps": 25, "context_tokens": 0, "keep_recent_tokens": 16000}
    assert (by["lark_group"].source, by["lark_group"].secrets) == ("none", {"webhook": False, "webhook_secret": False})
    assert (by["notify"].source, by["misc"].source) == ("env", "none")
    assert by["llm"].updated_by is None
    put(conn, "llm", LLM_DATA, {"api_key": DB_KEY})
    v = appconfig.view(conn, b, "llm")
    assert (v.source, v.state, v.env_present, v.updated_by) == ("db", "ok", True, "henry") and v.updated_at


def test_views_and_reprs_never_contain_a_secret(conn, tmp_path):
    b = base(tmp_path, llm=ENV_LLM, lark=ENV_LARK)
    put(conn, "llm", LLM_DATA, {"api_key": DB_KEY})
    text = json.dumps([v.as_dict() for v in appconfig.views(conn, b)]) + repr(appconfig.resolve(conn, b)) + repr(appconfig.views(conn, b))
    assert not [s for s in SENTINELS if s in text]
    assert not [s for s in SENTINELS if s in conn.execute("SELECT group_concat(data || coalesce(secrets, '')) FROM app_setting").fetchone()[0]]


def test_unknown_group():
    with pytest.raises(appconfig.UnknownGroup):
        appconfig.view(None, None, "nope")


# 以下是补充的边角：测试里没钉、但设计要求的行为

@pytest.mark.parametrize("alias", ["openai_compat", "deepseek", "qwen", "compat", "OpenAI"])
def test_provider_aliases_collapse_to_openai(alias):
    assert appconfig.normalize_provider(alias) == "openai"
    assert appconfig.normalize_provider(" Anthropic ") == "anthropic"


def test_secret_store_ready_judges_the_key_format(tmp_path):
    assert appconfig.secret_store_ready(base(tmp_path))
    assert not appconfig.secret_store_ready(base(tmp_path, secret_key=""))
    assert not appconfig.secret_store_ready(base(tmp_path, secret_key="not-a-key"))
    assert not appconfig.secret_store_ready(types.SimpleNamespace())


@pytest.mark.parametrize("secrets_json", ['["x"]', '"just a string"', "42"])
def test_decrypted_secrets_that_are_not_an_object_are_unreadable(conn, tmp_path, secrets_json):
    token = secretbox.seal(secretbox.parse_key(RAW_KEY), secrets_json, aad=appconfig.aad("llm"))
    put(conn, "llm", LLM_DATA, token)
    v = appconfig.view(conn, base(tmp_path), "llm")
    assert (v.state, v.secrets) == ("unreadable", {"api_key": False})


def test_a_ciphertext_moved_to_another_group_is_unreadable(conn, tmp_path):
    token = secretbox.seal(secretbox.parse_key(RAW_KEY), json.dumps({"api_key": DB_KEY}), aad=appconfig.aad("llm"))
    put(conn, "lark_group", {}, token)
    assert appconfig.view(conn, base(tmp_path), "lark_group").state == "unreadable"


def test_wrong_typed_fields_fall_back_to_defaults_one_by_one(conn, tmp_path):
    put(conn, "llm", {"provider": 3, "model": "m", "max_steps": True, "context_tokens": 7, "keep_recent_tokens": "x"})
    v = appconfig.view(conn, base(tmp_path), "llm")
    assert v.state == "ok"
    assert v.values == {"provider": "openai", "base_url": "", "model": "m", "max_steps": 25,
                        "context_tokens": 7, "keep_recent_tokens": 16000}


def test_a_non_text_secrets_column_is_unreadable_not_a_crash(conn, tmp_path):
    conn.execute("INSERT INTO app_setting VALUES ('llm', ?, ?, 't', 'u')", (json.dumps(LLM_DATA), b"\x00\x01"))
    e = appconfig.effective(conn, base(tmp_path, llm=ENV_LLM))
    assert e.llm is None and appconfig.view(conn, base(tmp_path), "llm").state == "unreadable"


def test_effective_only_reads(conn, tmp_path):
    put(conn, "llm", LLM_DATA, {"api_key": DB_KEY})
    conn.commit()
    before = conn.total_changes
    appconfig.effective(conn, base(tmp_path))
    appconfig.views(conn, base(tmp_path))
    assert conn.total_changes == before


def test_a_group_with_broken_data_drops_its_readable_secrets_too(conn, tmp_path):
    put(conn, "lark_group", "not json", {"webhook": HOOK2})
    e = appconfig.effective(conn, base(tmp_path, lark=ENV_LARK))
    assert e.lark is None, "整组按没配处理：不用解得开的那半截，也不退回环境变量里那个"
    assert appconfig.view(conn, base(tmp_path), "lark_group").secrets == {"webhook": False, "webhook_secret": False}


LOGIN_STORED = {"enabled": True, "platform": "feishu", "app_id": "cli_a1b2", "tenant_key": "t-1", "self_provision": True,
                "provision_roles": ["dev", "product"], "read_email": True}


def test_lark_login_group_defaults_and_backend(conn, tmp_path):
    """第六组「Lark 登录」：不读任何环境变量，没行就是默认值；它不盖到 ``Settings`` 上。"""
    b = base(tmp_path)
    v = appconfig.view(conn, b, "lark_login")
    assert (v.source, v.state, v.values, v.secrets, v.env_present) == (
        "none", "ok", appconfig.DEFAULTS["lark_login"], {"app_secret": False}, False)
    assert appconfig.GROUP_LABELS["lark_login"] == "Lark 登录" and appconfig.DEFAULTS["lark_login"]["provision_roles"] == []
    put(conn, "lark_login", LOGIN_STORED, {"app_secret": "SECRETSENTINEL"})
    v = appconfig.view(conn, b, "lark_login")
    assert (v.source, v.state, v.values, v.secrets, v.env_present) == ("db", "ok", LOGIN_STORED, {"app_secret": True}, False)
    assert appconfig.effective(conn, b) is b, "这一组不盖到 Settings 上：别的字段一个都没变"
    assert "SECRETSENTINEL" not in repr(appconfig.resolve(conn, b)["lark_login"])


def test_a_lark_login_view_never_shares_its_roles_list_with_the_defaults(conn, tmp_path):
    b = base(tmp_path)
    appconfig.view(conn, b, "lark_login").values["provision_roles"].append("dev")
    appconfig.resolve(conn, b)["lark_login"].values["provision_roles"].append("dev")
    assert appconfig.DEFAULTS["lark_login"]["provision_roles"] == []
    assert appconfig.view(conn, b, "lark_login").values["provision_roles"] == []


@pytest.mark.parametrize("roles", ["dev", ["dev", 1], [1, 2], None, {"dev": 1}, 7])
def test_a_lark_login_row_with_bad_roles_falls_back_to_the_default_list(conn, tmp_path, roles):
    """provision_roles 不是「全是字符串的列表」：这一个字段退回默认 []，别的字段照旧，不抛。"""
    put(conn, "lark_login", {**LOGIN_STORED, "provision_roles": roles}, {"app_secret": "SECRETSENTINEL"})
    v = appconfig.view(conn, base(tmp_path), "lark_login")
    assert (v.state, v.values) == ("ok", {**LOGIN_STORED, "provision_roles": []})


def test_a_lark_login_row_with_an_unknown_platform_reads_as_lark(conn, tmp_path):
    """库里的平台值不认识：读成默认的 lark，免得后面按平台取域名时抛 KeyError。"""
    put(conn, "lark_login", {**LOGIN_STORED, "platform": "wechat"})
    assert appconfig.view(conn, base(tmp_path), "lark_login").values["platform"] == "lark"


@pytest.mark.parametrize("data,secrets,state", [
    ("not json", None, "unreadable"),
    ("[]", {"app_secret": "S"}, "unreadable"),
    ('{"enabled": 1, "self_provision": "yes", "app_id": 5}', None, "ok"),
    (json.dumps(LOGIN_STORED), "garbage", "unreadable"),
])
def test_a_corrupt_lark_login_row_never_raises_and_spares_the_other_groups(conn, tmp_path, data, secrets, state):
    put(conn, "lark_login", data, secrets)
    put(conn, "misc", {"triage_enabled": True})
    b = base(tmp_path)
    assert appconfig.effective(conn, b).triage_enabled is True
    v = appconfig.view(conn, b, "lark_login")
    assert (v.source, v.state, v.secrets) == ("db", state, {"app_secret": False})
    if state == "unreadable" and data != json.dumps(LOGIN_STORED):
        assert v.values == appconfig.DEFAULTS["lark_login"]
    assert [x.key for x in appconfig.views(conn, b)] == list(appconfig.GROUPS)


# ── lark_login.login_state / callback_url ──────────────────────────────────────────────────

PUBLIC = "https://canon.example"
CALLBACK = "https://canon.example/api/auth/lark/callback"
LOGIN_SECRET = "APPSECRETSENTINEL-0001"


def test_login_state_is_off_without_a_row_or_with_the_switch_off(conn, tmp_path):
    b = base(tmp_path, public_url=PUBLIC)
    assert lark_login.login_state(conn, b) == lark_login.LoginState(False, (), None)
    put(conn, "lark_login", {**LOGIN_STORED, "enabled": False}, {"app_secret": LOGIN_SECRET})
    assert lark_login.login_state(conn, b) == lark_login.LoginState(False, (), None), "开关关着：不说缺什么"


def test_login_state_lists_what_is_missing_in_order(conn, tmp_path):
    b = base(tmp_path)
    put(conn, "lark_login", {**LOGIN_STORED, "app_id": ""})
    state = lark_login.login_state(conn, b)
    assert (state.effective, state.missing, state.config) == (False, ("App ID", "App Secret", "对外地址（CANON_PUBLIC_URL）"), None)
    put(conn, "lark_login", LOGIN_STORED, {"app_secret": LOGIN_SECRET})
    assert lark_login.login_state(conn, b).missing == ("对外地址（CANON_PUBLIC_URL）",)
    assert lark_login.login_state(conn, base(tmp_path, public_url=PUBLIC)).missing == ()


def test_login_state_is_effective_with_the_whole_config_and_never_prints_the_secret(conn, tmp_path):
    put(conn, "lark_login", LOGIN_STORED, {"app_secret": LOGIN_SECRET})
    state = lark_login.login_state(conn, base(tmp_path, public_url=PUBLIC))
    assert (state.effective, state.missing) == (True, ())
    assert state.config == lark_login.LoginConfig(
        platform="feishu", app_id="cli_a1b2", app_secret=LOGIN_SECRET, tenant_key="t-1", self_provision=True,
        provision_roles=("dev", "product"), read_email=True)
    assert "APPSECRET" not in repr(state) and "APPSECRET" not in repr(state.config)


@pytest.mark.parametrize("sealed_with", ["another_key", "no_key", "malformed_key"])
def test_login_state_with_an_unreadable_secret_misses_the_secret_and_never_raises(conn, tmp_path, sealed_with):
    put(conn, "lark_login", LOGIN_STORED, {"app_secret": LOGIN_SECRET})
    key = {"another_key": secretbox.generate_key(), "no_key": "", "malformed_key": "not-a-key"}[sealed_with]
    state = lark_login.login_state(conn, base(tmp_path, public_url=PUBLIC, secret_key=key))
    assert (state.effective, state.missing, state.config) == (False, ("App Secret",), None)


@pytest.mark.parametrize("data,secrets", [("not json", None), ("[]", {"app_secret": "S"}), (json.dumps(LOGIN_STORED), "garbage"),
                                          ('{"enabled": true, "app_id": 5}', None)])
def test_login_state_with_a_corrupt_row_never_raises(conn, tmp_path, data, secrets):
    put(conn, "lark_login", data, secrets)
    state = lark_login.login_state(conn, base(tmp_path, public_url=PUBLIC))
    assert state.effective is False and state.config is None


def test_login_state_ignores_a_stand_in_settings_object(conn):
    assert lark_login.login_state(conn, types.SimpleNamespace(public_url=PUBLIC)).effective is False


def test_callback_url_needs_a_public_url(tmp_path):
    assert lark_login.callback_url(base(tmp_path)) is None
    assert lark_login.callback_url(base(tmp_path, public_url=PUBLIC)) == CALLBACK
    assert lark_login.ACCOUNTS == {"lark": "https://accounts.larksuite.com", "feishu": "https://accounts.feishu.cn"}
    assert set(lark_login.ACCOUNTS) == set(appconfig.PLATFORMS)
