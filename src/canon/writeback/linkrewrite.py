"""改名、移动时改写链接：指向它的（反链），和它自己正文里的相对链接。

有反链的改名会被闸门 7 拦下，先改反链又会被闸门 4 拦下（新名字还不存在）——两头都过不去。所以移动提案可以勾
``rewrite_links``：落库时在**同一个变更集**（= 同一个 commit）里移动并改写全部反链，闸门 7 按改写后的状态判。

改什么（与 ``parse.markdown_scan`` 同一套识别规则——索引不当链接的，这里也不改）：

- 改名：裸名 ``[[旧名]]``、带别名 ``[[旧名|…]]``、带小节 ``[[旧名#…]]``、``[[旧名.md]]``、嵌入 ``![[旧名]]``、
  表格里转义的 ``[[旧名\\|…]]``，以及路径形式 ``[[a/b/旧名]]``（末段是旧名的一律改成新路径）；
- 只换目录：裸名按名解析不受影响，只改路径形式。根目录的 README 往下搬、短名字让给另一篇时，裸名也改成路径；
- 普通链接 ``[字](../a/旧名.md#小节)`` 与引用式的定义 ``[编号]: ../a/旧名.md``：改成从来源文档到新位置的相对路径；
- 不动：frontmatter、代码围栏与行内代码里的示例、只有锚点的 ``[[#…]]``、只是前缀相同的别的名字、
  写着路径而指向重名的另一篇的（``[[别的目录/README]]``）。

被移动的那篇自己的相对链接与图片从**旧位置**算起，换了目录就全指错了。所以不管勾没勾，移动都按新位置把
它们重算一遍（``rebase_links``），和移动同一个 commit；移动之前就断着的原样留着。

两个入口：提交与审核时按**索引**算（``plan_from_index``：判能不能勾、跑闸门）；落库时按**磁盘原文**算
（``rewrite_changes``：LF 文本上改，引擎按文件原换行写回、补回 BOM；``base_version`` 取读到的那一版，
那之后谁改过它，落库就是版本冲突）。
"""

from __future__ import annotations

import difflib
import posixpath
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from canon.core.layout import is_index_page
from canon.core.version import content_version
from canon.identity.access import Viewer
from canon.parse.frontmatter import _FM_RE
from canon.parse.links import loses_short_name, twins_of
from canon.parse.markdown_scan import _INLINE_RE, _LINK_RE, MD_LINK_RE, _fence_mask, definitions, relative_target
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


def _href_to(href: str, target: str, *, src_path: str, as_written: bool = False) -> str:
    """把一个地址改指 ``target``，写法跟着原来的走：尖括号、``/`` 开头、末尾的 ``/``、``?`` 与 ``#`` 之后的部分。

    ``as_written``：原来没转义的中文也不转义。
    """
    bracketed = href.startswith("<")
    raw = href[1:-1] if bracketed else href
    location = re.split(r"[?#]", raw, maxsplit=1)[0]
    tail = raw[len(location) :]
    moved = f"/{target}" if raw.startswith("/") else posixpath.relpath(target, posixpath.dirname(src_path) or ".")
    if location.endswith("/"):
        moved += "/"
    if bracketed:
        return f"<{moved}{tail}>"
    if as_written and "%" not in location:
        return re.sub(r"[\s()<>%?#]", lambda m: quote(m.group(0)), moved) + tail
    return quote(moved, safe="/!$&'*+,;=:@~") + tail


def _relative_href(href: str, *, src_path: str, old_path: str, new_path: str) -> str | None:
    """普通链接的新地址；不指向 ``old_path`` 的回 None。``/`` 开头的仍写成从库根算起。"""
    hit = relative_target(href, src_path)
    if hit is None or hit[0] != old_path:
        return None
    return _href_to(href, new_path, src_path=src_path)


