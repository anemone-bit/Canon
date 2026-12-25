"""用户管理（repository 层，不碰 HTTP）。

管理员建号，无自助注册、无邮箱验证、无找回密码——密码只能由
管理员重置，重置即撤销该用户全部会话。
"""

from __future__ import annotations

import datetime
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from canon.core.audit import now_iso
from canon.identity.auth import hash_password, revoke_all_sessions


#: 「没有密码」的标记值（Lark 自助开通的账号）：不是合法的 argon2 哈希，所以任何口令都验不过。
NO_PASSWORD = "!lark"


class UserExists(ValueError):
    pass


class UnknownUser(KeyError):
    pass


@dataclass(frozen=True, slots=True)
class User:
    username: str
    display_name: str
    status: str
    roles: tuple[str, ...]
    created_by: str | None
    created_at: str

    @property
    def is_admin(self) -> bool:
        return "admin" in self.roles

    def as_dict(self) -> dict[str, object]:
        return {
            "username": self.username,
            "display_name": self.display_name,
            "status": self.status,
            "roles": list(self.roles),
            "created_by": self.created_by,
            "created_at": self.created_at,
        }


def _roles(conn: sqlite3.Connection, username: str) -> tuple[str, ...]:
    return tuple(
        r["role"]
        for r in conn.execute(
            "SELECT role FROM user_role WHERE username = ? ORDER BY role", (username,)
        )
    )


def _row_to_user(conn: sqlite3.Connection, row: sqlite3.Row) -> User:
    return User(
        username=row["username"],
        display_name=row["display_name"],
        status=row["status"],
        roles=_roles(conn, row["username"]),
        created_by=row["created_by"],
        created_at=row["created_at"],
    )


def create_user(
    conn: sqlite3.Connection,
    username: str,
    password: str | None,
    *,
    roles: Sequence[str] = (),
    display_name: str = "",
    created_by: str | None = None,
    now: datetime.datetime | None = None,
) -> User:
    """建号。``password`` 为 ``None`` 时建「没有密码」的账号（存 ``NO_PASSWORD``，不哈希）。"""
    from canon.larkbot.store import SIGN_PREFIX

    username = username.strip()
    if not username:
        raise ValueError("username 不能为空")
    if username.lower().startswith(SIGN_PREFIX):
        raise ValueError(f"用户名不能以 {SIGN_PREFIX} 开头（这个前缀留给机器人）")
    if get_user(conn, username) is not None:
        raise UserExists(username)
    _known_roles(conn, roles)  # 先查再建：连接是自动提交的，建完号才发现角色拼错，会留下一个没人知道密码的账号
    conn.execute(
        "INSERT INTO user (username, display_name, password_hash, status, created_by, created_at) "
        "VALUES (?,?,?,'active',?,?)",
        (
            username,
            display_name or username,
            NO_PASSWORD if password is None else hash_password(password),
            created_by,
            now_iso(now),
        ),
    )
    set_roles(conn, username, roles)
    user = get_user(conn, username)
    assert user is not None
    return user


def get_user(conn: sqlite3.Connection, username: str) -> User | None:
    row = conn.execute("SELECT * FROM user WHERE username = ?", (username,)).fetchone()
    return None if row is None else _row_to_user(conn, row)


def has_password(conn: sqlite3.Connection, username: str) -> bool:
    """账号有没有密码（Lark 自助开通、还没设过密码的是没有）。账号不存在按没有算。"""
    row = conn.execute("SELECT password_hash FROM user WHERE username = ?", (username,)).fetchone()
    return row is not None and row["password_hash"] != NO_PASSWORD


def list_users(conn: sqlite3.Connection) -> list[User]:
    return [
        _row_to_user(conn, r)
        for r in conn.execute("SELECT * FROM user ORDER BY username")
    ]


