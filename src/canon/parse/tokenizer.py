"""中文分词。FTS5 内置分词器切不开中文，所以索引侧与查询侧都先过 jieba。"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Iterator

import jieba

jieba.setLogLevel(logging.WARNING)  # 首次加载词典的进度不往终端里印

#: 分词规则的版本。规则变了就加一：存着的分词结果按旧规则切的，不能沿用，索引要整库重建一次
TOKENIZER_REV = 2

#: 一个词至少要有一个字母、数字或文字。纯符号（``--``、``__``）FTS5 自己会丢掉，当成检索词就永远打空
_WORD_RE = re.compile(r"[^\W_]")

# jieba 只认汉字与 ASCII，别的文字会被它拆成单字，要先整段切出来。各段的边界：
# - 带变音符号的拉丁字母连着旁边的 ASCII 一起算（Größe）；别的文字不连，免得「Dockerを」搜不到 Docker；
# - 片假名、平假名各算一段：片假名多是名词，夹在句子里也要搜得到；
# - 组合符号（拆开写的重音、泰文印地文的元音）在正则里不算 ``\w``，得明写出来，不然一个词从中间断开。
_LATIN = "\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u024f\u0300-\u036f\u1e00-\u1eff"
_HAN = "\u3005\u3007\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff"
_HIRAGANA = "\u3041-\u3096\u3099-\u309f\u30fc"
_KATAKANA = "\u30a1-\u30fa\u30fc-\u30ff\u31f0-\u31ff\uff66-\uff9f\u3099\u309a"
_MARKS = "".join(c for c in map(chr, range(0x0300, 0x1D00)) if unicodedata.category(c).startswith("M"))
_OTHER = f"[^\\W_0-9A-Za-z{_LATIN}{_HAN}{_HIRAGANA}{_KATAKANA}]"
_NON_JIEBA_RE = re.compile(
    # 开头的反向断言不只是为了整段：没有它，一长串 ASCII（内嵌的 base64）会从每个位置各扫一遍
    f"(?<![0-9A-Za-z{_LATIN}])[0-9A-Za-z]*[{_LATIN}][0-9A-Za-z{_LATIN}]*"
    f"|[{_KATAKANA}]+|[{_HIRAGANA}]+|{_OTHER}+(?:[{_MARKS}]{_OTHER}*)*"
)


def tokenize(text: str) -> str:
    """切词后用空格连接，交给 FTS5 的 unicode61 分词器按空白再切一次。"""
    return " ".join(query_tokens(text))


def query_tokens(text: str) -> list[str]:
    """切出可检索的 token：丢掉标点、空白与纯符号。"""
    return [t for t in _pieces(text) if _WORD_RE.search(t)]


def _pieces(text: str) -> Iterator[str]:
    pos = 0
    for m in _NON_JIEBA_RE.finditer(text):
        yield from jieba.cut_for_search(text[pos : m.start()])
        yield m.group()
        pos = m.end()
    yield from jieba.cut_for_search(text[pos:])
