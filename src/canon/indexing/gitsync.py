"""git 子进程封装：同步、差异、时间。

落库引擎在线上工作副本里 commit、推到同机的
bare 仓库；同步改成 fetch + 快进 / rebase 未推送的提交（``writeback/sync.py``）。这里只放
与业务无关的 git 调用。
"""

from __future__ import annotations

import datetime
import os
import subprocess
from collections.abc import Mapping
from pathlib import Path


class GitError(RuntimeError):
    """git 子进程失败。索引器捕获它后应保持在上一个 commit 继续服务。"""


#: 站内落库的提交者。作者是负责最终内容的人，提交者恒为它。
BOT_NAME = "Canon Bot"
BOT_EMAIL = "canon-bot@localhost"
#: 站内自己推送时给 git 带的环境变量，bare 仓库的钩子脚本见到它就放行
SITE_PUSH = "CANON_SITE_PUSH"


def bot_args() -> tuple[str, ...]:
    """给要写提交的 git 命令（commit / rebase）带上 Bot 身份。"""
    return ("-c", f"user.name={BOT_NAME}", "-c", f"user.email={BOT_EMAIL}")


def git_run(
    repo: Path,
    *args: str,
    timeout: float | None = None,
    stdin: str | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """跑 git，不管成败都把结果交回来——要看退出码与输出的调用方用它。

    ``stdin`` 给 ``--stdin`` 这类一次问一批的命令；``env`` 在当前环境之上加几个变量。

    ``timeout`` 给了且过了那么多秒还没回应：当成失败处理，不让调用方（以及它可能正占着的
    写锁）被一个挂起的远端一直卡住。返回码固定成 124（shell「命令超时」的约定退出码），
    stderr 换成一句能看懂的话——调用方不用认一个新异常类型，照旧只看 returncode 就行。
    默认 ``None`` 不限时，不传这个参数的既有调用点行为不变。
    """
    try:
        return subprocess.run(
            ["git", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            input=stdin,
            timeout=timeout,
            env={**os.environ, **env} if env else None,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args=["git", *args],
            returncode=124,
            stdout="",
            stderr=f"git {' '.join(args)} 超时（{timeout} 秒没有回应）",
        )


def _git(repo: Path, *args: str, stdin: str | None = None) -> str:
    proc = git_run(repo, *args, stdin=stdin)
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} 失败（{proc.returncode}）：{proc.stderr.strip()}")
    return proc.stdout


def first_line(text: str | None) -> str:
    """git 的报错常带一大段 hint，回给人只要第一行有用的话。"""
    for line in (text or "").splitlines():
        line = line.strip()
        if line and not line.startswith("hint:"):
            return line
    return ""


def rev_count(repo: Path, spec: str) -> int:
    """``git rev-list --count <spec>``，例如 ``@{u}..HEAD`` = 还没推出去的提交数。"""
    return int(_git(Path(repo), "rev-list", "--count", spec).strip() or 0)


def changed_paths(repo: Path, old: str, new: str) -> set[str]:
    """两个提交之间动到的**全部**路径（不限 .md）。改名拆成删除 + 新增，两头都算——
    判「远端的新提交有没有碰我这次动的文件」时，漏掉改名的哪一头都会误判成没碰。"""
    raw = _git(Path(repo), "diff", "--name-only", "--no-renames", "-z", old, new)
    return {p for p in raw.split("\0") if p}


def head_sha(repo: Path) -> str:
    return _git(Path(repo), "rev-parse", "HEAD").strip()


def pull(repo: Path) -> str:
    """快进拉取；拒绝合并，主树只应线性前进。"""
    _git(Path(repo), "pull", "--ff-only")
    return head_sha(repo)


def changed_markdown(repo: Path, old_sha: str, new_sha: str) -> list[tuple[str, str]]:
    """两个 commit 之间变动的 .md，返回 [(path, status)]，status ∈ A/M/D。

    改名拆成 D + A：basename 变了就是另一篇文档。
    """
    raw = _git(
        Path(repo),
        "diff",
        "--name-status",
        "-z",
        "--find-renames",
        old_sha,
        new_sha,
        "--",
        "*.md",
    )
    fields = [f for f in raw.split("\0") if f != ""]
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(fields):
        status = fields[i]
        if status.startswith("R"):
            out.append((fields[i + 1], "D"))
            out.append((fields[i + 2], "A"))
            i += 3
            continue
        code = status[0]
        path = fields[i + 1]
        out.append((path, "D" if code == "D" else ("A" if code == "A" else "M")))
        i += 2
    return out


def git_times(repo: Path) -> dict[str, tuple[str, str]]:
    """每个 .md 路径的 (首次出现, 最后改动)，ISO 8601 UTC。

    一次 log 扫全史：800 篇的库不到半秒。

    三个开关都是必要的：

    - ``-c core.quotepath=false``：默认 git 会把非 ASCII 路径转义成八进制
      （``"00-\\347\\233\\256..."``），中文库里几乎每条路径都会中招。这里不带
      ``-z``（``--name-only`` 与 ``-z`` 一起用时格式行会和文件名粘住），
      所以必须显式关掉转义。
    - ``--no-renames``：改名后的新路径算新增。``--follow`` 一次只能跟一个文件，
      800 篇跑不起来；所以有这个偏差。
    - ``--diff-filter=AM``：只要新增与修改，删除不产生时间。

    但 ``--diff-filter=AM`` 只是让「这次改动」不产生时间戳，不代表这个路径会从
    结果里消失：一个文件如果先被 A 过、后来才被删除或（在 ``--no-renames`` 下）
    改名，它更早那次 A 的时间戳仍然留在扫描结果里。所以最后要跟当前工作树的
    实际文件集合（``git ls-files``）取交集，把已经不存在的路径去掉——这正是
    「已删/已改名的旧路径不该出现在结果里」这条约束成立的原因。
    """
    raw = _git(
        Path(repo),
        "-c",
        "core.quotepath=false",
        "log",
        "--format=%x00%ct",
        "--name-only",
        "--diff-filter=AM",
        "--no-renames",
        "--",
        "*.md",
    )
    first: dict[str, int] = {}
    last: dict[str, int] = {}
    stamp = 0
    for line in raw.splitlines():
        if line.startswith("\0"):
            stamp = int(line[1:])
            continue
        path = line.strip()
        if not path:
            continue
        # log 是新 → 旧：第一次见到某路径就是它最后一次改动，之后一路覆盖 first
        last.setdefault(path, stamp)
        first[path] = stamp
    existing = {
        line.strip()
        for line in _git(
            Path(repo), "-c", "core.quotepath=false", "ls-files", "--", "*.md"
        ).splitlines()
        if line.strip()
    }
    return {p: (_iso(first[p]), _iso(last[p])) for p in first if p in existing}


def _iso(stamp: int) -> str:
    return datetime.datetime.fromtimestamp(stamp, datetime.UTC).isoformat()
