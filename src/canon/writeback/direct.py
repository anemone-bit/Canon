"""MCP 直改：把 ``write_kb`` 的入参翻成变更集交给落库引擎。

本模块只管契约本身——入参形状、上限、权限前置判断、每人每小时的变更集数、返回里补上文档
链接；落库的一切（锁、同步、版本、替换、闸门、署名、push）都在 ``engine.land``。

拒绝一律回 ``{ok: false, code, reason, …}``（可读结果，不抛协议层异常）；``code`` 是
``refusals.CODES`` 里的字符串，``reason`` 文案与 ``ok`` 键不变。
"""

from __future__ import annotations

import datetime
from typing import Any
from urllib.parse import quote

from canon.core.audit import CST
from canon.core.zones import BadPath, normalize_dir
from canon.identity.access import Viewer
from canon.query.docs import get_doc
from canon.writeback import engine, readiness, refusals
from canon.writeback.attribution import Attribution
from canon.writeback.counts import can_write_somewhere
from canon.writeback.proposals import normalize_evidence

MAX_CHANGES = 20
MAX_REPLACEMENTS = 50
MAX_CHANGESETS_PER_HOUR = 60
#: fix round 1 minor 5：message 与 sources 的上限，防一个超长请求体把 commit message 或
#: 审计撑爆。
MAX_MESSAGE_CHARS = 16000
MAX_SOURCES = 50
READ_ONLY = "这枚 token 是只读的：要写库，去 /tokens 签一枚勾了「允许写入」的 token"
NO_GRANT = "你没有任何目录的写权限：改内容请用 submit_contribution 提一条贡献"


def _bad(index: int, message: str) -> dict[str, Any]:
    return {"index": index, "path": None, "message": message}


def split_message(message: str | None) -> tuple[str, str]:
    """message 第一行进 commit 主题，其余进正文。"""
    text = (message or "").replace("\r\n", "\n").strip()
    if not text:
        return "", ""
    first, _, rest = text.partition("\n")
    return first.strip(), rest.strip()


def doc_url(site: str, basename: str) -> str | None:
    return f"{site.rstrip('/')}/doc/{quote(basename)}" if site else None


def over_rate(conn, username: str, *, now: datetime.datetime | None = None) -> bool:
    """每人每小时 60 个变更集（防 agent 失控反复写）：从审计表的 kb_write 数。"""
    since = ((now or datetime.datetime.now(CST)) - datetime.timedelta(hours=1)).astimezone(CST)
    n = conn.execute(
        "SELECT count(*) FROM audit WHERE action = 'kb_write' AND actor = ? AND ts >= ?",
        (username, since.isoformat(timespec="seconds")),
    ).fetchone()[0]
    return n >= MAX_CHANGESETS_PER_HOUR


def _edit(conn, viewer: Viewer, raw: dict[str, Any]) -> tuple[engine.Change | None, str | None]:
    basename = raw.get("basename")
    if not isinstance(basename, str) or not basename.strip():
        return None, "edit 要给 basename"
    base = raw.get("base_version")
    if not isinstance(base, str) or not base.strip():
        return None, "edit 必须带 base_version（get_doc 返回的 version）"
    content, reps = raw.get("content"), raw.get("replacements")
    if (content is None) == (reps is None):
        return None, "content 与 replacements 二选一：给且只给一个"
    if content is not None and not isinstance(content, str):
        return None, "content 要是字符串（整篇，含 frontmatter）"
    pairs: tuple[tuple[str, str], ...] | None = None
    if reps is not None:
        if not isinstance(reps, list) or not reps:
            return None, f"replacements 要给 1 到 {MAX_REPLACEMENTS} 条"
        if len(reps) > MAX_REPLACEMENTS:
            return None, f"replacements 至多 {MAX_REPLACEMENTS} 条（这次 {len(reps)} 条），拆成几次"
        collected = []
        for n, rep in enumerate(reps, 1):
            # ``rep.get("new", "")`` 曾经把「漏给 new」悄悄当成「new 是空串」
            # ——一条写错键名的替换（比如 {"old": "...", "neww": "typo"}）会被当成「把命中的
            # 文字删掉」，静默吃掉整段文字再推送。new 必须真的给出（允许给空字符串表示删除），
            # 缺省一律拒收整个变更集，不帮调用方猜。
            if (
                not isinstance(rep, dict)
                or not isinstance(rep.get("old"), str)
                or not isinstance(rep.get("new"), str)
            ):
                return None, f"第 {n} 条替换要是 {{old: 字符串, new: 字符串}}（new 必须给出，允许空字符串）"
            collected.append((rep["old"], rep["new"]))
        pairs = tuple(collected)
    doc = get_doc(conn, viewer=viewer, basename=basename.strip())
    if doc is None:
        return None, f"{basename.strip()} 不存在，或不在你的可见范围内"
    return engine.Change("edit", doc.path, content=content, replacements=pairs, base_version=base.strip()), None


