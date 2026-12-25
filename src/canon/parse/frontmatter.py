"""YAML frontmatter 的切分、解析与字段规范化。

手写的 frontmatter 常有不是合法 YAML 的（最常见的是
``area: -`` 被 YAML 当成序列起始）。它们仍然携带有用的字段，所以
YAML 失败时回退到逐行标量解析，并把错误留在 ``Frontmatter.error`` 里，
让库健康页能暴露它，而不是静默丢字段。
"""

from __future__ import annotations

import datetime
import json
import re
from dataclasses import dataclass, field
from typing import Any

import yaml

_FM_RE = re.compile(r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", re.DOTALL)
_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):[ \t]*(.*)$")
_ISO_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")


@dataclass(frozen=True, slots=True)
class Frontmatter:
    present: bool
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


def parse_frontmatter(text: str) -> tuple[Frontmatter, str]:
    """切出 frontmatter，返回 (Frontmatter, 剩余正文)。"""
    m = _FM_RE.match(text)
    if not m:
        return Frontmatter(present=False), text
    block = m.group(1)
    body = text[m.end() :]
    try:
        data = yaml.safe_load(block)
    except Exception as exc:  # noqa: BLE001 —— 任何 YAML 异常都回退，不能中断索引
        return (
            Frontmatter(
                present=True, data=_fallback_parse(block), error=str(exc).split("\n")[0]
            ),
            body,
        )
    if data is None:
        return Frontmatter(present=True, data={}), body
    if not isinstance(data, dict):
        return (
            Frontmatter(
                present=True,
                data={},
                error=f"frontmatter 不是映射，而是 {type(data).__name__}",
            ),
            body,
        )
    return Frontmatter(present=True, data=data), body


def _fallback_parse(block: str) -> dict[str, Any]:
    """只认顶层 ``key: 标量``，缩进行与列表项一律忽略。"""
    out: dict[str, Any] = {}
    for line in block.split("\n"):
        if line[:1] in (" ", "\t", "#", "-", ""):
            continue
        m = _KEY_RE.match(line.rstrip("\r"))
        if m:
            out[m.group(1)] = m.group(2).rstrip(" \t")
    return out


def scalar(value: Any) -> str | None:
    """把 frontmatter 值压成一个可入库的字符串列。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()[:10]
    if isinstance(value, (list, tuple)):
        parts = [p for p in (scalar(v) for v in value) if p]
        return ", ".join(parts) or None
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, default=str)
    s = str(value).strip()
    return s or None


def iso_date(value: Any) -> str | None:
    """只承认 ``YYYY-MM-DD`` 开头的值，其余返回 None（宁缺毋错）。"""
    if value is None:
        return None
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()[:10]
    m = _ISO_RE.match(str(value).strip())
    if not m:
        return None
    try:
        datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    return m.group(0)


def evidence_category(value: Any) -> str | None:
    """``实库提取(自动)——细节`` → ``实库提取(自动)``。"""
    s = scalar(value)
    if s is None:
        return None
    return s.split("——")[0].strip() or None
