"""站内计数：whoami 与会话载荷里的 counts。

- ``review``：我能审的待审贡献 + 待审提案。贡献按 ``target_dir`` 判「这个目录我有写权限」
  （审核权 = 写权限），不能审自己提的（admin 除外：自批不变）；提案按
  ``proposals.can_review``（涉及目录的另一位写权限者或 admin）；
- ``todo``：我能修的待修复（目录有写权限）；``todo_claimed_by_me``：我认领着的；
- ``mine_unseen``：我提的贡献里有更新还没看的（``author_seen = 0``）。

用 ``write_granted`` 而不是 ``can_write_dir``：拿只读 token 看 whoami 的人，也该知道自己有几条待审。
"""

from __future__ import annotations

import sqlite3

from canon.core.scopes import ALL, ROOT
from canon.identity.access import Viewer
from canon.query.docs import index_dirs
from canon.core.layout import layout_of
from canon.writeback.gates import never_writable
from canon.writeback.proposals import list_reviewable


def counts_for(conn: sqlite3.Connection, viewer: Viewer) -> dict[str, int]:
    out = {"review": 0, "todo": 0, "todo_claimed_by_me": 0, "mine_unseen": 0}
    me = viewer.user_id
    if me is None:
        return out
    # 第二支 OR 只为 mine_unseen 服务：author = me 且 author_seen = 1 的行无论状态是什么都
    # 不会让任何一个计数器变化（下面的循环体对它们一次都不会命中），拉回来没有意义，
    # 徒增一次扫描。
    rows = conn.execute(
        "SELECT status, target_dir, author, claimed_by, author_seen FROM contribution "
        "WHERE status IN ('pending', 'todo') OR (author = ? AND author_seen = 0)",
        (me,),
    ).fetchall()
    for r in rows:
        if r["author"] == me and not r["author_seen"]:
            out["mine_unseen"] += 1
        if r["status"] == "pending":
            if (r["author"] != me or viewer.is_admin) and viewer.write_granted(r["target_dir"]):
                out["review"] += 1
        elif r["status"] == "todo":
            # todo_claimed_by_me 也要过「这个目录我有写权限」这道墙：认领的是一条
            # 自己看不见的目录下的待修复，不该被算进「我认领着的」。
            if viewer.write_granted(r["target_dir"]):
                out["todo"] += 1
                if r["claimed_by"] == me:
                    out["todo_claimed_by_me"] += 1
    out["review"] += len(list_reviewable(conn, viewer, limit=1000))
    return out


def can_write_somewhere(conn: sqlite3.Connection, viewer: Viewer) -> bool:
    """这一次请求能不能真的落笔到某个目录：可写 ∧ 看得见 ∧ 没被路径闸门拦死（
    「能写 = 看得见 ∩ 写规则」交集口径，这里补上第三环）。

    ``Viewer.can_write_any`` 只问「可写 ∧ 有放行的写规则」，不看那条规则扣的目录是不是
    看得见、是不是被路径闸门（``writeback.gates.never_writable``，sensitive/ 等）永远拦死——
    一个角色唯一的写规则如果正好配在它看不见的目录上，或者配在硬墙目录上，
    ``can_write_any`` 仍会回 True，但那枚 token 其实哪里都写不进去。

    这里按「真的存在一个能落笔的目录」重新判一遍：遍历索引里出现过的全部目录
    （``index_dirs``）加上根目录 ``.``，只要有一个 ``viewer.can_write_dir`` 放行
    且不是永远拦着的，就算这一次请求能写点什么。

    先用 ``can_write_any`` 短路：它是必要不充分条件——为 False 时下面那个目录
    扫描必然也是 False，先挡掉能省一次遍历 ``index_dirs``（一次查询 + 92 个目录的判定）。

    只看 ``index_dirs`` 还不够——角色唯一的写规则如果指向一个还没有任何
    文档的新目录（比如刚授权的 ``program/apis/newsvc``），那个目录压根不在索引里，这里会
    误判成 False，但后台「签可写 token」仍按 ``has_write_grant`` 判、会给出 True，两边对不上，
    write_kb 也会在这个目录里新建第一篇时莫名其妙地回「你没有任何目录的写权限」。把写规则
    里**明确放行**的前缀（排除 ``*`` / ``.``——``.`` 已经在基础候选集里，``*`` 不是字面目录，
    交给下面已有的 ``index_dirs`` ∪ ``ROOT`` 兜底）也当成候选目录一并判：可见性与
    ``never_writable``（sensitive/ 等硬墙）的判定一个都不少，只是多给没有文档的新目录一个
    被判到的机会。
    """
    if not viewer.can_write_any:
        return False
    candidates = set(index_dirs(conn))
    candidates.add(ROOT)
    for _, rules in viewer.write_scopes:
        candidates.update(prefix for prefix, allow in rules if allow and prefix not in (ALL, ROOT))
    layout = layout_of(conn)
    return any(viewer.can_write_dir(d) and not never_writable(d, layout) for d in candidates)
