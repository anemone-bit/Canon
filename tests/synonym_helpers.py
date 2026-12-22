"""检索同义词表各任务的测试共用的帮手（不是测试文件）：造词表、造知识库、全量索引。

``tests/`` 不是包，测试里 ``from synonym_helpers import …``。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from canon.indexing.indexer import Indexer

#: 词表在知识库里的路径。照抄字面值、不引 ``SYNONYM_DOC_PATH``：常量被改了，用例要红。
LEXICON_PATH = "00-检索同义词表.md"


def lexicon_doc(*rows: str) -> str:
    """一篇词表：标题 + 一张「等价词 | 单向带上 | 说明」表，``rows`` 是表的数据行（原样）。"""
    return "\n".join(
        ["# 检索同义词表", "", "| 等价词 | 单向带上 | 说明 |", "|---|---|---|", *rows, ""]
    )


def doc(title: str, body: str) -> str:
    """一篇普通文档：``# 标题`` + 正文，不带 frontmatter。"""
    return f"# {title}\n\n{body}\n"


def make_kb(tmp_path: Path, docs: dict[str, str]) -> Path:
    """在 ``tmp_path / "kb"`` 下按 ``{相对路径: 全文}`` 写文件，返回根目录（不是 git 仓库）。"""
    kb = tmp_path / "kb"
    kb.mkdir(parents=True, exist_ok=True)
    for rel, text in docs.items():
        target = kb / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))
    return kb


def reindex(conn: sqlite3.Connection, kb: Path) -> None:
    """全量索引一遍。"""
    Indexer(conn).full_rebuild(kb)
