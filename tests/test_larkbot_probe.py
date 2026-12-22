"""探针只测不连网的那一段：取地址、打印里不带 Secret 与查询串、--card 的几步。实连要带着测试应用手工做。"""

import asyncio
import json

from larkbot_helpers import SECRET, FakeLarkHttp

from canon.larkbot import probe
from canon.larkbot.api import BotClient

ENV = {"LARK_PROBE_PLATFORM": "feishu", "LARK_PROBE_APP_ID": "cli_test0001", "LARK_PROBE_APP_SECRET": SECRET}


def _transport(reply: dict, seen: list):
    def send(method, url, headers, body, timeout):
        seen.append((url, headers, json.loads(body)))
        return 200, json.dumps(reply).encode()

    return send


def test_endpoint_failure_prints_the_code_and_never_the_secret(capsys):
    seen: list = []
    rc = probe.main([], env=ENV, request=_transport({"code": 10003, "msg": "invalid param"}, seen))
    out = capsys.readouterr().out
    assert rc == 1 and "10003" in out and SECRET not in out
    url, headers, body = seen[0]
    assert url == "https://open.feishu.cn/callback/ws/endpoint"
    assert headers["locale"] == "zh" and body == {"AppID": "cli_test0001", "AppSecret": SECRET}


def test_endpoint_success_prints_only_the_host(monkeypatch, capsys):
    reply = {"code": 0, "data": {"URL": "wss://msg-frontier.feishu.cn/ws/v2?device_id=D1&service_id=33&access_key=AK&ticket=TK",
                                 "ClientConfig": {"PingInterval": 120}}}
    seen_listen = []

    async def fake_listen(url, config, **kw):
        seen_listen.append((url, config, kw))
        return 0

    monkeypatch.setattr(probe, "listen", fake_listen)
    rc = probe.main(["--seconds", "5", "--no-ack"], env=ENV, request=_transport(reply, []))
    out = capsys.readouterr().out
    assert rc == 0 and "msg-frontier.feishu.cn" in out
    assert "access_key" not in out and "TK" not in out and SECRET not in out
    assert seen_listen[0][2] == {"seconds": 5.0, "dump": None, "ack": False, "on_payload": None}


def test_missing_credentials_or_unknown_platform_stop_before_any_request(capsys):
    seen: list = []
    assert probe.main([], env={"LARK_PROBE_APP_ID": "cli_x"}, request=_transport({}, seen)) == 1
    assert probe.main([], env={**ENV, "LARK_PROBE_PLATFORM": "slack"}, request=_transport({}, seen)) == 1
    assert seen == []


def _message(chat_type="p2p"):
    return {"header": {"event_type": "im.message.receive_v1"},
            "event": {"message": {"chat_id": "oc_1", "chat_type": chat_type, "message_id": "om_q"}}}


def test_card_demo_sends_updates_and_replies_once_and_answers_callbacks_with_toast_and_card():
    http = FakeLarkHttp()
    demo = probe.CardDemo(BotClient("https://open.feishu.cn", "cli_test0001", SECRET, request=http), delay=0)

    async def go():
        assert demo.on_payload("im.message.receive_v1", _message("group")) is None      # 群消息不触发
        assert demo.on_payload("im.message.receive_v1", _message()) is None
        assert demo.on_payload("im.message.receive_v1", _message()) is None             # 只做第一条
        await asyncio.gather(*demo.tasks)

    asyncio.run(go())
    sent = http.sent()
    assert [(s["via"], s["to"]) for s in sent] == [("send", "oc_1"), ("patch", ""), ("reply", "om_q")]
    assert "config" not in sent[0]["content"]                     # 先试不带 update_multi 的
    assert sent[2]["content"]["body"]["elements"][0]["tag"] == "form"
    data = demo.on_payload("card.action.trigger", {})
    assert data["toast"] == {"type": "info", "content": "收到"} and data["card"]["type"] == "raw"


