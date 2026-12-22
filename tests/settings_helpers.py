"""系统设置（后台）各任务的测试共用的常量与帮手。不是测试文件：按 ``from settings_helpers import …`` 引。"""

import json

from canon.core import appconfig, secretbox
from canon.core.audit import now_iso
from canon.core.config import LarkSettings, LlmSettings, Settings

RAW_KEY = secretbox.generate_key()
ENV_KEY, DB_KEY = "sk-ENVKEYSENTINEL0001", "sk-DBKEYSENTINEL0002"
HOOK = "https://open.larksuite.com/open-apis/bot/v2/hook/HOOKSENTINEL"
SENTINELS = ("ENVKEYSENTINEL", "DBKEYSENTINEL", "HOOKSENTINEL", "SIGNSENTINEL")
ENV_LLM = LlmSettings(provider="deepseek", base_url="https://api.deepseek.com/v1/", api_key=ENV_KEY, model="deepseek-chat")
ENV_LARK = LarkSettings.from_env({"CANON_LARK_WEBHOOK": HOOK, "CANON_LARK_WEBHOOK_SECRET": "SIGNSENTINEL-1"})
LLM_DATA = {"provider": "anthropic", "base_url": "", "model": "claude-x", "max_steps": 9, "context_tokens": 200000, "keep_recent_tokens": 8000}


def base(tmp_path, **kw):
    return Settings(**{"kb_root": tmp_path, "db_path": tmp_path / "index.db", "secret_key": RAW_KEY, **kw})


def put(conn, group, data, secrets=None, *, raw_key=RAW_KEY):
    """直接往表里放一行（读侧的测试不依赖任务 3 的保存）。data / secrets 给 str 就原样写进去（造坏数据用）。"""
    blob = data if isinstance(data, str) else json.dumps(data)
    if isinstance(secrets, dict):
        secrets = secretbox.seal(secretbox.parse_key(raw_key), json.dumps(secrets), aad=appconfig.aad(group))
    conn.execute("INSERT OR REPLACE INTO app_setting VALUES (?,?,?,?,?)", (group, blob, secrets, now_iso(), "henry"))


# 任务 3 起用到的三个（一并放在这里）
NEW_KEY = "sk-NEWKEYSENTINEL0003"
HOOK2 = "https://open.feishu.cn/open-apis/bot/v2/hook/HOOK2SENTINEL"
LLM_VALUES = {"provider": "openai", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat",
              "max_steps": 25, "context_tokens": 0, "keep_recent_tokens": 16000}
