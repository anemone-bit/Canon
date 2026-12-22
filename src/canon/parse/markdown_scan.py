"""Obsidian 风格 markdown 的扫描：wiki 链接、标题、小节。

剥离代码时用等长空行替换而不是删行，行号才能保持真实——链接的行号要
回填到库里，供阅读端定位。行号一律 0 起。
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from urllib.parse import unquote

_FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
# 反引号数量要成对匹配：``[[crm-xxx]]`` 这种双反引号写法在规则文档里很常见，
# 只认单反引号会把 `` 当成一对空 span，把里面的示例链接当成真链接（库健康里
# 那三条「断链」就是这么来的）。
_INLINE_RE = re.compile(r"(`+)[^\n]*?\1")
_LINK_RE = re.compile(r"(!?)\[\[([^\[\]]*)\]\]")
#: 普通的 markdown 链接与图片：``[字](地址 "标题")``。方括号里允许再套一层（徽章：链接里放一张图）
MD_LINK_RE = re.compile(
    r"(!?)\[((?:[^\[\]\n]|!?\[[^\[\]\n]*\])*)\]"
    r"\(([ \t]*)(<[^<>\n]*>|(?:[^\s()<>]|\([^\s()]*\))+)((?:[ \t]+(?:\"[^\"\n]*\"|'[^'\n]*'))?[ \t]*)\)"
)
_SCHEME_RE = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)")
_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*$")


@dataclass(frozen=True, slots=True)
class WikiLink:
    raw: str
    target: str
    section: str | None
    alias: str | None
    embed: bool
    form: str
    line: int


@dataclass(frozen=True, slots=True)
class Section:
    heading: str
    level: int
    start_line: int
    end_line: int
    text: str


def _fence_mask(lines: list[str]) -> list[bool]:
    """逐行标记是否处在代码围栏内（围栏行本身也算）。"""
    mask = [False] * len(lines)
    marker: str | None = None
    for i, line in enumerate(lines):
        m = _FENCE_RE.match(line)
        if marker is None:
            if m:
                marker = m.group(1)[0] * 3
                mask[i] = True
            continue
        mask[i] = True
        if m and line.strip().startswith(marker):
            marker = None
    return mask


def strip_code(text: str) -> str:
    """抹掉围栏代码块与内联代码，行数与行号不变。"""
    lines = text.split("\n")
    mask = _fence_mask(lines)
    return "\n".join(
        "" if masked else _INLINE_RE.sub("", line) for line, masked in zip(lines, mask, strict=True)
    )


def extract_wiki_links(body: str) -> list[WikiLink]:
    """按出现顺序返回全部 wiki 链接；代码里的示例不算。"""
    out: list[WikiLink] = []
    for lineno, line in enumerate(strip_code(body).split("\n")):
        for m in _LINK_RE.finditer(line):
            inner = m.group(2).replace("\\|", "|")
            head, _, alias_part = inner.partition("|")
            target_part, _, section = head.partition("#")
            target = target_part.strip()
            if target.endswith(".md"):
                target = target[:-3]
            if not target:
                form = "anchor"
            elif "/" in target:
                form = "path"
            else:
                form = "bare"
            out.append(
                WikiLink(
                    raw=m.group(2),
                    target=target,
                    section=section.strip() or None,
                    alias=alias_part.strip() or None,
                    embed=m.group(1) == "!",
                    form=form,
                    line=lineno,
                )
            )
    return out


def relative_target(href: str, doc_path: str) -> tuple[str, str | None] | None:
    """普通链接的地址 → （库内路径, 小节）；指向库外的（网址、``..`` 出了库根、只有锚点）回 None。

    ``/`` 开头的从库根算起，与 GitHub 上的读法一致。
    """
    raw = href[1:-1] if href.startswith("<") and href.endswith(">") else href
    if not raw or raw.startswith("#") or _SCHEME_RE.match(raw):
        return None
    location, _, section = raw.partition("#")
    location = unquote(location.partition("?")[0])
    if not location:
        return None
    base = "" if location.startswith("/") else posixpath.dirname(doc_path)
    path = posixpath.normpath(posixpath.join(base, location.lstrip("/")))
    if path == ".." or path.startswith("../"):
        return None
    return path, (unquote(section).strip() or None)


def extract_relative_links(body: str, doc_path: str) -> list[WikiLink]:
    """正文里指向库内的普通 markdown 链接与图片。``target`` 是从库根算起的完整路径（带扩展名）。"""
    out: list[WikiLink] = []

    def scan(text: str, lineno: int) -> None:
        for m in MD_LINK_RE.finditer(text):
            hit = relative_target(m.group(4), doc_path)
            if hit is not None:
                out.append(
                    WikiLink(
                        raw=m.group(4),
                        target=hit[0],
                        section=hit[1],
                        alias=m.group(2).strip() or None,
                        embed=m.group(1) == "!",
                        form="rel",
                        line=lineno,
                    )
                )
            if "](" in m.group(2):
                scan(m.group(2), lineno)

    for lineno, line in enumerate(strip_code(body).split("\n")):
        if "](" in line:
            scan(line, lineno)
    return out


def extract_title(fm_data: dict, body: str, basename: str) -> str:
    """frontmatter title > 第一个一级标题 > 文件名。"""
    raw = fm_data.get("title")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    lines = body.split("\n")
    mask = _fence_mask(lines)
    for line, masked in zip(lines, mask, strict=True):
        if masked:
            continue
        m = _HEADING_RE.match(line)
        if m and len(m.group(1)) == 1:
            return m.group(2).strip() or basename
    return basename


def split_sections(body: str) -> list[Section]:
    """按标题切分。首个标题之前若有内容，作为 level 0 的前言小节。"""
    lines = body.split("\n")
    mask = _fence_mask(lines)
    starts: list[tuple[int, int, str]] = []
    for i, (line, masked) in enumerate(zip(lines, mask, strict=True)):
        if masked:
            continue
        m = _HEADING_RE.match(line)
        if m:
            starts.append((i, len(m.group(1)), m.group(2).strip()))
    if not starts or starts[0][0] > 0:
        starts.insert(0, (0, 0, ""))
    out: list[Section] = []
    for idx, (start, level, heading) in enumerate(starts):
        end = starts[idx + 1][0] - 1 if idx + 1 < len(starts) else len(lines) - 1
        if end < start:
            end = start
        out.append(
            Section(
                heading=heading,
                level=level,
                start_line=start,
                end_line=end,
                text="\n".join(lines[start : end + 1]),
            )
        )
    return out
