"""机器人的存取：``bot`` / ``bot_chat`` / ``bot_user`` / ``bot_usage_daily`` 四张表的读写，名称、角色、
App Secret 的校验与加解密，按机器人的角色造 Viewer。

规矩：

- **App Secret 只以密文落库**：``secretbox.seal(主密钥, Secret, aad="bot:" + App ID)``，所以把一行的密文挪到
  另一行解不开。任何异常文本、``repr`` 里都没有 Secret 的任何一段，也没有密文。
- **校验与写库分开**：``validate_new`` / ``validate_secret`` 只检查、不写库、返回 ``None``，拒绝时抛 ``BotError``
  一族；``create_bot`` / ``update_bot`` 先过同一套检查，所以管理接口在去 Lark 验凭据之前先校验、与最后真写库
  时拒绝的输入完全一致。
- **回答范围只看机器人的角色**：造 Viewer 只有 ``viewer_for`` 一条路，按 ``role`` 表筛掉已经不存在的角色、不含
  ``admin``、只读。
- 会写库的函数都收 ``now=None``；「天」一律是北京时间的日期。
- **逐个机器人的四项设置**（上下文存库、闲置时长、帮助文案、补充提示词）建与改
  共用 ``validate_options``；两段文字不进异常文本、不进 ``repr``。停用、改角色、取消存库时 ``update_bot`` 在同一个事务里把
  ``context_epoch`` 加一并删掉这个机器人的 ``bot_session`` 行（「上下文代」）。
"""

from __future__ import annotations

import datetime
import json
import re
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from canon.core import audit, secretbox
from canon.core.appconfig import PLATFORMS
from canon.identity.access import ADMIN_ROLE, Viewer, viewer_for_roles_db

#: 机器人在审计、贡献、使用统计里的署名前缀：``bot:<名称>``
SIGN_PREFIX = "bot:"
NAME_RE = re.compile(r"^[^\s:,/\x00-\x1f\x7f]{1,30}$")
APP_ID_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
#: App Secret 的长度上限（与系统设置里的密钥字段同一条规则）
SECRET_MAX = 4096
#: 使用者的姓名隔这么多天重取一次
NAME_REFRESH_DAYS = 7
#: 取姓名失败（库里还没有姓名）的，隔这么多小时再试
NAME_RETRY_HOURS = 1
#: 后台补取姓名：每个机器人每一轮最多取这么多个
NAME_FILL_BATCH = 20
#: ``bot_usage_daily.what`` 的两个取值
ASK, REPORT = "提问", "报告缺陷"
#: 使用日志里「压缩对话」那一行的动作（只进使用日志与全站使用统计，不进 ``bot_usage_daily``）
COMPACT = "压缩对话"
#: 闲置时长（分钟）：闲置多久算新会话。下限、上限（7 天）、默认
IDLE_MIN_MINUTES = 5
IDLE_MAX_MINUTES = 10080
IDLE_DEFAULT_MINUTES = 30
#: 帮助文案、补充提示词各最多这么多个字（去首尾空白、换行归一之后算）
TEXT_MAX = 2000
#: 只许 ``\n``、``\t`` 两种控制字符（``\r`` 先被归成 ``\n``）
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_IDLE_BAD = f"闲置时长要是 {IDLE_MIN_MINUTES} 到 {IDLE_MAX_MINUTES} 之间的整数（分钟）"

_BOT_COLUMNS = (
    "id, name, platform, app_id, roles, enabled, group_enabled, link_sources, open_id, "
    "created_by, created_at, updated_by, updated_at, keep_context, idle_minutes, help_text, extra_prompt, context_epoch"
)  # 不含 secret_enc：密文只在 secret_of 里读


class BotError(ValueError):
    """机器人相关的拒绝。``str(exc)`` 是给人看的一句话，不含 Secret。"""

    status = 422


class NotFound(BotError):
    status = 404


class Conflict(BotError):
    """名称或 App ID 已被占用。"""

    status = 409


