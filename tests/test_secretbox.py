import base64

import pytest

from canon.core import secretbox

KEY = secretbox.parse_key(secretbox.generate_key())


def test_generate_key_is_32_bytes_urlsafe():
    raw = secretbox.generate_key()
    assert len(raw) == 44 and set(raw) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_=")
    assert len(secretbox.parse_key(raw)) == 32 and secretbox.generate_key() != raw


def test_roundtrip_and_the_token_hides_the_plaintext():
    token = secretbox.seal(KEY, "sk-SENTINEL-密钥", aad="app_setting:llm")
    assert token.startswith("v1:") and "SENTINEL" not in token
    assert secretbox.open_(KEY, token, aad="app_setting:llm") == "sk-SENTINEL-密钥"
    assert secretbox.seal(KEY, "sk-SENTINEL-密钥", aad="app_setting:llm") != token, "每次 nonce 不同"


@pytest.mark.parametrize("damage", ["other_key", "other_aad", "truncated", "flipped", "v2", "empty", "not_b64"])
def test_anything_wrong_raises_secretboxerror_without_the_plaintext(damage):
    token = secretbox.seal(KEY, "sk-SENTINEL", aad="app_setting:llm")
    key, aad = KEY, "app_setting:llm"
    if damage == "other_key":
        key = secretbox.parse_key(secretbox.generate_key())
    if damage == "other_aad":
        aad = "app_setting:lark_group"
    if damage == "truncated":
        token = token[:-6]
    if damage == "flipped":
        token = token[:-2] + ("A" if token[-2] != "A" else "B") + token[-1]
    if damage == "v2":
        token = "v2:" + token[3:]
    if damage == "empty":
        token = ""
    if damage == "not_b64":
        token = "v1:***"
    with pytest.raises(secretbox.SecretBoxError) as err:
        secretbox.open_(key, token, aad=aad)
    assert "SENTINEL" not in str(err.value)


# 参数值要是固定的：全量用 -n auto 跑，各个 worker 收集到的用例名必须一样（随机值会进用例名）
@pytest.mark.parametrize("raw", [None, "", "   ", "abc", "不是 base64!!",
                                 base64.urlsafe_b64encode(b"k" * 16).decode(),
                                 base64.urlsafe_b64encode(b"k" * 33).decode()])
def test_parse_key_rejects_anything_that_is_not_32_bytes(raw):
    assert secretbox.parse_key(raw) is None


def test_parse_key_takes_padding_or_not_and_surrounding_whitespace():
    raw = secretbox.generate_key()
    assert secretbox.parse_key(f"  {raw}\n") == secretbox.parse_key(raw.rstrip("=")) == secretbox.parse_key(raw)
