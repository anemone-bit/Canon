"""Lark 发送层（任务 2）：签名、群机器人 webhook、应用机器人的 token 缓存、卡片形状。

传输函数一律是假的（记下每次调用的 url / headers / body），**不发真请求**。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import urllib.error
import urllib.request
from dataclasses import dataclass

import pytest

from canon.notify import lark, outbox, render
from canon.notify.lark import AppClient, LarkError, card, encode, send_webhook, sign

URL = "https://open.larksuite.com/open-apis/bot/v2/hook/SECRET-TOKEN"
BASE = "https://open.larksuite.com"
OK = (200, b'{"code":0,"msg":"success"}')


@dataclass
class Call:
    url: str
    headers: dict
    body: bytes
    timeout: float

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class Fake:
    """假传输。``replies`` 里每一项是 (状态, 体) 或一个要抛的异常；调用次数超过了就一直回最后一项。"""

    def __init__(self, *replies):
        self.replies = replies or (OK,)
        self.calls: list[Call] = []

    def __call__(self, url, headers, body, timeout):
        self.calls.append(Call(url, dict(headers), body, timeout))
        reply = self.replies[min(len(self.calls), len(self.replies)) - 1]
        if isinstance(reply, BaseException):
            raise reply
        return reply


class AppFake:
    """应用机器人的假传输：按路径分流，token 接口每次发一个新的（t-1、t-2……）。"""

    def __init__(self, *, message_replies=(OK,), expire=7200):
        self.tokens = 0
        self.expire = expire
        self.message_replies = message_replies
        self.calls: list[Call] = []

    def __call__(self, url, headers, body, timeout):
        call = Call(url, dict(headers), body, timeout)
        self.calls.append(call)
        if url.endswith("/open-apis/auth/v3/tenant_access_token/internal"):
            self.tokens += 1
            data = {"code": 0, "msg": "ok", "tenant_access_token": f"t-{self.tokens}", "expire": self.expire}
            return 200, json.dumps(data).encode()
        n = len(self.messages())
        return self.message_replies[min(n, len(self.message_replies)) - 1]

    def token_calls(self):
        return [c for c in self.calls if "tenant_access_token" in c.url]

    def messages(self):
        return [c for c in self.calls if "/im/v1/messages" in c.url]


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


# ── 签名与 webhook ───────────────────────────────────────────────


def test_sign_matches_reference():
    # 官方口径：key = f"{timestamp}\n{secret}"，对**空消息**做 HMAC-SHA256，再 base64。这里用标准库独立算一遍
    key = b"1599360473\nmysecret"
    expected = base64.b64encode(hmac.new(key, b"", digestmod=hashlib.sha256).digest()).decode("ascii")
    assert sign("mysecret", 1599360473) == expected
    assert sign("mysecret", 1599360474) != expected, "时间戳变了签名就变"
    assert sign("other", 1599360473) != expected


def test_webhook_body_is_utf8_chinese():
    fake = Fake()
    send_webhook(URL, card("新贡献待审 #7", ["类型：内容有误"]), transport=fake)
    body = fake.calls[0].body
    assert "新贡献待审".encode("utf-8") in body  # 原样 UTF-8，不是 \uXXXX 转义，更不是 GBK
    assert "新贡献待审".encode("gbk") not in body
    assert b"\\u" not in body
    assert fake.calls[0].headers["Content-Type"] == "application/json; charset=utf-8"
    assert json.loads(body.decode("utf-8"))["msg_type"] == "interactive"


def test_webhook_posts_to_the_given_address_with_the_timeout():
    fake = Fake()
    send_webhook(URL, card("t", []), transport=fake, timeout=2.5)
    assert fake.calls[0].url == URL
    assert fake.calls[0].timeout == 2.5
    assert lark.TIMEOUT == 5.0, "默认单次请求超时 5 秒"
    send_webhook(URL, card("t", []), transport=fake)
    assert fake.calls[1].timeout == lark.TIMEOUT


def test_webhook_adds_timestamp_and_sign_only_with_secret():
    fake = Fake()
    send_webhook(URL, card("t", []), transport=fake)
    plain = fake.calls[0].json()
    assert "timestamp" not in plain and "sign" not in plain
    assert set(plain) == {"msg_type", "card"}

    send_webhook(URL, card("t", []), secret="mysecret", transport=fake, timestamp=1599360473)
    signed = fake.calls[1].json()
    assert signed["timestamp"] == "1599360473", "时间戳是字符串形式的秒"
    key = b"1599360473\nmysecret"
    assert signed["sign"] == base64.b64encode(hmac.new(key, b"", digestmod=hashlib.sha256).digest()).decode()
    assert "mysecret" not in fake.calls[1].body.decode("utf-8"), "密钥本身不上线"


def test_webhook_default_timestamp_is_now(monkeypatch):
    monkeypatch.setattr(lark.time, "time", lambda: 1700000000.9)
    fake = Fake()
    send_webhook(URL, card("t", []), secret="s", transport=fake)
    assert fake.calls[0].json()["timestamp"] == "1700000000"


def test_http_200_with_nonzero_code_raises():
    fake = Fake((200, b'{"code":19024,"msg":"Key Words Not Found"}'))
    with pytest.raises(LarkError) as e:
        send_webhook(URL, card("t", []), transport=fake)
    assert e.value.code == 19024
    assert str(e.value) == "Lark 返回 19024：Key Words Not Found"


def test_http_400_body_code_is_read():
    fake = Fake((400, '{"code":230013,"msg":"Bot has NO availability to this user."}'.encode()))
    with pytest.raises(LarkError) as e:
        send_webhook(URL, card("t", []), transport=fake)
    assert e.value.code == 230013
    assert "230013" in str(e.value)


def test_success_needs_code_zero_and_a_2xx_status():
    send_webhook(URL, card("t", []), transport=Fake((200, b'{"code":0,"msg":"success"}')))
    with pytest.raises(LarkError):
        send_webhook(URL, card("t", []), transport=Fake((500, b'{"code":0}')))
    with pytest.raises(LarkError) as e:
        send_webhook(URL, card("t", []), transport=Fake((200, b'{"msg":"no code here"}')))
    assert e.value.code is None


def test_a_body_that_is_not_json_is_an_error_with_the_status():
    with pytest.raises(LarkError) as e:
        send_webhook(URL, card("t", []), transport=Fake((502, b"<html>Bad Gateway</html>")))
    assert e.value.code is None
    assert "502" in str(e.value)
    assert "Bad Gateway" not in str(e.value), "不把对方的页面原样塞进错误"


def test_error_text_never_contains_url():
    def boom(url, headers, body, timeout):
        raise OSError(f"cannot reach {url}")

    with pytest.raises(LarkError) as e:
        send_webhook("https://open.larksuite.com/open-apis/bot/v2/hook/SECRET-TOKEN", card("t", []), transport=boom)
    assert "SECRET-TOKEN" not in str(e.value)
    assert e.value.code is None
    assert str(e.value) == "连不上 Lark：OSError"
    assert e.value.__cause__ is None and e.value.__suppress_context__, "也不让日志里的异常链把原文带出来"


def test_a_timeout_reads_as_such():
    def slow(url, headers, body, timeout):
        raise TimeoutError("timed out")

    with pytest.raises(LarkError) as e:
        send_webhook(URL, card("t", []), transport=slow)
    assert str(e.value) == "连不上 Lark：TimeoutError"


def test_lark_msg_is_clipped():
    long = "x" * 5000
    with pytest.raises(LarkError) as e:
        send_webhook(URL, card("t", []), transport=Fake((200, json.dumps({"code": 1, "msg": long}).encode())))
    assert len(str(e.value)) < 400


# ── 真实传输函数（不碰网络：urlopen 换成假的） ────────────────────
class _Resp:
    def __init__(self, status, body):
        self.status, self._body = status, body

    def read(self, n=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_urllib_transport_posts_and_returns_status_and_body(monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen.update(url=req.full_url, method=req.get_method(), data=req.data, headers=dict(req.header_items()), timeout=timeout)
        return _Resp(200, b'{"code":0}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    out = lark.urllib_transport(URL, {"Content-Type": "application/json; charset=utf-8"}, b"{}", 3.0)
    assert out == (200, b'{"code":0}')
    assert seen["url"] == URL and seen["method"] == "POST" and seen["data"] == b"{}" and seen["timeout"] == 3.0
    assert seen["headers"]["Content-type"] == "application/json; charset=utf-8"


def test_urllib_transport_reads_status_and_body_out_of_an_http_error(monkeypatch):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(b'{"code":230013,"msg":"x"}'))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert lark.urllib_transport(URL, {}, b"{}", 3.0) == (400, b'{"code":230013,"msg":"x"}')


def test_urllib_transport_lets_network_errors_through_and_refuses_other_schemes(monkeypatch):
    def refused(req, timeout=None):
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(urllib.request, "urlopen", refused)
    with pytest.raises(urllib.error.URLError):
        lark.urllib_transport(URL, {}, b"{}", 3.0)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: pytest.fail("不该发出去"))
    with pytest.raises(ValueError):
        lark.urllib_transport("file:///etc/passwd", {}, b"{}", 3.0)


def test_the_default_transport_is_looked_up_at_call_time(monkeypatch):
    fake = Fake()
    monkeypatch.setattr(lark, "urllib_transport", fake)
    send_webhook(URL, card("t", []))
    assert len(fake.calls) == 1


# ── 应用机器人 ───────────────────────────────────────────────────


def _client(transport, clock=None, **kw):
    return AppClient(BASE, "cli_x", "app-secret-1", transport=transport, clock=clock or Clock(), **kw)


def test_app_token_cached_and_refreshed_near_expiry():
    fake, clock = AppFake(expire=7200), Clock()
    client = _client(fake, clock)
    client.send_card("a@example.com", card("t", []))
    clock.t += 3600
    client.send_card("b@example.com", card("t", []))
    assert len(fake.token_calls()) == 1, "两次发送只取一次 token"
    assert [c.headers["Authorization"] for c in fake.messages()] == ["Bearer t-1", "Bearer t-1"]

    clock.t = 1_000_000.0 + 7200 - 301  # 离过期还有 301 秒：照用旧的
    client.send_card("c@example.com", card("t", []))
    assert len(fake.token_calls()) == 1
    clock.t = 1_000_000.0 + 7200 - 299  # 不足 300 秒：换新的
    client.send_card("d@example.com", card("t", []))
    assert len(fake.token_calls()) == 2
    assert fake.messages()[-1].headers["Authorization"] == "Bearer t-2"


def test_app_token_request_shape():
    fake = AppFake()
    _client(fake).token()
    [call] = fake.token_calls()
    assert call.url == f"{BASE}/open-apis/auth/v3/tenant_access_token/internal"
    assert call.json() == {"app_id": "cli_x", "app_secret": "app-secret-1"}
    assert call.headers["Content-Type"] == "application/json; charset=utf-8"


def test_app_token_failure_is_a_lark_error_without_the_secret():
    fake = Fake((200, b'{"code":10003,"msg":"invalid param"}'))
    with pytest.raises(LarkError) as e:
        _client(fake).token()
    assert e.value.code == 10003
    assert "app-secret-1" not in str(e.value)

    def boom(url, headers, body, timeout):
        raise OSError(f"{url} {body!r}")

    with pytest.raises(LarkError) as e2:
        _client(boom).token()
    assert "app-secret-1" not in str(e2.value) and "cli_x" not in str(e2.value)


def test_a_token_reply_without_a_token_is_an_error():
    with pytest.raises(LarkError):
        _client(Fake((200, b'{"code":0,"expire":7200}'))).token()


def test_app_token_expired_code_refetches_once():
    expired = (400, b'{"code":99991663,"msg":"token invalid"}')
    fake = AppFake(message_replies=(expired, OK))
    client = _client(fake)
    client.send_card("a@example.com", card("t", []))
    assert len(fake.token_calls()) == 2, "码属于 TOKEN_EXPIRED_CODES：丢掉缓存的 token 重取"
    assert [c.headers["Authorization"] for c in fake.messages()] == ["Bearer t-1", "Bearer t-2"]

    # 重试只有一次：第二次还是过期码就直接抛出去
    always = AppFake(message_replies=(expired,))
    with pytest.raises(LarkError) as e:
        _client(always).send_card("a@example.com", card("t", []))
    assert e.value.code == 99991663
    assert len(always.messages()) == 2 and len(always.token_calls()) == 2


@pytest.mark.parametrize("code", lark.TOKEN_EXPIRED_CODES)
def test_every_expired_code_triggers_the_refetch(code):
    fake = AppFake(message_replies=((400, json.dumps({"code": code, "msg": "x"}).encode()), OK))
    _client(fake).send_card("a@example.com", card("t", []))
    assert len(fake.token_calls()) == 2


def test_other_codes_do_not_refetch_the_token():
    fake = AppFake(message_replies=((400, b'{"code":230013,"msg":"Bot has NO availability to this user."}'),))
    with pytest.raises(LarkError) as e:
        _client(fake).send_card("a@example.com", card("t", []))
    assert e.value.code == 230013
    assert len(fake.token_calls()) == 1 and len(fake.messages()) == 1


def test_app_message_content_is_json_string_and_uuid_passed():
    fake = AppFake()
    c = card("你的贡献 #7 已被采纳", ["处理人：lisi"], url="https://canon.example/contributions/7")
    _client(fake).send_card("zhangsan@example.com", c, uuid="u" * 40)
    [msg] = fake.messages()
    assert msg.url == f"{BASE}/open-apis/im/v1/messages?receive_id_type=email"
    body = msg.json()
    assert body["receive_id"] == "zhangsan@example.com"
    assert body["msg_type"] == "interactive"
    assert isinstance(body["content"], str), "content 是卡片 JSON 的**字符串**，不是对象"
    assert json.loads(body["content"]) == c
    assert body["uuid"] == "u" * 40
    assert "你的贡献".encode("utf-8") in msg.body, "整个请求体也是原样 UTF-8"
    assert msg.headers["Authorization"] == "Bearer t-1"
    assert msg.headers["Content-Type"] == "application/json; charset=utf-8"


def test_the_uuid_is_left_out_when_not_given():
    fake = AppFake()
    _client(fake).send_card("a@example.com", card("t", []))
    assert "uuid" not in fake.messages()[0].json()


def test_the_client_base_url_is_used_verbatim():
    fake = AppFake()
    AppClient("https://open.feishu.cn", "x", "y", transport=fake).send_card("a@b.c", card("t", []))
    assert all(c.url.startswith("https://open.feishu.cn/open-apis/") for c in fake.calls)


# ── 卡片 ─────────────────────────────────────────────────────────


def test_card_shape():
    c = card("新贡献待审 #7", ["类型：内容有误", "提交人：张三"], url="https://canon.example/review/c/7", button="去审核", color="orange")
    assert c["header"]["title"] == {"tag": "plain_text", "content": "新贡献待审 #7"}
    assert c["header"]["template"] == "orange"
    first, last = c["elements"][0], c["elements"][-1]
    assert first["tag"] == "div" and first["text"]["tag"] == "plain_text", "正文是纯文本：用户可控的值不能被当成 Lark 富文本"
    assert first["text"]["content"] == "类型：内容有误\n提交人：张三"
    assert last["tag"] == "action"
    [button] = last["actions"]
    assert button["tag"] == "button" and button["url"] == "https://canon.example/review/c/7"
    assert button["text"] == {"tag": "plain_text", "content": "去审核"}


def test_card_body_is_plain_text_so_markup_in_a_value_stays_literal():
    hostile = "目录：a/<at id=all></at>\n**加粗** [点这里](https://evil.example)"
    c = card("标题", [hostile, "第二行"], url="https://canon.example/x")
    assert "lark_md" not in json.dumps(c, ensure_ascii=False)
    assert c["elements"][0]["text"] == {"tag": "plain_text", "content": hostile + "\n第二行"}


def test_card_defaults_and_optional_parts():
    c = card("标题", ["一行"], url="https://canon.example/x")
    assert c["header"]["template"] == "blue"
    assert c["elements"][-1]["actions"][0]["text"]["content"] == "打开"
    no_button = card("标题", ["一行"])
    assert [e["tag"] for e in no_button["elements"]] == ["div"]
    assert card("标题", [])["elements"] == []


def test_encode_is_utf8_without_escapes():
    assert encode({"a": "中文"}) == '{"a": "中文"}'.encode("utf-8")


def _pending(i):
    return outbox.Notification(
        id=i, created_at="2026-11-12T09:00:00+08:00", channel="group", recipient="", kind="contribution_pending",
        subject_kind="contribution", subject_id=i,
        payload={"id": i, "type": "error", "author": "zhangsan", "dir": "program/apis/crm/" + "很长的目录" * 20},
        dedup_key=f"k{i}", status="pending", attempts=0, next_try_at=None, sent_at=None, error=None,
    )


def test_batch_card_under_20kb_with_50_rows():
    class S:
        public_url = "https://canon.example"

    c = render.render_batch(S(), [_pending(i) for i in range(1, 51)])
    assert len(encode({"msg_type": "interactive", "card": c})) < 20 * 1024
    text = json.dumps(c, ensure_ascii=False)
    assert "50 条新的待审" in c["header"]["title"]["content"]
    assert "#10" in text and "#11" not in text, "只列前 10 条"
    assert "另有 40 条" in text
    assert c["elements"][-1]["actions"][0]["url"] == "https://canon.example/review"