class SecretUnavailable(BotError):
    """没配主密钥，或密文解不开。"""

    status = 409


@dataclass(frozen=True, slots=True)
class Bot:
    """一行机器人。**不含 Secret 与密文**。"""

    id: int
    name: str
    platform: str
    app_id: str
    roles: tuple[str, ...]
    enabled: bool
    group_enabled: bool
    link_sources: bool
    #: 机器人自己的 open_id；连上后才有，没有是 ``""``
    open_id: str
    created_by: str
    created_at: str
    updated_by: str | None
    updated_at: str | None
    #: 勾了就把会话加密存库（``bot_session``），重启也接着聊
    keep_context: bool = False
    #: 闲置多少分钟算新会话
    idle_minutes: int = IDLE_DEFAULT_MINUTES
    #: 管理员写的帮助文案正文；空 = 用默认。**文字不进 repr**
    help_text: str = field(default="", repr=False)
    #: 管理员写的补充提示词；空 = 没有。**文字不进 repr**
    extra_prompt: str = field(default="", repr=False)
    #: 上下文代：停用、改角色、取消存库时加一；``bot_session`` 里 ``epoch`` 对不上的行不认
    context_epoch: int = 0

    @property
    def signature(self) -> str:
        return SIGN_PREFIX + self.name

    @property
    def base_url(self) -> str:
        return PLATFORMS[self.platform]


def _roles_of(text: Any) -> tuple[str, ...]:
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return ()
    return tuple(r for r in data if isinstance(r, str)) if isinstance(data, list) else ()


def _bot(row: sqlite3.Row) -> Bot:
    return Bot(
        id=row["id"],
        name=row["name"],
        platform=row["platform"],
        app_id=row["app_id"],
        roles=_roles_of(row["roles"]),
        enabled=bool(row["enabled"]),
        group_enabled=bool(row["group_enabled"]),
        link_sources=bool(row["link_sources"]),
        open_id=row["open_id"] or "",
        created_by=row["created_by"],
        created_at=row["created_at"],
        updated_by=row["updated_by"],
        updated_at=row["updated_at"],
        keep_context=bool(row["keep_context"]),
        idle_minutes=row["idle_minutes"],
        help_text=row["help_text"],
        extra_prompt=row["extra_prompt"],
        context_epoch=row["context_epoch"],
    )


# ── 校验 ──


def _clean_name(name: Any) -> str:
    text = name.strip() if isinstance(name, str) else ""
    if not NAME_RE.fullmatch(text):
        raise BotError("名称要 1–30 个字，不能含空白、冒号、逗号、斜杠和控制字符")
    return text


def _check_platform(platform: Any) -> None:
    if not isinstance(platform, str) or platform not in PLATFORMS:
        raise BotError("平台只能是 " + " 或 ".join(PLATFORMS))


def _check_app_id(app_id: Any) -> None:
    if not isinstance(app_id, str) or not APP_ID_RE.fullmatch(app_id):
        raise BotError("App ID 只能是 1–64 个字母、数字或下划线")


def _clean_secret(app_secret: Any) -> str:
    """去首尾空白、非空、只许可打印 ASCII、不超长。错误里绝不带原文。"""
    if not isinstance(app_secret, str):
        raise BotError("App Secret 要是字符串")
    text = app_secret.strip()
    if not text:
        raise BotError("App Secret 不能为空")
    if len(text) > SECRET_MAX:
        raise BotError(f"App Secret 太长了（最多 {SECRET_MAX} 个字符）")
    if any(not 0x21 <= ord(c) <= 0x7E for c in text):
        raise BotError("App Secret 里有空格、换行或非英文字符，请重新复制")
    return text


