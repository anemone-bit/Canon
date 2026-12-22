# ruff: noqa: F403, F405, F811
"""``canon settings show | reset | gen-key`` 与 ``serve`` 启动时对系统设置说的几句。

隔离配置：``lark_env`` 夹具清掉 Lark 与写回的变量、换掉假传输；这里另用 monkeypatch 清掉 ``CANON_LLM_*`` 与
``CANON_SECRET_KEY``，免得开发机上的真配置混进来。
"""

import pytest
from settings_helpers import *
from test_cli import _cli, _serve_banner, lark_env  # noqa: F401

from canon import cli
from canon.cli import main
from canon.core import appconfig, secretbox
from canon.core.db import connect, init_schema

LLM_ENV_NAMES = (
    "CANON_LLM_PROVIDER", "CANON_LLM_BASE_URL", "CANON_LLM_API_KEY", "CANON_LLM_MODEL", "CANON_LLM_MAX_STEPS",
    "CANON_LLM_CONTEXT_TOKENS", "CANON_LLM_KEEP_RECENT_TOKENS", "CANON_TRIAGE_ENABLED", "CANON_SKILL_REPO",
    "CANON_NOTIFY_DIGEST_AT", "CANON_NOTIFY_SKILL_RELEASES", secretbox.ENV_KEY,
    "CANON_LARK_BOTS_ENABLED", "CANON_LARK_BOT_STREAM", "CANON_LARK_BOT_MAX_STEPS",
)


@pytest.fixture
def clean_env(monkeypatch):
    for name in LLM_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _base(mini_kb, db):
    """命令行用的、只看环境变量的那份设置（保存测试数据时用）。"""
    return cli._settings(cli.build_parser().parse_args(["--kb-root", str(mini_kb), "--db", str(db), "stats"]))


def _store(mini_kb, db, group, values, secrets=None, *, actor="henry"):
    base = _base(mini_kb, db)
    conn = connect(db)
    init_schema(conn)
    try:
        appconfig.save(conn, base, appconfig.plan_save(conn, base, group, values, secrets or {}), actor=actor)
    finally:
        conn.close()


MISC = {"triage_enabled": True}


