"""Lark OAuth 客户端（用 Lark 登录 · 任务 3）：PKCE、授权地址、换 token、取用户信息。

请求函数一律是 ``larklogin_helpers.FakeLark``，**不发真请求**。
"""

from __future__ import annotations

import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from larklogin_helpers import APP_ID, SECRET, TOKEN, FakeLark, UnexpectedLarkCall

from canon.identity import lark_oauth
from canon.identity.lark_oauth import LarkUser, authorize_url, exchange_code, fetch_user, pkce_pair
from canon.notify import lark
from canon.notify.lark import LarkError

REDIRECT = "https://kb.example.com/api/auth/lark/callback"
CODE = "AUTHCODESENTINEL"
VERIFIER = "VERIFIERSENTINEL"


def test_constants():
    assert lark_oauth.EMAIL_SCOPE == "contact:user.email:readonly"
    assert lark_oauth.NO_ACCESS_CODES == frozenset({20009, 20010})
    assert lark_oauth.TIMEOUT == 5.0


def test_pkce_pair_is_s256():
    verifier, challenge = pkce_pair()
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    assert challenge == base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    assert "=" not in challenge
    assert len(verifier) >= 43  # token_urlsafe(48) 是 64 个字符，RFC 7636 要求 43–128
    assert pkce_pair() != (verifier, challenge)
    assert pkce_pair()[0] != verifier


@pytest.mark.parametrize(
    ("platform", "origin"),
    [("lark", "https://accounts.larksuite.com"), ("feishu", "https://accounts.feishu.cn")],
)
def test_authorize_url_per_platform_and_scope(platform, origin):
    plain = authorize_url(platform, APP_ID, REDIRECT, "st-1", "chal-1", read_email=False)
    assert plain.startswith(f"{origin}/open-apis/authen/v1/authorize?")
    qs = parse_qs(urlsplit(plain).query)
    assert qs["client_id"] == [APP_ID]
    assert qs["redirect_uri"] == [REDIRECT]
    assert qs["state"] == ["st-1"]
    assert qs["code_challenge"] == ["chal-1"]
    assert qs["code_challenge_method"] == ["S256"]
    assert "scope" not in qs

    with_email = authorize_url(platform, APP_ID, REDIRECT, "st-1", "chal-1", read_email=True)
    assert parse_qs(urlsplit(with_email).query)["scope"] == ["contact:user.email:readonly"]


def test_authorize_url_encodes_values():
    url = authorize_url("lark", APP_ID, REDIRECT, "a b&c", "x", read_email=False)
    assert "redirect_uri=https%3A%2F%2Fkb.example.com%2Fapi%2Fauth%2Flark%2Fcallback" in url
    assert parse_qs(urlsplit(url).query)["state"] == ["a b&c"]


def test_exchange_code_success_and_body():
    fake = FakeLark()
    token = exchange_code("lark", APP_ID, SECRET, CODE, VERIFIER, REDIRECT, request=fake)
    assert token == TOKEN == "UATSENTINEL"
    ((method, url, headers, body),) = fake.calls
    assert fake.timeouts == [lark_oauth.TIMEOUT] == [5.0]
    assert method == "POST"
    assert url == "https://open.larksuite.com/open-apis/authen/v2/oauth/token"
    assert headers["Content-Type"].startswith("application/json")
    assert json.loads(body.decode("utf-8")) == {
        "grant_type": "authorization_code",
        "client_id": APP_ID,
        "client_secret": SECRET,
        "code": CODE,
        "redirect_uri": REDIRECT,
        "code_verifier": VERIFIER,
    }


def test_exchange_code_feishu_host_and_timeout():
    fake = FakeLark()
    exchange_code("feishu", APP_ID, SECRET, CODE, VERIFIER, REDIRECT, request=fake, timeout=2.5)
    assert [c[1] for c in fake.calls] == ["https://open.feishu.cn/open-apis/authen/v2/oauth/token"]
    assert fake.timeouts == [2.5]

    fetch_user("feishu", TOKEN, request=fake, timeout=1.5)
    assert fake.timeouts == [2.5, 1.5]