def check_roles(conn: sqlite3.Connection, roles: Sequence[str]) -> tuple[str, ...]:
    """去重、排序。空、有不存在的角色、含 ``admin`` 都是 ``BotError``。"""
    if not isinstance(roles, (list, tuple)) or not all(isinstance(r, str) for r in roles):
        raise BotError("角色要是一组角色名")
    chosen = tuple(sorted(set(roles)))
    if not chosen:
        raise BotError("至少要选一个角色")
    if ADMIN_ROLE in chosen:
        raise BotError("机器人不能用 admin 角色：那样它能看见整个知识库")
    have = {r[0] for r in conn.execute("SELECT name FROM role")}
    missing = [r for r in chosen if r not in have]
    if missing:
        raise BotError("角色不存在：" + "、".join(missing))
    return chosen


def _clean_idle(minutes: Any) -> int:
    """整数（``bool`` 不算）、``IDLE_MIN_MINUTES``–``IDLE_MAX_MINUTES``。"""
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not IDLE_MIN_MINUTES <= minutes <= IDLE_MAX_MINUTES:
        raise BotError(_IDLE_BAD)
    return minutes


def _clean_text(text: Any, label: str) -> str:
    """换行归一（``\\r\\n``、``\\r`` → ``\\n``）、去首尾空白（只有空白 = 空）、不超 ``TEXT_MAX`` 个字、只许 ``\\n`` 与 ``\\t`` 两种控制字符。

    控制字符按**去空白之前**的文字查：``str.strip`` 会把 ``\\x0b`` ``\\x1f`` 这类也当空白吃掉，那样就悄悄放过了。
    错误里是固定的一句话，绝不带提交的文字。
    """
    if not isinstance(text, str):
        raise BotError(f"{label}要是文字")
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = normalized.strip()
    if len(cleaned) > TEXT_MAX:
        raise BotError(f"{label}最多 {TEXT_MAX} 个字")
    if _CONTROL_RE.search(normalized):
        raise BotError(f"{label}不能含控制字符")
    return cleaned


def validate_options(*, idle_minutes: Any = None, help_text: Any = None, extra_prompt: Any = None) -> None:
    """闲置时长与两段文字能不能存（``None`` = 没给，不查）。**不写库**，建与改共用。"""
    if idle_minutes is not None:
        _clean_idle(idle_minutes)
    if help_text is not None:
        _clean_text(help_text, "帮助文案")
    if extra_prompt is not None:
        _clean_text(extra_prompt, "补充提示词")


def _master_key(base: Any) -> bytes:
    key = secretbox.parse_key(getattr(base, "secret_key", ""))
    if key is None:
        raise SecretUnavailable("要先在部署里配 CANON_SECRET_KEY，才能保存 App Secret")
    return key


def _aad(app_id: str) -> str:
    """密文绑在 App ID 上（App ID 建好后不能改）：挪到别的行解不开。"""
    return "bot:" + app_id


def validate_new(
    conn: sqlite3.Connection,
    base: Any,
    *,
    name: str,
    platform: str,
    app_id: str,
    app_secret: str,
    roles: Sequence[str],
    idle_minutes: int = IDLE_DEFAULT_MINUTES,
    help_text: str = "",
    extra_prompt: str = "",
) -> None:
    """``create_bot`` 的全部检查，按同一顺序走一遍：字段 → 角色 → 主密钥 → 名称 / App ID 撞没撞。**不写库**。"""
    name = _clean_name(name)
    _check_platform(platform)
    _check_app_id(app_id)
    _clean_secret(app_secret)
    validate_options(idle_minutes=idle_minutes, help_text=help_text, extra_prompt=extra_prompt)
    check_roles(conn, roles)
    _master_key(base)
    if conn.execute("SELECT 1 FROM bot WHERE name = ?", (name,)).fetchone() is not None:
        raise Conflict(f"名称「{name}」已经有机器人在用了")
    if conn.execute("SELECT 1 FROM bot WHERE app_id = ?", (app_id,)).fetchone() is not None:
        raise Conflict("这个 App ID 已经有机器人在用了")


def validate_secret(base: Any, app_secret: str) -> None:
    """一个新 Secret 能不能存：过 Secret 规则、主密钥可用。**不写库**。"""
    _clean_secret(app_secret)
    _master_key(base)


# ── 机器人 ──


