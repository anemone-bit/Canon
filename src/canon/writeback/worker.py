"""后台 worker：预处理队列、定时同步、推送重试、认领过期、就绪自检。

只由 ``canon serve`` 在写回开着时起一个守护线程（``start_background``）；TestClient 与别的 CLI 都不起。
一轮 = ``tick()``：到点的活各做一次，彼此独立——哪一件出错只记日志，不耽误别的，也不让线程死掉。

| 活 | 多久一次 | 调的是 |
|---|---|---|
| 重启恢复（卡在 running 的预处理复位） | 第一轮 | ``triage.recover`` |
| 就绪自检 | 每小时 | ``readiness.refresh`` |
| 定时同步 | ``CANON_SYNC_INTERVAL``（默认 300 秒，0 关） | ``sync.sync`` |
| 推送重试 + 提案收尾 | 每分钟 | ``engine.push_pending``；推完按 ``Proposal:`` 署名把「已通过待推送」的提案标 merged；顺带把当时的未推送数写进通知自己的 ``notify.alerts.META_UNPUSHED``（推送告警的数据源，**不碰**就绪缓存的 ``readiness.META_UNPUSHED``） |
| 认领过期 | 每分钟 | ``contributions.expire_claims`` |
| 预处理 | 每轮至多一条 | ``triage.process_one`` |
| Lark 通知（收集、定时、投递） | 收集与投递每轮、定时每分钟，**只在通知生效时**（``notify.enabled``） | ``notify.collect.collect`` / ``notify.digest.clock_jobs``（摘要、告警、清理）/ ``notify.deliver.run`` |

等写锁至多 ``LOCK_WAIT`` 秒，等不到就下一轮——worker 不跟落库抢。时钟用 ``time.monotonic``，
``tick(now=…)`` 可注入，测试单步走。
"""

from __future__ import annotations

import datetime
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from canon import notify
from canon.core import appconfig, audit
from canon.core.db import connect, get_meta, init_schema, set_meta
from canon.indexing.gitsync import GitError, git_run, rev_count
from canon.notify import alerts, collect, deliver, digest
from canon.writeback import contributions, engine, proposals, publish, readiness, triage
from canon.writeback import sync as sync_mod
from canon.writeback.lock import WriteBusy

log = logging.getLogger("canon.worker")

TICK_SECONDS = 5.0
PUSH_EVERY = 60.0
CLAIMS_EVERY = 60.0
NOTIFY_CLOCK_EVERY = 60.0
READINESS_EVERY = 3600.0
LOCK_WAIT = 5.0


