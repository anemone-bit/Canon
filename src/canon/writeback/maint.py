"""服务器上的维护：维护者用单独的一份工作副本，一整轮改完在服务器上发布。

布局：``settings.maint_dir``（默认 ``<KB_ROOT>-edit``，线上是 ``/srv/canon-edit``），从线上副本的 origin（同机
bare 仓库 ``/srv/canon.git``）克隆。这份副本**不进索引**：线上副本与站点在整个过程中只看得到已经发布的东西。

四个子命令：``begin``（克隆或快进、写维护者身份）、``status``、``check``（只报告）、``publish``（闸门 → 一个
commit → 合并这期间进来的提交 → 推送）。退出码：0 成功、1 拒绝或出错、3 合并冲突停在 merge 中间。
**从不 rebase、从不强推**（与 ``deploy.sh kb`` 同一条纪律）。
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from canon.core import audit
from canon.core.layout import Layout, layout_of
from canon.identity.access import viewer_for
from canon.identity.users import get_user
from canon.indexing.gitsync import GitError, first_line
from canon.writeback import readiness
from canon.writeback.attribution import Attribution, commit_message, identity
from canon.writeback.direct import doc_url
from canon.writeback.gates import (
    NOT_OVERRIDABLE,
    FileReport,
    GateContext,
    GateItem,
    GateResult,
    gate_frontmatter_fields,
    gate_links_resolve,
    gate_no_sensitive,
    path_problem,
    run_gate,
    run_item,
)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CONFLICT = 3
#: 维护者的站内用户名记在维护副本的 git 配置里（begin --as 写，publish 署名用）
MAINTAINER_KEY = "canon.maintainer"
SHOW_COMMITS = 20


@dataclass
class MaintResult:
    code: int
    lines: list[str] = field(default_factory=list)


def _fail(*lines: str, code: int = EXIT_ERROR) -> MaintResult:
    return MaintResult(code, list(lines))


def _proc(root: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, **env} if env else None,
    )


def _git(root: Path, *args: str, env: dict[str, str] | None = None) -> str:
    proc = _proc(root, *args, env=env)
    if proc.returncode != 0:
        why = first_line(proc.stderr) or first_line(proc.stdout)
        raise GitError(f"git {' '.join(args)} 失败（{proc.returncode}）：{why}")
    return proc.stdout


def _is_repo(root: Path) -> bool:
    return (Path(root) / ".git").exists()


def _in_merge(root: Path) -> bool:
    return any((Path(root) / ".git" / name).exists() for name in readiness.IN_PROGRESS)


def _count(root: Path, spec: str) -> int:
    return int(_git(root, "rev-list", "--count", spec).strip() or 0)


def _dirty(root: Path) -> list[str]:
    return [line for line in _git(root, "status", "--porcelain", "-uall").splitlines() if line.strip()]


def _maintainer(root: Path) -> str | None:
    proc = _proc(root, "config", "--get", MAINTAINER_KEY)
    return (proc.stdout.strip() or None) if proc.returncode == 0 else None


def _conflict_help(root: Path) -> list[str]:
    files = [p for p in _git(root, "diff", "--name-only", "--diff-filter=U").splitlines() if p]
    return [
        *(f"  冲突：{p}" for p in files),
        "解决：改掉冲突标记（<<<<<<< / ======= / >>>>>>>）",
        f"  → git -C {root} add <文件>",
        f"  → git -C {root} commit --no-edit",
        "  → 再跑一次 canon maint publish（不用 -m）",
    ]


def _unfinished(root: Path) -> list[str] | None:
    """上一轮没收尾：停在 merge 中间 / 工作区有改动 / 已提交没推上去。"""
    if _in_merge(root):
        return [f"{root} 还停在 merge 中间（上一轮 publish 合并出了冲突）。", *_conflict_help(root)]
    dirty = _dirty(root)
    if dirty:
        return [
            f"{root} 里有 {len(dirty)} 处没发布的改动（上一轮没发布完）：",
            *(f"  {line}" for line in dirty[:20]),
            '收尾：canon maint publish -m "说明" 发布；整轮不要了就 '
            f"git -C {root} checkout -- . && git -C {root} clean -fd",
        ]
    ahead = _count(root, "@{u}..HEAD")
    if ahead:
        return [
            f"{root} 有 {ahead} 个已提交、还没推上去的提交（上一轮 publish 没走完）。",
            "收尾：再跑一次 canon maint publish（不用 -m），它会合并、复查闸门、推送。",
        ]
    return None


def begin(conn: sqlite3.Connection, settings: Any, *, as_user: str) -> MaintResult:
    """开始一轮维护：克隆或快进维护副本，把维护者的显示名与邮箱写进副本的 git 配置。"""
    user = get_user(conn, (as_user or "").strip())
    if user is None or user.status != "active":
        return _fail(f"账号 {as_user} 不存在或已停用：--as 要给一个在用的站内账号（署名用）")
    root = Path(settings.maint_dir)
    kb_root = Path(settings.kb_root)
    lines: list[str] = []
    try:
        if not _is_repo(root):
            if root.exists() and any(root.iterdir()):
                return _fail(f"{root} 已存在但不是 git 仓库：挪开它，或用 CANON_MAINT_ROOT 换个位置")
            origin = _git(kb_root, "remote", "get-url", "origin").strip()
            root.parent.mkdir(parents=True, exist_ok=True)
            # 空目录（server.sh 预先建好的）git clone 照样能克隆进去
            _git(root.parent, "clone", "-q", "-c", "core.autocrlf=false", origin, str(root))
            before = None
            lines.append(f"已克隆维护副本：{root}（来自 {origin}）")
        else:
            problem = _unfinished(root)
            if problem:
                return _fail(*problem)
            _git(root, "fetch", "-q", "origin")
            before = _git(root, "rev-parse", "HEAD").strip()
            _git(root, "merge", "-q", "--ff-only", "@{u}")
        who = identity(conn, user.username, settings.git_email_domain)
        name, _, email = who.rpartition(" <")
        _git(root, "config", "user.name", name)
        _git(root, "config", "user.email", email.rstrip(">"))
        _git(root, "config", MAINTAINER_KEY, user.username)
        head = _git(root, "rev-parse", "HEAD").strip()
        if before and before != head:
            log = _git(root, "log", f"--max-count={SHOW_COMMITS}", "--format=  %h %an %s", f"{before}..{head}")
            lines += [f"快进了 {_count(root, f'{before}..{head}')} 个提交：", *log.splitlines()]
        elif before:
            lines.append(f"已是最新：{head[:12]}")
        unpushed = readiness.unpushed_count(kb_root)
        if unpushed:
            lines.append(
                f"注意：线上副本有 {unpushed} 个未推送的提交（站内落库推送失败留下的，worker 每分钟重试）。"
                "它们这次拉不到；发布时若动到同一批文件，合并会出冲突。"
            )
        lines.append(f'维护者：{who}。改完跑 canon maint check 自检，canon maint publish -m "说明" 发布。')
    except GitError as exc:
        return _fail(f"git 出错：{exc}")
    return MaintResult(EXIT_OK, lines)


def status(settings: Any) -> MaintResult:
    """改了哪些文件、落后 bare 仓库几个提交、有没有停在 merge 中间。"""
    root = Path(settings.maint_dir)
    if not _is_repo(root):
        return _fail(f"还没有维护副本（{root}）：先 canon maint begin --as <你的站内用户名>")
    try:
        fetched = _proc(root, "fetch", "-q", "origin")
        lines = [f"维护副本：{root}", f"维护者：{_maintainer(root) or '未设置（先 maint begin --as …）'}"]
        changed = _dirty(root)
        lines.append(f"改动：{len(changed)} 处" if changed else "改动：无")
        lines += [f"  {line}" for line in changed[:50]]
        lines.append(f"落后 bare 仓库 {_count(root, 'HEAD..@{u}')} 个提交，已提交未推送 {_count(root, '@{u}..HEAD')} 个")
        if fetched.returncode != 0:
            lines.append(f"（fetch 失败，落后数可能不准：{first_line(fetched.stderr)}）")
        if _in_merge(root):
            lines += ["停在 merge 中间（上一轮 publish 合并出了冲突）：", *_conflict_help(root)]
    except GitError as exc:
        return _fail(f"git 出错：{exc}")
    return MaintResult(EXIT_OK, lines)


# ── 维护语境的闸门 ────────────────────────────────
#: 改名又改了内容的那篇，内容闸门按新位置、新内容再判这几道
_CONTENT_GATES = (gate_frontmatter_fields, gate_links_resolve, gate_no_sensitive)
MERGE_MESSAGE = "kb: 合并维护期间进来的提交"
#: 非快进被拒的几种说法（推送被抢先）
_REJECTED = ("[rejected]", "non-fast-forward", "fetch first")


def _parse_name_status(raw: str) -> list[tuple[str, str, str | None]]:
    """``--name-status -z`` → [(状态字母, 路径, 改名后的路径或 None)]。"""
    parts = raw.split("\0")
    out: list[tuple[str, str, str | None]] = []
    i = 0
    while i < len(parts) and parts[i]:
        status = parts[i][0]
        if status in "RC":
            out.append((status, parts[i + 1], parts[i + 2]))
            i += 3
        else:
            out.append((status, parts[i + 1], None))
            i += 2
    return out


def _as_text(raw: bytes | None) -> str | None:
    if raw is None:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    text = text.replace("\r\n", "\n")
    return text[1:] if text.startswith("﻿") else text


def _blob(root: Path, rev: str, path: str) -> bytes | None:
    proc = subprocess.run(["git", "show", f"{rev}:{path}"], cwd=root, capture_output=True)
    return proc.stdout if proc.returncode == 0 else None


def _read(root: Path, path: str) -> bytes | None:
    try:
        return (Path(root) / path).read_bytes()
    except OSError:
        return None


def _stem(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    return name[:-3] if name.lower().endswith(".md") else name


def _is_md(path: str | None) -> bool:
    return bool(path) and path.lower().endswith(".md")


#: 知识库仓库自己的 git 元文件，只认顶层这一个：它正是挡工具目录、敏感区进版本控制的那道防线。
#: 首推整棵树过路径闸门、以后改它，都得让它过；别处以 . 开头的路径照拒。
_REPO_META = frozenset({".gitignore"})


def _path_only(path: str, layout: Layout, why: str | None = None) -> FileReport:
    """非 .md 文件只查路径：受保护目录 / 忽略路径 / 以 . 开头的段（借 .md 的探针过 path_problem，跳过「只收 .md」那条）。"""
    if why is None and path in _REPO_META:
        return FileReport(path, (GateResult("path_allowed", True, "error", "知识库仓库自己的 git 元文件"),))
    problem = why or path_problem(path if _is_md(path) else f"{path}.md", layout)
    return FileReport(path, (GateResult("path_allowed", problem is None, "error", problem or "路径合规"),))


def _review(
    conn: sqlite3.Connection,
    root: Path,
    changes: list[tuple[str, str, str | None]],
    *,
    old_rev: str,
    new_bytes: Callable[[str], bytes | None],
    maintainer: str | None = None,
    layout: Layout | None = None,
) -> list[FileReport]:
    """一轮改动 → 按文件分组的闸门报告。全库视角（维护者有服务器权限，本来就看得见全部）、不查写权限。

    ``maintainer`` 给了就用它当闸门的 viewer（pre-receive 用推送人；bare 仓库里没有 canon.maintainer 配置）。
    """
    viewer = viewer_for(maintainer or _maintainer(root) or "maintenance", ["admin"])
    layout = layout if layout is not None else layout_of(conn)
    items: list[GateItem] = []
    shadows: list[GateItem] = []
    views: dict[str, tuple[GateItem, GateItem]] = {}
    plain: list[FileReport] = []
    for status, path, new_path in changes:
        landing = new_path or path
        if status == "D":
            if _is_md(path):
                items.append(GateItem("delete", _stem(path), path))
            continue
        if status == "R" and _is_md(path) and not _is_md(new_path):
            items.append(GateItem("delete", _stem(path), path))  # 改了扩展名：这篇 .md 没了
        if not _is_md(landing):
            plain.append(_path_only(landing, layout))
            continue
        new_text = _as_text(new_bytes(landing))
        if new_text is None:
            plain.append(_path_only(landing, layout, "不是合法的 UTF-8 文本"))
            continue
        old_text = _as_text(_blob(root, old_rev, path)) if status in ("M", "T", "R") else None
        if status == "R" and _is_md(path):
            items.append(GateItem("move", _stem(path), path, new_path=new_path))
            if old_text != new_text:
                # 闸门 7 按新内容数这篇发出的链接（旧路径那行索引已经过时）；内容闸门按新位置判
                shadows.append(GateItem("edit", _stem(path), path, content=new_text, old_text=old_text))
                views[landing] = (
                    # frontmatter 按新位置的必填字段、当新建判：旧位置没要求过的字段不算「既有欠账」
                    GateItem("create", _stem(landing), landing, content=new_text),
                    # 新增链接、sensitive 只看这次相对原文加了什么
                    GateItem("edit", _stem(landing), landing, content=new_text, old_text=old_text),
                )
        elif status in ("A", "C", "R"):
            items.append(GateItem("create", _stem(landing), landing, content=new_text))
        else:
            items.append(GateItem("edit", _stem(path), path, content=new_text, old_text=old_text))
    ctx = GateContext(viewer=viewer, items=(*items, *shadows), check_write=False, layout=layout)
    reports: list[FileReport] = []
    for item in items:
        results = list(run_item(conn, item, ctx))
        view = views.get(item.label)
        if item.op == "move" and view is not None:
            as_new, as_edit = view
            results.append(run_gate(gate_frontmatter_fields, conn, as_new, ctx))
            results += [run_gate(gate, conn, as_edit, ctx) for gate in _CONTENT_GATES if gate is not gate_frontmatter_fields]
        reports.append(FileReport(item.label, tuple(results)))
    return reports + plain


def _errors(reports: list[FileReport]) -> list[tuple[str, GateResult]]:
    return [(r.path, g) for r in reports for g in r.errors]


def _warnings(reports: list[FileReport]) -> list[tuple[str, GateResult]]:
    return [(r.path, g) for r in reports for g in r.warnings]


def _report_lines(reports: list[FileReport]) -> list[str]:
    return [f"✗ {p}：[{g.gate}] {g.message}" for p, g in _errors(reports)] + [
        f"△ {p}：[{g.gate}] {g.message}" for p, g in _warnings(reports)
    ]


def _worktree_changes(root: Path) -> list[tuple[str, str, str | None]]:
    """工作区（含未跟踪、含删除）相对 HEAD 的改动。用临时索引算：真索引与文件一概不动。"""
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        _git(root, "read-tree", "HEAD", env=env)
        _git(root, "add", "-A", env=env)
        raw = _git(root, "diff", "--cached", "--name-status", "-M", "-z", "HEAD", env=env)
    return _parse_name_status(raw)


def check(conn: sqlite3.Connection, settings: Any) -> MaintResult:
    """对「工作区相对 HEAD」的全部改动跑闸门，只报告，不动文件。有 error 退出码 1。"""
    root = Path(settings.maint_dir)
    if not _is_repo(root):
        return _fail(f"还没有维护副本（{root}）：先 canon maint begin --as <你的站内用户名>")
    try:
        if _in_merge(root):
            return _fail("停在 merge 中间：先把冲突解决掉。", *_conflict_help(root), code=EXIT_CONFLICT)
        changes = _worktree_changes(root)
        if not changes:
            return MaintResult(EXIT_OK, ["工作区相对 HEAD 没有改动。"])
        reports = _review(conn, root, changes, old_rev="HEAD", new_bytes=lambda p: _read(root, p))
    except GitError as exc:
        return _fail(f"git 出错：{exc}")
    errs = _errors(reports)
    lines = [f"改动 {len(changes)} 个文件；闸门 error {len(errs)} 处、提示 {len(_warnings(reports))} 处", *_report_lines(reports)]
    return MaintResult(EXIT_ERROR if errs else EXIT_OK, lines)


# ── publish ──────────────────────────────────────────────────────


def _git_push(root: Path) -> subprocess.CompletedProcess[str]:
    """推到 bare 仓库 → post-receive → 线上副本快进 + 增量索引。测试替换它来模拟推送竞争。"""
    return _proc(root, "push", "-q", "origin", "HEAD")


def _rejected(proc: subprocess.CompletedProcess[str]) -> bool:
    text = f"{proc.stderr}\n{proc.stdout}"
    return any(word in text for word in _REJECTED)


def _overridden_in(root: Path) -> list[str]:
    """``@{u}..HEAD`` 里各提交署名行记下的、发布时覆盖过的闸门。"""
    raw = _git(root, "log", "--format=%(trailers:key=Gates-Overridden,valueonly,unfold)", "@{u}..HEAD")
    return sorted({g.strip() for line in raw.splitlines() for g in line.split(",") if g.strip()})


def _commit(
    conn: sqlite3.Connection,
    settings: Any,
    root: Path,
    maintainer: str,
    text: str,
    changes: list[tuple[str, str, str | None]],
    reports: list[FileReport],
    overridden: list[str],
) -> str:
    warns = _warnings(reports)
    body = [f"改动 {len(changes)} 个文件。"]
    if warns:
        tips = [f"- {p}：{g.message}" for p, g in warns[:10]]
        if len(warns) > 10:
            tips.append(f"- …另有 {len(warns) - 10} 条")
        body.append("闸门提示：\n" + "\n".join(tips))
    message = commit_message(
        conn,
        subject=text,
        body="\n\n".join(body),
        sources=(),
        attribution=Attribution(change_type="maintenance", author=maintainer, edited_by=maintainer),
        domain=settings.git_email_domain,
        overridden=overridden,
    )
    fd, name = tempfile.mkstemp(suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(message)
        _git(root, "commit", "-q", "-F", name)  # 作者与提交者 = 维护副本里 begin 写好的身份
    finally:
        os.unlink(name)
    return _git(root, "rev-parse", "HEAD").strip()


def _recheck(conn: sqlite3.Connection, root: Path, overridden: list[str]) -> list[str] | None:
    """合并之后与续跑时：对 ``@{u}..HEAD`` 的净改动再跑一遍闸门（只放行这几个提交覆盖过的，路径闸门除外）。"""
    changes = _parse_name_status(_git(root, "diff", "--name-status", "-M", "-z", "@{u}", "HEAD"))
    reports = _review(conn, root, changes, old_rev="@{u}", new_bytes=lambda p: _blob(root, "HEAD", p))
    allowed = set(overridden) - set(NOT_OVERRIDABLE)
    left = [(p, g) for p, g in _errors(reports) if g.gate not in allowed]
    if not left:
        return None
    return [
        "合并之后（对 bare 仓库的净改动）闸门没过，没有推送：",
        *(f"✗ {p}：[{g.gate}] {g.message}" for p, g in left),
        "改好后 git commit，再跑一次 canon maint publish（不用 -m）",
    ]


def publish(conn: sqlite3.Connection, settings: Any, message: str, *, override: bool = False) -> MaintResult:
    """闸门自检 → 一个 commit → 合并这期间进来的提交（不 rebase）→ 推送。"""
    root = Path(settings.maint_dir)
    if not _is_repo(root):
        return _fail(f"还没有维护副本（{root}）：先 canon maint begin --as <你的站内用户名>")
    maintainer = _maintainer(root)
    if not maintainer:
        return _fail("维护副本里没有维护者身份：先 canon maint begin --as <你的站内用户名>")
    lines: list[str] = []
    try:
        if _in_merge(root):
            return _fail("还停在 merge 中间：", *_conflict_help(root), code=EXIT_CONFLICT)
        overridden: list[str] = []
        if _dirty(root):
            text = (message or "").strip()
            if not text:
                return _fail('有改动要发布：用 -m 写一句这一轮改了什么，例如 canon maint publish -m "说明"')
            _git(root, "add", "-A")
            changes = _parse_name_status(_git(root, "diff", "--cached", "--name-status", "-M", "-z", "HEAD"))
            reports = _review(conn, root, changes, old_rev="HEAD", new_bytes=lambda p: _read(root, p))
            errs = _errors(reports)
            fixed = [e for e in errs if e[1].gate in NOT_OVERRIDABLE]
            if errs and (fixed or not override):
                _git(root, "reset", "-q")  # 撤回暂存；工作区原样
                head = (
                    "路径闸门不能覆盖（sensitive、本地专用、以 . 开头的路径不入库），什么都没提交："
                    if fixed
                    else "闸门没过，什么都没提交（确认无误可加 --override 放行，会写进署名行与审计）："
                )
                return _fail(head, *_report_lines(reports))
            overridden = sorted({g.gate for _, g in errs})
            sha = _commit(conn, settings, root, maintainer, text, changes, reports, overridden)
            lines.append(f"已提交 {sha[:12]}（{len(changes)} 个文件）")
            if overridden:
                audit.record(
                    conn,
                    actor=maintainer,
                    action="gate_override",
                    detail={"maintenance": True, "commit": sha, "gates": overridden},
                )
            resumed = False
        elif _count(root, "@{u}..HEAD") == 0:
            return MaintResult(EXIT_OK, ["没有要发布的改动：工作区干净，也没有未推送的提交。"])
        else:
            lines.append("续跑：工作区没有新改动，接着合并、复查闸门、推送上一轮的提交")
            overridden = _overridden_in(root)
            resumed = True

        merged_any = False
        for attempt in (1, 2):
            _git(root, "fetch", "-q", "origin")
            merged = False
            if _count(root, "HEAD..@{u}"):
                proc = _proc(root, "merge", "--no-ff", "-m", MERGE_MESSAGE, "@{u}")
                if proc.returncode != 0:
                    if _in_merge(root):
                        return MaintResult(
                            EXIT_CONFLICT,
                            [*lines, "合并这期间进来的提交时出了冲突，停在 merge 中间：", *_conflict_help(root)],
                        )
                    return _fail(*lines, f"合并失败：{first_line(proc.stderr) or first_line(proc.stdout)}")
                merged = merged_any = True
                lines.append("合并了这期间进来的提交")
            if merged or resumed:
                problem = _recheck(conn, root, overridden)
                if problem:
                    return _fail(*lines, *problem)
            net = _parse_name_status(_git(root, "diff", "--name-status", "-M", "-z", "@{u}", "HEAD"))
            pushed = _git_push(root)
            if pushed.returncode == 0:
                break
            if attempt == 1 and _rejected(pushed):
                lines.append("推送被抢先（站内恰好又落了一笔）：再合并一轮，只重试这一次")
                continue
            return _fail(
                *lines,
                f"推送失败：{first_line(pushed.stderr) or first_line(pushed.stdout)}",
                "改动已经提交在维护副本里，稍后再跑一次 canon maint publish（不用 -m）",
            )
        head = _git(root, "rev-parse", "HEAD").strip()
    except GitError as exc:
        return _fail(*lines, f"git 出错：{exc}")
    files = [new or path for _, path, new in net]
    lines.append(f"已推送 {head[:12]}：{len(files)} 个文件")
    for path in files[:50]:
        url = doc_url(settings.public_url, _stem(path)) if settings.public_url and _is_md(path) else ""
        lines.append(f"  {path}{'  ' + url if url else ''}")
    audit.record(
        conn,
        actor=maintainer,
        action="maintenance_publish",
        detail={"commit": head, "files": len(files), "merged": merged_any, "overridden": overridden, "retried": attempt == 2},
    )
    return MaintResult(EXIT_OK, lines)
