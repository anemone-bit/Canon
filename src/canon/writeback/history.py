"""文档修改历史：只读 git，解析署名行，按读者的可见范围隐藏正文。

- 非 merge 提交：``git log --follow -- <现路径>``（跨改名；``--follow`` 本身不出 merge）；
- merge 提交：``git log --merges -- <这篇历来用过的全部路径>``，**不带** ``--follow``——默认的历史简化下，只有
  结果与每个父提交都不同的 merge 才出现，也就是「解决冲突时改过这篇」（「同步合并」）；
- 两份合起来按 ``git rev-list --topo-order`` 的先后排，新的在前；
- 署名行（``%(trailers:only,unfold)``）解析成渠道与人，人只给显示名（去掉 ``<邮箱>``）；没有署名行、或没有
  认得的 ``Change-Type`` → ``external``；
- **硬墙**：这次提交动到的全部路径里有读者看不见的目录 → ``body`` 为 None、``body_hidden`` 为 True（正文
  可能提到那些文件）；主题与署名行照给；
- 单篇 diff 只给这一个文件；它在那次提交里的旧路径在读者看不见的目录里时只按新路径出 diff（看起来像
  新增），一个都看不见就给空 diff。
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from canon.core.scopes import dir_for_path
from canon.identity.access import Viewer
from canon.indexing.gitsync import GitError, _git
from canon.query.docs import get_doc

CHANNELS = ("direct", "contribution", "proposal", "admin", "maintenance", "external", "merge")
_SIGNED = CHANNELS[:5]
_SHA = re.compile(r"[0-9a-f]{7,40}")
#: 一个提交一条记录：\x1e 开头、字段之间 \x1f、正文之后 \x1d，再往后是 --name-status 的行
_FORMAT = "--format=%x1e%H%x1f%P%x1f%aI%x1f%an%x1f%s%x1f%(trailers:only,unfold)%x1f%b%x1d"
_PEOPLE = (
    ("reported_by", "reported-by"),
    ("proposed_by", "proposed-by"),
    ("reviewed_by", "reviewed-by"),
    ("edited_by", "edited-by"),
)


@dataclass(slots=True)
class _Commit:
    sha: str
    parents: list[str]
    date: str
    author: str
    subject: str
    trailers: str
    body: str
    #: 这篇在这次提交里的路径（改名时旧、新两个）；merge 是它历来用过的全部路径，出 diff 时再筛
    paths: list[str] = field(default_factory=list)

    @property
    def merge(self) -> bool:
        return len(self.parents) > 1


def _run(root: Path, *args: str, stdin: str | None = None) -> str:
    # --literal-pathspecs：库里既有文档的名字可以含 [、*、?，当 pathspec 传会被
    # 当成通配符——--follow 跟错文件、--merges / rev-list 混进别的文件的提交、diff 带出别的文件的内容
    return _git(root, "--literal-pathspecs", "-c", "core.quotepath=false", *args, stdin=stdin)


def parse_trailer_block(text: str) -> dict[str, list[str]]:
    """``Key: value`` 每行一条 → {小写键: [值…]}；不像署名行的行跳过。"""
    out: dict[str, list[str]] = {}
    for line in (text or "").splitlines():
        key, sep, value = line.partition(":")
        key = key.strip()
        if sep and key and " " not in key:
            out.setdefault(key.lower(), []).append(value.strip())
    return out


def _first(trailers: dict[str, list[str]], key: str) -> str | None:
    values = trailers.get(key)
    return values[0] if values else None


def _display(value: str | None) -> str | None:
    """``李四 <lisi@canon.local>`` → ``李四``。"""
    if not value:
        return None
    return value.split("<", 1)[0].strip() or value.strip()


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value else None
    except ValueError:
        return None


def _strip_trailers(body: str, signed: bool) -> str:
    """正文去掉最后那段署名行（署名行另外解析给出）。"""
    text = (body or "").strip("\n")
    if signed:
        head, sep, _ = text.rpartition("\n\n")
        text = head if sep else ""
    return text.strip()


def _log(root: Path, *args: str) -> list[_Commit]:
    out: list[_Commit] = []
    for chunk in _run(root, "log", _FORMAT, "--name-status", *args).split("\x1e")[1:]:
        head, _, files = chunk.partition("\x1d")
        sha, parents, date, author, subject, trailers, body = head.split("\x1f", 6)
        paths = [p for line in files.splitlines() if "\t" in line for p in line.split("\t")[1:]]
        out.append(_Commit(sha, parents.split(), date, author, subject, trailers, body, paths))
    return out


def _present(root: Path, sha: str, paths: list[str]) -> list[str]:
    return _run(root, "ls-tree", "-r", "--name-only", sha, "--", *paths).splitlines()


def _commits(root: Path, path: str) -> list[_Commit]:
    follow = [c for c in _log(root, "--follow", "--", path) if not c.merge]
    known = sorted({path, *(p for c in follow for p in c.paths)})
    seen = {c.sha for c in follow}
    merges: list[_Commit] = []
    for c in _log(root, "--merges", "--", *known):
        if c.sha not in seen:
            c.paths = known
            merges.append(c)
            seen.add(c.sha)
    order = {
        sha: i
        for i, sha in enumerate(_run(root, "rev-list", "--topo-order", "--full-history", "HEAD", "--", *known).split())
    }
    return sorted(follow + merges, key=lambda c: order.get(c.sha, len(order)))


def _files_of(root: Path, commits: list[_Commit]) -> dict[str, list[str]]:
    """每次提交动到的全部路径（merge 按带进主线的那些算）。

    一次问完：起一次 git 就要几十毫秒，逐个提交问的话，改过几百次的文档要等半分钟。
    """
    # 提交后面跟着父提交 = 只跟那一个比；改名算一删一增，新旧两个路径都在
    asked = "".join(f"{c.sha} {c.parents[0]}\n" if c.merge else f"{c.sha}\n" for c in commits)
    raw = _run(root, "diff-tree", "--stdin", "-r", "--root", "--no-renames", "--name-status", "-z", stdin=asked)
    out: dict[str, list[str]] = {c.sha: [] for c in commits}
    paths: list[str] = []
    tokens = iter(raw.split("\0"))
    for token in tokens:
        if len(token) == 1:  # 状态字母，下一个是路径；不是状态的就是提交号
            paths.append(next(tokens))
        elif token:
            paths = out[token]
    return out


def _entry(c: _Commit, files: list[str], viewer: Viewer) -> dict[str, Any]:
    t = parse_trailer_block(c.trailers)
    kind = (_first(t, "change-type") or "").lower()
    hidden = any(not viewer.can_see_dir(dir_for_path(p)) for p in files)
    return {
        "sha": c.sha,
        "date": c.date,
        "subject": c.subject,
        "channel": "merge" if c.merge else (kind if kind in _SIGNED else "external"),
        "author": c.author,
        **{name: _display(_first(t, key)) for name, key in _PEOPLE},
        "agent": _first(t, "agent"),
        "contribution": _int(_first(t, "contribution")),
        "proposal": _int(_first(t, "proposal")),
        "draft_edited": (_first(t, "draft-edited") or "").lower() == "true",
        "body": None if hidden else _strip_trailers(c.body, bool(t)),
        "body_hidden": hidden,
    }


def doc_history(conn: sqlite3.Connection, settings: Any, viewer: Viewer, basename: str) -> dict[str, Any] | None:
    """一篇文档的修改历史（新的在前）。看不见回 None。"""
    doc = get_doc(conn, viewer=viewer, basename=basename)
    if doc is None:
        return None
    root = Path(settings.kb_root)
    try:
        commits = _commits(root, doc.path)
        files = _files_of(root, commits)
    except GitError:
        commits, files = [], {}  # 知识库不是 git 仓库（本机只读副本之类）：没有历史可讲
    return {
        "basename": doc.basename,
        "path": doc.path,
        "commits": [_entry(c, files[c.sha], viewer) for c in commits],
    }


def doc_commit_diff(
    conn: sqlite3.Connection, settings: Any, viewer: Viewer, basename: str, sha: str
) -> dict[str, Any] | None:
    """这篇在某次提交里的 diff，只给这一个文件。看不见、或那次提交不在这篇的历史里回 None。"""
    doc = get_doc(conn, viewer=viewer, basename=basename)
    if doc is None or not _SHA.fullmatch(sha or ""):
        return None
    root = Path(settings.kb_root)
    try:
        hit = next((c for c in _commits(root, doc.path) if c.sha.startswith(sha)), None)
        if hit is None:
            return None
        paths = _present(root, hit.sha, hit.paths) if hit.merge else hit.paths
        visible = [p for p in paths if viewer.can_see_dir(dir_for_path(p))]
        if not visible:
            diff = ""
        elif hit.merge:
            diff = _run(root, "diff-tree", "-p", "--no-commit-id", hit.parents[0], hit.sha, "--", *visible)
        else:
            diff = _run(root, "diff-tree", "-p", "-M", "--no-commit-id", "--root", hit.sha, "--", *visible)
    except GitError:
        return None
    return {"basename": doc.basename, "sha": hit.sha, "path": visible[-1] if visible else doc.path, "diff": diff}
