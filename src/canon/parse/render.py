"""markdown → HTML，保留 Obsidian 语义。

四条硬要求：

1. ``[[裸链接]]`` 可点跳转，``![[附件]]`` 内联嵌入，mermaid 直接渲染；
2. **断链标红且不可点**，不做模糊跳转——让问题可见而非掩盖；
3. 「待确认」小节整节标灰，标注「未核实断言，不可作事实引用」；
4. 代码围栏与内联代码里的 ``[[...]]`` 是示例，不能被改写。

第 4 条决定了实现方式：wiki 链接注册成 markdown-it 的 **inline rule**，而不是
渲染前的正则替换。inline rule 不会作用于代码内容，这是唯一稳妥的做法。
"""

from __future__ import annotations

import html
import re
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass
from typing import Protocol

from markdown_it import MarkdownIt
from markdown_it.token import Token

from canon.identity.access import Viewer
from canon.parse.markdown_scan import relative_target, split_sections
from canon.query.docs import find_asset, index_dirs, visible_basenames, visible_dirs

_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".bmp", ".ico"}
_UNVERIFIED_HEADINGS = ("待确认",)
_BROKEN = "断链：目标不存在"
_RESTRICTED = "该文档不在你的可见范围内（或已不存在）"


@dataclass(frozen=True, slots=True)
class LinkTarget:
    kind: str  # doc | asset | dir | anchor | broken | restricted
    href: str | None
    label: str
    title: str | None = None


class Resolver(Protocol):
    def resolve(self, target: str, section: str | None, form: str) -> LinkTarget: ...


class NullResolver:
    """所有目标都当断链——渲染器单测用。"""

    def resolve(self, target: str, section: str | None, form: str) -> LinkTarget:
        if form == "anchor":
            return LinkTarget("anchor", f"#{_slug(section or '')}", section or "")
        return LinkTarget("broken", None, target)


class DbResolver:
    """用 doc / asset 表解析。不可见的目标视同不存在：全量角色看到断链（标红），
    受限角色看到「不可见」的中性样式（灰、不可点、不带 ``[[]]``）。"""

    def __init__(self, conn: sqlite3.Connection, viewer: Viewer, path: str = "") -> None:
        self.conn = conn
        self.viewer = viewer
        #: 正在渲染哪一篇：普通的相对链接从它所在的目录算起
        self.path = path
        self._docs = visible_basenames(conn, viewer=viewer)

    def _dirs(self) -> Collection[str]:
        dirs = visible_dirs(self.conn, self.viewer)
        return index_dirs(self.conn) if dirs is None else dirs

    def resolve_href(self, href: str) -> LinkTarget | None:
        """普通 markdown 链接的地址；不是指向库内的（网址、锚点）回 None，原样输出。"""
        hit = relative_target(href, self.path)
        if hit is None:
            return None
        target, section = hit
        if target.lower().endswith(".md"):
            row = self.conn.execute(
                "SELECT basename FROM doc WHERE path = ? AND visibility = 'public'", (target,)
            ).fetchone()
            if row is not None and row["basename"] in self._docs:
                anchor = f"#{_slug(section)}" if section else ""
                return LinkTarget("doc", f"/doc/{row['basename']}{anchor}", target)
        else:
            asset = find_asset(self.conn, target, viewer=self.viewer)
            if asset is not None:
                return LinkTarget("asset", f"/asset/{asset}", target)
            folder = "" if target == "." else target
            if any(d == target or d.startswith(f"{folder}/") for d in self._dirs()):
                return LinkTarget("dir", f"/dir/{folder}", target)
        if not self.viewer.unrestricted:
            return LinkTarget("restricted", None, target, title=_RESTRICTED)
        return LinkTarget("broken", None, target, title=_BROKEN)

    def resolve(self, target: str, section: str | None, form: str) -> LinkTarget:
        if form == "anchor":
            return LinkTarget("anchor", f"#{_slug(section or '')}", section or "")
        if target in self._docs:
            href = f"/doc/{target}"
            if section:
                href += f"#{_slug(section)}"
            return LinkTarget("doc", href, target)
        if form == "path":
            stem = target.rsplit("/", 1)[-1]
            if stem in self._docs:
                href = f"/doc/{stem}"
                if section:
                    href += f"#{_slug(section)}"
                return LinkTarget("doc", href, stem)
        asset = find_asset(self.conn, target, viewer=self.viewer)
        if asset is not None:
            return LinkTarget("asset", f"/asset/{asset}", target)
        if not self.viewer.unrestricted:
            # 看不见的目标对受限角色不能标红：那是权限使然，不是文档坏了。
            # 也不区分「没权限」和「不存在」，仍不泄露存在性；真断链由索引层统计、健康页列出。
            return LinkTarget("restricted", None, target, title=_RESTRICTED)
        return LinkTarget("broken", None, target, title=_BROKEN)


