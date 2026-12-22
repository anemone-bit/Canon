"""技能的名字、版本号、``SKILL.md`` frontmatter 与安装卡：纯函数。

安装卡 = ``canon-skill.toml`` 的字段（八个）。解析失败、类型不对、超长一律 ``CardError``，
能指出行号的带 ``line``——预检不猜，作者照着行号改。
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable, Mapping
from typing import Any

from canon.parse.frontmatter import parse_frontmatter

#: 会和 ``/api/skills/…``、``/skills/upload`` 路由撞的名字
RESERVED_NAMES = frozenset({"upload", "uploads", "dl", "install-prompt"})
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")

CHANGES_MAX, ITEM_MAX, SETUP_MAX, CHECK_MAX, TODO_MAX, LIST_MAX = 500, 200, 4000, 500, 500, 20

_SEMVER = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_TOML_LINE = re.compile(r"\(at line (\d+)")

#: 安装卡的八个字段（顺序即 ``SkillCard`` 的顺序）
_FIELDS = ("version", "changes", "needs_canon", "requires", "setup", "check", "user_todo", "recommends")


class CardError(ValueError):
    """技能包的名字 / 版本 / 安装卡不合格。``line`` 是出问题的行号（知道的话）。"""

    def __init__(self, message: str, line: int | None = None) -> None:
        super().__init__(message)
        self.line = line


# ── 版本号 ──────────────────────────────────────────────────────────────


def parse_semver(text: Any) -> tuple[int, int, int] | None:
    """只认 ``主.次.修订``，每段无前导零；别的（``v1.2.0``、``1.2``、``1.2.0-beta``）一律 None。"""
    if not isinstance(text, str):
        return None
    m = _SEMVER.fullmatch(text)
    if m is None:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def suggest_version(used: Iterable[str]) -> str:
    """建议的下一个版本号：没有用过的 → ``1.0.0``；否则最大者的修订号加一。不合格的串不参与。"""
    parsed = [v for v in (parse_semver(u) for u in used) if v is not None]
    if not parsed:
        return "1.0.0"
    major, minor, patch = max(parsed)
    return f"{major}.{minor}.{patch + 1}"


def version_file(text: str) -> str | None:
    """根上 ``VERSION`` 文件：strip 后是合法版本号才返回。"""
    value = text.lstrip("﻿").strip()
    return value if parse_semver(value) is not None else None


# ── SKILL.md ────────────────────────────────────────────────────────────


def skill_md_meta(text: str) -> tuple[str, str, str]:
    """``SKILL.md`` → ``(name, description, 正文)``；frontmatter 缺失、name / description 不合格都报 ``CardError``。"""
    fm, body = parse_frontmatter(text.lstrip("﻿"))
    if not fm.present:
        raise CardError("SKILL.md 缺少 frontmatter（文件开头要有 --- 包着的 name 与 description）")
    raw_name = fm.data.get("name")
    if raw_name is None or (isinstance(raw_name, str) and not raw_name.strip()):
        raise CardError("SKILL.md 的 frontmatter 缺少 name")
    if not isinstance(raw_name, str):
        raise CardError("SKILL.md 的 name 必须是字符串")
    name = raw_name.strip()
    if not NAME_RE.fullmatch(name):
        raise CardError(
            f"技能名「{name}」不合格：只能用小写字母、数字、连字符，以字母或数字开头，不超过 64 个字符"
        )
    if name in RESERVED_NAMES:
        raise CardError(f"技能名「{name}」是保留名，换一个")
    raw_desc = fm.data.get("description")
    if raw_desc is None or (isinstance(raw_desc, str) and not raw_desc.strip()):
        raise CardError("SKILL.md 的 frontmatter 缺少 description（agent 靠它判断什么时候用这个技能）")
    if not isinstance(raw_desc, str):
        raise CardError("SKILL.md 的 description 必须是字符串")
    return name, raw_desc.strip(), body


# ── 安装卡 ──────────────────────────────────────────────────────────────


def _problem(key: str, value: Any) -> str | None:
    """一个字段的问题（一句话）；没问题 None。只管类型、长度、条数；版本号的格式另算。"""
    if key == "version":
        return None if isinstance(value, str) else "version 必须是字符串"
    if key == "needs_canon":
        return None if isinstance(value, bool) else "needs_canon 必须是 true 或 false"
    if key in ("changes", "setup", "check"):
        limit = {"changes": CHANGES_MAX, "setup": SETUP_MAX, "check": CHECK_MAX}[key]
        if not isinstance(value, str):
            return f"{key} 必须是字符串"
        if len(value) > limit:
            return f"{key} 最多 {limit} 个字（现在 {len(value)} 个）"
        return None
    # 三个列表
    limit = {"requires": ITEM_MAX, "user_todo": TODO_MAX, "recommends": ITEM_MAX}[key]
    if not isinstance(value, list) or not all(isinstance(i, str) for i in value):
        return f"{key} 必须是字符串列表"
    if len(value) > LIST_MAX:
        return f"{key} 最多 {LIST_MAX} 条（现在 {len(value)} 条）"
    for number, item in enumerate(value, start=1):
        if len(item) > limit:
            return f"{key} 第 {number} 条最多 {limit} 个字（现在 {len(item)} 个）"
        if key == "recommends" and not NAME_RE.fullmatch(item):
            return f"{key} 第 {number} 条「{item[:40]}」不是合法的技能名"
    return None


def _key_line(text: str, key: str) -> int | None:
    """``key = …`` 出现在 TOML 文本的第几行（1 起）；找不到 None。"""
    pattern = re.compile(rf"^\s*[\"']?{re.escape(key)}[\"']?\s*=")
    for number, line in enumerate(text.split("\n"), start=1):
        if pattern.match(line):
            return number
    return None


def parse_toml(text: str) -> dict:
    """``canon-skill.toml`` → 只含认识的字段的字典（文件里没写的键不出现）；不合格 ``CardError``（带行号）。"""
    try:
        data = tomllib.loads(text.lstrip("﻿"))
    except tomllib.TOMLDecodeError as exc:
        message = str(exc)
        m = _TOML_LINE.search(message)
        if m:
            line: int | None = int(m.group(1))
        elif "end of document" in message:
            line = len(text.split("\n"))
        else:
            line = None
        where = f"第 {line} 行：" if line else ""
        raise CardError(f"canon-skill.toml 解析失败，{where}{message}", line) from exc
    out: dict[str, Any] = {}
    for key in _FIELDS:
        if key not in data:
            continue
        value = data[key]
        problem = _problem(key, value)
        if problem is None and key == "version" and parse_semver(value) is None:
            problem = f"version「{str(value)[:40]}」不是 主.次.修订 三段数字（如 1.2.0）"
        if problem is not None:
            line = _key_line(text, key)
            where = f"第 {line} 行：" if line else ""
            raise CardError(f"canon-skill.toml {where}{problem}", line)
        out[key] = value
    return out


def validate(card: Mapping) -> list[str]:
    """表单来的安装卡：逐条问题（类型、长度、条数）；认不得的键忽略。"""
    problems: list[str] = []
    for key in _FIELDS:
        if key in card:
            problem = _problem(key, card[key])
            if problem is not None:
                problems.append(problem)
    return problems


_DEFAULTS: dict[str, Any] = {
    "version": "",
    "changes": "",
    "needs_canon": False,
    "requires": [],
    "setup": "",
    "check": "",
    "user_todo": [],
    "recommends": [],
}


def _clean(key: str, value: Any) -> Any:
    """一个字段取自己的类型，类型不对退回默认；列表复制一份，不与入参共享。"""
    default = _DEFAULTS[key]
    if isinstance(default, bool):
        return value if isinstance(value, bool) else default
    if isinstance(default, str):
        return value if isinstance(value, str) else default
    if isinstance(value, list):
        return [i for i in value if isinstance(i, str)]
    return []


def normalize(card: Mapping | None) -> dict:
    """补齐八个字段的默认值（``SkillCard`` 的形状）；多余的键丢掉。"""
    card = card or {}
    return {key: _clean(key, card.get(key)) for key in _FIELDS}


def prefill(
    *,
    toml: Mapping | None,
    version_file: str | None,
    previous: Mapping | None,
    suggested: str,
) -> dict:
    """上传页表单的预填。``version``：toml > VERSION 文件 > 建议值；其余逐字段 toml > 上一版 > 默认；
    ``changes`` 只取 toml，不从上一版带。"""
    toml = toml or {}
    previous = previous or {}
    out: dict[str, Any] = {}
    for key in _FIELDS:
        if key == "version":
            out[key] = toml.get("version") or version_file or suggested
        elif key in toml:
            out[key] = toml[key]
        elif key != "changes" and key in previous:
            out[key] = previous[key]
        else:
            out[key] = _DEFAULTS[key]
    return normalize(out)
