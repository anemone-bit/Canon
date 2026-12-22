"""遍历知识库、解析文档、写入索引库。

目录怎么分区、哪些路径不算知识库，看库根的 ``canon.toml``（``core/layout.py``）；没有这个文件时
任意目录结构都照样索引。写进去的每一行 ``visibility`` 都是 ``'public'``。
"""

from __future__ import annotations

import datetime
import io
import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from canon.core.audit import now_iso
from canon.core.db import get_meta, rebuild_transaction, set_meta
from canon.core.layout import (
    CONFIG_NAME,
    FREE,
    META_LAYOUT,
    META_LAYOUT_ERROR,
    Layout,
    LayoutError,
    is_guide,
    layout_of,
    parse_layout,
    read_config,
    stored_text,
)
from canon.core.paths import resolved_rel
from canon.core.scopes import dir_for_path
from canon.core.version import content_version
from canon.core.zones import normalize_rel_path
from canon.indexing.gitsync import GitError, changed_markdown, git_times
from canon.parse.frontmatter import evidence_category, iso_date, parse_frontmatter, scalar
from canon.parse.links import assign_basenames, rebuild_links
from canon.parse.markdown_scan import extract_title
from canon.parse.structure import rebuild_structure
from canon.parse.synonyms import SYNONYM_DOC_PATH, Parsed, prepare_synonyms, store_synonyms
from canon.parse.tags import rebuild_tags
from canon.parse.terms import rebuild_terms
from canon.parse.tokenizer import tokenize
from canon.query.services import rebuild_services

#: ``visibility`` 列唯一会写的值；读路径上 ``visibility = 'public'`` 是硬条件。
PUBLIC = "public"

SKIP_DIRS = {".git", ".obsidian", ".trash", "node_modules", "__pycache__"}
def _escapes_via_symlink(entry: Path, top: Path) -> bool:
    """``entry``（文件或目录）是符号链接，或者磁盘上的真实落点跟它的字面相对路径对不上。

    两道判断都要：``is_symlink()`` 挡住绝大多数情况，但 Windows 的目录联接
    （junction）不被它认作符号链接——``resolved_rel`` 用实际 ``resolve()`` 的结果
    跟字面路径比对，这类联接解出来的落点一样会不一致。
    不看目标在库内还是库外：库外是把服务器上任意文件读进索引当知识库内容；库内
    别处则是一条不受权限模型约束的"别名"，能让某个角色借着自己可见目录下的这一条，
    读到按 zone/dir 规则本来看不见的原文。
    """
    if entry.is_symlink():
        return True
    rel = entry.relative_to(top).as_posix()
    return resolved_rel(top, rel) != rel

_DOC_COLUMNS = (
    "path",
    "basename",
    "title",
    "zone",
    "dir",
    "service",
    "frontmatter",
    "fm_present",
    "fm_error",
    "evidence",
    "evidence_cat",
    "kind",
    "verified",
    "baseline_date",
    "updated",
    "undated",
    "repo",
    "branch",
    "visibility",
    "commit_sha",
    "created_at",
    "git_updated_at",
    "content_sha",
    "body",
)


@dataclass(frozen=True, slots=True)
class IndexStats:
    docs: int = 0
    links: int = 0
    broken_links: int = 0
    services: int = 0
    service_edges: int = 0
    errors: tuple[str, ...] = ()


def parse_doc(rel_path: str, text: str, layout: Layout = FREE) -> dict:
    """把一篇 md 的原文变成 doc 表的一行（纯函数，不碰 IO）。"""
    path = normalize_rel_path(rel_path)
    basename = path.rsplit("/", 1)[-1]
    if basename.endswith(".md"):
        basename = basename[:-3]
    fm, body = parse_frontmatter(text)
    data = fm.data
    evidence = scalar(data.get("evidence"))
    category = evidence_category(evidence)
    updated = iso_date(data.get("updated"))
    must_date = "updated" in layout.required_for(path) and not is_guide(path)
    return {
        "path": path,
        "basename": basename,
        "title": extract_title(data, body, basename),
        "zone": layout.zone_for(path),
        # 权限判定用的目录（见 core/scopes）
        "dir": dir_for_path(path),
        "service": scalar(data.get("service")),
        "frontmatter": json.dumps(data, ensure_ascii=False, default=str),
        "fm_present": int(fm.present),
        "fm_error": fm.error,
        "evidence": evidence,
        "evidence_cat": category,
        "kind": layout.kind_for(path, data.get("kind")),
        "verified": int(category in layout.verified),
        "baseline_date": iso_date(data.get("baseline_date")),
        "updated": updated,
        "undated": int(must_date and not updated),
        "repo": scalar(data.get("repo")),
        "branch": scalar(data.get("branch")),
        "body": body,
    }


