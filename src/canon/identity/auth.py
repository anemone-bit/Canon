"""密码、会话与 API token。

三条口径：

- 密码只存 argon2 哈希，明文永不落库、永不进日志；
- 会话 token 与 API token 只存 sha256，**明文只在签发那一刻返回一次**——
  库被读走也换不出一个可用的 token；
- 停号（``status = 'disabled'``）在**解析**这一层就拦住，不只是在登录时拦——
  否则停号前签发的会话还能继续用。
"""

from __future__ import annotations

import datetime
import hashlib
import secrets
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError

from canon.core.audit import CST, best_effort, now_iso

_hasher = PasswordHasher()
#: 整个进程同时最多算几个 argon2。算一次要 64 MiB（默认参数），端点又跑在 40 条线程的池子里：
#: 不设上限，一波没登录的请求就能让内存涨出 2 GB。多出来的排队等，一个也就几十毫秒。
_hashing = threading.BoundedSemaphore(4)

SESSION_DAYS = 14
TOKEN_BYTES = 32


@dataclass(frozen=True, slots=True)
class Principal:
    """认证结果：谁，什么角色，怎么认证进来的。"""

    username: str
    roles: tuple[str, ...]
    via: str  # session | api_token
    #: 只对 api_token 有意义：这枚 token 能不能写。网页会话能不能写
    #: 由 via 决定（见 identity/access.viewer_for_principal），这里恒 False。
    can_write: bool = False
    #: 通过 token 进来时的备注，署名用
    token_name: str | None = None


def hash_password(password: str) -> str:
    with _hashing:
        return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """``password_hash`` 传 ``None`` 是「没有可比的」（账号不存在、停用、没有密码）：照样算一次再回 False。
    算哈希和验哈希一样贵，不算就是秒回，掐表就能问出哪些用户名是真的。"""
    with _hashing:
        try:
            if password_hash is None:
                _hasher.hash(password)
                return False
            return _hasher.verify(password_hash, password)
        except (VerifyMismatchError, VerificationError, Exception):  # noqa: B014
            return False


def new_token() -> tuple[str, str]:
    """返回 (明文, sha256)。明文只在这里出现一次。"""
    plain = secrets.token_urlsafe(TOKEN_BYTES)
    return plain, token_hash(plain)


def token_hash(plain: str) -> str:
    return hashlib.sha256(plain.encode("utf-8")).hexdigest()


def _now(now: datetime.datetime | None = None) -> datetime.datetime:
    return now or datetime.datetime.now(CST)


def _roles(conn: sqlite3.Connection, username: str) -> tuple[str, ...]:
    return tuple(
        r["role"]
        for r in conn.execute(
            "SELECT role FROM user_role WHERE username = ? ORDER BY role", (username,)
        )
    )


def _active(conn: sqlite3.Connection, username: str) -> bool:
    row = conn.execute("SELECT status FROM user WHERE username = ?", (username,)).fetchone()
    return row is not None and row["status"] == "active"


# ── 会话 ─────────────────────────────────────────────────────────


def create_session(
    conn: sqlite3.Connection,
    username: str,
    *,
    days: int = SESSION_DAYS,
    now: datetime.datetime | None = None,
) -> str:
    """签发会话，返回明文 token（调用方种进 HttpOnly cookie）。"""
    if not _active(conn, username):
        raise PermissionError(f"{username} 不是可用账号")
    plain, digest = new_token()
    at = _now(now)
    conn.execute(
        "INSERT INTO session (token_hash, username, created_at, expires_at) VALUES (?,?,?,?)",
        (
            digest,
            username,
            at.isoformat(timespec="seconds"),
            (at + datetime.timedelta(days=days)).isoformat(timespec="seconds"),
        ),
    )
    return plain


