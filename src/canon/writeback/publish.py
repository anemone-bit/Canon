"""把通过审核的提案落回 git（起走落库引擎）。

提案翻成**只有一项的变更集**交给 ``engine.land``——写锁、写前同步、版本比对、闸门、署名、
push 竞争、增量索引、审计，与直改、贡献采纳一模一样。本模块只管提案自己的事：

1. **冲突按版本判**：提交时记下目标文档的 ``base_version``，落库时在锁内比对；没有这一列的
   旧行退回 ``base_commit``（``git log base..HEAD -- 路径``）判定。**绝不自动三方合并。**
2. **commit 用署名行**：``Change-Type: proposal`` + ``Proposal`` / ``Proposed-by`` /
   ``Reviewed-by``（agent 提案再加 ``Agent``）；管理员直接落库是 ``Change-Type: admin`` +
   ``Edited-by``。正文保留「理由」「依据」两段。作者是提案人（管理员直改是管理员），提交者是 Canon Bot。
3. **push 失败不丢**：状态停在 ``approved_pending_push`` 并记下 commit，可重推。
4. 落库人这一次不能写（只读 token）、写锁忙、工作副本未就绪：不是提案的错，状态不动、可重试；
   版本冲突、落点被占、落库时闸门没过、push 被抢先：标 conflict，请提案人基于最新版重提。
5. ``engine.land`` 成功之后，``Landed.commit`` 可能是 None——commit 真的落地了，只是 commit
   之后读新 HEAD 失败（``engine._safe_head`` 兜的那种）。这时按 ``Proposal: <id>`` 署名把
   sha 找回来；连署名都找不到，就老实说「读不到这次的提交号」，不瞎标 merged、也不敢用空
   字符串占位。
"""

from __future__ import annotations

import dataclasses
import sqlite3
import subprocess
from collections.abc import Callable
from pathlib import Path

from canon.core import audit
from canon.core.scopes import dir_for_path
from canon.core.version import content_version
from canon.core.zones import BadPath
from canon.identity.access import Viewer
from canon.indexing.gitsync import BOT_EMAIL, BOT_NAME, GitError, _git, git_run
from canon.writeback import engine, linkrewrite, proposals, readiness
from canon.writeback.attribution import Attribution
from canon.writeback.proposals import Proposal

__all__ = [
    "BOT_EMAIL",
    "BOT_NAME",
    "CONFLICT_NOTE",
    "Conflict",
    "PublishFailed",
    "PushFailed",
    "attribution_for",
    "change_for",
    "changed_since_base",
    "changeset_for",
    "find_landed_commit",
    "mask_publish_failed",
    "mask_push_failed",
    "publish",
    "publish_failed_carries_internals",
    "publish_or_reason",
    "publish_or_refusal",
    "retry_push",
    "source_path_for",
    "target_path_for",
]

CONFLICT_NOTE = (
    "目标文档在提案之后已被改动，或目标位置已被占用，请基于最新版重提（不做自动三方合并）"
)
_VERBS = {"create": "新增", "edit": "更新", "delete": "删除", "move": "移动"}


class Conflict(RuntimeError):
    """目标在提案之后变了 / 落点被占 / 落库时闸门没过 / push 被抢先。提案已标 conflict。"""


class PushFailed(RuntimeError):
    """已 commit 但没推上去（或 commit 落地了但读不到这次的提交号）。提案保持
    approved_pending_push，可重试。"""

    def __init__(self, message: str, commit_sha: str) -> None:
        super().__init__(message)
        self.commit_sha = commit_sha


class PublishFailed(RuntimeError):
    """这一次落不了：落库人不能写、写锁忙、工作副本未就绪、写入中途出错。提案状态不动，可重试。"""

    def __init__(self, message: str, landed: engine.Landed | None = None) -> None:
        super().__init__(message)
        self.landed = landed


def target_path_for(conn: sqlite3.Connection, proposal: Proposal) -> str:
    """提案最终动到的那个路径。move 返回**新**位置，源位置见 source_path_for。"""
    if proposal.kind in ("create", "move"):
        path = proposal.target_path
        if path is None:
            raise ValueError(f"{proposal.kind} 提案没有目标路径")
        return path
    return source_path_for(conn, proposal)


