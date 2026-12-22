"""用 Lark / 飞书账号登录本站。

配置这一半：系统设置第六组「Lark 登录」（``appconfig`` 的 ``lark_login``）读出来是什么样（``LoginConfig``）、
现在算不算生效（``login_state``）、该登记给 Lark 应用的回调地址（``callback_url``）。

**生效条件只有 ``login_state`` 这一处说了算**：开关开、App ID 有、Secret 读得出来、``CANON_PUBLIC_URL`` 有，
四条都满足才算。登录页、``/api/auth/*``、设置卡片、启动日志都只认它的结论；缺什么也由它逐条给出。
App Secret 只在 ``LoginConfig`` 里，**repr 不印**；任何日志、审计、接口返回里都不该出现它。

登录逻辑这一半（不碰 HTTP、不碰 Lark）：「发起」与「待绑定」两张进程内存表（``FLOWS`` / ``PENDINGS``）、
回跳地址的校验（``safe_next`` / ``with_param``）、用户名怎么起、回调里的判定表（``decide``）、自助开通（``provision``）、
绑定（``bind_pending``）、改用老账号（``move_to``）、解绑（``unbind``）。会写库的函数各自在一个事务里完成，并在同一个事务里记审计
（``larkbind`` 不记审计）；审计里不记邮箱，union_id 只记前 8 位。
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Generic, Literal, TypeVar
from urllib.parse import quote

from canon.core import appconfig, audit
from canon.core.config import Settings
from canon.identity import access, larkbind, users
from canon.identity.lark_oauth import LarkUser

#: 授权页的域名（人在这里点「授权」）；开放接口的域名用 ``appconfig.PLATFORMS``
ACCOUNTS: dict[str, str] = {"lark": "https://accounts.larksuite.com", "feishu": "https://accounts.feishu.cn"}

_CALLBACK_PATH = "/api/auth/lark/callback"


@dataclass(frozen=True, slots=True)
class LoginConfig:
    """生效中的 Lark 登录配置。**带明文 App Secret**，只在服务端内部流转。"""

    platform: str
    app_id: str
    app_secret: str = field(repr=False)
    tenant_key: str
    self_provision: bool
    provision_roles: tuple[str, ...]
    read_email: bool


@dataclass(frozen=True, slots=True)
class LoginState:
    """Lark 登录现在的样子：``effective`` 才算生效，这时 ``config`` 有值；没生效、开关又开着，``missing`` 逐条说缺什么。"""

    effective: bool
    missing: tuple[str, ...]
    config: LoginConfig | None


_OFF = LoginState(False, (), None)


def callback_url(base: Settings) -> str | None:
    """要登记到 Lark 应用「重定向 URL」里的回调地址；没配对外地址（``public_url``）就没有。"""
    public_url = getattr(base, "public_url", "")
    return f"{public_url}{_CALLBACK_PATH}" if public_url else None


def login_state(conn: sqlite3.Connection, base: Settings) -> LoginState:
    """开关关 → ``(False, (), None)``；开着时按顺序收集缺项，没缺项才生效并带上配置。

    **不抛**（与 ``appconfig.effective`` 同口径）：这一组的行坏了、Secret 解不开，都只是「缺 App Secret」。
    ``base`` 是环境变量那份 ``Settings``（``app.state.settings``），后台设置由这里自己叠。
    """
    if not isinstance(base, Settings):
        return _OFF
    state = appconfig.resolve(conn, base)["lark_login"]
    values = state.values
    if not values["enabled"]:
        return _OFF
    secret = state.secrets.get("app_secret", "")
    missing: list[str] = []
    if not values["app_id"]:
        missing.append("App ID")
    if state.state != "ok" or not secret:
        missing.append("App Secret")
    if not base.public_url:
        missing.append("对外地址（CANON_PUBLIC_URL）")
    if missing:
        return LoginState(False, tuple(missing), None)
    config = LoginConfig(
        platform=values["platform"],
        app_id=values["app_id"],
        app_secret=secret,
        tenant_key=values["tenant_key"],
        self_provision=values["self_provision"],
        provision_roles=tuple(values["provision_roles"]),
        read_email=values["read_email"],
    )
    return LoginState(True, (), config)


# ── 内存表：「发起」与「待绑定」 ─────────────────────────
#: 发起、待绑定记录的存活秒数（cookie 也是 10 分钟）
TTL_SECONDS = 600
#: 每张内存表最多留多少条；满了先丢最旧的
STORE_CAP = 1000

_T = TypeVar("_T")


class TtlStore(Generic[_T]):
    """进程内存里的口令表：``put`` 给一个随机口令，``take`` 取出即删，到点自动过期，满了丢最旧的。

    只放在内存里——服务重启就丢，人重新点一次登录即可。口令是 ``secrets.token_urlsafe(32)``，只经 cookie 往返。
    线程安全（一把锁）：路由跑在线程池里。``clock`` 可注入，测试用假时钟。
    """

    def __init__(
        self, ttl: float = TTL_SECONDS, cap: int = STORE_CAP, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._ttl = ttl
        self._cap = cap
        self._clock = clock
        self._items: OrderedDict[str, tuple[float, _T]] = OrderedDict()
        self._lock = threading.Lock()

    def _expire(self, now: float) -> None:
        """丢掉已过期的。口令按放入先后排队、存活时间都一样，过期的一定在队头。"""
        while self._items:
            token, (deadline, _) = next(iter(self._items.items()))
            if deadline > now:
                break
            del self._items[token]

    def put(self, value: _T) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            now = self._clock()
            self._expire(now)
            while self._items and len(self._items) >= self._cap:
                self._items.popitem(last=False)
            self._items[token] = (now + self._ttl, value)
        return token

    def peek(self, token: str) -> _T | None:
        """看一眼，不取走；没有或已过期返回 ``None``。"""
        with self._lock:
            self._expire(self._clock())
            entry = self._items.get(token)
            return None if entry is None else entry[1]

    def take(self, token: str) -> _T | None:
        """取出并删掉；没有或已过期返回 ``None``。同一个口令只能取到一次。"""
        with self._lock:
            self._expire(self._clock())
            entry = self._items.pop(token, None)
            return None if entry is None else entry[1]

    def drop(self, token: str) -> None:
        with self._lock:
            self._items.pop(token, None)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def __len__(self) -> int:
        with self._lock:
            self._expire(self._clock())
            return len(self._items)

    def __bool__(self) -> bool:
        """空表也是真：``if store:`` / ``store or default`` 不会因为表里暂时没东西就绕开它。"""
        return True


@dataclass(frozen=True, slots=True)
class Flow:
    """一次「发起」：去 Lark 授权之前记下的 ``state``、PKCE 的 verifier 与要回的站内地址。"""

    state: str
    verifier: str = field(repr=False)
    next: str


@dataclass(frozen=True, slots=True)
class Pending:
    """「待绑定」：Lark 那边认得是谁了，但还没有对应的知识库账号。``clash`` 是撞上的、没绑定的老账号名。

    ``union_id`` 不进 repr（日志、异常回溯里不该有）。邮箱、英文名只用来在回调里判定与起名，不存进来：
    这条记录在内存里留 10 分钟，之后没人读它们。
    """

    union_id: str = field(repr=False)
    tenant_key: str
    name: str
    clash: str | None
    next: str


FLOWS: TtlStore[Flow] = TtlStore()
PENDINGS: TtlStore[Pending] = TtlStore()


# ── 回跳地址 ────────────────────────────────────────────────────────────

_NEXT_MAX = 512


def safe_next(raw: object) -> str:
    """登录后要回的站内路径。不合格一律当 ``/``。

    只收：字符串、单个 ``/`` 开头、不含 ``//`` 与反斜杠（协议相对网址、``/\\`` 这类被浏览器当 ``//`` 的写法）、
    不含 ASCII 控制字符、不是 ``/api…`` 或 ``/login…``（登录页自己、接口都不是登录后该去的地方）、不超过 512 个字符。
    """
    if not isinstance(raw, str) or len(raw) > _NEXT_MAX or not raw.startswith("/"):
        return "/"
    if "//" in raw or "\\" in raw:
        return "/"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        return "/"
    if raw.startswith(("/api", "/login")):
        return "/"
    return raw


def with_param(path: str, key: str, value: str) -> str:
    """往站内路径上加一个查询参数：已有 ``?`` 用 ``&``，``#`` 片段留在最后。键和值按网址规矩编码。"""
    base, hash_mark, fragment = path.partition("#")
    pair = f"{quote(key, safe='')}={quote(value, safe='')}"
    if base.endswith(("?", "&")):
        joiner = ""
    elif "?" in base:
        joiner = "&"
    else:
        joiner = "?"
    return f"{base}{joiner}{pair}{hash_mark}{fragment}"