def resolve_session(
    conn: sqlite3.Connection, plain: str, *, now: datetime.datetime | None = None
) -> Principal | None:
    """解析会话。过期、被撤销、账号停用一律返回 None。"""
    if not plain:
        return None
    row = conn.execute(
        "SELECT username, expires_at FROM session WHERE token_hash = ?", (token_hash(plain),)
    ).fetchone()
    if row is None:
        return None
    at = _now(now)
    try:
        expires = datetime.datetime.fromisoformat(row["expires_at"])
    except ValueError:
        return None
    if expires <= at:
        return None
    if not _active(conn, row["username"]):
        return None
    # 这里**只读**。以前每次解析都更新 ``session.last_seen``——那一列全项目没有任何地方读，
    # 换来的却是每个登录态请求都要写锁：重建索引那段时间整站 ``database is locked``。
    return Principal(row["username"], _roles(conn, row["username"]), "session")


def revoke_session(conn: sqlite3.Connection, plain: str) -> None:
    conn.execute("DELETE FROM session WHERE token_hash = ?", (token_hash(plain),))


def revoke_all_sessions(conn: sqlite3.Connection, username: str) -> None:
    conn.execute("DELETE FROM session WHERE username = ?", (username,))


# ── 试一次密码 ──────────────────────────────────


class TooManyAttempts(Exception):
    """窗口内的失败已到上限，这一次不验。"""


#: 护着下面两本失败账，以及「谁正在验」：（哪本账, 用户名）
_turn = threading.Condition()
_verifying: set[tuple[str, str]] = set()


def _attempt[T](
    book: str,
    username: str,
    verify: Callable[[], T | None],
    locked: Callable[[str], bool],
    note_failure: Callable[[str], None],
) -> T | None:
    """「看锁没锁 → 验 → 没过（``verify`` 回 ``None``）记一次失败」当一件事做：同一本账里同一个用户名排队，一次只验一个。

    分成几步各做各的，同一刻到的几十个请求都会看到「还没锁」，一波就能试几十个密码。
    排队，而不是先占名额、占满就拒：正在验的那几次可能都是对的，没人输错就不该有人被锁。
    """
    key = (book, username)
    with _turn:
        _turn.wait_for(lambda: key not in _verifying)
        if locked(username):
            raise TooManyAttempts
        _verifying.add(key)
    try:
        found = verify()
        if found is None:
            note_failure(username)
        return found
    finally:
        with _turn:
            _verifying.discard(key)
            _turn.notify_all()


# ── 自助改密的旧密码试错限流 ──
# 进程内存计数：服务是单进程的，没有跨进程一致性问题。
# 只按用户名计、不按 IP：内部库常整层 NAT，按 IP 会把一起办公的人锁在一起；
# 而被计数的只有「旧密码校验失败」这一种事件，锁的就是这个账号自己。
_PASSWORD_FAILURE_LIMIT = 5
_PASSWORD_FAILURE_WINDOW = datetime.timedelta(minutes=10)
_password_failures: dict[str, list[datetime.datetime]] = {}


def password_locked(username: str, *, now: datetime.datetime | None = None) -> bool:
    """窗口内失败是否已到上限。顺手把滑出窗口的旧记录清掉。"""
    at = _now(now)
    fresh = [t for t in _password_failures.get(username, ()) if at - t < _PASSWORD_FAILURE_WINDOW]
    _password_failures[username] = fresh
    return len(fresh) >= _PASSWORD_FAILURE_LIMIT


def note_password_failure(username: str, *, now: datetime.datetime | None = None) -> None:
    _password_failures.setdefault(username, []).append(_now(now))


def password_attempt[T](username: str, verify: Callable[[], T | None]) -> T | None:
    """已登录的人验自己的密码（自助改密、绑定 Lark）都走这里；锁住了抛 ``TooManyAttempts``。对了不清账，由调用方清。"""
    return _attempt("password", username, verify, password_locked, note_password_failure)


def clear_password_failures(username: str) -> None:
    with _turn:
        _password_failures.pop(username, None)


