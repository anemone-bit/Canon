"""共享的路径解析helper（get_doc raw=True）。

``writeback.engine`` 的落库预检与 ``agent.tools`` 的 ``get_doc(raw=True)`` 都要回答同一个
问题：一个库内相对路径，磁盘上**真正**落在哪——穿过目录符号链接、Windows NTFS 短文件名
别名之后。字面上合规的路径可能因为中间一段是符号链接、或者是某个目录的 8.3 短名别名，
实际指向了别处；只有 ``resolve()`` 之后再跟字面路径比对，才能发现这种不一致。
"""

from __future__ import annotations

from pathlib import Path


def resolved_rel(root: Path, rel: str) -> str | None:
    """``rel`` 真正落在磁盘上的哪个相对位置。越出 ``root`` 范围（含被符号链接带出去的）回 None。"""
    base = root.resolve()
    try:
        return (base / rel).resolve().relative_to(base).as_posix()
    except ValueError:
        return None
