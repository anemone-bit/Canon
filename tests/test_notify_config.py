"""Lark 通知的配置（任务 1）：LarkSettings.from_env、打码、Settings 上的字段、notify.enabled。"""

from __future__ import annotations

import dataclasses
from pathlib import Path

from canon import notify
from canon.core.config import (
    DEFAULT_DIGEST_AT,
    LarkSettings,
    Settings,
)

HOOK = "https://open.larksuite.com/open-apis/bot/v2/hook/SECRET-TOKEN"


def test_lark_settings_none_when_nothing_configured():
    assert LarkSettings.from_env({}) is None


def test_webhook_must_be_https():
    assert LarkSettings.from_env({"CANON_LARK_WEBHOOK": "http://x/hook/abc"}) is None


def test_the_group_bot_is_the_only_thing_that_makes_a_lark_setting():
    s = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK})
    assert s is not None and s.has_group
    assert {f.name for f in dataclasses.fields(s)} == {"webhook", "webhook_secret"}


def test_values_are_stripped():
    s = LarkSettings.from_env({"CANON_LARK_WEBHOOK": f"  {HOOK}\n", "CANON_LARK_WEBHOOK_SECRET": " k "})
    assert s.webhook == HOOK and s.webhook_secret == "k"


def test_the_sign_secret_without_a_webhook_is_dropped():
    assert LarkSettings.from_env({"CANON_LARK_WEBHOOK_SECRET": "k"}) is None


def test_repr_and_redacted_hide_secrets():
    s = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK, "CANON_LARK_WEBHOOK_SECRET": "sign-key"})
    shown = repr(s) + str(s)
    for secret in ("SECRET-TOKEN", "sign-key"):
        assert secret not in shown
    assert s.redacted() == {"group": True}


def test_redacted_has_exactly_one_key():
    s = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK, "CANON_LARK_WEBHOOK_SECRET": "sign-key"})
    assert set(s.redacted()) == {"group"}


def test_the_secrets_stay_out_of_the_repr_of_the_whole_settings(tmp_path):
    lark = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK, "CANON_LARK_WEBHOOK_SECRET": "sign-key"})
    s = Settings(kb_root=tmp_path, db_path=tmp_path / "x.db", lark=lark)
    assert "SECRET-TOKEN" not in repr(s) and "sign-key" not in repr(s)


def test_settings_defaults_have_no_lark_and_the_default_digest_time(tmp_path):
    s = Settings(kb_root=tmp_path, db_path=tmp_path / "x.db")
    assert s.lark is None
    assert s.notify_digest_at == DEFAULT_DIGEST_AT == "09:30"


def test_settings_from_env_wires_lark_and_digest_time(tmp_path):
    env = {
        "CANON_KB_ROOT": str(tmp_path),
        "CANON_LARK_WEBHOOK": HOOK,
        "CANON_NOTIFY_DIGEST_AT": "08:15",
    }
    s = Settings.from_env(env)
    assert s.lark is not None and s.lark.has_group
    assert s.notify_digest_at == "08:15"
    assert Settings.from_env({"CANON_KB_ROOT": str(tmp_path)}).lark is None


def test_digest_at_default_empty_and_garbage(tmp_path):
    def at(**extra):
        return Settings.from_env({"CANON_KB_ROOT": str(tmp_path), **extra}).notify_digest_at

    assert at() == "09:30", "没设 → 默认"
    assert at(CANON_NOTIFY_DIGEST_AT="") == "", "设成空串 = 关"
    assert at(CANON_NOTIFY_DIGEST_AT="   ") == "", "只有空白也算空"
    assert at(CANON_NOTIFY_DIGEST_AT="25:99") == "09:30"
    assert at(CANON_NOTIFY_DIGEST_AT="9:30") == "09:30", "必须是两位的 HH:MM"
    assert at(CANON_NOTIFY_DIGEST_AT="abc") == "09:30"
    assert at(CANON_NOTIFY_DIGEST_AT="00:00") == "00:00"
    assert at(CANON_NOTIFY_DIGEST_AT="23:59") == "23:59"
    assert at(CANON_NOTIFY_DIGEST_AT=" 07:05 ") == "07:05"


# ── notify.enabled ───────────────────────────────────────────────


def _settings(tmp_path: Path, **overrides) -> Settings:
    lark = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK})
    base = dict(kb_root=tmp_path, db_path=tmp_path / "x.db", writeback_enabled=True, public_url="https://canon.example", lark=lark)
    return Settings(**{**base, **overrides})


def test_enabled_when_all_three_are_in_place(tmp_path):
    assert notify.enabled(_settings(tmp_path)) == (True, [])


def test_enabled_lists_what_is_missing(tmp_path):
    assert notify.enabled(_settings(tmp_path, writeback_enabled=False)) == (False, ["写回未开启"])
    assert notify.enabled(_settings(tmp_path, public_url="")) == (False, ["CANON_PUBLIC_URL"])
    assert notify.enabled(_settings(tmp_path, lark=None)) == (False, ["Lark 通道"])
    ok, missing = notify.enabled(_settings(tmp_path, writeback_enabled=False, public_url="", lark=None))
    assert ok is False
    assert missing == ["写回未开启", "CANON_PUBLIC_URL", "Lark 通道"]


def test_enabled_tolerates_none_and_ragged_settings():
    assert notify.enabled(None) == (False, ["写回未开启", "CANON_PUBLIC_URL", "Lark 通道"])

    class Ragged:
        writeback_enabled = True

    assert notify.enabled(Ragged()) == (False, ["CANON_PUBLIC_URL", "Lark 通道"])


def test_enabled_does_not_mutate_settings(tmp_path):
    s = _settings(tmp_path)
    before = dataclasses.asdict(s)
    notify.enabled(s)
    assert dataclasses.asdict(s) == before
