"""账号与 Lark 身份的绑定（``user_lark`` 表的读写）。

规矩：

- **两头各只许一条**：一个账号至多绑一个 Lark，一个 Lark（union_id）至多绑一个账号。靠表的主键 / UNIQUE 约束兜住并发——
  先查再写挡不住两个请求同时来，所以 ``bind`` / ``move`` 直接写、撞了约束再回头看是哪一头，换成 ``AlreadyBound``。
- **本模块不记审计、不管事务**：谁绑的、怎么绑的由调用方（登录逻辑层）记审计，并把绑定与账号的改动放进同一个事务。
- ``union_id`` 只在库里和这一层用，不进日志、不回前端。
- 会写库的函数都收 ``now=None``。
"""

from __future__ import annotations

import datetime
import sqlite3
from dataclasses import dataclass

from canon.core.audit import now_iso
from canon.identity.users import NO_PASSWORD

#: ``user_lark.bound_how`` 的全部取值（与 schema.sql 里的 CHECK 一致）
HOWS = ("login", "session", "provision", "move")

_COLUMNS = "username, union_id, tenant_key, lark_name, bound_how, bound_at"


@dataclass(frozen=True, slots=True)
class Binding:
    username: str
    union_id: str
    tenant_key: str
    lark_name: str
    how: str
    bound_at: str


class AlreadyBound(Exception):
    """绑不上：``side`` 是 ``"user"``（这个账号已经绑了别的 Lark）或 ``"union"``（这个 Lark 已经绑了别的账号）。"""

    def __init__(self, side: str) -> None:
        super().__init__(side)
        self.side = side


def _row(row: sqlite3.Row | None) -> Binding | None:
    if row is None:
        return None
    return Binding(
        username=row["username"],
        union_id=row["union_id"],
        tenant_key=row["tenant_key"],
        lark_name=row["lark_name"],
        how=row["bound_how"],
        bound_at=row["bound_at"],
    )


def binding_for_user(conn: sqlite3.Connection, username: str) -> Binding | None:
    return _row(conn.execute(f"SELECT {_COLUMNS} FROM user_lark WHERE username = ?", (username,)).fetchone())


def binding_for_union(conn: sqlite3.Connection, union_id: str) -> Binding | None:
    return _row(conn.execute(f"SELECT {_COLUMNS} FROM user_lark WHERE union_id = ?", (union_id,)).fetchone())


def bind(
    conn: sqlite3.Connection,
    username: str,
    union_id: str,
    *,
    tenant_key: str = "",
    lark_name: str = "",
    how: str,
    now: datetime.datetime | None = None,
) -> Binding:
    """把账号绑到 Lark 身份上。两头任一已有绑定 → ``AlreadyBound``（账号那头优先报）。"""
    if how not in HOWS:
        raise ValueError(f"绑定方式不认识：{how}")
    try:
        conn.execute(
            f"INSERT INTO user_lark ({_COLUMNS}) VALUES (?,?,?,?,?,?)",
            (username, union_id, tenant_key, lark_name, how, now_iso(now)),
        )
    except sqlite3.IntegrityError:
        if binding_for_user(conn, username) is not None:
            raise AlreadyBound("user") from None
        if binding_for_union(conn, union_id) is not None:
            raise AlreadyBound("union") from None
        raise  # 既不是账号已绑也不是 Lark 已绑（比如账号不存在的外键失败）：别伪装成 AlreadyBound
    binding = binding_for_user(conn, username)
    assert binding is not None
    return binding


def unbind(conn: sqlite3.Connection, username: str) -> Binding | None:
    """解绑，返回被删掉的那一条；本来就没绑返回 ``None``。"""
    binding = binding_for_user(conn, username)
    if binding is not None:
        conn.execute("DELETE FROM user_lark WHERE username = ?", (username,))
    return binding


def move(
    conn: sqlite3.Connection,
    from_user: str,
    to_user: str,
    *,
    now: datetime.datetime | None = None,
) -> Binding:
    """把 ``from_user`` 的绑定原样挪给 ``to_user``（union_id、租户、Lark 名都留着），``how`` 记 ``move``、时间刷新。

    ``from_user`` 没有绑定 → ``LookupError``；``to_user`` 已有绑定（含挪给自己）→ ``AlreadyBound("user")``。
    """
    if binding_for_user(conn, from_user) is None:
        raise LookupError(from_user)
    if from_user == to_user:
        raise AlreadyBound("user")
    try:
        conn.execute(
            "UPDATE user_lark SET username = ?, bound_how = 'move', bound_at = ? WHERE username = ?",
            (to_user, now_iso(now), from_user),
        )
    except sqlite3.IntegrityError:
        if binding_for_user(conn, to_user) is not None:
            raise AlreadyBound("user") from None
        raise  # 目标账号不存在等其它约束失败
    binding = binding_for_user(conn, to_user)
    assert binding is not None
    return binding


def passwordless_count(conn: sqlite3.Connection) -> int:
    """在用、且没有密码（只能靠 Lark 登录）的账号数。"""
    return conn.execute(
        "SELECT count(*) FROM user WHERE status = 'active' AND password_hash = ?", (NO_PASSWORD,)
    ).fetchone()[0]
