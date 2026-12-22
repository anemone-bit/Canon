"""技能包的凭据扫描：标出来，不自动删。纯函数。

规则宁可多报：多报的代价是上传者多勾一下，漏报的代价是凭据流出去。
命中只记打码后的样子（前 4 个字符 + 长度）——这份结果会存库、会给审核人看，
**任何地方都不放原文**。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath

#: 超过这个大小的文件不扫（按文本看不动；剥离与大小检查在别处）
TEXT_MAX_BYTES = 1024 * 1024

RULES: tuple[str, ...] = (
    "private_key",
    "aws_key",
    "openai_key",
    "github_token",
    "gitlab_token",
    "slack_token",
    "assignment",
    "bearer",
    "url_credentials",
)


@dataclass(frozen=True, slots=True)
class Finding:
    path: str
    line: int
    rule: str
    masked: str

    def as_dict(self) -> dict:
        return {"path": self.path, "line": self.line, "rule": self.rule, "masked": self.masked}


def mask(secret: str) -> str:
    """只露前 4 个字符和长度。"""
    return f"{secret[:4]}…（共 {len(secret)} 位）"


def is_placeholder(value: str) -> bool:
    """明显的占位值：空串、``...``、``<…>``、``xxx``、``changeme``、``your_…`` / ``your-…``、``${…}``、全是同一个字符。"""
    v = value.strip()
    if not v:
        return True
    low = v.lower()
    if low == "..." or set(low) == {"x"} or low == "changeme":
        return True
    if low.startswith(("your_", "your-")):
        return True
    if v.startswith("<") and v.endswith(">"):
        return True
    if v.startswith("${") and v.endswith("}"):
        return True
    return len(set(v)) == 1


# ── 规则 ────────────────────────────────────────────────────────────────

#: 固定前缀的密钥：整条命中即是（规则名, 正则）。前面不许紧挨着字母数字（``task-…`` 里的 ``sk-`` 不算）。
_PREFIXED: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")),
    ("aws_key", re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9])")),
    ("openai_key", re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}")),
    (
        "github_token",
        re.compile(r"(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})"),
    ),
    ("gitlab_token", re.compile(r"(?<![A-Za-z0-9])glpat-[A-Za-z0-9_-]{20,}")),
    ("slack_token", re.compile(r"(?<![A-Za-z0-9])xox[bpaors]-[A-Za-z0-9-]{10,}")),
)

_KEYWORDS = "password|passwd|pwd|secret|token|api_key|apikey|cookie|sessionid|authorization"
#: 键名里含关键词，后面（可选的引号）接 ``=`` / ``:``，再接值。分隔符也认带类型标注的写法
#: （``password: str = "…"``、``const token: string = "…"``）：先试「冒号 + 类型 + 等号」，不成再试单个 ``=`` / ``:``。
#: 值三选一：双引号字面量、单引号字面量、不带引号的一段（后者只在配置类文件里认，见 ``_assignment``；
#: 到 ``, ; } ]`` 为止，免得吞掉同一行后面的内容）。
#: 关键词前面不再放字符类——否则一整行字母数字会让回溯变成平方。
_ASSIGN = re.compile(
    rf"(?:{_KEYWORDS})[A-Za-z0-9_.-]{{0,64}}[\"']?"
    r"(?:\s*:\s*[A-Za-z_][A-Za-z0-9_.\[\]|<>?, ]{0,60}?\s*=(?!=)|\s*[:=])\s*"
    r"(?:\"(?P<dq>[^\"]*)\"|'(?P<sq>[^']*)'|(?P<bare>(?:\$\{[^}]{0,200}\}|[^\s\"',;}\]])(?:\$\{[^}]{0,200}\}|[^,;}\]]){0,300}))",
    re.IGNORECASE,
)
_BEARER = re.compile(r"\bBearer\s+(?P<v>[A-Za-z0-9._~+/=-]{20,})", re.IGNORECASE)
_URL_CRED = re.compile(r"(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]*://[^\s/:@\"']+:(?P<v>[^\s/@\"']+)@")

_CONFIG_EXT = frozenset({".toml", ".ini", ".cfg", ".conf", ".properties", ".yaml", ".yml", ".env", ".json"})

#: 一行太长（压缩过的 js 之类）时分段扫，避免正则在超长行上退化
_WINDOW = 4096
_OVERLAP = 256


def _is_config_file(path: str) -> bool:
    name = PurePosixPath(path.replace("\\", "/")).name.lower()
    return name.startswith(".env") or PurePosixPath(name).suffix in _CONFIG_EXT


#: 不带引号时这些是 JSON / YAML 的字面量，不是凭据
_BARE_LITERALS = frozenset({"null", "none", "nil", "true", "false", "undefined"})


def _assignment(segment: str, bare_ok: bool) -> str | None:
    """赋值形态的第一处命中（值的原文）。引号里的字面量优先于配置文件里不带引号的值。

    不带引号的值不被接受时，从它的开头继续往后找——同一行后面还可能有带引号的字面量
    （``connect(token=tok, password="…")``、压缩过的 js）。
    """
    bare_hit: str | None = None
    pos = 0
    while (m := _ASSIGN.search(segment, pos)) is not None:
        quoted = m.group("dq") if m.group("dq") is not None else m.group("sq")
        if quoted is not None:
            if not is_placeholder(quoted):
                return quoted
            pos = m.end()
            continue
        pos = m.start("bare")
        if bare_ok and bare_hit is None:
            # 去掉 `` # 行尾注释``；``<your token>`` 这种带空格的占位才认得出来
            value = re.split(r"\s#", m.group("bare"), maxsplit=1)[0].strip()
            if not is_placeholder(value) and value.lower() not in _BARE_LITERALS:
                bare_hit = value
    return bare_hit


def _scan_segment(segment: str, bare_ok: bool) -> dict[str, str]:
    """一段文本里每条规则的第一处命中 → ``{规则: 命中的原文}``。"""
    hits: dict[str, str] = {}
    for rule, pattern in _PREFIXED:
        m = pattern.search(segment)
        if m:
            hits[rule] = m.group(0)
    value = _assignment(segment, bare_ok)
    if value is not None:
        hits["assignment"] = value
    for m in _BEARER.finditer(segment):
        if not is_placeholder(m.group("v")):
            hits["bearer"] = m.group("v")
            break
    for m in _URL_CRED.finditer(segment):
        if not is_placeholder(m.group("v")):
            hits["url_credentials"] = m.group("v")
            break
    return hits


def _segments(line: str) -> Iterable[str]:
    if len(line) <= _WINDOW:
        yield line
        return
    step = _WINDOW - _OVERLAP
    for start in range(0, len(line), step):
        yield line[start : start + _WINDOW]


def scan_text(path: str, text: str) -> list[Finding]:
    """逐行扫一个文本文件。每行每条规则至多一条；行号从 1 起；``masked`` 里没有原文。"""
    bare_ok = _is_config_file(path)
    findings: list[Finding] = []
    for number, raw in enumerate(text.split("\n"), start=1):
        line = raw.rstrip("\r")
        hits: dict[str, str] = {}
        for segment in _segments(line):
            for rule, secret in _scan_segment(segment, bare_ok).items():
                hits.setdefault(rule, secret)
        for rule in RULES:
            if rule in hits:
                findings.append(Finding(path, number, rule, mask(hits[rule])))
    return findings


def scan(entries: Iterable[tuple[str, bytes]]) -> list[Finding]:
    """扫一批 ``(路径, 字节)``。超过 ``TEXT_MAX_BYTES`` 的、解不成 UTF-8 的（二进制）直接跳过。"""
    findings: list[Finding] = []
    for path, data in entries:
        if len(data) > TEXT_MAX_BYTES:
            continue
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            continue
        findings.extend(scan_text(path, text))
    return findings
