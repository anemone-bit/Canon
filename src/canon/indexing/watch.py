"""只读部署的自动刷新：盯着知识库目录，文件变了就重建索引。

开了站内编辑的库不需要它——落库、推送、定时同步各自会对齐索引。这里管的是其余情形：指向一个普通
目录（用编辑器、Obsidian、脚本随便改），或是一个只读的 git 副本。

判断变没变只看文件名、大小、修改时间，不读内容；连续两次看到同一个状态才动手，免得撞上写了一半的文件。
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from pathlib import Path
from typing import Any

from canon.core.db import connect, get_meta, set_meta
from canon.indexing.gitsync import git_run
from canon.indexing.indexer import SKIP_DIRS, Indexer, unread_is_back
from canon.writeback.lock import WriteBusy, kb_write_lock

log = logging.getLogger("canon.watch")

EVERY = 10.0
META_TREE = "tree_signature"


def signature(root: Path) -> str:
    digest = hashlib.sha256()
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS)
        for name in sorted(files):
            path = os.path.join(folder, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            digest.update(f"{path}\0{st.st_size}\0{st.st_mtime_ns}\n".encode("utf-8", "surrogatepass"))
    return digest.hexdigest()


def _already_indexed(conn: Any, root: Path, commit: str | None) -> bool:
    """git 副本停在索引记的那个 commit、工作树也干净：别处（推送后的钩子）已经对齐过了。"""
    if commit is None or commit != get_meta(conn, "commit_sha"):
        return False
    # 不加的话 status 会顺手刷新 .git/index，而这可能是用户自己的仓库，说好了只读
    status = git_run(root, "--no-optional-locks", "status", "--porcelain")
    return status.returncode == 0 and not status.stdout.strip()


class Watcher:
    def __init__(self, settings: Any):
        self.settings = settings
        self._seen: str | None = None

    def tick(self) -> bool:
        """看一眼。真的重建了索引返回 True。"""
        from canon.starter import commit_of

        root = Path(self.settings.kb_root)
        if not root.is_dir():
            return False
        now = signature(root)
        conn = connect(self.settings.db_path)
        try:
            back = unread_is_back(conn, root)
            if now == get_meta(conn, META_TREE) and not back:
                return False
            if now != self._seen:
                self._seen = now
                return False
            with kb_write_lock(self.settings.lock_path):
                commit = commit_of(root)
                rebuilt = back or not _already_indexed(conn, root, commit)
                if rebuilt:
                    stats = Indexer(conn).full_rebuild(root, commit_sha=commit)
                    for problem in stats.errors:
                        log.warning("%s", problem)
                    log.info("知识库有改动，索引已重建：%s 篇", stats.docs)
                set_meta(conn, META_TREE, now)
            return rebuilt
        finally:
            conn.close()


def start(settings: Any, *, every: float = EVERY) -> tuple[threading.Thread, threading.Event]:
    """起守护线程。出错只记日志，下一轮再来。"""
    stop = threading.Event()
    watcher = Watcher(settings)

    def main() -> None:
        while not stop.wait(every):
            try:
                watcher.tick()
            except WriteBusy:
                pass
            except Exception:  # noqa: BLE001 —— 刷新失败不能拖垮服务
                log.exception("自动刷新索引失败，下一轮再来")

    thread = threading.Thread(target=main, name="canon-watch", daemon=True)
    thread.start()
    return thread, stop
