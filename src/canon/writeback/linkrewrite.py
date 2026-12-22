"""改名时一起改写反链。

有反链的改名会被闸门 7 拦下，先改反链又会被闸门 4 拦下（新名字还不存在）——两头都过不去。所以移动提案可以勾
``rewrite_links``：落库时在**同一个变更集**（= 同一个 commit）里移动并改写全部反链，闸门 7 按改写后的状态判。

改什么（与 ``parse.markdown_scan`` 同一套识别规则——索引不当链接的，这里也不改）：

- 改名：裸名 ``[[旧名]]``、带别名 ``[[旧名|…]]``、带小节 ``[[旧名#…]]``、``[[旧名.md]]``、嵌入 ``![[旧名]]``、
  表格里转义的 ``[[旧名\\|…]]``，以及路径形式 ``[[a/b/旧名]]``（末段是旧名的一律改成新路径）；
- 只换目录：裸名按名解析不受影响，只改路径形式；
- 普通链接 ``[字](../a/旧名.md#小节)``：改成从来源文档到新位置的相对路径；
- 不动：frontmatter、代码围栏与行内代码里的示例、只有锚点的 ``[[#…]]``、只是前缀相同的别的名字。

两个入口：提交与审核时按**索引**算（``plan_from_index``：判能不能勾、跑闸门）；落库时按**磁盘原文**算
（``rewrite_changes``：LF 文本上改，引擎按文件原换行写回、补回 BOM；``base_version`` 取读到的那一版，
那之后谁改过它，落库就是版本冲突）。
"""

from __future__ import annotations

import posixpath
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from canon.core.version import content_version
from canon.identity.access import Viewer
from canon.parse.frontmatter import _FM_RE
from canon.parse.markdown_scan import _INLINE_RE, _LINK_RE, MD_LINK_RE, _fence_mask, relative_target
from canon.query.export import _reassemble
from canon.writeback import engine


@dataclass(frozen=True, slots=True)
class Rewrite:
    path: str
    basename: str
    dir: str
    old_text: str
    new_text: str
    count: int