def test_card_demo_retries_with_update_multi_when_the_plain_card_cannot_be_updated():
    http = FakeLarkHttp(); http.fail("/im/v1/messages/om_r1", 230099, times=1)   # 改第一张失败
    demo = probe.CardDemo(BotClient("https://open.feishu.cn", "cli_test0001", SECRET, request=http), delay=0)

    async def go():
        demo.on_payload("im.message.receive_v1", _message())
        await asyncio.gather(*demo.tasks)

    asyncio.run(go())
    sent = http.sent()
    assert [s["via"] for s in sent] == ["send", "send", "patch", "reply"]
    assert sent[1]["content"]["config"] == {"update_multi": True} and sent[2]["id"] == sent[1]["id"]


def test_card_demo_reports_an_unexpected_error_by_type_name_only(capsys):
    client = BotClient("https://open.feishu.cn", "cli_test0001", SECRET, request=FakeLarkHttp())

    def boom():
        raise KeyError("https://open.feishu.cn/secret?ticket=abc")

    client.bot_info = boom
    demo = probe.CardDemo(client, delay=0)

    async def go():
        demo.on_payload("im.message.receive_v1", _message())
        await asyncio.gather(*demo.tasks)

    asyncio.run(go())
    out = capsys.readouterr().out
    assert "[卡片] bot_info 出错：KeyError" in out
    assert "ticket" not in out and "feishu.cn" not in out


def test_odd_event_types_make_safe_file_names():
    assert probe._parse(b"not json")[0].translate(probe._BAD_NAME_CHARS) == "(不是 JSON)"
    assert probe._parse(b'{"header": {"event_type": "a/b:c"}}')[0].translate(probe._BAD_NAME_CHARS) == "a_b_c"


# ── --stream：流式卡片 ──


def _kit():
    http = FakeLarkHttp(); http.cardkit = True
    return http


def _stream(http_or_request, **kw):
    return probe.StreamDemo(BotClient("https://open.feishu.cn", "cli_test0001", SECRET, request=http_or_request), delay=0, pause=0, **kw)


def _run(demo, *events):
    async def go():
        for event in events:
            assert demo.on_payload("im.message.receive_v1", event) is None
        while demo.tasks:
            await asyncio.gather(*demo.tasks)

    asyncio.run(go())


def _sequences(http, card_id):
    """这张卡收到的每个带 sequence 的请求，按先后。"""
    return [body["sequence"] for _, path, body in http.calls if f"/cards/{card_id}" in path and "sequence" in body]


def test_stream_demo_sends_four_cards_by_card_id_and_every_sequence_grows_by_one(capsys):
    http = _kit(); demo = _stream(http)
    _run(demo, _message(), _message())                                  # 第二条私聊不再触发
    sent = http.sent()
    assert [(s["via"], s["to"]) for s in sent] == [
        ("send", "oc_1"), ("send", "oc_1"), ("patch", ""), ("patch", ""), ("send", "oc_1"), ("send", "oc_1")]
    assert [s["content"] for s in sent if s["via"] == "send"] == [probe.by_card_id(f"card_{n}") for n in (1, 2, 3, 4)]
    for n in (1, 2, 3, 4):
        seqs = _sequences(http, f"card_{n}")
        assert seqs == list(range(1, len(seqs) + 1)), f"card_{n} 的 sequence 逐次加一"
    a = http.cards["card_1"]
    assert a["streaming"] is False and a["seq"] == 11 and a["card"]["config"]["streaming_mode"] is False, "A 一步收尾"
    assert all(http.cards[f"card_{n}"]["streaming"] is False for n in (2, 3, 4))
    d = [body for _, path, body in http.calls if "/cards/card_4" in path]
    assert json.loads(d[2]["card"]["data"])["config"]["streaming_mode"] is True, "D：流式开着时整卡替换"
    assert [(r["step"], r["code"]) for r in demo.results if not r["ok"]] == [
        ("C 关流式后再推正文", 300309), ("D 推空串清正文", 99992402)], "和飞书上实测的一样：只有这两步被拒"
    out = capsys.readouterr().out
    assert SECRET not in out and "oc_1" not in out and "[流式] 私聊这一轮跑完" in out


