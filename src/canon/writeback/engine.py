"""落库引擎：站内所有写入渠道唯一的落库路径。

提案、贡献采纳、待修复修复、MCP 直改、管理员直改最后都调 ``land``——「库里永远
只有一个地方会写主树」从这里守住。一次 ``land`` = 一个变更集 = 一个 commit：

    跨进程写锁 → 锁内快速就绪检查 → 写前同步（必要时增量索引）→ 路径与写权限预检
    → 读原文、比版本、套替换 → 变更集闸门 → 写文件 → commit → push → 增量索引 → 审计

纪律：

- **任何一项不通过（权限、版本、闸门、替换匹配、编码、上限）→ 一个字节都不写**。写文件之后、
  commit 之前出错 → 按读进来的原始字节把这批路径写回原样、删掉新建的文件与跟着新建的空目录
  （比 ``git checkout`` 准：不受 autocrlf 影响），再取消暂存；**这一步本身出错不往外抛**
  ——收集失败的路径，标知识库未就绪，`code="error"` 但不说「已恢复原状」。
- 路径与写权限在**读任何文件之前**判：看不见的目录里有没有某个文件，连「已存在」都不能说。
  路径还要再解析一次磁盘上的真实位置（``_resolved_rel``）——Windows NTFS 的 8.3 短文件名
  别名、或者穿过一层目录符号链接，都能让一个看起来合规的路径实际落进 ``sensitive/`` 或别人
  看不见的目录；**只要磁盘上的真实落点和调用者给的路径对不上就直接拒绝**，不等
  ``path_problem`` 对那个真实落点表态——git 本来就不可能顺着符号链接提交，这条路径没有
  任何正当用途。
- git 的路径参数一律带 ``--literal-pathspecs``：不然 ``crm-[ab].md`` 这类文件名会被当成
  pathspec 通配符展开，``git rm`` / ``git add`` / ``git commit --`` 动到的就不只是调用者
  给的那个路径；闸门 0 同时也直接拒收文件名里的 ``* ? [ ]``，两层防线
  互不依赖。
- **绝不自动三方合并、绝不强推**；push 竞争见 ``_push``。
- push 失败（不是被抢先）→ commit 留在工作副本、``pushed=False``，内容已经生效；
  ``push_pending`` 负责重推（worker 每分钟调）。
- 写回保持文件原有的换行风格（有 CRLF 就把新内容与替换串转成 CRLF 再匹配、再写）、保留 BOM；
  文件不是合法 UTF-8 时拒绝在线修改。
- git 自己出错（``GitError``）不漏出去：写前同步出错 → ``not_ready``；推送阶段出错 → 已落库、
  ``pushed=False``。commit **之后**的任何一步（读新 HEAD、重建索引、写审计）出错同样
  不漏出去——内容已经落库，``land()`` 只把问题写进 ``reason`` 里。
"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from canon.core import audit
from canon.core.paths import resolved_rel as _resolved_rel
from canon.core.scopes import dir_for_path
from canon.core.version import content_version
from canon.core.layout import Layout, layout_of
from canon.core.zones import normalize_rel_path
from canon.identity.access import Viewer
from canon.indexing.gitsync import (
    SITE_PUSH,
    GitError,
    _git,
    bot_args,
    changed_paths,
    first_line,
    git_run,
    head_sha,
    rev_count,
)
from canon.writeback import readiness
from canon.writeback import sync as sync_mod
from canon.writeback.attribution import CHANGE_TYPES, Attribution, commit_message, identity
from canon.writeback.gates import (
    GATES,
    GateItem,
    NOT_OVERRIDABLE,
    basename_at,
    path_problem,
    run_changeset_gates,
)
from canon.writeback.lock import LOCK_TIMEOUT, WriteBusy, kb_write_lock

#: 新 Important：broad except 原来既不记日志也不留痕，程序性 bug（比如闸门
#: 函数本身抛了个 TypeError）和正常的「未就绪」长得一模一样，非 admin 与排障的人都看不出
#: 区别。往这个 logger 写，日志配置（如果有）就能收到；同时在 engine 自己能确定身份的地方
#: 把异常类型带进 admin 可见的 reason 里。
log = logging.getLogger("canon.writeback")

OPS = ("edit", "create", "delete", "move")
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_CHANGESET_BYTES = 4 * 1024 * 1024
_MB = 1024 * 1024
PUSH_ATTEMPTS = 3
#: 顶层选项必须放在子命令**之前**：``git --literal-pathspecs add -- <path>``。少了它，
#: ``crm-[ab].md`` 这种文件名会被当成 pathspec 通配符展开——git 自己的
#: ``add`` / ``rm`` / ``mv`` / ``commit --`` / ``reset --`` 一律要带上。
_LITERAL = ("--literal-pathspecs",)


@dataclass(frozen=True, slots=True)
class Change:
    """变更集里的一项。路径是库内相对路径（会被规范化）。

    - edit：``path`` + ``content``（整篇）或 ``replacements``（二选一）；``base_version`` 给了就在
      锁内比对（直改必给，由 ``writeback.direct`` 把关；提案的旧行可能没有）；
    - create：``path`` + ``content``；
    - delete：``path``（+ ``base_version``）；
    - move：``path`` → ``new_path``（+ ``base_version``）。``content`` 一般不给，原样搬走；换了目录要
      一起重算它自己的相对链接时，给重算之后的全文（``linkrewrite.moved_content``）。
    """

    op: str
    path: str
    content: str | None = None
    replacements: tuple[tuple[str, str], ...] | None = None
    base_version: str | None = None
    new_path: str | None = None


@dataclass(frozen=True, slots=True)
class Changeset:
    #: commit 主题，不带 ``kb:`` 前缀（署名模块会加）
    subject: str
    changes: tuple[Change, ...]
    #: commit 正文里的变更说明
    body: str = ""
    #: 依据，``proposals.normalize_evidence`` 的形状：[{kind, value, note}]
    sources: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class LandedFile:
    path: str
    basename: str
    op: str
    #: 落库后这篇的版本号；删除为 None
    version: str | None

    def as_dict(self) -> dict[str, Any]:
        return {"path": self.path, "basename": self.basename, "op": self.op, "version": self.version}


@dataclass(frozen=True, slots=True)
class Landed:
    """落库结果。``ok`` 为 False 时 ``code`` 说明是哪一类：

    busy 等锁超时 / not_ready 工作副本未就绪 / conflict 版本或落点冲突 / rejected 不合规（权限、
    替换、编码、上限、闸门）/ push_conflict 推送被抢先且动到同一文件（已撤销）/ error 写入中途
    出错（已恢复）。成功时 ``reason`` 是给人看的附注（比如推送失败、稍后重推）。
    """

    ok: bool
    code: str
    reason: str | None = None
    commit: str | None = None
    pushed: bool = False
    #: 成功但没推上去时，是不是「推送暂停」（要管理员 repair，不会自动重推）；
    #: 网络 / 钩子 / 被抢先这类稍后自动重推的情况是 False。只在 ``pushed`` 为 False 时有意义。
    #: **不进** ``as_dict()``：那份字典还被审核台（review.adopt / fix，Web API 与 MCP review_contribution）
    #: 原样下发，Web 响应体不能变；对外的 ``push_paused`` 键只由 ``direct.write``（write_kb 出口）补。
    push_paused: bool = False
    files: tuple[LandedFile, ...] = ()
    warnings: tuple[dict[str, Any], ...] = ()
    conflicts: tuple[dict[str, Any], ...] = ()
    errors: tuple[dict[str, Any], ...] = ()
    gate_report: tuple[dict[str, Any], ...] = ()
    overridden: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        if self.ok:
            out: dict[str, Any] = {
                "ok": True,
                "commit": self.commit,
                "pushed": self.pushed,
                "files": [f.as_dict() for f in self.files],
                "warnings": list(self.warnings),
            }
            if self.reason:
                out["note"] = self.reason
            if self.overridden:
                out["gates_overridden"] = list(self.overridden)
            return out
        return {
            "ok": False,
            "code": self.code,
            "reason": self.reason,
            "conflicts": list(self.conflicts),
            "errors": list(self.errors),
            "gate_report": list(self.gate_report),
        }


def _fail(code: str, reason: str, **extra: Any) -> Landed:
    return Landed(ok=False, code=code, reason=reason, **{k: tuple(v) for k, v in extra.items()})


def _stem(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    return name[:-3] if name.lower().endswith(".md") else name


def _gate_text(text: str) -> str:
    """给闸门看的文本：LF、去掉开头的 BOM（闸门判语义，换行与 BOM 是写回时才管的事）。"""
    return text.replace("\r\n", "\n").lstrip("\ufeff")


# ── 纯函数：换行与替换 ───────────────────────────────────────────


def match_newlines(text: str, crlf: bool) -> str:
    """把一段文字换成目标文件的换行风格。"""
    flat = text.replace("\r\n", "\n")
    return flat.replace("\n", "\r\n") if crlf else flat


def count_occurrences(text: str, needle: str) -> int:
    """出现几次。**重叠的也算**：「恰好一次」要的是没有歧义，``aa`` 在 ``aaa`` 里就有两处。"""
    n, start = 0, text.find(needle)
    while start != -1:
        n += 1
        start = text.find(needle, start + 1)
    return n


def apply_replacements(
    text: str, pairs: tuple[tuple[str, str], ...], *, crlf: bool
) -> tuple[str | None, str | None]:
    """按顺序依次替换（后一条匹配的是前几条换完的文本）。返回（新文本, 错误）。"""
    current = text
    for n, (old, new) in enumerate(pairs, 1):
        if not old:
            return None, f"第 {n} 条替换的 old 是空的"
        old_m, new_m = match_newlines(old, crlf), match_newlines(new, crlf)
        hits = count_occurrences(current, old_m)
        if hits != 1:
            return None, f"第 {n} 条替换的 old 在当前文本里出现了 {hits} 次（要恰好 1 次）"
        current = current.replace(old_m, new_m, 1)
    return current, None


# ── 解析与校验 ───────────────────────────────────────────────────


@dataclass(slots=True)
class _Resolved:
    change: Change
    path: str
    new_path: str | None = None
    original: bytes | None = None
    new_bytes: bytes | None = None
    old_text: str | None = None
    new_text: str | None = None

    @property
    def op(self) -> str:
        return self.change.op

    @property
    def touched(self) -> list[str]:
        return [self.path] + ([self.new_path] if self.new_path else [])

    def gate_item(self, conn) -> GateItem:
        content = self.new_text
        if content is None and self.op == "move":
            content = self.old_text  # 原样搬走：闸门照新位置看它的相对链接还通不通
        return GateItem(
            op=self.op,
            basename=basename_at(conn, self.path),
            path=self.path,
            content=_gate_text(content) if content is not None else None,
            new_path=self.new_path,
            old_text=_gate_text(self.old_text) if self.old_text is not None else None,
        )

    def landed(self, conn) -> LandedFile:
        """落库结果。名字要等重建索引之后再问：新建、搬动可能改变重名的几篇里谁用短名字。"""
        where = self.new_path or self.path
        raw = self.new_bytes if self.new_bytes is not None else self.original
        version = None if self.op == "delete" else content_version(raw or b"")
        return LandedFile(where, _name_at(conn, where), self.op, version)


def _name_at(conn, path: str) -> str:
    """``basename_at``，但索引读不了时退回文件名——commit 已经落地之后，不能为了报个名字把异常漏出去。"""
    try:
        return basename_at(conn, path)
    except Exception:  # noqa: BLE001
        return _stem(path)


def _err(index: int, path: str | None, message: str, *, code: str | None = None) -> dict[str, Any]:
    """``errors`` 的统一形状：``index`` 从 1 起，0 表示整组；``path`` 不知道时是 None。

    ``code`` 只在这一项有对应的拒绝 code 时才带（目前只有「没有目录写权限」→ ``no_write_grant``），
    别的错误形状不变。"""
    out = {"index": index, "path": path, "message": message}
    if code is not None:
        out["code"] = code
    return out


def _conflict(conn, index: int, path: str, message: str, expected=None, actual=None) -> dict[str, Any]:
    return {
        "index": index,
        "path": path,
        "basename": _name_at(conn, path),
        "expected": expected,
        "actual": actual,
        "message": message,
    }


def _safe_head(root: Path) -> str | None:
    """``head_sha``，但出错时回 None 而不是抛出来——commit 已经落地之后，读不到新 HEAD
    不该让 ``land()`` 整个炸掉。不止 ``GitError``：git 这个可执行文件本身起不来
    （比如一时半会儿 spawn 不出子进程）会是 ``OSError``，不是 ``GitError``——这里兜的是
    「读不到新 HEAD」这件事本身，不是某一种特定的失败原因。"""
    try:
        return head_sha(root)
    except Exception:  # noqa: BLE001
        return None


def _missing_ancestors(root: Path, directory: Path) -> list[Path]:
    """``directory`` 往上数，这次操作会新建的那些眼下还不存在的目录。

    写文件 / 移动时 ``mkdir(parents=True)`` 可能顺手建出好几层目录；commit 之前出错要
    把这些目录也清掉，不然失败的落库会在知识库里留下一串空目录。
    """
    missing: list[Path] = []
    d = directory
    while not d.exists() and d != d.parent:
        missing.append(d)
        d = d.parent
    return missing


def _precheck(root: Path, changes, viewer: Viewer, layout: Layout):
    """不读任何文件：操作、路径、写权限、同一路径不重复。"""
    ok, errors, seen = [], [], set()
    for i, ch in enumerate(changes, 1):
        if ch.op not in OPS:
            errors.append(_err(i, ch.path, f"未知的操作：{ch.op}"))
            continue
        path = normalize_rel_path(ch.path or "")
        new_path = normalize_rel_path(ch.new_path) if ch.new_path else None
        if ch.op == "move" and not new_path:
            errors.append(_err(i, path, "移动要给出新位置"))
            continue
        bad = None
        # ``path`` 只在 create 时是新落点；edit / delete 的 ``path``，以及
        # move 的源路径，都是库里已经存在的既有文档——``.md`` 小写后缀那条规则不该管它们。
        # move 的 ``new_path`` 永远是新落点。
        for p, is_new in ((path, ch.op == "create"), (new_path, True)):
            if p is None:
                continue
            bad = path_problem(p, layout, new_path=is_new)
            bad_code = None
            # can_write_dir 要先判、且判在**字面**路径上，resolved 之后再说：
            # 大小写不敏感的文件系统（Windows NTFS、macOS）上，resolve() 会把已经存在的
            # 那一段规范化成磁盘上的实际大小写、不存在的尾段原样留着——如果先判 resolved，
            # 「existing 的文件只是大小写不同」会报「不一致」，「同目录下压根不存在的文件」
            # 会报「没有写权限」，两种不同的消息就泄露了看不见的目录里有没有这个文件。
            # 判在字面路径上就不会有这个差异：看不见的目录一律在这一步就被拦下，
            # 根本轮不到 resolved 那一步去读磁盘。
            if bad is None and not viewer.can_write_dir(dir_for_path(p)):
                d = dir_for_path(p)
                bad = f"你对 {'根级' if d == '.' else d} 没有写权限"
                bad_code = "no_write_grant"
            if bad is None:
                resolved = _resolved_rel(root, p)
                if resolved is None:
                    bad = "路径越出了知识库"
                elif resolved != p:
                    # 不等 path_problem 对真实落点表态——哪怕那个真实位置本身合规，
                    # 磁盘上走的不是调用者给的这条路径就是问题本身：can_write_dir / 闸门
                    # 接下来都是照字面路径判的，真要穿透符号链接去判，权限就判在了错的
                    # 目录上；而且 git 根本不可能顺着符号链接提交，这条路径没有任何
                    # 正当用途。
                    bad = (
                        "路径和磁盘上的实际位置不一致（经过符号链接、短文件名或大小写不同），"
                        "请用 get_doc 给出的路径"
                    )
            if bad:
                errors.append(_err(i, p, bad, code=bad_code))
                break
        if bad:
            continue
        keys = {path} | ({new_path} if new_path else set())
        if keys & seen:
            errors.append(_err(i, path, "同一个路径在一个变更集里只能出现一次，合并成一项再提交"))
            continue
        seen |= keys
        ok.append((i, ch, path, new_path))
    return ok, errors


def _ignored(root: Path, items) -> list[dict[str, Any]]:
    """要新建、却被 ``.gitignore`` 忽略的。``git add`` 不收它们，等写到一半才失败就成了「写回坏了」；
    先问清楚，才说得出是位置的问题。搬动不问：``git mv`` 本来就搬得进去。问不出来（git 出错）当没有，
    后面照常报。check-ignore 不认 ``--literal-pathspecs``；通配符在路径闸门已经挡掉了。"""
    new = {path: i for i, ch, path, _ in items if ch.op == "create"}
    if not new:
        return []
    proc = git_run(root, "check-ignore", "-z", "--stdin", stdin="\0".join(new))
    if proc.returncode not in (0, 1):  # 1 = 一个都没忽略
        log.warning("writeback: 查 .gitignore 失败（%s）：%s", proc.returncode, proc.stderr.strip())
    hits = set(proc.stdout.split("\0"))
    return [_err(i, p, "这个位置被 .gitignore 忽略了，换个目录或文件名") for p, i in new.items() if p in hits]


def _whole(text: str, content: str) -> str:
    """整篇换成 ``content``，换行风格与 BOM 跟着原文走。"""
    new_text = match_newlines(content, "\r\n" in text)
    return "\ufeff" + new_text if text.startswith("\ufeff") and not new_text.startswith("\ufeff") else new_text


def _edit(r: _Resolved) -> str | None:
    ch = r.change
    try:
        text = (r.original or b"").decode("utf-8")
    except UnicodeDecodeError:
        return "这篇不是合法的 UTF-8，不能在线修改，请在本地改"
    r.old_text = text
    if (ch.content is None) == (ch.replacements is None):
        return "content 与 replacements 二选一：给且只给一个"
    if ch.replacements is not None:
        new_text, problem = apply_replacements(text, ch.replacements, crlf="\r\n" in text)
        if problem:
            return problem
    else:
        new_text = _whole(text, ch.content or "")
    if new_text == text:
        return "改完和原文一模一样，没有要落库的改动"
    r.new_text = new_text
    r.new_bytes = new_text.encode("utf-8")
    return None


def _move(r: _Resolved) -> None:
    """搬动的那篇：读得出文字的留给闸门看；给了 ``content`` 的（重算过相对链接）搬过去之后写成它。"""
    try:
        r.old_text = (r.original or b"").decode("utf-8")
    except UnicodeDecodeError:
        return
    if r.change.content is not None:
        r.new_text = _whole(r.old_text, r.change.content)
        r.new_bytes = r.new_text.encode("utf-8")


def _read_all(conn, root: Path, items):
    resolved, conflicts, errors = [], [], []
    total = 0
    for i, ch, path, new_path in items:
        target = root / path
        r = _Resolved(ch, path, new_path)
        if ch.op == "create":
            if target.exists():
                conflicts.append(_conflict(conn, i, path, "目标位置已经有文件了"))
                continue
            r.new_text = ch.content or ""
            r.new_bytes = r.new_text.encode("utf-8")
        else:
            if not target.is_file():
                conflicts.append(_conflict(conn, i, path, "文档已不存在（被删除或改名了），请重新读取"))
                continue
            r.original = target.read_bytes()
            actual = content_version(r.original)
            if ch.base_version is not None and ch.base_version != actual:
                conflicts.append(
                    _conflict(conn, i, path, "文档在你读取之后被改过，请重新读取后再改", ch.base_version, actual)
                )
                continue
            if ch.op == "move" and (root / new_path).exists():
                conflicts.append(_conflict(conn, i, new_path, "目标位置已经有文件了"))
                continue
            if ch.op == "edit":
                problem = _edit(r)
                if problem:
                    errors.append(_err(i, path, problem))
                    continue
            elif ch.op == "move":
                _move(r)
        size = len(r.new_bytes or b"")
        if size > MAX_FILE_BYTES:
            errors.append(_err(i, path, f"单个文件不能超过 {MAX_FILE_BYTES // _MB} MB（这篇 {size} 字节）"))
            continue
        total += size
        resolved.append(r)
    if total > MAX_CHANGESET_BYTES:
        errors.append(_err(0, None, f"整组不能超过 {MAX_CHANGESET_BYTES // _MB} MB（这组 {total} 字节）"))
    return resolved, conflicts, errors


# ── 写文件 / commit / 恢复 ───────────────────────────────────────


def _apply(root: Path, resolved: list[_Resolved], new_dirs: list[Path]) -> None:
    """写文件 / 暂存 / git mv。``new_dirs`` 是个累加列表：这次操作新建出来的、以前不存在
    的目录追加进去——哪怕半路出错，已经做过的那几项也留下了记录，恢复时能把它们清掉
    。"""
    for r in resolved:
        if r.op in ("edit", "create"):
            target = root / r.path
            new_dirs.extend(_missing_ancestors(root, target.parent))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(r.new_bytes or b"")
            # 改库里已有的用 -u：放在 .gitignore 忽略的目录里的，不带它 git add 会拒收
            _git(root, *_LITERAL, "add", *(["-u"] if r.op == "edit" else []), "--", r.path)
        elif r.op == "delete":
            _git(root, *_LITERAL, "rm", "--quiet", "--", r.path)
        elif r.op == "move":
            new_dirs.extend(_missing_ancestors(root, (root / r.new_path).parent))
            (root / r.new_path).parent.mkdir(parents=True, exist_ok=True)
            # git mv 而不是写 + 删：让 git 自己认出这是重命名，历史才连得上
            _git(root, *_LITERAL, "mv", "--", r.path, r.new_path)
            if r.new_bytes is not None:
                (root / r.new_path).write_bytes(r.new_bytes)
                _git(root, *_LITERAL, "add", "-u", "--", r.new_path)


def _commit(root: Path, resolved: list[_Resolved], message: str, author: str) -> None:
    touched = [p for r in resolved for p in r.touched]
    # 显式列出路径：move 有走和留两头，不列全会漏掉删除侧
    _git(root, *_LITERAL, *bot_args(), "commit", "--quiet", f"--author={author}", "-m", message, "--", *touched)


@dataclass(frozen=True, slots=True)
class _RestoreOutcome:
    ok: bool
    failures: tuple[str, ...] = ()


def _restore(root: Path, resolved: list[_Resolved], new_dirs: Iterable[Path] = ()) -> _RestoreOutcome:
    """commit 之前出错：取消暂存，按读进来的原始字节写回，删掉新建的文件与跟着新建的空目录。

    **这是最后一道防线，自己不能再炸一次**：每一步分别兜住，一步失败不耽误
    其余几步照做，把失败的路径收集起来交给调用方——它比「静默吞掉」更诚实，也比「异常
    漏出去把 land() 带崩」更安全。
    """
    touched = [p for r in resolved for p in r.touched]
    failures: list[str] = []
    if touched:
        proc = git_run(root, *_LITERAL, "reset", "-q", "HEAD", "--", *touched)
        if proc.returncode != 0:
            failures.append(f"取消暂存失败（{'、'.join(touched)}）：{first_line(proc.stderr)}")
    for r in resolved:
        try:
            if r.op == "create":
                (root / r.path).unlink(missing_ok=True)
                continue
            if r.op == "move" and r.new_path:
                (root / r.new_path).unlink(missing_ok=True)
            target = root / r.path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(r.original or b"")
        except OSError as exc:
            failures.append(f"{r.path}：{exc}")
    # 深的先删：浅层目录要等它底下的空目录先清空才可能也是空的。清不掉不算数据丢失
    # （顶多留一个空目录），不计进 failures。
    for d in sorted(set(new_dirs), key=lambda p: len(p.parts), reverse=True):
        try:
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        except OSError:
            pass
    return _RestoreOutcome(ok=not failures, failures=tuple(failures))


# ── 推送 ──────────────────────────
@dataclass(frozen=True, slots=True)
class _PushOutcome:
    pushed: bool
    sha: str
    reason: str | None = None
    conflict: bool = False
    clash: tuple[str, ...] = ()
    #: 推送暂停（要管理员 repair、不会自动重推）；网络 / 钩子 / 被抢先稍后重推的情况是 False
    paused: bool = False


def _push_failed(proc) -> str:
    return f"推送失败（{first_line(proc.stderr) or '原因不明'}）：内容已在服务端生效，稍后自动重推"


def _guarded_mark_not_ready(conn, reason: str) -> None:
    """``readiness.mark_not_ready`` 写 meta 表，自己也可能出错（SQLite 忙、磁盘）——这一步
    出错不能把 ``_push`` / ``push_pending`` 已经判好的结果又顶飞。"""
    try:
        readiness.mark_not_ready(conn, reason)
    except Exception:  # noqa: BLE001
        pass


def _audit_write_error(conn, *, stage: str, exc: Exception) -> None:
    """记一笔 ``writeback_error`` 审计：哪个阶段、哪种异常类型、异常文本的前 200 字——
    一个没预料到的异常（程序性 bug）原来只会变成一句通用的「出错了」，连审计都留不下
    痕迹（新 Important）。``stage`` 取
    ``precheck`` / ``read`` / ``gates`` / ``sync`` / ``quick_check`` / ``lock`` /
    ``push_pending`` 之一。这一步本身出错不能让调用方（已经在处理另一个异常）再炸一次。
    """
    try:
        audit.record(
            conn,
            actor="system",
            action="writeback_error",
            detail={"stage": stage, "type": type(exc).__name__, "message": str(exc)[:200]},
        )
    except Exception:  # noqa: BLE001
        pass


def _safe_unpushed(root: Path) -> int:
    """``readiness.unpushed_count``，但任何异常都回 ``-1``，不止 ``GitError``（新 Important）：``push_pending`` 自己的异常处理分支要用它算「还有几个没推」，如果还用
    ``readiness.unpushed_count``（只接 ``GitError``），git 子进程起不来时抛的 ``OSError`` 会
    从这里漏出去，把本该兜住的 except 又顶穿——跟要堵的是同一类洞。"""
    try:
        return readiness.unpushed_count(root)
    except Exception:  # noqa: BLE001
        return -1


def _push_refspec(root: Path) -> str:
    """推送目标跟着当前分支自己的 ``branch.<b>.merge`` 走，不是「远端有同名分支就推那个」
    ——本地分支名和远端分支名可能不一样。没配就退回纯 ``HEAD``（git 自己按
    push.default 解析，和原来的行为一致）。"""
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    proc = git_run(root, "config", f"branch.{branch}.merge")
    merge_ref = proc.stdout.strip() if proc.returncode == 0 else ""
    return f"HEAD:{merge_ref}" if merge_ref else "HEAD"


def _git_push(root: Path, remote: str, refspec: str) -> subprocess.CompletedProcess[str]:
    """站内自己的推送。闸门在落库前就过了，索引也在落库时更新，两个钩子没有别的事可做：带上 ``SITE_PUSH``，
    钩子脚本见到就放行，不必各起一个 Python。只对 main 这样做，别的分支照旧由 pre-receive 拒收。"""
    own = {SITE_PUSH: "1"} if refspec.endswith(":refs/heads/main") else None
    return git_run(root, "push", "--quiet", remote, refspec, env=own)


def _push(conn, settings, root: Path, resolved: list[_Resolved], base: str) -> _PushOutcome:
    """推送；被抢先时看**全部未推送提交动到的文件**。

    - 远端在同一台机器上，推不上去而远端又没前进，只剩权限、钩子、磁盘——不是被抢先，
      commit 留着等重推；
    - 远端前进了且碰过**这次**的文件 → 撤掉本地这个 commit（工作树在落库前是干净的，
      ``reset --hard`` 到落库前的 HEAD 不会丢别的东西），再同步到远端；
    - 远端碰的是**更早推送失败留下的**提交动过的文件 → 不 rebase（那就是自动三方合并），
      ``pushed=False``、标未就绪，等 repair；
    - 未推送里混着不是站内落库做的提交或 merge → 同样不 rebase、``pushed=False``、标未就绪；
    - 都没碰过 → rebase 到远端之上再推。被 rebase 的只可能是 Canon Bot 做、还没推出去的非 merge 提交，
      已共享的提交一律不改写。

    推送的远端名跟着当前分支自己的 ``@{u}`` 走（``sync._upstream_remote``），不写死 ``origin``；推送目标本身也跟着
    ``branch.<b>.merge`` 走，不是同名分支。

    HEAD 在**每次尝试推送之前**先读一遍（``mine``）：推送成功就直接拿这个值用，不必推送
    成功之后再多问一次 git——那一问本身也可能失败，一失败就会把这次明明成功的推送报成
    ``pushed=False``。

    撞车要撤销本地这个 commit 的那条分支（``reset --hard base``）一旦真的撤销成功，**后面
    任何一步**（再同步、读新 HEAD）出错都不能让异常漏出去、也不能让调用方把它误判成「commit
    还在、只是没推上去」——撤销已经发生，必须继续按 ``push_conflict`` 处理。
    ``mark_not_ready`` 本身也可能因为 SQLite 出错——全程用 ``_guarded_mark_not_ready``，不能
    让这一步本身又把 ``_push`` 的结果顶飞。``@{u}`` 在每次尝试里只解析一次、
    全程用这个固定的 sha，不重复解析符号引用（和 ``sync.py`` 同一个道理）。
    """
    touched = {p for r in resolved for p in r.touched}
    remote = sync_mod._upstream_remote(root)
    refspec = _push_refspec(root)
    for _ in range(PUSH_ATTEMPTS):
        mine = head_sha(root)
        proc = _git_push(root, remote, refspec)
        if proc.returncode == 0:
            return _PushOutcome(True, mine)
        if git_run(root, "fetch", "--quiet", remote).returncode != 0:
            return _PushOutcome(False, mine, _push_failed(proc))
        # @{u} 只在这里解析一次，后面这一轮全用这个固定的 sha——不然检查和真正 rebase
        # 接的目标之间，万一另一个 fetch 又把 @{u} 挪走了，前面做的判断就白做了。
        upstream_sha = _git(root, "rev-parse", "@{u}").strip()
        if rev_count(root, f"HEAD..{upstream_sha}") == 0:
            return _PushOutcome(False, mine, _push_failed(proc))
        merge_base = _git(root, "merge-base", "HEAD", upstream_sha).strip()
        theirs = changed_paths(root, merge_base, upstream_sha)
        clash = sorted(touched & theirs)
        older = sorted((changed_paths(root, merge_base, "HEAD") - touched) & theirs)
        if older and not clash:
            # 更早的未推送提交和远端改了同一批文件：rebase 会把它们自动三方合并——绝不做
            reason = (
                f"工作副本里更早的未推送提交和远端改了同一批文件（{'、'.join(older[:5])}），"
                "请管理员运行 canon writeback repair"
            )
            _guarded_mark_not_ready(conn, reason)
            return _PushOutcome(False, mine, f"推送暂停：{reason}；内容已在服务端生效", paused=True)
        if clash:
            reset_proc = git_run(root, "reset", "--hard", "--quiet", base)
            if reset_proc.returncode != 0:
                # 撤销本身都没做成：本地那个 commit 其实还在，不能报成 push_conflict
                # ——按普通的推送暂停处理，等 repair。
                reason = (
                    f"远端在落库的同时改了同一批文件，但撤销本地这次提交失败"
                    f"（{first_line(reset_proc.stderr)}），请管理员运行 canon writeback repair"
                )
                _guarded_mark_not_ready(conn, reason)
                return _PushOutcome(False, mine, f"推送暂停：{reason}；内容已在服务端生效", paused=True)
            try:
                sync_mod.sync_locked(conn, settings)
            except Exception as exc:  # noqa: BLE001 —— 本地这个 commit 已经被撤掉了（reset 已经
                # 成功）：后面同步、读 HEAD 再出什么问题都不能漏出去，也不能被当成
                # "commit 还在、只是没推上去"——必须仍然按 push_conflict 处理。
                _guarded_mark_not_ready(conn, f"落库被撤销之后再次同步出错：{exc}")
            return _PushOutcome(False, _safe_head(root) or base, conflict=True, clash=tuple(clash))
        foreign = sync_mod.foreign_unpushed(root, upstream=upstream_sha)
        if foreign:
            reason = (
                f"工作副本里有 {len(foreign)} 个不是站内落库做的未推送提交（或 merge 提交），不能自动 rebase；"
                "请管理员运行 canon writeback repair"
            )
            _guarded_mark_not_ready(conn, reason)
            return _PushOutcome(False, mine, f"推送暂停：{reason}；内容已在服务端生效", paused=True)
        rebased = git_run(root, *bot_args(), "rebase", "--quiet", upstream_sha)
        if rebased.returncode != 0:
            abort = git_run(root, "rebase", "--abort")
            if abort.returncode != 0:
                # 中止也没能成功——工作副本可能停在 rebase 中间，不能再说「稍后自动
                # 重推」，那是在承诺一个做不到的事；老实标未就绪，等 repair。
                reason = "自动 rebase 失败且没能中止，请管理员运行 canon writeback repair"
                _guarded_mark_not_ready(conn, reason)
                return _PushOutcome(False, mine, f"推送暂停：{reason}；内容已在服务端生效", paused=True)
            return _PushOutcome(
                False,
                mine,
                f"把这次提交接到远端之上失败（{first_line(rebased.stderr)}）：内容已在服务端生效，稍后自动重推",
            )
    return _PushOutcome(False, head_sha(root), "推送一再被抢先：内容已在服务端生效，稍后自动重推")


@dataclass(frozen=True, slots=True)
class PushResult:
    pushed: bool
    #: 还没推出去的提交数；等锁超时为 -1
    unpushed: int
    reason: str | None = None


def push_pending(conn, settings, *, lock_timeout: float = LOCK_TIMEOUT) -> PushResult:
    """把工作副本里还没推出去的提交推上去（worker 每分钟调；提案「重推」也走它）。

    同样在锁里：先快速就绪检查，再做一次写前同步（远端前进了就先把这些提交接到远端之上，
    碰了同一批文件就停下等 repair），最后推。推送的远端名、推送目标都和 ``_push`` 一样走
    ``sync._upstream_remote`` / ``branch.<b>.merge``。

    **绝不能把异常漏出去**：``_upstream_remote`` 自己出 git 错、``mark_not_ready``
    写 meta 失败、推送之后的 ``kb_push_retry`` 审计失败，都要兜住。HEAD 跟 ``_push`` 一样在
    **推送之前**先读一遍，推送成功就直接拿这个值用，不必推送成功之后再问一次 git。
    """
    root = Path(settings.kb_root)
    try:
        with kb_write_lock(settings.lock_path, timeout=lock_timeout):
            try:
                problem = readiness.quick_check(root, settings.maint_dir)
            except Exception as exc:  # noqa: BLE001 ——quick_check 本身不该抛，但
                # push_pending 绝不能把异常漏出去。
                log.exception("writeback[quick_check] 出了一个没预料到的异常")
                _audit_write_error(conn, stage="quick_check", exc=exc)
                return PushResult(False, _safe_unpushed(root), f"就绪检查出错（{type(exc).__name__}: {exc}）")
            if problem:
                return PushResult(False, _safe_unpushed(root), problem)
            try:
                synced = sync_mod.sync_locked(conn, settings)
            except Exception as exc:  # noqa: BLE001 —— sync_locked 内部会调 reindex / set_meta，
                # 这些操作可能抛纯 SQLite 错误（不是 GitError / NotReady）——push_pending 绝不能
                # 把异常漏出去。NotReady 里已包括「未推送里有不是站内做的提交」
                # 「和远端碰了同一批文件」。
                if not isinstance(exc, (sync_mod.NotReady, GitError)):
                    log.exception("writeback[sync] 出了一个没预料到的异常")
                    _audit_write_error(conn, stage="sync", exc=exc)
                _guarded_mark_not_ready(conn, str(exc))
                return PushResult(False, _safe_unpushed(root), str(exc))
            pending = _safe_unpushed(root)
            if pending == 0:
                return PushResult(True, 0)
            if synced.fetch_error:
                return PushResult(False, pending, f"远端够不着：{synced.fetch_error}")
            try:
                remote = sync_mod._upstream_remote(root)
                refspec = _push_refspec(root)
                mine = head_sha(root)
            except Exception as exc:  # noqa: BLE001 ——原来只接 GitError，宽成
                # Exception——这几步本质也是「推送准备阶段不能让异常漏出去」的同一条纪律。
                return PushResult(False, pending, f"推送准备阶段 git 出错：{exc}")
            proc = _git_push(root, remote, refspec)
            if proc.returncode != 0:
                return PushResult(False, pending, f"推送失败：{first_line(proc.stderr) or '原因不明'}")
            try:
                audit.record(
                    conn,
                    actor="system",
                    action="kb_push_retry",
                    detail={"pushed": pending, "head": mine},
                )
            except Exception as exc:  # noqa: BLE001 —— 已经推上去了，这一步审计写不进去
                # 不能让 push_pending 报错。
                return PushResult(True, 0, f"已推送，但 kb_push_retry 审计记录失败：{exc}")
            return PushResult(True, 0)
    except WriteBusy as exc:
        return PushResult(False, -1, str(exc))
    except Exception as exc:  # noqa: BLE001 —— 新 Important：``kb_write_lock`` 自己
        # 开不了锁（``mkdir`` / ``sqlite3.connect`` 失败）不是 ``WriteBusy``；锁内的每一步自己
        # 已经把能想到的都接住了（上面那几个 try），走到这里基本就是锁本身的问题——报不出
        # 「还有几个没推」，老实说 -1（跟 WriteBusy 一个口径）。
        log.exception("writeback[lock] 写锁打不开")
        _audit_write_error(conn, stage="lock", exc=exc)
        return PushResult(False, -1, f"写锁打不开：{type(exc).__name__}: {exc}")


def find_commit_with_trailer(root: Path, key: str, value: int) -> str | None:
    """从 HEAD 往回找最近一个带 ``Key: value`` 真 trailer 的提交（rebase 之后 sha 会变，按
    署名找回来）。

    原来用 ``--grep=^Key: value$`` 认提交说明里**任意一行**长得像这样就算数——
    但 ``Changeset.body`` 是调用者可控的文本，谁都能在正文里写一行 ``Proposal: 7``，把这个
    查找劫持到一个毫不相干的提交上。改成用 ``%(trailers:...)`` 只认真正的 trailer 块（commit
    message 末尾那一段、``git interpret-trailers`` 自己认的那种），正文里凑巧出现的同名行
    不算数；比对时按去空白之后的精确值匹配，``1``、``123`` 都不会被认成 ``12``。