def _known_roles(conn: sqlite3.Connection, roles: Sequence[str]) -> list[str]:
    """去掉空白的角色名；有 ``role`` 表里没有的就抛 ``UnknownRole``。

    拼错一个字既不会报错也不会生效，那种「明明给了权限却看不见」的问题最难查。
    """
    from canon.identity.access import UnknownRole, role_names

    wanted = [r.strip() for r in roles if r and r.strip()]
    unknown = set(wanted) - set(role_names(conn))
    if unknown:
        raise UnknownRole(", ".join(sorted(unknown)))
    return wanted


def set_roles(conn: sqlite3.Connection, username: str, roles: Sequence[str]) -> None:
    """覆盖式设置角色。只认 ``role`` 表里存在的，见 ``_known_roles``。"""
    if get_user(conn, username) is None:
        raise UnknownUser(username)
    wanted = _known_roles(conn, roles)
    conn.execute("DELETE FROM user_role WHERE username = ?", (username,))
    conn.executemany(
        "INSERT OR IGNORE INTO user_role (username, role) VALUES (?, ?)",
        [(username, r) for r in wanted],
    )


def set_status(conn: sqlite3.Connection, username: str, status: str) -> None:
    if status not in ("active", "disabled"):
        raise ValueError(status)
    if get_user(conn, username) is None:
        raise UnknownUser(username)
    conn.execute("UPDATE user SET status = ? WHERE username = ?", (status, username))
    if status == "disabled":
        # 停号必须立刻断掉在用会话，否则「停号」只挡住下次登录。
        revoke_all_sessions(conn, username)
        conn.execute("UPDATE api_token SET revoked = 1 WHERE username = ?", (username,))


def set_password(
    conn: sqlite3.Connection,
    username: str,
    password: str,
    *,
    keep_session_hash: str | None = None,
) -> int:
    """覆盖密码，返回被踢下线的会话数。

    改密即踢下线——否则被盗用的旧会话在改密后依然有效。唯一的例外是**自助改密**
    ：调用方传入当前会话的哈希，只有它
    留下，其余照踢——刚验过旧密码的人不该被自己顶下线。
    """
    if get_user(conn, username) is None:
        raise UnknownUser(username)
    conn.execute(
        "UPDATE user SET password_hash = ? WHERE username = ?",
        (hash_password(password), username),
    )
    if keep_session_hash is None:
        cur = conn.execute("DELETE FROM session WHERE username = ?", (username,))
    else:
        cur = conn.execute(
            "DELETE FROM session WHERE username = ? AND token_hash != ?",
            (username, keep_session_hash),
        )
    return cur.rowcount


#: 密码长度口径。前端 lib/passwords.ts 镜像同一套。
PASSWORD_MIN = 10
PASSWORD_MAX = 256


def password_problem(new_password: str, *, old_password: str, username: str) -> str | None:
    """新密码不合规则的原因；合规返回 None。不检查旧密码对不对（那是调用方的事）。"""
    if not (PASSWORD_MIN <= len(new_password) <= PASSWORD_MAX):
        return f"新密码长度要在 {PASSWORD_MIN}–{PASSWORD_MAX} 个字符之间"
    if new_password == username:
        return "新密码不能和用户名一样"
    if new_password == old_password:
        return "新密码不能和旧密码一样"
    return None


def delete_user(conn: sqlite3.Connection, username: str) -> None:
    conn.execute("DELETE FROM user WHERE username = ?", (username,))


def authenticate(conn: sqlite3.Connection, username: str, password: str) -> User | None:
    """校验用户名密码。停号、不存在、错密码一律返回 None（对外同一句提示）。"""
    from canon.identity.auth import verify_password

    row = conn.execute("SELECT * FROM user WHERE username = ?", (username,)).fetchone()
    usable = row is not None and row["status"] == "active" and row["password_hash"] != NO_PASSWORD
    if not verify_password(row["password_hash"] if usable else None, password):
        return None
    return _row_to_user(conn, row)
