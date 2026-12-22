"""index.db 每日备份。

账号、角色、可见 / 可写规则、贡献、审计都在 index.db 里，丢了没处找（索引本身是缓存，丢了能重建）。
``canon serve`` 在配了 ``CANON_BACKUP_DIR`` 时起一个守护线程：启动时马上做一次，之后每小时看一眼，
当天还没有就做一份 ``index-YYYYMMDD.db``，只留最新 14 份。日期按进程本地时区（镜像里 TZ=Asia/Shanghai）。

用 SQLite 自己的 backup API：WAL 模式下也拿得到一致的快照，不用停服务。先写 ``.tmp`` 再改名，备份到一半
被杀也不会留下一份半截的「当天备份」挡住重试。

它防数据库损坏与误操作，**防不了整块卷丢失**——那个靠 ``deploy.sh backup`` 隔几天拉回本机。
"""

from __future__ import annotations

import datetime
import logging
import os
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

KEEP = 14
CHECK_EVERY = 3600.0
log = logging.getLogger("canon.backup")


def backup_name(day: datetime.date) -> str:
    return f"index-{day:%Y%m%d}.db"


def prune(dest: Path, keep: int = KEEP) -> list[Path]:
    """只留最新 ``keep`` 份（文件名里的日期就是先后）。返回删掉的。"""
    files = sorted(Path(dest).glob("index-*.db"))
    old = files[:-keep] if len(files) > keep else []
    for path in old:
        path.unlink()
    return old


def backup_once(db_path: Path, dest: Path, *, today: datetime.date, keep: int = KEEP) -> Path | None:
    """当天还没有备份就做一份，返回它；已经有了返回 None。两种情况都顺手清理旧的。"""
    dest = Path(dest)
    target = dest / backup_name(today)
    if target.exists():
        prune(dest, keep)
        return None
    dest.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    src = sqlite3.connect(db_path)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    os.replace(tmp, target)
    prune(dest, keep)
    return target


def start_backup_thread(
    settings: Any,
    *,
    every: float = CHECK_EVERY,
    today: Callable[[], datetime.date] = datetime.date.today,
) -> tuple[threading.Thread, threading.Event]:
    """起守护线程：马上备份一次，之后每 ``every`` 秒看一眼。出错只记日志，线程不死。"""
    stop = threading.Event()

    def main() -> None:
        while not stop.is_set():
            try:
                made = backup_once(settings.db_path, settings.backup_dir, today=today())
            except Exception:  # noqa: BLE001 —— 备份失败不能拖垮服务
                log.exception("index.db 备份失败，下一轮再来")
            else:
                if made is not None:
                    log.info("index.db 已备份到 %s", made)
            stop.wait(every)

    thread = threading.Thread(target=main, name="canon-backup", daemon=True)
    thread.start()
    return thread, stop