def list_bots(conn: sqlite3.Connection) -> list[Bot]:
    return [_bot(r) for r in conn.execute(f"SELECT {_BOT_COLUMNS} FROM bot ORDER BY id")]


def get_bot(conn: sqlite3.Connection, bot_id: int) -> Bot | None:
    row = conn.execute(f"SELECT {_BOT_COLUMNS} FROM bot WHERE id = ?", (bot_id,)).fetchone()
    return None if row is None else _bot(row)


def _require(conn: sqlite3.Connection, bot_id: int) -> Bot:
    bot = get_bot(conn, bot_id)
    if bot is None:
        raise NotFound("没有这个机器人")
    return bot


def create_bot(
    conn: sqlite3.Connection,
    base: Any,
    *,
    name: str,
    platform: str,
    app_id: str,
    app_secret: str,
    roles: Sequence[str],
    group_enabled: bool = False,
    link_sources: bool = True,
    keep_context: bool = False,
    idle_minutes: int = IDLE_DEFAULT_MINUTES,
    help_text: str = "",
    extra_prompt: str = "",
    actor: str,
    now: datetime.datetime | None = None,
) -> Bot:
    validate_new(
        conn,
        base,
        name=name,
        platform=platform,
        app_id=app_id,
        app_secret=app_secret,
        roles=roles,
        idle_minutes=idle_minutes,
        help_text=help_text,
        extra_prompt=extra_prompt,
    )
    name = _clean_name(name)
    sealed = secretbox.seal(_master_key(base), _clean_secret(app_secret), aad=_aad(app_id))
    chosen = json.dumps(list(check_roles(conn, roles)), ensure_ascii=False)
    try:
        cur = conn.execute(
            "INSERT INTO bot (name, platform, app_id, secret_enc, roles, group_enabled, link_sources, "
            "keep_context, idle_minutes, help_text, extra_prompt, created_by, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                name,
                platform,
                app_id,
                sealed,
                chosen,
                int(group_enabled),
                int(link_sources),
                int(keep_context),
                _clean_idle(idle_minutes),
                _clean_text(help_text, "帮助文案"),
                _clean_text(extra_prompt, "补充提示词"),
                actor,
                audit.now_iso(now),
            ),
        )
    except sqlite3.IntegrityError as exc:  # 检查之后、插入之前被别人抢先建了同名的
        text = str(exc)
        if "UNIQUE" not in text:
            raise
        if "bot.app_id" in text:
            raise Conflict("这个 App ID 已经有机器人在用了") from None
        raise Conflict(f"名称「{name}」已经有机器人在用了") from None
    return _require(conn, int(cur.lastrowid))


@contextmanager
def _write_transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """调用方没开事务就自己开一个（``BEGIN IMMEDIATE``，照 ``appconfig._own_transaction``）：出了异常回滚、没出就提交；
    调用方已经开了的不嵌套、也不替它提交或回滚。"""
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if own:
            conn.rollback()
        raise
    if own:
        conn.commit()