def _stem(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    return name[:-3] if name.endswith(".md") else name


def _split_target(inner: str) -> tuple[str, str]:
    """``[[…]]`` 里的原文 → (目标那段, 其余：``#小节`` / ``|别名`` / ``\\|别名``)。"""
    cut = len(inner)
    for sep in ("\\|", "|", "#"):
        i = inner.find(sep)
        if i != -1:
            cut = min(cut, i)
    return inner[:cut], inner[cut:]


def _relative_href(href: str, *, src_path: str, old_path: str, new_path: str) -> str | None:
    """普通链接的新地址；不指向 ``old_path`` 的回 None。``/`` 开头的仍写成从库根算起。"""
    hit = relative_target(href, src_path)
    if hit is None or hit[0] != old_path:
        return None
    bracketed = href.startswith("<")
    raw = href[1:-1] if bracketed else href
    tail = raw[raw.index("#") :] if "#" in raw else ""
    moved = f"/{new_path}" if raw.startswith("/") else posixpath.relpath(new_path, posixpath.dirname(src_path) or ".")
    return f"<{moved}{tail}>" if bracketed else quote(moved, safe="/!$&'*+,;=:@~") + tail


def rewrite_wikilinks(
    text: str, old_basename: str, *, new_path: str, src_path: str = "", old_path: str = ""
) -> tuple[str, int]:
    """把正文里指向 ``old_basename``（在 ``old_path``）的链接改指 ``new_path``。返回（新文本, 改了几处）。

    ``src_path`` 是这段正文所在的文档：给了才改写普通的相对链接。
    """
    m = _FM_RE.match(text)
    head, body = (text[: m.end()], text[m.end() :]) if m else ("", text)
    new_stem = new_path[:-3] if new_path.endswith(".md") else new_path
    new_basename = _stem(new_path)
    renamed = new_basename != old_basename
    count = 0

    def fix(match: re.Match[str]) -> str:
        nonlocal count
        target, rest = _split_target(match.group(2))
        name = target.strip()
        suffix = ""
        if name.endswith(".md"):
            name, suffix = name[:-3], ".md"
        if not name or name.rsplit("/", 1)[-1] != old_basename:
            return match.group(0)
        if "/" in name:
            replacement = new_stem
        elif renamed:
            replacement = new_basename
        else:
            return match.group(0)
        count += 1
        return f"{match.group(1)}[[{replacement}{suffix}{rest}]]"

    def fix_relative(match: re.Match[str]) -> str:
        nonlocal count
        href = _relative_href(match.group(4), src_path=src_path, old_path=old_path, new_path=new_path)
        if href is None:
            return match.group(0)
        count += 1
        return f"{match.group(1)}[{match.group(2)}]({match.group(3)}{href}{match.group(5)})"

    lines = body.split("\n")
    out: list[str] = []
    for line, fenced in zip(lines, _fence_mask(lines), strict=True):
        if fenced:
            out.append(line)
            continue
        spans = [s.span() for s in _INLINE_RE.finditer(line)]

        def in_code(match: re.Match[str], spans: list[tuple[int, int]] = spans) -> bool:
            return any(a <= match.start() < b for a, b in spans)

        line = _LINK_RE.sub(lambda m, skip=in_code: m.group(0) if skip(m) else fix(m), line)
        if src_path and old_path and "](" in line:
            spans[:] = [s.span() for s in _INLINE_RE.finditer(line)]
            line = MD_LINK_RE.sub(lambda m, skip=in_code: m.group(0) if skip(m) else fix_relative(m), line)
        out.append(line)
    return head + "\n".join(out), count


def backlink_docs(conn: sqlite3.Connection, basename: str, *, renamed: bool) -> list[sqlite3.Row]:
    """链着它的文档（不含它自己）。只换目录时只算写了路径的那些（闸门 7 同一口径）。"""
    return conn.execute(
        "SELECT DISTINCT src.path AS path, src.dir AS dir, src.basename AS basename, "
        "src.frontmatter AS frontmatter, src.body AS body, src.fm_present AS fm_present "
        "FROM link l JOIN doc t ON t.id = l.target_resolved JOIN doc src ON src.id = l.src_doc "
        "WHERE t.basename = ? AND t.visibility = 'public' AND src.visibility = 'public' "
        "  AND src.id <> t.id AND (? OR l.form IN ('path', 'rel')) "
        "ORDER BY src.path",
        (basename, int(renamed)),
    ).fetchall()


def plan_from_index(conn: sqlite3.Connection, basename: str, *, new_path: str) -> list[Rewrite]:
    """按索引算出要改写的反链（提交时判能不能勾、跑闸门；审核时按审核人再验）。"""
    out: list[Rewrite] = []
    hit = conn.execute(
        "SELECT path FROM doc WHERE basename = ? AND visibility = 'public'", (basename,)
    ).fetchone()
    old_path = hit["path"] if hit else ""
    for row in backlink_docs(conn, basename, renamed=_stem(new_path) != basename):
        old = _reassemble(row)
        new, n = rewrite_wikilinks(old, basename, new_path=new_path, src_path=row["path"], old_path=old_path)
        if n:
            out.append(Rewrite(row["path"], row["basename"], row["dir"], old, new, n))
    return out


def unwritable(viewer: Viewer, plan: list[Rewrite]) -> list[Rewrite]:
    """这些反链文档他写不了（看不见的也算写不了）。"""
    return [r for r in plan if not viewer.write_granted(r.dir)]


def blocked_message(viewer: Viewer, blocked: list[Rewrite]) -> str:
    """点出数量，只报看得见的那些（与闸门 7 同一个呈现规矩：硬墙不因为一句提示开缝）。"""
    seen = [r for r in blocked if viewer.can_see_dir(r.dir)]
    hidden = len(blocked) - len(seen)
    named = "、".join(f"[[{r.basename}]]" for r in seen[:8])
    more = f" 等 {len(seen)} 篇" if len(seen) > 8 else ""
    listed = f"：{named}{more}" if named else ""
    tail = f"（其中 {hidden} 篇在你看不到的范围内）" if hidden else ""
    return (
        f"有 {len(blocked)} 篇链接它的文档你不能写{tail}{listed}。"
        "不能勾「一起改写反链」：先请能写它们的人把链接改掉，或请 admin 处理"
    )


def rewrite_changes(
    conn: sqlite3.Connection, kb_root: Path, basename: str, *, source_path: str, new_path: str
) -> list[engine.Change]:
    """落库时按磁盘原文改写反链，变成变更集里的 edit 项（与移动同一个 commit）。

    读不出 UTF-8 的那篇不改——它的链接还在，闸门 7 会照实拦下，不会悄悄漏掉。
    """
    from canon.writeback.drafts import as_text, read_raw  # drafts 用到贡献对象，按需取免得成环

    out: list[engine.Change] = []
    for row in backlink_docs(conn, basename, renamed=_stem(new_path) != basename):
        if row["path"] == source_path:
            continue
        raw = read_raw(Path(kb_root), row["path"])
        text = as_text(raw)
        if raw is None or text is None:
            continue
        new, n = rewrite_wikilinks(text, basename, new_path=new_path, src_path=row["path"], old_path=source_path)
        if n:
            out.append(engine.Change("edit", row["path"], content=new, base_version=content_version(raw)))
    return out
