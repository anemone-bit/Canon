import dataclasses
from pathlib import Path

import pytest

from canon.core.config import LlmSettings, Settings, triage_on


def test_from_env_reads_both_paths():
    s = Settings.from_env(
        {"CANON_KB_ROOT": r"D:\kb", "CANON_DB_PATH": r"D:\canon\var\index.db"}
    )
    assert s.kb_root == Path(r"D:\kb")
    assert s.db_path == Path(r"D:\canon\var\index.db")


def test_from_env_defaults_db_under_var():
    s = Settings.from_env({"CANON_KB_ROOT": r"D:\kb"})
    assert s.db_path == Path("var/index.db").resolve()


def test_kb_root_defaults_to_var_kb(monkeypatch, tmp_path):
    """什么都不配也起得来：知识库放在当前目录的 var/kb。"""
    monkeypatch.chdir(tmp_path)
    assert Settings.from_env({}).kb_root == tmp_path / "var" / "kb"
    assert Settings.from_env({"CANON_KB_ROOT": "  "}).kb_root == tmp_path / "var" / "kb"


def test_settings_is_frozen():
    s = Settings.from_env({"CANON_KB_ROOT": r"D:\kb"})
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.kb_root = Path("/elsewhere")  # type: ignore[misc]


def test_from_env_gives_the_real_default_hosts(monkeypatch, tmp_path):
    """`slots=True` 会把类属性换成 slot 描述符。

    以前这里写的是 `cls.allowed_hosts`，拿到的是 member_descriptor 而不是
    那个元组——MCP 的 Host 校验一 `list()` 就炸，整个 /mcp 静默挂不上。
    直接构造 Settings(...) 走 __init__ 不会踩中，只有这条路会。
    """
    from canon.core.config import DEFAULT_ALLOWED_HOSTS, Settings

    monkeypatch.setenv("CANON_KB_ROOT", str(tmp_path))
    monkeypatch.delenv("CANON_ALLOWED_HOSTS", raising=False)
    # 不让它读到仓库根的 .env：本机的 .env 配了 CANON_ALLOWED_HOSTS（给内网同事用），这条测试就会随机器而变
    monkeypatch.setenv("CANON_ENV_FILE", str(tmp_path / "没有这个文件.env"))
    hosts = Settings.from_env().allowed_hosts
    assert hosts == DEFAULT_ALLOWED_HOSTS
    assert list(hosts) == ["localhost", "127.0.0.1", "testserver"], "必须是可迭代的真值"


def test_the_mcp_endpoint_actually_mounts_with_default_settings(monkeypatch, tmp_path):
    """回归：默认配置下 /mcp 必须真的挂上。

    create_app 故意吞掉装配异常（缺 mcp 依赖时阅读端照常可用），所以这条断言
    是唯一能发现「MCP 死了」的地方。
    """
    from canon.core.config import Settings
    from canon.web.app import create_app

    monkeypatch.setenv("CANON_KB_ROOT", str(tmp_path))
    monkeypatch.delenv("CANON_ALLOWED_HOSTS", raising=False)
    app = create_app(Settings.from_env())
    assert app.state.mcp_error is None, f"MCP 没装起来：{app.state.mcp_error}"
    assert any(getattr(r, "path", "") == "/mcp" for r in app.routes)


# ── 上下文预算 ──────────────────────────────────
def test_budget_defaults():
    s = Settings.from_env({"CANON_KB_ROOT": r"D:\kb"})
    assert s.max_body_bytes == 24 * 1024
    assert s.outline_budget == 16 * 1024


def test_from_env_reads_the_budgets():
    s = Settings.from_env(
        {
            "CANON_KB_ROOT": r"D:\kb",
            "CANON_MAX_BODY_BYTES": "40000",
            "CANON_OUTLINE_BUDGET": "10000",
        }
    )
    assert s.max_body_bytes == 40000
    assert s.outline_budget == 10000


def test_outline_budget_may_not_exceed_the_body_cap(tmp_path):
    """照大纲取的每一节都必须取得回来，否则保证就没了。"""
    with pytest.raises(ValueError, match="outline_budget"):
        Settings(
            kb_root=tmp_path,
            db_path=tmp_path / "i.db",
            max_body_bytes=8192,
            outline_budget=16384,
        )


# ── .env ────────────────────────────────────────────────────


