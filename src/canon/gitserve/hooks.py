"""bare 仓库的两个钩子。钩子文件本身是一行 shell（bootstrap 写），
转调 ``python -m canon.cli … hook <名>``；逻辑都在这里，pytest 能测、Windows 上也能跑。

环境：git 跑钩子时注入 ``GIT_DIR`` 等变量；pre-receive 时推上来的对象还在隔离区里，要靠
``GIT_OBJECT_DIRECTORY`` / ``GIT_ALTERNATE_OBJECT_DIRECTORIES`` 才读得到。CLI 一进来就把 ``GIT_*``
全从进程环境里拿掉（之后对线上副本跑的 git、写前同步才不会指错仓库），隔离区那几个单独留着，
只在读 bare 里新推上来的对象时带上。

**站内落库自己的推送两个钩子都直接放行**——判据：推上来的 main 就是线上副本的 HEAD。而且必须在打开
数据库之前判：那一刻 app 拿着写锁、可能正在写库，钩子去开库、等锁都可能让站内落库推送失败。
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping, MutableMapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from canon.core import audit
from canon.core.layout import CONFIG_NAME, FREE, Layout, LayoutError, parse_layout
from canon.gitserve.bootstrap import BootstrapError, ensure_live_copy, is_external
from canon.indexing.gitsync import GitError, git_run
from canon.writeback import maint
from canon.writeback.gates import NOT_OVERRIDABLE
from canon.writeback.lock import WriteBusy
from canon.writeback.sync import NotReady, SyncResult, sync

ZERO = "0" * 40
MAIN = "refs/heads/main"
OVERRIDE = "override"
QUARANTINE_KEYS = ("GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_QUARANTINE_PATH")


@dataclass(frozen=True, slots=True)
class Update:
    old: str
    new: str
    ref: str


@dataclass
class HookResult:
    code: int
    lines: list[str] = field(default_factory=list)


def parse_updates(text: str) -> list[Update]:
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 3:
            out.append(Update(*parts))
    return out


def push_options(env: Mapping[str, str]) -> list[str]:
    try:
        count = int(env.get("GIT_PUSH_OPTION_COUNT") or 0)
    except ValueError:
        return []
    return [env.get(f"GIT_PUSH_OPTION_{i}", "") for i in range(count)]


def detach_git_env(environ: MutableMapping[str, str]) -> dict[str, str]:
    """把 git 注入的 ``GIT_*`` 从 environ 里拿掉，返回隔离区那几个（读推上来的新对象要用）。"""
    quarantine = {k: environ[k] for k in QUARANTINE_KEYS if k in environ}
    for key in [k for k in environ if k.startswith("GIT_")]:
        del environ[key]
    return quarantine


def own_push(kb_root: Path, updates: list[Update]) -> bool:
    """站内落库自己的推送：推上来的就是线上副本的 HEAD。只读 git，不碰数据库。"""
    kb = Path(kb_root)
    if not kb.is_dir():
        return False
    proc = git_run(kb, "rev-parse", "HEAD")
    head = proc.stdout.strip() if proc.returncode == 0 else ""
    return bool(head) and bool(updates) and all(u.new == head for u in updates)


def _bare(bare: Path, quarantine: Mapping[str, str], *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], cwd=bare, capture_output=True, env={**os.environ, **quarantine})


def _bare_text(bare: Path, quarantine: Mapping[str, str], *args: str) -> str:
    proc = _bare(bare, quarantine, *args)
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} 失败：{proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout.decode("utf-8", "replace")


def _blob(bare: Path, quarantine: Mapping[str, str], rev: str, path: str) -> bytes | None:
    proc = _bare(bare, quarantine, "show", f"{rev}:{path}")
    return proc.stdout if proc.returncode == 0 else None


def _refuse_shape(bare: Path, quarantine: Mapping[str, str], updates: list[Update]) -> list[str] | None:
    """只收 main、不许删、不许强推。bare 的 receive.deny* 也会拦，但它们在 pre-receive 之后才查。"""
    for u in updates:
        if u.ref != MAIN:
            return [f"✗ 只收 main 分支，{u.ref} 被拒（别的分支留在本机）"]
        if u.new == ZERO:
            return ["✗ 不许删除 main"]
        if u.old != ZERO and _bare(bare, quarantine, "merge-base", "--is-ancestor", u.old, u.new).returncode != 0:
            return ["✗ 不许强推：站点的 main 只能快进。先在本机拉取合并，再推"]
    return None


def pushed_layout(bare: Path, quarantine: Mapping[str, str], rev: str) -> Layout:
    """这次推上来的规范；没有 ``canon.toml`` 就是没有规范。"""
    raw = _blob(bare, quarantine, rev, CONFIG_NAME)
    if raw is None:
        return FREE
    try:
        return parse_layout(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise LayoutError("要存成 UTF-8") from exc


def review_push(conn, bare: Path, update: Update, *, pusher: str, quarantine: Mapping[str, str]) -> list:
    """这次推送的净改动 → 闸门报告。首推（old 全 0）只查路径。

    推上来的 ``canon.toml`` 当场生效：这次推送就按它判。写坏了抛 ``LayoutError``，由调用方拒收。
    """
    layout = pushed_layout(bare, quarantine, update.new)
    if update.old == ZERO:
        names = _bare_text(bare, quarantine, "ls-tree", "-r", "-z", "--name-only", update.new).split("\0")
        return [maint._path_only(p, layout) for p in names if p]
    raw = _bare_text(bare, quarantine, "diff", "--name-status", "-M", "-z", update.old, update.new)
    return maint._review(
        conn,
        bare,
        maint._parse_name_status(raw),
        old_rev=update.old,
        new_bytes=lambda p: _blob(bare, quarantine, update.new, p),
        maintainer=pusher or None,
        layout=layout,
    )


def pre_receive(
    settings: Any,
    updates: list[Update],
    *,
    pusher: str,
    options: list[str],
    quarantine: Mapping[str, str],
    open_conn: Callable[[], Any],
) -> HookResult:
    bare = Path(settings.bare_repo)
    refused = _refuse_shape(bare, quarantine, updates)
    if refused:
        return HookResult(1, refused)
    if own_push(settings.kb_root, updates):
        return HookResult(0)
    if is_external(settings):  # 收下也没处可去；索引里是另一个目录的内容，闸门也没法拿它判
        return HookResult(1, [f"✗ 网站现在读的是 {settings.kb_root}，不是这个仓库，推上来也看不到：这次推送没有收"])
    actor = pusher or "unknown"
    conn = open_conn()
    try:
        try:
            reports = [r for u in updates for r in review_push(conn, bare, u, pusher=pusher, quarantine=quarantine)]
        except LayoutError as exc:
            return HookResult(1, [f"✗ {CONFIG_NAME} 写错了，这次推送整个拒收：{exc}"])
        errs = maint._errors(reports)
        fixed = [e for e in errs if e[1].gate in NOT_OVERRIDABLE]
        override = OVERRIDE in options
        gates = sorted({g.gate for _, g in errs})
        span = {"old": updates[0].old, "new": updates[-1].new}
        if errs and (fixed or not override):
            audit.record(conn, actor, "git_push_rejected", {**span, "gates": gates, "override": override})
            head = (
                "路径闸门不能放行（受保护目录、忽略路径、以 . 开头的路径不入库），这次推送整个拒收："
                if fixed
                else "闸门没过，这次推送整个拒收："
            )
            tail = "改好后再提交一次，重新推送" + (
                "" if fixed else "；确认无误要放行：git push -o override"
            )
            return HookResult(1, [head, *maint._report_lines(reports), tail])
        lines = [f"△ {p}：[{g.gate}] {g.message}" for p, g in maint._warnings(reports)]
        if errs:
            audit.record(conn, actor, "gate_override", {**span, "git_push": True, "gates": gates})
            lines = [f"已按 override 放行这些闸门：{'、'.join(gates)}（已记审计）", *maint._report_lines(reports)]
        return HookResult(0, lines)
    finally:
        conn.close()


def describe_sync(result: SyncResult) -> str:
    if result.indexed == "none":
        return f"线上副本已是最新：commit {result.after[:12]}"
    docs = result.stats.docs if result.stats else 0
    if result.indexed == "full":
        return f"全量建好索引：{docs} 篇 · commit {result.after[:12]}"
    start = (result.indexed_from or result.before)[:8]
    return f"增量完成：{docs} 篇 · {start} → {result.after[:8]}"


def _changed_count(bare: Path, update: Update) -> int:
    if update.old == ZERO:
        args = ("ls-tree", "-r", "--name-only", update.new)
    else:
        args = ("diff", "--name-only", "--no-renames", update.old, update.new)
    proc = git_run(bare, *args)
    return len([line for line in proc.stdout.splitlines() if line.strip()]) if proc.returncode == 0 else 0


def post_receive(
    settings: Any,
    updates: list[Update],
    *,
    pusher: str,
    options: list[str],
    open_conn: Callable[[], Any],
) -> HookResult:
    """线上副本还不在就克隆，再写前同步（快进 + 增量索引），记 git_push。失败不影响推送本身。"""
    main = [u for u in updates if u.ref == MAIN and u.new != ZERO]
    if not main or own_push(settings.kb_root, main):
        return HookResult(0)
    lines: list[str] = []
    try:
        if ensure_live_copy(settings):
            lines.append("线上副本还不存在：已从 bare 仓库克隆")
    except BootstrapError as exc:
        return HookResult(0, [f"✗ 线上副本没准备好：{exc}；服务继续用旧索引"])
    conn = open_conn()
    try:
        try:
            lines.append(describe_sync(sync(conn, settings)))
        except WriteBusy:
            lines.append("✗ 写锁一直被占着（站内正在落库）：这次没同步，下次推送或定时同步时补上")
        except NotReady as exc:
            lines.append(f"✗ 同步停下了：{exc}")
        except GitError as exc:
            lines.append(f"✗ git 同步失败，服务继续用旧索引：{exc}")
        last = main[-1]
        audit.record_done(
            conn,
            pusher or "unknown",
            "git_push",
            {
                "old": main[0].old,
                "new": last.new,
                "files": _changed_count(Path(settings.bare_repo), Update(main[0].old, last.new, MAIN)),
                "override": OVERRIDE in options,
            },
        )
    finally:
        conn.close()
    return HookResult(0, lines)