def update_bot(
    conn: sqlite3.Connection,
    base: Any,
    bot_id: int,
    *,
    roles: Sequence[str] | None = None,
    enabled: bool | None = None,
    group_enabled: bool | None = None,
    link_sources: bool | None = None,
    keep_context: bool | None = None,
    idle_minutes: int | None = None,
    help_text: str | None = None,
    extra_prompt: str | None = None,
    app_secret: str | None = None,
    actor: str,
    now: datetime.datetime | None = None,
) -> tuple[Bot, tuple[str, ...]]:
    """没给的参数不动。返回 ``(改完的机器人, 真的变了的字段名)``：给了但与现在一样的不算（文字按清理之后的比）；
    换了 Secret 记作 ``app_secret``。变了的字段名就是参数名。

    名称、平台、App ID 没有改的入口（要改就删了重建）。什么都没变时不写库、不动 ``updated_*``。

    停用（真→假）、改角色、``keep_context`` 真→假时，**同一个事务里**把 ``context_epoch`` 加一、删掉这个机器人在
    ``bot_session`` 里的全部行：这一步在接口进程里做，不管机器人的运行时在不在跑。
    """
    validate_options(idle_minutes=idle_minutes, help_text=help_text, extra_prompt=extra_prompt)  # 坏输入不去抢写锁
    with _write_transaction(conn):
        bot = _require(conn, bot_id)
        changes: dict[str, tuple[str, Any]] = {}  # 字段名 → (列名, 新值)
        if roles is not None:
            chosen = check_roles(conn, roles)
            if chosen != bot.roles:
                changes["roles"] = ("roles", json.dumps(list(chosen), ensure_ascii=False))
        for name, new, old in (
            ("enabled", enabled, bot.enabled),
            ("group_enabled", group_enabled, bot.group_enabled),
            ("link_sources", link_sources, bot.link_sources),
            ("keep_context", keep_context, bot.keep_context),
        ):
            if new is not None and bool(new) != old:
                changes[name] = (name, int(new))
        if idle_minutes is not None and idle_minutes != bot.idle_minutes:
            changes["idle_minutes"] = ("idle_minutes", idle_minutes)
        for name, text, label, old_text in (
            ("help_text", help_text, "帮助文案", bot.help_text),
            ("extra_prompt", extra_prompt, "补充提示词", bot.extra_prompt),
        ):
            if text is not None and (cleaned := _clean_text(text, label)) != old_text:
                changes[name] = (name, cleaned)
        if app_secret is not None:
            validate_secret(base, app_secret)
            secret = app_secret.strip()
            try:
                same = secret_of(conn, base, bot_id) == secret
            except SecretUnavailable:  # 现在的密文解不开：重填就是真的变了
                same = False
            if not same:
                changes["app_secret"] = ("secret_enc", secretbox.seal(_master_key(base), secret, aad=_aad(bot.app_id)))
        if not changes:
            return bot, ()
        columns = [column for column, _ in changes.values()]
        values = [value for _, value in changes.values()]
        assignments = ", ".join(f"{column} = ?" for column in (*columns, "updated_by", "updated_at"))
        # 停用（真→假）、改角色、取消存库：上下文代加一，库里这个机器人的会话全删——与上面的改动同一个事务
        went_off = any(name in changes and changes[name][1] == 0 for name in ("enabled", "keep_context"))
        drops_sessions = "roles" in changes or went_off
        if drops_sessions:
            assignments += ", context_epoch = context_epoch + 1"
        conn.execute(f"UPDATE bot SET {assignments} WHERE id = ?", (*values, actor, audit.now_iso(now), bot_id))
        if drops_sessions:
            conn.execute("DELETE FROM bot_session WHERE bot_id = ?", (bot_id,))
        return _require(conn, bot_id), tuple(changes)


def delete_bot(conn: sqlite3.Connection, bot_id: int) -> Bot:
    """删机器人；群名单、使用者、每天用量由外键级联一起删。返回被删的那一行。"""
    bot = _require(conn, bot_id)
    conn.execute("DELETE FROM bot WHERE id = ?", (bot_id,))
    return bot


def secret_of(conn: sqlite3.Connection, base: Any, bot_id: int) -> str:
    """解出 App Secret。没有主密钥、或密文解不开（换了主密钥、行被挪过）→ ``SecretUnavailable``。"""
    row = conn.execute("SELECT app_id, secret_enc FROM bot WHERE id = ?", (bot_id,)).fetchone()
    if row is None:
        raise NotFound("没有这个机器人")
    key = secretbox.parse_key(getattr(base, "secret_key", ""))
    if key is None:
        raise SecretUnavailable("没有主密钥 CANON_SECRET_KEY，解不开 App Secret")
    sealed = row["secret_enc"]
    try:
        if not isinstance(sealed, str):
            raise secretbox.SecretBoxError("密文解不开")
        return secretbox.open_(key, sealed, aad=_aad(row["app_id"]))
    except secretbox.SecretBoxError:
        raise SecretUnavailable("密钥解不开，请重新填写 App Secret") from None