_FAILURES = [
    pytest.param((200, {"code": 20010, "error": "no access"}), 20010, "Lark 返回 20010：", id="no-access-code"),
    pytest.param(
        (200, {"code": 20024, "error_description": "bad code", "error": "invalid_grant"}),
        20024,
        "Lark 返回 20024：bad code",
        id="description-wins",
    ),
    pytest.param((400, {"error": "invalid_grant"}), None, "HTTP 400", id="http-400-without-code"),
    pytest.param((200, {"code": 0}), None, "Lark 没有给出 token", id="no-token"),
    pytest.param((200, {"code": 0, "access_token": ""}), None, "Lark 没有给出 token", id="empty-token"),
    pytest.param((200, {"access_token": 12345}), None, "Lark 没有给出 token", id="token-not-a-string"),
    pytest.param((200, b"<html>"), None, "看不懂", id="html"),
    pytest.param((200, b"[1, 2]"), None, "看不懂", id="json-but-not-an-object"),
    pytest.param((500, b""), None, "看不懂", id="empty-500"),
]


@pytest.mark.parametrize(("reply", "code", "text"), _FAILURES)
def test_exchange_code_failures(reply, code, text):
    fake = FakeLark(token_reply=reply)
    with pytest.raises(LarkError) as info:
        exchange_code("lark", APP_ID, SECRET, CODE, VERIFIER, REDIRECT, request=fake)
    assert info.value.code == code
    assert text in str(info.value)
    for secret in (SECRET, CODE, VERIFIER):
        assert secret not in str(info.value)


def test_exchange_code_network_error():
    fake = FakeLark(raise_on={"/oauth/token"})
    with pytest.raises(LarkError) as info:
        exchange_code("lark", APP_ID, SECRET, CODE, VERIFIER, REDIRECT, request=fake)
    assert str(info.value) == "连不上 Lark：OSError"
    assert info.value.code is None
    assert info.value.__cause__ is None and info.value.__suppress_context__


def test_exchange_code_error_text_is_capped_and_has_no_secrets():
    fake = FakeLark(token_reply=(200, {"code": 20024, "error_description": "x" * 500}))
    with pytest.raises(LarkError) as info:
        exchange_code("lark", APP_ID, SECRET, CODE, VERIFIER, REDIRECT, request=fake)
    assert str(info.value) == "Lark 返回 20024：" + "x" * 200


@pytest.mark.parametrize(
    ("reply", "code", "prefix"),
    [
        pytest.param((200, {"code": 20024, "error_description": "{echo}"}), 20024, "Lark 返回 20024：", id="int-code"),
        pytest.param((400, {"error_description": "{echo}"}), None, "Lark 返回 HTTP 400：", id="http-non-2xx"),
        pytest.param((200, {"code": 20024, "msg": "{echo}"}), 20024, "Lark 返回 20024：", id="msg-key"),
        pytest.param((400, {"error": "{echo}"}), None, "Lark 返回 HTTP 400：", id="error-key"),
    ],
)
def test_exchange_code_scrubs_what_lark_echoes_back(reply, code, prefix):
    echo = f"bad code {CODE} / {SECRET} / {VERIFIER}"
    status, body = reply
    fake = FakeLark(token_reply=(status, {k: echo if v == "{echo}" else v for k, v in body.items()}))
    with pytest.raises(LarkError) as info:
        exchange_code("lark", APP_ID, SECRET, CODE, VERIFIER, REDIRECT, request=fake)
    assert info.value.code == code
    assert str(info.value) == f"{prefix}bad code *** / *** / ***"


def test_exchange_code_scrubs_before_it_truncates():
    # 密值正好跨在 200 字的截断处：先截再抹会留下它的前半截
    echo = "x" * 195 + SECRET + "y" * 300
    fake = FakeLark(token_reply=(200, {"code": 20024, "error_description": echo}))
    with pytest.raises(LarkError) as info:
        exchange_code("lark", APP_ID, SECRET, CODE, VERIFIER, REDIRECT, request=fake)
    text = str(info.value)
    assert text == "Lark 返回 20024：" + "x" * 195 + "***" + "yy"
    assert "APPSEC" not in text