def slug(text: str) -> str:
    """标题锚点。保留中文，只把空白与标点压成连字符。

    公开出去是因为大纲要给出**与正文里 id 一字不差**的锚点——
    两处各算一遍迟早会算歪。
    """
    out = re.sub(r"[\s]+", "-", text.strip())
    return re.sub(r"[^\w一-鿿.-]", "", out) or "section"


_slug = slug


def _wikilink_rule(state, silent: bool) -> bool:
    """markdown-it inline rule：吃掉 ``[[...]]`` / ``![[...]]``。"""
    pos = state.pos
    src = state.src
    embed = False
    if src.startswith("![[", pos):
        embed = True
        start = pos + 3
    elif src.startswith("[[", pos):
        start = pos + 2
    else:
        return False
    end = src.find("]]", start)
    if end < 0:
        return False
    inner = src[start:end]
    if "[" in inner or "]" in inner:
        return False
    if not silent:
        token = state.push("wikilink", "", 0)
        token.content = inner
        token.meta = {"embed": embed}
    state.pos = end + 2
    return True


def _parse_inner(inner: str) -> tuple[str, str | None, str | None, str]:
    """``目标#小节|别名`` → (target, section, alias, form)。"""
    inner = inner.replace("\\|", "|")
    head, _, alias = inner.partition("|")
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
    return target, (section.strip() or None), (alias.strip() or None), form


def _make_renderer(resolver: Resolver):
    def render_wikilink(tokens: list[Token], idx: int, options, env) -> str:
        token = tokens[idx]
        target, section, alias, form = _parse_inner(token.content)
        embed = bool(token.meta.get("embed"))
        hit = resolver.resolve(target, section, form)
        label = alias or (
            hit.label if form != "anchor" else (section or hit.label)
        )
        if section and not alias and form != "anchor":
            label = f"{label} § {section}"
        esc = html.escape(label)

        if hit.kind == "broken":
            title = html.escape(hit.title or "断链：目标不存在")
            return f'<span class="link-broken" title="{title}">[[{html.escape(target)}]]</span>'
        if hit.kind == "restricted":
            title = html.escape(hit.title or "")
            return f'<span class="link-restricted" title="{title}">{html.escape(target)}</span>'
        href = html.escape(hit.href or "#", quote=True)
        if embed and hit.kind == "asset":
            if any(hit.href.lower().endswith(e) for e in _IMAGE_EXT):
                return f'<img class="embed" src="{href}" alt="{esc}">'
            return f'<a class="asset" href="{href}">{esc}</a>'
        cls = {"doc": "wikilink", "asset": "asset", "anchor": "anchor"}[hit.kind]
        return f'<a class="{cls}" href="{href}">{esc}</a>'

    return render_wikilink


