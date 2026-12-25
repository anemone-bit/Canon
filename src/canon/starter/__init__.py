"""首次启动：什么都没准备，也要能直接用。

- 知识库目录不存在或是空的 → 放一份起步内容（``starter/kb``），建成 git 仓库，配好同机的 bare
  远端，站内编辑马上可用；
- 目录里已经有东西 → **一个字节都不动**，照着索引。要让它也能站内编辑，显式跑 ``canon init``；
- 一个账号都没有 → 建一个管理员，没给密码就随机生成、只打印这一次；
- 没配主密钥 → 生成一把放在 ``index.db`` 旁边，后台马上能存模型、Lark 的密钥。

``serve``、``bootstrap``、``canon init`` 共用这里，可以重复跑。
"""

from __future__ import annotations

import dataclasses
import datetime
import os
import secrets
import shutil
from pathlib import Path
from typing import Any

from canon.core import secretbox
from canon.core.config import MANAGED_MARK
from canon.indexing.gitsync import GitError, _git, bot_args, git_run, head_sha

TEMPLATE = Path(__file__).parent / "kb"
TEMPLATE_DATE = "2026-01-01"


class StarterError(RuntimeError):
    """起步内容没建成。消息直接给部署的人看。"""


def is_empty(root: Path) -> bool:
    root = Path(root)
    return not root.exists() or (root.is_dir() and not any(root.iterdir()))


def can_fill(root: Path) -> bool:
    """目录空着、也写得进去，才往里放内容。写不进去的空目录多半是只读挂载，或路径写错、Docker 顺手建出来的。"""
    root = Path(root)
    return is_empty(root) and (not root.exists() or os.access(root, os.W_OK))


def bare_path(settings: Any) -> Path:
    """知识库的远端仓库：配了 ``CANON_BARE_REPO`` 用它，没配就放在知识库旁边（``<目录名>.git``）。"""
    if settings.bare_repo is not None:
        return Path(settings.bare_repo)
    kb = Path(settings.kb_root).resolve()
    return kb.with_name(f"{kb.name}.git")


def _has_git() -> bool:
    return shutil.which("git") is not None


def _first_commit(root: Path, message: str) -> None:
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "core.autocrlf", "false")
    _git(root, "add", "-A")
    _git(root, *bot_args(), "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", message)


def _connect_remote(root: Path, bare: Path) -> None:
    from canon.gitserve.bootstrap import init_bare

    init_bare(bare)
    _git(root, "remote", "add", "origin", str(bare))
    try:
        _git(root, "push", "-q", "-u", "origin", "HEAD")
    except GitError:
        git_run(root, "remote", "remove", "origin")  # 留着它，下次就当已经接好了
        raise


def mark(root: Path) -> None:
    (Path(_git(root, "rev-parse", "--absolute-git-dir").strip()) / MANAGED_MARK).write_text(
        "这个仓库由 canon 建：没设 CANON_WRITEBACK_ENABLED 时，站内编辑默认开\n", encoding="utf-8"
    )


def create(settings: Any) -> list[str]:
    """往空的知识库目录里放起步内容。目录不空、写不进去、或关了 ``CANON_STARTER`` 就什么都不做。"""
    from canon.gitserve.bootstrap import ensure_live_copy, has_main

    root = Path(settings.kb_root)
    if not can_fill(root):
        return []
    bare = bare_path(settings)
    if _has_git() and (bare / "HEAD").is_file() and has_main(bare):
        # 远端还在、工作副本没了：克隆回来，不另起一份
        ensure_live_copy(dataclasses.replace(settings, bare_repo=bare))
        # 还是 canon 建的那个库：补上标记，不然站内编辑悄悄关掉。CANON_STARTER=0 是「把别处的库推上来」时设的，不补
        if settings.starter:
            mark(root)
        return [f"已从 {bare} 克隆出知识库 {root}"]
    if not settings.starter:
        return []
    root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(TEMPLATE, root, dirs_exist_ok=True)
    today = f"updated: {datetime.date.today().isoformat()}"
    for doc in root.rglob("*.md"):  # 示例的核对日期写成今天，不然一建好就提示「可能过时」
        doc.write_bytes(doc.read_bytes().replace(f"updated: {TEMPLATE_DATE}".encode(), today.encode()))
    lines = [f"已建好一份起步知识库：{root}"]
    if not _has_git():
        return [*lines, "没找到 git：可以阅读、检索，站内编辑要装了 git 才能用"]
    try:
        _first_commit(root, "起步内容")
        _connect_remote(root, bare)
        mark(root)
    except GitError as exc:
        raise StarterError(f"起步知识库的 git 仓库没建成：{exc}") from exc
    return lines


