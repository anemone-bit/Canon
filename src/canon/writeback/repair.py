"""``canon writeback repair``：线上工作副本出了状况，由管理员看过再决定怎么收。

**默认只报告，什么都不动。** 两个显式开关：

- ``--discard-uncommitted``：丢掉工作区里没提交的改动（含未跟踪文件、停在中间的 merge / rebase）；
- ``--discard-unpushed``：丢掉还没推到远端的本地提交（工作副本回到远端的样子）。

线上副本只归服务；维护者改的是 ``CANON_MAINT_ROOT``（默认 ``<KB_ROOT>-edit``），提示里点明。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from canon.core import audit
from canon.indexing.gitsync import _git, git_run, head_sha
from canon.writeback import readiness
from canon.writeback import sync as sync_mod
from canon.writeback.lock import LOCK_TIMEOUT, kb_write_lock

#: 停在中间的状态 → 怎么退出来
_ABORT = (
    ("MERGE_HEAD", ("merge", "--abort")),
    ("rebase-merge", ("rebase", "--abort")),
    ("rebase-apply", ("rebase", "--abort")),
    ("CHERRY_PICK_HEAD", ("cherry-pick", "--abort")),
    ("REVERT_HEAD", ("revert", "--abort")),
)


@dataclass(slots=True)
class RepairReport:
    lines: list[str] = field(default_factory=list)
    ready: bool = False


def repair(
    conn,
    settings,
    *,
    discard_uncommitted: bool = False,
    discard_unpushed: bool = False,
    lock_timeout: float = LOCK_TIMEOUT,
) -> RepairReport:
    root = Path(settings.kb_root)
    report = RepairReport()
    lines = report.lines
    with kb_write_lock(settings.lock_path, timeout=lock_timeout):
        gd = readiness.git_dir(root)
        if gd is None:
            result = readiness.evaluate(conn, settings)
            lines.append(f"未就绪：{result.reason}")
            lines.append("这不是 writeback repair 能修的：先把 CANON_KB_ROOT 指向线上工作副本")
            return report
        stuck = [m for m, _ in _ABORT if (gd / m).exists()]
        dirty = [l for l in git_run(root, "status", "--porcelain").stdout.splitlines() if l.strip()]
        has_upstream = (
            git_run(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}").returncode == 0
        )
        unpushed = (
            [l for l in git_run(root, "log", "--oneline", "@{u}..HEAD").stdout.splitlines() if l.strip()]
            if has_upstream
            else []
        )
        if stuck:
            lines.append(f"停在中间：{', '.join(stuck)}")
        if dirty:
            lines.append(f"工作区有 {len(dirty)} 处没提交的改动：")
            lines.extend(f"  {l}" for l in dirty[:20])
        if unpushed:
            lines.append(f"有 {len(unpushed)} 个没推到远端的提交：")
            lines.extend(f"  {l}" for l in unpushed[:20])
        if not (stuck or dirty or unpushed):
            lines.append("工作副本干净，也没有未推送的提交")

        changed = False
        if (stuck or dirty) and discard_uncommitted:
            for marker, command in _ABORT:
                if (gd / marker).exists():
                    git_run(root, *command)
            _git(root, "reset", "--hard", "--quiet", "HEAD")
            _git(root, "clean", "-fd", "--quiet")
            lines.append(f"已丢弃没提交的改动（{len(dirty)} 处）")
            changed = True
        elif stuck or dirty:
            lines.append(
                f"要丢弃它们加 --discard-uncommitted（先确认不需要——维护请改 {settings.maint_dir}）"
            )
        if unpushed and discard_unpushed and (stuck or dirty) and not discard_uncommitted:
            # 复核发现的数据丢失路径：两个丢弃开关互相独立，光给 --discard-unpushed 的话，
            # reset --hard @{u} 会把还没处理的「没提交的改动」一起静默冲掉。工作区 / 中途状态
            # 没先用 --discard-uncommitted 处理干净之前，未推送提交一个都不许动。
            lines.append("先处理没提交的改动（加 --discard-uncommitted）再丢弃未推送的提交")
        elif unpushed and discard_unpushed:
            _git(root, "fetch", "--quiet", "origin")
            _git(root, "reset", "--hard", "--quiet", "@{u}")
            lines.append(f"已丢弃没推上去的提交（{len(unpushed)} 个）")
            changed = True
        elif unpushed:
            lines.append(
                "先用 canon writeback status 看推送为什么不通；确定不要这些提交再加 --discard-unpushed"
            )
        if changed:
            sync_mod.reindex(conn, root, head_sha(root))
            audit.record(
                conn,
                actor="cli",
                action="writeback_repair",
                detail={
                    "stuck": stuck,
                    "discarded_uncommitted": len(dirty) if discard_uncommitted else 0,
                    "discarded_unpushed": len(unpushed) if discard_unpushed else 0,
                },
            )
        result = readiness.evaluate(conn, settings)
    report.ready = result.ready
    lines.append("就绪" if result.ready else f"仍未就绪：{result.reason}")
    return report
