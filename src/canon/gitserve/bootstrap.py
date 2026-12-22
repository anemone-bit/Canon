"""容器启动时把数据目录理顺，每次启动由 entrypoint 调一次，可以重复跑。

1. bare 仓库不在就 ``git init --bare -b main``；
2. 每次都设一遍 bare 的配置：拒绝非快进与删分支、允许 push option（``-o override``）、http 两个
   服务都开（http-backend 之前的鉴权由 web/git_http.py 把关）；
3. 每次都用这一版的内容覆盖两个钩子——钩子跟着镜像走；
4. 线上副本是空的：bare 有内容就克隆，没有就放起步内容（``canon/starter``；``CANON_STARTER=0`` 时
   什么都不做，等第一次推送，由 post-receive 克隆、建索引）；
5. 线上副本是仓库 → ``writeback.sync.sync``：快进 + 索引对齐（没有基线就全量）。同步出错只记一行，
   服务照起。

没配 ``CANON_BARE_REPO`` 时只做起步内容那一步，其余留给 ``serve``。
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path
from typing import Any

from canon.core.db import connect, init_schema
from canon.indexing.gitsync import GitError, first_line, git_run
from canon.writeback.lock import WriteBusy
from canon.writeback.readiness import git_dir
from canon.writeback.sync import NotReady, sync

BARE_CONFIG: tuple[tuple[str, str], ...] = (
    ("receive.denyNonFastForwards", "true"),
    ("receive.denyDeletes", "true"),
    ("receive.advertisePushOptions", "true"),
    ("http.receivepack", "true"),
    ("http.uploadpack", "true"),
)
HOOKS = ("pre-receive", "post-receive")


class BootstrapError(RuntimeError):
    """配置不对、或 /data 里有不认识的东西：不敢动，让容器起不来、在日志里看得见。"""


def _q(path: Any) -> str:
    return shlex.quote(Path(path).as_posix())


def hook_script(name: str, *, python: Any, kb_root: Any, db_path: Any, bare: Any) -> str:
    """一行 shell：转调 ``python -m canon.cli … hook <name>``。路径写死在脚本里——钩子由 git 起，
    拿不到 app 的命令行参数；环境变量（``CANON_*``）照常从 app 一路继承下来。"""
    return (
        "#!/bin/sh\n"
        "# canon bootstrap 写的，每次启动都会覆盖；别手改（逻辑在 canon/gitserve/hooks.py）。\n"
        f"exec {_q(python)} -m canon.cli --kb-root {_q(kb_root)} --db {_q(db_path)} "
        f"hook {name} --bare {_q(bare)}\n"
    )


def is_repo(path: Path) -> bool:
    return git_dir(Path(path)) is not None


def has_main(bare: Path) -> bool:
    return git_run(Path(bare), "rev-parse", "--verify", "-q", "refs/heads/main").returncode == 0


def init_bare(bare: Path) -> bool:
    if (bare / "HEAD").is_file():
        return False
    bare.mkdir(parents=True, exist_ok=True)
    proc = git_run(bare, "init", "--bare", "-q", "-b", "main", str(bare))
    if proc.returncode != 0:
        raise BootstrapError(f"建 bare 仓库失败：{first_line(proc.stderr)}")
    return True


def _configure(bare: Path) -> None:
    for key, value in BARE_CONFIG:
        proc = git_run(bare, "config", key, value)
        if proc.returncode != 0:
            raise BootstrapError(f"设置 {key} 失败：{first_line(proc.stderr)}")


def _install_hooks(settings: Any, bare: Path, python: str) -> None:
    hooks = bare / "hooks"
    hooks.mkdir(exist_ok=True)
    for name in HOOKS:
        path = hooks / name
        path.write_bytes(
            hook_script(name, python=python, kb_root=settings.kb_root, db_path=settings.db_path, bare=bare).encode(
                "utf-8"
            )
        )
        path.chmod(0o755)


def ensure_live_copy(settings: Any) -> bool:
    """bare 有 main、线上副本还不是仓库 → 克隆。返回这次克隆了没有（post-receive 也用它）。"""
    kb = Path(settings.kb_root)
    bare = Path(settings.bare_repo)
    if is_repo(kb) or not has_main(bare):
        return False
    if kb.exists() and any(kb.iterdir()):
        raise BootstrapError(f"{kb} 不是 git 仓库也不是空目录，不敢动：先把它挪走")
    kb.parent.mkdir(parents=True, exist_ok=True)
    proc = git_run(kb.parent, "clone", "-q", "-c", "core.autocrlf=false", str(bare), str(kb))
    if proc.returncode != 0:
        raise BootstrapError(f"克隆线上副本失败：{first_line(proc.stderr)}")
    return True


def _starter(starter: Any, settings: Any) -> list[str]:
    try:
        return starter.create(settings)
    except starter.StarterError as exc:
        raise BootstrapError(str(exc)) from exc


def bootstrap(settings: Any, *, python: str = sys.executable) -> list[str]:
    """整理一遍 /data，返回给人看的几行。配置或现场不对抛 ``BootstrapError``。"""
    from canon import starter

    if settings.bare_repo is None:
        return _starter(starter, settings)
    bare = Path(settings.bare_repo)
    lines: list[str] = []
    if init_bare(bare):
        lines.append(f"新建 bare 仓库 {bare}")
    _configure(bare)
    _install_hooks(settings, bare, python)
    lines.append("钩子已装（pre-receive / post-receive）")
    Path(settings.db_path).parent.mkdir(parents=True, exist_ok=True)
    if ensure_live_copy(settings):
        lines.append(f"已从 bare 仓库克隆线上副本 {settings.kb_root}")
    lines += _starter(starter, settings)
    if not is_repo(Path(settings.kb_root)):
        if starter.is_empty(Path(settings.kb_root)):
            lines.append("知识库还是空的：把已有的库推到 bare 仓库的 main，会自动克隆、建索引")
        else:
            lines.append(f"{settings.kb_root} 不是 git 仓库：只能阅读、检索；要站内编辑，运行一次 canon init")
        return lines
    conn = connect(settings.db_path)
    try:
        init_schema(conn)
        result = sync(conn, settings)
    except (WriteBusy, NotReady, GitError) as exc:
        lines.append(f"同步没做成，服务照起（之后的推送或定时同步会补上）：{exc}")
    else:
        lines.append(f"索引：{result.indexed} · commit {result.after[:12]}")
    finally:
        conn.close()
    return lines
