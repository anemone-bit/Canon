"""分区（zone）与目录。

**分区名就是目录**：规范（``core/layout.py``）声明过的分区用它的 ``path``，没声明的用顶层目录名，
根级文档是 ``.``。所以两个方向都不需要映射表，任意目录结构的知识库都有分区。

分区只做展示、筛选与写入规则的分组；**权限只看目录**（``core/scopes.py``），别混用两套真相。
"""

from __future__ import annotations

import re

from canon.core.layout import ROOT_ZONE


def normalize_rel_path(rel_path: str) -> str:
    """统一成不带前导 ./ 与 / 的 POSIX 相对路径。"""
    p = rel_path.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


# 目录名允许中文；禁的是分隔符、点段与控制字符。
_DIR_SEGMENT = re.compile("^[^/\\\\\x00-\x1f]+$")


class BadPath(ValueError):
    """提案给的落点不合法。"""


def zone_dir(zone: str) -> str:
    """分区所在的目录（相对库根）；根级分区是空串。"""
    return "" if zone == ROOT_ZONE else zone


def normalize_dir(sub: str | None) -> str:
    """规范化一个子目录。空 / None → 空串。只做**语法**校验。"""
    text = normalize_rel_path(sub or "").strip().strip("/")
    if not text:
        return ""
    parts = text.split("/")
    for seg in parts:
        if seg in ("", ".", ".."):
            raise BadPath(f"目录里不许出现 {seg!r} 这样的路径段")
        if not _DIR_SEGMENT.match(seg):
            raise BadPath(f"目录名不合法：{seg!r}")
    return "/".join(parts)


def path_in_zone(zone: str, sub: str | None, filename: str) -> str:
    """拼出落点。分区名与子目录都过 ``normalize_dir``（没有 ``..``、没有空段），
    结果只可能落在这个分区的目录之内。"""
    name = (filename or "").strip().strip("/")
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise BadPath(f"文件名不合法：{filename!r}")
    return "/".join(x for x in (normalize_dir(zone_dir(zone)), normalize_dir(sub), name) if x)
