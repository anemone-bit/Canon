"""遍历知识库、解析文档、写入索引库。

目录怎么分区、哪些路径不算知识库，看库根的 ``canon.toml``（``core/layout.py``）；没有这个文件时
任意目录结构都照样索引。写进去的每一行 ``visibility`` 都是 ``'public'``。
"""

from __future__ import annotations

import datetime
import io
import json
import sqlite3
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from canon.core.audit import now_iso
from canon.core.db import META_INDEX_REV, META_SKIPPED, META_UNREAD, get_meta, rebuild_transaction, set_meta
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
from canon.indexing.passes import count_terms, extract_links, store_links, store_terms
from canon.indexing.storable import storable, whole_text
from canon.parse.frontmatter import evidence_category, iso_date, parse_frontmatter, scalar
from canon.parse.links import assign_basenames
from canon.parse.markdown_scan import extract_title
from canon.parse.structure import rebuild_structure
from canon.parse.synonyms import SYNONYM_DOC_PATH, prepare_synonyms, store_synonyms
from canon.parse.tags import rebuild_tags
from canon.parse.tokenizer import TOKENIZER_REV, tokenize
from canon.query.services import rebuild_services

#: 索引按哪一版规则建的。没变的文档沿用上一轮的结果，所以规则变了要整库重算一遍（``is_current`` 说不是，
#: 启动时就重建）：分词改了动 ``TOKENIZER_REV``，标题、链接、代码块这些解析规则改了把前面的数加一
INDEX_REV = f"1.{TOKENIZER_REV}"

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


_UPSERT = (
    f"INSERT INTO doc ({', '.join(_DOC_COLUMNS)}) VALUES ({', '.join(':' + c for c in _DOC_COLUMNS)}) "
    "ON CONFLICT(path, visibility) DO UPDATE SET "
    + ", ".join(f"{c} = excluded.{c}" for c in _DOC_COLUMNS if c not in ("path", "visibility"))
)

#: 判断一篇变没变要比的列。正文由 ``content_sha`` 代表；``basename`` 重名时会被 ``assign_basenames`` 改写，每轮都重算
_COMPARED = tuple(c for c in _DOC_COLUMNS if c not in ("body", "basename"))

_NOT_UTF8 = "名字不是 UTF-8 编码，收不进来；改个名字就好"


@dataclass(frozen=True, slots=True)
class IndexStats:
    docs: int = 0
    links: int = 0
    broken_links: int = 0
    services: int = 0
    service_edges: int = 0
    errors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Doc:
    """一篇要写进库的文档。``fts`` 是 None：库里那行全文索引就是对的，不用动。"""

    row: dict
    fts: tuple[str, str] | None


class Files(NamedTuple):
    """库里的文件，路径都从库根算起。"""

    markdown: list[str]
    #: 附件：路径 → 文件名
    assets: dict[str, str]
    #: 名字存不下的文件（文档、附件都算）与原因
    misnamed: list[tuple[str, str]]


class _Skip(Exception):
    """这一篇收不进来，消息是给人看的原因。"""


class _Unreadable(_Skip):
    """文件暂时读不了，内容未必有毛病。"""


def is_current(conn: sqlite3.Connection) -> bool:
    """索引是不是按现在这版规则建的。"""
    return get_meta(conn, META_INDEX_REV) == INDEX_REV


def parse_doc(rel_path: str, text: str, layout: Layout = FREE) -> dict:
    """把一篇 md 的原文变成 doc 表的一行（纯函数，不碰 IO）。"""
    path = normalize_rel_path(rel_path)
    basename = path.rsplit("/", 1)[-1]
    if basename.endswith(".md"):
        basename = basename[:-3]
    fm, body = parse_frontmatter(text)
    data, unstorable = storable(fm.data)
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
        "fm_error": fm.error or unstorable,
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


def _fts_key(row) -> tuple:
    """分词结果由什么决定：内容、标题（没写标题的用文件名），以及是不是词表文档。"""
    return row["content_sha"], row["title"], row["path"] == SYNONYM_DOC_PATH


