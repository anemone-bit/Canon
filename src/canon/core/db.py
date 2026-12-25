"""SQLite 连接、建表与重建事务。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1

# 派生表：全部能从 git 主树重新算出来，schema 升级时直接丢掉重建。
_DERIVED_TABLES = (
    "api_route",
    "db_table",
    "service_edge",
    "service",
    "link",
    "asset",
    "doc_fts",
    "doc_tag",
    "dir_term",
    "synonym_term",
    "doc",
)
# 非派生表：用户、会话、token、审计、角色映射——丢了就没了，绝不能重建时清掉。
_PERSISTENT_TABLES = (
    "user",
    "user_role",
    "role",
    "role_scope",
    "session",
    "api_token",
    "audit",
    "proposal",
    "role_write_scope",
    "contribution",
    "contribution_event",
    "notification",
    # 使用统计：只是按天的聚合，但丢了就从头攒——全量重建与 schema 升级都不清
    "usage_daily",
    "usage_doc_daily",
    # 知识缺口：搜不到的词的聚合，不含任何搜索人信息；同样不清
    "kb_gap",
    # 技能区：技能、版本、安装记录、下载票——都是用户数据，不清
    "skill",
    "skill_version",
    "skill_install",
    "skill_ticket",
    # 系统设置：后台改的运行配置，密钥字段是密文——丢了就得重填，不清
    "app_setting",
    # Lark / 飞书机器人：机器人（含密文）、群名单、使用者、每天用量——都是用户数据，不清
    "bot",
    "bot_chat",
    "bot_user",
    "bot_usage_daily",
    # 逐个机器人的设置：勾了「上下文存库」的会话快照（密文）——用户的对话，不清
    "bot_session",
    # Lark 登录：账号与 Lark 身份的绑定——丢了就得让大家重新绑，不清
    "user_lark",
)
_SCHEMA_SQL = Path(__file__).with_name("schema.sql")

#: 索引是按哪一版规则建的（``indexing.indexer.INDEX_REV``）；对不上就要整库重算
META_INDEX_REV = "index_rev"
#: 没能收进索引的文件：JSON 数组，每项是 [路径, 原因]。索引器写，库健康页读
META_SKIPPED = "index_skipped"
#: 其中只是暂时读不了的（被别的程序占着、没有读权限）：JSON 数组，每项是路径。
#: 文件之后未必再变，能读了要自己补上，见 ``indexer.unread_is_back``
META_UNREAD = "index_unread"


def connect(db_path: Path | str) -> sqlite3.Connection:
    """打开（必要时创建）索引库。手动事务模式，便于整轮重建原子提交。"""
    path = Path(db_path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False：FastAPI 把同步依赖跑在线程池里，而生成器依赖的
    # 收尾（conn.close()）可能落在**另一条**线程上。每个请求各持一条连接，同一
    # 时刻只有一条线程在用它，所以放开这个检查是安全的；不放开则并发请求必炸。
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    """幂等建表，并给新库播下内置角色。

    schema 版本落后时**丢掉全部派生表重建**——索引是缓存，不是真相源，主树里
    重算一遍就有了。用户、会话、token、审计、角色映射一概不动，那些丢了没处找。
    调用方需要在此之后重跑一次 ``canon index``。
    """
    _migrate(conn)
    conn.executescript(_SCHEMA_SQL.read_text(encoding="utf-8"))
    set_meta(conn, "schema_version", str(SCHEMA_VERSION))
    from canon.identity.access import seed_role_scopes, seed_role_write_scopes, seed_roles

    seed_roles(conn)
    seed_role_scopes(conn)
    seed_role_write_scopes(conn)


def ensure_schema(conn: sqlite3.Connection) -> None:
    """**请求路径**上的建表检查：库已经是当前版本就什么都不做——一条只读查询。

    ``init_schema`` 每次都要写库（播角色、记版本号），所以要写锁。以前每个请求都跑它
    （还跑两遍），重建索引占着写锁的那段时间，连只读的页面都会等 5 秒然后报
    ``database is locked``；不忙的时候每个请求也白花约 7 毫秒。

    全新的库、版本落后的库（比如运行中被换成了一份旧备份）照样在这里走完整的
    ``init_schema``。进程启动时（``canon serve`` / ``bootstrap`` / 写回 worker / CLI）仍旧
    直接调 ``init_schema``——补内置角色这类收尾在那里做，不在每个请求上做。
    """
    try:
        current = get_meta(conn, "schema_version")
    except sqlite3.OperationalError:  # 全新的库：连 meta 表都还没有
        current = None
    if current != str(SCHEMA_VERSION):
        init_schema(conn)


def _migrate(conn: sqlite3.Connection) -> None:
    have = {
        r["name"]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    if "meta" not in have:
        return  # 全新库，没什么可迁的
    current = get_meta(conn, "schema_version")
    if current is None or int(current) >= SCHEMA_VERSION:
        return
    for table in _DERIVED_TABLES:
        if table in have:
            conn.execute(f"DROP TABLE IF EXISTS {table}")
    # 这些说的都是刚丢掉的派生表：表空了，版本号与问题清单不能还留着
    conn.execute(
        "DELETE FROM meta WHERE key IN "
        "('commit_sha', 'indexed_at', 'synonym_rev', 'synonym_issues', 'layout', 'layout_error', "
        f"'{META_INDEX_REV}', '{META_SKIPPED}', '{META_UNREAD}')"
    )


@contextmanager
def rebuild_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """整轮索引的事务边界。

    WAL 下写事务不阻塞读，提交前读者看到的仍是旧快照——索引失败时旧索引
    继续对外服务，绝不出现半新半旧的库。
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return default if row is None else row["value"]


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
