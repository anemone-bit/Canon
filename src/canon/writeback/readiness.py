"""就绪自检：线上工作副本能不能落库，不能的话为什么。

检查项：``kb_root`` 是 git 仓库的**根**、有 ``origin``、当前分支有上游、没停在 merge / rebase
中间、没有 ``index.lock``、工作树干净（未跟踪文件也算脏）、``git push --dry-run`` 能通。任何一条不满足 → 未就绪，
所有写入口回这个原因。工作树脏了**不自动清理**，由管理员 ``canon writeback repair`` 看过再定。

- ``quick_check``：不碰网络的那几条，引擎每次落库都在锁里跑；
- ``full_check``：再加一次 ``push --dry-run``。因为「落后于远端」被拒（``[rejected]``）仍算通——
  那只是还没同步，写前同步会快进；连不上、不是仓库才算不通；
- 结论存在 ``meta`` 里，CLI 与服务看到同一份。本进程第一次有人问时一定真查一遍（= spec 的
  「启动时」），之后就绪的结论用 1 小时、未就绪的 60 秒就重查；
- 自检要拿写锁（等 1 秒）：落库写到一半时工作树本来就是脏的，等不到锁就用旧结论，
  不把它记成未就绪。
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from canon.core.audit import now_iso
from canon.core.config import WRITEBACK_OFF
from canon.core.db import get_meta, set_meta
from canon.indexing.gitsync import GitError, first_line, git_run, rev_count
from canon.writeback.lock import BUSY, WriteBusy, kb_write_lock

META_READY = "writeback_ready"
META_REASON = "writeback_reason"
META_CHECKED = "writeback_checked_at"
META_UNPUSHED = "writeback_unpushed"
READY_TTL = 3600
NOT_READY_TTL = 60
REFRESH_TIMEOUT = 1.0
#: .git 目录里这些东西在 = 停在 merge / rebase / cherry-pick / revert 中间
IN_PROGRESS = ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "REVERT_HEAD")
#: git 改 index 时占着的锁；写到一半被强杀会留下它，之后每次写入都失败
INDEX_LOCK = "index.lock"
NOT_A_REPO = "知识库目录不是 git 仓库的根（CANON_KB_ROOT 要指向线上工作副本）"
#: ``push --dry-run`` 的超时（秒）：挂起的远端不该卡住这次自检，更不该连带卡住
#: 它占着的写锁——落库与这次请求都在等同一把锁。
PUSH_DRY_RUN_TIMEOUT = 15.0
TIMED_OUT_REASON = "就绪自检超时（推送检查 15 秒没有回应）"
#: 非 admin 看到的通用提示：真实原因可能带 ``maint_dir`` 的绝对路径、git stderr
#: （本地远端的路径）、或 ``engine.mark_not_ready`` 记下来的完整 ``GitError`` 文本，
#: 这些细节不该下发给每一个登录用户——只有 admin 排障用得上，也只有 admin 看得到。
GENERIC_DISABLED_REASON = "写回没有开启"
GENERIC_NOT_READY_REASON = "写回暂不可用，请联系管理员"
#: 落库 / 重推失败时给非 admin 的通用提示：PushFailed / PublishFailed 的原文可能
#: 带 git stderr（本地路径、提交者邮箱……），只有 admin 该看到。
GENERIC_PUBLISH_FAILURE_REASON = "落库暂时失败，请稍后重试或联系管理员"
#: PushFailed 专用的通用提示：commit **已经落库**，只是推送没完成或没能
#: 确认——非 admin 的通用提示不能沿用 ``GENERIC_PUBLISH_FAILURE_REASON``（「落库暂时失败」），
#: 那和已经发生的事实矛盾；只说「还没推完，会自动重推」。
GENERIC_PUSH_RETRY_REASON = "已通过并落库，推送还没完成，稍后会自动重推"

#: engine.Landed.as_dict() 失败时，这两个 code 的 reason 要遮：not_ready / error
#: 都是 engine.land 在锁里真查到的工作副本状态，原因里可能带磁盘路径、OSError 原始文本。
#: conflict / rejected / push_conflict 不在这里——那几个说的是内容本身（版本冲突、落点冲突、
#: 闸门没过），admin 和非 admin 该看到同一句话。
_MASKED_LANDED_FAIL_CODES = ("not_ready", "error")
_PUSH_PAUSED_PREFIX = "推送暂停："
_GENERIC_PUSH_PAUSED_NOTE = "推送暂停：内容已在服务端生效，等管理员处理"
_GENERIC_PUSH_PENDING_NOTE = "已落库；推送还没成功，稍后会自动重推"
#: triage 第 214 行：pushed=True 时 note 说的不是推送（读 HEAD 失败、重建索引失败……）——
#: 不能沿用「推送还没成功」那句话，那和 pushed=True 自相矛盾。
_GENERIC_PUSH_FOLLOWUP_NOTE = "已落库；有一处后续步骤没完成，管理员会处理"

#: 本进程里真查过的索引库（按库文件路径）。不在这里 = 进程起来后还没人问过 = 一定真查
_CHECKED_IN_PROCESS: set[str] = set()


@dataclass(frozen=True, slots=True)
class Readiness:
    ready: bool
    reason: str | None
    checked_at: str
    unpushed: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "reason": self.reason,
            "checked_at": self.checked_at,
            "unpushed": self.unpushed,
        }


def git_dir(root: Path) -> Path | None:
    """工作副本的 .git 目录。``root`` 不是某个仓库的**根**就回 None——不许顺着父目录找到
    别的仓库去写（测试夹具就在 canon 自己的仓库里，写进去就是在本仓库里 commit）。"""
    root = Path(root)
    if not root.is_dir():
        return None
    top = git_run(root, "rev-parse", "--show-toplevel")
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != root.resolve():
        return None
    gd = git_run(root, "rev-parse", "--absolute-git-dir")
    return Path(gd.stdout.strip()) if gd.returncode == 0 else None


def quick_check(root: Path, maint_dir: Path) -> str | None:
    """不碰网络的就绪检查。能写回 None，否则回原因。

    ``maint_dir`` 目前不进提示（k8s 部署下没有维护副本），保留参数是为了不动调用方。
    """
    root = Path(root)
    gd = git_dir(root)
    if gd is None:
        return NOT_A_REPO
    if git_run(root, "remote", "get-url", "origin").returncode != 0:
        return "工作副本没有 origin 远端"
    upstream = git_run(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if upstream.returncode != 0:
        return "当前分支没有上游（在工作副本里 git push -u origin <分支> 一次）"
    if (gd / INDEX_LOCK).exists():
        return (
            f"工作副本里有 .git/{INDEX_LOCK}：有 git 正在运行，或者上次写到一半被强行中断了，"
            "请管理员运行 canon writeback repair"
        )
    stuck = [m for m in IN_PROGRESS if (gd / m).exists()]
    if stuck:
        return (
            f"工作副本停在 merge / rebase 中间（{', '.join(stuck)}），"
            "请管理员运行 canon writeback repair"
        )
    dirty = [line for line in git_run(root, "status", "--porcelain").stdout.splitlines() if line.strip()]
    if dirty:
        return (
            f"工作树不干净（{len(dirty)} 处改动）——这份副本只归服务，批量维护请在自己的克隆里改完再推送；"
            "请管理员运行 canon writeback repair 看过再处理"
        )
    return None


def full_check(root: Path, maint_dir: Path) -> str | None:
    """``quick_check`` + ``git push --dry-run``（带 ``PUSH_DRY_RUN_TIMEOUT`` 超时）。"""
    problem = quick_check(root, maint_dir)
    if problem:
        return problem
    proc = git_run(
        Path(root), "push", "--dry-run", "--porcelain", "origin", "HEAD",
        timeout=PUSH_DRY_RUN_TIMEOUT,
    )
    if proc.returncode == 124:
        return TIMED_OUT_REASON
    if proc.returncode != 0 and "[rejected]" not in proc.stdout + proc.stderr:
        return f"推送不通：{first_line(proc.stderr) or '原因不明'}"
    return None


def unpushed_count(root: Path) -> int:
    """还没推到远端的提交数。没有上游、不是仓库都当 0。"""
    try:
        return rev_count(Path(root), "@{u}..HEAD")
    except GitError:
        return 0


def _store(conn, result: Readiness) -> None:
    set_meta(conn, META_READY, "1" if result.ready else "0")
    set_meta(conn, META_REASON, result.reason or "")
    set_meta(conn, META_CHECKED, result.checked_at)
    set_meta(conn, META_UNPUSHED, str(result.unpushed))


def cached(conn) -> Readiness | None:
    checked = get_meta(conn, META_CHECKED)
    if not checked:
        return None
    return Readiness(
        ready=get_meta(conn, META_READY) == "1",
        reason=get_meta(conn, META_REASON) or None,
        checked_at=checked,
        unpushed=int(get_meta(conn, META_UNPUSHED) or 0),
    )


def _key(settings) -> str:
    return str(Path(settings.db_path).resolve())


def evaluate(conn, settings) -> Readiness:
    """真查一遍并记下来。**调用方要已经拿着写锁**（repair 就是这么用的）。"""
    root = Path(settings.kb_root)
    reason = full_check(root, settings.maint_dir)
    unpushed = unpushed_count(root) if git_dir(root) is not None else 0
    result = Readiness(ready=reason is None, reason=reason, checked_at=now_iso(), unpushed=unpushed)
    _store(conn, result)
    _CHECKED_IN_PROCESS.add(_key(settings))
    return result


def refresh(conn, settings, *, timeout: float = REFRESH_TIMEOUT) -> Readiness:
    """拿锁真查一遍。锁被落库占着 → 回上一次的结论（没有就回「正在写入」，不记）。"""
    try:
        with kb_write_lock(settings.lock_path, timeout=timeout):
            return evaluate(conn, settings)
    except WriteBusy:
        return cached(conn) or Readiness(False, BUSY, now_iso(), 0)


def _stale(result: Readiness, now: datetime.datetime | None) -> bool:
    try:
        checked = datetime.datetime.fromisoformat(result.checked_at)
    except ValueError:
        return True
    now = now or datetime.datetime.now(checked.tzinfo)
    age = (now - checked).total_seconds()
    return age < 0 or age > (READY_TTL if result.ready else NOT_READY_TTL)


def current(conn, settings, *, now: datetime.datetime | None = None) -> Readiness:
    """要就绪状态就调它：本进程首查、过期都会真查；否则用缓存。"""
    got = cached(conn)
    if got is None or _key(settings) not in _CHECKED_IN_PROCESS or _stale(got, now):
        return refresh(conn, settings)
    return got


def mark_not_ready(conn, reason: str) -> None:
    """引擎在锁里发现不能写时记一笔（不另跑自检）。过 60 秒有人问就会重查。"""
    prev = cached(conn)
    _store(conn, Readiness(False, reason, now_iso(), prev.unpushed if prev else 0))


def public_reason(reason: str | None, *, is_admin: bool, generic: str = GENERIC_NOT_READY_REASON) -> str | None:
    """非 admin 看不到技术细节：``reason`` 非空时换成 ``generic``；``None`` 或
    admin 原样返回。``state()``、``writeback.direct``、``web.api.proposals`` 共用这一个
    口径——各写各的遮罩，哪天改了通用提示文案就得挨个找，这里收口成一个函数。
    """
    if is_admin or reason is None:
        return reason
    return generic


def mask_landed_for_viewer(out: dict[str, Any], *, is_admin: bool) -> dict[str, Any]:
    """非 admin 看不到 ``engine.Landed.as_dict()`` 吐出来的技术细节。

    ``engine.land`` 在锁里永远做一次真查，吐出来的 ``not_ready`` 原因（工作树脏了、停在
    merge 中间……，文字里带 ``maint_dir`` 绝对路径）、``error`` 原因（commit 中途出错，文字
    里带 OSError / 异常原始信息），以及成功但 ``note`` 里夹带 push / git 失败细节的情况，
    都不是内容层面的话，只有 admin 该看到原文：

    - ``ok`` 为 False 且 ``code`` 在 ``not_ready`` / ``error`` 里：``reason`` 换成通用提示；
    - ``conflict`` / ``rejected`` / ``push_conflict``：原样——那是内容本身的问题（版本冲突、
      落点冲突、闸门没过），admin 和非 admin 该看到同一句话；
    - 成功（``ok`` 为 True）且 ``note`` 以「推送暂停：」开头：换成一句通用的推送暂停提示；
    - 成功、``pushed`` 为 True 却还有 ``note``（triage 第 214 行：这种 note 说的不是推送，
      是读 HEAD / 重建索引这类别的后续步骤失败）：换成「已落库；有一处后续步骤没完成，
      管理员会处理」——不能沿用「推送还没成功」那句话，``pushed`` 已经是 True，两句话
      自相矛盾；
    - 成功、``pushed`` 为 False 且 ``note`` 非空（推送没成功，细节可能带 git stderr）：
      换成通用的「还没推送」提示。

    供 ``writeback.direct._mask_engine_result`` 与审核流程共用，别各写一份、
    互相不一致。
    """
    if is_admin:
        return out
    if out.get("ok"):
        note = out.get("note")
        if note:
            if note.startswith(_PUSH_PAUSED_PREFIX):
                out["note"] = _GENERIC_PUSH_PAUSED_NOTE
            elif out.get("pushed"):
                out["note"] = _GENERIC_PUSH_FOLLOWUP_NOTE
            else:
                out["note"] = _GENERIC_PUSH_PENDING_NOTE
        return out
    if out.get("code") in _MASKED_LANDED_FAIL_CODES:
        out["reason"] = GENERIC_NOT_READY_REASON
    return out


def state(conn, settings, *, is_admin: bool) -> dict[str, Any]:
    """写入口与会话页要的三样：``{enabled, ready, reason}``（session 的 writeback）。

    ``enabled`` / ``ready`` 对谁都准确，只有 ``reason`` 的文字按身份分流：非 admin
    看到的是 ``GENERIC_DISABLED_REASON`` / ``GENERIC_NOT_READY_REASON`` 这两句通用提示，
    admin 仍看真实原因——``maint_dir`` 的绝对路径、git stderr、完整 ``GitError`` 文本都只
    排障的人才该看到。``is_admin`` 是**必传**的关键字参数：漏传就
    当场报 ``TypeError``，好过悄悄把排障细节放行给所有人。调用方一律按 ``viewer.is_admin`` 传。
    """
    if not settings.writeback_enabled:
        return {
            "enabled": False,
            "ready": False,
            "reason": WRITEBACK_OFF if is_admin else GENERIC_DISABLED_REASON,
        }
    result = current(conn, settings)
    return {"enabled": True, "ready": result.ready, "reason": public_reason(result.reason, is_admin=is_admin)}
