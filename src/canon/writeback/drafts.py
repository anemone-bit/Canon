"""预处理草稿：长什么样、怎么套到原文上、过没过期。

草稿只有一种写法：对**目标文档**的一组精确替换 ``[{old, new}]``，外加它基于的版本号（= 预处理那一刻
这篇的 ``content_version``）。套用、出 diff 一律在「LF、去掉开头 BOM」的文本上做：换行与 BOM 是
写回时引擎管的事——采纳时把替换交给引擎，引擎按文件原来的换行再匹配一遍、再写。

「过期」= 这篇现在的版本不等于草稿基于的版本（文档在那之后被改过 → 409，重新预处理或在最新版上
手动编辑）。过期了照样尽量对当前文本出一份 diff 给人看，但不给 ``content``——不许拿过期的草稿去采纳。
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from canon.core.paths import resolved_rel
from canon.core.version import content_version
from canon.parse.frontmatter import _FM_RE  # 与解析器同一个正则，判「动没动 frontmatter」不另写一套
from canon.writeback.engine import apply_replacements

BOM = "\ufeff"


@dataclass(frozen=True, slots=True)
class Draft:
    replacements: tuple[tuple[str, str], ...]
    #: 草稿基于的版本（预处理那一刻目标文档的 content_version）
    base_version: str
    #: 起草的模型名，署名行 ``Agent: canon-triage (<模型>)`` 用
    model: str | None


@dataclass(frozen=True, slots=True)
class DraftState:
    draft: Draft | None
    #: 草稿套到当前原文之后的全文（LF）。没有草稿、过期、套不上时为 None
    content: str | None
    #: 草稿对当前原文的 unified diff。没有草稿、套不上时为 None
    diff: str | None
    stale: bool
    base_version: str | None


NO_DRAFT = DraftState(None, None, None, False, None)


def draft_of(c: Any) -> Draft | None:
    """一条贡献有没有可用的草稿：预处理做完、判为 text、给了替换、记了基于的版本。"""
    result = c.triage_result or {}
    if c.triage_status != "done" or result.get("route") != "text":
        return None
    draft = result.get("draft")
    raw = draft.get("replacements") if isinstance(draft, dict) else None
    pairs = tuple(
        (str(r.get("old", "")), str(r.get("new", "")))
        for r in raw or []
        if isinstance(r, dict) and r.get("old")
    )
    base = result.get("base_version")
    if not pairs or not isinstance(base, str) or not base:
        return None
    return Draft(pairs, base, result.get("model") or None)


def read_raw(root: Path, path: str) -> bytes | None:
    root = Path(root)
    # 与 agent.tools._raw_doc、/asset、索引器同一道闸——磁盘上的真实落点跟索引记的路径
    # 对不上（符号链接、联接、8.3 短文件名、大小写）就当读不到，绝不读库外或别处的文件
    if resolved_rel(root, path) != path:
        return None
    try:
        return (root / path).read_bytes()
    except OSError:
        return None


def as_text(raw: bytes | None) -> str | None:
    """原始字节 → 套草稿用的文本：UTF-8、LF、去掉开头的 BOM。不是合法 UTF-8 回 None。"""
    if raw is None:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    text = text.replace("\r\n", "\n")
    return text[1:] if text.startswith(BOM) else text


def frontmatter_block(text: str) -> str:
    """开头那段 frontmatter 原文（含两条 ``---``）；没有就是空串。"""
    m = _FM_RE.match(text or "")
    return m.group(0) if m else ""


def apply(text: str, pairs: Any) -> tuple[str | None, str | None]:
    """按顺序依次替换（与引擎同一个函数）。返回（新文本, 问题）。"""
    return apply_replacements(text, tuple(pairs), crlf=False)


def _lines(text: str) -> list[str]:
    # 末尾没有换行的话，difflib 会把这一行和下一行的 +/- 粘在一起——补一个再切
    return (text if text.endswith("\n") or not text else text + "\n").splitlines(keepends=True)


def unified(old: str, new: str, path: str) -> str:
    return "".join(difflib.unified_diff(_lines(old), _lines(new), fromfile=f"a/{path}", tofile=f"b/{path}"))


def state(settings: Any, c: Any, path: str | None) -> DraftState:
    """这条贡献的草稿此刻的样子：对当前原文现算 diff、判过没过期（draft_stale）。

    ``path`` 是目标文档现在的路径（按 basename 查到的）；None = 目标文档已经不在了。
    """
    draft = draft_of(c)
    if draft is None:
        return NO_DRAFT
    raw = read_raw(Path(settings.kb_root), path) if path else None
    text = as_text(raw)
    if raw is None or text is None:
        return DraftState(draft, None, None, True, draft.base_version)
    new, _problem = apply(text, draft.replacements)
    stale = content_version(raw) != draft.base_version
    diff = unified(text, new, path or "") if new is not None else None
    content = None if stale or new is None else new
    return DraftState(draft, content, diff, stale, draft.base_version)