def _read(file: Path) -> tuple[str, str]:
    """读一篇：返回（正文文本，版本号），只读一次盘。

    文本与 ``Path.read_text(encoding="utf-8", errors="replace")`` 逐字相同（通用换行：
    CRLF / CR 都成 LF）；版本号按原始字节算。
    """
    raw = file.read_bytes()
    text = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", errors="replace").read()
    return text, content_version(raw)


def _unread(conn: sqlite3.Connection) -> list[str]:
    return json.loads(get_meta(conn, META_UNREAD) or "[]")


def unread_is_back(conn: sqlite3.Connection, root: Path) -> bool:
    """上次没读出来的文档里，有没有现在读得了、或者已经不在了的：有就该再来一轮。

    和建索引用同一个 ``_read`` 真读一遍：只看打不打得开，会遇上打得开却读不出的，一轮轮白建。
    """
    for rel in _unread(conn):
        try:
            _read(root / rel)
        except FileNotFoundError:
            return True
        except OSError:
            continue
        return True
    return False


class Indexer:
    """索引编排者：唯一同时碰文件系统与数据库的类。"""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    @staticmethod
    def scan(root: Path, layout: Layout = FREE) -> Files:
        """库里有哪些文件。只走一趟：几千个文件逐个核对符号链接，在 Windows 上要好几百毫秒。"""
        top = Path(root)
        found = Files([], {}, [])
        for file in Indexer._walk(top, layout, top):
            rel = file.relative_to(top).as_posix()
            if whole_text(rel) != rel:
                found.misnamed.append((whole_text(rel), _NOT_UTF8))
            elif file.suffix.lower() == ".md":
                found.markdown.append(rel)
            elif not file.name.startswith(".") and rel != CONFIG_NAME:
                found.assets[rel] = file.name
        return found

    @staticmethod
    def _walk(root: Path, layout: Layout, top: Path) -> Iterator[Path]:
        """深度优先遍历库内的文件，跳过 .git 等目录、规范里 ``ignore`` 的路径与符号链接 / 联接；顺序稳定，
        便于复现。

        符号链接与"解出来的落点跟字面路径对不上"的目录联接一律跳过（见
        ``_escapes_via_symlink``）——文件不收，目录不下钻（哪怕就在顶层），不看它
        指向库内还是库外：指向库外的会把服务器上任意
        文件读进索引当成知识库内容；指向库内别处的则是一个不受权限模型约束的"别名"，
        能让某个角色借着自己可见目录下的这一条别名，读到本来按 zone/dir 规则看不见的
        那篇原文——两种都不是知识库应有的内容。``_raw_doc`` 与 ``/asset/{key}`` 那两层的
        ``resolved_rel`` 检查是第二道防线（防索引落后于磁盘变化），这里才是第一道。
        """
        for entry in sorted(root.iterdir(), key=lambda p: p.name):
            if layout.is_ignored(entry.relative_to(top).as_posix()):
                continue
            if _escapes_via_symlink(entry, top):
                continue
            if entry.is_dir():
                if entry.name in SKIP_DIRS or entry.name.startswith("."):
                    continue
                yield from Indexer._walk(entry, layout, top)
            else:
                yield entry

    def full_rebuild(
        self, kb_root: Path, *, commit_sha: str | None = None, fresh: bool = False
    ) -> IndexStats:
        """把索引对齐到目录现在的样子；失败整体回滚，旧索引照常用。

        每篇都重新读、重新解析，但只为变了的付钱：内容没变的沿用库里分好的词，链接、词频只算受影响的，
        和库里一样的不写。监听一个普通目录时改一个字就走到这里，以前每次都把全库重新分一遍词。

        ``fresh`` 什么都不沿用，全部重算：手动 ``canon index``（换了分词词典之后要这样），
        以及索引是按旧规则建的（``is_current``）。
        """
        root = Path(kb_root)
        fresh = fresh or not is_current(self.conn)
        config, layout, layout_error = self._read_layout(root)
        files = self.scan(root, layout)
        times = _times_for(root)
        old = self._stored()
        # 库里现成的分词结果：按路径（这篇的索引行现在是什么），按内容（挪了位置的也认得出来）
        by_path: dict[str, tuple[str, str]] = {}
        by_content: dict[tuple, tuple[str, str]] = {}
        for path, title, body in self.conn.execute(
            "SELECT d.path, f.title, f.body FROM doc d JOIN doc_fts f ON f.rowid = d.id WHERE d.visibility = ?",
            (PUBLIC,),
        ):
            by_path[path] = by_content[_fts_key(old[path])] = (title, body)
        docs: list[_Doc] = []
        present: set[str] = set()
        skipped: list[tuple[str, str]] = []
        unread: list[str] = []
        for rel in files.markdown:
            try:
                row = self._load(root, rel, layout, times, commit_sha)
            except _Skip as exc:
                skipped.append((rel, str(exc)))
                if isinstance(exc, _Unreadable):
                    unread.append(rel)
                if rel in old:  # 索引里有上一版就留着
                    present.add(rel)
                    if fresh:
                        docs.append(self._recut(old[rel]["id"]))
                continue
            except FileNotFoundError:
                continue  # 刚被删掉
            present.add(rel)
            was = old.get(rel)
            fts = (None if fresh else by_content.get(_fts_key(row))) or _fts_row(row)
            if was is not None and _fts_key(was) == _fts_key(row) and fts == by_path.get(rel):
                fts = None
                if not fresh and all(was[c] == row[c] for c in _COMPARED):
                    continue  # 整篇没变
            docs.append(_Doc(row, fts))
        return self._land(
            files,
            old,
            docs,
            [path for path in old if path not in present],
            skipped=skipped,
            unread=unread,
            fresh=fresh,
            commit_sha=commit_sha,
            config=(config, layout_error),
        )

    def _load(
        self, root: Path, rel: str, layout: Layout, times: dict[str, tuple[str, str]], commit_sha: str | None
    ) -> dict:
        """读一篇、解析成 doc 表的一行。这一篇读不了、解析不了抛 ``_Skip``：只影响它自己，不停下整轮。"""
        try:
            text, version = _read(root / rel)
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise _Unreadable(f"文件读不了（{type(exc).__name__}），这次没有更新进索引") from exc
        try:
            row = parse_doc(rel, text, layout)
        except Exception as exc:  # noqa: BLE001 —— 想不到的写法也只能影响这一篇
            raise _Skip(f"解析不了（{type(exc).__name__}: {exc}），这次没有更新进索引") from exc
        row["content_sha"] = version
        row["visibility"] = PUBLIC
        row["commit_sha"] = commit_sha
        _fill_times(row, root, times)
        return row

    def _recut(self, doc_id: int) -> _Doc:
        """库里这一篇原样留着，只重新分词。"""
        found = self.conn.execute(f"SELECT {', '.join(_DOC_COLUMNS)} FROM doc WHERE id = ?", (doc_id,)).fetchone()
        row = dict(found)
        return _Doc(row, _fts_row(row))

    def _stored(self) -> dict[str, sqlite3.Row]:
        """库里现有的文档：路径 → 除正文以外的各列。"""
        rows = self.conn.execute(
            f"SELECT id, {', '.join(_COMPARED)} FROM doc WHERE visibility = ?", (PUBLIC,)
        )
        return {r["path"]: r for r in rows}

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

    def _land(
        self,
        files: Files,
        old: dict[str, sqlite3.Row],
        docs: list[_Doc],
        gone: list[str],
        *,
        skipped: list[tuple[str, str]],
        unread: list[str],
        fresh: bool = False,
        commit_sha: str | None = None,
        config: tuple[str, str] | None = None,
    ) -> IndexStats:
        """全量与增量共用的后半段：``docs`` 写进去，``gone`` 拿掉，其余文档原样不动。

        占着写锁的时候别的连接一写库就要等，等满 5 秒就是 ``database is locked``（登录、MCP 调用都会失败），
        所以纯 CPU 的活——切词、提链接、数词频——都在事务外面做完，事务里只剩落库。
        """
        conn = self.conn
        stored_assets = {r["path"] for r in conn.execute("SELECT path FROM asset WHERE visibility = ?", (PUBLIC,))}

        # 链接：文档、附件有增减，别处的断链可能变通、通链可能变断，要全部重算；只是改了正文就只看这几篇
        bodies = {d.row["path"]: d.row["body"] for d in docs if fresh or d.fts is not None}
        if gone or any(d.row["path"] not in old for d in docs) or files.assets.keys() != stored_assets:
            rest = conn.execute("SELECT path, body FROM doc WHERE visibility = ?", (PUBLIC,))
            left = {r["path"]: r["body"] for r in rest}
            for path in gone:
                del left[path]
            bodies = left | {d.row["path"]: d.row["body"] for d in docs}
        links = {path: extract_links(path, body) for path, body in bodies.items()}

        # 词频：一个目录的词频只取决于它自己的文档，只算有变动的目录
        dirs = None if fresh else {
            *(old[path]["dir"] for path in gone),
            *(
                d.row["dir"]
                for d in docs
                if d.fts is not None or old[d.row["path"]]["zone"] != d.row["zone"]
            ),
        }
        terms = count_terms(self._tokens_after(dirs, docs, gone))
        synonyms = prepare_synonyms(self._lexicon_after(docs, gone))

        with rebuild_transaction(conn):
            if config is not None:
                # 规范要先落：后面服务归属按它算
                set_meta(conn, META_LAYOUT, config[0])
                set_meta(conn, META_LAYOUT_ERROR, config[1])
            for path in gone:
                conn.execute("DELETE FROM doc_fts WHERE rowid = ?", (old[path]["id"],))
                conn.execute("DELETE FROM doc WHERE id = ?", (old[path]["id"],))
            for doc in docs:
                self._store_doc(doc)
            # 平时一行也没有；库被别的版本动过、留下没主的行时，在这里清掉
            conn.execute("DELETE FROM doc_fts WHERE rowid NOT IN (SELECT id FROM doc)")
            conn.executemany(
                "DELETE FROM asset WHERE path = ? AND visibility = ?",
                [(path, PUBLIC) for path in stored_assets - files.assets.keys()],
            )
            conn.executemany(
                "INSERT INTO asset (path, basename, visibility) VALUES (?,?,?)",
                [(path, name, PUBLIC) for path, name in files.assets.items() if path not in stored_assets],
            )
            assign_basenames(conn, PUBLIC)
            n_links, n_broken = store_links(conn, PUBLIC, links)
            rebuild_tags(conn, PUBLIC)
            store_terms(conn, PUBLIC, terms, dirs=dirs)
            rebuild_structure(conn, PUBLIC)
            store_synonyms(conn, synonyms)
            self._blank_lexicon_body()
            n_services, n_edges = rebuild_services(conn)
            skipped = [*files.misnamed, *skipped]
            set_meta(conn, META_SKIPPED, json.dumps(skipped, ensure_ascii=False))
            set_meta(conn, META_UNREAD, json.dumps(unread, ensure_ascii=False))
            set_meta(conn, META_INDEX_REV, INDEX_REV)
            self._stamp()
            if commit_sha is not None:
                set_meta(conn, "commit_sha", commit_sha)
            else:  # 普通目录没有 commit。留着上一个知识库的，换回去时会以为索引已经是最新的
                conn.execute("DELETE FROM meta WHERE key = 'commit_sha'")
            n_docs = conn.execute("SELECT count(*) FROM doc WHERE visibility = ?", (PUBLIC,)).fetchone()[0]
        errors = [f"{CONFIG_NAME}：{config[1]}"] if config is not None and config[1] else []
        return IndexStats(
            docs=n_docs,
            links=n_links,
            broken_links=n_broken,
            services=n_services,
            service_edges=n_edges,
            errors=(*errors, *(f"{path}：{reason}" for path, reason in skipped)),
        )

    def _store_doc(self, doc: _Doc) -> None:
        self.conn.execute(_UPSERT, doc.row)
        if doc.fts is None:
            return
        # upsert 不换 id：改的还是原来那一行，新增的拿到新 id
        doc_id = self.conn.execute(
            "SELECT id FROM doc WHERE path = ? AND visibility = ?", (doc.row["path"], PUBLIC)
        ).fetchone()["id"]
        self.conn.execute("DELETE FROM doc_fts WHERE rowid = ?", (doc_id,))
        self.conn.execute("INSERT INTO doc_fts (rowid, title, body) VALUES (?, ?, ?)", (doc_id, *doc.fts))

    def _tokens_after(
        self, dirs: Collection[str] | None, docs: list[_Doc], gone: list[str]
    ) -> list[tuple[str, str, str]]:
        """这一轮落库之后，``dirs`` 里（None = 全库）每篇的（目录, 分区, 分好词的正文），按路径排好。"""
        found = {
            r["path"]: (r["dir"], r["zone"], r["body"])
            for r in self.conn.execute(
                "SELECT d.path, d.dir, d.zone, f.body FROM doc d JOIN doc_fts f ON f.rowid = d.id "
                "WHERE d.visibility = ?1 AND (?2 IS NULL OR d.dir IN (SELECT value FROM json_each(?2)))",
                (PUBLIC, None if dirs is None else json.dumps(sorted(dirs))),
            )
        }
        for path in gone:
            found.pop(path, None)
        for doc in docs:
            path, directory = doc.row["path"], doc.row["dir"]
            if dirs is None or directory in dirs:
                body = found[path][2] if doc.fts is None else doc.fts[1]
                found[path] = (directory, doc.row["zone"], body)
        return [found[path] for path in sorted(found)]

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

    def incremental(self, kb_root: Path, old_sha: str, new_sha: str) -> IndexStats:
        """只重解 git diff 命中的、加上之前没读出来的文档，其余的一个字都不读。

        ``changed_markdown`` 直接从 git diff 拿路径，不经过 ``scan``——符号链接 /
        联接那道闸门在这条路径上不生效，必须单独核一次 ``resolved_rel``：磁盘上的真实
        落点跟 git 报的路径对不上（这个相对路径被符号链接或联接带到了库外或库内别处），
        一律当成删除处理，绝不读它。这也堵住了「上一次索引时它还是普通文件，这次提交
        把它换成了符号链接」这条缝——旧的索引行必须被清掉，不能留着假装没变
        。
        """
        root = Path(kb_root)
        if self.layout_changed(root) or not is_current(self.conn):
            # 分区、文档类型、忽略哪些路径，或者解析与分词的规则变了：没变的文档也得重算
            return self.full_rebuild(root, commit_sha=new_sha)
        layout = layout_of(self.conn)
        changes = dict.fromkeys(_unread(self.conn), "M") | dict(changed_markdown(root, old_sha, new_sha))
        times = _times_for(root)
        old = self._stored()
        docs: list[_Doc] = []
        gone: list[str] = []
        unread: list[str] = []
        skipped = [
            (path, reason)
            for path, reason in json.loads(get_meta(self.conn, META_SKIPPED) or "[]")
            if reason != _NOT_UTF8 and path not in changes
        ]
        for rel, status in changes.items():
            try:
                if status == "D" or resolved_rel(root, rel) != rel or layout.is_ignored(rel):
                    raise FileNotFoundError(rel)
                row = self._load(root, rel, layout, times, new_sha)
            except FileNotFoundError:
                if rel in old:
                    gone.append(rel)
            except _Skip as exc:
                skipped.append((rel, str(exc)))
                if isinstance(exc, _Unreadable):
                    unread.append(rel)
            else:
                docs.append(_Doc(row, _fts_row(row)))
        return self._land(
            self.scan(root, layout), old, docs, gone, skipped=skipped, unread=unread, commit_sha=new_sha
        )

    def _lexicon_after(self, docs: list[_Doc], gone: list[str]) -> str | None:
        """这一轮落库之后，词表文档的正文（没有这篇就是 None）。**在事务外面调**。"""
        for doc in docs:
            if doc.row["path"] == SYNONYM_DOC_PATH:
                return doc.row["body"]
        if SYNONYM_DOC_PATH in gone:
            return None
        found = self.conn.execute(
            "SELECT body FROM doc WHERE path = ? AND visibility = ?", (SYNONYM_DOC_PATH, PUBLIC)
        ).fetchone()
        return None if found is None else found["body"]