# ── 用户名 ────────────────────────────────────
#: 自助开通起名时不许用的名字（有的是系统账号，有的会和审计里的 ``lark`` 混）
RESERVED_USERNAMES = frozenset({"admin", "root", "system", "cli", "lark", "feishu", "anonymous"})
#: 建号时的 ``created_by``：``lark`` 是保留名，不会和真人混
CREATED_BY = "lark"

_USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]*")
_NOT_USERNAME_CHARS = re.compile(r"[^a-z0-9._-]")
_USERNAME_MAX = 32


def normalize_username(raw: str) -> str:
    """转小写、去掉 ``[a-z0-9._-]`` 以外的字符、去掉开头的非字母数字、截到 32 个字符。可能返回空串。"""
    name = _NOT_USERNAME_CHARS.sub("", raw.lower()).lstrip("._-")
    return name[:_USERNAME_MAX]


def username_ok(name: str) -> bool:
    """2–32 个字符、只含小写字母数字与 ``._-``、字母或数字开头、不以 ``bot`` 开头、不是保留名。"""
    return (
        2 <= len(name) <= _USERNAME_MAX
        and _USERNAME.fullmatch(name) is not None
        and not name.startswith("bot")
        and name not in RESERVED_USERNAMES
    )


def first_candidate(user: LarkUser, *, read_email: bool) -> str | None:
    """候选用户名：先看邮箱 ``@`` 前面那段（只在 ``read_email`` 时），再看英文名（只含 ASCII 才用，空白换成 ``.``）。

    每一级都先归一再看合不合规，不合规就往下一级；都不行返回 ``None``（调用方改用 ``lark-`` 加随机串）。
    """
    raws: list[str] = []
    if read_email and "@" in user.email:
        raws.append(user.email.split("@", 1)[0])
    if user.en_name.isascii():
        raws.append(".".join(user.en_name.split()))
    for raw in raws:
        name = normalize_username(raw)
        if username_ok(name):
            return name
    return None