def test_env_file_parsing_handles_what_people_actually_paste():
    from canon.core.config import parse_env_file

    parsed = parse_env_file(
        "\n".join(
            [
                "# 注释整行",
                "",
                r"CANON_KB_ROOT=D:\kb",
                "export CANON_LLM_MODEL = deepseek-chat",  # 从 bash 里抄过来的
                'CANON_LLM_API_KEY="sk-a#b"',  # 引号裹住，井号是值的一部分
                "CANON_ALLOWED_HOSTS='a,b'",
                "没有等号的一行",
                "=没有键",
            ]
        )
    )
    assert parsed == {
        "CANON_KB_ROOT": r"D:\kb",
        "CANON_LLM_MODEL": "deepseek-chat",
        "CANON_LLM_API_KEY": "sk-a#b",
        "CANON_ALLOWED_HOSTS": "a,b",
    }


def test_a_hash_inside_a_bare_value_is_not_a_comment():
    """刻意不剥行尾注释：密钥与 Windows 路径里都可能有井号。"""
    from canon.core.config import parse_env_file

    assert parse_env_file("CANON_LLM_API_KEY=sk-live#42") == {
        "CANON_LLM_API_KEY": "sk-live#42"
    }


def test_real_environment_wins_over_the_file(tmp_path, monkeypatch):
    """.env 是长期配置，命令前面临时设的是当下的意图——临时的该赢。"""
    from canon.core.config import environ

    (tmp_path / ".env").write_text(
        "CANON_KB_ROOT=/from-file\nCANON_LLM_MODEL=from-file\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CANON_ENV_FILE", raising=False)
    monkeypatch.setenv("CANON_KB_ROOT", "/from-shell")

    merged = environ()
    assert merged["CANON_KB_ROOT"] == "/from-shell"
    assert merged["CANON_LLM_MODEL"] == "from-file"


def test_from_env_reads_the_file_only_when_no_mapping_is_given(tmp_path, monkeypatch):
    """显式传 mapping 的（测试、CLI 覆盖）就以它为全部真相。

    否则测试会随工作目录里有没有 .env 而变——那种飘忽的失败最难查。
    """
    from canon.core.config import Settings

    (tmp_path / ".env").write_text("CANON_KB_ROOT=/from-file\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CANON_ENV_FILE", raising=False)
    monkeypatch.delenv("CANON_KB_ROOT", raising=False)

    # 比 Path 不比字符串：Windows 上 "/from-file" 会被渲染成反斜杠
    assert Settings.from_env().kb_root == Path("/from-file")
    assert Settings.from_env({"CANON_KB_ROOT": "/explicit"}).kb_root == Path("/explicit")


def test_the_search_stops_at_the_repo_root(tmp_path, monkeypatch):
    """不会一路找到磁盘根去捡别的项目的 .env。"""
    from canon.core.config import find_env_file

    (tmp_path / ".env").write_text("CANON_KB_ROOT=/outsider\n", encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / "deep" / "deeper").mkdir(parents=True)
    (repo / "pyproject.toml").write_text("", encoding="utf-8")
    monkeypatch.delenv("CANON_ENV_FILE", raising=False)
    monkeypatch.chdir(repo / "deep" / "deeper")

    assert find_env_file() is None

    (repo / ".env").write_text("CANON_KB_ROOT=/mine\n", encoding="utf-8")
    assert find_env_file() == repo / ".env"


def test_an_explicit_env_file_wins_and_a_missing_one_is_not_fatal(tmp_path, monkeypatch):
    from canon.core.config import find_env_file, load_env_file

    chosen = tmp_path / "elsewhere.env"
    chosen.write_text("CANON_LLM_MODEL=pointed-at\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CANON_ENV_FILE", str(chosen))
    assert find_env_file() == chosen
    assert load_env_file()["CANON_LLM_MODEL"] == "pointed-at"

    monkeypatch.setenv("CANON_ENV_FILE", str(tmp_path / "不存在.env"))
    assert find_env_file() is None
    assert load_env_file() == {}


def test_a_broken_env_file_does_not_stop_the_service(tmp_path, monkeypatch):
    """配置文件坏了不该让服务起不来——真正必填的缺了自然会报，那条消息更有用。"""
    from canon.core.config import load_env_file

    bad = tmp_path / "bad.env"
    bad.write_bytes(b"\xff\xfe\x00 not utf-8")
    monkeypatch.setenv("CANON_ENV_FILE", str(bad))
    assert load_env_file() == {}