def source_path_for(conn: sqlite3.Connection, proposal: Proposal) -> str:
    """既有文档现在在哪。create 没有源。"""
    row = conn.execute(
        "SELECT path FROM doc WHERE basename = ? AND visibility = 'public'",
        (proposal.target_basename,),
    ).fetchone()
    if row is None:
        raise ValueError(f"目标文档不存在：{proposal.target_basename}")
    return row["path"]


def changed_since_base(kb_root: Path, path: str, base_commit: str | None) -> bool:
    """目标文档在 base_commit 之后**本地历史**里是否变动过——只是个廉价的预检：
    看不出变动不等于真的没变，远端可能已经推了一笔本地还没 fetch 到。权威判定见
    ``_legacy_base_version`` + 引擎在锁内、写前同步之后做的版本比对。
    """
    if not base_commit:
        return False
    try:
        out = _git(
            Path(kb_root), "--literal-pathspecs", "log", "--oneline", f"{base_commit}..HEAD", "--", path
        )
    except GitError:
        # base commit 已不在历史里（rebase / 浅克隆），保守当作冲突。
        return True
    return bool(out.strip())


def _path_exists_at(root: Path, rev: str, path: str) -> bool:
    """这个路径在 ``rev`` 那个时间点存不存在——**不猜 git 的错误文案**（fix round 3）。

    round 2 曾经靠字符串匹配 ``git cat-file`` 的 stderr 猜「是不是压根没有这个路径」
    （``_MISSING_AT_REV``），但 git 对「没有」这件事报法不止一种——复审逮到了一个没覆盖到的
    变体：``fatal: path '…' exists on disk, but not in '<base>'``（路径在工作树/HEAD 里有，
    但在 ``base`` 那个具体提交里没有，常见于 ``base_commit`` 落在一个侧支上、HEAD 早就把它
    删了又恢复的情形）。这种字符串匹配在本地化 git（比如 zh_CN）下更是全面失效。改成先问
    ``git ls-tree``：空输出就是真的没有，不用去猜 git 到底印了哪一句话；``rev`` 本身有问题
    （不是一个合法对象）时 ``ls-tree`` 非零退出，原样抛 ``GitError``——那是「问不出来」，
    交给调用方按临时性故障处理（``PublishFailed``），不是「没有」（``Conflict``）。
    """
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", "--literal-pathspecs", "ls-tree", "--name-only", rev, "--", path],
        cwd=root,
        capture_output=True,
    )
    if proc.returncode != 0:
        raise GitError(
            f"git ls-tree {rev} -- {path} 失败：{proc.stderr.decode('utf-8', 'replace').strip()}"
        )
    return bool(proc.stdout.strip())


def _git_filtered_bytes(root: Path, rev: str, path: str) -> bytes:
    """``git cat-file --filters <rev>:<path>`` 的字节——**不是** ``git show`` 那种仓库里存的
    原始 blob。``core.autocrlf=true`` 时，工作树上的文件是 CRLF，但 git 入库时按 clean
    过滤器转换过，仓库里存的 blob 是 LF；``--filters`` 把同一套 clean/smudge 过滤器（含
    autocrlf）重新套一遍，吐出来的字节才跟 ``target.read_bytes()`` 读到的工作树字节一致
    （旧代码用 ``git show``，拿的是没转换过的 blob，autocrlf 开着时会把一笔其实没变
    的旧行误判成冲突）。不走 ``_git``——那个工具按 UTF-8、``errors="replace"`` 解码成文本，
    拿不准的字节会被悄悄改掉。调用方（``_legacy_base_version``）已经用 ``_path_exists_at``
    确认过这个路径在这个 rev 存在，这里失败就是真的出了别的故障，原样抛 ``GitError``。
    """
    proc = subprocess.run(
        ["git", "--literal-pathspecs", "cat-file", "--filters", f"{rev}:{path}"],
        cwd=root,
        capture_output=True,
    )
    if proc.returncode != 0:
        raise GitError(
            f"git cat-file --filters {rev}:{path} 失败："
            f"{proc.stderr.decode('utf-8', 'replace').strip()}"
        )
    return proc.stdout