def test_stream_demo_pushes_only_sanitized_links():
    http = _kit(); demo = _stream(http)
    _run(demo, _message())
    pushed = [body["content"] for _, path, body in http.calls if path.endswith("/card_1/elements/body/content")]
    links = pushed[-1]
    assert "](https://evil.com" not in links and "https://evil.com" not in links
    assert "[本站文档](https://example.com/doc/x)" in links


def test_stream_demo_falls_back_to_two_steps_when_the_one_step_close_is_refused():
    http = _kit(); refused = []

    def request(method, url, headers, body, timeout):
        if method == "PUT" and url.endswith("/cardkit/v1/cards/card_1") and not refused:
            refused.append(1)
            return 400, json.dumps({"code": 300309, "msg": "streaming"}).encode()
        return http(method, url, headers, body, timeout)

    demo = _stream(request)
    _run(demo, _message())
    steps = [(r["step"], r["ok"], r["code"]) for r in demo.results if r["step"].startswith("A ") and "收尾" in r["step"]]
    assert steps == [
        ("A 一步收尾（整卡替换，streaming_mode 关）", False, 300309),
        ("A 两步收尾：关流式", True, 0),
        ("A 两步收尾：整卡替换", True, 0),
    ]
    assert http.cards["card_1"]["streaming"] is False


def test_stream_demo_retries_the_card_with_a_space_when_an_empty_body_is_refused():
    http = _kit(); http.fail("/cardkit/v1/cards", 300001, times=1)
    demo = _stream(http)
    _run(demo, _message())
    assert [(r["step"], r["ok"]) for r in demo.results[:2]] == [("A 建卡（正文区空串）", False), ("A 建卡（正文区一个空格）", True)]
    creates = [json.loads(body["data"]) for method, path, body in http.calls if (method, path) == ("POST", "/open-apis/cardkit/v1/cards")]
    assert [card["body"]["elements"][1]["content"] for card in creates[:2]] == ["", " "]


def test_stream_demo_replies_in_the_group_by_card_id_once():
    http = _kit(); demo = _stream(http)
    _run(demo, _message("group"), _message("group"))
    sent = http.sent()
    assert [(s["via"], s["to"], s["content"]) for s in sent] == [("reply", "om_q", probe.by_card_id("card_1"))]
    assert http.cards["card_1"]["streaming"] is False


def test_stream_demo_matches_a_callback_to_the_card_it_sent_and_answers_with_a_toast_only(capsys):
    http = _kit(); demo = _stream(http)
    _run(demo, _message())
    mid = next(m for m, name in demo.sent.items() if name == "A")
    event = {"event": {"action": {"value": {"a": "new"}}, "context": {"open_message_id": mid}}}
    assert demo.on_payload("card.action.trigger", event) == {"toast": {"type": "info", "content": "收到"}}
    assert demo.on_payload("card.action.trigger", {"event": {"context": {"open_message_id": "om_else"}}}) is not None
    assert [(r["step"], r["ok"]) for r in demo.results[-2:]] == [("回调（A）", True), ("回调（对不上）", False)]
    assert "是卡 A" in capsys.readouterr().out


def test_stream_flag_builds_the_stream_demo(monkeypatch, capsys):
    built = {}

    async def fake_listen(url, config, **kw):
        built["on_payload"] = kw["on_payload"]
        return 0

    monkeypatch.setattr(probe, "listen", fake_listen)
    assert probe.main(["--stream", "--pause", "7"], env=ENV, request=_kit()) == 0
    demo = built["on_payload"].__self__
    assert isinstance(demo, probe.StreamDemo) and demo.pause == 7.0