def test_llm_context_budget_env_vars():
    """窗口与保底预算可配；默认关（窗口 0 = 行为与今天一致）。"""
    from canon.core.config import LlmSettings

    s = LlmSettings.from_env(
        {
            "CANON_LLM_API_KEY": "k",
            "CANON_LLM_MODEL": "m",
            "CANON_LLM_CONTEXT_TOKENS": "131072",
            "CANON_LLM_KEEP_RECENT_TOKENS": "8000",
        }
    )
    assert s is not None
    assert s.context_tokens == 131072
    assert s.keep_recent_tokens == 8000

    off = LlmSettings.from_env({"CANON_LLM_API_KEY": "k", "CANON_LLM_MODEL": "m"})
    assert off is not None
    assert off.context_tokens == 0
    assert off.keep_recent_tokens == 16000


# ── 写回的配置项 ──────────────────────────────────
@pytest.mark.parametrize(
    "value,expected", [("1", True), ("on", True), ("true", True), ("0", False), ("no", False)]
)
def test_the_writeback_switch(tmp_path, value, expected):
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    s = Settings.from_env({"CANON_KB_ROOT": str(tmp_path), "CANON_WRITEBACK_ENABLED": value})
    assert s.writeback_enabled is expected


def test_writeback_defaults_on_only_for_a_kb_canon_creates(tmp_path):
    """没设开关：canon 自己建的库默认开；接一个已有的库默认关——不声不响就往别人的仓库提交、推送太意外。"""
    from canon.core.config import MANAGED_MARK

    def on(root, **env):
        return Settings.from_env({"CANON_KB_ROOT": str(root), **env}).writeback_enabled

    assert on(tmp_path / "还没有") is True, "还没有的库：首次启动会建起步内容"
    assert on(tmp_path / "还没有", CANON_STARTER="0") is False, "不要起步内容：等着接已有的库"
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "a.md").write_text("x", encoding="utf-8")
    assert on(mine) is False
    (mine / ".git").mkdir()
    assert on(mine) is False
    (mine / ".git" / MANAGED_MARK).write_text("", encoding="utf-8")
    assert on(mine) is True


# ── 贡献预处理开关 ──────────────────────────────────────────────

_WITH_MODEL = {"CANON_KB_ROOT": r"D:\kb", "CANON_LLM_API_KEY": "sk-x", "CANON_LLM_MODEL": "gpt-x"}


def test_triage_is_off_by_default_even_with_a_model():
    s = Settings.from_env(_WITH_MODEL)
    assert s.llm is not None and s.triage_enabled is False
    assert triage_on(s) is False, "配了模型也不跑：预处理要显式打开"


@pytest.mark.parametrize(
    "value,expected",
    [("1", True), ("true", True), ("on", True), ("0", False), ("", False), ("off", False)],
)
def test_the_triage_switch(value, expected):
    s = Settings.from_env({**_WITH_MODEL, "CANON_TRIAGE_ENABLED": value})
    assert s.triage_enabled is expected
    assert triage_on(s) is expected


def test_triage_runs_only_with_both_the_switch_and_a_model():
    base = Settings(kb_root=Path("kb"), db_path=Path("x.db"))
    llm = LlmSettings(provider="openai", base_url=None, api_key="sk-x", model="gpt-x")
    assert triage_on(None) is False
    assert triage_on(base) is False
    assert triage_on(dataclasses.replace(base, llm=llm)) is False
    assert triage_on(dataclasses.replace(base, triage_enabled=True)) is False, "开了但没模型也跑不了"
    assert triage_on(dataclasses.replace(base, llm=llm, triage_enabled=True)) is True


def test_writeback_defaults():
    s = Settings.from_env({"CANON_KB_ROOT": r"D:\kb"})
    assert s.git_email_domain == "canon.local"
    assert s.sync_interval == 300
    assert s.claim_days == 7
    assert s.maint_root is None
    assert s.public_url == ""


def test_writeback_settings_are_read_from_env(tmp_path):
    s = Settings.from_env(
        {
            "CANON_KB_ROOT": str(tmp_path / "canon"),
            "CANON_GIT_EMAIL_DOMAIN": "corp.example",
            "CANON_SYNC_INTERVAL": "0",
            "CANON_CLAIM_DAYS": "3",
            "CANON_MAINT_ROOT": str(tmp_path / "edit"),
            "CANON_PUBLIC_URL": "https://kb.example.com/",
        }
    )
    assert s.git_email_domain == "corp.example"
    assert s.sync_interval == 0, "0 = 关掉定时同步，是合法值"
    assert s.claim_days == 3
    assert s.maint_dir == tmp_path / "edit"
    assert s.public_url == "https://kb.example.com", "尾斜杠去掉，拼链接时不会出现 //doc"