git 命令本身失败（仓库损坏、权限、磁盘……）抛 ``GitError``，
    **不**回 None——「问不出来」和「真的没有这个 trailer」是两回事，调用方（``retry_push``
    的恢复路径）不能把前者当后者处理：那样会把一笔其实还在历史里的提交当成丢了，清掉
    ``commit_sha`` 再重新落一次，落出两份内容一样的 commit。
    """
    proc = git_run(
        Path(root),
        "log",
        f"--format=%H%x1f%(trailers:key={key},valueonly,unfold,separator=%x1f)",
        "HEAD",
    )
    if proc.returncode != 0:
        raise GitError(f"git log 查署名失败（{proc.returncode}）：{(proc.stderr or '').strip()}")
    wanted = str(int(value))
    for line in proc.stdout.splitlines():
        sha, _, rest = line.partition("\x1f")
        values = [v.strip() for v in rest.split("\x1f") if v.strip()]
        if wanted in values:
            return sha
    return None


# ── 入口 ─────────────────────────────────────────────────────────


def land(
    conn,
    settings,
    changeset: Changeset,
    attribution: Attribution,
    *,
    viewer: Viewer,
    override_gates: bool | Iterable[str] = False,
    push: bool = True,
    lock_timeout: float = LOCK_TIMEOUT,
) -> Landed:
    """落一个变更集。``viewer`` 是**落库人**：路径闸门按他的写权限判，闸门按他的可见范围判。

    ``override_gates`` 只有 admin 说了算（别人传了也当没传），且路径闸门永远不能覆盖：
    ``True`` = 放行所有可覆盖的闸门；一组闸门名 = 只放行这几道（提案落库传提交时被覆盖的那几道，
    落库那一刻新冒出来的 error 照样拦）。
    """
    if attribution.change_type not in CHANGE_TYPES:
        raise ValueError(f"未知的 Change-Type：{attribution.change_type}")
    if viewer.user_id is None or not attribution.author:
        return _fail("rejected", "写入必须署名")
    if not changeset.changes:
        return _fail("rejected", "变更集是空的")
    try:
        with kb_write_lock(settings.lock_path, timeout=lock_timeout):
            return _land_locked(
                conn, settings, changeset, attribution, viewer, _overridable(override_gates, viewer), push
            )
    except WriteBusy as exc:
        return _fail("busy", str(exc))
    except Exception as exc:  # noqa: BLE001 —— 新 Important：``kb_write_lock`` 自己
        # 开不了锁（``mkdir`` / ``sqlite3.connect`` 失败，lock.py:28-29）不是 ``WriteBusy``，
        # 原来会从这里漏出去；``_land_locked`` 自己已经把能想到的都接住了，走到这里基本就是
        # 锁本身的问题，或者是一个真正没想到的编程错误——两种都不该让 land() 炸出去。
        log.exception("writeback[lock] 写锁打不开")
        _audit_write_error(conn, stage="lock", exc=exc)
        return _fail("not_ready", f"写锁打不开：{type(exc).__name__}: {exc}")


def _overridable(override_gates: bool | Iterable[str], viewer: Viewer) -> frozenset[str]:
    """这次允许覆盖哪些闸门。非 admin 一律空集；路径闸门永远不在里面。

    ``override_gates`` 是单个闸门名（``str``）时当成只有这一个的集合——``str`` 本身也是
    ``Iterable[str]``，直接 ``set(...)`` 会被拆成一堆单字符，"frontmatter_fields" 那种
    闸门名永远凑不出来。
    """
    if not viewer.is_admin or not override_gates:
        return frozenset()
    if override_gates is True:
        wanted = set(GATES)
    elif isinstance(override_gates, str):
        wanted = {override_gates}
    else:
        wanted = set(override_gates)
    return frozenset(wanted - set(NOT_OVERRIDABLE))


def _land_locked(conn, settings, changeset, attribution, viewer, allowed: frozenset[str], push) -> Landed:
    root = Path(settings.kb_root)
    try:
        problem = readiness.quick_check(root, settings.maint_dir)
    except Exception as exc:  # noqa: BLE001 —— 新 Important：quick_check 跑在
        # _land_locked 最前面，原来完全没有保护——它内部跑 git_run，git 子进程起不来
        # （PermissionError 之类的 OSError，不是 GitError）会把这个异常直接漏到 land() 外面。
        # 跟写前同步一样兜住：_guarded_mark_not_ready + not_ready，commit 还没开始做，
        # 一个字节都没写。
        log.exception("writeback[quick_check] 出了一个没预料到的异常")
        _audit_write_error(conn, stage="quick_check", exc=exc)
        reason = f"就绪检查出错（{type(exc).__name__}: {exc}）"
        _guarded_mark_not_ready(conn, reason)
        return _fail("not_ready", reason)
    if problem:
        _guarded_mark_not_ready(conn, problem)
        return _fail("not_ready", problem)
    try:
        sync_result = sync_mod.sync_locked(conn, settings)
    except Exception as exc:  # noqa: BLE001 ——写前同步可能抛 ``NotReady``（工作副本
        # 状态不对）、``GitError``（git 本身出错），也可能是 ``sync_locked`` 内部 reindex /
        # set_meta 抛出的纯 sqlite3 异常（P-A：维护者先推一笔，写前同步去重建索引时炸了）——
        # 不管哪一种，commit 还没开始做，一个字节都没写，老实报 not_ready，不能让 land()
        # 把异常漏出去。
        if isinstance(exc, sync_mod.NotReady):
            reason = str(exc)
        elif isinstance(exc, GitError):
            reason = f"写前同步时 git 出错：{exc}"
        else:
            # 新 Important：真正没想到的异常（不是 NotReady / GitError 这两种有专门处理的
            # 业务态）——记日志、留审计，reason 里带上异常类型，admin 排障才看得出这不是
            # 单纯「还没就绪」。
            log.exception("writeback[sync] 出了一个没预料到的异常")
            _audit_write_error(conn, stage="sync", exc=exc)
            reason = f"写前同步时出错（{type(exc).__name__}: {exc}）"
        _guarded_mark_not_ready(conn, reason)
        return _fail("not_ready", reason)
    base = sync_result.after  # 同步已经算过一次 HEAD 了，不用再多一次 head_sha 调用

    stage = "precheck"
    try:
        items, errors = _precheck(root, changeset.changes, viewer, layout_of(conn))
        errors = errors or _ignored(root, items)
        if errors:
            return _fail("rejected", f"{len(errors)} 处不合规，整组未落库", errors=errors)
        stage = "read"
        resolved, conflicts, errors = _read_all(conn, root, items)
        if conflicts:
            return _fail("conflict", f"{len(conflicts)} 处冲突，整组未落库", conflicts=conflicts, errors=errors)
        if errors:
            return _fail("rejected", f"{len(errors)} 处不合规，整组未落库", errors=errors)
        stage = "gates"
        reports = run_changeset_gates(conn, [r.gate_item(conn) for r in resolved], viewer)
    except Exception as exc:  # noqa: BLE001 ——这一段（路径与写权限预检、读原文
        # ``read_bytes``、变更集闸门）commit 还没开始做，工作树一个字节都没动过——读盘报
        # ``PermissionError``（P-A2）之类的异常不能让 land() 把它漏出去，老实报 error，
        # 整组未落库。新 Important：这类异常原来既不记日志也不留痕——一个
        # 程序性 bug（闸门函数本身抛了个 TypeError）跟正常的拒绝长得一模一样。``stage``
        # 记的是异常发生时走到了哪一步（precheck / read / gates），不是哪里触发的字面行号。
        log.exception("writeback[%s] 出了一个没预料到的异常", stage)
        _audit_write_error(conn, stage=stage, exc=exc)
        return _fail("error", f"写入前校验中途出错（{stage}），整组未落库（{type(exc).__name__}: {exc}）")

    blocked = [(rep.path, g) for rep in reports for g in rep.errors]
    if any(g.gate not in allowed for _, g in blocked):
        files = len({p for p, _ in blocked})
        return _fail("rejected", f"{files} 个文件没过闸门，整组未落库", gate_report=[rep.as_dict() for rep in reports])
    overridden = tuple(sorted({g.gate for _, g in blocked}))
    warnings = [{"path": rep.path, "gate": g.gate, "message": g.message} for rep in reports for g in rep.warnings]

    new_dirs: list[Path] = []
    try:
        _apply(root, resolved, new_dirs)
        message = commit_message(
            conn,
            subject=changeset.subject,
            body=changeset.body,
            sources=changeset.sources,
            attribution=attribution,
            domain=settings.git_email_domain,
            overridden=overridden,
        )
        _commit(root, resolved, message, identity(conn, attribution.author, settings.git_email_domain))
    except Exception as exc:  # noqa: BLE001 —— 什么异常都要先把工作副本恢复原状
        # 不管 _commit 到底有没有真的建出一个新提交，--soft 回到 base 都是安全的：HEAD
        # 已经在那儿时这是个空操作；真建出了新提交时它负责把 HEAD 退回去。不必先读一次
        # HEAD 来决定要不要重置——那一读本身也可能出错，没必要在这里背上这个风险
        # 。
        proc = git_run(root, "reset", "-q", "--soft", base)
        reset_ok = proc.returncode == 0
        outcome = _restore(root, resolved, new_dirs)
        detail = {"paths": [p for r in resolved for p in r.touched], "error": str(exc)[:200]}

        def _audit_restore() -> str:
            """这一步出错也不能让 land() 炸出去——很可能正是因为 conn 本身有毛病（比如
            SQLite "database is locked"）才走到这条恢复路径上的。"""
            try:
                audit.record(conn, actor="system", action="writeback_restore", detail=detail)
                return ""
            except Exception as audit_exc:  # noqa: BLE001
                return f"（另外，写 writeback_restore 审计也失败：{audit_exc}）"

        if reset_ok and outcome.ok:
            return _fail("error", f"写入中途出错，已恢复原状：{exc}{_audit_restore()}")

        # 恢复没有完全成功（HEAD 退不回去，或者有文件写不回原样）：工作副本可能已经跟
        # 索引、远端对不上了，不能再谎称「已恢复原状」——标成未就绪，等管理员
        # canon writeback repair 看过。
        problems: list[str] = []
        if not reset_ok:
            problems.append(f"回退 HEAD 失败（{first_line(proc.stderr) or '原因不明'}）")
        problems.extend(outcome.failures)
        named = "、".join(problems) if problems else "原因不明"
        reason = f"写入中途出错，且恢复未完全成功（{named}），请管理员运行 canon writeback repair；原始错误：{exc}"
        try:
            readiness.mark_not_ready(conn, reason)
        except Exception as mark_exc:  # noqa: BLE001 —— 同上：conn 本身坏了也不能让这里再炸一次
            reason += f"（另外，标记未就绪也失败：{mark_exc}）"
        detail["restore_failed"] = True
        detail["failures"] = list(outcome.failures)
        return _fail("error", reason + _audit_restore())

    # commit 已经落地：从这里起任何一步出错（读新 HEAD、push、重建索引、写审计）都不能
    # 再让 land() 把异常漏出去，也不能假装没有落库——内容已经在工作副本里了，回滚反而
    # 是说谎。
    landed_sha = _safe_head(root)
    # 暴露给调用方（Landed.commit、kb_write 审计）的 sha：读不到就老实说 None，不能假装
    # 是 base——那是落库**之前**的旧提交，把它当成这次的 commit 汇报出去就是撒谎
    # 。push_base 是内部用的，必须是个实打实的字符串——_push 自己抛 GitError
    # 时兜底报个 sha 用，不传给 _push（它要的 base 是落库之前那个，见下）。
    sha: str | None = landed_sha
    push_base = landed_sha or base
    pushed = False
    push_paused = False
    note: str | None = None
    if landed_sha is None:
        note = "已落库，但读取新提交的 HEAD 失败，请管理员核查工作副本"
    if push:
        try:
            # _push 的 base 是落库**之前**的 HEAD（撤掉本地这个 commit 时要 reset --hard
            # 回去的目标）——不能传 push_base：那是落库之后的新提交（或读不到新 HEAD 时的
            # 同一个 base），拿它当 reset 目标等于没撤销任何东西。
            outcome = _push(conn, settings, root, resolved, base)
            confirmed: str | None = outcome.sha  # _push 走到这条成功路径必然自己调过 head_sha
        except Exception as exc:  # noqa: BLE001 —— _push 内部已经把绝大多数情况都兜住了；这是
            # 最后一道防线：commit 可能还在，也可能已经被 _push 自己 reset --hard 撤掉了——
            # 用 HEAD 现在在哪儿反推是哪种状态，不能一律当成「commit 还在、只是没推上去」
            # ：HEAD 退回了落库之前那个 base，说明撤销已经发生，按 push_conflict
            # 处理；否则（还在、或者状态读不出来）当成「commit 还在，没推上去」。
            current = _safe_head(root)
            if current == base:
                confirmed = current
                # clash 报这次变更集动到的全部路径——撤销已经发生，_push 没能把到底撞了哪几个
                # 文件告诉我们（连带 _push 自己那次 _safe_head 也可能读不到新 HEAD），但「这次
                # 变更集被撤销了」这件事本身意味着它动到的文件不能再假装什么都没发生
                # ：push_conflict 的 conflicts 和 kb_write_undone 的 paths 不能是空的。
                touched = tuple(sorted({p for r in resolved for p in r.touched}))
                outcome = _PushOutcome(False, current, conflict=True, clash=touched)
            else:
                confirmed = current
                outcome = _PushOutcome(
                    False, current or push_base, f"推送时 git 出错（{exc}）：内容已在服务端生效，稍后自动重推"
                )
        if outcome.conflict:
            # 本地那个 commit 已经被 _push 撤掉了：这一步只是记审计，写不进去不能让
            # land() 炸出去——跟 post-commit 的 kb_write 审计一样兜住。
            conflict_reason = "文档已被更新，请重新读取后再改"
            try:
                audit.record(
                    conn,
                    actor="system",
                    action="kb_write_undone",
                    detail={"author": attribution.author, "paths": list(outcome.clash)},
                )
            except Exception as exc:  # noqa: BLE001
                # {exc} 原文可能是 SQLite 内部诊断文本（"database is
                # locked" 之类），不该下发给非 admin——这条 reason 的主干（上面那句）是内容
                # 层面的话，谁都该看到同一句；但这一截「审计失败」的追加细节要按身份判，
                # 只有 admin 才看原文。
                detail_text = str(exc) if viewer.is_admin else "细节由管理员核查"
                conflict_reason += f"（另外，kb_write_undone 审计记录失败：{detail_text}）"
            return _fail(
                "push_conflict",
                conflict_reason,
                conflicts=[_conflict(conn, 0, p, "远端在你落库的同时改了这篇") for p in outcome.clash],
            )
        pushed = outcome.pushed
        push_paused = outcome.paused
        if confirmed is not None:
            sha = confirmed
        # 两条 note 都可能有话说（读不到新 HEAD、推送又出错）：拼起来，不能让后一条
        # 把前一条顶掉。
        note = f"{note}；{outcome.reason}" if note and outcome.reason else (outcome.reason or note)

    try:
        sync_mod.reindex(conn, root, sha or base)
    except Exception as exc:  # noqa: BLE001 —— 已经落库，索引失败不能让这次落库变成异常
        note = (f"{note}；" if note else "") + f"已落库，但重建索引失败：{exc}"

    files = tuple(r.landed(conn) for r in resolved)
    if overridden:
        try:
            audit.record(
                conn,
                actor=viewer.user_id or "?",
                action="gate_override",
                detail={"commit": sha, "gates": list(overridden), "paths": [f.path for f in files]},
            )
        except Exception as exc:  # noqa: BLE001 —— 这条审计写不进去不能挡住下面 kb_write 那条
            note = (f"{note}；" if note else "") + f"gate_override 审计记录失败：{exc}"
    try:
        audit.record(
            conn,
            actor=attribution.author,
            action="kb_write",
            detail={
                "commit": sha,
                "change_type": attribution.change_type,
                "files": [f.path for f in files],
                "ops": [f.op for f in files],
                "contribution": attribution.contribution_id,
                "proposal": attribution.proposal_id,
                "token": attribution.token_name,
                "agent": attribution.agent,
                "pushed": pushed,
                "bytes": sum(len(r.new_bytes or b"") for r in resolved),
            },
        )
    except Exception as exc:  # noqa: BLE001 —— 同上：已经落库，不能因为审计写不进去就让 land() 炸出去
        note = (f"{note}；" if note else "") + f"kb_write 审计记录失败：{exc}"
    return Landed(
        ok=True,
        code="landed",
        reason=note,
        commit=sha,
        pushed=pushed,
        push_paused=push_paused,
        files=files,
        warnings=tuple(warnings),
        overridden=overridden,
    )