def _times_for(root: Path) -> dict[str, tuple[str, str]]:
    """路径 → (created_at, git_updated_at)。不是 git 仓库就返回空字典。"""
    try:
        return git_times(root)
    except GitError:
        return {}


def _fill_times(row: dict, root: Path, times: dict[str, tuple[str, str]]) -> None:
    """回填两列。git 里没有这个路径（未提交的新文件、不是 git 仓库的副本）就用 mtime 兜底。"""
    hit = times.get(row["path"])
    if hit is not None:
        row["created_at"], row["git_updated_at"] = hit
        return
    try:
        mtime = (root / row["path"]).stat().st_mtime
    except OSError:
        row["created_at"] = row["git_updated_at"] = None
        return
    stamp = datetime.datetime.fromtimestamp(mtime, datetime.UTC).isoformat()
    row["created_at"] = row["git_updated_at"] = stamp


def _fts_row(row: dict) -> tuple[str, str]:
    """一篇文档的全文索引行：（分过词的标题, 分过词的正文）。

    纯 CPU、不碰库，**必须在写事务外面算**：jieba 是整轮索引里最慢的一步（一千篇约十几
    秒），占着写锁做的话，这段时间别的连接一写库就是 ``database is locked``。

    检索同义词表只按标题进全文索引、正文留空：它把每个词都列了一遍，
    正文进了索引，搜哪个词它都排在前面。全量、增量都经过这里；``doc`` 表里的正文照常存。
    """
    if row["path"] == SYNONYM_DOC_PATH:
        return tokenize(row["title"]), ""
    return tokenize(row["title"]), tokenize(row["body"])


def _read(file: Path) -> tuple[str, str]:
    """读一篇：返回（正文文本，版本号），只读一次盘。

    文本与 ``Path.read_text(encoding="utf-8", errors="replace")`` 逐字相同（通用换行：
    CRLF / CR 都成 LF）；版本号按原始字节算。
    """
    raw = file.read_bytes()
    text = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", errors="replace").read()
    return text, content_version(raw)


