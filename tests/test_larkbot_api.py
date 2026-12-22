"""BotClient：机器人要用的几条 Lark 接口——取长连接地址、发 / 回 / 改消息、取名字。"""

import json
import sys
import threading

import pytest
from larkbot_helpers import SECRET, FakeLarkHttp

from canon.larkbot.api import BotClient
from canon.notify.lark import LarkError


def client(http):
    return BotClient("https://open.larksuite.com", "cli_test0001", SECRET, request=http)


def test_ws_endpoint_posts_the_credentials_without_a_token_and_returns_url_and_config():
    http = FakeLarkHttp()
    url, cfg = client(http).ws_endpoint()
    method, path, body = http.raw[0]                       # raw：连取 token 的也在里面
    assert (method, path, body) == ("POST", "/callback/ws/endpoint", {"AppID": "cli_test0001", "AppSecret": SECRET})
    assert url.startswith("ws") and cfg["PingInterval"] > 0


def test_send_reply_update_use_the_right_verbs_paths_and_string_content():
    http = FakeLarkHttp(); c = client(http)
    mid = c.send("oc_1", "chat_id", "interactive", {"schema": "2.0"}, uuid="u1")
    c.reply("om_q", "text", {"text": "好"}, uuid="u2")
    c.update_card(mid, {"schema": "2.0", "x": 1})
    assert [(m, p.split("?")[0]) for m, p, _ in http.calls] == [
        ("POST", "/open-apis/im/v1/messages"), ("POST", "/open-apis/im/v1/messages/om_q/reply"), ("PATCH", f"/open-apis/im/v1/messages/{mid}")]
    assert "receive_id_type=chat_id" in http.calls[0][1]
    first = http.calls[0][2]
    assert first["receive_id"] == "oc_1" and first["uuid"] == "u1" and json.loads(first["content"]) == {"schema": "2.0"}
    assert [s["via"] for s in http.sent()] == ["send", "reply", "patch"]


def test_an_expired_token_is_refreshed_once_and_only_once():
    http = FakeLarkHttp(); http.fail("/im/v1/messages", 99991663, times=1)
    client(http).send("oc_1", "chat_id", "text", {"text": "x"})
    assert http.token_requests == 2
    http.fail("/im/v1/messages", 99991663, times=2)
    with pytest.raises(LarkError):
        client(http).send("oc_1", "chat_id", "text", {"text": "x"})


def test_names_and_bot_info():
    http = FakeLarkHttp(); http.names["ou_alice"] = "张三"
    c = client(http)
    assert c.user_name("ou_alice") == "张三" and c.bot_info()["open_id"] == http.bot_open_id
    with pytest.raises(LarkError) as err:
        c.user_name("ou_nobody")
    assert err.value.code == 41050


def test_errors_never_carry_the_secret_or_the_url():
    http = FakeLarkHttp(); http.explode = RuntimeError(f"boom {SECRET} https://open.larksuite.com/x")
    with pytest.raises(LarkError) as err:
        client(http).ws_endpoint()
    assert SECRET not in str(err.value) and "larksuite" not in str(err.value)


def test_a_failure_injected_on_the_token_endpoint_refuses_the_call_before_any_message_goes_out():
    http = FakeLarkHttp(); http.fail("tenant_access_token", 10014, "app secret invalid")
    with pytest.raises(LarkError) as err:
        client(http).send("oc_1", "chat_id", "text", {"text": "x"})
    assert err.value.code == 10014
    assert http.token_requests == 1                       # 失败的取 token 也算一次
    assert http.calls == [] and http.sent() == []         # 消息接口一次都没碰到


def test_auth_lists_the_authorization_header_of_every_recorded_call_in_order():
    http = FakeLarkHttp(); c = client(http)
    c.ws_endpoint()
    c.send("oc_1", "chat_id", "text", {"text": "x"})
    assert http.auth == ["", "Bearer t-1"]
    assert len(http.auth) == len(http.calls)


