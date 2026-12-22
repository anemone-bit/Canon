"""知识库规范：库根目录的 ``canon.toml``。

**没有这个文件也能用**：任意目录结构的 markdown 都能索引、检索、阅读，顶层目录就是分区。
写了它，就能声明分区（目录叫什么、放哪类文档、必填哪些字段）、受保护目录，以及每条写入规则的松紧。
完整说明见 ``docs/conventions.md``。

规范跟着文档一起进 git，每次建索引时读一遍、原文存进索引库的 ``meta``（键 ``layout``）；其余模块
一律用 ``layout_of(conn)`` 取——索引与它所依据的规范永远是同一版，web / CLI / 钩子几个进程看到的也一致。
"""

from __future__ import annotations

import sqlite3
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

CONFIG_NAME = "canon.toml"
#: 根级文档的分区名，与 ``core.scopes.ROOT`` 同一个写法
ROOT_ZONE = "."

#: 文档类型。``api`` / ``table`` 从标题抽结构（``parse/structure.py``），``service`` 是服务档案
KINDS = ("doc", "api", "table", "service")

#: 可以在 ``[rules]`` 里调松紧的写入规则与各自的默认级别。路径闸门（``path_allowed``）不在这里：
#: 它挡的是写到库外、写进受保护目录，任何配置都不能关
DEFAULT_RULES: dict[str, str] = {
    "unique_filename": "error",
    "clean_filename": "warn",
    "frontmatter_fields": "error",
    "links_resolve": "error",
    "no_sensitive": "error",
    "paired_changes": "warn",
    "inbound_links": "error",
}
LEVELS = ("error", "warn", "off")

DEFAULT_VERIFIED = ("源码核实", "verified")


class LayoutError(ValueError):
    """``canon.toml`` 写错了。消息给维护知识库的人看，要说清哪一处、该怎么写。"""


@dataclass(frozen=True, slots=True)
class Section:
    """一个分区 = 一个目录（可以多级）。"""

    path: str
    label: str = ""
    kind: str = "doc"
    #: 新文档的 frontmatter 必填字段（在全库必填之外再加）
    required: tuple[str, ...] = ()
    #: 下一级目录名就是服务名（``apis/<服务>/…``），据此把文档挂到服务上
    by_service: bool = False
    #: 文件名允许带日期前缀（周报、排查记录这类按日期归档的）
    dated: bool = False
    #: 界面上的读者层角标，纯展示，不参与权限
    tier: str = ""


@dataclass(frozen=True, slots=True)
class Layout:
    name: str = ""
    sections: tuple[Section, ...] = ()
    #: 全库新文档都必填的 frontmatter 字段
    required: tuple[str, ...] = ()
    #: 受保护目录：照常索引（给不给看由角色决定），但站内与 MCP 一律不能写，别的文档也不许引用
    protected: tuple[str, ...] = ()
    #: 不属于知识库的路径：不索引、不可写
    ignore: tuple[str, ...] = ()
    rules: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_RULES), hash=False)
    #: ``evidence`` 字段写成这些值，才算「已核实」
    verified: tuple[str, ...] = DEFAULT_VERIFIED

    def section_for(self, path: str) -> Section | None:
        """这个路径（文档或目录）落在哪个声明过的分区里：最长的那个赢。"""
        best: Section | None = None
        for s in self.sections:
            if _under(path, s.path) and (best is None or len(s.path) > len(best.path)):
                best = s
        return best

    def zone_for(self, path: str) -> str:
        """文档路径 → 分区名。分区名就是目录：声明过的分区 > 顶层目录 > 根级 ``.``。"""
        if "/" not in path:
            return ROOT_ZONE
        hit = self.section_for(path)
        return hit.path if hit else path.split("/", 1)[0]

    def kind_for(self, path: str, declared: Any = None) -> str:
        """文档类型：frontmatter 里的 ``kind`` 优先，其次看分区，都没有就是普通文档。"""
        if isinstance(declared, str) and declared.strip().lower() in KINDS:
            return declared.strip().lower()
        hit = self.section_for(path)
        return hit.kind if hit else "doc"

    def required_for(self, path: str | None) -> tuple[str, ...]:
        hit = self.section_for(path) if path else None
        extra = hit.required if hit else ()
        return tuple(dict.fromkeys(self.required + extra))

    def tier_for(self, directory: str) -> str:
        hit = self.section_for(directory)
        return hit.tier if hit else ""

    def is_protected(self, path: str) -> bool:
        return any(_under(path.lower(), p.lower()) for p in self.protected)

    def is_ignored(self, path: str) -> bool:
        return any(_under(path.lower(), p.lower()) for p in self.ignore)

    def level(self, rule: str) -> str:
        return self.rules.get(rule, DEFAULT_RULES.get(rule, "error"))


#: 没有 ``canon.toml`` 时用的规范
FREE = Layout()


_GUIDE_NAMES = {"README.md", "index.md", "AGENTS.md", "CLAUDE.md"}


def is_index_page(path: str) -> bool:
    """各目录都可以有一篇的说明页（README、index……）：不受「文件名全库唯一」限制。"""
    return path.rsplit("/", 1)[-1] in _GUIDE_NAMES


def is_guide(path: str) -> bool:
    """说明类文档：库根的文档、各目录的 README / index、以 ``00-`` 开头的。

    它们讲的是「这个库 / 这个目录怎么用」：不要求 frontmatter，不算过期，也不算孤儿。
    """
    name = path.rsplit("/", 1)[-1]
    return "/" not in path or is_index_page(path) or name.startswith("00-")


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


