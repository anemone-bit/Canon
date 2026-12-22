"""Lark 发送层：群自定义机器人（webhook）、应用机器人（私信）、签名、卡片。

接口口径对照 open.larksuite.com 官方文档：

- **HTTP 200 不等于成功**：两种方式都看返回体里的 ``code``，非 0 就是失败；HTTP 4xx 的体同样要读出 ``code`` / ``msg``。
- webhook 开了签名时带 ``timestamp`` 与 ``sign``：以 ``f"{timestamp}\\n{secret}"`` 的 UTF-8 字节为 **key**、
  对**空消息**做 HMAC-SHA256，再 base64。时间戳与服务器相差不得超过 3600 秒。
- 应用机器人：先 ``tenant_access_token/internal`` 换 token（约 2 小时，进程内缓存），再按邮箱发消息；
  ``content`` 是卡片 JSON 的**字符串**，``uuid`` 让同一条消息 1 小时内只发一次。

**错误里不许带地址与密钥**：``LarkError`` 的文本只由「Lark 的 code + msg」或「异常的类型名」组成，
不用 ``str(原异常)``（urllib 的异常文本可能带 URL，webhook 地址本身就是口令）。传输函数可注入，测试不碰网络。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

#: (url, headers, body, timeout) → (HTTP 状态, 响应体)。**不抛 HTTP 错误**：4xx / 5xx 也要把状态与体交回来
Transport = Callable[[str, dict[str, str], bytes, float], tuple[int, bytes]]
#: (方法, url, headers, body, timeout) → (HTTP 状态, 响应体)：``Transport`` 加上方法、body 可为空（GET）。同样不抛 HTTP 错误
Request = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]]

#: 单次请求超时（秒）。一轮投递总预算另见 ``deliver.BUDGET_SECONDS``
TIMEOUT = 5.0
#: token 失效的几个码：丢掉缓存重取，只重试一次
TOKEN_EXPIRED_CODES = (99991661, 99991663, 99991668)
#: token 离过期不足这么多秒就先换（Lark：剩余不足 30 分钟再调会给新 token，所以现在换是安全的）
TOKEN_REFRESH_MARGIN = 300
#: 取 token 的回复里没有 ``expire`` 时按这个算（官方文档的 7200 秒）
DEFAULT_TOKEN_TTL = 7200
#: 拼进错误文本的 Lark ``msg`` 最多留多少字
MSG_MAX = 200
#: 一次回复最多读多少字节（回复本该只有几十字节）
READ_MAX = 1 << 20

_JSON_HEADERS = {"Content-Type": "application/json; charset=utf-8"}


class LarkError(Exception):
    """发不出去 / Lark 不认。``str(exc)`` 是给人看的一句话（会进 ``notification.error``、总览与命令行）。"""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        #: Lark 的 ``code``；网络层出错（或回复看不懂）为 ``None``
        self.code = code


def urllib_transport(url: str, headers: dict[str, str], body: bytes, timeout: float) -> tuple[int, bytes]:
    """真实传输：标准库 ``urllib``（运行期没有别的 HTTP 依赖）。HTTP 4xx / 5xx 也读出状态与体、不抛。

    网络层的错（连不上、超时、TLS）原样抛出，由调用方 ``_post`` 收成 ``LarkError``。
    """
    return urllib_request("POST", url, headers, body, timeout)


def urllib_request(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
) -> tuple[int, bytes]:
    """``urllib_transport`` 的任意方法版（机器人要 GET / PATCH）。HTTP 4xx / 5xx 读出状态与体、不抛；网络层的错原样抛。

    只放行 http(s)——``urllib`` 默认还认 ``file://`` 等，地址来自配置，也不该被带偏去读本地文件。
    """
    if not url.lower().startswith(("https://", "http://")):
        raise ValueError("只支持 http(s) 地址")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)  # noqa: S310 —— 上面限了协议
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return resp.status, resp.read(READ_MAX)
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, exc.read(READ_MAX)
        finally:
            exc.close()


def sign(secret: str, timestamp: int) -> str:
    """群机器人的签名：key = ``f"{timestamp}\\n{secret}"``，对空消息做 HMAC-SHA256，再 base64。"""
    key = f"{timestamp}\n{secret}".encode("utf-8")
    return base64.b64encode(hmac.new(key, b"", digestmod=hashlib.sha256).digest()).decode("ascii")


def encode(payload: dict[str, Any]) -> bytes:
    """请求体：原样 UTF-8 的 JSON（中文不转 ``\\uXXXX``，更不是 GBK）。"""
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def card(
    title: str,
    lines: Sequence[str],
    *,
    url: str = "",
    button: str = "打开",
    color: str = "blue",
) -> dict[str, Any]:
    """一张交互卡片：标题一行、字段几行、一个直达页面的按钮（没给 ``url`` 就不放按钮）。

    正文**一律 ``plain_text``**：行里拼进了用户可控的值（目录名、审核备注、用户名……），``lark_md`` 会把
    ``<at id=all></at>``、加粗、链接当富文本解释——任何登录用户就能借机器人在群里 @所有人。
    ``plain_text`` 里换行照样有效，这些行用不着 markdown。
    """
    elements: list[dict[str, Any]] = []
    if lines:
        elements.append({"tag": "div", "text": {"tag": "plain_text", "content": "\n".join(lines)}})
    if url:
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {"tag": "button", "text": {"tag": "plain_text", "content": button}, "url": url, "type": "default"}
                ],
            }
        )
    return {
        "header": {"title": {"tag": "plain_text", "content": title}, "template": color},
        "elements": elements,
    }


# ── 一次请求 ─────────────────────────────────────────────────────


def _post(
    transport: Transport | None, url: str, headers: dict[str, str], body: bytes, timeout: float
) -> dict[str, Any]:
    """发一次，返回已确认成功（HTTP 2xx 且 ``code == 0``）的回复体；其余一律抛 ``LarkError``。

    传输函数是在调用时才从模块里取的（不是默认参数），命令行的测试才换得掉它。
    """
    send = transport or urllib_transport
    try:
        status, raw = send(url, headers, body, timeout)
    except Exception as exc:  # noqa: BLE001 —— 任何网络层的错都收成 LarkError；文本只留类型名，不留 str(exc)
        raise LarkError(f"连不上 Lark：{type(exc).__name__}") from None
    return _parse(status, raw)


def call(
    request: Request | None, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
) -> dict[str, Any]:
    """``_post`` 的任意方法版：成功（HTTP 2xx 且 ``code == 0``）回整个回复体，其余抛 ``LarkError``，文本规则相同。"""
    send = request or urllib_request
    try:
        status, raw = send(method, url, headers, body, timeout)
    except Exception as exc:  # noqa: BLE001 —— 同 _post：只留类型名
        raise LarkError(f"连不上 Lark：{type(exc).__name__}") from None
    return _parse(status, raw)


def _parse(status: int, raw: bytes) -> dict[str, Any]:
    """看回复：HTTP 200 不等于成功，看体里的 ``code``；4xx 的体同样读出 ``code`` / ``msg``。"""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, AttributeError):
        data = None
    if not isinstance(data, dict):
        raise LarkError(f"Lark 返回了看不懂的内容（HTTP {status}）")
    code = data.get("code", data.get("StatusCode"))  # 老版本的群机器人回的是 StatusCode
    if isinstance(code, bool) or not isinstance(code, int):
        raise LarkError(f"Lark 返回了看不懂的内容（HTTP {status}）")
    if code != 0:
        msg = str(data.get("msg", data.get("StatusMessage", "")))[:MSG_MAX]
        raise LarkError(f"Lark 返回 {code}：{msg}", code)
    if not 200 <= status < 300:
        raise LarkError(f"Lark 返回 HTTP {status}", None)
    return data


# ── 群自定义机器人 ───────────────────────────────────────────────


def send_webhook(
    url: str,
    card: dict[str, Any],  # noqa: A002 —— 与模块里的 card() 同名，调用方都用关键字或第二位置参数
    *,
    secret: str = "",
    transport: Transport | None = None,
    timestamp: int | None = None,
    timeout: float = TIMEOUT,
) -> None:
    """往群自定义机器人发一张卡片。给了 ``secret`` 就带 ``timestamp`` 与 ``sign``。失败抛 ``LarkError``。"""
    payload: dict[str, Any] = {"msg_type": "interactive", "card": card}
    if secret:
        ts = int(time.time()) if timestamp is None else int(timestamp)
        payload["timestamp"] = str(ts)
        payload["sign"] = sign(secret, ts)
    _post(transport, url, dict(_JSON_HEADERS), encode(payload), timeout)


# ── 应用机器人（私信） ───────────────────────────────────────────
class AppClient:
    """自建应用机器人：换 token（进程内缓存）、按邮箱发卡片。线程安全（缓存与重取在一把锁里）。"""

    def __init__(
        self,
        base_url: str,
        app_id: str,
        app_secret: str,
        *,
        transport: Transport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._app_id = app_id
        self._app_secret = app_secret
        self._transport = transport
        self._clock = clock
        self._lock = threading.Lock()
        self._token = ""
        self._expires_at = 0.0

    def token(self) -> str:
        """缓存的 token；离过期不足 ``TOKEN_REFRESH_MARGIN`` 秒（或还没取过）就换一个新的。"""
        with self._lock:
            now = self._clock()
            if self._token and now < self._expires_at - TOKEN_REFRESH_MARGIN:
                return self._token
            data = _post(
                self._transport,
                f"{self._base}/open-apis/auth/v3/tenant_access_token/internal",
                dict(_JSON_HEADERS),
                encode({"app_id": self._app_id, "app_secret": self._app_secret}),
                TIMEOUT,
            )
            token = data.get("tenant_access_token")
            if not isinstance(token, str) or not token:
                raise LarkError("Lark 没有给出 token")
            ttl = data.get("expire")
            self._token = token
            self._expires_at = now + (ttl if isinstance(ttl, (int, float)) and ttl > 0 else DEFAULT_TOKEN_TTL)
            return token

    def _forget_token(self) -> None:
        with self._lock:
            self._token, self._expires_at = "", 0.0

    def send_card(self, email: str, card: dict[str, Any], *, uuid: str = "", timeout: float = TIMEOUT) -> None:  # noqa: A002
        """给这个邮箱的人发一张卡片。token 失效（``TOKEN_EXPIRED_CODES``）→ 丢掉缓存重取，**只重试一次**。"""
        for attempt in (1, 2):
            try:
                self._send(self.token(), email, card, uuid, timeout)
                return
            except LarkError as exc:
                if attempt == 1 and exc.code in TOKEN_EXPIRED_CODES:
                    self._forget_token()
                    continue
                raise

    def _send(self, token: str, email: str, card: dict[str, Any], uuid: str, timeout: float) -> None:  # noqa: A002
        body: dict[str, Any] = {
            "receive_id": email,
            "msg_type": "interactive",
            "content": json.dumps(card, ensure_ascii=False),  # 卡片 JSON 的字符串，不是对象
        }
        if uuid:
            body["uuid"] = uuid
        headers = {**_JSON_HEADERS, "Authorization": f"Bearer {token}"}
        _post(self._transport, f"{self._base}/open-apis/im/v1/messages?receive_id_type=email", headers, encode(body), timeout)
