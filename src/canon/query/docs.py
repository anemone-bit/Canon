"""文档取数。

每个函数都同时过**可见目录**与 ``visibility = 'public'`` 两道 WHERE（都在 ``scope_clause`` 里）。
zone 不可见时返回 None / 空列表，**不是抛权限错**——硬墙语义是
「对该用户不存在」，区分「无权」与「不存在」本身就会泄露存在性。
"""

from __future__ import annotations

import datetime
import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from canon.core.layout import ROOT_ZONE, layout_of
from canon.core.provenance import Provenance, from_doc_row
from canon.core.scopes import normalize_prefix, visible_dirs_multi
from canon.identity.access import Viewer
from canon.parse.markdown_scan import split_sections

_DOC_FIELDS = (
    "d.id, d.path, d.basename, d.title, d.zone, d.service, d.body, d.frontmatter, "
    "d.evidence, d.evidence_cat, d.verified, d.kind, d.baseline_date, d.updated, d.undated, d.repo, d.branch, "
    "d.commit_sha, d.fm_present, d.fm_error, d.content_sha, d.git_updated_at"
)


@dataclass(frozen=True, slots=True)
class DocView:
    doc_id: int
    path: str
    basename: str
    title: str
    zone: str
    service: str | None
    body: str
    frontmatter: dict[str, Any]
    provenance: Provenance
    #: 这篇当前的版本号（= doc.content_sha）。as_dict 不带它——网页端用
    #: /api/doc/{b}/raw拿版本，阅读载荷不变。
    version: str | None = None
    #: 最后改动的日期：写了 ``updated`` 听它的，没写就是 git（不在 git 里的看文件）的时间。
    changed: str | None = None

    def as_dict(self, *, include_body: bool = True) -> dict[str, Any]:
        out: dict[str, Any] = {
            "doc_id": self.doc_id,
            "basename": self.basename,
            "title": self.title,
            "zone": self.zone,
            "service": self.service,
            "frontmatter": self.frontmatter,
            "changed": self.changed,
            "provenance": self.provenance.as_dict(),
        }
        if include_body:
            out["body"] = self.body
        return out


def index_dirs(conn: sqlite3.Connection) -> tuple[str, ...]:
    """索引里出现过的全部**公共**目录。展开前缀规则要用它——**只有这里知道库里有什么**。"""
    return tuple(
        r["dir"]
        for r in conn.execute(
            "SELECT DISTINCT dir FROM doc WHERE visibility = 'public' ORDER BY dir"
        )
        if r["dir"]
    )


def visible_dirs(conn: sqlite3.Connection, viewer: Viewer) -> frozenset[str] | None:
    """Viewer 的规则展开成具体目录集合。``None`` 表示不受目录限制（全库放行）。

    92 个目录 × 几条规则，一次几十微秒，不做缓存——缓存的失效时机（重建索引、
    改角色规则）比省下的时间难维护得多。

    带了 ``dir_allowlist`` 时再与白名单取交集：预处理 agent 的收窄只在这里与
    ``Viewer.can_see_dir`` 两处生效，``scope_clause`` 建在这里之上，不会多出第二套过滤。
    """
    if viewer.unrestricted:
        return None
    dirs = visible_dirs_multi(index_dirs(conn), viewer.rules_by_role)
    if viewer.dir_allowlist is not None:
        dirs = dirs & viewer.dir_allowlist
    return dirs


def scope_clause(
    conn: sqlite3.Connection, viewer: Viewer, alias: str = "d"
) -> tuple[str, list[Any]] | None:
    """把 Viewer 变成 SQL 片段。**全库只有这一处**。

    返回 None 表示这个人什么都看不到，调用方直接给空结果——不是抛权限错，
    硬墙语义是"不存在"。

    ``visibility = 'public'`` 是**硬条件**，不看 Viewer。
    """
    public = f"{alias}.visibility = 'public'"
    dirs = visible_dirs(conn, viewer)
    if dirs is None:
        return public, []
    if not dirs:
        return None
    return (
        f"{alias}.dir IN (" + ", ".join("?" * len(dirs)) + f") AND {public}",
        sorted(dirs),
    )


