"""canon 命令行入口。"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from canon.core import appconfig
from canon.core.config import Settings, environ, find_env_file
from canon.core.db import connect, get_meta, init_schema
from canon.core.layout import META_LAYOUT_ERROR
from canon.identity.access import viewer_for_roles_db
from canon.indexing.gitsync import GitError
from canon.indexing.indexer import Indexer, is_current
from canon.query.export import export_zip
from canon.query.health import broken_links, missing_frontmatter, stale_docs
from canon.query.search import Fts5SearchBackend
from canon.query.synonyms import _HAN_RE
from canon.query.synonyms import overview as synonyms_overview
from canon.query.synonyms import report as synonyms_report
from canon.starter import with_key


def _settings(args) -> Settings:
    env = dict(environ())
    if args.kb_root:
        env["CANON_KB_ROOT"] = str(args.kb_root)
    if args.db:
        env["CANON_DB_PATH"] = str(args.db)
    return with_key(Settings.from_env(env))


def _open(args):
    """命令行用的 ``(settings, conn)``。settings 是后台设置叠在环境变量上之后的，与线上服务看到的一致。

    ``serve`` 不走这里：它要把**叠加前**的那份交给应用与后台线程（它们每次自己现取叠加后的）。
    """
    base = _settings(args)
    conn = connect(base.db_path)
    init_schema(conn)
    return appconfig.effective(conn, base), conn


def _index(conn, settings, *, fresh: bool = False) -> str:
    """全量建一次索引，返回一行结果。规范写错之类不致命的问题一并印出来。``fresh``：没变的文档也重新分词。"""
    from canon.starter import commit_of
    from canon.writeback.lock import kb_write_lock

    with kb_write_lock(settings.lock_path):
        sha = commit_of(settings.kb_root)
        stats = Indexer(conn).full_rebuild(settings.kb_root, commit_sha=sha, fresh=fresh)
    for problem in stats.errors:
        print(f"⚠ {problem}", file=sys.stderr)
    return (
        f"索引完成：{stats.docs} 篇 · {stats.links} 链接（断链 {stats.broken_links}）· "
        f"{stats.services} 服务 / {stats.service_edges} 边 · commit {sha or '无（不是 git 仓库）'}"
    )


def _first_run(base: Settings, conn) -> tuple[Settings, list[str]]:
    """空着起服务只会让人对着一个空站发呆：缺什么补什么。返回补齐主密钥后的设置，和要告诉部署的人的几行。"""
    from canon import starter

    lines = starter.create(base)
    empty = conn.execute("SELECT 1 FROM doc LIMIT 1").fetchone() is None
    commit = starter.commit_of(base.kb_root)
    # 不是 git 仓库的目录没有 commit 可比，停机期间改了什么看不出来：每次启动都重建一遍。
    # commit 对不上也重建：停机期间拉过新版本，或者换了个知识库目录，索引里还是上一个的内容。
    # 升级后分词、解析的规则变了同样要重建
    aligned = commit is not None and commit == get_meta(conn, "commit_sha") and is_current(conn)
    if Path(base.kb_root).is_dir() and (empty or not aligned):
        lines.append(_index(conn, base))
    elif empty:
        lines.append(f"⚠ 知识库还没有内容：{base.kb_root}")
    base, key_lines = starter.ensure_key(conn, base)
    return base, [*lines, *key_lines, *starter.ensure_admin(conn, base)]


def cmd_init(args) -> int:
    """准备好一个能站内编辑的知识库：空目录放起步内容，已有的目录建成 git 仓库、配上远端。"""
    from canon import starter

    settings = _settings(args)
    try:
        for line in starter.create(settings) or starter.adopt(settings):
            print(line)
        conn = connect(settings.db_path)
        init_schema(conn)
        for line in (_index(conn, settings), *starter.ensure_key(conn, settings)[1], *starter.ensure_admin(conn, settings)):
            print(line)
    except starter.StarterError as exc:
        print(f"没做成：{exc}", file=sys.stderr)
        return 1
    return 0


def cmd_bootstrap(args) -> int:
    """容器入口第一步：bare 仓库、钩子、线上副本、索引。失败退出码 1，容器不往下起。"""
    from canon.gitserve.bootstrap import BootstrapError, bootstrap

    try:
        lines = bootstrap(_settings(args))
    except BootstrapError as exc:
        print(f"bootstrap 失败：{exc}", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 0


def cmd_hook(args) -> int:
    """bare 仓库钩子的入口：由 bootstrap 写的一行 shell 调。输出会以 remote: 回显给推送方。"""
    import os

    from canon.gitserve import hooks

    pusher = os.environ.get("REMOTE_USER", "")
    options = hooks.push_options(os.environ)
    quarantine = hooks.detach_git_env(os.environ)
    updates = hooks.parse_updates(sys.stdin.read())
    settings = dataclasses.replace(_settings(args), bare_repo=Path(args.bare).resolve())

    def open_conn():
        conn = connect(settings.db_path)
        init_schema(conn)
        return conn

    if args.which == "pre-receive":
        result = hooks.pre_receive(
            settings, updates, pusher=pusher, options=options, quarantine=quarantine, open_conn=open_conn
        )
    else:
        result = hooks.post_receive(settings, updates, pusher=pusher, options=options, open_conn=open_conn)
    for line in result.lines:
        print(line)
    sys.stdout.flush()
    return result.code


def cmd_index(args) -> int:
    from canon.writeback.lock import WriteBusy

    settings, conn = _open(args)
    try:
        print(_index(conn, settings, fresh=True))
    except WriteBusy as exc:
        print(f"{exc}（等了 30 秒还没轮到）", file=sys.stderr)
        return 1
    return 0


def cmd_sync(args) -> int:
    """写前同步：与站内落库共用 ``writeback.sync``——同一把锁、同一套快进 / rebase 规矩。

    post-receive 钩子调的就是它；落库正在进行时它会排队，等落库写完。
    """
    from canon.starter import commit_of
    from canon.writeback.lock import WriteBusy
    from canon.writeback.sync import NotReady, sync

    settings, conn = _open(args)
    try:
        if commit_of(settings.kb_root) is None:  # 普通目录：没有历史可比，重建一遍就是同步
            print(_index(conn, settings))
            return 0
        result = sync(conn, settings)
    except WriteBusy as exc:
        print(f"{exc}（等了 30 秒还没轮到）", file=sys.stderr)
        return 1
    except NotReady as exc:
        print(f"同步停下了：{exc}", file=sys.stderr)
        return 1
    except GitError as exc:
        print(f"git 同步失败，继续服务在旧索引上：{exc}", file=sys.stderr)
        return 1
    if result.fetch_error:
        print(f"git fetch 失败，继续服务在旧索引上：{result.fetch_error}", file=sys.stderr)
        return 1
    head = result.after
    if result.indexed == "none":
        print(f"已是最新：commit {head}")
    elif result.indexed == "full":
        docs = result.stats.docs if result.stats else 0
        print(f"无基线，已全量重建：{docs} 篇 · commit {head}")
    else:
        stats = result.stats
        start = (result.indexed_from or result.before)[:8]
        print(f"增量完成：{stats.docs} 篇 · 断链 {stats.broken_links} · {start} → {head[:8]}")
    if result.rebased:
        print(f"另有 {result.rebased} 个还没推出去的本地提交已接到远端之上，等下一次落库或重推")
    return 0


def cmd_search(args) -> int:
    _, conn = _open(args)
    outcome = Fts5SearchBackend(conn).search(
        args.query,
        zone=(args.zone[0] if args.zone else None),
        service=args.service,
        evidence=args.evidence,
        stale_before=args.stale_before,
        limit=args.limit,
        exact=args.exact,
    )
    hits = outcome.hits
    # --json 的 stdout 保持纯 list 契约（有脚本在吃）；同义词扩展与降级提示都走 stderr。
    if outcome.expanded:
        said = "；".join(f"{e.term} → {'、'.join(e.synonyms)}" for e in outcome.expanded)
        print(
            f"[提示] 已按同义词扩展：{said}（多找到 {outcome.synonym_count} 篇）；加 --exact 只搜原词",
            file=sys.stderr,
        )
    if outcome.match == "subset":
        print(
            f"[提示] 没有同时包含全部检索词的文档，已忽略：{'、'.join(outcome.dropped)}",
            file=sys.stderr,
        )
    elif outcome.match == "any":
        print("[提示] 已放宽到任一命中（OR）", file=sys.stderr)
    if args.json:
        print(json.dumps([h.as_dict() for h in hits], ensure_ascii=False, indent=2))
        return 0
    if not hits:
        print("无结果")
        return 0
    for h in hits:
        p = h.provenance
        flags = "✓已核实" if p.verified else "⚠未核实"
        if p.stale:
            flags += " · ⏳可能过时"
        if h.via_synonym:
            flags += " · 同义词命中"
        meta = " · ".join(x for x in (h.zone, h.service, p.evidence, p.updated) if x)
        print(f"{h.title}\n  {p.path}\n  [{p.layer}] {flags} · {meta}\n  {h.snippet}\n")
    return 0


def cmd_health(args) -> int:
    _, conn = _open(args)
    if error := get_meta(conn, META_LAYOUT_ERROR):
        print(f"## canon.toml 没有生效，还在用上一版：{error}")
    if args.report in ("broken", "all"):
        rows = broken_links(conn)
        print(f"## 断链 {len(rows)} 处")
        for r in rows[: args.limit]:
            target = r.target_raw if r.form == "rel" else f"[[{r.target_raw}]]"
            print(f"  {r.src_path}:{r.line}  →  {target}")
    if args.report in ("frontmatter", "all"):
        rows = missing_frontmatter(conn)
        print(f"## frontmatter 问题 {len(rows)} 篇")
        for r in rows[: args.limit]:
            print(f"  {r.path}  —  {r.reason}")
    if args.report in ("stale", "all"):
        rows = stale_docs(conn, days=args.days)
        print(f"## 超过 {args.days} 天没有核对 {len(rows)} 篇")
        for r in rows[: args.limit]:
            print(f"  {r.path}  —  updated {r.updated or '缺失'}（{r.days_stale or '?'} 天）")
    return 0


def cmd_synonyms(args) -> int:
    """检索同义词表的概况与问题清单；``--report`` 再逐组核对。只读索引，不走可见范围。"""
    _, conn = _open(args)
    o = synonyms_overview(conn)
    if not o["exists"]:
        print(f"还没有同义词表：在知识库根级建 {o['path']}（写法见 docs/conventions.md「同义词表」）")
        return 0
    print(f"同义词表 {o['path']}：{o['groups']} 组、{o['terms']} 个词")
    if o["issues"]:
        print(f"## 问题 {len(o['issues'])} 条")
        for issue in o["issues"]:
            print(f"  {_issue_where(issue)}：{issue['problem']}")
    else:
        print("没有问题")
    if args.report:
        for group in synonyms_report(conn):
            print()
            _print_group(group)
    return 0


def _issue_where(issue: dict) -> str:
    """一条问题出在哪：整篇解析失败的那条表、行都是 0，说「整篇」。"""
    if issue["table"] == 0:
        return "整篇"
    where = f"第 {issue['table']} 张表第 {issue['row']} 行"
    return f"{where}「{issue['term']}」" if issue["term"] else where


def _far_apart(literal: int, phrase: int) -> bool:
    """字面与短语两个篇数差得多：至少差 3 篇，且差超过大的那个的一半。"""
    gap = abs(literal - phrase)
    return gap >= 3 and gap * 2 > max(literal, phrase)


def _gap_note(text: str, literal: int, phrase: int) -> str:
    """逐组核对里一个词的行尾记号：字面与短语两个篇数差得多时按方向说（不多是空串）。

    只有「词里有汉字、字面多、短语少」是警告：正文里多半被切成了别的样子，按这个词搜会漏。英文词字面多
    多半是别的词的一部分（字面不看词边界），不碍事；短语多是下划线、大小写等别的写法也搜到了。
    """
    if not _far_apart(literal, phrase):
        return ""
    if phrase > literal:
        return "  · 整词多：下划线、大小写等写法也算上了，看「多出来的」是不是想要的"
    if _HAN_RE.search(text):
        return "  ⚠ 字面多、整词少：正文里多半被切成了别的样子，这个词搜不全"
    return "  · 字面多：多半是别的词的一部分（如 ib 之于 attribute），不碍事"


def _print_group(group: dict) -> None:
    """逐组核对的一段：整组一行，每个词一行，多出来的标题一行。"""
    head = next(t for t in group["terms"] if t["kind"] == "eq")
    print(
        f"## 第 {group['table']} 张表第 {group['row']} 行：只搜「{head['text']}」{group['first']} 篇"
        f" → 整组 {group['expanded']} 篇"
    )
    for t in group["terms"]:
        name = t["text"] + ("（单向）" if t["kind"] == "oneway" else "")
        flag = _gap_note(t["text"], t["literal"], t["phrase"])
        print(
            f"  {name}  分词 {' / '.join(t['tokens'])}  字面 {t['literal']} · 短语 {t['phrase']}{flag}"
        )
    more = group["expanded"] - group["first"]
    if not more:
        print("  没有多出来的")
        return
    shown = "" if more == len(group["extra"]) else f"，按相关度前 {len(group['extra'])} 篇"
    print(f"  多出来的 {more} 篇{shown}：{'、'.join(group['extra'])}")


def cmd_stats(args) -> int:
    _, conn = _open(args)
    q = conn.execute
    print(f"commit        {get_meta(conn, 'commit_sha') or '未知'}")
    print(f"文档          {q('SELECT count(*) FROM doc').fetchone()[0]}")
    print(f"附件          {q('SELECT count(*) FROM asset').fetchone()[0]}")
    print(f"链接          {q('SELECT count(*) FROM link').fetchone()[0]}")
    broken = q(
        "SELECT count(*) FROM link WHERE target_resolved IS NULL AND target_asset IS NULL"
    ).fetchone()[0]
    print(f"断链          {broken}")
    print(f"服务          {q('SELECT count(*) FROM service').fetchone()[0]}")
    print(f"服务边        {q('SELECT count(*) FROM service_edge').fetchone()[0]}")
    print("按 zone：")
    for r in q("SELECT zone, count(*) n FROM doc GROUP BY zone ORDER BY n DESC"):
        print(f"  {r['zone']:<24} {r['n']}")
    return 0


def cmd_export(args) -> int:
    _, conn = _open(args)
    viewer = viewer_for_roles_db(conn, args.role or ["admin"])
    if args.dir:
        # 命令行给了目录就**只导这些目录**（收窄，不放宽——角色本来看不到的照样导不出）
        from canon.core.scopes import normalize_prefix
        from canon.identity.access import Viewer

        narrowed = tuple((normalize_prefix(d), True) for d in args.dir)
        keep = tuple(p for p, _ in narrowed if viewer.can_see_dir(p))
        viewer = Viewer(
            user_id=viewer.user_id,
            roles=viewer.roles,
            scopes=(("cli", tuple((p, True) for p in keep)),),
        )
    manifest = export_zip(conn, args.dest, user=args.user, viewer=viewer)
    print(
        f"已导出 {manifest.doc_count} 篇 → {args.dest}\n"
        f"  commit {manifest.kb_commit_sha or '未知'} · 规则 {len(manifest.scopes)} 条"
    )
    return 0


def _notify_banner(settings: Settings) -> str | None:
    """``serve`` 启动时对 Lark 通知说一句（写回开没开都调）：生效了就说一声；配了通知机器人却没生效就说缺什么
    （与「索引是空的」那类自检同口径，写回没开也是其中一项）；完全没配通知机器人就不说。不印地址与密钥。"""
    from canon import notify

    if settings.lark is None:
        return None
    ok, missing = notify.enabled(settings)
    if not ok:
        return f"⚠ Lark 通知没有生效：缺 {'、'.join(missing)}"
    return "Lark 通知已启用：通知机器人 ✓"


def _lark_login_banner(conn, base: Settings) -> str | None:
    """``serve`` 启动时对「用 Lark 登录」说一句：生效了说一声（带平台、开没开自助开通）；开关开着却没生效就说缺什么；
    开关关着不说。只认 ``lark_login.login_state``（与登录页、设置卡片同一个结论）；不印 App ID 与 Secret。"""
    from canon.identity import lark_login

    state = lark_login.login_state(conn, base)
    if state.config is not None:
        label = "Lark" if state.config.platform == "lark" else "飞书"
        return f"Lark 登录已启用（{label}）" + ("，自助开通 ✓" if state.config.self_provision else "")
    if state.missing:
        return f"⚠ Lark 登录已打开但没有生效：缺 {'、'.join(state.missing)}"
    return None


def _exit_cleanly_on_stop_signal():
    """让 ``serve`` 收到停机信号后**走完** ``finally``（停统计线程、补落最后一次盘），返回「还原信号处理」的函数。

    uvicorn 收到 SIGTERM / SIGINT 会先优雅关停，然后把信号处理**还原成它接管之前的样子**再把同一个信号重发一次。
    SIGTERM 之前是默认处理的话，这次重发会让进程当场退出（码 143），``uvicorn.run`` 外面的 ``finally`` 一行都不跑——
    docker stop / k8s 停 pod 发的正是 SIGTERM，每次部署都会丢最后约 10 秒的计数。所以在 ``uvicorn.run`` 之前先装一个
    处理：uvicorn 把它还原回来、重发一次，它把这次重发变成 ``sys.exit(0)``（优雅关停已经完成，码 0 才对），``finally`` 就能跑。
    处理函数跑过一次之后把该信号改成忽略：性急的人再 kill 一次，不能打断最后那次落盘（docker 的 SIGKILL 才是兜底）。

    验证容器行为时注意：镜像的入口是 ``tini -- sh entrypoint.sh``（``exec canon serve``），所以 ``canon`` **不是 PID 1**，
    默认处理照常生效、问题真实存在；要是让 ``canon`` 直接当 PID 1，内核会把「默认处理的 SIGTERM」直接忽略，
    uvicorn 的重发无事发生，``finally`` 照跑——会把这个问题盖住。

    Windows 没有可捕获的 SIGTERM（``os.kill`` 直接 TerminateProcess），那里对应的是 Ctrl+Break（SIGBREAK）——一并处理。
    SIGINT（Ctrl+C）不用管：重发后 Python 默认抛 KeyboardInterrupt，``finally`` 本来就会跑。
    不在主线程时（测试里偶有）signal 装不上，什么都不做。
    """
    import signal
    import threading

    names = ("SIGTERM", "SIGBREAK")  # SIGBREAK 只有 Windows 有
    stop_signals = [getattr(signal, name) for name in names if hasattr(signal, name)]
    previous: dict = {}

    def handler(signum, frame):
        for sig in previous:
            signal.signal(sig, signal.SIG_IGN)
        sys.exit(0)

    if threading.current_thread() is threading.main_thread():
        for sig in stop_signals:
            try:
                previous[sig] = signal.signal(sig, handler)
            except (ValueError, OSError):
                pass

    def restore() -> None:
        for sig, old in previous.items():
            if old is None:  # 原来的处理不是 Python 装的，还不回去
                continue
            try:
                signal.signal(sig, old)
            except (ValueError, OSError):
                pass

    return restore


def _fold_wal(db_path: Path) -> None:
    """停机收尾：把 WAL 并回 ``index.db`` 并截成零字节。

    后台线程的连接是随进程一起没的，SQLite 没机会自己收；留下的 WAL 会在下次打开时套到 ``index.db`` 上——
    要是中间有人拿备份覆盖过 ``index.db``，恢复就白做了。等不到锁（某个后台线程正写着）就算了：
    数据没有丢，恢复步骤里也写了要删它。
    """
    try:
        conn = connect(db_path)
        try:
            conn.execute("PRAGMA busy_timeout = 1000")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
    except sqlite3.Error as exc:
        print(f"⚠ 停机时没能收起 WAL：{exc}", file=sys.stderr)


def cmd_serve(args) -> int:
    import uvicorn

    from canon.web.app import create_app
    from canon.web.spa import INDEX

    # 配置从哪来的要第一个说。"我明明配了啊" 十次里有九次是 .env 没被读到，
    # 或者读到了另一个目录里的那份。
    #
    # 走 stderr 而不是 stdout：stdout 是带缓冲的，`serve` 一跑就不退出，
    # 那行字会一直卡在缓冲区里，等到进程结束才冒出来——那时候看它已经没用了。
    env_file = find_env_file()
    print(
        f"配置：{env_file}" if env_file else "配置：只有环境变量（没找到 .env）",
        file=sys.stderr,
    )
    # base 是只看环境变量的那份：交给应用与各后台线程，它们每次用时自己叠上后台存的。
    # live 只给启动横幅看一眼——别把叠加后的快照当成底传下去，不然后台清掉的设置会回不到环境变量那一层
    base = _settings(args)
    conn = connect(base.db_path)
    init_schema(conn)
    from canon.starter import StarterError

    try:
        base, first_run = _first_run(base, conn)
    except StarterError as exc:
        print(f"起不来：{exc}", file=sys.stderr)
        return 1
    live = appconfig.effective(conn, base)
    settings_notes = appconfig.startup_notes(conn, base)  # 句子在连接还开着时算好，下面照 Lark 那句的位置印
    lark_login_note = _lark_login_banner(conn, base)  # 同上：要在连接关掉之前取
    from canon.larkbot import store as larkstore

    bots = larkstore.list_bots(conn)  # 机器人的横幅同理：名单要在这里取，关了连接再读会 ProgrammingError
    conn.close()
    for line in first_run:
        print(line, file=sys.stderr)
    if not INDEX.is_file():
        # 只是提醒，不拦着起服务：JSON API 与 MCP 不依赖前端产物。
        print(
            "⚠ 前端产物不存在（static/dist/index.html）。",
            "  构建一次：cd frontend && npm install && npm run build",
            "  开发时也可以另开 `npm run dev`，Vite 会把 /api 代理到本服务。",
            sep="\n",
            file=sys.stderr,
        )
    app = create_app(base)
    if app.state.mcp_error:
        # create_app 故意吞掉 MCP 的装配异常——缺依赖时阅读端照常可用。但吞了
        # 就没人知道 /mcp 是死的：站内「一键接入」照样发 token，接入方拿到 405
        # 才发现。所以这里必须喊出来。
        print(
            f"⚠ MCP endpoint 没能装起来：{app.state.mcp_error}",
            "  /mcp/ 会返回 405，站内「一键接入」发的 token 接不上。阅读端不受影响。",
            sep="\n",
            file=sys.stderr,
        )
    from canon.starter import commit_of

    watching = None
    if not base.writeback_enabled or commit_of(base.kb_root) is None:
        from canon.indexing import watch

        watching = watch.start(base)
        print(f"自动刷新已启动：{base.kb_root} 里的文件变了会重建索引", file=sys.stderr)
    if base.writeback_enabled:
        # 写回的后台活（预处理、定时同步、推送重试、认领过期、就绪自检）只在这里起
        from canon.writeback import worker

        worker.start_background(base)
        print("写回 worker 已启动：预处理、定时同步、推送重试、认领过期、就绪自检", file=sys.stderr)
    # 通知自检**不**放在写回的分支里：配了 Lark 却没开写回，正是最需要这一句提示的情形（缺「写回未开启」）
    note = _notify_banner(live)
    if note:
        print(note, file=sys.stderr)
    # Lark / 飞书机器人：按当下生效的设置（环境变量叠上后台存的「机器人问答」那一组）起运行时——开关开着、主密钥合法才起
    # （没配模型也起：连接照常，提问时回「问答暂时不可用」）；没起的 app.state.larkbot 是 None。之后在系统设置里存 / 恢复
    # 这一组，设置接口调 app.state.larkbot_apply，不用重启就起 / 停。横幅用叠加后的 live——模型在生产里只存在后台设置里
    from canon.larkbot import runtime as larkruntime
    from canon.larkbot import state as larkstate

    app.state.larkbot = None
    app.state.larkbot_apply = lambda: larkruntime.apply(base, app)
    try:
        larkruntime.apply(base, app)
    except Exception as exc:  # 机器人没起来不拦着网站起服务；只说异常的类型名
        app.state.larkbot = None
        print(f"⚠ Lark 机器人没能启动：{type(exc).__name__}", file=sys.stderr)
    if live.lark_bots_enabled or bots:  # 开关没开过、一个机器人也没建过的站什么都不说（同上面通知那句的规矩）
        print(larkstate.banner(live, bots), file=sys.stderr)
    if lark_login_note:
        print(lark_login_note, file=sys.stderr)
    for line in settings_notes:
        print(line, file=sys.stderr)
    if base.backup_dir is not None:
        from canon.core import backup

        backup.start_backup_thread(base)
        print(f"index.db 每日备份 → {base.backup_dir}（留 14 份）", file=sys.stderr)
    # 使用统计的落盘线程：**无条件**起，不看写回开关——只读部署同样要看使用情况。
    # 请求线程里只往内存计数，库只在这条线程里写。
    from canon.core import usage_stats

    stats_thread, stats_stop = usage_stats.start_flush_thread(base)
    print(f"使用统计已启动：每 {usage_stats.FLUSH_SECONDS:.0f} 秒落一次盘", file=sys.stderr)
    # k8s 探针的成功请求不进访问日志（一天一万多行）；uvicorn 配日志时不会动 logger 上已有的过滤器
    from canon.web.probes import quiet_probe_logs

    quiet_probe_logs()
    restore_signals = _exit_cleanly_on_stop_signal()
    try:
        uvicorn.run(
            app,
            host=args.host,
            port=args.port,
            log_level="info",
        )
    finally:
        try:
            # 先停机器人：它的 worker 还在用库，统计落盘之前让它们停下。停的是此刻挂着的那个——可能是启动之后
            # 在系统设置里打开开关才起的，不一定是上面启动时那个
            rt = getattr(app.state, "larkbot", None)
            if rt is not None:
                try:
                    rt.stop()
                except Exception as exc:  # 停不干净也不能挡住下面统计的收尾
                    print(f"⚠ Lark 机器人没能停干净：{type(exc).__name__}", file=sys.stderr)
            # 停机（docker stop / 停 pod 发的 SIGTERM）也落一次：先让线程停稳——它可能正在写，进程一退出事务就丢了；
            # 再补落一次。线程最后一轮走 _flush_round、flush_now 走 flush_all，两者都会逐个调 FLUSHERS，所以知识缺口等
            # 额外落盘函数也一并落了。
            stats_stop.set()
            stats_thread.join(timeout=5)
            usage_stats.flush_now(base)
            if watching is not None:  # 它可能正在重建索引、占着写锁，等它停下才收得起 WAL
                watch_thread, watch_stop = watching
                watch_stop.set()
                watch_thread.join(timeout=5)
            _fold_wal(base.db_path)
        finally:
            restore_signals()
    return 0


def cmd_user(args) -> int:
    """账号管理。第一个管理员必须能在没有 web 的情况下建出来。名字、角色写错了只说一句话，退出码 1。"""
    from canon.identity.access import UnknownRole
    from canon.identity.users import UnknownUser

    try:
        return _user(args)
    except UnknownUser as exc:
        print(f"没有这个账号：{exc.args[0]}", file=sys.stderr)
    except UnknownRole as exc:
        print(f"没有这个角色：{exc}（canon role list 看有哪些）", file=sys.stderr)
    except (ValueError, PermissionError) as exc:
        print(str(exc), file=sys.stderr)
    return 1


def _user(args) -> int:
    import secrets

    from canon.identity.auth import issue_api_token, list_api_tokens
    from canon.identity.users import UserExists, create_user, list_users, set_password, set_roles, set_status

    _, conn = _open(args)
    action = args.user_action
    if action == "list":
        for u in list_users(conn):
            mark = "" if u.status == "active" else "（已停用）"
            print(f"{u.username:<16} {u.display_name:<20} {'/'.join(u.roles) or '无角色'}{mark}")
        return 0
    if action == "add":
        password = args.password or secrets.token_urlsafe(12)
        try:
            create_user(
                conn, args.username, password, roles=args.role or [], created_by="cli"
            )
        except UserExists:
            print(f"{args.username} 已存在", file=sys.stderr)
            return 1
        print(f"已建号 {args.username}，初始密码（只显示这一次）：{password}")
        return 0
    if action == "passwd":
        password = args.password or secrets.token_urlsafe(12)
        set_password(conn, args.username, password)
        print(f"{args.username} 的新密码（只显示这一次）：{password}")
        return 0
    if action == "role":
        set_roles(conn, args.username, args.role or [])
        print(f"{args.username} 角色 → {', '.join(args.role or []) or '（无）'}")
        return 0
    if action in ("disable", "enable"):
        set_status(conn, args.username, "disabled" if action == "disable" else "active")
        print(f"{args.username} → {action}")
        return 0
    if action == "token":
        from canon.identity.auth import MAX_API_TOKENS, TokenLimit

        if args.revoke is not None:
            from canon.identity.auth import revoke_api_token

            if len(args.revoke) < 8:
                print("至少给 token_hash 的前 8 位", file=sys.stderr)
                return 1
            found = conn.execute(
                "SELECT token_hash, username, name FROM api_token WHERE substr(token_hash, 1, length(?1)) = ?1 AND revoked = 0",
                (args.revoke,),
            ).fetchall()
            if not found:
                print("没有这个 token_hash", file=sys.stderr)
                return 1
            if len(found) > 1:
                print(f"有 {len(found)} 个 token 以 {args.revoke} 开头，多给几位", file=sys.stderr)
                return 1
            token = found[0]
            revoke_api_token(conn, token["token_hash"])
            print(f"已吊销 {token['username']} 的 token：{token['name'] or '(无备注)'}")
            return 0
        if args.list:
            rows = list_api_tokens(conn, args.username, include_revoked=args.all)
            for t in rows:
                state = "已吊销" if t["revoked"] else "有效"
                kind = "可写" if t["can_write"] else "只读"
                used = t["last_used"] or "从未使用"
                print(
                    f"{t['token_hash'][:16]}  {t['name'] or '(无备注)':<20} {state:<6} {kind:<4} {used}"
                )
            live = sum(1 for t in rows if not t["revoked"])
            print(f"—— {live}/{MAX_API_TOKENS} 个有效")
            return 0
        if args.write:
            from canon.identity.access import viewer_from_db

            target = viewer_from_db(conn, args.username)
            if target is None or not target.has_write_grant:
                print(f"{args.username} 没有任何目录的写权限，签不了可写 token", file=sys.stderr)
                return 1
        try:
            plain = issue_api_token(conn, args.username, args.name or "", can_write=args.write)
        except TokenLimit as exc:
            print(f"{args.username}：{exc}", file=sys.stderr)
            return 1
        kind = "可写 MCP token" if args.write else "MCP token"
        print(f"{args.username} 的{kind}（只显示这一次）：{plain}")
        return 0
    return 1


def _rules_from_args(args) -> list[tuple[str, bool]]:
    """``--dir`` 是放行、``--deny`` 是扣掉。两个都不给就是"什么都不放行"。"""
    return [*[(d, True) for d in (args.dir or [])], *[(d, False) for d in (args.deny or [])]]


def _fmt_rules(rules) -> str:
    return " ".join(f"{p}" if a else f"-{p}" for p, a in rules)


def cmd_role(args) -> int:
    """角色 → 可见目录。

    界面上也能改，但这条命令是**锁死自己之后的退路**：把 admin 的规则删干净了，
    页面上就没有能看见的东西了，得从这里改回来。
    """
    from canon.core import audit
    from canon.identity.access import (
        ProtectedRole,
        RoleExists,
        RoleInUse,
        UnknownRole,
        create_role,
        delete_role,
        load_role_scopes,
        load_role_write_scopes,
        load_roles,
        set_role_scopes,
        set_role_write_scopes,
    )

    _, conn = _open(args)
    if args.role_action == "list":
        mapping = load_role_scopes(conn)
        writes = load_role_write_scopes(conn)
        counts = {
            r["role"]: r["n"]
            for r in conn.execute("SELECT role, count(*) AS n FROM user_role GROUP BY role")
        }
        for row in load_roles(conn):
            role = str(row["role"])
            rules = mapping.get(role, ())
            mark = "" if row["builtin"] else "（自建）"
            users = counts.get(role, 0)
            print(
                f"{role:<12}{mark:<6} {users:>2} 人 · {len(rules):>2} 条规则："
                f"{_fmt_rules(rules) or '（无）'}"
            )
            if role == "admin":
                print("    可写：（admin 可写全部看得见的目录）")
            else:
                print(f"    可写：{_fmt_rules(writes.get(role, ())) or '（无）'}")
        print()
        print("前缀写目录相对路径；保留值：* 全库 / . 仅根级（不递归）")
        print("扣掉某个子目录用 --deny，判定按匹配到的最长前缀")
        return 0
    if args.role_action == "set":
        try:
            rules = set_role_scopes(conn, args.role, _rules_from_args(args))
        except UnknownRole:
            known = ", ".join(str(r["role"]) for r in load_roles(conn))
            print(f"未知角色：{args.role}（可选：{known}）", file=sys.stderr)
            return 1
        print(f"{args.role} → {_fmt_rules(rules)}")
        return 0
    if args.role_action == "write-set":
        try:
            rules = set_role_write_scopes(conn, args.role, _rules_from_args(args))
        except UnknownRole:
            print(f"未知角色：{args.role}", file=sys.stderr)
            return 1
        audit.record(
            conn,
            actor="cli",
            action="role_write_scope_set",
            detail={"role": args.role, "rules": [(p, a) for p, a in rules]},
        )
        print(f"{args.role} 可写 → {_fmt_rules(rules) or '（无）'}")
        print("能写 = 看得见 ∩ 写规则；能写的人也能审这个目录的贡献与删除 / 移动提案")
        return 0
    if args.role_action == "add":
        try:
            created = create_role(
                conn, args.role, label=args.label or "", created_by="cli"
            )
            rules = set_role_scopes(conn, args.role, _rules_from_args(args))
        except RoleExists:
            print(f"角色 {args.role} 已存在", file=sys.stderr)
            return 1
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"已建角色 {created['role']} → {_fmt_rules(rules)}")
        return 0
    if args.role_action == "rm":
        try:
            delete_role(conn, args.role)
        except UnknownRole:
            print(f"没有这个角色：{args.role}", file=sys.stderr)
            return 1
        except (ProtectedRole, RoleInUse) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"已删除角色 {args.role}")
        return 0
    if args.role_action == "reset":
        from canon.identity.access import seed_role_scopes

        n = seed_role_scopes(conn, force=True)
        print(f"已重置为默认规则（{n} 条）")
        return 0
    return 1


_TRUE = frozenset({"true", "yes", "on"})
_FALSE = frozenset({"false", "no", "off"})


def _coerce_arg(value: str) -> bool | str:
    """``--arg k=v`` 收到的永远是字符串，而 ``"false"`` 是个真值。

    布尔开关（``outline=false``）不还原的话会静默地反着生效。

    **只认单词形式**，不碰 ``0`` / ``1``：那两个更常是 ``limit=1``、``depth=0``
    这样的数字，转成布尔会把它们悄悄改掉。数字本身也不转——工具自己就收字符串
    数字（``_clamp(int(limit))``）。
    """
    low = value.strip().lower()
    if low in _TRUE:
        return True
    if low in _FALSE:
        return False
    return value


def cmd_writeback(args) -> int:
    """写回状态与修复。status 真查一遍就绪；repair 默认只报告，外加清掉残留的 git 锁文件。"""
    from canon.writeback import readiness
    from canon.writeback.repair import repair
    from canon.writeback.sync import META_SYNC_ERROR, META_SYNCED_AT

    settings, conn = _open(args)
    if args.wb_action == "status":
        result = readiness.refresh(conn, settings)
        print(f"写回开关  {'开' if settings.writeback_enabled else '关（CANON_WRITEBACK_ENABLED）'}")
        print(f"就绪      {'是' if result.ready else '否——' + (result.reason or '')}")
        print(f"未推送    {result.unpushed} 个提交")
        print(f"上次同步  {get_meta(conn, META_SYNCED_AT) or '从未'}")
        error = get_meta(conn, META_SYNC_ERROR)
        if error:
            print(f"同步错误  {error}")
        return 0 if result.ready else 1
    if args.wb_action == "repair":
        report = repair(
            conn,
            settings,
            discard_uncommitted=args.discard_uncommitted,
            discard_unpushed=args.discard_unpushed,
        )
        for line in report.lines:
            print(line)
        return 0 if report.ready else 1
    return 1


def cmd_notify(args) -> int:
    """Lark 通知的排查入口：往通知机器人发测试消息、看待发队列、把失败的重新排队。
    错误原因印到 stderr、退出码 1；原因里没有 webhook 地址与密钥。"""
    from canon.notify import deliver, lark, outbox
    from canon.notify.events import KIND_LABELS

    settings, conn = _open(args)
    try:
        if args.notify_action == "test":
            try:
                deliver.send_test(settings, actor="cli")
            except (ValueError, lark.LarkError) as exc:
                print(str(exc), file=sys.stderr)
                return 1
            print("已发送")
            return 0
        if args.notify_action == "list":
            rows = outbox.list_rows(conn, status=args.status, limit=args.limit)
            if not rows:
                print("没有符合条件的通知")
            for r in rows:
                kind = KIND_LABELS.get(r.kind, r.kind)
                line = "  ".join((str(r.id), r.status, r.channel, r.recipient or "-", kind, str(r.attempts), r.error or ""))
                print(line.rstrip())
            return 0
        if args.notify_action == "retry":
            row = outbox.get(conn, args.id)
            if row is None:
                print(f"没有这条通知：#{args.id}", file=sys.stderr)
                return 1
            if not outbox.retry(conn, args.id):
                print(f"#{args.id} 现在是 {row.status}，只有 failed / skipped 的能重新排队", file=sys.stderr)
                return 1
            print(f"已重新排队 #{args.id}")
            return 0
        return 1
    finally:
        conn.close()


#: ``canon bots ask`` 用的模型；``None`` = 按（叠加了后台设置的）模型配置现造。测试在这里换成假的
_PROVIDER = None


def cmd_bots(args) -> int:
    """Lark / 飞书机器人的排查入口：``status`` 看每个机器人的状态（``--check`` 真去问
    Lark 凭据通不通），``ask`` 不连 Lark、用机器人的可见范围试问一句并把回答卡的 JSON 印出来。

    **不印 Secret**：``status`` 只说「Secret 可用 / 解不开」；``--check`` 印的原因是 Lark 给的 code 与 msg（或异常的类型名）。
    ``ask`` 会像真提问一样留一条 ``agent_ask`` 审计（提问人记成 ``cli``），回答的文字不进审计。"""
    from canon.larkbot import answer, store
    from canon.larkbot import state as larkstate
    from canon.larkbot.api import BotClient
    from canon.notify.lark import LarkError

    settings, conn = _open(args)  # 叠加了后台设置之后的：模型配没配、总开关与主密钥都按它判
    try:
        bots = store.list_bots(conn)
        if args.bots_action == "status":
            print(larkstate.banner(settings, bots))
            have = {r[0] for r in conn.execute("SELECT name FROM role")}
            key_ready = appconfig.secret_store_ready(settings)  # 没配主密钥时每个 Secret 都解不开：真正的原因要说清，别让人去重填 Secret
            failed = False
            for bot in bots:
                roles = ",".join(r if r in have else f"{r}（已删）" for r in bot.roles) or "-"
                readable = store.secret_ok(conn, settings, bot.id)
                cells = [
                    bot.name,
                    bot.platform,
                    bot.app_id,
                    f"角色 {roles}",
                    "启用" if bot.enabled else "停用",
                    "Secret 可用" if readable else ("缺主密钥" if not key_ready else "Secret 解不开"),
                ]
                if args.check:
                    if not readable:
                        failed = True
                        cells.append("凭据没法验：" + ("缺主密钥" if not key_ready else "Secret 解不开"))
                    else:
                        try:
                            BotClient(bot.base_url, bot.app_id, store.secret_of(conn, settings, bot.id)).token()
                            cells.append("凭据有效")
                        except LarkError as exc:
                            failed = True
                            cells.append(f"凭据被拒：{exc}")
                print("  ".join(cells))
            return 1 if failed else 0
        if args.bots_action == "ask":
            bot = next((b for b in bots if b.name == args.bot), None)
            if bot is None:
                print(f"没有叫「{args.bot}」的机器人", file=sys.stderr)
                return 1
            viewer = store.viewer_for(conn, bot)
            if viewer is None:
                print(f"机器人「{bot.name}」没有可用的角色，没有可见范围", file=sys.stderr)
                return 1
            if _PROVIDER is None and settings.llm is None:
                print("还没配置问答模型：请管理员在后台「系统设置」里配好（或设 CANON_LLM_API_KEY 与 CANON_LLM_MODEL）", file=sys.stderr)
                return 1
            outcome = answer.ask(
                conn, settings, bot, viewer, text=args.text, history=[], open_id="cli", group=args.group, provider=_PROVIDER
            )
            card = answer.render(bot, outcome, settings, group=args.group)
            print(json.dumps(card, ensure_ascii=False, indent=1))
            return 0
        return 1
    finally:
        conn.close()


def _show_value(value) -> str:
    """``show`` 里一个非密钥字段的写法。布尔小写；列表用「, 」连起来、空的印「（空）」；
    网址里的 ``账号:密码@`` 换成 ``***@``（环境变量里可能有）。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value) or "（空）"
    text = str(value)
    if "://" in text and "@" in text.split("://", 1)[1].split("/", 1)[0]:
        scheme, rest = text.split("://", 1)
        host, _, path = rest.partition("/")
        text = f"{scheme}://***@{host.rsplit('@', 1)[1]}" + (f"/{path}" if path else "")
    return text


