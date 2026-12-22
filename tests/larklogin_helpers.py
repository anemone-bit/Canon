"""Lark 登录测试共用的帮手（不是测试文件）：假的 Lark 授权 / 用户信息接口、测试用的 Secret 与 App ID。

``tests/`` 不是包，测试里 ``from larklogin_helpers import …``。任务 3 起各任务共用，往里加东西别改已有的行为。

``FakeLark`` 的用法（可调用，签名同 ``notify.lark.Request``，直接当 ``request=`` 传给 ``lark_oauth`` 的函数）::

    fake = FakeLark()                                                  # 默认：换 token 成功、用户是 on_u1 / 张三
    fake = FakeLark(user={"union_id": "on_u2", "email": "a@x.com"})    # user 里的键盖掉默认的 data 字段
    fake = FakeLark(token_reply=(200, {"code": 20010, "error": "x"}))  # 整个换 token 的回复：(状态, dict 或原始 bytes)
    fake = FakeLark(user_reply=(401, {"code": 99991668, "msg": "x"}))  # 整个取用户信息的回复；和 user= 二选一，都给 → ValueError
    fake = FakeLark(raise_on={"/oauth/token"})                         # 打到以这些结尾的地址就抛 OSError
    fake = FakeLark(raise_on="/oauth/token")                           # 单个字符串 = 一个后缀（不会按字符拆开）
    fake = FakeLark(raise_on={"/user_info": TimeoutError("boom")})     # 或者给 {地址结尾: 要抛的异常（类或实例）}

- 按 URL 结尾分派：``/oauth/token`` → ``token_reply``，``/user_info`` → ``user_reply``（没给就由 ``user=`` 拼）。
- **不认识的地址一律大声失败**：记进 ``.unexpected`` 之后抛 ``UnexpectedLarkCall``——它派生自 ``BaseException``，
  生产代码里的 ``except Exception`` 吞不掉（吞掉的话测试只会看到一句 ``连不上 Lark：…``，找不到原因）。
- ``.calls``：收到的每个请求 ``(方法, url, headers, body)``，``body`` 是原始 ``bytes | None``；抛了错的、不认识的也先记再抛。
  ``.calls_to("/oauth/token")``：只要地址以它结尾的那几条。``.unexpected``：其中不认识的那些（同样的四元组）。
- ``.timeouts``：每次调用收到的 ``timeout``，与 ``.calls`` 一一对应、同一个顺序。
- ``.raise_on``：可随时改（``fake.raise_on = {…}`` 或往 dict 里加）；集合 / 列表 / 单个字符串 = 抛 ``OSError``，dict = 抛指定的异常。
- ``.token_reply`` / ``.user_reply``：同样可以随时换。
- 常量：``TOKEN``（默认换到的 user_access_token）、``SECRET``、``APP_ID``——测试里断言它们**没出现**在任何异常 / 日志 / 返回里。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

SECRET = "APPSECRETSENTINEL"
APP_ID = "cli_test"
TOKEN = "UATSENTINEL"

#: 取用户信息默认回的 ``data``；``FakeLark(user=…)`` 的键盖在它上面
USER_DEFAULTS: dict[str, Any] = {
    "union_id": "on_u1",
    "open_id": "ou_u1",
    "tenant_key": "t_main",
    "name": "张三",
    "en_name": "",
    "email": "",
}

Reply = tuple[int, "dict[str, Any] | bytes"]
Call = tuple[str, str, dict[str, str], "bytes | None"]


class UnexpectedLarkCall(BaseException):
    """请求打到了 ``FakeLark`` 不认识的地址。故意派生自 ``BaseException``（不是 ``Exception``），让 ``except Exception`` 藏不住它。"""


def _raw(reply: Reply) -> tuple[int, bytes]:
    status, body = reply
    if isinstance(body, bytes):
        return status, body
    return status, json.dumps(body, ensure_ascii=False).encode("utf-8")


class FakeLark:
    """假的 Lark：用法见模块文档。不碰网络。"""

    def __init__(
        self,
        *,
        token_reply: Reply | None = None,
        user: Mapping[str, Any] | None = None,
        user_reply: Reply | None = None,
        raise_on: str | Iterable[str] | Mapping[str, BaseException | type[BaseException]] | None = None,
    ) -> None:
        if user is not None and user_reply is not None:
            raise ValueError("user= 和 user_reply= 只能给一个：user_reply 是整个回复，user 是往默认 data 上盖的字段")
        self.token_reply: Reply = token_reply or (
            200,
            {"code": 0, "access_token": TOKEN, "token_type": "Bearer", "expires_in": 7200},
        )
        self.user_reply: Reply = user_reply or (200, {"code": 0, "data": {**USER_DEFAULTS, **(user or {})}})
        self.raise_on: str | Iterable[str] | Mapping[str, BaseException | type[BaseException]] = (
            raise_on if raise_on is not None else set()
        )
        self.calls: list[Call] = []
        self.timeouts: list[float] = []
        self.unexpected: list[Call] = []

    def calls_to(self, suffix: str) -> list[Call]:
        return [c for c in self.calls if c[1].endswith(suffix)]

    def __call__(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
    ) -> tuple[int, bytes]:
        call: Call = (method, url, dict(headers), body)
        self.calls.append(call)
        self.timeouts.append(timeout)
        exc = self._exception_for(url)
        if exc is not None:
            raise exc
        if url.endswith("/oauth/token"):
            return _raw(self.token_reply)
        if url.endswith("/user_info"):
            return _raw(self.user_reply)
        self.unexpected.append(call)
        raise UnexpectedLarkCall(f"FakeLark 不认识这个地址：{method} {url}")

    def _exception_for(self, url: str) -> BaseException | None:
        if isinstance(self.raise_on, Mapping):
            for suffix, exc in self.raise_on.items():
                if url.endswith(suffix):
                    return exc() if isinstance(exc, type) else exc
            return None
        suffixes = (self.raise_on,) if isinstance(self.raise_on, str) else self.raise_on
        for suffix in suffixes:
            if url.endswith(suffix):
                return OSError("simulated network failure")
        return None