def _sub_hrefs(line: str, fix: Callable[[str], str | None], definition: re.Match[str] | None) -> tuple[str, int]:
    """逐个改写一行里普通链接的地址（``fix`` 回 None = 不改），行内代码里的不动。链接里套着的图（徽章）也改。

    ``definition``：这一行是引用式链接的定义，只有那一个地址。
    """
    if definition is not None:
        href = fix(definition.group(2))
        return (line, 0) if href is None else (line[: definition.start(2)] + href + line[definition.end(2) :], 1)
    if "](" not in line:
        return line, 0
    code = [s.span() for s in _INLINE_RE.finditer(line)]
    count = 0

    def scan(text: str, offset: int) -> str:
        def one(m: re.Match[str]) -> str:
            nonlocal count
            if any(a <= offset + m.start() < b for a, b in code):
                return m.group(0)
            label = scan(m.group(2), offset + m.start(2)) if "](" in m.group(2) else m.group(2)
            href = fix(m.group(4))
            if href is None:
                href = m.group(4)
            else:
                count += 1
            return f"{m.group(1)}[{label}]({m.group(3)}{href}{m.group(5)})"

        return MD_LINK_RE.sub(one, text)

    return scan(line, 0), count


def _each_line(text: str, fix: Callable[[str, re.Match[str] | None], tuple[str, int]]) -> tuple[str, int]:
    """逐行改写正文；frontmatter 与代码围栏不动。返回（新文本, 改了几处）。

    ``fix`` 收到一行，以及它是不是引用式链接的定义（``markdown_scan.definitions``）。
    """
    m = _FM_RE.match(text)
    head, body = (text[: m.end()], text[m.end() :]) if m else ("", text)
    lines = body.split("\n")
    defined = definitions(body)
    count = 0
    for i, fenced in enumerate(_fence_mask(lines)):
        if not fenced:
            lines[i], n = fix(lines[i], defined.get(i))
            count += n
    return head + "\n".join(lines), count


def rewrite_wikilinks(
    text: str,
    old_basename: str,
    *,
    new_path: str,
    src_path: str = "",
    old_path: str = "",
    twins: frozenset[str] = frozenset(),
) -> tuple[str, int]:
    """把正文里指向 ``old_basename``（在 ``old_path``）的链接改指 ``new_path``。返回（新文本, 改了几处）。

    ``src_path`` 是这段正文所在的文档：给了才改写普通的相对链接。``twins`` 是重名的另外几篇
    （``twins_of``）：写着它们路径的不改。
    """
    old_stem = old_path.removesuffix(".md")
    new_stem = new_path[:-3] if new_path.endswith(".md") else new_path
    renamed = _renamed(old_basename, new_path, twins)

    def fix(match: re.Match[str]) -> tuple[str, int]:
        target, rest = _split_target(match.group(2))
        name = target.strip()
        suffix = ""
        if name.endswith(".md"):
            name, suffix = name[:-3], ".md"
        if "/" in name:
            if name != old_stem and (name.rsplit("/", 1)[-1] != old_basename or name in twins):
                return match.group(0), 0
            replacement = new_stem
        elif renamed and name == old_basename:
            # 新名字是 README / index、或者有重名的：裸名会落到最浅的那篇上，写成路径才指得准
            replacement = new_stem if is_index_page(new_path) or _stem(new_path) == name else _stem(new_path)
        else:
            return match.group(0), 0
        return f"{match.group(1)}[[{replacement}{suffix}{rest}]]", 1

    def fix_line(line: str, definition: re.Match[str] | None) -> tuple[str, int]:
        code = [s.span() for s in _INLINE_RE.finditer(line)]
        count = 0

        def one(match: re.Match[str]) -> str:
            nonlocal count
            if any(a <= match.start() < b for a, b in code):
                return match.group(0)
            out, n = fix(match)
            count += n
            return out

        line = _LINK_RE.sub(one, line)
        if src_path and old_path:
            line, n = _sub_hrefs(
                line,
                lambda href: _relative_href(href, src_path=src_path, old_path=old_path, new_path=new_path),
                definition,
            )
            count += n
        return line, count

    return _each_line(text, fix_line)


