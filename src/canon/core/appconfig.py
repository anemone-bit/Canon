"""系统设置（后台）：分组登记表、叠加、脱敏视图。

数据从哪来：``app_setting`` 表一组一行（最多六行）。**行在就是后台说了算**，没有行才取环境变量
（也就是 ``base`` 上已有的值）。每个请求都过 ``effective()``，所以它**绝不能抛**：行坏了、密文被截断、
主密钥换了，都只让那一组按「读不出来」或默认值处理，别的组照常。

**读不出来不退回环境变量**：行在、密文解不开 → 这一组的密钥全是空，``state="unreadable"``。
退回环境变量等于悄悄换了一把别人没想到的密钥。

读侧只读，不写库。写侧（``plan_save`` / ``save`` / ``reset`` / ``candidate`` / ``scrub``）在文件后半：
``plan_save`` 只算「如果保存会是什么样」、不写库；``save`` 才写，并记审计。
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from canon.core import audit, secretbox
from canon.core.config import (
    _HHMM,
    DEFAULT_DIGEST_AT,
    LarkSettings,
    LlmSettings,
    Settings,
)

#: 六组，界面与接口都按这个顺序。Lark 通知只有「通知机器人」（``lark_group``）这一个通道，整套都在这一组里；
#: 「机器人问答」（``bots``）是 Lark / 飞书机器人问答的开关、流式卡片、步数上限，没有密钥；
#: 「Lark 登录」（``lark_login``）是用 Lark / 飞书账号登录本站的开关、自建应用凭据与自助开通，不读任何环境变量
GROUPS: tuple[str, ...] = ("llm", "bots", "lark_login", "lark_group", "notify", "misc")

GROUP_LABELS: dict[str, str] = {
    "llm": "问答模型",
    "bots": "机器人问答",
    "lark_login": "Lark 登录",
    "lark_group": "通知机器人",
    "notify": "通知选项",
    "misc": "其它",
}

#: 每组的非密钥字段（存在 ``data`` 里）
VALUE_FIELDS: dict[str, tuple[str, ...]] = {
    "llm": ("provider", "base_url", "model", "max_steps", "context_tokens", "keep_recent_tokens"),
    "bots": ("enabled", "stream", "max_steps"),
    "lark_login": ("enabled", "platform", "app_id", "tenant_key", "self_provision", "provision_roles", "read_email"),
    "lark_group": (),
    "notify": ("digest_at",),
    "misc": ("triage_enabled",),
}

#: 每组的密钥字段（整体加密后存在 ``secrets`` 里）
SECRET_FIELDS: dict[str, tuple[str, ...]] = {
    "llm": ("api_key",),
    "bots": (),
    "lark_login": ("app_secret",),
    "lark_group": ("webhook", "webhook_secret"),
    "notify": (),
    "misc": (),
}

#: 「去向」字段：改了它，原来存的密钥就会被送到另一个地方，所以改了必须重填密钥
DESTINATION_FIELDS: dict[str, tuple[str, ...]] = {
    "llm": ("provider", "base_url"),
    "bots": (),
    "lark_login": ("platform", "app_id"),
    "lark_group": (),
    "notify": (),
    "misc": (),
}

DEFAULTS: dict[str, dict[str, Any]] = {
    "llm": {"provider": "openai", "base_url": "", "model": "", "max_steps": 25,
            "context_tokens": 0, "keep_recent_tokens": 16_000},
    "bots": {"enabled": False, "stream": True, "max_steps": 16},
    "lark_login": {"enabled": False, "platform": "lark", "app_id": "", "tenant_key": "", "self_provision": False,
                   "provision_roles": [], "read_email": False},
    "lark_group": {},
    "notify": {"digest_at": DEFAULT_DIGEST_AT},
    "misc": {"triage_enabled": False},
}

#: Lark / 飞书开放平台的两个标准取值对应的域名。设置页已不再用它（Lark 应用一组去掉了），
#: 机器人问答（canon.larkbot）从这里取，别删
PLATFORMS: dict[str, str] = {"lark": "https://open.larksuite.com", "feishu": "https://open.feishu.cn"}

#: webhook 地址允许的主机
WEBHOOK_HOSTS: tuple[str, ...] = ("open.larksuite.com", "open.feishu.cn")

#: 这些写法都是「OpenAI 兼容」那一条（适配器只分 openai / anthropic 两路）
_OPENAI_ALIASES = frozenset({"openai", "openai_compat", "deepseek", "qwen", "compat"})


class UnknownGroup(KeyError):
    """不认识的组名。"""


def aad(group: str) -> str:
    """把密文绑在它所属的那一组上：挪到别的行解不开。"""
    return "app_setting:" + group


def normalize_provider(raw: str) -> str:
    """OpenAI 兼容的各种叫法归一成 ``openai``，其余小写原样。"""
    text = (raw or "").strip().lower()
    return "openai" if text in _OPENAI_ALIASES else text


def secret_store_ready(base: Any) -> bool:
    """主密钥配了、格式也对：密钥才存得进库、读得出来。"""
    return secretbox.parse_key(getattr(base, "secret_key", "")) is not None


@dataclass(frozen=True, slots=True, repr=False)
class GroupState:
    """一组当前生效的样子，**带明文密钥**——只在服务端内部流转，repr 不印 secrets。"""

    key: str
    #: ``db`` 后台存过 / ``env`` 取自环境变量 / ``none`` 两边都没有
    source: str
    #: ``ok`` / ``unreadable``（行在、读不出来）
    state: str
    #: 这一组的全部非密钥字段，已归一
    values: dict[str, Any]
    #: 这一组的全部密钥字段，没有的是 ``""``
    secrets: dict[str, str]
    updated_at: str | None = None
    updated_by: str | None = None
    #: 环境变量里有没有配这一组（不管库里有没有行）
    env_present: bool = False

    def __repr__(self) -> str:
        # 只说哪些密钥「有」，不印值：values 里的 base_url 之类也不带出来
        have = {k: bool(v) for k, v in self.secrets.items()}
        return f"GroupState({self.key!r}, source={self.source!r}, state={self.state!r}, secrets={have})"


@dataclass(frozen=True, slots=True)
class GroupView:
    """给接口与界面的样子：密钥只剩「有没有」。"""

    key: str
    source: str
    state: str
    updated_at: str | None
    updated_by: str | None
    env_present: bool
    values: dict[str, Any]
    secrets: dict[str, bool]

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "source": self.source,
            "state": self.state,
            "updated_at": self.updated_at,
            "updated_by": self.updated_by,
            "env_present": self.env_present,
            "values": dict(self.values),
            "secrets": dict(self.secrets),
        }


# ---- 读库 ----------------------------------------------------------------------------------


def _rows(conn: sqlite3.Connection) -> dict[str, tuple[Any, Any, Any, Any]]:
    """表里认得的行：``{组: (data, secrets, updated_at, updated_by)}``。表不存在当没有行；别的库错误照常抛。"""
    try:
        found = conn.execute("SELECT group_key, data, secrets, updated_at, updated_by FROM app_setting").fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return {}
        raise
    return {r[0]: (r[1], r[2], r[3], r[4]) for r in found if r[0] in GROUPS}


def _typed(default: Any, value: Any) -> bool:
    """类型对得上默认值才算数。bool 是 int 的子类，要单独挡；默认值是列表的，要全是字符串的列表。"""
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool)
    if isinstance(default, list):
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    return isinstance(value, str)


def _own(value: Any) -> Any:
    """列表值拷一份再往外给：``DEFAULTS`` 与各组的取值里的列表不能被调用方改到。"""
    return list(value) if isinstance(value, list) else value


def _json_object(text: Any) -> dict[str, Any] | None:
    """不是 JSON 对象一律 None（含超深嵌套这种极端坏数据）。"""
    if not isinstance(text, str):
        return None
    try:
        obj = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) else None


def _from_row(group: str, row: tuple[Any, Any, Any, Any], base: Settings, *, env_present: bool) -> GroupState:
    data, sealed, updated_at, updated_by = row
    defaults = DEFAULTS[group]
    state = "ok"
    obj = _json_object(data)
    if obj is None:
        state, obj = "unreadable", {}
    values = {f: _own(obj[f] if f in obj and _typed(d, obj[f]) else d) for f, d in defaults.items()}
    if group == "llm":
        values["provider"] = normalize_provider(values["provider"]) or defaults["provider"]
    elif group == "lark_login" and values["platform"] not in PLATFORMS:
        values["platform"] = defaults["platform"]  # 库里的平台不认识：当默认的 lark，免得按平台取域名时抛 KeyError
    secrets = {f: "" for f in SECRET_FIELDS[group]}
    if sealed is not None:
        # open_ 只对「字符串密文 + 字节密钥」的入参保证只抛 SecretBoxError，其余先在这里挡掉
        key = secretbox.parse_key(base.secret_key)
        plain: dict[str, Any] | None = None
        if isinstance(sealed, str) and key is not None:
            try:
                plain = _json_object(secretbox.open_(key, sealed, aad=aad(group)))
            except secretbox.SecretBoxError:
                plain = None
        if plain is None:
            state = "unreadable"
        else:
            for f in secrets:
                if isinstance(plain.get(f), str):
                    secrets[f] = plain[f]
    if state == "unreadable":
        # data 坏了也一样：整组按没配处理，不把解得开的那半截密钥拿去用
        secrets = {f: "" for f in secrets}
    return GroupState(group, "db", state, values, secrets, updated_at, updated_by, env_present)


def _lark_group_secrets(base: Settings) -> dict[str, str]:
    """通知机器人（``lark_group``）的两个密钥，从 ``base.lark`` 取。"""
    lark = base.lark
    return {"webhook": lark.webhook if lark else "", "webhook_secret": lark.webhook_secret if lark else ""}


def _from_base(group: str, base: Settings) -> GroupState:
    """没有行：从 ``base``（环境变量）取。"""
    if group == "llm":
        llm = base.llm
        values = dict(DEFAULTS["llm"])
        secrets = {"api_key": ""}
        if llm is not None:
            values.update(provider=normalize_provider(llm.provider) or values["provider"],
                          base_url=(llm.base_url or "").rstrip("/"), model=llm.model, max_steps=llm.max_steps,
                          context_tokens=llm.context_tokens, keep_recent_tokens=llm.keep_recent_tokens)
            secrets["api_key"] = llm.api_key
    elif group == "bots":
        values = {"enabled": base.lark_bots_enabled, "stream": base.lark_bot_stream, "max_steps": base.lark_bot_max_steps}
        secrets = {}
    elif group == "lark_login":
        values, secrets = {f: _own(d) for f, d in DEFAULTS["lark_login"].items()}, {"app_secret": ""}  # 不读环境变量
    elif group == "lark_group":
        values, secrets = {}, _lark_group_secrets(base)
    elif group == "notify":
        values = {"digest_at": base.notify_digest_at}
        secrets = {}
    else:
        values = {"triage_enabled": base.triage_enabled}
        secrets = {}
    return GroupState(group, "none", "ok", values, secrets)


def _env_present(group: str, base: Settings) -> bool:
    """环境变量里配了这一组没有：通知机器人看 webhook 地址、「Lark 登录」不读环境变量（恒为否）、其余三组看跟默认值有没有不同。"""
    if group == "llm":
        return base.llm is not None
    if group == "lark_login":
        return False
    if group == "lark_group":
        return base.lark is not None and base.lark.has_group
    return _from_base(group, base).values != DEFAULTS[group]


def _resolve(rows: Mapping[str, tuple[Any, Any, Any, Any]], base: Settings) -> dict[str, GroupState]:
    out: dict[str, GroupState] = {}
    for group in GROUPS:
        present = _env_present(group, base)
        if group in rows:
            out[group] = _from_row(group, rows[group], base, env_present=present)
        else:
            state = _from_base(group, base)
            out[group] = dataclasses.replace(state, source="env" if present else "none", env_present=present)
    return out


def resolve(conn: sqlite3.Connection, base: Settings) -> dict[str, GroupState]:
    """六组当前生效的样子，每组都有。只发一条 SELECT。"""
    return _resolve(_rows(conn), base)


# ---- 叠加 ----------------------------------------------------------------------------------


def _compose_llm(state: GroupState) -> LlmSettings | None:
    v, key = state.values, state.secrets["api_key"]
    if state.state != "ok" or not key or not v["model"]:
        return None
    return LlmSettings(v["provider"], v["base_url"] or None, key, v["model"],
                       v["max_steps"], v["context_tokens"], v["keep_recent_tokens"])


def _compose_lark(base: Settings, states: Mapping[str, GroupState]) -> LarkSettings | None:
    group = states["lark_group"]
    if group.source != "db":
        return base.lark
    # 行在就是后台说了算（读不出来的行：没有 webhook，也不退回环境变量的），口径同 LarkSettings.from_env：没有 webhook 就是没配
    webhook, hook_secret = group.secrets["webhook"], group.secrets["webhook_secret"]
    if not webhook:
        return None
    return LarkSettings(webhook=webhook, webhook_secret=hook_secret)


def compose(base: Settings, states: Mapping[str, GroupState]) -> Settings:
    """只替换 ``source == "db"`` 的组，其余原样用 ``base`` 上的。"""
    changes: dict[str, Any] = {}
    if states["llm"].source == "db":
        changes["llm"] = _compose_llm(states["llm"])
    if states["bots"].source == "db":
        bots = states["bots"].values
        changes.update(lark_bots_enabled=bots["enabled"], lark_bot_stream=bots["stream"], lark_bot_max_steps=bots["max_steps"])
    lark = _compose_lark(base, states)
    if lark is not base.lark:
        changes["lark"] = lark
    if states["notify"].source == "db":
        changes["notify_digest_at"] = states["notify"].values["digest_at"]
    if states["misc"].source == "db":
        changes["triage_enabled"] = states["misc"].values["triage_enabled"]
    return dataclasses.replace(base, **changes) if changes else base


def effective(conn: sqlite3.Connection, base: Any) -> Any:
    """后台设置叠在环境变量上之后的 ``Settings``。每个请求都走这里，所以**不抛**、**不写库**。

    ``base`` 不是 ``Settings``（测试里的替身）、表不存在、表里没有认得的行：原样返回 ``base`` 本身。
    """
    if not isinstance(base, Settings):
        return base
    rows = _rows(conn)
    if not rows:
        return base
    return compose(base, _resolve(rows, base))


# ---- 视图 ----------------------------------------------------------------------------------


def _view_of(state: GroupState) -> GroupView:
    secrets = {f: state.state == "ok" and bool(state.secrets.get(f)) for f in SECRET_FIELDS[state.key]}
    return GroupView(state.key, state.source, state.state, state.updated_at, state.updated_by,
                     state.env_present, {f: _own(v) for f, v in state.values.items()}, secrets)


def views(conn: sqlite3.Connection, base: Settings) -> list[GroupView]:
    """六组的脱敏视图，按 ``GROUPS`` 的顺序。"""
    states = resolve(conn, base)
    return [_view_of(states[g]) for g in GROUPS]


def view(conn: sqlite3.Connection, base: Settings, group: str) -> GroupView:
    """一组的脱敏视图。先判组名再碰 ``conn``。"""
    if group not in GROUPS:
        raise UnknownGroup(group)
    return _view_of(resolve(conn, base)[group])


def startup_notes(conn: sqlite3.Connection, base: Settings) -> list[str]:
    """``serve`` 启动时印给管理员的几句（逐行印到 stderr）：主密钥格式不对、读不出来的组、已被后台接管的组。

    一行都没存、主密钥也没配过的站什么都不说（返回空表）。句子里只有组的中文名，没有任何密钥与地址。
    """
    notes: list[str] = []
    if base.secret_key and not secret_store_ready(base):
        notes.append(f"⚠ {secretbox.ENV_KEY} 格式不对（要 32 字节的 urlsafe-base64，用 canon settings gen-key 生成）：当没配处理")
    vs = views(conn, base)
    # 两遍：警告（读不出来）全排在前面，普通的提示（已接管）在后面，各自按 GROUPS 的顺序
    for v in vs:
        if v.state == "unreadable":
            notes.append(f"⚠ 系统设置「{GROUP_LABELS[v.key]}」读不出来（主密钥变了或没配）：这一组按没配处理，请到后台重新填写或恢复为部署配置")
    for v in vs:
        if v.state != "unreadable" and v.source == "db" and v.env_present:
            notes.append(f"系统设置「{GROUP_LABELS[v.key]}」由后台接管，部署配置里的同名变量当前未使用")
    return notes


# ---- 写侧 ----------------------------------------------------------------------------------

#: 非密钥字符串、密钥的长度上限（粘进一整段日志时挡在门口）
_MAX_TEXT = 2048
_MAX_SECRET = 4096
_NEED_KEY = "要在后台保存密钥，先在部署里配 CANON_SECRET_KEY"
_DESTINATION_MSG = {
    "llm": "改了接入方式或地址，要重新填写 API key",
    "lark_login": "改了平台或 App ID，要重新填写 App Secret",
}


class SettingsError(ValueError):
    """保存不了的原因。``str(exc)`` 是给人看的一句，**绝不含提交上来的任何值**；``status`` 是 422 或 409。"""

    def __init__(self, message: str, *, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True, repr=False)
class Change:
    """「如果保存会是什么样」。``secrets`` 是明文，只在服务端内部；repr 不印。"""

    group: str
    #: 保存之前这一组的来源：``db`` / ``env`` / ``none``
    source_before: str
    #: 归一后的整组非密钥字段
    values: dict[str, Any]
    #: 整组密钥字段，没有的是 ``""``
    secrets: dict[str, str]
    #: ``{"field", "old", "new"}``，只有非密钥字段
    changed: tuple[dict[str, Any], ...]
    secrets_replaced: tuple[str, ...]
    secrets_cleared: tuple[str, ...]
    #: 从部署配置沿用过来的
    secrets_copied: tuple[str, ...]
    #: 已有行、读得出来、什么都没变
    noop: bool

    def __repr__(self) -> str:
        # 只印字段名：values 里的值、secrets 的值都不出现
        return (f"Change({self.group!r}, from={self.source_before!r}, noop={self.noop}, "
                f"changed={[c['field'] for c in self.changed]}, replaced={list(self.secrets_replaced)}, "
                f"cleared={list(self.secrets_cleared)}, copied={list(self.secrets_copied)})")


def _text(field: str, value: Any) -> str:
    if not isinstance(value, str):
        raise SettingsError(f"{field} 要是字符串")
    text = value.strip()
    if len(text) > _MAX_TEXT:
        raise SettingsError(f"{field} 太长了（最多 {_MAX_TEXT} 个字符）")
    return text


def _int(field: str, value: Any, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SettingsError(f"{field} 要是整数")
    if value < minimum:
        raise SettingsError(f"{field} 要{'大于 0' if minimum == 1 else '不小于 0'}")
    return value


def _bool(field: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise SettingsError(f"{field} 要是 true 或 false")
    return value


def _http_url(field: str, text: str) -> str:
    """http(s) 地址、有主机名、不带 ``账号:密码@``。错误里只说字段，不带这个地址。"""
    try:
        parts = urlsplit(text)
        host = parts.hostname
    except ValueError:
        raise SettingsError(f"{field} 不是一个有效的网址") from None
    if parts.scheme not in ("http", "https") or not host or "@" in parts.netloc or any(c.isspace() for c in text):
        raise SettingsError(f"{field} 要是以 http:// 或 https:// 开头、带主机名、不含账号密码的网址")
    return text


def _ascii_token(field: str, text: str) -> str:
    """应用 ID、租户标识这类要原样拿去比对 / 拼进地址的短串：只许可打印 ASCII（不含空格）。错误里不带原文。"""
    if any(not 0x21 <= ord(c) <= 0x7E for c in text):
        raise SettingsError(f"{field} 里有空格、换行或非英文字符，请重新复制")
    return text


def _role_list(field: str, value: Any, conn: sqlite3.Connection) -> list[str]:
    """角色多选：全是字符串的列表，去重保序；不能含管理员，每个都要是 ``role`` 表里现有的。错误里不带提交上来的角色名。"""
    from canon.identity.access import ADMIN_ROLE, role_names  # 放在函数里：identity 这一层不在导入期反过来拖进 appconfig

    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise SettingsError(f"{field} 要是字符串列表")
    roles = list(dict.fromkeys(value))
    if ADMIN_ROLE in roles:
        raise SettingsError(f"{field} 不能选管理员角色")
    known = set(role_names(conn))
    if any(role not in known for role in roles):
        raise SettingsError(f"{field} 里有不存在的角色")
    return roles


def _field(group: str, field: str, value: Any, conn: sqlite3.Connection) -> Any:
    """一个非密钥字段的归一与校验。``conn`` 只有角色多选要查 ``role`` 表。"""
    name = f"{group}.{field}"
    default = DEFAULTS[group][field]
    if isinstance(default, bool):
        return _bool(name, value)
    if isinstance(default, int):
        return _int(name, value, minimum=0 if field == "context_tokens" else 1)
    if isinstance(default, list):
        return _role_list(name, value, conn)
    text = _text(name, value)
    if name == "llm.provider":
        text = normalize_provider(text)
        if text not in ("openai", "anthropic"):
            raise SettingsError("llm.provider 只能是 openai 或 anthropic")
    elif name == "llm.base_url":
        if text:
            text = _http_url(name, text).rstrip("/")
    elif name == "notify.digest_at":
        if text and not _HHMM.fullmatch(text):
            raise SettingsError("notify.digest_at 要是 HH:MM（两位小时、两位分钟），或留空")
    elif name == "lark_login.platform":
        if text not in PLATFORMS:
            raise SettingsError("lark_login.platform 只能是 lark 或 feishu")
    elif name in ("lark_login.app_id", "lark_login.tenant_key"):
        _ascii_token(name, text)
    return text


def _norm_values(group: str, values: Any, conn: sqlite3.Connection) -> dict[str, Any]:
    fields = VALUE_FIELDS[group]
    if values is None and not fields:
        return {}
    if not isinstance(values, dict):
        raise SettingsError("values 要是一个对象")
    missing = [f for f in fields if f not in values]
    if missing:
        raise SettingsError("values 缺少字段：" + "、".join(missing))
    if len(values) != len(fields):
        raise SettingsError("values 里有不认识的字段")
    out = {f: _field(group, f, values[f], conn) for f in fields}
    if group == "lark_login" and out["self_provision"] and not out["provision_roles"]:
        # 跨字段的规矩：逐字段归一完才判。开着自助开通却没有角色可给，新人开通出来就是个空壳
        raise SettingsError("lark_login.provision_roles：开着自助开通，至少要选一个角色")
    return out


def _secret(group: str, field: str, raw: str) -> str:
    """一个新填的密钥：去首尾空白、只许可打印 ASCII、不超长；webhook 另有地址规矩。错误里绝不带原文。"""
    name = f"{group}.{field}"
    text = raw.strip()
    if raw and not text:
        raise SettingsError(f"{name} 不能只有空白")
    if len(text) > _MAX_SECRET:
        raise SettingsError(f"{name} 太长了（最多 {_MAX_SECRET} 个字符）")
    if any(not 0x21 <= ord(c) <= 0x7E for c in text):
        raise SettingsError(f"{name} 里有空格、换行或非英文字符，请重新复制")
    if field == "webhook" and text:
        try:
            parts = urlsplit(text)
            host, port = parts.hostname, parts.port
        except ValueError:
            raise SettingsError(f"{name} 不是一个有效的网址") from None
        if (parts.scheme != "https" or host not in WEBHOOK_HOSTS or "@" in parts.netloc or port is not None):
            raise SettingsError(f"{name} 要是 https:// 开头、主机是 open.larksuite.com 或 open.feishu.cn、不带账号密码与端口的地址")
    return text


def _norm_secrets(group: str, secrets: Any) -> dict[str, str]:
    """只返回「带了字符串」的字段：没带 / ``None`` 都不在结果里（= 沿用）。"""
    if secrets is None:
        return {}
    if not isinstance(secrets, dict):
        raise SettingsError("secrets 要是一个对象")
    if any(k not in SECRET_FIELDS[group] for k in secrets):
        raise SettingsError("secrets 里有这一组没有的密钥字段")
    for k, v in secrets.items():
        if v is not None and not isinstance(v, str):
            raise SettingsError(f"{group}.{k} 要是字符串或 null")
    return {k: v for k, v in secrets.items() if v is not None}


def plan_save(conn: sqlite3.Connection, base: Settings, group: str, values: Any, secrets: Any) -> Change:
    """校验并算出「如果保存会是什么样」，不写库。"""
    if group not in GROUPS:
        raise UnknownGroup(group)
    secret_fields = SECRET_FIELDS[group]
    if secret_fields and not secret_store_ready(base):
        raise SettingsError(_NEED_KEY, status=409)
    new_values = _norm_values(group, values, conn)
    given = _norm_secrets(group, secrets)
    current = resolve(conn, base)[group]
    unreadable = current.state != "ok"

    out: dict[str, str] = {}
    replaced: set[str] = set()
    cleared: set[str] = set()
    copied: set[str] = set()
    kept: set[str] = set()  # 沿用来的、非空的
    for f in secret_fields:
        old = current.secrets.get(f, "")
        if f not in given:
            if unreadable:
                # 库里那段解不开的密文随这次保存丢掉：没重填的当空
                out[f] = ""
                cleared.add(f)
            else:
                out[f] = old
                if old:
                    kept.add(f)
                    if current.source != "db":
                        copied.add(f)
            continue
        new = _secret(group, f, given[f])
        out[f] = new
        if not new:
            if old or unreadable:
                cleared.add(f)
        elif new != old:
            replaced.add(f)

    # 去向变了、密钥却是沿用的：原来那把会被送到别处
    if kept and any(new_values[f] != current.values.get(f) for f in DESTINATION_FIELDS[group]):
        raise SettingsError(_DESTINATION_MSG[group], status=409)

    if "webhook" in secret_fields:
        hook = out["webhook"]
        sign_given = "webhook_secret" in given
        if not hook and sign_given and out["webhook_secret"]:
            raise SettingsError(f"{group}.webhook_secret：没有 webhook 地址，签名密钥无处可用")
        if out["webhook_secret"] and not sign_given and (not hook or hook != current.secrets.get("webhook", "")):
            # 地址没了 / 换了：原来的签名密钥对不上新地址
            out["webhook_secret"] = ""
            copied.discard("webhook_secret")
            cleared.add("webhook_secret")

    changed = tuple({"field": f, "old": current.values.get(f), "new": new_values[f]}
                    for f in VALUE_FIELDS[group] if new_values[f] != current.values.get(f))

    def ordered(names: set[str]) -> tuple[str, ...]:
        return tuple(f for f in secret_fields if f in names)

    noop = current.source == "db" and not unreadable and not changed and not replaced and not cleared
    return Change(group, current.source, new_values, out, changed,
                  ordered(replaced), ordered(cleared), ordered(copied), noop)


def _own_transaction(conn: sqlite3.Connection) -> bool:
    """调用方没开事务就自己开一个（写行与记审计要么都在、要么都不在）。"""
    if conn.in_transaction:
        return False
    conn.execute("BEGIN IMMEDIATE")
    return True


def save(conn: sqlite3.Connection, base: Settings, change: Change, *,
         actor: str, now: datetime.datetime | None = None) -> GroupView:
    """把 ``plan_save`` 算出来的写进库并记审计。什么都没变（``noop``）就不写、不记，直接给视图。"""
    if change.noop:
        return view(conn, base, change.group)
    present = {f: v for f, v in change.secrets.items() if v}
    sealed = None
    if present:
        key = secretbox.parse_key(base.secret_key)
        if key is None:
            raise SettingsError(_NEED_KEY, status=409)
        sealed = secretbox.seal(key, json.dumps(present, ensure_ascii=False, sort_keys=True), aad=aad(change.group))
    data = json.dumps(change.values, ensure_ascii=False, sort_keys=True)
    own = _own_transaction(conn)
    try:
        conn.execute(
            "INSERT INTO app_setting (group_key, data, secrets, updated_at, updated_by) VALUES (?,?,?,?,?) "
            "ON CONFLICT(group_key) DO UPDATE SET data = excluded.data, secrets = excluded.secrets, "
            "updated_at = excluded.updated_at, updated_by = excluded.updated_by",
            (change.group, data, sealed, audit.now_iso(now), actor),
        )
        audit.record(conn, actor=actor, action="settings_update", now=now, detail={
            "group": change.group,
            "from": change.source_before,
            "changed": list(change.changed),
            "secrets_replaced": list(change.secrets_replaced),
            "secrets_cleared": list(change.secrets_cleared),
            "secrets_copied": list(change.secrets_copied),
        })
    except BaseException:
        if own:
            conn.rollback()
        raise
    if own:
        conn.commit()
    return view(conn, base, change.group)


def reset(conn: sqlite3.Connection, base: Settings, group: str, *,
          actor: str, now: datetime.datetime | None = None) -> bool:
    """删掉这一组的行，回到部署配置。删到了返回 ``True`` 并记审计，本来就没有返回 ``False``。

    **不看主密钥**：主密钥丢了时，这是读不出来的组唯一的退路。
    """
    if group not in GROUPS:
        raise UnknownGroup(group)
    own = _own_transaction(conn)
    try:
        deleted = conn.execute("DELETE FROM app_setting WHERE group_key = ?", (group,)).rowcount > 0
        if deleted:
            audit.record(conn, actor=actor, action="settings_reset", detail={"group": group}, now=now)
    except BaseException:
        if own:
            conn.rollback()
        raise
    if own:
        conn.commit()
    return deleted


def candidate(conn: sqlite3.Connection, base: Settings, change: Change) -> Settings:
    """保存之后 ``effective`` 会是什么样，不写库：别的组照 ``resolve``，这一组按 ``change``。"""
    states = resolve(conn, base)
    states[change.group] = GroupState(change.group, "db", "ok", dict(change.values), dict(change.secrets))
    return compose(base, states)


def scrub(text: str, secrets: Iterable[str]) -> str:
    """把报错文本里的密钥原文换成 ``***``（长度不到 4 的不换，免得误伤）。

    值是网址时，它最后一段路径（长度 ≥ 8）也一并换掉——上游报错有时只带地址的后半截。
    """
    pieces: set[str] = set()
    for s in secrets:
        if not isinstance(s, str) or len(s) < 4:
            continue
        pieces.add(s)
        if s.startswith(("http://", "https://")):
            try:
                tail = urlsplit(s).path.rstrip("/").rsplit("/", 1)[-1]
            except ValueError:
                continue
            if len(tail) >= 8:
                pieces.add(tail)
    for piece in sorted(pieces, key=len, reverse=True):  # 长的先换：整个地址先于它的尾巴
        text = text.replace(piece, "***")
    return text
