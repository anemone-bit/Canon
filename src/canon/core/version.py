"""文档版本号：``sha256(文件原始字节)`` 的前 16 位十六进制。

必须按**原始字节**算：索引正文是按通用换行读的，CRLF 已被抹成 LF，拿它算会把一篇
CRLF 文件算成另一个版本——agent 带着那个版本来改，就永远对不上。

``get_doc`` 回给 agent、``write_kb`` 的 ``base_version``、落库后返回的新版本、索引里的
``doc.content_sha``，全是这一个函数算出来的。
"""

from __future__ import annotations

import hashlib

VERSION_HEX = 16


def content_version(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:VERSION_HEX]