def _scope(conn: sqlite3.Connection, viewer: Viewer) -> tuple[str, list[Any]] | None:
    return scope_clause(conn, viewer)


def _dir_filter(directory: str) -> tuple[str, list[str]]:
    """"这个目录及其子目录"的 SQL 片段。目录名里的 ``%`` ``_`` ``\\`` 必须转义——

    这个参数从 ``/api/dir?path=`` 直接过来，不转义的话 ``?path=%`` 就是
    「列出我能看见的一切」，端点自己的「没有这个目录 → 404」契约一个字符就被绕过。
    （越权是另一回事：``scope_clause`` 的 ``d.dir IN (...)`` 与这里是 AND，
    返回集永远是可见集的子集。）此外目录名里含 ``_`` 很常见，
    不转义的话走的是比「这个目录」更宽的模式。
    """
    esc = directory.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "(d.dir = ? OR d.dir LIKE ? ESCAPE '\\')", [directory, f"{esc}/%"]


def _to_view(row: sqlite3.Row, today: datetime.date | None = None) -> DocView:
    try:
        fm = json.loads(row["frontmatter"])
    except ValueError:
        fm = {}
    return DocView(
        doc_id=row["id"],
        path=row["path"],
        basename=row["basename"],
        title=row["title"],
        zone=row["zone"],
        service=row["service"],
        body=row["body"],
        frontmatter=fm if isinstance(fm, dict) else {},
        provenance=from_doc_row(row, today=today),
        version=row["content_sha"],
        changed=row["updated"] or (row["git_updated_at"] or "")[:10] or None,
    )


def get_doc(
    conn: sqlite3.Connection,
    *,
    viewer: Viewer,
    basename: str | None = None,
    path: str | None = None,
    today: datetime.date | None = None,
) -> DocView | None:
    """按 basename 或 path 取一篇；不可见即不存在。"""
    scope = _scope(conn, viewer)
    if scope is None or (basename is None and path is None):
        return None
    clause, params = scope
    if basename is not None:
        # 名字优先；给的是库内路径（带不带 .md 都行）也认
        by_path = basename if basename.lower().endswith(".md") else f"{basename}.md"
        key_sql, key = "d.id = coalesce(" \
            "(SELECT id FROM doc WHERE basename = ? AND visibility = 'public'), " \
            "(SELECT id FROM doc WHERE path = ? AND visibility = 'public'))", [basename, by_path]
    else:
        key_sql, key = "d.path = ?", [path]
    row = conn.execute(
        f"SELECT {_DOC_FIELDS} FROM doc d WHERE {key_sql} AND {clause} ORDER BY d.path LIMIT 1",
        [*key, *params],
    ).fetchone()
    return None if row is None else _to_view(row, today)


def list_sections(
    conn: sqlite3.Connection, basename: str, *, viewer: Viewer
) -> list[dict[str, Any]]:
    """文档大纲。也是 ``get_section`` 的可选值清单。"""
    doc = get_doc(conn, viewer=viewer, basename=basename)
    if doc is None:
        return []
    from canon.parse.render import slug

    return [
        {
            "heading": s.heading,
            "level": s.level,
            "line": s.start_line,
            # 与正文里 <h*> 的 id 同源，不要在前端另算一份
            "anchor": slug(s.heading),
        }
        for s in split_sections(doc.body)
        if s.heading
    ]


# ── 小节与大纲 ────────────────────────────
#
# 这一层只管**语义**，不管预算：上下文预算是工具层的策略。网页端在
# 浏览器里渲染，给它一个截断过的正文只会让页面变成半截。

OUTLINE_CAP = 60


@dataclass(frozen=True, slots=True)
class _Node:
    level: int
    heading: str
    start_line: int
    end_line: int  # 含子树
    end: int  # 子树在列表里的结束下标（不含）


