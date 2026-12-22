"""可见范围：角色 → 目录前缀。

**硬墙语义**：无权限的内容对该用户「不存在」——搜索不返回、图中无节点、MCP 与站内 agent 均不可见，
也不提供「切换到全部」。

权限的单位是**目录前缀**，父目录递归覆盖子目录，一条规则是 ``(prefix, allow)``，判定取该角色匹配到的
最长前缀。判定逻辑在 ``core/scopes.py``，本模块负责落库、播种与 ``Viewer`` 的组装。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from canon.core.scopes import (
    ALL,
    Rule,
    decide,
    explain,
    normalize_prefix,
    unrestricted,
)

#: 内置角色。**只是首次建库的种子**：运行期真相在 ``role`` / ``role_scope`` / ``role_write_scope`` 三张表，
#: 管理员在后台随时能加角色、按目录改范围。
ROLES: tuple[str, ...] = ("admin", "editor", "reader")

#: 种子的可见范围：都看得到全库。要按目录收窄，在后台「角色与可见范围」里改
ROLE_SCOPES: dict[str, tuple[Rule, ...]] = {
    "admin": ((ALL, True),),
    "editor": ((ALL, True),),
    "reader": ((ALL, True),),
}

#: 种子的可写范围。admin 不看这张表（一律可写）；没列的角色默认只读
ROLE_WRITE_SCOPES: dict[str, tuple[Rule, ...]] = {
    "editor": ((ALL, True),),
}


@dataclass(frozen=True, slots=True)
class Viewer:
    """一次请求的可见范围与写权限。所有数据出口都从它取过滤条件。

    ``scopes`` 是**逐角色**的规则，不拍平——多角色要按角色分别算完再取并集，
    拍平之后那个语义就没了。展开成具体目录是查询层的事
    （``query.docs.visible_dirs``），因为只有那里才知道索引里到底有哪些目录。

    写权限：

    - ``write_scopes``：逐角色的**写规则**，形状、判定（最长前缀、跨角色并集）都同 ``scopes``；
    - **能写 = 这次请求可写 ∧ 看得见 ∧（admin ∨ 写规则放行）**。交集在判定时取、不在保存时
      校验，数据里就永远不会出现「能写但看不见」；
    - ``write_allowed``：这一次请求能不能写——网页会话 True、MCP 看 token 的 ``can_write``、
      预处理 agent 恒 False。**默认 False**：哪里漏传了，就是只读；
    - ``token_name``：通过 token 进来时的 token 备注，署名用；
    - ``dir_allowlist``：给预处理 agent 收窄可见范围的具体目录白名单，``None`` 不收窄。
      只在 ``can_see_dir`` 与 ``query.docs.visible_dirs`` 两处生效（``scope_clause`` 建在后者
      之上）；带了白名单就不再算「不受目录限制」。
    """

    user_id: str | None
    roles: tuple[str, ...]
    #: ((role, ((prefix, allow), ...)), ...)
    scopes: tuple[tuple[str, tuple[Rule, ...]], ...]
    #: 写规则，形状同 scopes
    write_scopes: tuple[tuple[str, tuple[Rule, ...]], ...] = ()
    write_allowed: bool = False
    token_name: str | None = None
    dir_allowlist: frozenset[str] | None = None

    @property
    def is_admin(self) -> bool:
        return "admin" in self.roles

    @property
    def rules_by_role(self) -> dict[str, tuple[Rule, ...]]:
        return {role: rules for role, rules in self.scopes}

    @property
    def unrestricted(self) -> bool:
        """有角色"全库放行且自己没扣掉任何目录" → 不受目录限制，查询层可省掉这道 WHERE。

        带了 ``dir_allowlist`` 的一律不算：白名单本身就是一道限制。
        """
        if self.dir_allowlist is not None:
            return False
        return unrestricted(self.rules_by_role)

    @property
    def flat_scopes(self) -> tuple[Rule, ...]:
        """并集口径的规则清单，只用于展示与审计（有人放行就算放行）。"""
        seen: dict[str, bool] = {}
        for _, rules in self.scopes:
            for prefix, allow in rules:
                seen[prefix] = seen.get(prefix, False) or allow
        return tuple(sorted(seen.items(), key=lambda kv: (kv[1], kv[0])))

    def can_see_dir(self, directory: str) -> bool:
        """单个目录能不能看。跨角色取并集；带白名单时先过白名单。"""
        if self.dir_allowlist is not None and directory not in self.dir_allowlist:
            return False
        if self.unrestricted:
            return True
        return any(decide(directory, rules)[0] for _, rules in self.scopes)

    def explain_dir(self, directory: str) -> str:
        """他为什么看得见/看不见这个目录——deny 的排查出口。"""
        return explain(directory, self.rules_by_role)

    # ── 写权限 ──────────────────────────────────────────
    def write_granted(self, directory: str) -> bool:
        """角色给没给这个目录写权限：看得见 ∧（admin ∨ 写规则放行）。

        **不看这一次请求能不能写**（只读 token 也照样回答）——审核权 = 写权限，「我能审哪些」
        与「这枚 token 能不能落库」是两件事。真要落库用 ``can_write_dir``。
        """
        if not self.can_see_dir(directory):
            return False
        if self.is_admin:
            return True
        return any(decide(directory, rules)[0] for _, rules in self.write_scopes)

    def can_write_dir(self, directory: str) -> bool:
        """这一次请求能不能往这个目录写。只读 token → 一律不能，admin 也一样。"""
        if not self.write_allowed:
            return False
        return self.write_granted(directory)

    @property
    def has_write_grant(self) -> bool:
        """有没有任何写权限（admin，或至少一条放行的写规则）。不看 write_allowed。"""
        if self.is_admin:
            return True
        return any(allow for _, rules in self.write_scopes for _, allow in rules)

    @property
    def can_write_any(self) -> bool:
        """这一次请求能不能写点什么：可写 ∧ 有写权限。"""
        return self.write_allowed and self.has_write_grant

    @property
    def flat_write_scopes(self) -> tuple[Rule, ...]:
        """并集口径的写规则，只用于展示（whoami、会话）。admin 一律写成全库放行。"""
        if self.is_admin:
            return ((ALL, True),)
        seen: dict[str, bool] = {}
        for _, rules in self.write_scopes:
            for prefix, allow in rules:
                seen[prefix] = seen.get(prefix, False) or allow
        return tuple(sorted(seen.items(), key=lambda kv: (kv[1], kv[0])))


def _scopes_tuple(rules_by_role: Mapping[str, Sequence[Rule]]):
    return tuple((role, tuple(rules)) for role, rules in sorted(rules_by_role.items()))


def viewer_for(
    user_id: str | None,
    roles: Sequence[str],
    *,
    write_allowed: bool = False,
    write_rules: Mapping[str, Sequence[Rule]] | None = None,
) -> Viewer:
    """按 ``ROLE_SCOPES`` 常量构造 Viewer（CLI 与测试用；运行期走 ``viewer_from_db``）。

    写规则要显式给 ``write_rules``，不给就是只读。
    """
    roles = tuple(roles)
    rules_by_role = {r: ROLE_SCOPES.get(r, ()) for r in roles}
    writes = {r: tuple((write_rules or {}).get(r, ())) for r in roles}
    return Viewer(
        user_id=user_id,
        roles=roles,
        scopes=_scopes_tuple(rules_by_role),
        write_scopes=_scopes_tuple(writes),
        write_allowed=write_allowed,
    )


# 单人模式：整个站点只有一个使用者，等同 admin（全库放行）。
SINGLE_USER_VIEWER: Viewer = viewer_for(None, ("admin",))



def all_dirs(conn) -> tuple[str, ...]:
    """索引里出现过的全部目录。空库返回空——空即无权可谈。"""
    return tuple(
        r["dir"]
        for r in conn.execute(
            "SELECT DISTINCT dir FROM doc WHERE visibility = 'public' ORDER BY dir"
        )
        if r["dir"]
    )


# ── 落库的角色映射 ────────────────────────────────────────────────
# 常量只是种子；下面这组函数才是运行期真相。


class UnknownRole(KeyError):
    # KeyError 的 str() 会给你带引号的 "'dev'"，直接摆到界面上很难看
    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""


class RoleExists(ValueError):
    pass


class RoleInUse(ValueError):
    pass


class ProtectedRole(ValueError):
    pass


# 角色名进 URL、进 commit message、进审计，所以约束成小写 slug——
# 别让「产品 」和「产品」变成两个角色。
ROLE_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

# admin 有特权语义（Viewer.is_admin 只认这个名字），必然存在、不可删。
ADMIN_ROLE = "admin"


def seed_roles(conn) -> int:
    """把内置角色补进 role 表。幂等，且**每次都补**——admin 不能因为谁手抖没了。"""
    from canon.core.audit import now_iso

    rows = [(name, "", 1, "seed", now_iso()) for name in ROLES]
    before = conn.execute("SELECT count(*) FROM role").fetchone()[0]
    conn.executemany(
        "INSERT OR IGNORE INTO role (name, label, builtin, created_by, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        rows,
    )
    return conn.execute("SELECT count(*) FROM role").fetchone()[0] - before


def load_roles(conn) -> list[dict[str, object]]:
    """角色清单。内置的排前面，其余按名字排——顺序稳定，界面才不会跳。"""
    order = {name: i for i, name in enumerate(ROLES)}
    rows = [
        {
            "role": r["name"],
            "label": r["label"],
            "builtin": bool(r["builtin"]),
        }
        for r in conn.execute("SELECT name, label, builtin FROM role")
    ]
    rows.sort(key=lambda r: (order.get(str(r["role"]), len(order)), r["role"]))
    return rows


def role_names(conn) -> tuple[str, ...]:
    return tuple(str(r["role"]) for r in load_roles(conn))


def create_role(
    conn, name: str, *, label: str = "", created_by: str | None = None
) -> dict[str, object]:
    """新建角色。名字不合法或重名都当场拒绝。"""
    from canon.core.audit import now_iso

    name = (name or "").strip()
    if not ROLE_NAME.match(name):
        raise ValueError("角色名只能是小写字母开头的 a-z0-9_- ，最长 32 位")
    if conn.execute("SELECT 1 FROM role WHERE name = ?", (name,)).fetchone():
        raise RoleExists(name)
    conn.execute(
        "INSERT INTO role (name, label, builtin, created_by, created_at) VALUES (?, ?, 0, ?, ?)",
        (name, label.strip(), created_by, now_iso()),
    )
    return {"role": name, "label": label.strip(), "builtin": False}


def delete_role(conn, name: str) -> None:
    """删角色。

    三条不让删：``admin``（删了就没人能管了），**还有账号挂着的**，以及**还有机器人挂着的**。
    后两者宁可让人先去把角色摘掉——静默把一批人（或一个机器人）的可见范围抽走，事后没人查得出来。
    """
    from canon.larkbot.store import bots_using_role

    row = conn.execute("SELECT name, builtin FROM role WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise UnknownRole(name)
    if name == ADMIN_ROLE:
        raise ProtectedRole("admin 不能删除")
    holders = conn.execute(
        "SELECT count(*) FROM user_role WHERE role = ?", (name,)
    ).fetchone()[0]
    if holders:
        raise RoleInUse(f"还有 {holders} 个账号挂着这个角色，先把它从这些账号上摘掉")
    bots = bots_using_role(conn, name)
    if bots:
        raise RoleInUse(f"机器人「{'、'.join(bots)}」还挂着这个角色，先到「机器人」页签里摘掉")
    conn.execute("DELETE FROM role_scope WHERE role = ?", (name,))
    conn.execute("DELETE FROM role_write_scope WHERE role = ?", (name,))
    conn.execute("DELETE FROM role WHERE name = ?", (name,))


# ── 落库的目录级可见范围（运行期真相） ──────────────────────


def seed_role_scopes(conn, *, force: bool = False) -> int:
    """把 ROLE_SCOPES 播进 role_scope 表。幂等；已有数据不动，除非 force。"""
    existing = conn.execute("SELECT count(*) FROM role_scope").fetchone()[0]
    if existing and not force:
        return 0
    if force:
        conn.execute("DELETE FROM role_scope")
    rows = [
        (role, prefix, int(allow))
        for role, rules in ROLE_SCOPES.items()
        for prefix, allow in rules
    ]
    conn.executemany(
        "INSERT OR IGNORE INTO role_scope (role, prefix, allow) VALUES (?, ?, ?)", rows
    )
    return len(rows)


#: 写规则的种子播过没有
_WRITE_SEEDED = "role_write_scope_seeded"


def seed_role_write_scopes(conn) -> int:
    """把 ROLE_WRITE_SCOPES 播进 role_write_scope 表——**一个库只播一次**（``meta`` 里记一笔）。

    不能像读规则那样看「表空不空」：管理员把写权限全收回去，表就是空的，下次启动再播一遍等于
    替他把权限又放了出去。
    """
    from canon.core.db import get_meta, set_meta

    if get_meta(conn, _WRITE_SEEDED) == "1":
        return 0
    rows = [(role, prefix, int(allow)) for role, rules in ROLE_WRITE_SCOPES.items() for prefix, allow in rules]
    conn.executemany(
        "INSERT OR IGNORE INTO role_write_scope (role, prefix, allow) VALUES (?, ?, ?)", rows
    )
    set_meta(conn, _WRITE_SEEDED, "1")
    return len(rows)


#: 两张规则表，结构一模一样（写规则「结构与判定全抄 role_scope」）。
_RULE_TABLES = ("role_scope", "role_write_scope")


def _load_rules(conn, table: str) -> dict[str, tuple[Rule, ...]]:
    assert table in _RULE_TABLES
    out: dict[str, list[Rule]] = {}
    for r in conn.execute(f"SELECT role, prefix, allow FROM {table} ORDER BY role, prefix"):
        out.setdefault(r["role"], []).append((r["prefix"], bool(r["allow"])))
    return {role: tuple(rules) for role, rules in out.items()}


def _replace_rules(conn, table: str, role: str, rules: Iterable[Rule]) -> tuple[Rule, ...]:
    assert table in _RULE_TABLES
    if not conn.execute("SELECT 1 FROM role WHERE name = ?", (role,)).fetchone():
        raise UnknownRole(role)
    merged: dict[str, bool] = {}
    for prefix, allow in rules:
        key = normalize_prefix(prefix)
        if not key:
            continue
        # 同一前缀重复给：deny 说话（明确扣掉的意图更强）
        merged[key] = bool(allow) and merged.get(key, True)
    ordered = tuple(sorted(merged.items(), key=lambda kv: (kv[1], kv[0])))
    conn.execute(f"DELETE FROM {table} WHERE role = ?", (role,))
    conn.executemany(
        f"INSERT OR IGNORE INTO {table} (role, prefix, allow) VALUES (?, ?, ?)",
        [(role, prefix, int(allow)) for prefix, allow in ordered],
    )
    return ordered


def load_role_scopes(conn) -> dict[str, tuple[Rule, ...]]:
    """从库里读规则。空库返回空 dict——空即无权，不回退到常量。"""
    return _load_rules(conn, "role_scope")


def set_role_scopes(conn, role: str, rules: Iterable[Rule]) -> tuple[Rule, ...]:
    """改一个角色的可见范围。**运行期硬墙就是这张表**，改完立刻生效。

    两条约束：

    - 只认 ``role`` 表里的角色——拼错一个字就静默少一片可见范围，那种 bug 没人查得出来；
    - 前缀一律规范化（``program/apis/`` 与 ``./program\apis`` 存成同一条），
      否则同一个目录会有两条规则，判定结果取决于谁写在前面。
    """
    return _replace_rules(conn, "role_scope", role, rules)


def rules_for_roles_db(conn, roles: Iterable[str]) -> dict[str, tuple[Rule, ...]]:
    mapping = load_role_scopes(conn)
    return {role: mapping.get(role, ()) for role in roles}


def load_role_write_scopes(conn) -> dict[str, tuple[Rule, ...]]:
    """写规则。空库返回空 dict：非 admin 角色默认没有任何写权限。"""
    return _load_rules(conn, "role_write_scope")


def set_role_write_scopes(conn, role: str, rules: Iterable[Rule]) -> tuple[Rule, ...]:
    """改一个角色的可写目录。约束同 ``set_role_scopes``；**不校验**写规则落不落在可见范围里——
    能写 = 看得见 ∩ 写规则，交集在判定时取。"""
    return _replace_rules(conn, "role_write_scope", role, rules)


def write_rules_for_roles_db(conn, roles: Iterable[str]) -> dict[str, tuple[Rule, ...]]:
    mapping = load_role_write_scopes(conn)
    return {role: mapping.get(role, ()) for role in roles}


def viewer_from_db(
    conn, username: str, *, write_allowed: bool = False, token_name: str | None = None
) -> Viewer | None:
    """按库里的账号与角色规则构造 Viewer。停号或不存在返回 None。

    ``write_allowed`` 由**认证方式**决定（见 ``viewer_for_principal``），这里只透传；
    默认 False——漏传就是只读。
    """
    row = conn.execute(
        "SELECT username, status FROM user WHERE username = ?", (username,)
    ).fetchone()
    if row is None or row["status"] != "active":
        return None
    roles = tuple(
        r["role"]
        for r in conn.execute(
            "SELECT role FROM user_role WHERE username = ? ORDER BY role", (username,)
        )
    )
    return Viewer(
        user_id=username,
        roles=roles,
        scopes=_scopes_tuple(rules_for_roles_db(conn, roles)),
        write_scopes=_scopes_tuple(write_rules_for_roles_db(conn, roles)),
        write_allowed=write_allowed,
        token_name=token_name or None,
    )


def viewer_for_roles_db(conn, roles: Sequence[str], user_id: str | None = None) -> Viewer:
    """按库里的规则给一组角色造 Viewer（管理端预览、CLI、测试用）。只读。"""
    return Viewer(
        user_id=user_id,
        roles=tuple(roles),
        scopes=_scopes_tuple(rules_for_roles_db(conn, roles)),
        write_scopes=_scopes_tuple(write_rules_for_roles_db(conn, roles)),
    )


def viewer_for_principal(conn, principal) -> Viewer | None:
    """认证结果 → Viewer。**这一次请求能不能写由认证方式决定**：

    - 网页会话：可写（写什么仍由写规则管）；
    - API token：看这枚 token 自己的 ``can_write``，并带上备注（署名用）；
    - 其余（将来新加的认证方式）：只读——漏想了就是只读，不是可写。
    """
    if principal.via == "session":
        return viewer_from_db(conn, principal.username, write_allowed=True)
    if principal.via == "api_token":
        return viewer_from_db(
            conn,
            principal.username,
            write_allowed=bool(principal.can_write),
            token_name=principal.token_name,
        )
    return viewer_from_db(conn, principal.username)
