"""中文分词。FTS5 内置分词器切不开中文，所以索引侧与查询侧都先过 jieba。"""

from __future__ import annotations

import re

import logging

import jieba

jieba.setLogLevel(logging.WARNING)  # 首次加载词典的进度不往终端里印

_KEEP_RE = re.compile(r"^[0-9A-Za-z一-鿿_.+#-]+$")


def tokenize(text: str) -> str:
    """切词后用空格连接，交给 FTS5 的 unicode61 分词器按空白再切一次。"""
    return " ".join(query_tokens(text))


def query_tokens(text: str) -> list[str]:
    """切出可检索的 token：丢掉纯标点与空白。"""
    return [
        t for t in (tok.strip() for tok in jieba.cut_for_search(text)) if _KEEP_RE.match(t)
    ]