def test_the_retry_after_an_expired_token_carries_the_freshly_fetched_token():
    http = FakeLarkHttp(); http.fail("/im/v1/messages", 99991663, times=1)
    client(http).send("oc_1", "chat_id", "text", {"text": "x"})
    assert http.auth == ["Bearer t-1", "Bearer t-2"]


def test_an_error_that_is_not_a_token_expiry_is_not_retried():
    http = FakeLarkHttp()
    with pytest.raises(LarkError) as err:
        client(http).user_name("ou_nobody")
    assert err.value.code == 41050
    assert len(http.calls) == 1 and http.token_requests == 1


def test_a_request_without_a_body_is_recorded_with_an_empty_dict():
    http = FakeLarkHttp()
    client(http).bot_info()
    assert http.calls == [("GET", "/open-apis/bot/v3/info", {})]
    assert http.raw[-1] == ("GET", "/open-apis/bot/v3/info", {})


def test_chat_name_reads_the_name_and_an_unknown_chat_raises():
    http = FakeLarkHttp(); http.chats["oc_g"] = "测试群"
    c = client(http)
    assert c.chat_name("oc_g") == "测试群"
    with pytest.raises(LarkError):
        c.chat_name("oc_nobody")


def test_ws_endpoint_without_a_url_in_the_reply_is_refused():
    http = FakeLarkHttp(); http.ws_url = ""
    with pytest.raises(LarkError) as err:
        client(http).ws_endpoint()
    assert str(err.value) == "Lark 没有给出连接地址"


def test_path_segments_are_escaped():
    http = FakeLarkHttp()
    with pytest.raises(LarkError):
        client(http).user_name("ou/../x")
    path = http.calls[0][1]
    assert "ou%2F..%2Fx" in path and "/../" not in path


def test_message_ids_never_collide_when_several_threads_send_at_once():
    http = FakeLarkHttp(); c = client(http)
    ids: list[str] = []
    ids_lock = threading.Lock()

    def worker() -> None:
        for _ in range(50):
            mid = c.send("oc_1", "chat_id", "text", {"text": "x"})
            with ids_lock:
                ids.append(mid)

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)                           # 让线程切换得勤一点，竞争才容易现形
    try:
        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        sys.setswitchinterval(interval)
    assert len(ids) == 400 and len(set(ids)) == 400
    assert len(http.sent()) == 400 and len(http.calls) == len(http.auth) == 400


# ── CardKit：卡片实体（流式卡片用） ──

STREAMING = {"schema": "2.0", "config": {"streaming_mode": True},
             "body": {"elements": [{"tag": "markdown", "content": "", "element_id": "body"}]}}


def _kit():
    http = FakeLarkHttp(); http.cardkit = True
    return http


def test_cardkit_calls_use_the_right_verbs_paths_and_string_payloads():
    http = _kit(); c = client(http)
    card = STREAMING
    cid = c.create_card(card)
    c.stream_text(cid, "body", "你好", 1); c.card_settings(cid, {"config": {"streaming_mode": False}}, 2)
    c.replace_card(cid, {"schema": "2.0"}, 3)
    assert [(m, p) for m, p, _ in http.calls] == [
        ("POST", "/open-apis/cardkit/v1/cards"),
        ("PUT", f"/open-apis/cardkit/v1/cards/{cid}/elements/body/content"),
        ("PATCH", f"/open-apis/cardkit/v1/cards/{cid}/settings"),
        ("PUT", f"/open-apis/cardkit/v1/cards/{cid}"),
    ]
    assert http.calls[0][2] == {"type": "card_json", "data": json.dumps(card, ensure_ascii=False)}
    assert http.calls[1][2] == {"content": "你好", "sequence": 1}
    assert http.calls[2][2] == {"settings": '{"config": {"streaming_mode": false}}', "sequence": 2}
    assert http.calls[3][2] == {"card": {"type": "card_json", "data": '{"schema": "2.0"}'}, "sequence": 3}