# ── 登录口的试错限流 ──────────────────────────────────
# 同一套规矩（5 次 / 10 分钟、进程内存、只按用户名计），单独一本账：登录输错不该把人
# 自助改密的额度也用掉。**不存在的用户名照样计、照样锁**——不然「锁没锁」就成了
# 「这个用户名存不存在」的探测信号。
_login_failures: dict[str, list[datetime.datetime]] = {}
#: 账本里最多留多少个用户名。超了先扫掉窗口外的；有人拿随机用户名灌也撑不大内存。
_LOGIN_FAILURE_NAMES = 10_000


def login_locked(username: str, *, now: datetime.datetime | None = None) -> bool:
    """这个用户名窗口内的登录失败是否已到上限。顺手把滑出窗口的旧记录清掉。"""
    at = _now(now)
    fresh = [t for t in _login_failures.get(username, ()) if at - t < _PASSWORD_FAILURE_WINDOW]
    if fresh:
        _login_failures[username] = fresh
    else:
        _login_failures.pop(username, None)
    return len(fresh) >= _PASSWORD_FAILURE_LIMIT


def note_login_failure(username: str, *, now: datetime.datetime | None = None) -> None:
    at = _now(now)
    with _turn:  # 扫账本时别的线程不能往里加减
        if len(_login_failures) >= _LOGIN_FAILURE_NAMES:
            for name in [
                n
                for n, times in _login_failures.items()
                if not any(at - t < _PASSWORD_FAILURE_WINDOW for t in times)
            ]:
                del _login_failures[name]
        _login_failures.setdefault(username, []).append(at)


def clear_login_failures(username: str) -> None:
    with _turn:
        _login_failures.pop(username, None)


def login_attempt[T](username: str, verify: Callable[[], T | None]) -> T | None:
    """登录口（与「改用老账号」）验密码都走这里；锁住了抛 ``TooManyAttempts``。对了不清账，由调用方清。"""
    return _attempt("login", username, verify, login_locked, note_login_failure)


def purge_expired_sessions(
    conn: sqlite3.Connection, *, now: datetime.datetime | None = None
) -> int:
    cur = conn.execute(
        "DELETE FROM session WHERE expires_at <= ?", (_now(now).isoformat(timespec="seconds"),)
    )
    return cur.rowcount


# ── API token（MCP 用） ────────────────────────────────────
#
# 每人自助签发，上限 MAX_API_TOKENS 个。上限只数**有效**的：吊销掉一个就腾出
# 一个位置，轮换不需要找管理员。上限落在这一层而不是 HTTP 层，是因为 CLI、
# 管理后台、自助页三条路都要受同一条规矩管——写在路由里就只管得住一条。


MAX_API_TOKENS = 5

# 「一键接入」那个球专用的槽位。名字是固定的，因为明文取不回来——想让人
# 重复点那个按钮而不把额度撑爆，只能认准一个槽位反复轮换：撤掉旧的、发一枚
# 新的，总数不变。这也是为什么它得有个一眼能认出来的名字：在 /tokens 页面上
# 看见它的人要知道这枚是按钮发的，不是自己手签的那几枚。
QUICKSTART_TOKEN_NAME = "一键接入"


class TokenLimit(RuntimeError):
    """已经攒了 MAX_API_TOKENS 个有效 token。吊销一个再签。"""


def count_api_tokens(conn: sqlite3.Connection, username: str) -> int:
    """该用户**有效**（未吊销）的 token 数。"""
    return int(
        conn.execute(
            "SELECT count(*) FROM api_token WHERE username = ? AND revoked = 0", (username,)
        ).fetchone()[0]
    )


def issue_api_token(
    conn: sqlite3.Connection,
    username: str,
    name: str = "",
    *,
    can_write: bool = False,
    now: datetime.datetime | None = None,
    limit: int | None = MAX_API_TOKENS,
) -> str:
    """签发一个 MCP token，返回明文——**只有这一次**能看到它。

    ``can_write`` 默认 False：要不要允许写，由调用方（自助页 / 一键接入 / 管理员代签 /
    CLI）先确认这个人确实有写权限，这一层不判。``limit=None`` 关掉上限，只给测试与运维脚本用。
    """
    if not _active(conn, username):
        raise PermissionError(f"{username} 不是可用账号")
    if limit is not None and count_api_tokens(conn, username) >= limit:
        raise TokenLimit(f"最多只能有 {limit} 个有效 token，先吊销一个再签发")
    plain, digest = new_token()
    conn.execute(
        "INSERT INTO api_token (token_hash, username, name, created_at, can_write) "
        "VALUES (?,?,?,?,?)",
        (digest, username, name, now_iso(now), int(bool(can_write))),
    )
    return plain