def _legacy_base_version(root: Path, path: str, base_commit: str | None) -> str | None:
    """旧行没有 ``base_version`` 列（之前提交的提案）：用 ``base_commit`` 那一版、按
    clean/smudge 过滤器处理过的字节现算一个版本号，交给引擎在锁内（写前同步**之后**）比对
    ——不能只凭本地 ``changed_since_base`` 判，远端可能已经推了一笔、本地还没同步到，那样
    会悄悄覆盖掉别人的修改。

    返回 ``None``：这个路径在那个时间点压根不存在——没法比对，调用方按「读不到基准版本」
    处理，保守当冲突（和原来一样）。判「存不存在」**先问** ``_path_exists_at``，不猜 git 的
    报错文案（fix round 3：原来靠字符串匹配 ``cat-file`` 的 stderr，漏掉了 git 对「路径在
    HEAD 有、在这个具体 base 没有」的另一种报法——``base_commit`` 落在一个侧支上时常见，
    字符串匹配在本地化 git 下还会整体失效）。

    没有 ``base_commit``，或者 ``base_commit``/路径这一步 git 本身出了别的故障（git 挂了、
    过滤器跑崩、磁盘……）呢？前者直接返回 ``None``（和「路径不存在」一样保守当冲突）；
    后者**原样往外抛** ``GitError``——那是临时性故障，不该被判成「这份提案永久冲突」，
    调用方按 ``PublishFailed`` 处理，状态不动，可以重试。
    """
    if not base_commit:
        return None
    if not _path_exists_at(root, base_commit, path):
        return None
    return content_version(_git_filtered_bytes(root, base_commit, path))