def _taken(conn: sqlite3.Connection, username: str) -> bool:
    """这个名字有人用了吗——**不分大小写**：管理员建的号可以带大写（``Henry.Ford``），候选名一律小写，
    分大小写比的话 ``henry.ford`` 会和 ``Henry.Ford`` 并存，两个号长得一样。"""
    return conn.execute("SELECT 1 FROM user WHERE lower(username) = ?", (username.lower(),)).fetchone() is not None


def _variants(conn: sqlite3.Connection, username: str) -> list[str]:
    """库里与 ``username`` 只差大小写的账号的**原名**；和 ``username`` 一字不差的排最前。"""
    rows = conn.execute(
        "SELECT username FROM user WHERE lower(username) = ? ORDER BY username = ? DESC, username",
        (username.lower(), username),
    ).fetchall()
    return [r["username"] for r in rows]


def generated_username(conn: sqlite3.Connection, union_id: str) -> str:
    """``lark-`` 加由 union_id 算出的固定串（小写字母与 2–7）：先取 6 位，被占就 8 位、10 位……

    加到 26 位（用户名上限 32）还被占就抛 ``RuntimeError``——除非有人专门占了这十一个名字，碰不到。
    """
    digits = base64.b32encode(hashlib.sha256(union_id.encode("utf-8")).digest()).decode("ascii").rstrip("=").lower()
    for length in range(6, 28, 2):
        name = f"lark-{digits[:length]}"
        if not _taken(conn, name):
            return name
    raise RuntimeError("生成用户名时 6 到 26 位的名字全被占了")


