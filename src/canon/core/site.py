"""对外地址：拼文档链接用（``whoami.site``、工具返回里的 ``url``）。

线上反代回源时 Host 是源站 IP（未备案域名会被云厂商拦），直接用 Host 会拼出外面打不开的
``http://<源站 IP>:8080/doc/…``。所以顺序是：``CANON_PUBLIC_URL`` → ``X-Forwarded-Proto`` +
``X-Forwarded-Host`` → 请求本身的 Host。``headers`` 的键要小写（MCP 中间件自己拼的 dict 是小写，
Starlette 的 Headers 不区分大小写）。

**不可信输入**：没有 ``CANON_PUBLIC_URL`` 时，这个值整个是从当次请求的头拼出来的
（``X-Forwarded-Host`` / ``X-Forwarded-Proto`` / ``Host`` 都是客户端或反代自报的）。
算出来的地址只能原样回给**发这次请求的人自己**，不能落库、不能存进别人也能看到的地方——
那等于把请求头的内容变成了持久化数据。
"""

from __future__ import annotations

from collections.abc import Mapping

_SCHEMES = frozenset({"http", "https"})


def _first(value: str | None) -> str:
    # 多级反代时这些头是逗号分隔的列表，最前面那个是离用户最近的
    return (value or "").split(",")[0].strip()


def site_url(public_url: str, headers: Mapping[str, str], scheme: str = "http") -> str:
    if public_url and public_url.strip():
        return public_url.strip().rstrip("/")
    host = _first(headers.get("x-forwarded-host"))
    if host:
        proto = _first(headers.get("x-forwarded-proto")).lower()
        if proto not in _SCHEMES:
            # X-Forwarded-Proto 是客户端能自报的头：塞一个 javascript: 之类的非法协议进来，
            # 不接受，退回调用方给的默认 scheme。
            proto = scheme or "http"
        return f"{proto}://{host}"
    host = _first(headers.get("host"))
    return f"{scheme or 'http'}://{host}" if host else ""