def _relative_links_rule(resolver: Resolver):
    """把普通的相对链接、图片改成站内地址。``[字](../a.md)`` 在 GitHub 上能点，在这里也要能点。"""
    resolve_href = getattr(resolver, "resolve_href", None)

    def rule(state) -> None:
        for block in state.tokens:
            open_spans: list[bool] = []
            for token in block.children or ():
                if token.type == "link_open":
                    hit = resolve_href(token.attrGet("href") or "")
                    dead = hit is not None and hit.href is None
                    open_spans.append(dead)
                    if dead:
                        token.tag = "span"
                        token.attrs = {"class": f"link-{hit.kind}", "title": hit.title or ""}
                    elif hit is not None:
                        token.attrSet("href", hit.href)
                        token.attrSet("class", "wikilink" if hit.kind == "doc" else hit.kind)
                elif token.type == "link_close" and open_spans and open_spans.pop():
                    token.tag = "span"
                elif token.type == "image":
                    hit = resolve_href(token.attrGet("src") or "")
                    if hit is not None and hit.href is not None:
                        token.attrSet("src", hit.href)
                        token.attrSet("class", "embed")

    return rule if resolve_href is not None else None


def _make_md(resolver: Resolver, *, images: bool = True) -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
    if not images:
        # ``![alt](url)`` 只留 alt 文字：浏览器一插入 <img> 就会去请求地址（外链泄露看页面的人，同源链接会触发下载记账）
        def image_as_text(tokens, idx, options, env):
            token = tokens[idx]
            return html.escape(md.renderer.renderInlineAsText(token.children or [], options, env))

        md.renderer.rules["image"] = image_as_text
    md.enable("table")
    md.enable("strikethrough")
    md.inline.ruler.before("link", "wikilink", _wikilink_rule)
    # 直接塞进 rules 而不是 add_render_rule：后者会把函数绑成方法，签名要多一个 self
    md.renderer.rules["wikilink"] = _make_renderer(resolver)

    relative = _relative_links_rule(resolver)
    if relative is not None:
        md.core.ruler.push("relative_links", relative)

    default_fence = md.renderer.rules.get("fence")

    def fence(tokens, idx, options, env):
        token = tokens[idx]
        info = (token.info or "").strip().split()
        if info and info[0].lower() == "mermaid":
            return f'<pre class="mermaid">{html.escape(token.content)}</pre>\n'
        return default_fence(tokens, idx, options, env)

    md.renderer.rules["fence"] = fence

    default_heading = md.renderer.rules.get("heading_open")

    def heading_open(tokens, idx, options, env):
        token = tokens[idx]
        inline = tokens[idx + 1] if idx + 1 < len(tokens) else None
        text = inline.content if inline is not None else ""
        anchor = _slug(re.sub(r"\[\[|\]\]", "", text))
        rendered = (
            default_heading(tokens, idx, options, env)
            if default_heading
            else f"<{token.tag}>"
        )
        return rendered.replace(f"<{token.tag}>", f'<{token.tag} id="{html.escape(anchor, quote=True)}">', 1)

    md.renderer.rules["heading_open"] = heading_open
    return md


def render_markdown(body: str, resolver: Resolver | None = None, *, images: bool = True) -> str:
    """渲染一段 markdown。``images=False`` 时图片只出 alt 文字、不出 ``<img>``（上传者写的内容用）。"""
    return _make_md(resolver or NullResolver(), images=images).render(body)


def is_unverified_heading(heading: str) -> bool:
    return any(mark in heading for mark in _UNVERIFIED_HEADINGS)


def render_document(body: str, resolver: Resolver | None = None) -> str:
    """整篇渲染：逐节渲染，「待确认」小节整节标灰。

    逐节而不是整篇一次渲染，是为了拿到小节边界——`split_sections` 已经处理过
    代码围栏，比在 HTML 上事后切分可靠得多。
    """
    md = _make_md(resolver or NullResolver())
    # 引用式链接（``[字][api]``）的定义多半集中写在文末，别的小节里看不到：先整篇收齐，各节共用。
    # 定义在分块这一步就认出来了，不必整篇多渲染一遍；没有 ``]:`` 就没有定义
    env: dict = {}
    if "]:" in body:
        md.block.parse(body, md, env, [])
    parts: list[str] = []
    for sec in split_sections(body):
        chunk = md.render(sec.text, env)
        if sec.heading and is_unverified_heading(sec.heading):
            parts.append(
                '<section class="unverified">'
                '<p class="unverified-note">未核实断言，不可作事实引用</p>'
                f"{chunk}</section>"
            )
        else:
            parts.append(chunk)
    return "\n".join(p for p in parts if p.strip())
