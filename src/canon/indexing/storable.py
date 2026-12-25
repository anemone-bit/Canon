"""把 frontmatter 变成一定存得下的样子。

YAML 写得出 JSON 与 SQLite 装不下的东西：日期当键、``"\\ud83d"`` 这样的半个字符、引用自己的锚点、
几百字节展开成几十兆的别名。哪篇写成这样只影响哪篇，不能让整轮索引停下来。
"""

from __future__ import annotations

import json
import math
from typing import Any

#: 一篇的 frontmatter 展开后最多这么多字。YAML 别名写出来很短，每多套一层，展开约大 9 倍
MAX_CHARS = 256 * 1024


class _TooBig(ValueError):
    pass


def storable(data: dict[Any, Any]) -> tuple[dict[str, Any], str | None]:
    """返回（存得下的 frontmatter, 问题）。存不下的那几个顶层键丢掉，其余照留；没有问题就是 None。"""
    out: dict[str, Any] = {}
    problems: list[str] = []
    room = MAX_CHARS
    for key, value in data.items():
        name = _key(key)
        left = [room - len(name)]
        try:
            out[name] = _plain(value, left)
            room = left[0]
        except _TooBig:
            problems.append(f"{name} 展开后太大，没有收")
        except RecursionError:
            problems.append(f"{name} 引用了自己，或套得太深，没有收")
    return out, "；".join(problems) or None


def whole_text(text: str) -> str:
    """把 ``\\ud83d\\ude80`` 这样拆成两半的字符拼回去，配不成对的换成 ``\\ufffd``。没有这种字符就原样返回。"""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return text


def _key(key: Any) -> str:
    if isinstance(key, str):
        return whole_text(key)
    # 数字、布尔、空值照 JSON 的写法（true、null），日期之类照字面
    return json.dumps(key) if key is None or isinstance(key, (bool, int, float)) else str(key)


def _plain(value: Any, left: list[int]) -> Any:
    """递归换成 JSON 写得出的值；``left`` 是还能放多少字，边展开边扣，不等全展开了才发现太大。"""
    left[0] -= len(value) + 1 if isinstance(value, str) else 1
    if left[0] < 0:
        raise _TooBig
    if isinstance(value, str):
        return whole_text(value)
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            name = _key(key)
            left[0] -= len(name)
            out[name] = _plain(item, left)
        return out
    if isinstance(value, (list, tuple)):
        return [_plain(item, left) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)  # JSON 没有 NaN / Infinity，网页端解析不了
    return value