class Indexer:
    """索引编排者：唯一同时碰文件系统与数据库的类。"""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    @staticmethod
    def iter_assets(root: Path, layout: Layout = FREE, _top: Path | None = None) -> Iterator[Path]:
        """库内的非 md 文件（附件）。同样跳过 .git 等目录、规范里 ``ignore`` 的路径、符号链接 / 联接
        （见 ``_escapes_via_symlink``）。"""
        top = _top or Path(root)
        for entry in sorted(Path(root).iterdir(), key=lambda p: p.name):
            if layout.is_ignored(entry.relative_to(top).as_posix()):
                continue
            if _escapes_via_symlink(entry, top):
                continue
            if entry.is_dir():
                if entry.name in SKIP_DIRS or entry.name.startswith("."):
                    continue
                yield from Indexer.iter_assets(entry, layout, top)
            elif (
                entry.suffix.lower() != ".md"
                and not entry.name.startswith(".")
                and not (top == Path(root) and entry.name == CONFIG_NAME)
            ):
                yield entry

    @staticmethod
    def iter_markdown(root: Path, layout: Layout = FREE, _top: Path | None = None) -> Iterator[Path]:
        """深度优先遍历 .md，跳过 .git 等目录、规范里 ``ignore`` 的路径与符号链接 / 联接；顺序稳定，
        便于复现。

        符号链接与"解出来的落点跟字面路径对不上"的目录联接一律跳过（见
        ``_escapes_via_symlink``）——文件不收，目录不下钻（哪怕就在顶层），不看它
        指向库内还是库外：指向库外的会把服务器上任意
        文件读进索引当成知识库内容；指向库内别处的则是一个不受权限模型约束的"别名"，
        能让某个角色借着自己可见目录下的这一条别名，读到本来按 zone/dir 规则看不见的
        那篇原文——两种都不是知识库应有的内容。``_raw_doc`` 与 ``/asset/{key}`` 那两层的
        ``resolved_rel`` 检查是第二道防线（防索引落后于磁盘变化），这里才是第一道。
        """
        top = _top or Path(root)
        for entry in sorted(Path(root).iterdir(), key=lambda p: p.name):
            if layout.is_ignored(entry.relative_to(top).as_posix()):
                continue
            if _escapes_via_symlink(entry, top):
                continue
            if entry.is_dir():
                if entry.name in SKIP_DIRS or entry.name.startswith("."):
                    continue
                yield from Indexer.iter_markdown(entry, layout, top)
            elif entry.suffix.lower() == ".md":
                yield entry

    def full_rebuild(self, kb_root: Path, *, commit_sha: str | None = None) -> IndexStats:
        """重建公共主树的全部索引；失败整体回滚。"""
        root = Path(kb_root)
        rows: list[dict] = []
        layout_text, layout, layout_error = self._read_layout(root)
        errors = [f"{CONFIG_NAME}：{layout_error}"] if layout_error else []
        times = _times_for(root)
        for file in self.iter_markdown(root, layout):
            rel = file.relative_to(root).as_posix()
            text, version = _read(file)
            row = parse_doc(rel, text, layout)
            row["content_sha"] = version
            row["visibility"] = PUBLIC
            row["commit_sha"] = commit_sha
            _fill_times(row, root, times)
            rows.append(row)
        # 分词在事务外面做完，事务里只剩落库（见 ``_fts_row``）；同义词表的解析也要切词，同理
        fts = [_fts_row(row) for row in rows]
        lexicon = next((row["body"] for row in rows if row["path"] == SYNONYM_DOC_PATH), None)
        synonyms = prepare_synonyms(lexicon)

        assets = [
            (f.relative_to(root).as_posix(), f.name, PUBLIC) for f in self.iter_assets(root, layout)
        ]

        with rebuild_transaction(self.conn):
            # 规范要先落：后处理遍（服务归属）按它算
            set_meta(self.conn, META_LAYOUT, layout_text)
            set_meta(self.conn, META_LAYOUT_ERROR, layout_error)
            self._replace_docs(rows, fts)
            self._replace_assets(assets)
            stats = IndexStats(docs=len(rows), errors=tuple(errors))
            stats = self._post_passes(stats, synonyms=synonyms)
            self._stamp()
            if commit_sha is not None:
                set_meta(self.conn, "commit_sha", commit_sha)
        return stats

    def _read_layout(self, root: Path) -> tuple[str, Layout, str]:
        """这一轮用的规范：（原文, 解析结果, 错误）。``canon.toml`` 写坏了就沿用索引里上一版能用的，
        不因为一个错字让整个站点没有索引；错误带回去给人看。"""
        try:
            text = read_config(root)
            return text, parse_layout(text), ""
        except LayoutError as exc:
            return stored_text(self.conn), layout_of(self.conn), str(exc)

    def layout_changed(self, root: Path) -> bool:
        """库里的 ``canon.toml`` 与索引所依据的那一版不同（内容变了，或对错变了）。"""
        text, _, error = self._read_layout(Path(root))
        return text != stored_text(self.conn) or error != (get_meta(self.conn, META_LAYOUT_ERROR) or "")

    def _stamp(self) -> None:
        """记下「索引换了一版」：时间，外加一个每轮加一的版本号 ``index_gen``。

        时间只精确到秒，同一秒里重建两次就分不出先后；按索引内容做缓存的地方
        （首页聚合，``web/api/session.py``）靠 ``index_gen`` 认版本。在重建事务里调。
        """
        set_meta(self.conn, "indexed_at", now_iso())
        gen = int(get_meta(self.conn, "index_gen", "0") or 0)
        set_meta(self.conn, "index_gen", str(gen + 1))

    def _post_passes(
        self, stats: IndexStats, *, synonyms: Parsed, term_dirs: set[str] | None = None
    ) -> IndexStats:
        """链接遍、服务遍与同义词遍。

        全文索引不在这里：它跟着 doc 行一起落（``_replace_docs`` / ``incremental``），
        分词早在事务外面做完了。``term_dirs`` 给了就只重算这几个目录的词频（增量用）。
        同义词表全量、增量每轮都整张重写；``synonyms`` 是事务外面解析好的（``prepare_synonyms``），
        这里只落库。
        """
        assign_basenames(self.conn, PUBLIC)
        total, broken = rebuild_links(self.conn, PUBLIC)
        rebuild_tags(self.conn, PUBLIC)
        rebuild_terms(self.conn, PUBLIC, dirs=term_dirs)
        rebuild_structure(self.conn, PUBLIC)
        store_synonyms(self.conn, synonyms)
        self._blank_lexicon_body()
        n_services, n_edges = rebuild_services(self.conn)
        return replace(
            stats,
            links=total,
            broken_links=broken,
            services=n_services,
            service_edges=n_edges,
        )

    def _blank_lexicon_body(self) -> None:
        """保证词表文档在全文索引里的正文是空的（自愈）。

        正文进了全文索引的话，搜词表里的任何一个词它都排在前面。``_fts_row`` 只管这一轮落库的文档，
        所以每轮在事务里再清一次：只动正文那一列、不分词，已经是空的就不写。
        """
        row = self.conn.execute(
            "SELECT id FROM doc WHERE path = ? AND visibility = ?", (SYNONYM_DOC_PATH, PUBLIC)
        ).fetchone()
        if row is not None:
            self.conn.execute(
                "UPDATE doc_fts SET body = '' WHERE rowid = ? AND body <> ''", (row["id"],)
            )

    def _replace_assets(self, rows: list[tuple[str, str, str]]) -> None:
        self.conn.execute("DELETE FROM asset WHERE visibility = ?", (PUBLIC,))
        self.conn.executemany(
            "INSERT INTO asset (path, basename, visibility) VALUES (?,?,?)", rows
        )

    def _replace_docs(self, rows: list[dict], fts: list[tuple[str, str]]) -> None:
        """整批换掉公共文档与它们的全文索引。``fts`` 与 ``rows`` 一一对应（见 ``_fts_row``）。"""
        # doc 的 id 这一轮全部重排，全文索引跟着整批换：公共文档名下的旧行、没有主的孤儿行
        # 一条不留（文档变少时旧 rowid 没人接手，以前就这么攒出过孤儿）。
        self.conn.execute(
            "DELETE FROM doc_fts WHERE rowid NOT IN (SELECT id FROM doc WHERE visibility <> ?)",
            (PUBLIC,),
        )
        self.conn.execute("DELETE FROM doc WHERE visibility = ?", (PUBLIC,))
        self.conn.executemany(
            f"INSERT INTO doc ({', '.join(_DOC_COLUMNS)}) "
            f"VALUES ({', '.join(':' + c for c in _DOC_COLUMNS)})",
            rows,
        )
        ids = {
            r["path"]: r["id"]
            for r in self.conn.execute(
                "SELECT id, path FROM doc WHERE visibility = ?", (PUBLIC,)
            )
        }
        self.conn.executemany(
            "INSERT INTO doc_fts (rowid, title, body) VALUES (?, ?, ?)",
            [
                (ids[row["path"]], title, body)
                for row, (title, body) in zip(rows, fts, strict=True)
            ],
        )

    def incremental(self, kb_root: Path, old_sha: str, new_sha: str) -> IndexStats:
        """只重解 diff 命中的文档；链接与服务边整体重算。

        一篇新文档可能让别处的断链变成通链，所以链接不能只算局部。
        全库 2000 余条链接，全量重算是毫秒级的事。

        全文索引与词频**只动变更的文档 / 目录**：分词先在事务外面做完，事务里按 doc id
        换掉这几篇的 ``doc_fts`` 行、重算它们所在目录的词频。以前是整库重新分词，而且占着
        写锁——上千篇的库改一篇也要十几秒，这期间别的请求一写库就报 database is locked。

        ``changed_markdown`` 直接从 git diff 拿路径，不经过 ``iter_markdown``——符号链接 /
        联接那道闸门在这条路径上不生效，必须单独核一次 ``resolved_rel``：磁盘上的真实
        落点跟 git 报的路径对不上（这个相对路径被符号链接或联接带到了库外或库内别处），
        一律当成删除处理，绝不读它。这也堵住了「上一次索引时它还是普通文件，这次提交
        把它换成了符号链接」这条缝——旧的索引行必须被清掉，不能留着假装没变
        。
        """
        root = Path(kb_root)
        if self.layout_changed(root):
            # 分区、文档类型、忽略哪些路径都可能变了，没变的文档也得重算
            return self.full_rebuild(root, commit_sha=new_sha)
        layout = layout_of(self.conn)
        changes = changed_markdown(root, old_sha, new_sha)
        times = _times_for(root)
        # 读盘、解析、分词都在事务外面做完。每项是（git 报的路径, doc 行, 全文索引行）；
        # 后两个是 None = 这个路径要从索引里拿掉。
        prepared: list[tuple[str, dict | None, tuple[str, str] | None]] = []
        for rel, status in changes:
            file = root / rel
            resolved = resolved_rel(root, rel)
            if status == "D" or resolved != rel or not file.exists() or layout.is_ignored(rel):
                prepared.append((rel, None, None))
                continue
            text, version = _read(file)
            row = parse_doc(rel, text, layout)
            row["content_sha"] = version
            row["visibility"] = PUBLIC
            row["commit_sha"] = new_sha
            _fill_times(row, root, times)
            prepared.append((rel, row, _fts_row(row)))
        synonyms = prepare_synonyms(self._lexicon_after(prepared))
        assets = [
            (f.relative_to(root).as_posix(), f.name, PUBLIC) for f in self.iter_assets(root, layout)
        ]

        update_cols = [c for c in _DOC_COLUMNS if c not in ("path", "visibility")]
        upsert = (
            f"INSERT INTO doc ({', '.join(_DOC_COLUMNS)}) "
            f"VALUES ({', '.join(':' + c for c in _DOC_COLUMNS)}) "
            f"ON CONFLICT(path, visibility) DO UPDATE SET "
            + ", ".join(f"{c} = excluded.{c}" for c in update_cols)
        )
        by_path = "SELECT id, dir FROM doc WHERE path = ? AND visibility = ?"
        # 词频要重算的目录：变更文档原来在的、现在在的都算
        touched_dirs: set[str] = set()
        with rebuild_transaction(self.conn):
            for rel, row, fts in prepared:
                before = self.conn.execute(by_path, (rel, PUBLIC)).fetchone()
                if before is not None:
                    touched_dirs.add(before["dir"])
                    self.conn.execute("DELETE FROM doc_fts WHERE rowid = ?", (before["id"],))
                if row is None or fts is None:
                    self.conn.execute(
                        "DELETE FROM doc WHERE path = ? AND visibility = ?", (rel, PUBLIC)
                    )
                    continue
                self.conn.execute(upsert, row)
                # upsert 不换 id：改的还是原来那一行，新增的拿到新 id
                after = self.conn.execute(by_path, (row["path"], PUBLIC)).fetchone()
                self.conn.execute(
                    "INSERT INTO doc_fts (rowid, title, body) VALUES (?, ?, ?)",
                    (after["id"], *fts),
                )
                touched_dirs.add(row["dir"])
            self._replace_assets(assets)
            n_docs = self.conn.execute(
                "SELECT count(*) FROM doc WHERE visibility = ?", (PUBLIC,)
            ).fetchone()[0]
            stats = self._post_passes(
                IndexStats(docs=n_docs), synonyms=synonyms, term_dirs=touched_dirs
            )
            self._stamp()
            set_meta(self.conn, "commit_sha", new_sha)
        return stats

    def _lexicon_after(
        self, prepared: list[tuple[str, dict | None, tuple[str, str] | None]]
    ) -> str | None:
        """增量这一轮落库之后，词表文档的正文（没有这篇就是 None）。**在事务外面调**。

        这一轮的变更里有它，就用变更后的正文（被删、被挪走是 None）；没有它，就是库里现在那份。
        """
        hit = False
        body: str | None = None
        for rel, row, _ in prepared:
            path = rel if row is None else row["path"]
            if path == SYNONYM_DOC_PATH:
                hit, body = True, (None if row is None else row["body"])
        if hit:
            return body
        found = self.conn.execute(
            "SELECT body FROM doc WHERE path = ? AND visibility = ?", (SYNONYM_DOC_PATH, PUBLIC)
        ).fetchone()
        return None if found is None else found["body"]