def suffixed_username(conn: sqlite3.Connection, base_name: str | None, union_id: str) -> str:
    """``base_name`` 非空时依次试 ``-2`` … ``-9``（加后缀后仍要合规、没人用）；都不行或没有 ``base_name`` 就用生成名。

    ``base_name`` 先转小写：待绑定记的撞名可能是老账号的原名（``Henry.Ford``），开出来的新号仍要是合规的小写名。
    """
    if base_name:
        for n in range(2, 10):
            name = f"{base_name.lower()}-{n}"
            if username_ok(name) and not _taken(conn, name):
                return name
    return generated_username(conn, union_id)


def usable_roles(conn: sqlite3.Connection, cfg: LoginConfig) -> tuple[str, ...]:
    """配置里的默认角色，去掉 ``admin`` 与已经不存在的（顺序保留、去重）。

    ``login_state`` 读回来的角色**没有**重新校验过——保存之后角色可能被删，所以每次开通前都要在这里再筛一遍。
    """
    known = set(access.role_names(conn))
    kept: list[str] = []
    for role in cfg.provision_roles:
        if role != access.ADMIN_ROLE and role in known and role not in kept:
            kept.append(role)
    return tuple(kept)


# ── 事务 ────────────────────────────────────────────────────────────────


@contextmanager
def _atomic(conn: sqlite3.Connection) -> Iterator[None]:
    """里面写的几笔要么全在、要么全不在。

    调用方没开事务就自己开一个（``BEGIN IMMEDIATE``，照 ``appconfig._own_transaction``）：出了异常回滚、没出就提交。
    调用方已经开了的，用一个保存点：失败时只撤销这一段自己写的，不碰调用方先前写的；成功也不替它提交。
    """
    if conn.in_transaction:
        conn.execute("SAVEPOINT lark_login")
        try:
            yield
        except BaseException:
            conn.execute("ROLLBACK TO lark_login")
            conn.execute("RELEASE lark_login")
            raise
        conn.execute("RELEASE lark_login")
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


# ── 判定 ────────────────────────────────────────────────────
@dataclass(frozen=True, slots=True)
class Outcome:
    """回调里按 union_id 查完之后该怎么办。

    - ``login``：绑在一个在用的账号上，没有会话 → 登录为 ``username``；
    - ``provisioned``：刚自助开通出 ``username``（已绑定）→ 登录；
    - ``pending``：记「待绑定」。``clash`` 是撞上的没绑定老账号；``can_provision`` 为真才给「用别的用户名开通」；
      ``reason == "roles_missing"`` 是默认角色全失效；
    - ``already`` / ``taken``：已登录的人从侧栏来绑，绑的就是自己 / 已经绑了别的账号（``taken`` 不说是谁）；
    - ``no_access``：租户不符（``reason="tenant"``）或绑定的账号已停用（``reason="disabled"``），对外同一句话。
    """

    kind: Literal["login", "provisioned", "pending", "already", "taken", "no_access"]
    username: str | None = None
    clash: str | None = None
    can_provision: bool = False
    reason: str = ""