def cmd_settings(args) -> int:
    """系统设置的命令行：``show`` 看每组现状、``reset`` 删掉后台存的、``gen-key`` 生成主密钥。

    ``gen-key`` 先判、不读配置也不开库（部署前还没有 CANON_KB_ROOT 时就要能跑）。``show`` 只说「已设置 / 未设置」，
    不印任何密钥。``reset`` 用只看环境变量的 base（不是叠加后的），且不看主密钥：主密钥丢了它是读不出来的组唯一的退路。
    """
    from canon.core import secretbox

    if args.settings_action == "gen-key":
        print(secretbox.generate_key())
        return 0

    base = _settings(args)
    conn = connect(base.db_path)
    init_schema(conn)
    try:
        if args.settings_action == "reset":
            try:
                deleted = appconfig.reset(conn, base, args.group, actor="cli")
            except appconfig.UnknownGroup:
                print(f"不认识的组：{args.group}。可选：{'、'.join(appconfig.GROUPS)}", file=sys.stderr)
                return 1
            label = appconfig.GROUP_LABELS[args.group]
            print(f"已恢复为部署配置：{label}" if deleted else f"「{label}」本来就没有后台设置")
            if deleted and args.group == "bots":
                # 命令行是另一个进程，碰不到在跑的服务：每一问现取设置的两项马上跟上，连接起停要服务自己再对齐一次
                print("开关要重启服务才跟上（不想重启：在系统设置页把这一组「保存到后台」再点「恢复为部署配置」）；步数上限与流式卡片从下一问起生效")
            return 0
        if args.settings_action == "show":
            if appconfig.secret_store_ready(base):
                print("主密钥：已配置")
            elif base.secret_key:
                print(f"主密钥：格式不对（{secretbox.ENV_KEY} 要 32 字节的 urlsafe-base64，用 canon settings gen-key 生成）")
            else:
                print(f"主密钥：未配置（后台存不了密钥；{secretbox.ENV_KEY}，用 canon settings gen-key 生成）")
            for v in appconfig.views(conn, base):
                if v.state == "unreadable":
                    source = "读不出来"
                elif v.source == "db":
                    source = f"后台设置（{v.updated_by}，{v.updated_at}）"
                elif v.source == "env":
                    source = "部署配置"
                elif v.key in ("bots", "notify", "misc"):
                    source = "默认值"  # 这三组没配也在用默认值，与界面同口径
                else:
                    source = "未配置"
                parts = [f"{v.key}（{appconfig.GROUP_LABELS[v.key]}）", source]
                if v.values:
                    parts.append(" ".join(f"{k}={_show_value(val)}" for k, val in v.values.items()))
                if v.secrets:
                    parts.append("密钥：" + " ".join(f"{k} {'已设置' if on else '未设置'}" for k, on in v.secrets.items()))
                print("  ".join(parts))
            return 0
        return 1
    finally:
        conn.close()


