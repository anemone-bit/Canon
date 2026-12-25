import sqlite3

import pytest

from canon.core.db import (
    META_UNREAD,
    SCHEMA_VERSION,
    connect,
    get_meta,
    init_schema,
    rebuild_transaction,
    set_meta,
)


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "index.db")
    init_schema(c)
    yield c
    c.close()


def test_schema_is_idempotent(conn):
    init_schema(conn)
    init_schema(conn)
    assert get_meta(conn, "schema_version") == str(SCHEMA_VERSION)


def test_expected_tables_exist(conn):
    names = {
        r["name"]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")
    }
    assert {
        "meta",
        "doc",
        "link",
        "service",
        "service_edge",
        "doc_fts",
        "audit",
    } <= names


def test_fts5_is_usable(conn):
    conn.execute("INSERT INTO doc_fts(rowid, title, body) VALUES (1, '标题', 'crm 客服 工单')")
    rows = conn.execute("SELECT rowid FROM doc_fts WHERE doc_fts MATCH '客服'").fetchall()
    assert [r["rowid"] for r in rows] == [1]


def test_doc_path_is_unique(conn):
    ins = (
        "INSERT INTO doc(path, basename, title, zone, body, visibility) "
        "VALUES (?,?,?,?,?,?)"
    )
    conn.execute(ins, ("a.md", "a", "A", "root", "", "public"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(ins, ("a.md", "a", "A", "root", "", "public"))


def test_link_form_is_constrained(conn):
    conn.execute(
        "INSERT INTO doc(id, path, basename, title, zone, body) VALUES (1,'a.md','a','A','root','')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO link(src_doc, target_raw, form, line) VALUES (1, 'x', 'fuzzy', 0)"
        )


def test_deleting_a_doc_cascades_links_and_nulls_backrefs(conn):
    conn.execute(
        "INSERT INTO doc(id, path, basename, title, zone, body) VALUES (1,'a.md','a','A','root','')"
    )
    conn.execute(
        "INSERT INTO doc(id, path, basename, title, zone, body) VALUES (2,'b.md','b','B','root','')"
    )
    conn.execute(
        "INSERT INTO link(src_doc, target_raw, target_resolved, form, line) "
        "VALUES (1, 'b', 2, 'bare', 0)"
    )
    conn.execute("DELETE FROM doc WHERE id = 2")
    assert conn.execute("SELECT target_resolved FROM link").fetchone()[0] is None
    conn.execute("DELETE FROM doc WHERE id = 1")
    assert conn.execute("SELECT count(*) FROM link").fetchone()[0] == 0


def test_rebuild_transaction_rolls_back_on_failure(conn):
    conn.execute(
        "INSERT INTO doc(path, basename, title, zone, body) VALUES ('old.md','old','旧','root','')"
    )
    with pytest.raises(RuntimeError):
        with rebuild_transaction(conn):
            conn.execute("DELETE FROM doc")
            conn.execute(
                "INSERT INTO doc(path, basename, title, zone, body) "
                "VALUES ('new.md','new','新','root','')"
            )
            raise RuntimeError("索引到一半炸了")
    paths = [r["path"] for r in conn.execute("SELECT path FROM doc")]
    assert paths == ["old.md"], "失败必须整体回滚，旧索引原样保留"


def test_rebuild_transaction_commits_on_success(conn):
    with rebuild_transaction(conn):
        conn.execute(
            "INSERT INTO doc(path, basename, title, zone, body) VALUES ('n.md','n','N','root','')"
        )
    assert conn.execute("SELECT count(*) FROM doc").fetchone()[0] == 1


def test_meta_roundtrip(conn):
    set_meta(conn, "commit_sha", "abc123")
    set_meta(conn, "commit_sha", "def456")
    assert get_meta(conn, "commit_sha") == "def456"
    assert get_meta(conn, "missing", "fallback") == "fallback"


def test_wal_mode_is_on(tmp_path):
    c = connect(tmp_path / "x.db")
    assert c.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    c.close()


def test_schema_upgrade_drops_derived_tables_but_keeps_identity(tmp_path):
    """索引是缓存，可以丢掉重算；用户、会话、审计丢了就没处找。"""
    from canon.identity.users import create_user

    db = tmp_path / "old.db"
    c = connect(db)
    init_schema(c)
    create_user(c, "henry", "pw", roles=["admin"])
    token = create_session_for(c)
    c.execute(
        "INSERT INTO doc(path, basename, title, zone, body) VALUES ('a.md','a','A','root','x')"
    )
    from canon.core.audit import record

    record(c, actor="henry", action="export", detail={"n": 1})
    set_meta(c, "commit_sha", "abc")
    set_meta(c, META_UNREAD, '["a.md"]')
    set_meta(c, "schema_version", "0")  # 假装是旧库
    c.close()

    c = connect(db)
    init_schema(c)
    assert c.execute("SELECT count(*) FROM doc").fetchone()[0] == 0, "派生表被丢掉"
    assert get_meta(c, "commit_sha") is None, "索引 commit 也要清，否则会以为已是最新"
    assert get_meta(c, META_UNREAD) is None
    assert c.execute("SELECT count(*) FROM user").fetchone()[0] == 1, "账号必须留着"
    assert c.execute("SELECT count(*) FROM audit").fetchone()[0] == 1, "审计必须留着"
    assert c.execute("SELECT count(*) FROM role_scope").fetchone()[0] > 0
    from canon.identity.auth import resolve_session

    assert resolve_session(c, token) is not None, "会话不该被 schema 升级踢掉"
    assert get_meta(c, "schema_version") == str(SCHEMA_VERSION)
    c.close()


def create_session_for(conn):
    from canon.identity.auth import create_session

    return create_session(conn, "henry")


def test_same_version_is_left_alone(tmp_path):
    db = tmp_path / "same.db"
    c = connect(db)
    init_schema(c)
    c.execute(
        "INSERT INTO doc(path, basename, title, zone, body) VALUES ('a.md','a','A','root','x')"
    )
    c.close()
    c = connect(db)
    init_schema(c)
    assert c.execute("SELECT count(*) FROM doc").fetchone()[0] == 1
    c.close()


def test_connection_can_be_closed_from_another_thread(tmp_path):
    """FastAPI 的同步依赖收尾可能落在另一条线程上——这里不放开就并发必炸。"""
    import threading

    from canon.core.db import connect, init_schema

    c = connect(tmp_path / "t.db")
    init_schema(c)
    c.execute("SELECT count(*) FROM doc").fetchone()

    boom: list[BaseException] = []

    def close_elsewhere():
        try:
            c.close()
        except BaseException as exc:  # noqa: BLE001
            boom.append(exc)

    t = threading.Thread(target=close_elsewhere)
    t.start()
    t.join()
    assert not boom, boom


def test_app_setting_table_exists_and_is_persistent(conn):
    from canon.core import db
    assert conn.execute("SELECT group_key, data, secrets, updated_at, updated_by FROM app_setting").fetchall() == []
    assert "app_setting" in db._PERSISTENT_TABLES


def test_bot_tables_and_contribution_columns_exist(conn):
    from canon.core import db
    for table in ("bot", "bot_chat", "bot_user", "bot_usage_daily"):
        conn.execute(f"SELECT * FROM {table}").fetchall(); assert table in db._PERSISTENT_TABLES
    assert {"bot_id", "reporter_id", "reporter_name"} <= {r["name"] for r in conn.execute("PRAGMA table_info(contribution)")}


def test_bot_session_rows_go_with_their_bot_and_survive_a_schema_upgrade(tmp_path):
    path = tmp_path / "sess.db"
    c = connect(path)
    init_schema(c)
    c.execute(
        "INSERT INTO bot (name, platform, app_id, secret_enc, created_by, created_at) "
        "VALUES ('一号', 'lark', 'cli_1', 'v1:x', 't', 'x')"
    )
    bot_id = c.execute("SELECT id FROM bot").fetchone()[0]
    c.execute(
        "INSERT INTO bot_session (bot_id, chat_id, open_id, epoch, payload, used_at, version) "
        "VALUES (?, '', 'ou_a', 0, 'v1:x', 1.0, 1)",
        (bot_id,),
    )
    set_meta(c, "schema_version", "0")  # 假装是旧库：派生表会被丢，持久表不动
    c.close()

    c = connect(path)
    init_schema(c)
    assert c.execute("SELECT count(*) FROM bot_session").fetchone()[0] == 1, "bot_session 是持久表：升级不清"
    c.execute("DELETE FROM bot WHERE id = ?", (bot_id,))
    assert c.execute("SELECT count(*) FROM bot_session").fetchone()[0] == 0, "删机器人：外键级联删它的会话"
    c.close()


def test_user_lark_table_is_persistent_and_cascades(conn):
    from canon.core import db
    from canon.identity import larkbind
    from canon.identity.users import create_user, delete_user

    assert "user_lark" in db._PERSISTENT_TABLES
    assert "user_lark" not in db._DERIVED_TABLES
    assert conn.execute(
        "SELECT username, union_id, tenant_key, lark_name, bound_how, bound_at FROM user_lark"
    ).fetchall() == []
    create_user(conn, "zhangsan", "pw-1234567890")
    larkbind.bind(conn, "zhangsan", "on_abc", how="login")
    assert conn.execute("SELECT count(*) FROM user_lark").fetchone()[0] == 1
    delete_user(conn, "zhangsan")
    assert conn.execute("SELECT count(*) FROM user_lark").fetchone()[0] == 0, "删账号：外键级联删它的绑定"


def test_user_lark_rows_survive_a_schema_upgrade(tmp_path):
    from canon.identity import larkbind
    from canon.identity.users import create_user

    path = tmp_path / "lark.db"
    c = connect(path)
    init_schema(c)
    create_user(c, "zhangsan", "pw-1234567890")
    larkbind.bind(c, "zhangsan", "on_abc", how="login")
    set_meta(c, "schema_version", "0")  # 假装是旧库：派生表会被丢，持久表不动
    c.close()

    c = connect(path)
    init_schema(c)
    assert larkbind.binding_for_union(c, "on_abc").username == "zhangsan", "user_lark 是持久表：升级不清"
    c.close()