@dataclass
class Worker:
    conn: sqlite3.Connection
    settings: Any
    #: 测试注入的模型；None = 按 settings.llm 现建（triage.process_one）
    provider: Any = None
    #: 测试注入的 Lark 传输函数；None = 真实传输（``notify.lark.urllib_transport``）
    transport: Any = None
    last: dict[str, float] = field(default_factory=dict)
    recovered: bool = False

    def _due(self, job: str, every: float, now: float) -> bool:
        if every <= 0:
            return False
        last = self.last.get(job)
        if last is not None and now - last < every:
            return False
        self.last[job] = now
        return True

    def _safe(self, name: str, fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 —— 一件活出错不能拖垮整个 worker
            log.exception("写回 worker：%s 出错，下一轮再来", name)
            return {"error": f"{type(exc).__name__}: {exc}"}

    def tick(self, now: float | None = None, wall: datetime.datetime | None = None) -> dict[str, Any]:
        """跑一轮。返回这一轮做了什么（没到点的活不出现）。

        ``now`` 是 ``time.monotonic`` 口径的节拍时钟；``wall`` 是注入的挂钟时间（``datetime``，None = 现在的北京时间），
        只有通知这几件活要它。
        """
        now = time.monotonic() if now is None else now
        done: dict[str, Any] = {}
        if not self.recovered:
            self.recovered = True
            done["recovered"] = self._safe("重启恢复", lambda: triage.recover(self.conn))
        if self._due("readiness", READINESS_EVERY, now):
            done["readiness"] = self._safe("就绪自检", self.check_readiness)
        if self._due("sync", float(getattr(self.settings, "sync_interval", 0) or 0), now):
            done["sync"] = self._safe("定时同步", self.sync_once)
        if self._due("push", PUSH_EVERY, now):
            done["push"] = self._safe("推送重试", self.push_once)
        if self._due("claims", CLAIMS_EVERY, now):
            done["claims"] = self._safe("认领过期", self.expire_claims)
        # 预处理与通知用的配置每一轮现取（后台保存之后不用重启）。取不出来就跳过这两类活：
        # 绝不拿启动时那份顶上——后台可能刚把模型 / webhook 清掉，用旧的等于悄悄发了不该发的
        try:
            live = self.live_settings()
        except Exception as exc:  # noqa: BLE001 —— 读设置出错只影响这一轮的这两类活
            log.exception("写回 worker：读后台设置出错，这一轮跳过预处理与通知")
            done["settings"] = {"error": f"{type(exc).__name__}: {exc}"}
            return done
        # 没存过设置（live 就是启动时那份）时照旧无参调用——与加这个功能之前一模一样，也不动替换了 triage_once 的现有测试
        done["triage"] = self._safe(
            "预处理", self.triage_once if live is self.settings else lambda: self.triage_once(live)
        )
        if notify.enabled(live)[0]:  # 没生效时 done 里没有这几个键，行为与没有这个功能时逐字节一致
            done["notify_collect"] = self._safe("通知收集", lambda: collect.collect(self.conn, live, now=wall))
            # 时钟类通知夹在收集与投递之间：摘要 / 告警入队后，当轮就能发出去
            if self._due("notify_clock", NOTIFY_CLOCK_EVERY, now):
                done["notify_clock"] = self._safe("通知定时", lambda: digest.clock_jobs(self.conn, live, now=wall))
            done["notify_deliver"] = self._safe(
                "通知投递", lambda: deliver.run(self.conn, live, transport=self.transport, now=wall)
            )
        return done

    def live_settings(self) -> Any:
        """后台设置叠在启动时那份之上的当前配置。每一轮现取，不缓存。"""
        return appconfig.effective(self.conn, self.settings)

    def check_readiness(self) -> dict[str, Any]:
        readiness.refresh(self.conn, self.settings)
        # worker 是系统身份，结果只进 tick 的返回值与日志；is_admin 必传，给 True 拿全文
        return readiness.state(self.conn, self.settings, is_admin=True)

    def sync_once(self) -> dict[str, Any]:
        try:
            result = sync_mod.sync(self.conn, self.settings, timeout=LOCK_WAIT)
        except WriteBusy:
            return {"skipped": "写锁忙"}
        except sync_mod.NotReady as exc:
            readiness.mark_not_ready(self.conn, str(exc))
            return {"error": str(exc)}
        except GitError as exc:
            set_meta(self.conn, sync_mod.META_SYNC_ERROR, str(exc)[:500])
            return {"error": str(exc)}
        return {"after": result.after, "indexed": result.indexed, "fetch_error": result.fetch_error}

    def push_once(self) -> dict[str, Any]:
        try:
            # 自己直接数，让 GitError 真的抛出来：``readiness.unpushed_count`` 把它吞成 0，没有上游、仓库损坏、
            # git 起不来时都会数出 0，把已报的推送告警误判成「已恢复」
            pending = rev_count(Path(self.settings.kb_root), "@{u}..HEAD")
        except GitError as exc:  # 数不出来：什么也不写，留着上一次的数
            return {"pushed": False, "unpushed": None, "reason": str(exc), "merged": []}
        out: dict[str, Any] = {"pushed": False, "unpushed": 0, "reason": None}
        pushed_now = False
        if pending:
            result = engine.push_pending(self.conn, self.settings, lock_timeout=LOCK_WAIT)
            out = {"pushed": result.pushed, "unpushed": result.unpushed, "reason": result.reason}
            self._record_unpushed(result.unpushed)
            if result.unpushed != 0:
                out["merged"] = []
                return out
            pushed_now = result.pushed
        else:
            self._record_unpushed(0)
        out["merged"] = self._settle(pushed_now=pushed_now)
        return out

    def _record_unpushed(self, count: int) -> None:
        """把这一分钟看到的「还没推出去的提交数」写进 ``alerts.META_UNPUSHED``（十进制整数串）——通知的「推送持续失败 /
        已恢复」告警（``notify.alerts``）**只读这一个键**，所以它是真的每分钟的采样。

        **不写** ``readiness.META_UNPUSHED``：那是就绪缓存的一部分，由就绪自检 / ``readiness.current`` 自己维护
        （没有上游时它会写 0，不能拿来判推送好没好）；这里让它保持通知功能出现之前的样子。
        ``count < 0`` 是「不知道」（``engine.push_pending`` 等锁超时 / git 起不来时的约定）：什么也不写，
        留着上一次的数。值没变就不写，稳态下每分钟零写。
        """
        if count < 0:
            return
        value = str(count)
        if get_meta(self.conn, alerts.META_UNPUSHED) != value:
            set_meta(self.conn, alerts.META_UNPUSHED, value)

    def _settle(self, *, pushed_now: bool = False) -> list[int]:
        """全都推上去之后：「已通过待推送」的提案，按 ``Proposal:`` 署名找回 sha 标 merged。没记下 commit 的
        （落库了、状态没写进数据库）也找，但要过 ``_landed_since`` 那一关。

        找不到署名的（那次提交被 ``writeback repair --discard-unpushed`` 丢了）不动——留给审核台的「重推」，
        它会整条再落一次（``retry_push``），绝不凭旧 sha 标 merged。
        """
        done: list[int] = []
        rows = proposals.list_proposals(self.conn, status="approved_pending_push", limit=500)
        if pushed_now:
            # 落库进行中被驳回、随后推送又失败的提案停在 rejected、本地却有一个
            # 没推出去的 commit；这一轮真的推上去之后，把它们按 git 里的事实对账成 merged
            rows += [p for p in proposals.list_proposals(self.conn, status="rejected", limit=500)]
        for p in rows:
            try:
                sha = publish.find_landed_commit(self.conn, self.settings, p)
            except GitError:
                continue  # 问不出来 ≠ 没有：这条不动，下一轮再问
            if sha is None or not (p.commit_sha or self._landed_since(p, sha)):
                continue
            merged = proposals.mark_merged(self.conn, p.id, sha)
            if publish._note_if_skipped(self.conn, p.id, merged, "merged"):
                audit.record(
                    self.conn,
                    actor="system",
                    action="proposal_merged",
                    detail={
                        "id": p.id,
                        "commit": sha,
                        "retried": "worker",
                        **({"reconciled": "rejected"} if p.status == "rejected" else {}),
                    },
                )
                done.append(p.id)
        return done

    def _landed_since(self, p: proposals.Proposal, sha: str) -> bool:
        """只凭署名找到的 commit 算不算这条落的：要已经推上去（落库做到一半的还可能撤回），还要是提案提交之后
        才有的（换过索引库，编号会重复，同号的旧提交不算）。"""

        def ancestor(of: str) -> int:
            return git_run(Path(self.settings.kb_root), "merge-base", "--is-ancestor", sha, of).returncode

        return bool(p.base_commit) and ancestor(p.base_commit) == 1 and ancestor("@{u}") == 0

    def expire_claims(self) -> int:
        return contributions.expire_claims(self.conn)

    def triage_once(self, settings: Any = None) -> int | None:
        """预处理一条。``settings`` 缺省用启动时那份（现有调用方不变）；``tick`` 传的是现取的。"""
        return triage.process_one(self.conn, self.settings if settings is None else settings, provider=self.provider)

    def run_forever(self, stop: threading.Event, *, interval: float = TICK_SECONDS) -> None:
        while not stop.is_set():
            self._safe("这一轮", self.tick)
            stop.wait(interval)


def start_background(
    settings: Any, *, provider: Any = None, interval: float = TICK_SECONDS
) -> tuple[threading.Thread, threading.Event]:
    """起守护线程跑 worker（自己开一条 SQLite 连接）。返回（线程, 停止信号）。"""
    stop = threading.Event()

    def main() -> None:
        conn = connect(settings.db_path)
        try:
            init_schema(conn)
            Worker(conn, settings, provider=provider).run_forever(stop, interval=interval)
        finally:
            conn.close()

    thread = threading.Thread(target=main, name="canon-writeback-worker", daemon=True)
    thread.start()
    return thread, stop