def test_exchange_code_scrub_ignores_empty_values():
    # 空串的 replace 会在每个字符之间插 ***；空的 secret / verifier 不能触发这个
    fake = FakeLark(token_reply=(200, {"code": 20024, "error_description": "plain"}))
    with pytest.raises(LarkError) as info:
        exchange_code("lark", APP_ID, "", CODE, "", REDIRECT, request=fake)
    assert str(info.value) == "Lark 返回 20024：plain"


def test_exchange_code_scrubs_the_longer_value_first():
    # code 是 secret 的子串：先抹短的会把长的拆成残片
    echo = f"see {SECRET}"
    fake = FakeLark(token_reply=(200, {"code": 20024, "error_description": echo}))
    with pytest.raises(LarkError) as info:
        exchange_code("lark", APP_ID, SECRET, "SENTINEL", VERIFIER, REDIRECT, request=fake)
    assert str(info.value) == "Lark 返回 20024：see ***"


def test_fetch_user_fields_and_missing_union():
    fake = FakeLark(user={"en_name": "Zhang San", "email": "zs@example.com"})
    user = fetch_user("lark", TOKEN, request=fake)
    assert user == LarkUser(
        union_id="on_u1",
        open_id="ou_u1",
        tenant_key="t_main",
        name="张三",
        en_name="Zhang San",
        email="zs@example.com",
    )
    ((method, url, headers, body),) = fake.calls
    assert method == "GET"
    assert url == "https://open.larksuite.com/open-apis/authen/v1/user_info"
    assert headers["Authorization"] == "Bearer UATSENTINEL"
    assert body is None
    assert fake.timeouts == [lark_oauth.TIMEOUT] == [5.0]

    # email 缺：取不到的字符串字段是 ""
    no_email = FakeLark(user_reply=(200, {"code": 0, "data": {"union_id": "on_u2", "name": "李四"}}))
    got = fetch_user("feishu", TOKEN, request=no_email)
    assert got == LarkUser(union_id="on_u2", open_id="", tenant_key="", name="李四", en_name="", email="")
    assert no_email.calls[0][1] == "https://open.feishu.cn/open-apis/authen/v1/user_info"

    # 非字符串当成取不到
    odd = FakeLark(user={"name": 7, "email": None, "open_id": ["x"]})
    got = fetch_user("lark", TOKEN, request=odd)
    assert (got.name, got.email, got.open_id) == ("", "", "")

    for missing in ({"union_id": ""}, {"union_id": None}, {"union_id": 5}):
        with pytest.raises(LarkError, match="Lark 没有给出用户标识"):
            fetch_user("lark", TOKEN, request=FakeLark(user=missing))
    with pytest.raises(LarkError, match="Lark 没有给出用户标识"):
        fetch_user("lark", TOKEN, request=FakeLark(user_reply=(200, {"code": 0})))
    with pytest.raises(LarkError, match="Lark 没有给出用户标识"):
        fetch_user("lark", TOKEN, request=FakeLark(user_reply=(200, {"code": 0, "data": "oops"})))


def test_fetch_user_failures_carry_no_token():
    for fake, text in (
        (FakeLark(user_reply=(401, {"code": 99991668, "msg": "Invalid access token"})), "Lark 返回 99991668：Invalid"),
        (FakeLark(user_reply=(200, b"<html>")), "看不懂"),
        (FakeLark(raise_on={"/user_info"}), "连不上 Lark：OSError"),
    ):
        with pytest.raises(LarkError) as info:
            fetch_user("lark", TOKEN, request=fake)
        assert text in str(info.value)
        assert TOKEN not in str(info.value)