#: ``api_token.last_used`` 多久才重记一次。token 页上它只是「最近用过没有」，精确到分钟足够；
#: 每个请求都记就是每个请求都要写锁（MCP 一次对话几十个请求）。
LAST_USED_EVERY = datetime.timedelta(seconds=60)


def _touch_last_used(
    conn: sqlite3.Connection, digest: str, recorded: str | None, now: datetime.datetime | None
) -> None:
    """记一笔「刚用过」。离上一笔不到 ``LAST_USED_EVERY`` 不记；库正忙写不进去也不记。

    认证本身是只读的事，不能因为这一笔流水写不进去（重建索引正占着写锁）就让请求失败，也不能为它等满
    连接默认的 5 秒——``best_effort`` 很快放弃，时间下次再记。只吞「库忙」这一类，别的错照抛。
    """
    at = _now(now)
    if recorded:
        try:
            last = datetime.datetime.fromisoformat(recorded)
        except ValueError:
            last = None
        if last is not None:
            if last.tzinfo is None:
                last = last.replace(tzinfo=at.tzinfo)
            if at - last < LAST_USED_EVERY:
                return
    best_effort(
        conn,
        lambda: conn.execute(
            "UPDATE api_token SET last_used = ? WHERE token_hash = ?", (now_iso(now), digest)
        ),
    )


def resolve_api_token(
    conn: sqlite3.Connection, plain: str, *, now: datetime.datetime | None = None
) -> Principal | None:
    if not plain:
        return None
    digest = token_hash(plain)
    row = conn.execute(
        "SELECT username, revoked, name, can_write, last_used FROM api_token WHERE token_hash = ?",
        (digest,),
    ).fetchone()
    if row is None or row["revoked"]:
        return None
    if not _active(conn, row["username"]):
        return None
    _touch_last_used(conn, digest, row["last_used"], now)
    return Principal(
        row["username"],
        _roles(conn, row["username"]),
        "api_token",
        can_write=bool(row["can_write"]),
        token_name=row["name"] or None,
    )


def revoke_api_token(
    conn: sqlite3.Connection, digest: str, *, username: str | None = None
) -> bool:
    """吊销。返回是否真的动到了一行。

    ``username`` 给自助入口用：SQL 里就把范围收到本人名下，**别人的 token
    连"存在与否"都问不出来**（路由据此回 404）。行不删，只置 revoked——
    删掉就没法回答"这个 hash 曾经签发过吗"，而吊销本身是要留痕的。
    """
    if username is None:
        cur = conn.execute("UPDATE api_token SET revoked = 1 WHERE token_hash = ?", (digest,))
    else:
        cur = conn.execute(
            "UPDATE api_token SET revoked = 1 WHERE token_hash = ? AND username = ? "
            "AND revoked = 0",
            (digest, username),
        )
    return cur.rowcount > 0


def list_api_tokens(
    conn: sqlite3.Connection, username: str, *, include_revoked: bool = False
) -> list[sqlite3.Row]:
    """默认只列**有效**的。吊销掉的 token 已经什么都不是了，摆在列表里只会
    让人分不清哪个还在用；要翻旧账去看审计流水（``token_revoke``）。"""
    where = "WHERE username = ?" if include_revoked else "WHERE username = ? AND revoked = 0"
    return conn.execute(
        "SELECT token_hash, name, created_at, last_used, revoked, can_write FROM api_token "
        f"{where} ORDER BY created_at DESC",
        (username,),
    ).fetchall()
