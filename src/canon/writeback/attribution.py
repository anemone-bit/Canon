"""落库署名：commit 的作者、正文与尾部署名行。

- 作者 = 负责最终内容的人（直改 = 修改人、贡献采纳 = 审核人、待修复修复 = 修复人、提案 = 提案人、
  管理员直改 = 管理员），写成 ``显示名 <用户名@CANON_GIT_EMAIL_DOMAIN>``；提交者恒为 Canon Bot
  （``indexing.gitsync.BOT_NAME``，由引擎在 commit 时带上）。
- 署名行用 git 标准 trailer 格式，``git interpret-trailers --parse`` 能解析。全库只有这一种格式，
  提案原来的中文标签式 message 也改成它（正文保留「理由」「依据」两段），历史页只写
  一个解析器。
- 署名值里的换行与尖括号一律去掉：往 agent 标签或显示名里塞一个换行，就能伪造一条
  ``Change-Type: admin``——那是在改审计。
- 正文里以 ``---`` 开头的行前面补一个空格：``interpret-trailers`` 默认把它当补丁分隔线，
  后面的署名行就找不到了。
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

CHANGE_TYPES = ("direct", "contribution", "proposal", "admin", "maintenance")
SUBJECT_MAX = 120

_SPACE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class Attribution:
    """一次落库「谁提的、谁改的、谁通过的」。用户名一律是 ``user.username``。"""

    change_type: str
    #: commit 作者（负责最终内容的人）
    author: str
    edited_by: str | None = None
    reported_by: str | None = None
    proposed_by: str | None = None
    reviewed_by: str | None = None
    #: 经 MCP 时为 ``<UA 产品名/版本> (token: <备注>)``；预处理草稿为 ``canon-triage (<模型名>)``
    agent: str | None = None
    contribution_id: int | None = None
    proposal_id: int | None = None
    draft_edited: bool = False
    #: 只进审计（kb_write 的 token 备注），不进 commit
    token_name: str | None = None


def _one_line(text: str | None) -> str:
    return _SPACE.sub(" ", text or "").strip()


def clean(text: str | None) -> str:
    """署名值：压成一行并去掉尖括号（尖括号是 ``名字 <邮箱>`` 的分隔符）。"""
    return _one_line((text or "").replace("<", " ").replace(">", " "))


def identity(conn: sqlite3.Connection, username: str, domain: str) -> str:
    """``显示名 <用户名@domain>``。账号不在了（或显示名是空的）就用用户名。"""
    row = conn.execute("SELECT display_name FROM user WHERE username = ?", (username,)).fetchone()
    name = clean(row["display_name"] if row is not None else "") or clean(username) or "unknown"
    local = re.sub(r"[\s<>@]+", "_", (username or "").strip()) or "unknown"
    return f"{name} <{local}@{domain}>"


def _subject(text: str) -> str:
    one = _one_line(text)
    if one.lower().startswith("kb:"):
        one = one[3:].strip()
    if len(one) > SUBJECT_MAX:
        one = one[: SUBJECT_MAX - 1] + "…"
    return f"kb: {one}"


def _body(text: str) -> str:
    stripped = (text or "").replace("\r\n", "\n").strip()
    if not stripped:
        return ""
    return "\n".join(f" {line}" if line.startswith("---") else line for line in stripped.split("\n"))


def _evidence(sources: Iterable[Mapping[str, Any]] | None) -> str:
    lines = []
    for ref in sources or ():
        value = _one_line(str(ref.get("value", "")))
        if not value:
            continue
        kind = _one_line(str(ref.get("kind", "note"))) or "note"
        note = _one_line(str(ref.get("note", "")))
        lines.append(f"  - {kind}: {value}" + (f"（{note}）" if note else ""))
    return "依据：\n" + "\n".join(lines) if lines else ""


def trailer_lines(
    conn: sqlite3.Connection,
    attribution: Attribution,
    domain: str,
    overridden: Iterable[str] = (),
) -> list[str]:
    a = attribution
    out = [f"Change-Type: {a.change_type}"]
    if a.contribution_id is not None:
        out.append(f"Contribution: {int(a.contribution_id)}")
    if a.proposal_id is not None:
        out.append(f"Proposal: {int(a.proposal_id)}")
    for key, user in (
        ("Reported-by", a.reported_by),
        ("Proposed-by", a.proposed_by),
        ("Reviewed-by", a.reviewed_by),
        ("Edited-by", a.edited_by),
    ):
        if user:
            out.append(f"{key}: {identity(conn, user, domain)}")
    if a.agent:
        out.append(f"Agent: {clean(a.agent)}")
    if a.draft_edited:
        out.append("Draft-Edited: true")
    gates = [clean(g) for g in overridden if clean(g)]
    if gates:
        out.append(f"Gates-Overridden: {', '.join(gates)}")
    return out


def commit_message(
    conn: sqlite3.Connection,
    *,
    subject: str,
    body: str,
    sources: Iterable[Mapping[str, Any]] | None,
    attribution: Attribution,
    domain: str,
    overridden: Iterable[str] = (),
) -> str:
    """一次落库的完整 commit message：主题 / 变更说明 / 依据 / 署名行。"""
    if attribution.change_type not in CHANGE_TYPES:
        raise ValueError(f"未知的 Change-Type：{attribution.change_type}")
    parts = [_subject(subject)]
    for chunk in (_body(body), _evidence(sources)):
        if chunk:
            parts.append(chunk)
    parts.append("\n".join(trailer_lines(conn, attribution, domain, overridden)))
    return "\n\n".join(parts) + "\n"