def _create(raw: dict[str, Any]) -> tuple[engine.Change | None, str | None]:
    directory, filename, content = raw.get("directory"), raw.get("filename"), raw.get("content")
    if not isinstance(directory, str):
        return None, "create 要给 directory（库根下的完整目录，根级给空串）"
    # fix round 1 minor 4：normalize_dir 会把开头的 / 或 \ 悄悄 lstrip 掉（含 UNC 路径，
    # \\server\share 换成 / 之后也是一串前导 /），落点看着像是在库里、实际是调用方自己输错了
    # 绝对路径——这种输入直接拒收，不帮它纠正。
    if directory.startswith("/") or directory.startswith("\\"):
        return None, "directory 写库根下的相对目录，不要以 / 或 \\ 开头（含 UNC 路径，比如 \\\\server\\share）"
    if not isinstance(filename, str) or not filename.strip():
        return None, "create 要给 filename"
    if not isinstance(content, str):
        return None, "create 要给 content（整篇，含 frontmatter）"
    name = filename.strip()
    if "/" in name or "\\" in name:
        return None, "filename 里不许有路径分隔符，目录放进 directory"
    # 「.md 后缀必须是小写」这条规则搬进了 gates.path_problem——
    # engine._precheck 落库前会调它，每个落库渠道（MCP 直改、贡献采纳、提案发布、管理员
    # 直改）都过同一道闸门，不止这一条路。这里不再单独判、也不再拒收，只按大小写不敏感的
    # 方式决定「要不要补后缀」：既不拒绝 "Upper.MD"，也不把它悄悄拼成 "Upper.MD.md"——
    # 原样交给 path_problem 去拦（拦下的消息见 gates.py，两处不重复维护）。
    if not name.lower().endswith(".md"):
        name = f"{name}.md"
    try:
        folder = normalize_dir("" if directory.strip() == "." else directory)
    except BadPath as exc:
        return None, str(exc)
    return engine.Change("create", f"{folder}/{name}" if folder else name, content=content), None


def parse_changes(conn, viewer: Viewer, changes: Any) -> tuple[list[engine.Change], list[dict[str, Any]]]:
    """入参 → 引擎的 Change。任何一项不合规都收进 errors，调用方整组拒绝。

    errors 与引擎同形：``{index, path, message}``；这一层还没解析出路径，``path`` 是 None。
    """
    if not isinstance(changes, list) or not changes:
        return [], [_bad(0, f"changes 要给 1 到 {MAX_CHANGES} 项")]
    if len(changes) > MAX_CHANGES:
        return [], [_bad(0, f"一个变更集最多 {MAX_CHANGES} 项（这次 {len(changes)} 项），拆成几次")]
    out: list[engine.Change] = []
    errors: list[dict[str, Any]] = []
    for i, raw in enumerate(changes, 1):
        if not isinstance(raw, dict):
            errors.append(_bad(i, "每一项都要是对象"))
            continue
        op = raw.get("op")
        if op == "edit":
            change, problem = _edit(conn, viewer, raw)
        elif op == "create":
            change, problem = _create(raw)
        elif op in ("delete", "move"):
            change, problem = None, "删除和移动不走 write_kb，用 propose_edit（kind=delete / move）"
        else:
            change, problem = None, "op 只能是 edit 或 create"
        if problem:
            errors.append(_bad(i, problem))
        else:
            out.append(change)
    return out, errors


