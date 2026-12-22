"""密钥箱：主密钥的解析与生成，以及 AES-256-GCM 的加解密。

公共模块，不带「组」的概念：``aad`` 由调用方给。系统设置用 ``"app_setting:<组>"``，机器人问答
用它自己的前缀。``aad`` 把密文绑在它所属的位置上：把 ``llm`` 的密文挪到别的行就解不开。

**任何异常文本里都没有明文、密钥、密文**：解不开一律是固定的一句话。
"""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

#: 主密钥所在的环境变量
ENV_KEY = "CANON_SECRET_KEY"

_PREFIX = "v1:"
_KEY_BYTES = 32
_NONCE_BYTES = 12


class SecretBoxError(ValueError):
    """解不开的一切原因（前缀、编码、校验、aad、UTF-8）。文本固定，没有明文与密钥。"""


def generate_key() -> str:
    """新的主密钥：32 个随机字节的 urlsafe-base64（带 ``=``，44 个字符）。"""
    return base64.urlsafe_b64encode(os.urandom(_KEY_BYTES)).decode("ascii")


def parse_key(raw: str | None) -> bytes | None:
    """去首尾空白后按 urlsafe-base64 解；带不带 ``=`` 都认；解出来不是 32 字节一律 None。"""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        key = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        return None
    return key if len(key) == _KEY_BYTES else None


def seal(key: bytes, plaintext: str, *, aad: str) -> str:
    """加密：``"v1:" + urlsafe_b64(nonce ‖ 密文与校验)``，每次 12 字节随机 nonce。"""
    nonce = os.urandom(_NONCE_BYTES)
    body = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
    return _PREFIX + base64.urlsafe_b64encode(nonce + body).decode("ascii")


def open_(key: bytes, token: str, *, aad: str) -> str:
    """解密。前缀、base64、校验、aad、UTF-8 任一不对都是 ``SecretBoxError``。"""
    try:
        if not token.startswith(_PREFIX):
            raise ValueError
        raw = base64.urlsafe_b64decode(token[len(_PREFIX):].encode("ascii"))
        if len(raw) <= _NONCE_BYTES:
            raise ValueError
        nonce, body = raw[:_NONCE_BYTES], raw[_NONCE_BYTES:]
        return AESGCM(key).decrypt(nonce, body, aad.encode("utf-8")).decode("utf-8")
    except (InvalidTag, binascii.Error, ValueError, UnicodeError):
        # 不带异常链：上游的异常文本里可能有片段
        raise SecretBoxError("密文解不开") from None
