"""index.db 每日备份：一天一份、留 14 份、备份是能打开的完整库。"""

from __future__ import annotations

import datetime
import sqlite3
import time

from canon.core import backup
from canon.core.db import connect, init_schema, set_meta


def _db(tmp_path):
    db = tmp_path / "var" / "index.db"
    conn = connect(db)
    init_schema(conn)
    set_meta(conn, "marker", "原库里的值")
    conn.close()
    return db


def test_one_backup_a_day_and_it_is_a_real_copy(tmp_path):
    db = _db(tmp_path)
    dest = tmp_path / "var" / "backup"
    day = datetime.date(2026, 10, 14)
    made = backup.backup_once(db, dest, today=day)
    assert made == dest / "index-20261014.db"
    copy = sqlite3.connect(made)
    assert copy.execute("SELECT value FROM meta WHERE key = 'marker'").fetchone()[0] == "原库里的值"
    copy.close()
    assert backup.backup_once(db, dest, today=day) is None, "同一天不重复备份"
    assert not list(dest.glob("*.tmp")), "临时文件不留"


def test_only_the_newest_fourteen_are_kept(tmp_path):
    db = _db(tmp_path)
    dest = tmp_path / "backup"
    start = datetime.date(2026, 10, 1)
    for i in range(16):
        backup.backup_once(db, dest, today=start + datetime.timedelta(days=i))
    names = sorted(p.name for p in dest.glob("index-*.db"))
    assert len(names) == 14
    assert names[0] == "index-20261003.db" and names[-1] == "index-20261016.db"


def test_the_thread_backs_up_right_away_and_stops(tmp_path):
    from canon.core.config import Settings

    db = _db(tmp_path)
    settings = Settings(kb_root=tmp_path / "kb", db_path=db, backup_dir=tmp_path / "bk")
    thread, stop = backup.start_backup_thread(settings, every=3600, today=lambda: datetime.date(2026, 10, 14))
    deadline = time.monotonic() + 10
    while not (tmp_path / "bk" / "index-20261014.db").exists():
        assert time.monotonic() < deadline, "启动后应当马上备份一次"
        time.sleep(0.05)
    stop.set()
    thread.join(timeout=5)
    assert not thread.is_alive()