def secret_ok(conn: sqlite3.Connection, base: Any, bot_id: int) -> bool:
    try:
        secret_of(conn, base, bot_id)
    except BotError:
        return False
    return True


def set_open_id(conn: sqlite3.Connection, bot_id: int, open_id: str) -> None:
    """记机器人自己的 open_id（连上后取一次）。这是运行时记下的事实，不算管理员的改动，不动 ``updated_*``。"""
    conn.execute("UPDATE bot SET open_id = ? WHERE id = ?", (open_id, bot_id))


# ── 回答范围 ──


def live_roles(conn: sqlite3.Connection, bot: Bot) -> tuple[str, ...]:
    """机器人挂着的角色里 ``role`` 表还有的，去掉 ``admin``。

    删角色不删它的可见范围规则（``role_scope`` 的行还在），所以每一问都要先过这一道，不然已删角色的范围对机器人仍然生效。
    """
    have = {r[0] for r in conn.execute("SELECT name FROM role")}
    return tuple(r for r in bot.roles if r in have and r != ADMIN_ROLE)


def viewer_for(conn: sqlite3.Connection, bot: Bot) -> Viewer | None:
    """机器人的可见范围：只由它的角色决定（不是提问人）。一个活的角色都没有 → ``None``。只读。"""
    live = live_roles(conn, bot)
    if not live:
        return None
    return viewer_for_roles_db(conn, live, user_id=bot.signature)


def bots_using_role(conn: sqlite3.Connection, role: str) -> list[str]:
    """挂着这个角色的机器人名（删角色前拦下用）。"""
    return [b.name for b in list_bots(conn) if role in b.roles]


# ── 群名单 ──


def chat_status(conn: sqlite3.Connection, bot_id: int, chat_id: str) -> str | None:
    row = conn.execute("SELECT status FROM bot_chat WHERE bot_id = ? AND chat_id = ?", (bot_id, chat_id)).fetchone()
    return None if row is None else row["status"]


def note_pending_chat(
    conn: sqlite3.Connection, bot_id: int, chat_id: str, *, asked_by: str, name: str = "", now: datetime.datetime | None = None
) -> str:
    """有人在这个群里 @ 了机器人：没有这一行就插一行 ``pending``；有了就只更新 ``last_at``（与还空着的群名）。回当前状态。"""
    at = audit.now_iso(now)
    conn.execute(
        "INSERT INTO bot_chat (bot_id, chat_id, name, status, asked_by, first_at, last_at) "
        "VALUES (?, ?, ?, 'pending', ?, ?, ?) "
        "ON CONFLICT (bot_id, chat_id) DO UPDATE SET last_at = excluded.last_at, "
        "name = CASE WHEN bot_chat.name = '' THEN excluded.name ELSE bot_chat.name END",
        (bot_id, chat_id, name, asked_by, at, at),
    )
    return chat_status(conn, bot_id, chat_id) or "pending"


def chats_to_name(conn: sqlite3.Connection, bot_id: int, *, limit: int = NAME_FILL_BATCH) -> list[str]:
    """这个机器人名单里群名还空着的群（已开通的、待开通的都算），最近一次被 @ 的在前，最多 ``limit`` 个。
    没有「上次试过」的记号：取不到的下一轮（每小时一次）再试，群很少，不值得多一列。"""
    rows = conn.execute(
        "SELECT chat_id FROM bot_chat WHERE bot_id = ? AND name = '' ORDER BY last_at DESC, chat_id LIMIT ?", (bot_id, limit)
    )
    return [row["chat_id"] for row in rows]


def set_chat_name(conn: sqlite3.Connection, bot_id: int, chat_id: str, name: str) -> None:
    """补上群名。只补空着的（已经有名字的不覆盖），不动状态与时间；群不在名单里（刚被移除）什么都不改。"""
    if name:
        conn.execute("UPDATE bot_chat SET name = ? WHERE bot_id = ? AND chat_id = ? AND name = ''", (name, bot_id, chat_id))