def cmd_tool(args) -> int:
    """在命令行上跑一个工具，用来验证 agent 会看到什么。"""
    from canon.agent import tools as tools_mod
    from canon.identity.access import viewer_from_db, viewer_for

    settings, conn = _open(args)
    if args.as_user:
        viewer = viewer_from_db(conn, args.as_user)
        if viewer is None:
            print(f"没有可用账号 {args.as_user}", file=sys.stderr)
            return 1
    else:
        viewer = viewer_for(None, ["admin"])
    kwargs = {}
    for pair in args.arg or []:
        key, _, value = pair.partition("=")
        kwargs[key] = _coerce_arg(value)
    try:
        result = tools_mod.call(conn, viewer, args.tool_name, settings, **kwargs)
    except KeyError:
        print(f"没有这个工具：{args.tool_name}", file=sys.stderr)
        print("可用：" + ", ".join(tools_mod.TOOL_NAMES), file=sys.stderr)
        return 1
    except TypeError as exc:
        print(f"参数不对：{exc}", file=sys.stderr)
        return 1
    except (ValueError, PermissionError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_maint(args) -> int:
    """服务器上的维护副本。成功的输出走 stdout，拒绝走 stderr；退出码 0 / 1 / 3（3 = 合并冲突）。"""
    from canon.writeback import maint

    settings, conn = _open(args)
    try:
        if args.maint_action == "begin":
            result = maint.begin(conn, settings, as_user=args.as_user)
        elif args.maint_action == "status":
            result = maint.status(settings)
        elif args.maint_action == "check":
            result = maint.check(conn, settings)
        else:
            result = maint.publish(conn, settings, args.message or "", override=args.override)
    finally:
        conn.close()
    stream = sys.stdout if result.code == maint.EXIT_OK else sys.stderr
    for line in result.lines:
        print(line, file=stream)
    return result.code


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="canon", description="人和 AI 共用的 Markdown 知识库")
    p.add_argument("--kb-root", type=Path, help="知识库工作副本根目录")
    p.add_argument("--db", type=Path, help="索引库文件路径")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("index", help="全量重建索引").set_defaults(func=cmd_index)
    sub.add_parser("sync", help="拉取远端的新提交，把索引对齐到最新").set_defaults(func=cmd_sync)
    sub.add_parser("init", help="准备好一个能站内编辑的知识库：空目录放起步内容，已有的目录建成 git 仓库").set_defaults(
        func=cmd_init
    )
    sub.add_parser("bootstrap", help="容器启动时：建 bare 仓库、装钩子、克隆线上副本、对齐索引").set_defaults(
        func=cmd_bootstrap
    )
    hk = sub.add_parser("hook", help="bare 仓库钩子（bootstrap 装的一行 shell 调它；别手动跑）")
    hk.add_argument("which", choices=["pre-receive", "post-receive"])
    hk.add_argument("--bare", required=True, help="bare 仓库路径")
    hk.set_defaults(func=cmd_hook)

    s = sub.add_parser("search", help="检索")
    s.add_argument("query")
    s.add_argument("--zone", action="append", help="可重复")
    s.add_argument("--service")
    s.add_argument("--evidence")
    s.add_argument("--stale-before", help="只看 updated 早于该日期的（YYYY-MM-DD）")
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--json", action="store_true")
    s.add_argument("--exact", action="store_true", help="只按字面检索：不认同义词表")
    s.set_defaults(func=cmd_search)

    h = sub.add_parser("health", help="库健康清单")
    h.add_argument(
        "report", nargs="?", default="all", choices=["all", "broken", "frontmatter", "stale"]
    )
    h.add_argument("--days", type=int, default=90)
    h.add_argument("--limit", type=int, default=50)
    h.set_defaults(func=cmd_health)

    sy = sub.add_parser("synonyms", help="检索同义词表：概况与问题清单（只读索引）")
    sy.add_argument(
        "--report",
        action="store_true",
        help="逐组核对：每个词字面与按短语各命中几篇、整组比只搜第一个词多找到什么",
    )
    sy.set_defaults(func=cmd_synonyms)

    sub.add_parser("stats", help="索引概况").set_defaults(func=cmd_stats)

    u = sub.add_parser("user", help="账号管理")
    usub = u.add_subparsers(dest="user_action", required=True)
    usub.add_parser("list", help="列出账号")
    ua = usub.add_parser("add", help="建号")
    ua.add_argument("username")
    ua.add_argument("--password", help="不给则随机生成并打印一次")
    ua.add_argument("--role", action="append", help="可重复")
    up = usub.add_parser("passwd", help="重置密码（会踢下线）")
    up.add_argument("username")
    up.add_argument("--password")
    ur = usub.add_parser("role", help="设置角色（覆盖式）")
    ur.add_argument("username")
    ur.add_argument("--role", action="append")
    ud = usub.add_parser("disable", help="停用（立刻断会话与 token）")
    ud.add_argument("username")
    ue = usub.add_parser("enable", help="启用")
    ue.add_argument("username")
    ut = usub.add_parser("token", help="MCP per-user token")
    ut.add_argument("username", nargs="?", default="")
    ut.add_argument("--name", help="备注")
    ut.add_argument("--list", action="store_true", help="列出该用户有效的 token")
    ut.add_argument("--all", action="store_true", help="配合 --list：把吊销掉的也列出来")
    ut.add_argument("--revoke", help="按 token_hash 吊销，照抄 --list 显示的那一截就行")
    ut.add_argument("--write", action="store_true", help="签一枚可写 token（账号要有写权限）")
    u.set_defaults(func=cmd_user)

    r = sub.add_parser("role", help="角色能看、能写哪些目录")
    rsub = r.add_subparsers(dest="role_action", required=True)
    rsub.add_parser("list", help="列出各角色的可见目录规则")
    ra = rsub.add_parser("add", help="新建角色")
    ra.add_argument("role", help="小写 slug，如 analyst")
    ra.add_argument("--label", help="显示名，可空")
    ra.add_argument("--dir", action="append", help="放行的目录前缀，可重复")
    ra.add_argument("--deny", action="append", help="扣掉的目录前缀，可重复（最长前缀说话）")
    rr = rsub.add_parser("rm", help="删除角色（admin 与在用的角色不可删）")
    rr.add_argument("role")
    rs = rsub.add_parser("set", help="覆盖式设置某个角色的可见目录")
    rs.add_argument("role")
    rs.add_argument("--dir", action="append", help="放行的目录前缀，可重复")
    rs.add_argument("--deny", action="append", help="扣掉的目录前缀，可重复")
    rw = rsub.add_parser("write-set", help="覆盖式设置某个角色的可写目录")
    rw.add_argument("role")
    rw.add_argument("--dir", action="append", help="放行写入的目录前缀，可重复")
    rw.add_argument("--deny", action="append", help="扣掉的目录前缀，可重复")
    rsub.add_parser("reset", help="恢复代码里的默认映射")
    r.set_defaults(func=cmd_role)

    w = sub.add_parser("writeback", help="写回：就绪状态与线上工作副本的修复")
    wsub = w.add_subparsers(dest="wb_action", required=True)
    wsub.add_parser("status", help="真查一遍就绪：开关、就绪与原因、未推送提交、上次同步")
    wr = wsub.add_parser("repair", help="查看线上工作副本的状况（默认只报告；残留的 git 锁文件会直接清掉）")
    wr.add_argument(
        "--discard-uncommitted",
        action="store_true",
        help="丢弃工作区里没提交的改动（含未跟踪文件、停在中间的 merge / rebase）",
    )
    wr.add_argument("--discard-unpushed", action="store_true", help="丢弃还没推到远端的本地提交")
    w.set_defaults(func=cmd_writeback)

    nt = sub.add_parser("notify", help="Lark 通知：发测试消息、看待发队列、重发失败的")
    nsub = nt.add_subparsers(dest="notify_action", required=True)
    nsub.add_parser("test", help="往通知机器人直接发一条测试消息（不进队列）；失败印原因、退出码 1")
    nlist = nsub.add_parser("list", help="待发队列，新的在前")
    nlist.add_argument("--status", choices=["pending", "sent", "failed", "skipped"])
    nlist.add_argument("--limit", type=int, default=50)
    nretry = nsub.add_parser("retry", help="把 failed / skipped 的一条重新排队")
    nretry.add_argument("id", type=int)
    nt.set_defaults(func=cmd_notify)

    bt = sub.add_parser("bots", help="Lark / 飞书机器人：看状态与凭据、不连 Lark 试问一句")
    bsub = bt.add_subparsers(dest="bots_action", required=True)
    bstatus = bsub.add_parser("status", help="总状态（第一行）与每个机器人一行；不印 Secret")
    bstatus.add_argument("--check", action="store_true", help="逐个真去 Lark 换一次 token，验凭据；有一个不通过退出码 1")
    bask = bsub.add_parser("ask", help="不连 Lark：按机器人的可见范围问一句，把回答卡的 JSON 印出来")
    bask.add_argument("--bot", required=True, help="机器人名称")
    bask.add_argument("--text", required=True, help="问题")
    bask.add_argument("--group", action="store_true", help="按群聊的样子答（提示词与页脚不同）")
    bt.set_defaults(func=cmd_bots)

    st = sub.add_parser("settings", help="系统设置：看现状、恢复为部署配置、生成主密钥")
    stsub = st.add_subparsers(dest="settings_action", required=True)
    stsub.add_parser("show", help="每组的来源与取值（密钥只说已设置 / 未设置）")
    sreset = stsub.add_parser("reset", help="删掉某一组后台存的设置，回到部署配置（不需要主密钥）")
    sreset.add_argument("group", help="组名：" + " / ".join(appconfig.GROUPS))
    stsub.add_parser("gen-key", help="生成一把主密钥（只印一行；不读配置、不开库）")
    st.set_defaults(func=cmd_settings)

    t = sub.add_parser("tool", help="跑一个知识库工具（agent 面）")
    t.add_argument("tool_name")
    t.add_argument("--arg", action="append", help="key=value，可重复")
    t.add_argument("--as-user", help="以某个账号的可见范围执行")
    t.set_defaults(func=cmd_tool)

    v = sub.add_parser("serve", help="起 web 服务（阅读端 + JSON API）")
    v.add_argument("--host", default="127.0.0.1")
    v.add_argument("--port", type=int, default=8000)
    v.set_defaults(func=cmd_serve)

    e = sub.add_parser("export", help="按可见范围导出知识 zip")
    e.add_argument("dest", type=Path)
    e.add_argument("--user", default="cli")
    e.add_argument("--role", action="append", help="可重复，默认 admin")
    e.add_argument("--dir", action="append", help="只导这些目录（可重复，收窄用）")
    e.set_defaults(func=cmd_export)

    mt = sub.add_parser("maint", help="服务器上的维护副本：begin / status / check / publish")
    mtsub = mt.add_subparsers(dest="maint_action", required=True)
    mb = mtsub.add_parser("begin", help="克隆或快进维护副本，写入维护者身份")
    mb.add_argument("--as", dest="as_user", required=True, help="维护者的站内用户名（署名用）")
    mtsub.add_parser("status", help="改了哪些文件、落后几个提交、是不是停在 merge 中间")
    mtsub.add_parser("check", help="对工作区相对 HEAD 的全部改动跑闸门，只报告（有 error 退出码 1）")
    mp = mtsub.add_parser("publish", help="闸门 → 一个 commit → 合并这期间的新提交 → 推送（冲突退出码 3）")
    mp.add_argument("-m", "--message", help="这一轮改了什么（有新改动时必填；续跑不用）")
    mp.add_argument("--override", action="store_true", help="放行没过的闸门（路径闸门除外），写进署名行与审计")
    mt.set_defaults(func=cmd_maint)
    return p


def _safe_output(*, utf8: bool) -> None:
    """Windows 上接了管道或重定向就按系统代码页（中文系统是 GBK）编码，⚠、⏳ 和文档里的 emoji 编不了，
    整条命令会抛 UnicodeEncodeError。给人看的仍按系统编码，编不了的换成 ?——一律改成 UTF-8 的话，
    终端里的中文反而变乱码。给程序读的（``utf8``）固定 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(**({"encoding": "utf-8"} if utf8 else {"errors": "replace"}))
        except (AttributeError, ValueError, OSError):  # 被换成了别的对象（测试、嵌入调用）
            pass


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _safe_output(utf8=args.func in (cmd_hook, cmd_tool) or getattr(args, "json", False))
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
