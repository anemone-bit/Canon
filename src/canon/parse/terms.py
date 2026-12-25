"""哪些词没有信息量：停用词表，以及不该进首页词云的词。词频本身在 ``indexing/passes.py`` 里算。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

_STOPWORDS_FILE = Path(__file__).with_name("stopwords.txt")


@lru_cache(maxsize=1)
def load_stopwords() -> frozenset[str]:
    text = _STOPWORDS_FILE.read_text(encoding="utf-8")
    return frozenset(line.strip() for line in text.splitlines() if line.strip())


def is_noise(term: str) -> bool:
    """不该进词云的 token。

    四类：停用词（大小写不敏感，源文本里 CRM/crm 这类同词异形很常见）、单字
    （中文单字几乎不携带主题，英文单字更不）、纯数字、带百分号的——「50%」，以及网址里
    转义过的中文（``%E6%8E%A5`` 会切成 ``E6%``、``8E%``……）。
    """
    stopwords = load_stopwords()
    if term in stopwords or term.lower() in stopwords:
        return True
    if len(term) < 2:
        return True
    return term.isdigit() or "%" in term