def rebase_links(
    text: str, *, old_path: str, new_path: str, exists: Callable[[str], bool]
) -> tuple[str, int]:
    """一篇从 ``old_path`` 搬到 ``new_path``，正文里的相对链接与图片按新位置重算。返回（新文本, 改了几处）。

    ``exists`` 判库里有没有这个路径（文档、附件、目录）：本来就断着的不碰，免得把猜的地址写进去。
    """

    def fix(href: str) -> str | None:
        hit, now = relative_target(href, old_path), relative_target(href, new_path)
        if hit is None:
            return None
        target = new_path if hit[0] == old_path else hit[0]
        if (now is not None and now[0] == target) or not (target == new_path or exists(target)):
            return None
        # 同一篇里改一片地址：转义了中文既读不懂，改动也大到 git 认不出这还是同一篇，历史就断了
        return _href_to(href, target, src_path=new_path, as_written=True)

    return _each_line(text, lambda line, definition: _sub_hrefs(line, fix, definition))


def exists_in_index(conn: sqlite3.Connection) -> Callable[[str], bool]:
    """按索引判库里有没有这个路径：文档、附件，或装着它们的目录。"""

    def exists(path: str) -> bool:
        # "0" 是 "/" 的下一个字符：[path/, path0) 正好是这个目录底下的全部路径
        return any(
            conn.execute(
                f"SELECT 1 FROM {table} WHERE visibility = 'public' AND (path = ? OR (path >= ? AND path < ?)) LIMIT 1",
                (path, f"{path}/", f"{path}0"),
            ).fetchone()
            for table in ("doc", "asset")
        )

    return exists


def _renamed(basename: str, new_path: str, twins: frozenset[str]) -> bool:
    """裸名 ``[[…]]`` 要不要跟着改：文件名变了，或者名字让给了另一篇重名的。"""
    # 重名文档的 basename 是完整路径，只拿末段比
    return _stem(new_path) != basename.rsplit("/", 1)[-1] or loses_short_name(basename, new_path, twins)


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
    twins = twins_of(conn, old_path)
    for row in backlink_docs(conn, basename, renamed=_renamed(basename, new_path, twins)):
        old = _reassemble(row)
        new, n = rewrite_wikilinks(
            old, basename, new_path=new_path, src_path=row["path"], old_path=old_path, twins=twins
        )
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
    twins = twins_of(conn, source_path)
    for row in backlink_docs(conn, basename, renamed=_renamed(basename, new_path, twins)):
        if row["path"] == source_path:
            continue
        raw = read_raw(Path(kb_root), row["path"])
        text = as_text(raw)
        if raw is None or text is None:
            continue
        new, n = rewrite_wikilinks(
            text, basename, new_path=new_path, src_path=row["path"], old_path=source_path, twins=twins
        )
        if n:
            out.append(engine.Change("edit", row["path"], content=new, base_version=content_version(raw)))
    return out


def moved_diff(conn: sqlite3.Connection, basename: str, *, old_path: str, new_path: str) -> str:
    """审核时给人看的：这次移动会改它自己正文里的哪几处。没有要改的回空串。"""
    row = conn.execute(
        "SELECT frontmatter, body, fm_present FROM doc WHERE basename = ? AND visibility = 'public'", (basename,)
    ).fetchone()
    old = _reassemble(row) if row is not None else ""
    new, _ = rebase_links(old, old_path=old_path, new_path=new_path, exists=exists_in_index(conn))
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True), new.splitlines(keepends=True), fromfile=f"a/{old_path}", tofile=f"b/{new_path}"
        )
    )


def moved_content(conn: sqlite3.Connection, kb_root: Path, *, source_path: str, new_path: str) -> tuple[str | None, int]:
    """落库时按磁盘原文重算被移动那篇自己的相对链接。没有要改的、读不出 UTF-8 的回 (None, 0)：原样搬走。"""
    from canon.writeback.drafts import as_text, read_raw  # 同上

    text = as_text(read_raw(Path(kb_root), source_path))
    if text is None:
        return None, 0
    new, n = rebase_links(text, old_path=source_path, new_path=new_path, exists=exists_in_index(conn))
    return (new, n) if n else (None, 0)
