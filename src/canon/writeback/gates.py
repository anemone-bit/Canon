"""写入闸门：一个变更集落库之前要过的检查。

- 0 ``path_allowed``：写到哪儿。规范化后的路径必须是 ``.md``、不含以 ``.`` 开头的段、不在规范声明的
  受保护目录与忽略路径里，且调用者对所在目录 ``can_write_dir``。**任何人、任何配置都不能放行**。
- 1–6 问「**新内容**合不合规」；7 问「**谁还指着它**」——那是删除与改名唯一该拦的事。

除了路径闸门，每条规则的松紧（``error`` 拦 / ``warn`` 提示 / ``off`` 不查）由库根 ``canon.toml`` 的
``[rules]`` 定，见 ``core/layout.py``；管理员还能对单次落库明确覆盖。

输入是「变更集里的一项（``GateItem``）+ 变更集上下文（``GateContext``）」：同一变更集里新建的文档
互相链接算可解析、两项新建同名算撞车、改一篇时原文就缺的 frontmatter 字段降为 warn、变更集里已经
带上配对文档就不再提示成对、反链按改写之后的内容数。**只判定、不改写内容**。

闸门 1 撞上看不见的文档时报「已被占用」，等于告诉对方那个名字存在。唯一性必须全库判定，这是有意的取舍。
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any, NamedTuple, Sequence

from canon.core.layout import CONFIG_NAME, FREE, Layout, is_guide, is_index_page, layout_of
from canon.core.scopes import ROOT, dir_for_path
from canon.core.zones import BadPath, normalize_rel_path, path_in_zone
from canon.identity.access import Viewer
from canon.parse.frontmatter import parse_frontmatter
from canon.parse.links import loses_short_name, twins_of
from canon.parse.markdown_scan import WikiLink, extract_relative_links, extract_wiki_links
from canon.query.docs import find_asset, get_doc, visible_basenames
from canon.query.export import _reassemble

GATES = (
    "path_allowed",
    "unique_filename",
    "clean_filename",
    "frontmatter_fields",
    "links_resolve",
    "no_sensitive",
    "paired_changes",
    "inbound_links",
)
#: 管理员覆盖闸门时也不许覆盖的
NOT_OVERRIDABLE = ("path_allowed",)
OPS = ("edit", "create", "delete", "move")
_CONTENT_OPS = ("create", "edit")


@dataclass(frozen=True, slots=True)
class GateResult:
    gate: str
    ok: bool
    level: str  # error | warn
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {"gate": self.gate, "ok": self.ok, "level": self.level, "message": self.message}


def blocking(results: Sequence[GateResult]) -> list[GateResult]:
    return [r for r in results if not r.ok and r.level == "error"]


def _stem(path: str) -> str:
    name = normalize_rel_path(path).rsplit("/", 1)[-1]
    return name[:-3] if name.lower().endswith(".md") else name


def basename_at(conn: sqlite3.Connection, path: str) -> str:
    """这个路径上的文档在索引里叫什么。重名的几篇（各目录的 README）只有最浅的那篇用文件名，其余用完整
    路径，拿文件名去问会问到另一篇头上。还没进索引的（正要新建的）才退回文件名。"""
    row = conn.execute("SELECT basename FROM doc WHERE path = ? AND visibility = 'public'", (path,)).fetchone()
    return row["basename"] if row is not None else _stem(path)


@dataclass(frozen=True, slots=True)
class GateItem:
    """变更集里的一项。路径一律是规范化后的库内相对路径，正文一律 LF。"""

    op: str
    #: 现有文档的 basename；create 是新文件名去掉 .md
    basename: str
    #: 现位置；create 是新位置；提案的目标已不在索引里时为 None
    path: str | None
    #: edit / create 的新全文；move 是搬过去之后的全文（None = 不知道，按索引里那一版算）
    content: str | None = None
    #: move 的新位置
    new_path: str | None = None
    #: edit / move 的原文（引擎从磁盘读）；None 时闸门退回索引
    old_text: str | None = None

    @property
    def landing(self) -> str | None:
        return self.new_path if self.op == "move" else self.path

    @property
    def new_basename(self) -> str:
        if self.op == "move" and self.new_path:
            return _stem(self.new_path)
        return self.basename

    @property
    def renamed(self) -> bool:
        """文件名变了，只换目录不算。重名文档的 basename 是完整路径，要拿文件名比。"""
        return self.op == "move" and self.new_basename != _stem(self.path or self.basename)

    @property
    def where(self) -> str | None:
        """按哪个路径找它所在的分区：新落点优先。"""
        return self.landing or self.path

    @property
    def label(self) -> str:
        return self.landing or self.path or self.basename


class _Ref(NamedTuple):
    """本变更集动过的文档里，改完之后的一处链接。"""

    src: GateItem
    form: str
    target: str
    line: int


@dataclass(frozen=True)  # 不带 slots：下面几个集合每一项都要用，cached_property 只算一次
class GateContext:
    viewer: Viewer
    items: tuple[GateItem, ...]
    #: 路径闸门查不查写权限。提案**提交**时 False（谁能提什么由 proposals 管），落库时 True
    check_write: bool = True
    #: 按哪一版规范判。None = 索引所依据的那一版；推送改了 ``canon.toml`` 时由钩子给推上来的那一版
    layout: Layout | None = None
    #: 解析过的正文里的普通链接，见 ``links``
    _links: dict[tuple[str, str], list[WikiLink]] = field(default_factory=dict, repr=False, compare=False)

    def links(self, body: str, path: str) -> list[WikiLink]:
        """位于 ``path`` 的这段正文里的普通链接。几道闸门都要看同一篇，只解析一遍。"""
        key = (body, path)
        if key not in self._links:
            self._links[key] = extract_relative_links(body, path)
        return self._links[key]

    def rules(self, conn: sqlite3.Connection) -> Layout:
        return self.layout if self.layout is not None else layout_of(conn)

    @cached_property
    def created(self) -> set[str]:
        """本变更集新出现的 basename：新建的、改名得到的。"""
        out: set[str] = set()
        for it in self.items:
            if it.op == "create":
                out.add(it.basename)
            elif it.renamed:
                out.add(it.new_basename)
        return out

    @cached_property
    def removed(self) -> set[str]:
        """本变更集之后不再存在的 basename：删掉的、改名移走的。"""
        return {it.basename for it in self.items if it.op == "delete" or it.renamed}

    @cached_property
    def names(self) -> set[str]:
        return {it.basename for it in self.items} | {it.new_basename for it in self.items}

    @cached_property
    def paths(self) -> set[str]:
        return {p for it in self.items for p in (it.path, it.new_path) if p}

    @cached_property
    def landings(self) -> set[str]:
        """本变更集之后有文档的位置：改的、新建的、搬到的。"""
        return {it.landing for it in self.items if it.op != "delete" and it.landing}

    @cached_property
    def vacated(self) -> set[str]:
        """本变更集之后空出来的位置：删掉的、搬走的。"""
        return {it.path for it in self.items if it.op in ("delete", "move") and it.path} - self.landings

    @cached_property
    def deleted_paths(self) -> set[str]:
        return {it.path for it in self.items if it.op == "delete" and it.path}

    @cached_property
    def recreated(self) -> set[str]:
        """新建的那几篇的名字。同一次改动里删一篇、在别处新建同名的一篇 = 搬家（git 看着不像才没认成
        改名），``[[名字]]`` 照样有着落。各目录的 README 不算：重名的是另一篇。"""
        return {it.basename for it in self.items if it.op == "create" and not is_index_page(it.path or "")}

    @cached_property
    def rewritten(self) -> set[str]:
        """正文以变更集为准的文档（按原来的位置）：索引里记的链接对它们已经过时。"""
        return {it.path for it in self.items if it.op in ("edit", "move") and it.path and it.content is not None}

    @cached_property
    def outgoing(self) -> tuple[dict[str, list[_Ref]], dict[str, list[_Ref]]]:
        """``rewritten`` 那些文档改完、搬完之后指向哪里：（相对链接按库内路径, wiki 链接按末段名字）。

        整个变更集只解析一遍：逐项重扫的话，N 篇一起搬就是 N² 次全文解析。
        """
        by_path: dict[str, list[_Ref]] = {}
        by_name: dict[str, list[_Ref]] = {}
        for it in sorted(self.items, key=lambda i: i.path or ""):
            if it.path not in self.rewritten or not it.landing:
                continue
            _, body = parse_frontmatter(it.content or "")
            for ln in self.links(body, it.landing):
                by_path.setdefault(ln.target, []).append(_Ref(it, ln.form, ln.target, ln.line))
            for ln in extract_wiki_links(body):
                if ln.form in ("bare", "path") and ln.target:
                    by_name.setdefault(ln.target.rsplit("/", 1)[-1], []).append(_Ref(it, ln.form, ln.target, ln.line))
        return by_path, by_name


@dataclass(frozen=True, slots=True)
class FileReport:
    path: str
    results: tuple[GateResult, ...]

    def as_dict(self) -> dict[str, Any]:
        return {"path": self.path, "results": [r.as_dict() for r in self.results]}

    @property
    def errors(self) -> list[GateResult]:
        return blocking(self.results)

    @property
    def warnings(self) -> list[GateResult]:
        return [r for r in self.results if not r.ok and r.level == "warn"]


def _skip(gate: str, kind: str, level: str = "error") -> GateResult:
    return GateResult(gate, True, level, f"{kind} 不适用这道闸门")


# ── 0. 路径闸门 ──────────────────────────────────────────────────
# 写不进去的地方，不看写规则也拦。受保护目录与忽略路径由规范声明，与索引器同口径。

_SEGMENT = re.compile("^[^/\\\\:\x00-\x1f]+$")
#: Windows 8.3 短文件名别名形状：``SENSIT~1`` 这种在 NTFS 开着短名时就是 ``sensitive``，
#: 不能靠段里带 ``~`` 一律放行——否则绕开受保护目录的硬墙。
#: 普通文件名里的 ``~``（不跟数字）照常放行，如 ``a~b.md``。
_SHORT_NAME_ALIAS = re.compile(r"~\d")
#: ``*`` ``?`` ``[`` ``]`` 是 git pathspec 的通配符魔法字符——不挡住的话，
#: `commit --` / `add --` / `rm --` 等带路径的调用会把 ``crm-[ab].md`` 当成字符类
#: 展开去匹配别的文件，落库范围就不再等于调用者给的那个路径。
#: 方括号同时也会打断 ``[[wikilinks]]`` 的解析，双重理由禁止。
_GLOB_CHARS = re.compile(r"[*?\[\]]")


def _bad_char(seg: str) -> str | None:
    """段里第一个 Unicode 类别为 Cc（控制符，含 DEL / C1）或 Cf（格式符，如 RLO、ZWSP、BOM）
    的字符——这些要么不可见要么能让显示的文件名和实际路径对不上。"""
    for ch in seg:
        if unicodedata.category(ch) in ("Cc", "Cf"):
            return ch
    return None


def path_problem(path: str | None, layout: Layout = FREE, *, new_path: bool = True) -> str | None:
    """这个路径能不能写——只看路径本身，不看权限。能写回 None，否则回原因。

    判的是**规范化之后**的路径（``normalize_rel_path``）：调用者必须真的落在这个规范化
    结果上去写，不能拿原始输入去写——前导 ``/`` 与 UNC 前缀会被规范化掉，不在这里单独拒绝。

    ``new_path``：这个路径是不是「即将新出现」的落点——create 的目标、move 的目的地。
    默认 ``True``（既有调用点大多没有细分新旧，按最严格判，向后兼容）。``.md`` 后缀必须
    小写这条规则**只管新落点**：edit / delete 的目标，以及 move 的**源**
    路径，都是库里已经存在、全量重建索引读得到的既有文档——哪怕文件名历史上就带着大小写
    不同的后缀，也不该因为这次改的是别的内容就连带被这道闸门拦住；新建或移动过去的落点
    还没有被索引收录过，必须守住大小写干净这条规则，不然这篇文档永远进不了索引。路径段
    层面的检查（受保护目录、``~数字`` 短文件名别名、Cc/Cf 控制符、``* ? [ ]`` 等）不分
    新旧，两边都要过。
    """
    if not path or not str(path).strip():
        return "没有给出路径"
    p = normalize_rel_path(str(path))
    parts = p.split("/")
    for seg in parts:
        if seg == "":
            return f"路径里有空段：{path}"
        if seg.startswith("."):
            return f"路径里不许有以 . 开头的段（{seg}）"
        if not _SEGMENT.match(seg):
            return f"路径段不合法：{seg!r}"
        bad = _bad_char(seg)
        if bad is not None:
            return f"路径段含不可见的控制/格式字符：{bad!r}"
        if _SHORT_NAME_ALIAS.search(seg):
            return "路径段像 Windows 短文件名（~数字），不允许"
        if _GLOB_CHARS.search(seg):
            return "文件名里不能有 * ? [ ]"
        if seg.endswith((".", " ")):
            # Windows / NTFS 会吃掉段尾的点与空格：sensitive. 就是 sensitive
            return f"路径段不能以点或空格结尾：{seg!r}"
    if not p.lower().endswith(".md"):
        return f"只能写 .md 文件：{p}"
    if new_path and not p.endswith(".md"):
        # 这条规则原来只在 direct._create 里查，提案发布、贡献采纳、管理员
        # 直改都绕过引擎的这道检查直接走 engine.land——挪进 path_problem 之后，
        # engine._precheck 与 gate_path_allowed 都会过一遍，每个落库渠道都拦得住。
        # 增量重建索引的 pathspec 是大小写敏感的 *.md（indexing/gitsync.py），".MD" / ".Md"
        # 这种文件永远不会被收进索引——但只拦**新**落点（见上面的 docstring），既有文档
        # 不该因为这道闸门连带被拦下。
        return f"文件名要以小写 .md 结尾（大小写不同的后缀，比如 .MD / .Md，索引器按 *.md 精确匹配，这种文件永远不会被收进索引）：{p}"
    if layout.is_protected(p):
        return f"{p.rsplit('/', 1)[0]}/ 是受保护目录（{CONFIG_NAME} 的 protected），任何渠道都不能往里写"
    if layout.is_ignored(p):
        return f"{p} 不属于知识库（{CONFIG_NAME} 的 ignore），不入库"
    return None


def never_writable(directory: str, layout: Layout) -> bool:
    """路径闸门永远拦着的目录（受保护、忽略的）：写规则怎么写都写不进去。

    用一个该目录下的探测文件名去问 ``path_problem``——闸门 0 挡的是路径本身，
    不看权限，所以这个判定跟写规则怎么配无关：admin.py 的管理后台与
    ``writeback.counts.can_write_somewhere`` 共用同一条判法。
    """
    probe = "x.md" if directory == ROOT else f"{directory}/x.md"
    return path_problem(probe, layout) is not None


def gate_path_allowed(conn: sqlite3.Connection, item: GateItem, ctx: GateContext) -> GateResult:
    if item.op == "move" and not item.new_path:
        return GateResult("path_allowed", False, "error", "移动要给出新位置")
    # ``item.path`` 只在 create 时是新落点；edit / delete 的 ``item.path``，
    # 以及 move 的源路径，都是库里已经存在的既有文档——``.md`` 小写后缀那条规则不该管它们
    # （见 path_problem 的 new_path 参数）。move 的 ``item.new_path`` 永远是新落点。
    candidates: list[tuple[str, bool]] = [(item.path, item.op == "create")] if item.path else []
    if item.op == "move" and item.new_path:
        candidates.append((item.new_path, True))
    if not candidates:
        return GateResult("path_allowed", False, "error", "没有给出路径")
    layout = ctx.rules(conn)
    for p, is_new in candidates:
        problem = path_problem(p, layout, new_path=is_new)
        if problem:
            return GateResult("path_allowed", False, "error", problem)
        if ctx.check_write:
            d = dir_for_path(p)
            if not ctx.viewer.can_write_dir(d):
                where = "根级" if d == "." else d
                return GateResult("path_allowed", False, "error", f"你对 {where} 没有写权限")
    return GateResult("path_allowed", True, "error", "路径可写" if ctx.check_write else "路径合规")


# ── 1. 文件名全库唯一 ────────────────────────────────────────────


def _taken(conn: sqlite3.Connection, name: str) -> int:
    return conn.execute(
        "SELECT count(*) FROM doc WHERE basename = ? AND visibility = 'public'", (name,)
    ).fetchone()[0]


def _clashes(conn: sqlite3.Connection, ctx: GateContext, name: str) -> bool:
    if name not in ctx.removed and _taken(conn, name):
        return True
    if find_asset(conn, name, viewer=ctx.viewer) is not None:
        return True
    twins = sum(
        1
        for it in ctx.items
        if (it.op == "create" and it.basename == name) or (it.renamed and it.new_basename == name)
    )
    return twins > 1


def gate_unique_filename(conn: sqlite3.Connection, item: GateItem, ctx: GateContext) -> GateResult:
    """裸链接 ``[[文件名]]`` 按名解析，前提是全库文件名唯一——含附件。同一变更集里两项新建同名也算撞车；
    本变更集删掉或改名移走的名字可以再用。
    """
    name = item.basename
    if not name:
        return GateResult("unique_filename", False, "error", "没有给出目标文件名")
    if is_index_page(item.landing or ""):
        # 每个目录都可以有自己的 README / index：重名的那几篇按路径找（parse.links.assign_basenames）
        return GateResult("unique_filename", True, "error", "目录说明页可以重名")
    if item.op == "move":
        if item.renamed and _clashes(conn, ctx, item.new_basename):
            return GateResult(
                "unique_filename", False, "error", f"{item.new_basename} 已被占用，换个名字"
            )
        return GateResult("unique_filename", True, "error", "新名字不撞车")
    if item.op == "create":
        if _clashes(conn, ctx, name):
            return GateResult(
                "unique_filename",
                False,
                "error",
                f"{name} 已被占用（全库文件名必须唯一，禁止用日期/版本消歧）",
            )
        return GateResult("unique_filename", True, "error", f"{name} 全库唯一")
    taken = _taken(conn, name)
    if taken == 0:
        return GateResult("unique_filename", False, "error", f"要改的 {name} 不存在")
    if taken > 1:
        return GateResult("unique_filename", False, "error", f"{name} 在库里有 {taken} 份，先消歧")
    return GateResult("unique_filename", True, "error", f"{name} 唯一命中")


# ── 2. 文件名不带日期/版本/核实后缀（只看新名字） ────────────────
# 日期、版本、核实状态写进 frontmatter；文件名带上它们，改一版就断一批链接。
# 例外：规范里 ``dated = true`` 的分区允许日期前缀（周报、排查记录这类按日期归档的）。
# `-v2` / `-v1.1.0` / `-2.5.8` 都是版本号；但**裸的 `-2` 不算**——
# `user-list-2` 这种序号是正当命名，不能误伤。
# 所以要么带 v 前缀，要么是带点的多段数字。
_VERSION_SUFFIX = re.compile(r"-(v\d+(\.\d+)*|\d+(\.\d+)+)$", re.IGNORECASE)
_DATE_SUFFIX = re.compile(r"[-_]\d{4}[-_]?\d{2}[-_]?\d{2}$")
_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}-")
_VERIFIED_SUFFIX = re.compile(r"-(终版口径|终版|核实|已核实|定稿|最新|最终版)$")


def gate_clean_filename(conn: sqlite3.Connection, item: GateItem, ctx: GateContext) -> GateResult:
    """只对新名字（新建、改名）判；改内容、只换目录的，名字没变，不查。"""
    if item.op == "delete":
        return _skip("clean_filename", "删除")
    if item.op == "edit" or (item.op == "move" and not item.renamed):
        return GateResult("clean_filename", True, "error", "文件名没变，不查")
    name = item.new_basename
    if not name:
        return GateResult("clean_filename", False, "error", "没有给出目标文件名")
    if _DATE_PREFIX.match(name):
        section = ctx.rules(conn).section_for(item.where) if item.where else None
        if section is not None and section.dated:
            return GateResult("clean_filename", True, "error", f"{section.path} 允许日期前缀")
        return GateResult(
            "clean_filename",
            False,
            "error",
            "文件名不带日期前缀（按日期归档的分区，在规范里写 dated = true）",
        )
    for pattern, what in (
        (_VERSION_SUFFIX, "版本号"),
        (_DATE_SUFFIX, "日期后缀"),
        (_VERIFIED_SUFFIX, "核实/终版后缀"),
    ):
        if pattern.search(name):
            return GateResult(
                "clean_filename",
                False,
                "error",
                f"文件名不要带{what}——这类信息写进 frontmatter",
            )
    return GateResult("clean_filename", True, "error", "文件名干净")


# ── 3. frontmatter 必填字段（规范的 required：全库的 + 分区的） ──────
def _missing(data: dict[str, Any], required: Sequence[str]) -> list[str]:
    return [f for f in required if not str(data.get(f, "")).strip()]


def _old_frontmatter(conn: sqlite3.Connection, item: GateItem) -> tuple[bool, dict[str, Any]] | None:
    """改之前那一版的 frontmatter：（有没有, 字段）。拿不到原文也查不到索引 → None。"""
    if item.old_text is not None:
        fm, _ = parse_frontmatter(item.old_text)
        return fm.present, fm.data
    row = conn.execute(
        "SELECT frontmatter, fm_present FROM doc WHERE basename = ? AND visibility = 'public'",
        (item.basename,),
    ).fetchone()
    if row is None:
        return None
    try:
        data = json.loads(row["frontmatter"])
    except ValueError:
        data = {}
    return bool(row["fm_present"]), data if isinstance(data, dict) else {}


def gate_frontmatter_fields(conn: sqlite3.Connection, item: GateItem, ctx: GateContext) -> GateResult:
    """新建：缺字段是 error。修改：**原文就缺的字段降为 warn**（库里缺 frontmatter 的文档是
    既有欠账，不能因此改不了错字）；原文有、改后没了才是 error。"""
    if item.op not in _CONTENT_OPS:
        return _skip("frontmatter_fields", item.op)
    layout = ctx.rules(conn)
    zone = layout.zone_for(item.where) if item.where else None
    required = layout.required_for(item.where)
    if not required:
        return GateResult("frontmatter_fields", True, "error", "规范没有要求必填字段")
    if item.where and is_guide(item.where):
        return GateResult("frontmatter_fields", True, "error", "说明类文档不要求 frontmatter")
    fm, _ = parse_frontmatter(item.content or "")
    old = _old_frontmatter(conn, item) if item.op == "edit" else None
    if not fm.present:
        if old is not None and not old[0]:
            return GateResult(
                "frontmatter_fields", False, "warn", "原文就没有 frontmatter（既有欠账，这次不拦）"
            )
        return GateResult("frontmatter_fields", False, "error", "缺 frontmatter")
    missing = _missing(fm.data, required)
    note = f"（{zone}）" if zone else ""
    if not missing:
        return GateResult("frontmatter_fields", True, "error", f"必填字段齐全{note}")
    if old is None:
        owed: set[str] = set()
    elif not old[0]:
        owed = set(required)
    else:
        owed = set(_missing(old[1], required))
    fresh = [f for f in missing if f not in owed]
    if fresh:
        tail = [f for f in missing if f in owed]
        extra = f"（另有 {', '.join(tail)} 原文就缺）" if tail else ""
        return GateResult(
            "frontmatter_fields",
            False,
            "error",
            f"{zone or '该分区'} 的 frontmatter 缺：{', '.join(fresh)}{extra}",
        )
    return GateResult(
        "frontmatter_fields",
        False,
        "warn",
        f"{zone or '该分区'} 的 frontmatter 原文就缺：{', '.join(missing)}（既有欠账，这次不拦）",
    )


# ── 4. 新增链接必须可解析 ────────────────────────────────────────


def _link_targets(text: str) -> set[str]:
    return {
        link.target
        for link in extract_wiki_links(text)
        if link.form in ("bare", "path") and link.target
    }


def _relative_targets(ctx: GateContext, text: str, path: str | None) -> dict[str, str]:
    """普通 markdown 链接指向的库内 .md：{地址原文: 完整路径}。附件与目录不查：站内传不了附件，提交时也许还没推上来。"""
    if not path:
        return {}
    return {ln.raw: ln.target for ln in ctx.links(text, path) if ln.target.lower().endswith(".md")}


def gate_links_resolve(conn: sqlite3.Connection, item: GateItem, ctx: GateContext) -> GateResult:
    """只查**新增**的链接，文档原有的断链不该让一次无关修改过不去。

    换了目录的，正文一个字没动，相对链接也会指到别处去：搬过去才断的同样算新增。
    已知集合 = 索引里可见的 basename − 本变更集删掉 / 改名移走的 + 本变更集新建 / 改名得到的。
    """
    if item.op not in _CONTENT_OPS and (item.op != "move" or item.content is None):
        return _skip("links_resolve", item.op)

    def missing(path: str) -> bool:
        return get_doc(conn, viewer=ctx.viewer, path=path) is None

    _, body = parse_frontmatter(item.content or "")
    proposed = _link_targets(body)
    hrefs = _relative_targets(ctx, body, item.where)
    if item.op == "move" and not proposed and not hrefs:
        return _skip("links_resolve", item.op)
    relative = set(hrefs.values())
    if item.op != "create":
        old_body = None
        if item.old_text is not None:
            _, old_body = parse_frontmatter(item.old_text)
        else:
            row = conn.execute(
                "SELECT body FROM doc WHERE basename = ? AND visibility = 'public'",
                (item.basename,),
            ).fetchone()
            if row is not None:
                old_body = row["body"]
        if old_body is not None:
            proposed -= _link_targets(old_body)
            was = _relative_targets(ctx, old_body, item.path)
            relative = {
                target
                for href, target in hrefs.items()
                if target not in was.values() and not (href in was and missing(was[href]))
            }
    if not proposed and not relative:
        return GateResult("links_resolve", True, "error", "没有新增链接")

    broken = []
    known: set[str] = set()
    if proposed:
        known = (set(visible_basenames(conn, viewer=ctx.viewer)) - ctx.removed) | ctx.created
    for target in sorted(proposed):
        stem = target.rsplit("/", 1)[-1]
        if target in known or stem in known:
            continue
        if find_asset(conn, target, viewer=ctx.viewer) is not None:
            continue
        broken.append(f"[[{target}]]")
    broken += [t for t in sorted(relative - ctx.landings) if t in ctx.vacated or missing(t)]
    if broken:
        what = "换了位置之后有链接解析不到" if item.op == "move" else "新增链接解析不到"
        return GateResult("links_resolve", False, "error", f"{what}，不许制造新断链：" + "、".join(broken))
    return GateResult("links_resolve", True, "error", f"{len(proposed) + len(relative)} 条新增链接全部可解析")


# ── 5. 不许引用受保护目录 ────────────────────────────────────────


def _refs_into(directory: str, text: str, linked: set[str]) -> set[str]:
    """这篇里 ``directory`` 下的路径（小写）：链接指到的（``linked``），和字面写出来的。

    字面的只认从库根算起的（``目录/…``、``/目录/…``）和相对写法（``../目录/…``）：前面还连着别的路径段的
    ``/run/secrets/…``、``/api/chr/…`` 不是库内路径。
    """
    inside = f"{directory.lower()}/"
    word = r"a-z0-9_.~%@\\/-"
    pattern = (
        rf"(?:(?<=\./)|(?<![{word}])|(?<![)}}>{word}])/)"
        rf"({re.escape(inside)}[^\s()\[\]<>\"'`|，。；、）】》]*)"
    )
    return {t for t in linked if f"{t}/".startswith(inside)} | set(re.findall(pattern, text.lower()))


def _old_content(conn: sqlite3.Connection, item: GateItem) -> str:
    """改之前的全文：引擎从磁盘读的优先，提案提交时退回索引；新建的没有。"""
    if item.op == "create":
        return ""
    if item.old_text is not None:
        return item.old_text
    row = conn.execute(
        "SELECT frontmatter, body, fm_present FROM doc WHERE basename = ? AND visibility = 'public'",
        (item.basename,),
    ).fetchone()
    return _reassemble(row) if row is not None else ""


def gate_no_sensitive(conn: sqlite3.Connection, item: GateItem, ctx: GateContext) -> GateResult:
    """受保护目录的内容不许被别的文档引用——写出路径也不行，那等于把目录里有什么说了出去。

    只查**新增**的：原文就有的，不该让一次无关修改过不去（与上一道同一个道理）。
    """
    if item.op not in _CONTENT_OPS and (item.op != "move" or item.content in (None, item.old_text)):
        return _skip("no_sensitive", item.op)
    protected = ctx.rules(conn).protected
    if not protected:
        return GateResult("no_sensitive", True, "error", "没有引用受保护目录")

    def linked(text: str, path: str | None) -> set[str]:
        return {ln.target.lower() for ln in ctx.links(parse_frontmatter(text)[1], path or "")}

    new, old = item.content or "", _old_content(conn, item)
    new_links, old_links = linked(new, item.where), linked(old, item.path)
    hits = [p for p in protected if _refs_into(p, new, new_links) - _refs_into(p, old, old_links)]
    if hits:
        return GateResult(
            "no_sensitive", False, "error", f"不许引用受保护目录的内容：{'、'.join(f'{p}/' for p in hits)}"
        )
    return GateResult("no_sensitive", True, "error", "没有引用受保护目录")


# ── 6. 变更三处成对（提示，不拦截） ──────────────────────────────
def gate_paired_changes(conn: sqlite3.Connection, item: GateItem, ctx: GateContext) -> GateResult:
    """改了一篇文档，提醒同步它的 ``<文件名>-变更历史`` 与所属服务的档案（库里有才提醒）。

    默认只提示——机器判不了这次改动是不是事实性变更。变更集里已经带上任意一篇就视为已配对。
    """
    if item.op == "create":
        return GateResult("paired_changes", True, "warn", "新建文档不涉及成对变更")
    if item.op != "edit":
        return _skip("paired_changes", item.op, "warn")
    basename = item.basename
    row = conn.execute(
        "SELECT kind, service FROM doc WHERE basename = ? AND visibility = 'public'",
        (basename,),
    ).fetchone()
    if row is None or row["kind"] == "service" or basename.endswith("-变更历史"):
        return GateResult("paired_changes", True, "warn", "无需成对")

    history = f"{basename}-变更历史"
    found = conn.execute(
        "SELECT path FROM doc WHERE kind = 'service' AND basename = ? AND visibility = 'public' "
        "ORDER BY id DESC LIMIT 1",
        (row["service"],),
    ).fetchone()
    dossier = found["path"] if found is not None else None
    if history in ctx.names or (dossier is not None and dossier in ctx.paths):
        return GateResult("paired_changes", True, "warn", "变更集里已经带上了配对文档")
    todo = []
    if _taken(conn, history):
        todo.append(f"[[{history}]]")
    if dossier is not None:
        todo.append(f"服务档案 {dossier}")
    if not todo:
        return GateResult("paired_changes", True, "warn", "没有需要配对的文档")
    return GateResult(
        "paired_changes",
        False,
        "warn",
        "事实性变更请同步：" + "、".join(todo),
    )


# ── 7. 删除/移动前查反链 ────────────────────────────────────────


def _inbound(conn: sqlite3.Connection, basename: str) -> list[sqlite3.Row]:
    """谁在链接这篇。带上来源的路径、目录与链接形式——判定与呈现都要用。

    取 ``src.dir`` 而不是 ``src.zone``：可见范围的原子是目录前缀，
    「这处反链他看不看得见」只有目录判得准。
    """
    return conn.execute(
        "SELECT src.basename AS src, src.path AS path, src.dir AS dir, l.form AS form, l.line AS line "
        "FROM link l "
        "JOIN doc t   ON t.id = l.target_resolved "
        "JOIN doc src ON src.id = l.src_doc "
        "WHERE t.basename = ? AND t.visibility = 'public' AND src.visibility = 'public' "
        "  AND src.basename <> t.basename "
        "ORDER BY src.basename, l.line",
        (basename,),
    ).fetchall()


def _written_refs(conn: sqlite3.Connection, item: GateItem, ctx: GateContext, *, name_gone: bool) -> list[_Ref]:
    """本变更集动过的文档里，改完、搬完之后还指着这篇原来位置的链接。

    名字没了（删除、改名）→ 裸名和路径形式都算；只换目录 → 只有写了路径的才断。写着别的位置、而那里
    确实有文档的（移动后的新位置、重名的另一篇）不算。
    """
    by_path, by_name = ctx.outgoing
    here = (item.path or "").removesuffix(".md")
    refs = [r for r in by_path.get(item.path or "", ()) if item.path in ctx.vacated]
    for r in by_name.get(item.basename.rsplit("/", 1)[-1], ()):
        if r.form == "bare":
            if name_gone and r.target == item.basename:
                refs.append(r)
        elif r.target == here or (r.target.rsplit("/", 1)[-1] == item.basename and not _doc_at(conn, ctx, f"{r.target}.md")):
            refs.append(r)
    return [r for r in refs if r.src.path != item.path]


def _name_taken_over(conn: sqlite3.Connection, item: GateItem, ctx: GateContext) -> bool:
    """只换了目录，但整个变更集落库之后，短名字归了另一篇重名的（根目录的 README 往下搬）。"""
    if item.op != "move" or not item.path or not item.new_path:
        return False
    name = _stem(item.new_path)
    stay = {t for t in twins_of(conn, item.path) if f"{t}.md" not in ctx.vacated}
    come = {p.removesuffix(".md") for p in ctx.landings if p != item.new_path and _stem(p) == name}
    return loses_short_name(item.basename, item.new_path, stay | come)


def _doc_at(conn: sqlite3.Connection, ctx: GateContext, path: str) -> bool:
    if path in ctx.landings:
        return True
    return conn.execute("SELECT 1 FROM doc WHERE path = ? AND visibility = 'public'", (path,)).fetchone() is not None


def gate_inbound_links(conn: sqlite3.Connection, item: GateItem, ctx: GateContext) -> GateResult:
    """删除/移动前先问：谁还在指着它？

    这道闸门和前面几道方向相反。前面问「新内容合不合规」，对删除无从下手——它没有新内容。
    删除唯一该拦的事是**一次造出一批断链**：删掉一篇被 30 处引用的文档，就是一次制造 30 处
    断链，而闸门 4 拦的正是「不许制造新断链」。

    移动分两种，断的东西不一样：只换目录、不改名时，裸名链接按 basename 解析不受影响，只有
    写了路径的会断；改名时 basename 就是解析键，所有反链一起断。根目录的 README 往下搬也算改名：
    短名字会让给另一篇 README，``[[README]]`` 就悄悄指错了。

    变更集语义：先套用本变更集里的全部改动再数。改过的文档按**改写之后**的正文，搬走的按**新位置**算它的
    相对链接，删掉的不再算——「改名 + 改完全部反链」「整个目录一起搬」放在同一个变更集里就能过，漏一处就拦。

    呈现上有个坑：引用方可能在提案人看不到的目录里。**点出数量，但只报看得见的那些**——
    硬墙不能因为一道闸门就开个缝。
    """
    if item.op not in ("delete", "move"):
        return _skip("inbound_links", item.op)
    basename = (item.basename or "").strip()
    if not basename:
        return GateResult("inbound_links", False, "error", "没有给出目标文档")
    name_gone = item.renamed or (item.op == "delete" and basename not in ctx.recreated) or _name_taken_over(conn, item, ctx)
    refs: list[tuple[str, str, int]] = []
    for r in _inbound(conn, basename):
        if r["path"] in ctx.rewritten or r["path"] in ctx.deleted_paths:
            continue
        if not name_gone and r["form"] not in ("path", "rel"):
            continue
        refs.append((r["src"], r["dir"], r["line"]))
    for ref in _written_refs(conn, item, ctx, name_gone=name_gone):
        refs.append((ref.src.basename, dir_for_path(ref.src.landing or ""), ref.line))
    if not refs:
        if not name_gone:
            return GateResult(
                "inbound_links", True, "error", "只换目录：裸名链接按名解析，不受影响"
            )
        return GateResult("inbound_links", True, "error", "没有别的文档链接它")

    visible = [r for r in refs if ctx.viewer.can_see_dir(r[1])]
    hidden = len(refs) - len(visible)
    named = "、".join(f"[[{src}]]:{line}" for src, _, line in visible[:8])
    more = f" 等 {len(visible)} 处" if len(visible) > 8 else ""
    tail = f"；另有 {hidden} 处在你看不到的范围内" if hidden else ""
    verb = "删除" if item.op == "delete" else "改名"
    return GateResult(
        "inbound_links",
        False,
        "error",
        f"{verb}会一次造出 {len(refs)} 处断链：{named}{more}{tail}。"
        "先把引用改掉，或者让 admin 明确覆盖。",
    )


_GATE_FNS = (
    gate_path_allowed,
    gate_unique_filename,
    gate_clean_filename,
    gate_frontmatter_fields,
    gate_links_resolve,
    gate_no_sensitive,
    gate_paired_changes,
    gate_inbound_links,
)


GateFn = Callable[[sqlite3.Connection, GateItem, GateContext], GateResult]


def run_gate(fn: GateFn, conn: sqlite3.Connection, item: GateItem, ctx: GateContext) -> GateResult:
    """跑一道闸门，再按规范的 ``[rules]`` 调松紧。**不要直接调闸门函数**——那样会绕过配置。

    ``error`` 级别下，闸门自己降成 warn 的（原文就缺的字段这类既有欠账）保持 warn；
    ``paired_changes`` 天生只提示，配成 ``error`` 才会拦。
    """
    result = fn(conn, item, ctx)
    if result.ok or result.gate in NOT_OVERRIDABLE:
        return result
    level = ctx.rules(conn).level(result.gate)
    if level == "off":
        return GateResult(result.gate, True, "warn", "规范里关掉了这条规则")
    if level == "warn" or result.gate == "paired_changes":
        return replace(result, level=level)
    return result


def run_item(conn: sqlite3.Connection, item: GateItem, ctx: GateContext) -> list[GateResult]:
    return [run_gate(fn, conn, item, ctx) for fn in _GATE_FNS]


def run_changeset_gates(
    conn: sqlite3.Connection,
    items: Sequence[GateItem],
    viewer: Viewer,
    *,
    check_write: bool = True,
) -> list[FileReport]:
    """整个变更集过一遍闸门，报告按文件分组，顺序同 items。"""
    ctx = GateContext(viewer=viewer, items=tuple(items), check_write=check_write)
    return [FileReport(it.label, tuple(run_item(conn, it, ctx))) for it in ctx.items]


def item_from_proposal(conn: sqlite3.Connection, proposal: dict[str, Any]) -> GateItem:
    """一条提案的载荷（kind / content / target_*）→ 变更集里的一项。"""
    kind = proposal.get("kind") or ""
    if kind == "create":
        name = (proposal.get("target_filename") or "").strip()
        basename = name[:-3] if name.endswith(".md") else name
        try:
            path = (
                path_in_zone(
                    proposal.get("target_zone") or "",
                    proposal.get("target_dir"),
                    name if name.endswith(".md") else f"{name}.md",
                )
                if name
                else None
            )
        except BadPath:
            path = None
        return GateItem("create", basename, path, content=proposal.get("content") or "")
    basename = (proposal.get("target_basename") or "").strip()
    row = conn.execute(
        "SELECT path, frontmatter, body, fm_present FROM doc "
        "WHERE basename = ? AND visibility = 'public' ORDER BY path LIMIT 1",
        (basename,),
    ).fetchone()
    path = row["path"] if row is not None else None
    if kind == "move":
        name = (proposal.get("target_filename") or f"{_stem(path or basename)}.md").strip()
        if not name.endswith(".md"):
            name = f"{name}.md"
        zone = proposal.get("target_zone") or (layout_of(conn).zone_for(path) if path else "")
        try:
            new_path = path_in_zone(zone, proposal.get("target_dir"), name)
        except BadPath:
            new_path = None
        if row is None or new_path is None:
            return GateItem("move", basename, path, new_path=new_path)
        # 落库时它自己的相对链接会按新位置重写，闸门照重写之后的样子判
        from canon.writeback import linkrewrite  # linkrewrite 依赖引擎，引擎依赖本模块

        old = _reassemble(row)
        moved, _ = linkrewrite.rebase_links(
            old, old_path=path, new_path=new_path, exists=linkrewrite.exists_in_index(conn)
        )
        return GateItem("move", basename, path, content=moved, new_path=new_path, old_text=old)
    if kind == "delete":
        return GateItem("delete", basename, path)
    return GateItem("edit", basename, path, content=proposal.get("content") or "")


def run_gates(
    conn: sqlite3.Connection, proposal: dict[str, Any], viewer: Viewer
) -> list[GateResult]:
    """提案**提交**时用：一条提案 = 只有一项的变更集。

    **不查写权限**（``check_write=False``）：谁能提什么由 ``proposals.submit`` 管；落库那一刻
    引擎按落库人的写权限再跑一遍全套闸门。
    """
    item = item_from_proposal(conn, proposal)
    ctx = GateContext(viewer=viewer, items=(item,), check_write=False)
    return run_item(conn, item, ctx)