@dataclass(frozen=True, slots=True)
class SectionView:
    """一个小节，以及往下 / 往旁边走所需要的最少信息。"""

    heading: str
    level: int
    text: str
    path: list[str]  # 面包屑，含自己
    prev: str | None  # 同级前一条
    next: str | None  # 同级后一条
    children: list[dict[str, Any]]  # 直接子标题，带含子树字节


def _nodes(body: str) -> tuple[list[_Node], list[str]]:
    """带标题的小节 + 各自子树的行边界。无标题的前言不进这棵树。

    子树 = 到下一个 ``level <= 自己`` 的标题之前。这与
    ``split_sections`` 的平铺语义**不同**，后者一律切到下一个任意级别的标题——
    ``render`` 与 ``structure`` 依赖的正是平铺那一套，所以那边不能动。
    """
    lines = body.split("\n")
    secs = [s for s in split_sections(body) if s.heading]
    out: list[_Node] = []
    for i, sec in enumerate(secs):
        j = i + 1
        while j < len(secs) and secs[j].level > sec.level:
            j += 1
        out.append(
            _Node(
                level=sec.level,
                heading=sec.heading,
                start_line=sec.start_line,
                end_line=secs[j - 1].end_line,
                end=j,
            )
        )
    return out, lines


def _text_of(lines: list[str], node: _Node) -> str:
    return "\n".join(lines[node.start_line : node.end_line + 1])


def _bytes_of(lines: list[str], node: _Node) -> int:
    return len(_text_of(lines, node).encode("utf-8"))


def build_outline(
    body: str, *, budget: int, cap: int = OUTLINE_CAP
) -> list[dict[str, Any]]:
    """自适应大纲：子树超 ``budget`` 就展开它的子标题，否则就此打住。

    下钻深度由**体积**决定而不是层级——固定到 ``##`` 一级的大纲对最需要大纲的
    那几篇恰好最没用（``crm-库表结构`` 204 个标题，L1+L2 只有 3 条）。

    每条带 ``bytes``（含子树），照着取不会撞上工具层的上限。
    """
    nodes, lines = _nodes(body)
    out: list[dict[str, Any]] = []

    def walk(lo: int, hi: int) -> None:
        if lo >= hi or len(out) >= cap:
            return
        level = min(n.level for n in nodes[lo:hi])
        i = lo
        while i < hi and len(out) < cap:
            node = nodes[i]
            if node.level != level:
                i += 1
                continue
            size = _bytes_of(lines, node)
            out.append(
                {
                    "heading": node.heading,
                    "level": node.level,
                    "line": node.start_line,
                    "bytes": size,
                }
            )
            if size > budget and node.end > i + 1:
                walk(i + 1, node.end)
            i = node.end

    walk(0, len(nodes))
    return out[:cap]


def slice_section(body: str, section: str) -> SectionView | None:
    """按标题精确匹配切一节，**含它的全部子节**。

    三条边界：level 0 前言不延伸（它没有同级后继，延伸等于吞掉全文）；
    同名标题取第一个；叶子小节的返回一字不变。
    """
    want = section.strip()
    secs = split_sections(body)
    lines = body.split("\n")
    hit = next((i for i, s in enumerate(secs) if s.heading == want), None)
    if hit is None:
        return None
    sec = secs[hit]
    if sec.level == 0:
        return SectionView(
            heading=sec.heading,
            level=0,
            text=sec.text,
            path=[],
            prev=None,
            next=None,
            children=[],
        )
    end = hit + 1
    while end < len(secs) and secs[end].level > sec.level:
        end += 1
    text = "\n".join(lines[sec.start_line : secs[end - 1].end_line + 1])

    path: list[str] = []
    level = sec.level
    for i in range(hit - 1, -1, -1):
        if secs[i].heading and secs[i].level < level:
            path.append(secs[i].heading)
            level = secs[i].level
    path.reverse()
    path.append(sec.heading)

    prev = next_ = None
    for i in range(hit - 1, -1, -1):
        if secs[i].level < sec.level:
            break
        if secs[i].level == sec.level:
            prev = secs[i].heading
            break
    for i in range(end, len(secs)):
        if secs[i].level < sec.level:
            break
        if secs[i].level == sec.level:
            next_ = secs[i].heading
            break

    children: list[dict[str, Any]] = []
    nodes, node_lines = _nodes(text)
    if nodes:
        child_level = min((n.level for n in nodes[1:]), default=None)
        if child_level is not None:
            children = [
                {
                    "heading": n.heading,
                    "level": n.level,
                    "bytes": _bytes_of(node_lines, n),
                }
                for n in nodes[1:]
                if n.level == child_level
            ]

    return SectionView(
        heading=sec.heading,
        level=sec.level,
        text=text,
        path=path,
        prev=prev,
        next=next_,
        children=children,
    )


