"""写前同步：站内每次落库前、``canon sync``（post-receive）、worker 的定时
同步，都调这**同一个**函数，两边行为一致。

1. ``git fetch <upstream 所在的远端>``（同机 bare 仓库，毫秒级；远端名从 ``branch.<b>.remote``
   取，不硬编码 origin）；fetch 失败
   不抛，记下原因照常往下（远端够不着时落库照样生效、``pushed=false``，等重推）；
2. 工作副本没有未推送的提交 → 快进；有（之前推送失败留下的）→ rebase 到远端之上，**前提是
   它们动到的文件远端的新提交没碰过**、**而且它们全是站内落库自己做的、从未在任何远端出现过**
   （提交者是 Canon Bot、不是 merge、且 ``rev-list --not --remotes`` 里还在——提交者是 Bot 不等于
   没共享过：镜像可能从另一个远端快进拿到过同一批 Bot 提交）；任何一条不满足就停下
   （``NotReady``），等管理员 ``canon writeback repair``——绝不自动三方合并、已共享的提交绝不
   改写。别人的提交（比如维护者直接在这份副本上做的）
   可能已在别的远端共享过，只停不改；
   检查用的 HEAD / 远端 sha 只解析一次、全程固定住，不重复读 ``@{u}``——否则检查和真正
   rebase 之间谁动了它，闸门就白做了；
3. HEAD 与索引记的 commit 不一致，或者上次没读出来的文档现在能读了 → 增量索引（基线不在了就全量），
   闸门与版本比对都基于最新状态。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from canon.core.audit import now_iso
from canon.core.db import get_meta, set_meta
from canon.indexing.gitsync import (
    BOT_EMAIL,
    GitError,
    _git,
    bot_args,
    changed_paths,
    first_line,
    git_run,
    head_sha,
    rev_count,
)
from canon.indexing.indexer import IndexStats, Indexer, unread_is_back
from canon.writeback.lock import LOCK_TIMEOUT, kb_write_lock

META_SYNCED_AT = "writeback_synced_at"
META_SYNC_ERROR = "writeback_sync_error"


class NotReady(RuntimeError):
    """工作副本的状态不许继续写：要管理员 ``canon writeback repair`` 看过再定。"""


@dataclass(frozen=True, slots=True)
class SyncResult:
    before: str
    after: str
    fetch_error: str | None
    fast_forwarded: bool
    rebased: int
    indexed: str  # none | incremental | full
    stats: IndexStats | None
    #: 增量索引从哪个 commit 算起（索引里原来记的那个）；没重建时为 None
    indexed_from: str | None


def reindex(conn, root: Path, head: str) -> tuple[str, IndexStats | None, str | None]:
    """把索引对齐到 ``head``。返回（none / incremental / full，统计，从哪个 commit 算起）。"""
    old = get_meta(conn, "commit_sha")
    if old == head and not unread_is_back(conn, root):
        return "none", None, None
    indexer = Indexer(conn)
    if old is None:
        return "full", indexer.full_rebuild(root, commit_sha=head), None
    if indexer.layout_changed(root):  # canon.toml 变了：没改动的文档也要按新规范重算
        return "full", indexer.full_rebuild(root, commit_sha=head), old
    try:
        return "incremental", indexer.incremental(root, old, head), old
    except GitError:
        # 基线 commit 已不在历史里（被 rebase 掉、换过仓库）：全量重建，索引是缓存
        return "full", indexer.full_rebuild(root, commit_sha=head), old


def _upstream_remote(root: Path) -> str:
    """当前分支 ``@{u}`` 所在的远端名——不一定是 ``origin``。取不到就退回 ``origin``（没配 upstream 的仓库、或 config 读取
    失败时的兜底）。
    """
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    proc = git_run(root, "config", f"branch.{branch}.remote")
    remote = proc.stdout.strip() if proc.returncode == 0 else ""
    return remote or "origin"


def foreign_unpushed(root: Path, *, head: str = "HEAD", upstream: str = "@{u}") -> list[str]:
    """``upstream..head`` 里，**不是站内落库做的**那些：提交者不是 Canon Bot、是 merge、或者
    虽然提交者是 Bot 但已经在某个远端上出现过——提交者是 Bot 不等于「从未共享过」：这份工作
    副本如果还挂着别的远端，可能早从那边快进拿到过同一批 Bot 提交。
    判断用 ``git rev-list <head> --not --remotes``：结果里还在的，才是真正只存在于
    这份工作副本、从没上过任何远端的提交。

    一行一个 ``"<sha> <提交者邮箱> <父提交…>"``。这些提交可能已在别的远端共享过，绝不能 rebase。

    ``head``/``upstream`` 默认用符号引用（``HEAD``/``@{u}``）；``sync_locked`` 会传固定 sha
    进来，和它用来做 rebase 目标的是同一个值（检查和执行之间不许再解析一次 ``@{u}``）。
    """
    unshared = set(_git(Path(root), "rev-list", head, "--not", "--remotes").split())
    out = []
    for line in _git(Path(root), "log", "--format=%H %ce %P", f"{upstream}..{head}").splitlines():
        parts = line.split()
        if not parts:
            continue
        if len(parts) < 2 or parts[1] != BOT_EMAIL or len(parts) > 3 or parts[0] not in unshared:
            out.append(line)
    return out


def sync_locked(conn, settings) -> SyncResult:
    """写前同步本体。**调用方必须已经拿着写锁**（``kb_write_lock``）。"""
    root = Path(settings.kb_root)
    before = head_sha(root)
    fetch_error: str | None = None
    fast_forwarded = False
    rebased = 0
    fetched = git_run(root, "fetch", "--quiet", _upstream_remote(root))
    if fetched.returncode != 0:
        fetch_error = first_line(fetched.stderr) or "git fetch 失败"
    else:
        # 从这里起，检查（clash / foreign）和真正执行 rebase 都只认这两个固定 sha——
        # 不再重新解析 "HEAD" / "@{u}"。两次解析之间如果有别的东西动了这些引用（哪怕只是另一个
        # 无关进程的 fetch 刷新了 @{u}），检查过的和真正 rebase 接的目标就可能对不上，
        # 前面做的闸门等于白做。
        head_at_check = head_sha(root)
        upstream_sha = _git(root, "rev-parse", "@{u}").strip()
        behind = rev_count(root, f"{head_at_check}..{upstream_sha}")
        ahead = rev_count(root, f"{upstream_sha}..{head_at_check}")
        if behind and not ahead:
            _git(root, "merge", "--ff-only", "--quiet", upstream_sha)
            fast_forwarded = True
        elif behind and ahead:
            base = _git(root, "merge-base", head_at_check, upstream_sha).strip()
            clash = sorted(
                changed_paths(root, base, head_at_check) & changed_paths(root, base, upstream_sha)
            )
            if clash:
                shown = "、".join(clash[:5]) + ("……" if len(clash) > 5 else "")
                raise NotReady(
                    f"工作副本里有 {ahead} 个未推送的提交，和远端的新提交改了同一批文件（{shown}）；"
                    "请管理员运行 canon writeback repair"
                )
            # 只 rebase 站内落库自己做、还没推出去、也从没在任何远端出现过的提交：
            # 提交者是 Canon Bot、不是 merge、且不是镜像从别的远端快进带进来的。
            foreign = foreign_unpushed(root, head=head_at_check, upstream=upstream_sha)
            if foreign:
                raise NotReady(
                    f"工作副本里有 {len(foreign)} 个不是站内落库做的未推送提交（或 merge 提交、"
                    "或已经在别的远端出现过），不能自动 rebase；请管理员运行 canon writeback repair"
                )
            # 真正动手前再确认一遍 HEAD 没变——上面几步检查都基于 head_at_check，
            # 这里如果对不上了，说明工作副本在检查期间被别的东西改过，不能再拿旧检查结果去
            # rebase 一个新状态。
            if head_sha(root) != head_at_check:
                raise NotReady(
                    "工作副本在检查未推送提交期间被改动了（HEAD 和检查时不一致），为安全起见停下；"
                    "请管理员运行 canon writeback repair"
                )
            proc = git_run(root, *bot_args(), "rebase", "--quiet", upstream_sha)
            if proc.returncode != 0:
                git_run(root, "rebase", "--abort")
                raise NotReady(
                    f"把未推送的提交接到远端之上失败（{first_line(proc.stderr)}）；"
                    "请管理员运行 canon writeback repair"
                )
            rebased = ahead
    after = head_sha(root)
    indexed, stats, indexed_from = reindex(conn, root, after)
    set_meta(conn, META_SYNCED_AT, now_iso())
    set_meta(conn, META_SYNC_ERROR, fetch_error or "")
    return SyncResult(before, after, fetch_error, fast_forwarded, rebased, indexed, stats, indexed_from)


def sync(conn, settings, *, timeout: float = LOCK_TIMEOUT) -> SyncResult:
    """拿锁做一次写前同步（CLI 与 worker 用）。等锁超时抛 ``WriteBusy``。"""
    with kb_write_lock(settings.lock_path, timeout=timeout):
        return sync_locked(conn, settings)
