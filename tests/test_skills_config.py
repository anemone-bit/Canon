"""技能区的配置与四张表。"""

from __future__ import annotations

import sqlite3

import pytest

from canon.core import db
from canon.core.config import DEFAULT_SKILLS_MAX_MB, Settings


def _env(tmp_path, **extra):
    env = {"CANON_KB_ROOT": str(tmp_path), "CANON_DB_PATH": str(tmp_path / "var" / "index.db")}
    env.update({k: v for k, v in extra.items() if v is not None})
    return env


def test_defaults(tmp_path):
    s = Settings(kb_root=tmp_path, db_path=tmp_path / "var" / "index.db")
    assert s.skills_enabled is True and s.skills_max_mb == 20
    assert s.skills_dir is None
    assert s.skills_root == tmp_path / "var" / "skills"
    assert DEFAULT_SKILLS_MAX_MB == 20


def test_from_env_without_any_skill_variable_gives_the_defaults(tmp_path):
    s = Settings.from_env(_env(tmp_path))
    assert s.skills_enabled is True
    assert s.skills_dir is None and s.skills_max_mb == 20
    assert s.skills_root == tmp_path / "var" / "skills"


_SWITCH = [(None, True), ("", True), ("1", True), ("0", False), ("off", False), ("False", False),
           ("NO", False), (" off ", False), ("yes", True), ("whatever", True)]


@pytest.mark.parametrize("raw,expected", _SWITCH)
def test_skills_enabled_from_env(tmp_path, raw, expected):
    assert Settings.from_env(_env(tmp_path, CANON_SKILLS_ENABLED=raw)).skills_enabled is expected


def test_the_retired_skill_release_switch_is_gone(tmp_path):
    """CANON_NOTIFY_SKILL_RELEASES 随私信一起删了：设了也不起作用（启动时有一行提示）。"""
    s = Settings.from_env(_env(tmp_path, CANON_NOTIFY_SKILL_RELEASES="0"))
    assert not hasattr(s, "notify_skill_releases")


def test_dir_and_max_mb_from_env(tmp_path):
    s = Settings.from_env(_env(tmp_path, CANON_SKILLS_DIR=str(tmp_path / "x")))
    assert s.skills_root == tmp_path / "x"
    # 空串当没配
    assert Settings.from_env(_env(tmp_path, CANON_SKILLS_DIR="  ")).skills_dir is None
    for raw, expected in [("abc", 20), ("0", 20), ("-3", 20), ("", 20), ("50", 50), ("1", 1)]:
        assert Settings.from_env(_env(tmp_path, CANON_SKILLS_MAX_MB=raw)).skills_max_mb == expected


def test_skill_tables_exist_and_are_persistent(conn):
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"skill", "skill_version", "skill_install", "skill_ticket"} <= names
    assert {"skill", "skill_version", "skill_install", "skill_ticket"} <= set(db._PERSISTENT_TABLES)


def _skill(conn, name="my-tester"):
    conn.execute(
        "INSERT INTO skill (name, owner, created_at, created_by, updated_at) VALUES (?, 'a', 't', 'a', 't')",
        (name,),
    )


def test_skill_version_constraints(conn):
    _skill(conn)
    ins = (
        "INSERT INTO skill_version (skill, version, status, uploaded_by, uploaded_at) "
        "VALUES (?, ?, ?, 'a', 't')"
    )
    # 草稿的 version 可以是 NULL，而且可以有很多条
    conn.execute(ins, ("my-tester", None, "draft"))
    conn.execute(ins, ("my-tester", None, "draft"))
    conn.execute(ins, ("my-tester", "1.0.0", "pending"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(ins, ("my-tester", "1.0.0", "listed"))  # UNIQUE(skill, version)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(ins, ("my-tester", "1.0.1", "bogus"))  # 七种状态之外
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(ins, ("nobody", "1.0.0", "listed"))  # 外键


def test_skill_cascades_and_checks(conn):
    _skill(conn)
    conn.execute(
        "INSERT INTO skill_install (username, skill, version, at, via) VALUES ('u', 'my-tester', '1.0.0', 't', 'report')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO skill_install (username, skill, version, at, via) VALUES ('v', 'my-tester', '1.0.0', 't', 'x')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE skill SET status='gone' WHERE name='my-tester'")
    conn.execute("DELETE FROM skill WHERE name='my-tester'")
    assert conn.execute("SELECT COUNT(*) FROM skill_install").fetchone()[0] == 0


def test_skill_ticket_defaults_to_web(conn):
    conn.execute("INSERT INTO skill_ticket (token_hash, username, created_at, expires_at) VALUES ('h', 'u', 't', 't2')")
    assert conn.execute("SELECT via FROM skill_ticket").fetchone()[0] == "web"
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO skill_ticket (token_hash, username, via, created_at, expires_at) VALUES ('h2', 'u', 'x', 't', 't2')"
        )