def adopt(settings: Any) -> list[str]:
    """把一个已有的目录变成能站内编辑的库（``canon init`` 显式要求才做）：建仓库、提交现有文件、配上远端。

    已经是 git 仓库的：有 ``origin`` 就不动它，没有就配一个同机的 bare 远端。
    """
    from canon.gitserve.bootstrap import has_main
    from canon.writeback.readiness import git_dir

    root = Path(settings.kb_root)
    if not _has_git():
        raise StarterError("没找到 git，先装上它")
    lines: list[str] = []
    try:
        if git_dir(root) is None:
            _first_commit(root, "接入 Canon")
            lines.append(f"已把 {root} 建成 git 仓库，提交了现有文件")
        if git_run(root, "remote", "get-url", "origin").returncode != 0:
            bare = bare_path(settings)
            if (bare / "HEAD").is_file() and has_main(bare):  # 容器启动时建的空仓库不算
                raise StarterError(f"{bare} 里已经有内容，不敢往里推：用 CANON_BARE_REPO 换一个位置")
            _connect_remote(root, bare)
            lines.append(f"已配上远端 {bare}")
        mark(root)
    except GitError as exc:
        raise StarterError(str(exc)) from exc
    return lines


def commit_of(root: Path) -> str | None:
    """知识库当前的 commit；不是 git 仓库的**根**（或还没有提交）回 None。"""
    from canon.writeback.readiness import git_dir

    if not _has_git() or git_dir(Path(root)) is None:
        return None
    try:
        return head_sha(root)
    except GitError:
        return None


def with_key(settings: Any) -> Any:
    """没配 ``CANON_SECRET_KEY`` 时用自动生成的那把（有的话）。"""
    if settings.secret_key:
        return settings
    try:
        return dataclasses.replace(settings, secret_key=settings.key_path.read_text(encoding="ascii").strip())
    except (OSError, UnicodeDecodeError):
        return settings


def ensure_key(conn: Any, settings: Any) -> tuple[Any, list[str]]:
    """没有主密钥就生成一把。库里已经有用别的密钥封过的东西时不生成：那是密钥丢了，换一把新的只会盖住问题。"""
    if settings.secret_key:
        return settings, []
    sealed = "SELECT 1 FROM app_setting WHERE secrets IS NOT NULL UNION ALL SELECT 1 FROM bot LIMIT 1"
    path = settings.key_path
    if path.exists() or conn.execute(sealed).fetchone() is not None:
        return settings, []
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="ascii") as fh:
        fh.write(secretbox.generate_key() + "\n")
    return with_key(settings), [f"已生成主密钥 {path}（后台保存的密钥靠它加密，请和 index.db 一起备份）"]


def ensure_admin(conn: Any, settings: Any) -> list[str]:
    """库里一个账号都没有时建管理员。"""
    from canon.identity.users import create_user, password_problem

    if conn.execute("SELECT 1 FROM user LIMIT 1").fetchone() is not None:
        return []
    password = settings.admin_password or secrets.token_urlsafe(12)
    problem = password_problem(password, old_password="", username=settings.admin_user)
    if problem:
        raise StarterError(f"CANON_ADMIN_PASSWORD 不能用：{problem}")
    create_user(conn, settings.admin_user, password, roles=["admin"], created_by="setup")
    if settings.admin_password:
        return [f"已建管理员账号 {settings.admin_user}（密码是 CANON_ADMIN_PASSWORD）"]
    return [
        "已建管理员账号，密码只显示这一次，登录后请修改：",
        f"  用户名  {settings.admin_user}",
        f"  密码    {password}",
    ]