class ProvisionRefused(Exception):
    """开通被拒：``reason`` 是 ``roles_missing``（默认角色全失效）、``already_bound``（这个 Lark 已经绑了账号）、
    ``username_taken``（这个名字刚被人用了）。拒绝时这一次写的东西全部回滚。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


#: 起好的名字在建号前被别人抢了时，最多重新判几次
_PROVISION_ATTEMPTS = 3


def _bound_outcome(conn: sqlite3.Connection, binding: larkbind.Binding, session_user: str | None) -> Outcome:
    """union_id 已经绑在 ``binding.username`` 上时的判定。"""
    row = conn.execute("SELECT status FROM user WHERE username = ?", (binding.username,)).fetchone()
    if row is None or row["status"] != "active":
        return Outcome("no_access", reason="disabled") if session_user is None else Outcome("taken")
    if session_user is None:
        return Outcome("login", binding.username)
    if session_user == binding.username:
        return Outcome("already", binding.username)
    return Outcome("taken")


def decide(
    conn: sqlite3.Connection,
    cfg: LoginConfig,
    user: LarkUser,
    *,
    session_user: str | None,
    now: datetime.datetime | None = None,
) -> Outcome:
    """判定表。``session_user`` 是这次请求带的有效网页会话的账号（没有就 ``None``）。

    只有「没绑、没会话、开着自助开通、默认角色还在、起的名字没撞上没绑定的老账号」这一格会写库（建号并绑定），
    其余格子都只读。**有会话也绝不直接绑**：绑定要密码，走 ``bind_pending``。
    """
    if cfg.tenant_key and cfg.tenant_key != user.tenant_key:
        return Outcome("no_access", reason="tenant")
    binding = larkbind.binding_for_union(conn, user.union_id)
    if binding is not None:
        return _bound_outcome(conn, binding, session_user)
    if session_user is not None or not cfg.self_provision:
        return Outcome("pending")
    for _ in range(_PROVISION_ATTEMPTS):
        if not usable_roles(conn, cfg):
            return Outcome("pending", reason="roles_missing")
        candidate = first_candidate(user, read_email=cfg.read_email)
        if candidate is None:
            name = generated_username(conn, user.union_id)
        else:
            # 撞名按不分大小写算；``clash`` 给**已有账号的原名**（登录页拿它预填，用户要输的就是这个名字的密码）
            existing = _variants(conn, candidate)
            unbound = next((v for v in existing if larkbind.binding_for_user(conn, v) is None), None)
            if unbound is not None:
                return Outcome("pending", clash=unbound, can_provision=True)  # 多半是同一个人：先问
            # 都绑了别的 Lark：不是同一个人，换名；没人占就用候选名本身
            name = suffixed_username(conn, candidate, user.union_id) if existing else candidate
        try:
            return Outcome("provisioned", provision(conn, cfg, user, name, now=now))
        except ProvisionRefused as refused:
            if refused.reason == "roles_missing":
                return Outcome("pending", reason="roles_missing")
            # 并发：别的请求刚给这个 Lark 开了号（撞绑定，或者它抢先用掉了同一个候选名）→ 按「已绑定」处理
            binding = larkbind.binding_for_union(conn, user.union_id)
            if binding is not None:
                return _bound_outcome(conn, binding, None)
            # 没人绑上：名字在判定与建号之间被别的号占了，回头重判一遍
    return Outcome("pending", reason="username_taken")


# ── 开通、绑定、改用老账号 ──────────────────────────────────────────────


def provision(
    conn: sqlite3.Connection,
    cfg: LoginConfig,
    user: LarkUser | Pending,
    username: str,
    *,
    now: datetime.datetime | None = None,
) -> str:
    """自助开通：一个事务里建无密码账号（角色取 ``usable_roles``、``created_by="lark"``）、绑定、记审计，返回用户名。

    拒绝（``ProvisionRefused``）时这一次写的全部回滚，不留半个账号。
    """
    roles = usable_roles(conn, cfg)
    if not roles:
        raise ProvisionRefused("roles_missing")
    with _atomic(conn):
        if _taken(conn, username):  # 不分大小写：主键只防一字不差的重名
            raise ProvisionRefused("username_taken")
        try:
            users.create_user(
                conn, username, None, roles=roles, display_name=user.name or username, created_by=CREATED_BY, now=now
            )
        except (users.UserExists, sqlite3.IntegrityError):
            raise ProvisionRefused("username_taken") from None
        except access.UnknownRole:
            raise ProvisionRefused("roles_missing") from None
        try:
            larkbind.bind(
                conn, username, user.union_id, tenant_key=user.tenant_key, lark_name=user.name, how="provision", now=now
            )
        except larkbind.AlreadyBound:
            raise ProvisionRefused("already_bound") from None
        audit.record(
            conn,
            actor=username,
            action="user_create",
            detail={"username": username, "roles": list(roles), "via": "lark_provision"},
            now=now,
        )
        audit.record(
            conn,
            actor=username,
            action="user_lark_bound",
            detail={"username": username, "how": "provision", "union": user.union_id[:8]},
            now=now,
        )
    return username


def bind_pending(
    conn: sqlite3.Connection,
    username: str,
    pending: Pending,
    *,
    how: Literal["login", "session"],
    now: datetime.datetime | None = None,
) -> Literal["bound", "conflict"]:
    """把待绑定的 Lark 身份绑到 ``username`` 上（调用方已经验过这个账号的密码）。

    账号已经绑了别的 Lark，或这个 Lark 已经绑了别的账号 → ``"conflict"``，不写任何东西（包括审计）。
    """
    try:
        with _atomic(conn):
            larkbind.bind(
                conn,
                username,
                pending.union_id,
                tenant_key=pending.tenant_key,
                lark_name=pending.name,
                how=how,
                now=now,
            )
            audit.record(
                conn,
                actor=username,
                action="user_lark_bound",
                detail={"username": username, "how": how, "union": pending.union_id[:8]},
                now=now,
            )
    except larkbind.AlreadyBound:
        return "conflict"
    return "bound"


class MoveRefused(Exception):
    """改用老账号被拒：``reason`` 是 ``not_provisioned``（新号不是 Lark 自助开通的无密码号）、
    ``old_inactive``（老账号不存在或已停用）、``old_bound``（老账号已经绑了 Lark）、``same``（新老是同一个号）。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def move_to(conn: sqlite3.Connection, fresh: str, old: str, *, now: datetime.datetime | None = None) -> None:
    """改用老账号：把绑定从 Lark 自助开通的新号 ``fresh`` 挪到老账号 ``old``，并停用 ``fresh``（踢掉它的会话与 token）。

    **验老账号的密码不在这里**（接口那一层做，走登录的试错限流）；这里只守账号之间的前提。
    ``old`` 要是在用的账号（不存在、已停用都拒）。整件事在一个事务里，拒绝时什么都不改。
    """
    if fresh == old:
        raise MoveRefused("same")
    with _atomic(conn):
        binding = larkbind.binding_for_user(conn, fresh)
        if binding is None or binding.how != "provision" or users.has_password(conn, fresh):
            raise MoveRefused("not_provisioned")
        row = conn.execute("SELECT status FROM user WHERE username = ?", (old,)).fetchone()
        if row is None or row["status"] != "active":
            raise MoveRefused("old_inactive")
        try:
            larkbind.move(conn, fresh, old, now=now)
        except larkbind.AlreadyBound:
            raise MoveRefused("old_bound") from None
        users.set_status(conn, fresh, "disabled")
        audit.record(conn, actor=old, action="user_lark_moved", detail={"from": fresh, "to": old}, now=now)
        audit.record(
            conn,
            actor=old,
            action="user_status",
            detail={"username": fresh, "status": "disabled", "via": "lark_move"},
            now=now,
        )