def _path_stem(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    return name[:-3] if name.lower().endswith(".md") else name


def _exact_landing_path(proposal: Proposal) -> str | None:
    try:
        return proposal.target_path
    except BadPath:
        return None


def _touched_paths(root: Path, sha: str) -> set[str]:
    """这个 commit 改动过的文件路径（原始、未转义）。

    git 默认的 ``core.quotepath`` 会把非 ASCII 文件名转义成一串八进制转义序列
    （形如 ``"program/databases/crm-\\345\\272...".md"``），不带 ``-z`` 的逐行输出又会被
    这层转义坑掉——中文文件名的提案因此永远核对不过、被误判成「没找到」，重推时白白
    再落一次。``-z``（配 ``-c core.quotepath=false`` 双保险）吐原始字节、NUL 分隔，不转义。

    git 本身出错（commit 不在历史里、仓库坏了……）**原样往外抛**——这是「问不出来」，
    不能被 ``_commit_touches_proposal`` 悄悄吞成「没碰过」。
    """
    out = _git(root, "-c", "core.quotepath=false", "show", "--name-only", "-z", "--format=", sha)
    return {p for p in out.split("\0") if p}


def _commit_touches_proposal(root: Path, sha: str, proposal: Proposal) -> bool:
    """这个 commit 是否真的动到了这条提案该动的东西：防 id 复用——数据库重建之后，
    同一个整数提案 id 可能曾经对应过另一条历史提案，按署名查到的提交未必是这一条的。

    create / move：核对**精确落点**——从提案自己的 zone / dir / filename 算出来
    （``proposal.target_path``），不查当前索引：索引可能已经因为这次落库而变了（陈旧）。
    edit / delete：按提案目标的名字核对。各目录的 README 这类重名文档，名字就是去掉 .md 的路径，
    直接比路径；其余全库唯一（``unique_filename`` 闸门），比文件名。
    """
    touched = _touched_paths(root, sha)
    if proposal.kind in ("create", "move"):
        path = _exact_landing_path(proposal)
        return path is not None and path in touched
    name = proposal.target_basename
    if not name:
        return False
    if "/" in name:
        return f"{name}.md" in touched
    return name in {_path_stem(p) for p in touched}


def find_landed_commit(conn: sqlite3.Connection, settings, proposal: Proposal) -> str | None:
    """按 ``Proposal: <id>`` 署名在历史里查一遍，并核实真的动过这条提案该落的东西。

    ``conn`` 眼下用不上（核对只看提案自己的静态字段，不查索引）——留着是为了和本模块里其它
    拿 ``(conn, settings, proposal)`` 的函数签名一致；worker 复用这个函数确认一条
    待重推的提案是不是其实已经落库了。

    git 本身出错（``engine.find_commit_with_trailer`` 或核对这一步的 ``GitError``）**原样
    往上抛**——这是「问不出来」，不是「没有」，调用方不能把它当「没找到」处理（不能
    ``clear_commit``、不能重新落一次）。真正的「没有」只有两种：署名压根不存在，
    或者查到了但不是这条提案的（八成是 id 复用）：动的东西对不上，或者提案提交之前就有了。
    """
    root = Path(settings.kb_root)
    sha = engine.find_commit_with_trailer(root, "Proposal", proposal.id)
    if sha is None or not _commit_touches_proposal(root, sha, proposal):
        return None
    base = proposal.base_commit
    if base and git_run(root, "merge-base", "--is-ancestor", sha, base).returncode == 0:
        return None
    return sha


def change_for(conn: sqlite3.Connection, proposal: Proposal) -> engine.Change:
    """提案 → 变更集里的一项。目标文档已不在索引里时抛 ValueError。"""
    if proposal.kind == "create":
        return engine.Change("create", target_path_for(conn, proposal), content=proposal.content)
    source = source_path_for(conn, proposal)
    if proposal.kind == "edit":
        return engine.Change("edit", source, content=proposal.content, base_version=proposal.base_version)
    if proposal.kind == "delete":
        return engine.Change("delete", source, base_version=proposal.base_version)
    if proposal.kind == "move":
        return engine.Change(
            "move", source, new_path=target_path_for(conn, proposal), base_version=proposal.base_version
        )
    raise ValueError(f"未知的提案类型：{proposal.kind}")


def changeset_for(
    conn: sqlite3.Connection, proposal: Proposal, *, kb_root: Path | None = None
) -> engine.Changeset:
    """提案 → 变更集。给了 ``kb_root`` 的移动，它自己的相对链接按新位置重算；勾了 rewrite_links 的再加上
    各反链文档的 edit。同一个变更集 = 同一个 commit。"""
    change = change_for(conn, proposal)
    name = Path(change.new_path or change.path).name
    body = f"理由：\n{proposal.rationale.strip()}"
    if proposal.kind == "move" and kb_root is not None and change.new_path:
        moved, count = linkrewrite.moved_content(conn, kb_root, source_path=change.path, new_path=change.new_path)
        if moved is not None:
            change = dataclasses.replace(change, content=moved)
            body += f"\n\n正文里的 {count} 处相对链接按新位置重算了。"
    extra: tuple[engine.Change, ...] = ()
    if proposal.kind == "move" and proposal.rewrite_links and kb_root is not None and change.new_path:
        extra = tuple(
            linkrewrite.rewrite_changes(
                conn,
                kb_root,
                proposal.target_basename or "",
                source_path=change.path,
                new_path=change.new_path,
            )
        )
        if extra:
            body += f"\n\n一起改写了 {len(extra)} 篇文档里指向它的链接。"
    return engine.Changeset(
        subject=f"{_VERBS.get(proposal.kind, '变更')} {name}（提案 #{proposal.id}）",
        body=body,
        sources=tuple(proposal.evidence_refs),
        changes=(change, *extra),
    )


def attribution_for(proposal: Proposal, viewer: Viewer, change_type: str) -> Attribution:
    agent = proposal.agent_name if proposal.author_kind == "agent" else None
    if change_type == "admin":
        # author / Edited-by 必须是当初做直改的那个管理员（审核通过时 _apply_now 把
        # 他记进了 reviewed_by），不是现在这次调用的 viewer——重推这一条的可能是另一个
        # admin，署名不能因为谁帮着重推就变成谁。只有这一列压根没有值（极旧的行、或者
        # 不是走 _apply_now 这条路）才退回 viewer 自己。
        applier = proposal.reviewed_by or viewer.user_id or proposal.author
        return Attribution(
            change_type="admin",
            author=applier,
            edited_by=applier,
            proposal_id=proposal.id,
            agent=agent,
        )
    return Attribution(
        change_type="proposal",
        author=proposal.author,
        proposed_by=proposal.author,
        reviewed_by=proposal.reviewed_by,
        proposal_id=proposal.id,
        agent=agent,
    )


def _conflict_note(landed: engine.Landed) -> str:
    gates = [
        r["message"]
        for rep in landed.gate_report
        for r in rep["results"]
        if not r["ok"] and r["level"] == "error"
    ]
    if gates:
        return f"落库时闸门没过：{'；'.join(gates)}。请基于最新版重提"
    if landed.code == "rejected" and landed.errors:
        return f"落库时不合规：{'；'.join(e['message'] for e in landed.errors)}。请基于最新版重提"
    return CONFLICT_NOTE


def _note_if_skipped(conn: sqlite3.Connection, proposal_id: int, result: Proposal, wanted: str) -> bool:
    """guarded ``mark_*``（``proposals.mark_merged`` / ``mark_conflict`` / ``mark_committed``）
    可能因为并发竞争静默空操作：``result.status`` 不是 ``wanted`` 就说明这一次
    没真的生效——哪怕我们这次落库 / 重推本身是成功的，数据库那一行可能已经被另一次并发的
    publish / retry_push 抢先改到了别的状态。调用方不能装作什么都没发生，记一笔
    ``proposal_state_skipped`` 留痕；返回这一次到底生效没有，调用方按需决定还要不要再记一条
    「成功」的审计（比如 ``proposal_merged``——那条审计断言了「现在是 merged」，没生效就不能记）。
    """
    if result.status == wanted:
        return True
    audit.record_done(
        conn,
        actor="system",
        action="proposal_state_skipped",
        detail={"id": proposal_id, "wanted": wanted, "actual": result.status},
    )
    return False


def _mark_landed(
    mark: Callable[[sqlite3.Connection, int, str], Proposal], conn: sqlite3.Connection, proposal_id: int, sha: str
) -> Proposal:
    """落库之后改提案状态。内容已经在库里：状态写不进去（库正忙）不能说成没落库，停在待推送，
    worker 或重推会按署名认回来。"""
    try:
        return mark(conn, proposal_id, sha)
    except sqlite3.OperationalError as exc:
        raise PushFailed("已通过并落库，但状态没能写进数据库，稍后会自动补上", sha) from exc


def publish(
    conn: sqlite3.Connection,
    settings,
    proposal: Proposal,
    viewer: Viewer,
    *,
    change_type: str = "proposal",
    push: bool = True,
) -> str:
    """落库。成功返回 commit sha；失败按种类抛 ``Conflict`` / ``PushFailed`` / ``PublishFailed``。

    ``viewer`` 是**落库人**（审核通过的人，或直接落库的 admin）：写权限按他判。
    """
    if proposal.status != "approved_pending_push":
        raise ValueError(f"只有已通过待推送的提案能落库，当前是 {proposal.status}")
    if change_type not in ("proposal", "admin"):
        raise ValueError(f"提案的 Change-Type 只能是 proposal 或 admin：{change_type}")
    try:
        changeset = changeset_for(conn, proposal, kb_root=Path(settings.kb_root))
    except (ValueError, BadPath) as exc:
        note = f"{CONFLICT_NOTE}（{exc}）"
        _note_if_skipped(conn, proposal.id, proposals.mark_conflict(conn, proposal.id, note), "conflict")
        raise Conflict(note) from exc
    change = changeset.changes[0]
    # 改写反链时变更集不止一项：每一项都要落库人能写
    for path in [p for item in changeset.changes for p in (item.path, item.new_path)]:
        if path and not viewer.can_write_dir(dir_for_path(path)):
            raise PublishFailed(
                f"你这次的身份不能写 {dir_for_path(path)}（只读 token，或没有这个目录的写权限）"
            )
    root = Path(settings.kb_root)
    if proposal.kind != "create" and change.base_version is None:
        # 旧行没有 base_version 列（之前提交的提案）。``changed_since_base`` 只是个廉价
        # 预检——它只看得见**本地**历史，远端可能已经推了一笔本地还没 fetch 到，看不出变动
        # 不等于真的没变。真正权威的判定必须在锁内、写前同步**之后**做：这里把
        # base_commit 那一版的内容现算一个版本号，塞进 Change.base_version，交给引擎在
        # 同步之后对着实际内容比对。
        if changed_since_base(root, change.path, proposal.base_commit):
            _note_if_skipped(
                conn, proposal.id, proposals.mark_conflict(conn, proposal.id, CONFLICT_NOTE), "conflict"
            )
            raise Conflict(CONFLICT_NOTE)
        try:
            legacy_version = _legacy_base_version(root, change.path, proposal.base_commit)
        except GitError as exc:
            # 读基准版本这一步本身出了别的故障（git 挂了、过滤器跑崩……）——这不是
            # 「这份提案冲突」，是临时性的，状态不动，可以重试，不该判成永久冲突。
            raise PublishFailed(f"读不到旧行的基准版本，暂时没法判断是否冲突：{exc}") from exc
        if legacy_version is None:
            # 读不出当时那一版（没有 base_commit，或者这个路径在那个时间点压根不存在）：
            # 不能当「没有基准就是没变」，保守当冲突。
            _note_if_skipped(
                conn, proposal.id, proposals.mark_conflict(conn, proposal.id, CONFLICT_NOTE), "conflict"
            )
            raise Conflict(CONFLICT_NOTE)
        change = dataclasses.replace(change, base_version=legacy_version)
        # 改写反链的移动变更集不止第一项：重建时保住后面的反链 edit（漂移扫描），
        # 不然旧行那条路会把它们悄悄丢掉——移动照落、反链不改
        changeset = dataclasses.replace(changeset, changes=(change, *changeset.changes[1:]))

    # admin 提交时覆盖过的那几道闸门（gate_report 里留着 error），落库时只放行这几道；
    # 落库那一刻新冒出来的 error 照样拦。路径闸门引擎永远不放行
    override = frozenset(
        g["gate"] for g in proposal.gate_report if not g.get("ok") and g.get("level") == "error"
    )
    landed = engine.land(
        conn,
        settings,
        changeset,
        attribution_for(proposal, viewer, change_type),
        viewer=viewer,
        override_gates=override,
        push=push,
    )
    where = change.new_path or change.path
    if landed.ok:
        # Landed.commit 可能是 None——commit 真落地了，只是 commit 之后读新 HEAD 失败
        # （engine._safe_head 兜的那种）。按署名把 sha 找回来；这一步不管 push 是否
        # 成功都要做在最前面：push 失败但读不到 sha，和 push 成功但读不到 sha，都要先
        # 把 sha 补上，后面的判断才有意义。
        sha = landed.commit
        if sha is None:
            try:
                sha = find_landed_commit(conn, settings, proposal)
            except GitError as exc:
                # 问不出来，不是「没有」——不能标 merged，也不能当没发生过，
                # 状态不动，留给下一次重推再问一遍。
                raise PushFailed(f"已落库，但核实这次的提交号时 git 出错：{exc}", "") from exc
        if sha is None:
            if landed.pushed:
                # 已经落库并且真的推上去了，只是暂时确认不到这次的提交号——这不是
                # push 失败，措辞与审计动作都不能说成「没推上去」。
                audit.record_done(
                    conn,
                    actor="system",
                    action="proposal_sha_unknown",
                    detail={"id": proposal.id, "commit": None, "note": (landed.reason or "")[:200]},
                )
                raise PushFailed(
                    "已落库并推送成功，但暂时核实不到这次的提交号；下次重推会自动按署名找回", ""
                )
            audit.record_done(
                conn,
                actor="system",
                action="proposal_push_failed",
                detail={"id": proposal.id, "commit": None, "error": (landed.reason or "")[:200]},
            )
            suffix = f"：{landed.reason}" if landed.reason else ""
            raise PushFailed(f"已落库，但读不到这次的提交号{suffix}；稍后重推会按署名找回", "")
        if push and not landed.pushed:
            committed = _mark_landed(proposals.mark_committed, conn, proposal.id, sha)
            _note_if_skipped(conn, proposal.id, committed, "approved_pending_push")
            audit.record_done(
                conn,
                actor="system",
                action="proposal_push_failed",
                detail={"id": proposal.id, "commit": sha, "error": (landed.reason or "")[:200]},
            )
            raise PushFailed(landed.reason or "推送失败", sha)
        merged = _mark_landed(proposals.mark_merged, conn, proposal.id, sha)
        if _note_if_skipped(conn, proposal.id, merged, "merged"):
            audit.record_done(
                conn,
                actor="system",
                action="proposal_merged",
                detail={"id": proposal.id, "commit": sha, "path": where, "pushed": landed.pushed},
            )
        return sha
    if landed.code in ("conflict", "push_conflict", "rejected"):
        note = _conflict_note(landed)
        _note_if_skipped(conn, proposal.id, proposals.mark_conflict(conn, proposal.id, note), "conflict")
        raise Conflict(note)
    raise PublishFailed(landed.reason or "落库失败", landed)


def retry_push(conn: sqlite3.Connection, settings, proposal: Proposal, viewer: Viewer) -> str:
    """重推一条「已通过待推送」的提案。

    没 commit 过（没记下 commit_sha）不代表内容真没落库——``publish`` 在 commit 已经落地
    但读不到这次的提交号时，就是不记 commit_sha、直接报错（见上）；commit 与
    ``mark_committed`` 之间崩溃也会留下同样的局面。所以先按 ``Proposal: <id>`` 署名找一遍：
    找到了说明内容已经在历史里，先把 commit_sha 补上（并记一笔 ``proposal_commit_recovered``
    审计），再走「commit 过」那条路（``engine.push_pending``，推上去后再按署名确认一次
    sha 标 merged）；真的什么都没找到，才整条再落一次——重新落库要带上**原来**的
    ``Change-Type``（管理员直改重推，必须还是 ``admin`` + ``Edited-by``，不能滑成
    ``proposal``）。

    commit 过 → 把工作副本里没推出去的提交推上去，推上去后再按署名找回 sha——中间可能
    rebase 过，sha 变了。按署名找不到（那次提交已不在历史里，例如 ``repair
    --discard-unpushed`` 丢了）→ 内容根本不在库里，不能凭旧 sha 标 merged：清掉记下的
    commit，整条再落一次。

    按署名查历史这两步，``git`` 本身出错（``GitError``）一律转成 ``PushFailed``、状态不动
    ——「问不出来」不是「没有」，不能 ``clear_commit``、更不能趁机重新落一次。
    """
    if proposal.status != "approved_pending_push":
        raise ValueError(f"当前状态是 {proposal.status}，无需重推")
    change_type = proposal.change_type or "proposal"
    if not proposal.commit_sha:
        try:
            found = find_landed_commit(conn, settings, proposal)
        except GitError as exc:
            raise PushFailed(f"核对历史提交时 git 出错：{exc}", "") from exc
        if found is None:
            return publish(conn, settings, proposal, viewer, change_type=change_type)
        proposal = proposals.mark_committed(conn, proposal.id, found)
        if _note_if_skipped(conn, proposal.id, proposal, "approved_pending_push"):
            audit.record(
                conn,
                actor="system",
                action="proposal_commit_recovered",
                detail={"id": proposal.id, "commit": found},
            )
    result = engine.push_pending(conn, settings)
    if not result.pushed:
        raise PushFailed(result.reason or "仍然推不上去", proposal.commit_sha or "")
    try:
        sha = find_landed_commit(conn, settings, proposal)
    except GitError as exc:
        raise PushFailed(f"核对历史提交时 git 出错：{exc}", proposal.commit_sha or "") from exc
    if sha is None:
        audit.record(
            conn,
            actor="system",
            action="proposal_commit_lost",
            detail={"id": proposal.id, "commit": proposal.commit_sha},
        )
        return publish(
            conn, settings, proposals.clear_commit(conn, proposal.id), viewer, change_type=change_type
        )
    merged = _mark_landed(proposals.mark_merged, conn, proposal.id, sha)
    if _note_if_skipped(conn, proposal.id, merged, "merged"):
        audit.record_done(
            conn,
            actor="system",
            action="proposal_merged",
            detail={"id": proposal.id, "commit": sha, "retried": True},
        )
    return sha


# ── 落库失败的原因怎么说 ──
def publish_failed_carries_internals(exc: PublishFailed) -> bool:
    """这条 ``PublishFailed`` 是不是带着引擎 / git 的内部细节：

    - ``exc.landed`` 非空：``engine.land`` 真查出来的 ``not_ready`` / ``error`` 结果——工作
      副本路径、OSError 原始信息都可能在里面（``publish()`` 只在这一种情况下会传 ``landed``）；
    - 由 ``GitError`` 链出来的（``raise ... from exc``，比如读旧行基准版本失败那条）：带着
      git stderr。

    其余情况（比如「你这次的身份不能写……」这类识别到的身份/状态拒绝）是内容层面的话，
    admin 与非 admin 该看到同一句，不该被遮。
    """
    if exc.landed is not None:
        return True
    return isinstance(exc.__cause__, GitError)


def mask_publish_failed(exc: PublishFailed, *, is_admin: bool) -> str:
    detail = f"落库失败：{exc}"
    if is_admin or not publish_failed_carries_internals(exc):
        return detail
    return readiness.GENERIC_PUBLISH_FAILURE_REASON


def mask_push_failed(exc: PushFailed, *, is_admin: bool) -> str:
    # PushFailed 的消息本身已经是完整的句子（已 commit 没推上去 / 已推送成功但读不到提交号 /
    # 核实时 git 出错……），不能再拿一句定死的「没推上去」糊在前面——那句话在「其实已经推上去
    # 了」那种情况下是反的。内容已经真的落库了，非 admin 的通用提示不能说成
    # 「落库暂时失败」（GENERIC_PUBLISH_FAILURE_REASON）——那和已经发生的事实矛盾。
    if isinstance(exc.__cause__, sqlite3.OperationalError):
        return str(exc)  # _mark_landed 那一句：没有内部细节，也不是推送的事
    detail = f"{exc}（可以重推）"
    return readiness.public_reason(
        detail, is_admin=is_admin, generic=f"{readiness.GENERIC_PUSH_RETRY_REASON}（可以重推）"
    )


def publish_or_refusal(
    conn: sqlite3.Connection,
    settings,
    proposal: Proposal,
    viewer: Viewer,
    *,
    change_type: str = "proposal",
) -> tuple[str, str] | None:
    """落库，失败不抛，回 ``(code, 给人看的原因)``；成功回 None（审核台与 MCP 的 review_proposal 共用）。

    几种失败各有归宿：冲突已把状态标成 conflict（``conflict``）；push 失败停在 approved_pending_push
    可重推（``pending_push``）；这一次落不了（只读 token、写锁忙、工作副本未就绪）状态不动，原话给出来
    （``publish_failed``）——否则没人猜得到；git 自己出错是 ``error``。
    带引擎 / git 内部细节的按 ``viewer.is_admin`` 遮，``code`` 不受遮蔽影响。
    """
    try:
        publish(conn, settings, proposal, viewer, change_type=change_type)
    except Conflict as exc:
        return "conflict", str(exc) or "目标在提案之后被改动过，或落点已被占用；请基于最新版重提。"
    except PushFailed as exc:
        return "pending_push", mask_push_failed(exc, is_admin=viewer.is_admin)
    except PublishFailed as exc:
        return "publish_failed", mask_publish_failed(exc, is_admin=viewer.is_admin)
    except GitError as exc:
        return "error", readiness.public_reason(
            f"落库失败：{exc}", is_admin=viewer.is_admin, generic=readiness.GENERIC_PUBLISH_FAILURE_REASON
        )
    return None


def publish_or_reason(
    conn: sqlite3.Connection,
    settings,
    proposal: Proposal,
    viewer: Viewer,
    *,
    change_type: str = "proposal",
) -> str | None:
    """同 ``publish_or_refusal``，只回原因那一半（给 Web 审核台用，那边的响应体不带 code）。"""
    refused = publish_or_refusal(conn, settings, proposal, viewer, change_type=change_type)
    return refused[1] if refused else None