def _mask_engine_result(out: dict[str, Any], *, is_admin: bool) -> dict[str, Any]:
    """非 admin 看不到 ``engine.land`` 吐出来的技术细节。

    amendment (a) 只遮住了 ``write()`` 自己那次 ``readiness.state`` 预检——就绪状态按 TTL
    缓存，预检读到的可能是一份「上次查的时候还就绪」的旧结论；``engine.land`` 在锁里永远
    做一次真查，它吐出来的 ``not_ready`` / ``error`` 原因、以及成功但 ``note`` 里夹带 push /
    git 失败细节的情况，都不经过那次预检，是另一条没被遮住的路。

 复审：实际的遮罩规则搬进了 ``readiness.mask_landed_for_viewer``——那份口径要给
    审核流程共用，别在这里单独维护一份、容易跟那边不一致。这个函数留着只是为了
    不动调用方（``write()`` 已经在用 ``_mask_engine_result(..., is_admin=...)`` 这个签名）。
    """
    return readiness.mask_landed_for_viewer(out, is_admin=is_admin)


def write(
    conn,
    settings,
    viewer: Viewer,
    *,
    message: str,
    changes: Any,
    sources: Any = None,
    agent: str | None = None,
    site: str = "",
    todo_id: Any = None,
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    """一次直改 = 一个变更集 = 一个 commit。

    带 ``todo_id`` 就是修一条待修复：调用者必须是认领者，未认领时自动认领；变更集不要求一定改到
    目标文档（修复可能落在别的文档），但会记下；落库成功后贡献变 ``fixed``，提交人收到未读提醒。
    """
    if settings is None:
        return refusals.refuse("error", "服务端没有给出配置，不能写入")
    if viewer.user_id is None:
        return refusals.refuse("unauthenticated", "写入必须署名，先认证")
    if not viewer.write_allowed:
        return refusals.refuse("read_only_token", READ_ONLY)
    # fix round 1 minor 2：NO_GRANT 判在 readiness.state 之前——没有任何写权限的 token，
    # 不该连带触发一次就绪刷新（缓存过期时 readiness.state 会在请求里拿写锁、跑
    # git status / push --dry-run）。反正没有写权限，写回就不就绪也轮不到它管。
    #
    # 这里不能只看 viewer.has_write_grant：它只问写规则本身放不放行，不管那条规则扣的目录
    # 是不是看得见、是不是被路径闸门永远拦死（sensitive/ 一类）——一个角色唯一的写规则如果
    # 配在它看不见的目录上，has_write_grant 仍会回 True，但这枚 token 其实哪里都写不进去。
    # can_write_somewhere 补上这第三环，让这里和 whoami 的 can_write_any 口径一致
    # 。
    if not can_write_somewhere(conn, viewer):
        return refusals.refuse("no_write_grant", NO_GRANT)
    # fix round 1 minor 3 / 5：入参形状在碰 readiness / 写锁之前先校验完——sources 给了非法
    # 类型（不是 list 也不是 None）一律回可读的拒绝，不让 normalize_evidence 替我们抛
    # TypeError（5 or [] 会迭代一个整数）；message / sources 的长度上限同样在这里拦。
    if sources is not None and not isinstance(sources, list):
        return refusals.refuse(
            "invalid",
            "变更集里有 1 处不合规，整组未落库",
            errors=[_bad(0, "sources 要给列表（每项 {kind, value}），或者不给")],
        )
    if isinstance(sources, list) and len(sources) > MAX_SOURCES:
        return refusals.refuse(
            "invalid",
            "变更集里有 1 处不合规，整组未落库",
            errors=[_bad(0, f"sources 至多 {MAX_SOURCES} 条（这次 {len(sources)} 条），拆成几次")],
        )
    # message 不是字符串（MCP 的入参没有类型保证，调用方可能传数字、列表、字典……）
    # ——``split_message`` 会对它调 ``.replace(...)``，非字符串直接 AttributeError 炸出去。
    # 整组拒绝，不让它漏到这里才跪。
    if message is not None and not isinstance(message, str):
        return refusals.refuse(
            "invalid",
            "变更集里有 1 处不合规，整组未落库",
            errors=[_bad(0, "message 要是字符串")],
        )
    if isinstance(message, str) and len(message) > MAX_MESSAGE_CHARS:
        return refusals.refuse(
            "invalid",
            "变更集里有 1 处不合规，整组未落库",
            errors=[_bad(0, f"message 至多 {MAX_MESSAGE_CHARS} 字符（这次 {len(message)} 字符）")],
        )
    # 按 viewer 的身份分流 reason 的文字：非 admin 写手不该看到
    # 工作副本路径、git stderr 这类只有排障的人才用得上的细节——readiness.state 本来就是
    # 按 is_admin 分流文案的，这里不能图省事传默认值（那个默认值是给 CLI 这类本来就以
    # admin 身份跑的调用点用的）。注意这只遮住了这一次预检：engine.land 自己在锁里还会再
    # 真查一遍，那条路单独在下面用 _mask_engine_result 遮。
    state = readiness.state(conn, settings, is_admin=viewer.is_admin)
    if not state["enabled"]:
        return refusals.refuse("writeback_off", state["reason"])
    if not state["ready"]:
        return refusals.refuse("not_ready", f"写回未就绪：{state['reason']}")
    subject, body = split_message(message)
    if not subject:
        return refusals.refuse("invalid", "message 必填：第一行写清改了什么")
    parsed, errors = parse_changes(conn, viewer, changes)
    if errors:
        return refusals.refuse("invalid", f"变更集里有 {len(errors)} 处不合规，整组未落库", errors=errors)
    if over_rate(conn, viewer.user_id, now=now):
        return refusals.refuse("rate_limited", f"每人每小时最多落 {MAX_CHANGESETS_PER_HOUR} 个变更集，歇一会儿再写")
    todo = None
    if todo_id is not None:
        todo, problem = _claim_todo(conn, settings, viewer, todo_id)
        if problem:
            code, reason = problem
            return refusals.refuse(code, reason)
    if todo is None:
        attribution = Attribution(
            change_type="direct",
            author=viewer.user_id,
            edited_by=viewer.user_id,
            agent=agent,
            token_name=viewer.token_name,
        )
    else:
        attribution = Attribution(
            change_type="contribution",
            author=viewer.user_id,
            edited_by=viewer.user_id,
            reported_by=todo.author,
            reviewed_by=todo.reviewed_by,
            agent=agent,
            contribution_id=todo.id,
            token_name=viewer.token_name,
        )
    landed = engine.land(
        conn,
        settings,
        engine.Changeset(
            subject=subject,
            body=body,
            changes=tuple(parsed),
            sources=tuple(normalize_evidence(sources)),
        ),
        attribution,
        viewer=viewer,
    )
    out = _mask_engine_result(landed.as_dict(), is_admin=viewer.is_admin)
    if landed.ok and not landed.pushed:
        # 非 admin 的 note 已被遮成通用句，「是不是推送暂停」靠这个结构化的键；pushed 为真时不出现。
        # 只在 write_kb 这个出口补，不进共享的 Landed.as_dict()（审核台也用它，Web 响应体不能变）
        out["push_paused"] = landed.push_paused
    for f in out.get("files", []):
        f["url"] = doc_url(site, f["basename"])
    if todo is not None:
        if landed.ok:
            from canon.writeback import contributions

            status, problem = contributions.settle(
                conn,
                contributions.mark_fixed,
                todo,
                fixer=viewer.user_id,
                commit=landed.commit,
                note=subject[: contributions.DESCRIPTION_MAX],  # 已经落库了，不能因为备注太长收不了尾
                files=[f.path for f in landed.files],
                touched_target=any(f.basename == todo.target_basename for f in landed.files),
                now=now,
            )
            out["todo"] = {"id": todo.id, "status": status}
            if problem:
                out["note"] = "；".join(filter(None, (out.get("note"), problem)))
        else:
            out["todo"] = {"id": todo.id, "status": "todo"}
    return out


def _claim_todo(conn, settings, viewer: Viewer, todo_id: Any) -> tuple[Any, tuple[str, str] | None]:
    """修待修复之前：它存在且看得见、在待修复池里、没被别人认领——然后由调用者认领。

    拒绝时第二项是 ``(code, reason)``：``claim`` 抛的 ``ContributionError`` 用它挂的 ``kind``
    （no_write_grant / claimed_by_other 等，见 contributions）。
    """
    from canon.writeback import contributions

    try:
        cid = int(todo_id)
    except (TypeError, ValueError):
        return None, ("invalid", "todo_id 要是贡献编号（整数）")
    c = contributions.get(conn, cid)
    if c is None or not contributions.can_see(viewer, c):
        return None, ("not_found", f"待修复 #{cid} 不存在，或不在你的可见范围内")
    if c.status != "todo":
        return None, ("wrong_status", f"贡献 #{cid} 不在待修复池里（当前是 {c.status}）")
    try:
        return contributions.claim(conn, settings, viewer, cid, auto=True), None
    except contributions.ContributionError as exc:
        return None, (refusals.code_of(exc, "error"), str(exc))