def list_chats(conn: sqlite3.Connection, bot_id: int) -> list[dict[str, Any]]:
    """群名单，待开通的在前，各自按最近一次被 @ 倒序。"""
    rows = conn.execute(
        "SELECT chat_id, name, status, asked_by, first_at, last_at FROM bot_chat WHERE bot_id = ? "
        "ORDER BY status = 'allowed', last_at DESC, chat_id",
        (bot_id,),
    )
    return [dict(r) for r in rows]


def allow_chat(conn: sqlite3.Connection, bot_id: int, chat_id: str, *, actor: str, now: datetime.datetime | None = None) -> None:
    """开通一个群。没有这一行 → ``NotFound``；已经开通的不改动当初的决定人与时间。"""
    cur = conn.execute(
        "UPDATE bot_chat SET status = 'allowed', decided_by = ?, decided_at = ? "
        "WHERE bot_id = ? AND chat_id = ? AND status <> 'allowed'",
        (actor, audit.now_iso(now), bot_id, chat_id),
    )
    if cur.rowcount == 0 and chat_status(conn, bot_id, chat_id) is None:
        raise NotFound("没有这个群")


def remove_chat(conn: sqlite3.Connection, bot_id: int, chat_id: str) -> None:
    conn.execute("DELETE FROM bot_chat WHERE bot_id = ? AND chat_id = ?", (bot_id, chat_id))


# ── 使用者与用量 ──


def _cst(now: datetime.datetime | None) -> datetime.datetime:
    """一律北京时间；没带时区的当北京时间。"""
    if now is None:
        return datetime.datetime.now(audit.CST)
    return now.astimezone(audit.CST) if now.tzinfo is not None else now.replace(tzinfo=audit.CST)


def _day(now: datetime.datetime | None) -> str:
    return _cst(now).date().isoformat()


def _name_due(name: str, name_at: str | None, now: datetime.datetime) -> bool:
    """该取姓名了：从没取过；库里还没有姓名（上次没取到）的，上次取在 ``NAME_RETRY_HOURS`` 小时前；
    已经有姓名的，上次取在 ``NAME_REFRESH_DAYS`` 天前。读不懂的时间也算该取。"""
    if not name_at:
        return True
    try:
        seen = datetime.datetime.fromisoformat(name_at)
    except ValueError:
        return True
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=audit.CST)
    wait = datetime.timedelta(days=NAME_REFRESH_DAYS) if name else datetime.timedelta(hours=NAME_RETRY_HOURS)
    return seen < now - wait


def touch_user(
    conn: sqlite3.Connection, bot_id: int, open_id: str, *, union_id: str = "", now: datetime.datetime | None = None
) -> bool:
    """记下这个人用了机器人（没有就加一行，有就更新 ``last_at``）。回 ``True`` = 该去取姓名了。"""
    moment = _cst(now)
    at = audit.now_iso(moment)
    conn.execute(
        "INSERT INTO bot_user (bot_id, open_id, union_id, first_at, last_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (bot_id, open_id) DO UPDATE SET last_at = excluded.last_at, "
        "union_id = CASE WHEN excluded.union_id <> '' THEN excluded.union_id ELSE bot_user.union_id END",
        (bot_id, open_id, union_id, at, at),
    )
    row = conn.execute("SELECT name, name_at FROM bot_user WHERE bot_id = ? AND open_id = ?", (bot_id, open_id)).fetchone()
    return _name_due(row["name"], row["name_at"], moment)


def set_user_name(
    conn: sqlite3.Connection, bot_id: int, open_id: str, name: str, *, now: datetime.datetime | None = None
) -> None:
    """记姓名。取不到就传 ``""``：``name_at`` 照样更新（库里没有姓名的过 ``NAME_RETRY_HOURS`` 小时再试，已经知道的
    姓名不被空串盖掉、仍按 ``NAME_REFRESH_DAYS`` 天刷新）。"""
    conn.execute(
        "UPDATE bot_user SET name = CASE WHEN ? <> '' THEN ? ELSE name END, name_at = ? WHERE bot_id = ? AND open_id = ?",
        (name, name, audit.now_iso(now), bot_id, open_id),
    )