def test_fetch_user_scrubs_the_token_lark_echoes_back():
    fake = FakeLark(user_reply=(401, {"code": 99991668, "msg": f"Invalid access token: {TOKEN}"}))
    with pytest.raises(LarkError) as info:
        fetch_user("lark", TOKEN, request=fake)
    assert str(info.value) == "Lark 返回 99991668：Invalid access token: ***"
    assert info.value.code == 99991668
    assert TOKEN not in str(info.value)
    assert info.value.__context__ is None and info.value.__cause__ is None  # 带着原文的原异常没挂在后面

    # 文本里没有 token 的错误原样抛出，code 也不变
    plain = FakeLark(user_reply=(401, {"code": 99991668, "msg": "Invalid access token"}))
    with pytest.raises(LarkError) as info:
        fetch_user("lark", TOKEN, request=plain)
    assert (str(info.value), info.value.code) == ("Lark 返回 99991668：Invalid access token", 99991668)

    # 空 token 不触发（"".replace 会在每个字符之间插 ***）
    with pytest.raises(LarkError) as info:
        fetch_user("lark", "", request=plain)
    assert str(info.value) == "Lark 返回 99991668：Invalid access token"


def test_fake_lark_is_scriptable():
    fake = FakeLark(raise_on={"/user_info": TimeoutError("boom")})
    exchange_code("lark", APP_ID, SECRET, CODE, VERIFIER, REDIRECT, request=fake)
    with pytest.raises(LarkError, match="连不上 Lark：TimeoutError"):
        fetch_user("lark", TOKEN, request=fake)
    assert [c[1].rsplit("/", 1)[-1] for c in fake.calls] == ["token", "user_info"]
    assert len(fake.calls_to("/oauth/token")) == 1
    fake.raise_on = set()
    assert fetch_user("lark", TOKEN, request=fake).union_id == "on_u1"


def test_fake_lark_unknown_url_is_loud():
    fake = FakeLark()
    # 直接打：记进 calls 与 unexpected，抛 UnexpectedLarkCall
    with pytest.raises(UnexpectedLarkCall, match="不认识"):
        fake("GET", "https://open.larksuite.com/open-apis/other", {}, None, 5.0)
    assert [c[1] for c in fake.unexpected] == ["https://open.larksuite.com/open-apis/other"]
    assert fake.unexpected == fake.calls  # 四元组，和 calls 同形
    # 走生产代码（lark.call 里的 except Exception）：它也不会被收成 LarkError
    assert not issubclass(UnexpectedLarkCall, Exception)
    with pytest.raises(UnexpectedLarkCall):
        lark.call(fake, "GET", "https://open.larksuite.com/open-apis/elsewhere", {}, None, 5.0)
    assert len(fake.unexpected) == 2
    # 认识的地址不进 unexpected
    exchange_code("lark", APP_ID, SECRET, CODE, VERIFIER, REDIRECT, request=fake)
    assert len(fake.unexpected) == 2 and len(fake.calls) == 3


def test_fake_lark_footguns():
    # 单个字符串 = 一个后缀，不按字符拆开（拆开的话 "/" 之类的单字符后缀会让每个地址都抛）
    fake = FakeLark(raise_on="/user_info")
    exchange_code("lark", APP_ID, SECRET, CODE, VERIFIER, REDIRECT, request=fake)
    with pytest.raises(LarkError, match="连不上 Lark：OSError"):
        fetch_user("lark", TOKEN, request=fake)
    fake.raise_on = "/oauth/token"  # 事后改成字符串也一样
    with pytest.raises(LarkError, match="连不上 Lark：OSError"):
        exchange_code("lark", APP_ID, SECRET, CODE, VERIFIER, REDIRECT, request=fake)
    assert fetch_user("lark", TOKEN, request=fake).union_id == "on_u1"

    # user= 与 user_reply= 二选一
    with pytest.raises(ValueError, match="user_reply"):
        FakeLark(user={"name": "x"}, user_reply=(200, {"code": 0, "data": {}}))
    with pytest.raises(ValueError):
        FakeLark(user={}, user_reply=(200, {"code": 0, "data": {}}))
