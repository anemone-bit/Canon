"""知识导出。

三条硬性规则：
① 按调用者当时的可见范围裁剪——``viewer`` 是必填，
  没有「导出全部」的快捷方式，导出绝不能成为绕过 zone 硬墙的旁路；
② 包内必须有 manifest.json；
③ 每次导出记一条审计，无开关。

一个已知且被接受的性质：导出等于把权限快照固化在本地。用户下载后，服务端
再改其角色或停号，本地那份包不会跟着失效。本项目接受这一点（内部工具），
不做 DRM，靠 manifest 里的 roles/scopes 与审计留痕事后可查。
"""

from __future__ import annotations

import datetime
import json
import sqlite3
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from canon.core import audit
from canon.core.db import get_meta
from canon.identity.access import Viewer
from canon.query.docs import scope_clause


@dataclass(frozen=True, slots=True)
class Manifest:
    exported_at: str
    user: str
    roles: tuple[str, ...]
    scopes: tuple[tuple[str, bool], ...]
    kb_commit_sha: str | None
    doc_count: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "exported_at": self.exported_at,
            "user": self.user,
            "roles": list(self.roles),
            "scopes": [{"prefix": p, "allow": a} for p, a in self.scopes],
            "kb_commit_sha": self.kb_commit_sha,
            "doc_count": self.doc_count,
        }


def exportable_docs(conn: sqlite3.Connection, *, viewer: Viewer) -> list[sqlite3.Row]:
    """导出的唯一取数入口。可见范围来自 Viewer，看不到就导出空。"""
    scope = scope_clause(conn, viewer)
    if scope is None:
        return []
    clause, params = scope
    return conn.execute(
        f"SELECT d.path, d.frontmatter, d.body, d.fm_present FROM doc d "
        f"WHERE {clause} ORDER BY d.path",
        params,
    ).fetchall()


def _reassemble(row: sqlite3.Row) -> str:
    """把 doc 行还原成原始 md 全文。

    body 是去掉 frontmatter 后的原文；frontmatter 从 JSON 还原成 YAML 块。
    解包后即得一个可直接索引的知识库副本。
    """
    if not row["fm_present"]:
        return row["body"]
    data = json.loads(row["frontmatter"])
    if not data:
        return row["body"]
    block = yaml.safe_dump(
        data,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    return f"---\n{block}---\n{row['body']}"


def export_zip(
    conn: sqlite3.Connection,
    dest: Path,
    *,
    user: str,
    viewer: Viewer,
    now: datetime.datetime | None = None,
) -> Manifest:
    """打包导出，返回 manifest。审计无条件写入，没有关掉它的参数。"""
    rows = exportable_docs(conn, viewer=viewer)
    roles = viewer.roles
    kb_commit_sha = get_meta(conn, "commit_sha")
    manifest = Manifest(
        exported_at=audit.now_iso(now),
        user=user,
        roles=tuple(roles),
        scopes=viewer.flat_scopes,
        kb_commit_sha=kb_commit_sha,
        doc_count=len(rows),
    )
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "manifest.json",
            json.dumps(manifest.as_dict(), ensure_ascii=False, indent=2),
        )
        for row in rows:
            zf.writestr(row["path"], _reassemble(row))
    audit.record(
        conn,
        actor=user,
        action="export",
        detail={
            "roles": list(roles),
            "scopes": [[p, a] for p, a in viewer.flat_scopes],
            "doc_count": len(rows),
            "kb_commit_sha": kb_commit_sha,
            "dest": dest.name,
        },
        now=now,
    )
    return manifest