# ── 解析 ─────────────────────────────────────────────────────────

_TOP = {"version", "name", "required", "protected", "ignore", "section", "rules", "provenance"}
_SECTION = {"path", "label", "kind", "required", "by_service", "dated", "tier"}
_PROVENANCE = {"verified"}


def _unknown(where: str, got: Mapping[str, Any], known: set[str]) -> None:
    extra = sorted(set(got) - known)
    if extra:
        raise LayoutError(f"{where}不认识的字段：{'、'.join(extra)}（可用：{'、'.join(sorted(known))}）")


def _text(where: str, value: Any) -> str:
    if not isinstance(value, str):
        raise LayoutError(f"{where}要写成字符串")
    return value.strip()


def _flag(where: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise LayoutError(f"{where}要写 true 或 false")
    return value


def _texts(where: str, value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise LayoutError(f'{where}要写成字符串列表，例如 ["updated"]')
    return tuple(dict.fromkeys(v.strip() for v in value if v.strip()))


def _path(where: str, value: Any) -> str:
    text = _text(where, value).replace("\\", "/").strip("/")
    parts = text.split("/")
    if not text or any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        raise LayoutError(f"{where}要写库内的相对目录，不能是空、. / .. 或以 . 开头的段：{value!r}")
    return text


def _paths(where: str, value: Any) -> tuple[str, ...]:
    return tuple(dict.fromkeys(_path(where, v) for v in _texts(where, value)))


def _section(index: int, raw: Any) -> Section:
    where = f"第 {index} 个 [[section]] 的 "
    if not isinstance(raw, dict):
        raise LayoutError("section 要写成 [[section]] 表")
    _unknown(f"第 {index} 个 [[section]] 有", raw, _SECTION)
    if "path" not in raw:
        raise LayoutError(f"第 {index} 个 [[section]] 缺 path")
    kind = _text(where + "kind ", raw.get("kind", "doc")).lower()
    if kind not in KINDS:
        raise LayoutError(f"{where}kind 只能是 {' / '.join(KINDS)}，写的是 {kind!r}")
    return Section(
        path=_path(where + "path ", raw["path"]),
        label=_text(where + "label ", raw.get("label", "")),
        kind=kind,
        required=_texts(where + "required ", raw.get("required", [])),
        by_service=_flag(where + "by_service ", raw.get("by_service", False)),
        dated=_flag(where + "dated ", raw.get("dated", False)),
        tier=_text(where + "tier ", raw.get("tier", "")),
    )


def parse_layout(text: str) -> Layout:
    """``canon.toml`` 的原文 → ``Layout``。空文本 = 没有规范；写错了抛 ``LayoutError``。

    不认识的字段当错误报，不静默忽略：把 ``required`` 拼错成 ``require`` 却什么都没发生，最难查。
    """
    if not text.strip():
        return FREE
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise LayoutError(f"不是合法的 TOML：{exc}") from exc
    _unknown("", data, _TOP)
    if data.get("version", 1) != 1:
        raise LayoutError(f"version 只支持 1，写的是 {data['version']!r}")
    raw_sections = data.get("section", [])
    if not isinstance(raw_sections, list):
        raise LayoutError("分区要写成 [[section]]（两层方括号）")
    sections = tuple(_section(i, s) for i, s in enumerate(raw_sections, 1))
    seen: set[str] = set()
    for s in sections:
        if s.path in seen:
            raise LayoutError(f"分区 {s.path} 写了两次")
        seen.add(s.path)

    raw_rules = data.get("rules", {})
    if not isinstance(raw_rules, dict):
        raise LayoutError("rules 要写成 [rules] 表")
    _unknown("[rules] 有", raw_rules, set(DEFAULT_RULES))
    for rule, level in raw_rules.items():
        if level not in LEVELS:
            raise LayoutError(f"[rules] 的 {rule} 只能是 {' / '.join(LEVELS)}，写的是 {level!r}")

    prov = data.get("provenance", {})
    if not isinstance(prov, dict):
        raise LayoutError("provenance 要写成 [provenance] 表")
    _unknown("[provenance] 有", prov, _PROVENANCE)
    return Layout(
        name=_text("name ", data.get("name", "")),
        sections=sections,
        required=_texts("required ", data.get("required", [])),
        protected=_paths("protected ", data.get("protected", [])),
        ignore=_paths("ignore ", data.get("ignore", [])),
        rules={**DEFAULT_RULES, **raw_rules},
        verified=_texts("[provenance] 的 verified ", prov["verified"]) if "verified" in prov else DEFAULT_VERIFIED,
    )


# ── 取用 ─────────────────────────────────────────────────────────

META_LAYOUT = "layout"
META_LAYOUT_ERROR = "layout_error"


def read_config(root: Path | str) -> str:
    """库根的 ``canon.toml`` 原文；没有这个文件（或它是个符号链接）返回空串。"""
    path = Path(root) / CONFIG_NAME
    if path.is_symlink() or not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise LayoutError(f"读不了：{type(exc).__name__}（要存成 UTF-8）") from exc


@lru_cache(maxsize=16)
def _cached(text: str) -> Layout:
    return parse_layout(text)


def stored_text(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (META_LAYOUT,)).fetchone()
    return "" if row is None else row["value"]


def layout_of(conn: sqlite3.Connection) -> Layout:
    """当前索引所依据的规范。还没建过索引就是 ``FREE``。存进去的都是解析得过的，不会抛。"""
    return _cached(stored_text(conn))