def test_gen_key_needs_no_config_and_prints_one_usable_key(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("CANON_ENV_FILE", str(tmp_path / "none.env"))
    monkeypatch.delenv("CANON_KB_ROOT", raising=False)
    monkeypatch.delenv("CANON_DB_PATH", raising=False)
    assert main(["settings", "gen-key"]) == 0
    out = capsys.readouterr().out.split()
    assert len(out) == 1 and len(secretbox.parse_key(out[0])) == 32
    assert not (tmp_path / "index.db").exists()


def test_show_lists_every_group_and_never_a_secret(tmp_path, mini_kb, capsys, monkeypatch, lark_env, clean_env):
    monkeypatch.setenv("CANON_LLM_API_KEY", ENV_KEY)
    monkeypatch.setenv("CANON_LLM_MODEL", "m-env")
    monkeypatch.setenv(secretbox.ENV_KEY, secretbox.generate_key())
    db = tmp_path / "s.db"
    _store(mini_kb, db, "lark_group", {}, {"webhook": HOOK}, actor="henry")
    capsys.readouterr()
    assert _cli(mini_kb, db, "settings", "show") == 0
    out = capsys.readouterr().out
    assert all(g in out for g in appconfig.GROUPS) and "SENTINEL" not in out
    assert "部署配置" in out and "后台设置（henry" in out and "model=m-env" in out and "api_key 已设置" in out
    assert "lark_admin" not in out and "lark_app" not in out, "管理员群与 Lark 应用已下线，不在系统设置里"
    assert "主密钥：已配置" in out
    group_line = next(ln for ln in out.splitlines() if ln.startswith("lark_group"))
    assert "webhook 已设置" in group_line and "webhook_secret 未设置" in group_line


def test_show_on_a_plain_site_calls_unset_notify_and_misc_defaults(tmp_path, mini_kb, capsys, lark_env, clean_env):
    """R7：notify / misc 两边都没配写「默认值」，另外两组写「未配置」（计划决定 5）。"""
    assert _cli(mini_kb, tmp_path / "s.db", "settings", "show") == 0
    lines = {ln.split("（")[0]: ln for ln in capsys.readouterr().out.splitlines() if "（" in ln}
    assert "默认值" in lines["notify"] and "默认值" in lines["misc"]
    assert "未配置" in lines["llm"] and "默认值" not in lines["llm"]
    assert "未配置" in lines["lark_group"] and set(appconfig.GROUPS) <= set(lines)


def test_show_calls_an_unset_bots_group_default_values(tmp_path, mini_kb, capsys, lark_env, clean_env):
    """「机器人问答」与 notify / misc 一样：两边都没配也在用默认值，写「默认值」；字段按 VALUE_FIELDS 的顺序印。"""
    assert _cli(mini_kb, tmp_path / "s.db", "settings", "show") == 0
    line = next(ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("bots"))
    assert "机器人问答" in line and "默认值" in line and "enabled=false stream=true max_steps=16" in line


def test_show_says_when_the_master_key_is_missing_or_bad_and_still_never_prints_it(
    tmp_path, mini_kb, capsys, monkeypatch, lark_env, clean_env
):
    db = tmp_path / "s.db"
    assert _cli(mini_kb, db, "settings", "show") == 0
    assert "主密钥：未配置" in capsys.readouterr().out
    monkeypatch.setenv(secretbox.ENV_KEY, "BADKEYSENTINEL")
    assert _cli(mini_kb, db, "settings", "show") == 0
    out = capsys.readouterr().out
    assert "主密钥：格式不对" in out and "BADKEYSENTINEL" not in out


def test_show_marks_a_group_whose_row_cannot_be_read(tmp_path, mini_kb, capsys, monkeypatch, lark_env, clean_env):
    monkeypatch.setenv(secretbox.ENV_KEY, RAW_KEY)
    db = tmp_path / "s.db"
    _store(mini_kb, db, "llm", LLM_VALUES, {"api_key": DB_KEY})
    monkeypatch.setenv(secretbox.ENV_KEY, secretbox.generate_key())  # 主密钥换了
    capsys.readouterr()
    assert _cli(mini_kb, db, "settings", "show") == 0
    out = capsys.readouterr().out
    assert next(ln for ln in out.splitlines() if ln.startswith("llm")).count("读不出来") == 1
    assert "SENTINEL" not in out


def test_reset_from_the_command_line(tmp_path, mini_kb, capsys, monkeypatch, lark_env, clean_env):
    db = tmp_path / "s.db"
    _store(mini_kb, db, "misc", MISC)
    capsys.readouterr()
    assert _cli(mini_kb, db, "settings", "reset", "misc") == 0 and "已恢复为部署配置：其它" in capsys.readouterr().out
    assert _cli(mini_kb, db, "settings", "reset", "misc") == 0 and "「其它」本来就没有后台设置" in capsys.readouterr().out
    assert _cli(mini_kb, db, "settings", "reset", "nope") == 1
    err = capsys.readouterr().err
    assert all(g in err for g in appconfig.GROUPS)
    for gone in ("lark_admin", "lark_app"):  # 这两组已经不在系统设置里：当不认识的组，列出现有的六组
        assert _cli(mini_kb, db, "settings", "reset", gone) == 1
        assert f"不认识的组：{gone}。可选：llm、bots、lark_login、lark_group、notify、misc" in capsys.readouterr().err
    conn = connect(db)
    rows = conn.execute("SELECT actor, detail FROM audit WHERE action = 'settings_reset'").fetchall()
    conn.close()
    assert len(rows) == 1 and rows[0]["actor"] == "cli" and "misc" in rows[0]["detail"]


BOTS_RESET_NOTE = "开关要重启服务才跟上（不想重启：在系统设置页把这一组「保存到后台」再点「恢复为部署配置」）；步数上限与流式卡片从下一问起生效"


def test_reset_bots_from_the_command_line_says_when_each_field_catches_up(tmp_path, mini_kb, capsys, lark_env, clean_env):
    """命令行是另一个进程：步数与流式卡片下一问就按新值，开关要等服务重启（或在网页上「保存到后台」再「恢复为部署配置」，
    让服务自己再对齐一次）——删到了才多说这一句。"""
    db = tmp_path / "s.db"
    _store(mini_kb, db, "bots", {"enabled": True, "stream": False, "max_steps": 20})
    capsys.readouterr()
    assert _cli(mini_kb, db, "settings", "reset", "bots") == 0
    out = capsys.readouterr().out
    assert "已恢复为部署配置：机器人问答" in out and BOTS_RESET_NOTE in out
    assert _cli(mini_kb, db, "settings", "reset", "bots") == 0
    out = capsys.readouterr().out
    assert "「机器人问答」本来就没有后台设置" in out and BOTS_RESET_NOTE not in out


def test_reset_works_when_the_master_key_is_gone(tmp_path, mini_kb, capsys, monkeypatch, lark_env, clean_env):
    """读不出来的组唯一的退路：没有主密钥也删得掉。"""
    monkeypatch.setenv(secretbox.ENV_KEY, RAW_KEY)
    db = tmp_path / "s.db"
    _store(mini_kb, db, "llm", LLM_VALUES, {"api_key": DB_KEY})
    monkeypatch.delenv(secretbox.ENV_KEY)
    capsys.readouterr()
    assert _cli(mini_kb, db, "settings", "reset", "llm") == 0
    assert "已恢复为部署配置：问答模型" in capsys.readouterr().out


def _unreadable_llm(tmp_path, mini_kb, monkeypatch):
    monkeypatch.setenv(secretbox.ENV_KEY, RAW_KEY)
    db = tmp_path / "s.db"
    _store(mini_kb, db, "llm", LLM_VALUES, {"api_key": DB_KEY})
    monkeypatch.setenv(secretbox.ENV_KEY, secretbox.generate_key())  # 封它的是另一把主密钥


def _taken_over_llm(tmp_path, mini_kb, monkeypatch):
    monkeypatch.setenv("CANON_LLM_API_KEY", ENV_KEY)
    monkeypatch.setenv("CANON_LLM_MODEL", "m-env")
    monkeypatch.setenv(secretbox.ENV_KEY, RAW_KEY)
    db = tmp_path / "s.db"
    _store(mini_kb, db, "llm", LLM_VALUES, {"api_key": DB_KEY})


def _bad_key(tmp_path, mini_kb, monkeypatch):
    monkeypatch.setenv(secretbox.ENV_KEY, "abc")


@pytest.mark.parametrize("case,expect", [
    ("bad_key", "CANON_SECRET_KEY 格式不对"),
    ("unreadable", "「问答模型」读不出来"),
    ("taken_over", "「问答模型」由后台接管"),
])
def test_serve_says_what_is_off_about_the_settings(tmp_path, mini_kb, monkeypatch, capsys, lark_env, clean_env, case, expect):
    {"bad_key": _bad_key, "unreadable": _unreadable_llm, "taken_over": _taken_over_llm}[case](tmp_path, mini_kb, monkeypatch)
    err = _serve_banner(tmp_path, mini_kb, monkeypatch, capsys)
    assert expect in err and "SENTINEL" not in err
    if case == "bad_key":
        assert "canon settings gen-key" in err


def test_serve_lists_unreadable_groups_before_taken_over_ones(tmp_path, mini_kb, monkeypatch, capsys, lark_env, clean_env):
    """顺序：主密钥、读不出来的组、已接管的组。llm 在 GROUPS 里排在 lark_group 前面，但它是「接管」，要排在后面。"""
    monkeypatch.setenv(secretbox.ENV_KEY, RAW_KEY)
    db = tmp_path / "s.db"
    _store(mini_kb, db, "lark_group", {}, {"webhook": HOOK})
    conn = connect(db)
    put(conn, "llm", LLM_DATA)  # 没有密钥的行：换了主密钥也读得出来
    conn.commit()
    conn.close()
    monkeypatch.setenv(secretbox.ENV_KEY, secretbox.generate_key())  # 主密钥换了：lark_group 读不出来
    monkeypatch.setenv("CANON_LLM_API_KEY", ENV_KEY)
    monkeypatch.setenv("CANON_LLM_MODEL", "m-env")
    err = _serve_banner(tmp_path, mini_kb, monkeypatch, capsys)
    assert "SENTINEL" not in err
    assert 0 <= err.index("「通知机器人」读不出来") < err.index("「问答模型」由后台接管")


def test_serve_says_nothing_about_settings_on_a_plain_site(tmp_path, mini_kb, monkeypatch, capsys, lark_env, clean_env):
    err = _serve_banner(tmp_path, mini_kb, monkeypatch, capsys)
    assert "系统设置" not in err and "CANON_SECRET_KEY" not in err


def test_serve_is_quiet_about_a_good_master_key_and_readable_groups(tmp_path, mini_kb, monkeypatch, capsys, lark_env, clean_env):
    """主密钥好、组读得出来、环境变量里也没有同名配置：没什么可说的。"""
    monkeypatch.setenv(secretbox.ENV_KEY, RAW_KEY)
    _store(mini_kb, tmp_path / "s.db", "llm", LLM_VALUES, {"api_key": DB_KEY})
    err = _serve_banner(tmp_path, mini_kb, monkeypatch, capsys)
    assert "系统设置" not in err and "CANON_SECRET_KEY" not in err and "SENTINEL" not in err


def test_show_lists_lark_login_with_its_roles_and_never_the_secret(tmp_path, mini_kb, capsys, monkeypatch, lark_env, clean_env):
    monkeypatch.setenv(secretbox.ENV_KEY, secretbox.generate_key())
    db = tmp_path / "s.db"
    assert _cli(mini_kb, db, "settings", "show") == 0
    line = next(ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("lark_login"))
    assert "Lark 登录" in line and "未配置" in line and "provision_roles=（空）" in line and "app_secret 未设置" in line

    values = {"enabled": True, "platform": "feishu", "app_id": "cli_a1b2", "tenant_key": "", "self_provision": True,
              "provision_roles": ["dev", "product"], "read_email": False}
    _store(mini_kb, db, "lark_login", values, {"app_secret": "APPSECRETSENTINEL-0001"}, actor="henry")
    capsys.readouterr()
    assert _cli(mini_kb, db, "settings", "show") == 0
    out = capsys.readouterr().out
    line = next(ln for ln in out.splitlines() if ln.startswith("lark_login"))
    assert "后台设置（henry" in line and "provision_roles=dev, product" in line and "app_id=cli_a1b2" in line
    assert "enabled=true" in line and "platform=feishu" in line and "app_secret 已设置" in line
    assert "SENTINEL" not in out