def user_name(conn: sqlite3.Connection, bot_id: int, open_id: str) -> str:
    row = conn.execute("SELECT name FROM bot_user WHERE bot_id = ? AND open_id = ?", (bot_id, open_id)).fetchone()
    return "" if row is None else row["name"]


def names_to_fill(
    conn: sqlite3.Connection, bot_id: int, *, limit: int = NAME_FILL_BATCH, now: datetime.datetime | None = None
) -> list[str]:
    """这个机器人还没有姓名、又到了该取的时候（从没取过，或上次失败在 ``NAME_RETRY_HOURS`` 小时前）的使用者，
    最多 ``limit`` 个。从没取过的排在最前（它们之间按最近一次使用倒序），其余按上次尝试的先后、最早的先：
    只按最近使用排的话，一直取不到的活跃用户会每一轮都占满一批，把没取过的人挡在外面。"""
    moment = _cst(now)
    out: list[str] = []
    rows = conn.execute(
        "SELECT open_id, name_at FROM bot_user WHERE bot_id = ? AND name = '' "
        "ORDER BY COALESCE(name_at, ''), last_at DESC, open_id",  # 没取过（NULL / 空）的 '' 排在所有时间之前
        (bot_id,),
    )
    try:
        for row in rows:
            if len(out) >= limit:
                break
            if _name_due("", row["name_at"], moment):
                out.append(row["open_id"])
    finally:
        rows.close()  # 没读完就收手了：别让这条查询挂在连接上
    return out


def bump_usage(
    conn: sqlite3.Connection,
    bot_id: int,
    open_id: str,
    what: str,
    status: str,
    *,
    ms: int = 0,
    now: datetime.datetime | None = None,
) -> None:
    """今天这个人的 ``(动作, 结果)`` 加一次、耗时加 ``ms``。只有次数，没有内容。"""
    conn.execute(
        "INSERT INTO bot_usage_daily (day, bot_id, open_id, what, status, n, ms_sum) VALUES (?, ?, ?, ?, ?, 1, ?) "
        "ON CONFLICT (day, bot_id, open_id, what, status) DO UPDATE SET n = n + 1, ms_sum = ms_sum + excluded.ms_sum",
        (_day(now), bot_id, open_id, what, status, int(ms)),
    )


def usage_today(
    conn: sqlite3.Connection, bot_id: int, open_id: str, what: str, status: str, *, now: datetime.datetime | None = None
) -> int:
    row = conn.execute(
        "SELECT n FROM bot_usage_daily WHERE day = ? AND bot_id = ? AND open_id = ? AND what = ? AND status = ?",
        (_day(now), bot_id, open_id, what, status),
    ).fetchone()
    return 0 if row is None else row["n"]


def users(conn: sqlite3.Connection, bot_id: int, *, days: int = 30, now: datetime.datetime | None = None) -> list[dict[str, Any]]:
    """使用者与区间内的提问 / 报告次数（各种结果加总）。区间 = 含今天在内的最近 ``days`` 天；
    区间内没有用量的人也列（次数 0），按最近一次使用倒序。"""
    today = _cst(now).date()
    since = (today - datetime.timedelta(days=days - 1)).isoformat()
    rows = conn.execute(
        "SELECT u.open_id, u.name, u.first_at, u.last_at, "
        "COALESCE(SUM(CASE WHEN d.what = ? THEN d.n END), 0) AS asks, "
        "COALESCE(SUM(CASE WHEN d.what = ? THEN d.n END), 0) AS reports "
        "FROM bot_user u LEFT JOIN bot_usage_daily d "
        "ON d.bot_id = u.bot_id AND d.open_id = u.open_id AND d.day BETWEEN ? AND ? "
        "WHERE u.bot_id = ? GROUP BY u.open_id ORDER BY u.last_at DESC, u.open_id",
        (ASK, REPORT, since, today.isoformat(), bot_id),
    )
    return [dict(r) for r in rows]
