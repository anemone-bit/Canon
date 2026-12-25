"""容器启动时把数据目录理顺，每次启动由 entrypoint 调一次，可以重复跑。

1. bare 仓库不在就 ``git init --bare -b main``；
2. 每次都设一遍 bare 的配置：拒绝非快进与删分支、允许 push option（``-o override``）、http 两个
   服务都开（http-backend 之前的鉴权由 web/git_http.py 把关）；
3. 每次都用这一版的内容覆盖两个钩子——钩子跟着镜像走；
4. 知识库目录是用户自己的（见 ``is_external``）→ 到此为止：只说一句，内容由 ``serve`` 照着索引；
5. 线上副本是空的：bare 有内容就克隆，没有就放起步内容（``canon/starter``；``CANON_STARTER=0`` 时
   什么都不做，等第一次推送，由 post-receive 克隆、建索引）；
6. 线上副本是仓库 → ``writeback.sync.sync``：快进 + 索引对齐（没有基线就全量）。同步出错只记一行，
   服务照起。

没配 ``CANON_BARE_REPO`` 时只做起步内容那一步，其余留给 ``serve``。
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path
from typing import Any

from canon.core.config import MANAGED_MARK
from canon.core.db import connect, init_schema
from canon.indexing.gitsync import SITE_PUSH, GitError, first_line, git_run
from canon.writeback.lock import WriteBusy, kb_write_lock
from canon.writeback.readiness import INDEX_LOCK, git_dir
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
    """转调 ``python -m canon.cli … hook <name>``；站内自己的推送（带着 ``SITE_PUSH``）直接放行。
    路径写死在脚本里——钩子由 git 起，拿不到 app 的命令行参数；环境变量（``CANON_*``）照常从 app 一路继承下来，
    经 HTTP 推上来的人设不了它们。"""
    return (
        "#!/bin/sh\n"
        "# canon bootstrap 写的，每次启动都会覆盖；别手改（逻辑在 canon/gitserve/hooks.py）。\n"
        f'[ "${SITE_PUSH}" = 1 ] && exit 0\n'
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


def is_external(settings: Any) -> bool:
    """知识库目录不归 canon 管：用户挂进来的文档目录、他自己的 git 仓库，或是空着却写不进去。

    归 canon 管的只有三种：空着等它放内容的；origin 就是 ``bare_repo`` 的线上副本；用户点过头的
    （``canon init`` 留了标记，或显式开了站内编辑）。别的一律只读——不写、不 fetch、不合并。
    """
    from canon.starter import can_fill

    kb = Path(settings.kb_root)
    if can_fill(kb):
        return False
    gd = git_dir(kb)
    if gd is None:
        return True
    if settings.writeback_enabled or (gd / MANAGED_MARK).is_file():
        return False
    origin = git_run(kb, "remote", "get-url", "origin")
    return origin.returncode != 0 or (kb / origin.stdout.strip()).resolve() != Path(settings.bare_repo).resolve()


def ensure_live_copy(settings: Any) -> bool:
    """bare 有 main、线上副本还空着 → 克隆。返回这次克隆了没有（post-receive 也用它）。"""
    from canon.starter import can_fill

    kb = Path(settings.kb_root)
    bare = Path(settings.bare_repo)
    if not can_fill(kb) or not has_main(bare):
        return False
    kb.parent.mkdir(parents=True, exist_ok=True)
    proc = git_run(kb.parent, "clone", "-q", "-c", "core.autocrlf=false", str(bare), str(kb))
    if proc.returncode != 0:
        raise BootstrapError(f"克隆线上副本失败：{first_line(proc.stderr)}")
    return True


def _clear_index_lock(settings: Any) -> bool:
    """删掉线上副本里残留的 ``index.lock``。拿着写锁删：站内的 git 都在这把锁里跑，拿得到就说明没人在用。"""
    lock = Path(settings.kb_root) / ".git" / INDEX_LOCK
    if not lock.exists():
        return False
    with kb_write_lock(settings.lock_path):
        lock.unlink(missing_ok=True)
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
    kb = Path(settings.kb_root)
    if is_external(settings):
        if starter.is_empty(kb):
            lines.append(f"⚠ {kb} 是空的，又写不进去：看看挂载的路径对不对。服务照常启动，里面有了文件会自动建索引")
        else:
            lines.append(f"只读接入 {kb}：不改里面的文件，也不拉取、合并。要站内编辑，运行一次 canon init")
        return lines
    lines += _starter(starter, settings)
    if not is_repo(kb):
        if starter.is_empty(kb):
            lines.append("知识库还是空的：把已有的库推到 bare 仓库的 main，会自动克隆、建索引")
        return lines
    conn = connect(settings.db_path)
    try:
        init_schema(conn)
        if _clear_index_lock(settings):
            lines.append(f"已删除残留的 .git/{INDEX_LOCK}（上次写到一半被强行中断留下的）")
        result = sync(conn, settings)
    except (WriteBusy, NotReady, GitError) as exc:
        lines.append(f"同步没做成，服务照起（之后的推送或定时同步会补上）：{exc}")
    except Exception as exc:  # noqa: BLE001 —— 抛出去容器就起不来、一直重启；对不齐索引只是内容旧一点
        lines.append(f"⚠ 同步出了没料到的错，服务照起：{type(exc).__name__}: {exc}")
    else:
        lines.append(f"索引：{result.indexed} · commit {result.after[:12]}")
    finally:
        conn.close()
    return lines