@pytest.mark.parametrize("raw", ["abc", "-5", " "])
def test_bad_numbers_fall_back_to_the_defaults(raw):
    s = Settings.from_env(
        {"CANON_KB_ROOT": r"D:\kb", "CANON_SYNC_INTERVAL": raw, "CANON_CLAIM_DAYS": raw}
    )
    assert s.sync_interval == 300
    assert s.claim_days == 7


def test_claim_days_zero_is_not_allowed():
    s = Settings.from_env({"CANON_KB_ROOT": r"D:\kb", "CANON_CLAIM_DAYS": "0"})
    assert s.claim_days == 7, "认领 0 天就自动释放没有意义"


def test_the_maintenance_copy_defaults_to_a_sibling_of_the_kb(tmp_path):
    s = Settings(kb_root=tmp_path / "canon", db_path=tmp_path / "var" / "index.db")
    assert s.maint_dir == (tmp_path / "canon").resolve().parent / "canon-edit"


def test_the_write_lock_lives_next_to_the_index(tmp_path):
    s = Settings(kb_root=tmp_path / "canon", db_path=tmp_path / "var" / "index.db")
    assert s.lock_path == tmp_path / "var" / "kb-write.lock"


def test_k8s_paths_default_to_off():
    s = Settings.from_env({"CANON_KB_ROOT": r"D:\kb"})
    assert s.bare_repo is None, "没配就不开 git 同步入口"
    assert s.backup_dir is None, "没配就不备份"


def test_k8s_paths_are_read_from_env(tmp_path):
    s = Settings.from_env(
        {
            "CANON_KB_ROOT": str(tmp_path / "canon"),
            "CANON_BARE_REPO": str(tmp_path / "canon.git"),
            "CANON_BACKUP_DIR": str(tmp_path / "var" / "backup"),
        }
    )
    assert s.bare_repo == tmp_path / "canon.git"
    assert s.backup_dir == tmp_path / "var" / "backup"


def test_blank_k8s_paths_count_as_unset():
    s = Settings.from_env({"CANON_KB_ROOT": r"D:\kb", "CANON_BARE_REPO": " ", "CANON_BACKUP_DIR": ""})
    assert s.bare_repo is None and s.backup_dir is None


def test_secret_key_comes_from_env_and_never_shows_in_repr():
    s = Settings.from_env({"CANON_KB_ROOT": "x", "CANON_SECRET_KEY": " KEYSENTINEL "})
    assert s.secret_key == "KEYSENTINEL" and "KEYSENTINEL" not in repr(s)
    assert Settings.from_env({"CANON_KB_ROOT": "x"}).secret_key == ""


def test_llm_settings_repr_has_no_api_key():
    llm = LlmSettings(provider="openai", base_url=None, api_key="sk-SENTINEL", model="m")
    assert "SENTINEL" not in repr(llm) and "'model': 'm'" in repr(llm)
    assert "SENTINEL" not in repr(Settings(kb_root=Path("x"), db_path=Path("y"), llm=llm))


def test_lark_bots_switch_is_off_by_default():
    assert Settings.from_env({"CANON_KB_ROOT": "x"}).lark_bots_enabled is False
    assert Settings.from_env({"CANON_KB_ROOT": "x", "CANON_LARK_BOTS_ENABLED": "1"}).lark_bots_enabled is True


@pytest.mark.parametrize("raw,expected", [(None, True), ("", True), ("1", True), ("0", False), (" OFF ", False), ("false", False), ("no", False), ("2", True)])
def test_lark_bot_stream_is_on_unless_explicitly_off(raw, expected):
    env = {"CANON_KB_ROOT": "x"} | ({} if raw is None else {"CANON_LARK_BOT_STREAM": raw})
    assert Settings.from_env(env).lark_bot_stream is expected


def test_bot_max_steps_env():
    """机器人一问的步数上限：纯数字且大于 0 才认，别的写法一律当 16（同 CANON_LLM_MAX_STEPS 的规矩）。"""
    assert Settings.from_env({"CANON_KB_ROOT": "x"}).lark_bot_max_steps == 16
    assert Settings.from_env({"CANON_KB_ROOT": "x", "CANON_LARK_BOT_MAX_STEPS": "20"}).lark_bot_max_steps == 20
    for raw in ("", "0", "-1", "abc", "2.5"):
        env = {"CANON_KB_ROOT": "x", "CANON_LARK_BOT_MAX_STEPS": raw}
        assert Settings.from_env(env).lark_bot_max_steps == 16, raw
    assert Settings.from_env({"CANON_KB_ROOT": "x", "CANON_LARK_BOT_MAX_STEPS": "²"}).lark_bot_max_steps == 16, "上标数字：不抛、当 16"