def test_the_fake_keeps_the_card_entity_as_the_calls_change_it():
    http = _kit(); c = client(http)
    card = STREAMING
    cid = c.create_card(card)
    assert http.cards[cid] == {"card": card, "elements": {"body": ""}, "seq": 0, "streaming": True}
    c.stream_text(cid, "body", "你好", 1)
    assert http.cards[cid]["elements"] == {"body": "你好"} and http.cards[cid]["seq"] == 1
    c.card_settings(cid, {"config": {"streaming_mode": False}}, 2)
    assert http.cards[cid]["streaming"] is False
    with pytest.raises(LarkError) as e:
        c.stream_text(cid, "body", "关了之后再推", 3)
    assert e.value.code == 300309 and http.cards[cid]["seq"] == 2, "流式关着不收；失败的请求不动 seq"
    c.replace_card(cid, {"schema": "2.0", "body": {"elements": []}}, 3)
    assert http.cards[cid] == {"card": {"schema": "2.0", "body": {"elements": []}}, "elements": {}, "seq": 3, "streaming": False}


def test_the_fake_refuses_a_sequence_that_does_not_grow_and_an_unknown_card_or_element():
    http = _kit(); c = client(http)
    cid = c.create_card(STREAMING)
    c.stream_text(cid, "body", "a", 2)
    for call in (lambda: c.stream_text(cid, "body", "ab", 2), lambda: c.card_settings(cid, {}, 1), lambda: c.replace_card(cid, {}, 2)):
        with pytest.raises(LarkError) as e:
            call()
        assert e.value.code == 300317
    with pytest.raises(LarkError):
        c.stream_text("nope", "body", "a", 9)
    with pytest.raises(LarkError):
        c.stream_text(cid, "nope", "a", 9)


def test_create_card_without_a_card_id_in_the_reply_is_refused():
    def send(method, url, headers, body, timeout):
        if url.endswith("/tenant_access_token/internal"):
            return 200, json.dumps({"code": 0, "tenant_access_token": "t", "expire": 7200}).encode()
        return 200, json.dumps({"code": 0, "data": {}}).encode()

    with pytest.raises(LarkError, match="card_id"):
        client(send).create_card({"schema": "2.0"})


def test_cardkit_calls_pass_their_own_timeout_down():
    seen = []
    http = _kit()

    def send(method, url, headers, body, timeout):
        seen.append((url.rsplit("/", 1)[-1], timeout))
        return http(method, url, headers, body, timeout)

    c = client(send); cid = c.create_card(STREAMING)
    c.stream_text(cid, "body", "a", 1, timeout=1.5); c.card_settings(cid, {}, 2, timeout=2.5); c.replace_card(cid, {"schema": "2.0"}, 3, timeout=3.5)
    assert [t for _, t in seen[-3:]] == [1.5, 2.5, 3.5]


def test_the_fake_refuses_an_empty_push_and_has_no_cardkit_unless_turned_on():
    http = _kit(); c = client(http); cid = c.create_card(STREAMING)
    with pytest.raises(LarkError) as e:
        c.stream_text(cid, "body", "", 1)
    assert e.value.code == 99992402
    with pytest.raises(LarkError) as e:
        client(FakeLarkHttp()).create_card(STREAMING)
    assert e.value.code == 99991672, "默认没开：现有用例走分段刷新那条路"


def test_a_whole_card_replacement_decides_whether_streaming_stays_on():
    http = _kit(); c = client(http); cid = c.create_card(STREAMING)
    c.stream_text(cid, "body", "第一遍", 1)
    c.replace_card(cid, STREAMING, 2)                                  # 流式开着时整卡替换：正文清空，还能接着推
    assert http.cards[cid]["elements"] == {"body": ""} and http.cards[cid]["streaming"] is True
    c.stream_text(cid, "body", "重答", 3)
    c.replace_card(cid, {"schema": "2.0", "config": {"streaming_mode": False}, "body": {"elements": []}}, 4)
    assert http.cards[cid]["streaming"] is False