def unbind(
    conn: sqlite3.Connection,
    username: str,
    *,
    by: Literal["self", "admin"],
    actor: str,
    now: datetime.datetime | None = None,
) -> larkbind.Binding | None:
    """解绑，并在同一个事务里记 ``user_lark_unbound``（谁解的：本人 / 管理员）；返回被删掉的绑定。

    本来就没绑（账号不存在也算）返回 ``None``，什么都不记。审计里不带 union_id、不带邮箱。
    **该不该让这个人解**（本人解绑要有密码、管理员解绑要 admin）由接口那一层管。
    """
    with _atomic(conn):
        binding = larkbind.unbind(conn, username)
        if binding is not None:
            audit.record(
                conn, actor=actor, action="user_lark_unbound", detail={"username": username, "by": by}, now=now
            )
    return binding


def session_info(conn: sqlite3.Connection, base: Settings, username: str) -> dict[str, object]:
    """``GET /api/session`` 里的 ``lark`` 一项：Lark 登录生效没有、这个账号绑了没有、绑的 Lark 显示名、有没有密码。"""
    binding = larkbind.binding_for_user(conn, username)
    return {
        "available": login_state(conn, base).effective,
        "bound": binding is not None,
        "name": None if binding is None else binding.lark_name,
        "has_password": users.has_password(conn, username),
    }