def section_view(
    conn: sqlite3.Connection, basename: str, section: str, *, viewer: Viewer
) -> SectionView | None:
    doc = get_doc(conn, viewer=viewer, basename=basename)
    return None if doc is None else slice_section(doc.body, section)


def get_section(
    conn: sqlite3.Connection, basename: str, section: str, *, viewer: Viewer
) -> str | None:
    """按小节标题取正文，**含子节**。找不到返回 None。

    整篇灌进 agent 上下文是不可行的（``crm-库表结构`` 4000+ 行），按小节取是
    上下文预算的主要控制点。
    """
    view = section_view(conn, basename, section, viewer=viewer)
    return None if view is None else view.text


def outline(
    conn: sqlite3.Connection,
    basename: str,
    *,
    viewer: Viewer,
    budget: int,
    cap: int = OUTLINE_CAP,
) -> list[dict[str, Any]]:
    doc = get_doc(conn, viewer=viewer, basename=basename)
    return [] if doc is None else build_outline(doc.body, budget=budget, cap=cap)


def list_docs(
    conn: sqlite3.Connection,
    *,
    viewer: Viewer,
    zone: str | None = None,
    dir: str | None = None,
    service: str | None = None,
    limit: int = 200,
    offset: int = 0,
    today: datetime.date | None = None,
) -> list[DocView]:
    scope = _scope(conn, viewer)
    if scope is None:
        return []
    clause, params = scope
    if zone is not None:
        # zone 只是展示分区，拿它筛选照样要先过可见目录那道墙
        clause += " AND d.zone = ?"
        params.append(zone)
    if dir is not None:
        sub, sub_params = _dir_filter(normalize_prefix(dir))
        clause += f" AND {sub}"
        params.extend(sub_params)
    if service is not None:
        clause += " AND d.service = ?"
        params.append(service)
    rows = conn.execute(
        f"SELECT {_DOC_FIELDS} FROM doc d WHERE {clause} ORDER BY d.path LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return [_to_view(r, today) for r in rows]


def recently_updated(
    conn: sqlite3.Connection,
    *,
    viewer: Viewer,
    limit: int = 20,
    today: datetime.date | None = None,
) -> list[DocView]:
    """最后改动的排前面：写了 ``updated`` 听它的，没写的看 git 时间。"""
    scope = _scope(conn, viewer)
    if scope is None:
        return []
    clause, params = scope
    rows = conn.execute(
        f"SELECT {_DOC_FIELDS} FROM doc d WHERE {clause} "
        "ORDER BY COALESCE(d.updated, substr(d.git_updated_at, 1, 10), '') DESC, d.path LIMIT ?",
        [*params, limit],
    ).fetchall()
    return [_to_view(r, today) for r in rows]


def nav_docs(conn: sqlite3.Connection, *, viewer: Viewer) -> list[dict[str, Any]]:
    """侧栏要的全部可见文档，一次给完。

    不分 zone、不分页、不懒加载：800 篇约 180 KB，gzip 后约 20 KB（``web.middleware.Compress`` 在压）。

    ``dir`` 直接给出去，树由前端建。
    """
    scope = _scope(conn, viewer)
    if scope is None:
        return []
    clause, params = scope
    rows = conn.execute(
        f"SELECT d.path, d.basename, d.title, d.dir, d.zone FROM doc d "
        f"WHERE {clause} ORDER BY d.path",
        params,
    ).fetchall()
    return [
        {
            "path": r["path"],
            "basename": r["basename"],
            "title": r["title"],
            "dir": r["dir"],
            "zone": r["zone"],
        }
        for r in rows
    ]


def zone_counts(conn: sqlite3.Connection, *, viewer: Viewer) -> list[tuple[str, int]]:
    scope = _scope(conn, viewer)
    if scope is None:
        return []
    clause, params = scope
    rows = conn.execute(
        f"SELECT d.zone, count(*) n FROM doc d WHERE {clause} GROUP BY d.zone ORDER BY n DESC",
        params,
    ).fetchall()
    return [(r["zone"], r["n"]) for r in rows]


def uses_evidence(conn: sqlite3.Connection, *, viewer: Viewer) -> bool:
    """看得见的文档里有没有写 ``evidence`` 的。一篇都没有，界面就不提「依据」这回事。"""
    scope = _scope(conn, viewer)
    if scope is None:
        return False
    clause, params = scope
    return conn.execute(
        f"SELECT 1 FROM doc d WHERE d.evidence IS NOT NULL AND {clause} LIMIT 1", params
    ).fetchone() is not None


def docs_by_repo(
    conn: sqlite3.Connection, repo: str, *, viewer: Viewer, limit: int = 200
) -> list[DocView]:
    """frontmatter ``repo`` 写着这个仓库的可见文档（不区分大小写），按路径排。

    ``repo`` 写成 YAML 列表的文档在索引里是 ``parse.frontmatter.scalar`` 拼出来的
    「a, b」（逗号+空格）；但 ``repo`` 直接写成一个纯字符串（``repo: a,b`` 或
    ``repo: a , b``）时，YAML 原样存库，逗号两边有没有空格全凭作者手滑——假定
    分隔符一定是「, 」会把第一项之后的全部静默吞掉。所以比较前先把两边的空格全部去掉，只留逗号定界：
    ``instr(',a,b,', ',a,')``——子串安全性仍然成立（部分名字 ``acme.cr``、
    跨连字符的 ``crm`` 对 ``crm-admin`` 都不会误中），因为定界符在两边都保留。
    """
    key = (repo or "").strip().lower().replace(" ", "")
    scope = _scope(conn, viewer)
    if scope is None or not key:
        return []
    clause, params = scope
    rows = conn.execute(
        f"SELECT {_DOC_FIELDS} FROM doc d WHERE d.repo IS NOT NULL "
        "AND instr(',' || replace(lower(d.repo), ' ', '') || ',', ',' || ? || ',') > 0 "
        f"AND {clause} ORDER BY d.path LIMIT ?",
        [key, *params, limit],
    ).fetchall()
    return [_to_view(r) for r in rows]


def root_rule_docs(conn: sqlite3.Connection, *, viewer: Viewer) -> list[str]:
    """看得见的根级文档（``dir = '.'``，去掉 README）——whoami 的 ``rule_docs``。

    约定：库根目录放的是「怎么用这个库」的说明，接入的客户端据此读规矩，不写死文件名。
    """
    scope = _scope(conn, viewer)
    if scope is None:
        return []
    clause, params = scope
    rows = conn.execute(
        f"SELECT d.basename FROM doc d WHERE d.dir = '.' AND {clause} ORDER BY d.basename",
        params,
    ).fetchall()
    return [r["basename"] for r in rows if r["basename"] != "README"]


def visible_basenames(conn: sqlite3.Connection, *, viewer: Viewer) -> dict[str, str]:
    """basename → path，供渲染器解析 wiki 链接（不可见的目标当作不存在）。"""
    scope = _scope(conn, viewer)
    if scope is None:
        return {}
    clause, params = scope
    return {
        r["basename"]: r["path"]
        for r in conn.execute(
            f"SELECT d.basename, d.path FROM doc d WHERE {clause} ORDER BY d.path DESC", params
        )
    }


def find_asset(conn: sqlite3.Connection, key: str, *, viewer: Viewer) -> str | None:
    """按路径 / 文件名 / 去扩展名文件名查附件，返回库内相对路径。

    两道门：

    1. ``asset`` 表就是白名单——没登记的路径一律取不到，路径遍历无从谈起；
    2. **至少有一篇对该 viewer 可见的文档引用了它**。
       附件是文档的一部分，不是独立知识；此前这里只过 visibility、不过可见范围，
       等于产品账号能直接下到 ``program/apis/`` 下的附件与 SQL。
       被多篇引用时**任一篇可见即可见**（与知识库"附件放主引用方镜像路径、
       其余照常引用"的约定一致）；孤儿附件因此只有全库放行的人取得到。

    先按完整路径认，没有这条路径再按名字找——与 ``parse.links.build_asset_map`` 同一个顺序。
    """
    scope = scope_clause(conn, viewer)
    if scope is None:
        return None
    clause, params = scope
    visible = (
        "a.visibility = 'public' AND EXISTS ("
        "  SELECT 1 FROM link l JOIN doc d ON d.id = l.src_doc "
        f"  WHERE l.target_asset = a.id AND {clause})"
    )
    exact = conn.execute(
        f"SELECT a.path FROM asset a WHERE a.path = ? AND {visible}", [key, *params]
    ).fetchone()
    if exact is not None:
        return exact["path"]
    rows = conn.execute(
        "SELECT a.path, a.basename FROM asset a "
        f"WHERE (a.basename = ? OR substr(a.basename, 1, length(?) + 1) = ? || '.') AND {visible} "
        "ORDER BY a.basename <> ?, a.path",
        [key, key, key, *params, key],
    ).fetchall()
    for row in rows:
        if key in (row["basename"], row["basename"].rsplit(".", 1)[0]):
            return row["path"]
    return None


def sequence_or_none(values: Sequence[str] | None) -> tuple[str, ...] | None:
    return None if not values else tuple(values)


def known_zones(conn: sqlite3.Connection, *, viewer: Viewer) -> list[str]:
    """看得见的分区：先按规范里的声明顺序，再是库里实际有的其余顶层目录，根级（``.``）在最后。

    规范声明了、还没有文档的分区也在里面——新库就是从往空分区里写第一篇开始的。
    """
    declared = [s.path for s in layout_of(conn).sections]
    # 已经按可见范围过滤过的：只看得到某个子目录的人，那个分区也在里面
    present = {z for z, _ in zone_counts(conn, viewer=viewer)}
    rest = sorted(present - {*declared, ROOT_ZONE})
    return [z for z in (*declared, *rest, ROOT_ZONE) if z in present or viewer.can_see_dir(z)]


def zone_directories(
    conn: sqlite3.Connection, *, viewer: Viewer
) -> dict[str, list[str]]:
    """每个可见分区下**已经存在**的子目录（相对分区目录，POSIX），给「新建文档放哪儿」的选择器用。

    从 ``doc.path`` 现算而不是扫盘：扫盘会看见提案人无权看到的目录，
    而这份列表是要发到浏览器里去的。
    """
    out: dict[str, set[str]] = {z: set() for z in known_zones(conn, viewer=viewer)}
    scope = _scope(conn, viewer)
    if scope is None:
        return {z: [] for z in out}
    clause, params = scope
    rows = conn.execute(
        f"SELECT DISTINCT d.zone AS zone, d.dir AS dir FROM doc d WHERE {clause}", params
    ).fetchall()
    for r in rows:
        zone, parent = r["zone"], r["dir"]
        if zone in out and zone != ROOT_ZONE and parent.startswith(zone + "/"):
            out[zone].add(parent[len(zone) + 1 :])
    return {z: sorted(dirs) for z, dirs in out.items()}
