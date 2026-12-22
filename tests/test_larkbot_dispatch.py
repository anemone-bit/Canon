import dataclasses
import json
import logging
import time
from pathlib import Path

import pytest
from larkbot_helpers import Q, FakeLarkHttp, base, card_event, ensure_role, make_bot, menu_event, message_event

from canon.larkbot import cards, dispatch, guards, report, store
from canon.larkbot.runtime import Runtime
from canon.larkbot.sessions import Memo, key

FIXTURES = Path(__file__).parent / "fixtures" / "larkbot"


@pytest.fixture
def rig(conn, tmp_path):
    b = base(tmp_path)                              # db_path 默认就是 conn 夹具的那个文件
    ensure_role(conn, "support", ["program"]); bot = make_bot(conn, b)
    rt = Runtime(b, request=FakeLarkHttp()); rt.load()
    return rt, bot


def drain(q):
    out = []
    while not q.empty(): out.append(q.get_nowait())
    return out


def test_a_private_text_becomes_one_ask(rig):
    rt, bot = rig
    assert rt.dispatcher.handle(bot.id, message_event()) is None
    (job,) = drain(rt.asks)
    assert (job.bot_id, job.open_id, job.union_id, job.chat_type, job.message_id, job.text) == (bot.id, "ou_alice", "on_alice", "p2p", "om_1", Q)
    assert drain(rt.says) == []


# 参数化的事件一律在用例体里才造（传 lambda）：事件里的 create_time 取的是「造它的那一刻」，收集时造好的话，
# 收集到开跑隔 10 分钟以上（全量要 10 多分钟）就全被当成过期丢掉
@pytest.mark.parametrize("make", [
    lambda: message_event(sender_type="app"), lambda: message_event(sender_tenant="t2"),
    lambda: message_event(create_ms=int((time.time() - 601) * 1000)), lambda: message_event(chat_type="group", chat_id="oc_g"),
    lambda: {"header": {"event_type": "im.message.message_read_v1"}, "event": {}}, lambda: {"header": {"event_type": "im.message.receive_v1"}},
    lambda: {"header": {}}, lambda: {}, lambda: {"header": {"event_type": "im.message.receive_v1"}, "event": {"message": "不是对象"}},
])
def test_these_are_ignored_quietly(rig, make, caplog):
    rt, bot = rig
    assert rt.dispatcher.handle(bot.id, make()) is None and drain(rt.asks) == [] and drain(rt.says) == []
    assert "QSENTINEL" not in caplog.text


@pytest.mark.parametrize("bad,good", [
    ({"sender_type": "app"}, {"sender_type": "user"}), ({"sender_tenant": "t2"}, {"sender_tenant": "t1"}),
    ({"chat_type": "group", "chat_id": "oc_g"}, {"chat_type": "p2p", "chat_id": "oc_g"}),
])
def test_each_ignored_message_is_ignored_for_its_own_reason(rig, bad, good):
    """只改这一个字段，同样的消息就被答了：上面那几条不是因为别的（比如过期）才被丢的。"""
    rt, bot = rig
    rt.dispatcher.handle(bot.id, message_event(**bad))
    assert drain(rt.asks) == [] and drain(rt.says) == []
    rt.dispatcher.handle(bot.id, message_event(**good, message_id="om_2"))
    assert len(drain(rt.asks)) == 1


def test_a_repeated_message_id_is_handled_once(rig):
    rt, bot = rig
    rt.dispatcher.handle(bot.id, message_event()); rt.dispatcher.handle(bot.id, message_event())
    assert len(drain(rt.asks)) == 1


@pytest.mark.parametrize("make,hint", [
    (lambda: message_event(message_type="image", content={"image_key": "k"}), "text_only"),
    (lambda: message_event(message_type="post", content={"title": "", "content": [[{"tag": "img", "image_key": "k"}]]}), "text_only"),
    (lambda: message_event("   "), "usage"), (lambda: message_event("字" * 4001), "too_long"),
    (lambda: message_event("帮助"), "usage"), (lambda: message_event("/HELP"), "usage"), (lambda: message_event(" 新会话 "), "new_session"),
    (lambda: message_event("/Reset"), "new_session"),
])
def test_hints_and_commands(rig, make, hint):
    rt, bot = rig
    rt.dispatcher.handle(bot.id, make())
    (say,) = drain(rt.says)
    assert say.hint == hint and say.chat_id == "oc_p2p_alice" and drain(rt.asks) == []


@pytest.mark.parametrize("word", ["报告缺陷", "/Report", " /report "])
def test_the_report_command_opens_a_form_when_writeback_is_on_and_says_no_report_when_it_is_off(rig, word):
    rt, bot = rig
    rt.dispatcher.handle(bot.id, message_event(word))
    assert drain(rt.says) == [dispatch.OpenForm(bot.id, "ou_alice", "oc_p2p_alice", "p2p", "")] and drain(rt.asks) == []
    rt.base = dataclasses.replace(rt.base, writeback_enabled=False)
    rt.dispatcher.handle(bot.id, message_event(word, message_id="om_2"))
    (say,) = drain(rt.says)
    assert (say.hint, say.chat_id) == ("no_report", "oc_p2p_alice") and drain(rt.asks) == []


def test_a_post_yields_its_text_and_mentions_are_stripped(rig):
    rt, bot = rig
    post = {"title": "标题", "content": [[{"tag": "text", "text": "第一段"}, {"tag": "a", "text": "链接字", "href": "https://x"}], [{"tag": "text", "text": "第二段"}]]}
    rt.dispatcher.handle(bot.id, message_event(message_type="post", content=post, message_id="om_p"))
    rt.dispatcher.handle(bot.id, message_event("@_user_1 你好", mentions=[{"key": "@_user_1", "id": {"open_id": "ou_bot_self"}, "name": "客服助手"}], message_id="om_m", open_id="ou_bob"))
    a, b = drain(rt.asks)
    assert a.text == "标题\n第一段链接字\n第二段" and b.text == "你好"


def test_new_session_clears_only_the_callers_session(rig):
    rt, bot = rig
    for who in ("ou_alice", "ou_bob"):
        rt.sessions.commit(key(bot.id, who), question="q", answer="a", pointers=[], memo=Memo("q", (), (), "om_c"))
    rt.dispatcher.handle(bot.id, message_event("新会话"))
    assert not rt.sessions.has_history(key(bot.id, "ou_alice")) and rt.sessions.has_history(key(bot.id, "ou_bob"))


def test_one_in_flight_then_rate_then_queue(rig):
    rt, bot = rig
    send = lambda i, who="ou_alice": rt.dispatcher.handle(bot.id, message_event(message_id=f"om_{who}_{i}", open_id=who, chat_id=f"oc_{who}"))
    send(0); send(1)
    assert [s.hint for s in drain(rt.says)] == ["busy"] and len(drain(rt.asks)) == 1
    for i in range(2, 8):                                   # 每问答完归还在途；一分钟内第 7 问被拒
        rt.limiter.leave(bot.id, "ou_alice"); send(i)
    assert [s.hint for s in drain(rt.says)] == ["rate"] and len(drain(rt.asks)) == 5
    for n in range(45): send(0, f"ou_u{n}")                 # 45 个人各一问：队列只装 40
    assert rt.asks.qsize() == 40 and {s.hint for s in drain(rt.says)} == {"queue_full"}
    rt.hints = guards.HintThrottle()                        # 换一个新的节流：ou_u44 刚收过一次 queue_full，同一句 10 分钟内会被吞掉
    send(1, "ou_u44"); assert [s.hint for s in drain(rt.says)] == ["queue_full"], "没排上队的人，在途已经归还（不是 busy）；队列仍满"


def test_passive_hints_are_throttled_but_command_replies_are_not(rig):
    rt, bot = rig
    for i in range(3): rt.dispatcher.handle(bot.id, message_event(message_type="image", content={}, message_id=f"om_i{i}"))
    for i in range(3): rt.dispatcher.handle(bot.id, message_event("新会话", message_id=f"om_n{i}"))
    assert [s.hint for s in drain(rt.says)] == ["text_only", "new_session", "new_session", "new_session"]


def test_card_new_answers_with_a_toast_and_trusts_only_the_action_name(rig):
    rt, bot = rig
    rt.sessions.commit(key(bot.id, "ou_alice"), question="q", answer="a", pointers=[], memo=Memo("q", (), (), "om_c"))
    ev = card_event("new"); ev["event"]["action"]["value"].update({"bot_id": 999, "open_id": "ou_bob"})
    assert rt.dispatcher.handle(bot.id, ev) == {"toast": {"type": "info", "content": "已开始新会话"}}
    assert not rt.sessions.has_history(key(bot.id, "ou_alice"))
    assert rt.dispatcher.handle(bot.id, ev) is None, "同一个 event_id 只处理一次"
    assert rt.dispatcher.handle(bot.id, card_event("delete_everything", event_id="ev_2")) is None


def test_menu_new_session(rig):
    rt, bot = rig
    rt.dispatcher.handle(bot.id, menu_event("new_session"))
    (say,) = drain(rt.says)
    assert (say.hint, say.chat_id, say.open_id) == ("new_session", "", "ou_alice")
    assert rt.dispatcher.handle(bot.id, menu_event("whatever", event_id="ev_m2")) is None


def test_guards_in_isolation():
    d = guards.Dedupe(limit=2)
    assert [d.seen(1, x) for x in ("a", "a", "b", "c", "a")] == [False, True, False, False, False]
    now = [0.0]; r = guards.RateLimiter(clock=lambda: now[0])
    for _ in range(200):
        assert r.admit(1, "u") is None; r.leave(1, "u"); now[0] += 11
    assert r.admit(1, "u") == "rate", "一天 200 问"
    now[0] = 0.0; r = guards.RateLimiter(clock=lambda: now[0])
    for n in range(300):
        assert r.admit(1, f"u{n}") is None
    assert r.admit(1, "u999") == "rate", "一个机器人一小时 300 问"; assert r.admit(2, "u999") is None


# ── 以下是任务 11 额外补的：真实夹具、畸形输入、守卫的边角 ──


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def shape(value):
    """只看键与叶子的类型：钉住造事件的帮手与飞书上实测的夹具长得一样。"""
    return {k: shape(v) for k, v in value.items()} if isinstance(value, dict) else type(value).__name__


@pytest.fixture
def real(rig):
    """夹具是 2023 年的事件：分流器的钟拨到它们之后的 100 秒。"""
    rt, bot = rig
    return dispatch.Dispatcher(rt, clock=lambda: 1_700_000_100.0), rt, bot


def test_the_real_text_event_becomes_an_ask(real):
    d, rt, bot = real
    assert d.handle(bot.id, fixture("event_text.json")) is None
    (job,) = drain(rt.asks)
    assert (job.open_id, job.union_id, job.chat_id, job.chat_type, job.message_id, job.text) == (
        "ou_test_user_0001", "on_test_user_0001", "oc_test_chat_0001", "p2p", "om_test_message_0001", "知识库怎么搜接口？")
    assert drain(rt.says) == []


def test_the_real_post_event_yields_its_paragraphs_code_block_included(real):
    d, rt, bot = real
    d.handle(bot.id, fixture("event_post.json"))
    (job,) = drain(rt.asks)
    assert job.text == "怎么查\n\nSELECT 1;" and job.message_id == "om_test_message_0002"


def test_the_real_image_event_gets_the_text_only_hint(real):
    d, rt, bot = real
    d.handle(bot.id, fixture("event_image.json"))
    (say,) = drain(rt.says)
    assert (say.hint, say.chat_id, say.open_id) == ("text_only", "oc_test_chat_0001", "") and drain(rt.asks) == []


def test_the_real_card_events_get_their_toasts(real):
    d, rt, bot = real
    sk = key(bot.id, "ou_test_user_0001")
    rt.sessions.commit(sk, question="q", answer="a", pointers=[], memo=Memo("q", (), (), "om_c"))
    assert d.handle(bot.id, fixture("event_card_button.json")) == {"toast": {"type": "info", "content": "已开始新会话"}}
    assert not rt.sessions.has_history(sk)
    # 真实的表单提交事件：写回开着、但没有登记过这张表单 → 表单已过期；登记了（表单卡的 message_id 在 context.open_message_id）→ 进到提交里
    # （这个夹具库里没有索引，机器人没有看得见的目录：停在「没有可以挂缺陷的目录」，说明表单是按 context.open_message_id 认出来的）；
    # 写回关着 → 没有开通报告缺陷
    def again(event_id):
        ev = fixture("event_card_form.json"); ev["header"]["event_id"] = event_id
        return ev
    assert d.handle(bot.id, again("ev_f1")) == {"toast": {"type": "error", "content": "表单已过期，请重新点「报告缺陷」"}}
    rt.forms.put("om_test_card_0002", report.Form(bot.id, "ou_test_user_0001", (), ()))
    out = d.handle(bot.id, again("ev_f2"))
    assert out == {"toast": {"type": "error", "content": "这个机器人没有可以挂缺陷的目录"}}
    rt.base = dataclasses.replace(rt.base, writeback_enabled=False)
    assert d.handle(bot.id, again("ev_f3")) == {"toast": {"type": "info", "content": "这里没有开通报告缺陷"}}


def test_real_events_older_than_ten_minutes_are_dropped_by_the_wall_clock(rig):
    rt, bot = rig
    rt.dispatcher.handle(bot.id, fixture("event_text.json")); rt.dispatcher.handle(bot.id, fixture("event_image.json"))
    assert drain(rt.asks) == [] and drain(rt.says) == []


def test_the_event_helpers_have_the_measured_shape():
    assert shape(message_event()) == shape(fixture("event_text.json"))
    assert shape(message_event(message_type="image", content={"image_key": "k"})) == shape(fixture("event_image.json"))
    assert shape(message_event(message_type="post", content={"title": "", "content": []})) == shape(fixture("event_post.json"))
    assert shape(card_event("new")) == shape(fixture("event_card_button.json"))
    assert shape(card_event("report_submit", form={"detail": "x", "kind": "wrong"})) == shape(fixture("event_card_form.json"))
    for name in ("event_text.json", "event_post.json", "event_image.json"):    # content 是 JSON 字符串，不是对象
        assert isinstance(fixture(name)["event"]["message"]["content"], str)
    assert isinstance(message_event(message_type="post", content={"title": "", "content": []})["event"]["message"]["content"], str)


@pytest.mark.parametrize("content", [
    "不是 JSON QSENTINEL", "[1, 2]", '"字符串"', "null", '{"text": 5}', '{"text": null}', "", 12345, None, {"text": 5},
    pytest.param("[" * 100_000, id="deeply-nested"),
])
def test_a_text_message_whose_content_is_not_readable_is_not_text(rig, content, caplog):
    rt, bot = rig
    ev = message_event(); ev["event"]["message"]["content"] = content
    assert rt.dispatcher.handle(bot.id, ev) is None
    (say,) = drain(rt.says)
    assert say.hint == "text_only" and drain(rt.asks) == [] and "QSENTINEL" not in caplog.text


@pytest.mark.parametrize("edit", [
    lambda ev: ev["event"].update(sender="不是对象"),
    lambda ev: ev["event"]["sender"].update(sender_id=None),
    lambda ev: ev["event"]["sender"]["sender_id"].update(open_id=""),
    lambda ev: ev["event"]["message"].update(message_id=""),
    lambda ev: ev["event"]["message"].update(message_id=None),
    lambda ev: ev["event"]["message"].update(chat_id=""),
    lambda ev: ev["event"]["message"].update(chat_type="topic_group"),
    lambda ev: ev["event"]["message"].pop("message_type"),
    lambda ev: ev["header"].update(event_type=["im.message.receive_v1"]),
    lambda ev: ev.update(event=[]),
])
def test_unusable_message_events_are_ignored_without_a_word(rig, edit):
    rt, bot = rig
    ev = message_event(); edit(ev)
    assert rt.dispatcher.handle(bot.id, ev) is None
    assert drain(rt.asks) == [] and drain(rt.says) == []


def test_a_message_just_inside_the_stale_window_is_still_answered_and_one_without_a_time_is_not_dropped(rig):
    rt, bot = rig
    rt.dispatcher.handle(bot.id, message_event(create_ms=int((time.time() - 590) * 1000)))
    bad = message_event(message_id="om_2", open_id="ou_bob"); bad["event"]["message"]["create_time"] = "不是数字"
    rt.dispatcher.handle(bot.id, bad)
    assert len(drain(rt.asks)) == 2


def test_overlapping_mention_keys_are_removed_longest_first(rig):
    rt, bot = rig
    mentions = [{"key": "@_user_1", "name": "甲"}, {"key": "@_user_10", "name": "乙"}, {"key": 5}, "x"]
    rt.dispatcher.handle(bot.id, message_event("@_user_10 @_user_1 你好", mentions=mentions))
    (job,) = drain(rt.asks)
    assert job.text == "你好"


def test_a_message_that_is_only_a_mention_is_the_usage_hint(rig):
    rt, bot = rig
    rt.dispatcher.handle(bot.id, message_event("@_user_1", mentions=[{"key": "@_user_1", "name": "客服助手"}]))
    (say,) = drain(rt.says)
    assert say.hint == "usage"


def test_post_text_collects_titles_paragraphs_and_only_nodes_that_carry_text():
    assert dispatch.post_text({"title": "", "content": [[{"tag": "img", "image_key": "k"}]]}).strip() == ""
    assert dispatch.post_text({"title": "标", "content": [[{"tag": "at", "user_id": "@_user_1"}, {"tag": "text", "text": "甲"}], [], "怪", [{"tag": "code_block", "text": "x\n"}, 5, {"tag": "text", "text": 7}]]}) == "标\n甲\n\nx\n"
    for bad in ({}, {"title": 5, "content": "不是列表"}, {"content": [None, [None]]}):
        assert dispatch.post_text(bad).strip() == ""


def _new_button(chat_id, **value):
    ev = card_event("new", chat_id=chat_id)
    ev["event"]["action"]["value"].update(value)
    return ev


@pytest.mark.parametrize("g", [1, True, "1", "true"])
def test_card_new_on_a_group_card_clears_only_that_group_session(rig, g):
    """终审 F3：群回答卡上的「新会话」与文字指令一致——只清（机器人, 群, 人）这一个键，提问人的私聊会话不动（互不串）。"""
    rt, bot = rig
    keys = [key(bot.id, "ou_alice"), key(bot.id, "ou_alice", "oc_g"), key(bot.id, "ou_bob", "oc_g"), key(bot.id, "ou_alice", "oc_other")]
    for k in keys:
        rt.sessions.commit(k, question="q", answer="a", pointers=[], memo=Memo("q", (), (), "om_c"))
    assert rt.dispatcher.handle(bot.id, _new_button("oc_g", g=g))["toast"]["content"] == "已开始新会话"
    assert [rt.sessions.has_history(k) for k in keys] == [True, False, True, True]


@pytest.mark.parametrize("value", [{}, {"g": 0}, {"g": "false"}, {"g": None}])
def test_card_new_on_a_private_card_clears_only_the_private_session(rig, value):
    rt, bot = rig
    keys = [key(bot.id, "ou_alice"), key(bot.id, "ou_alice", "oc_p2p_alice"), key(bot.id, "ou_alice", "oc_g"), key(bot.id, "ou_bob")]
    for k in keys:
        rt.sessions.commit(k, question="q", answer="a", pointers=[], memo=Memo("q", (), (), "om_c"))
    assert rt.dispatcher.handle(bot.id, _new_button("oc_p2p_alice", **value))["toast"]["content"] == "已开始新会话"
    assert [rt.sessions.has_history(k) for k in keys] == [False, True, True, True], "只清私聊键；群里的、别人的都留着"


def test_card_new_with_g_but_no_chat_in_the_context_touches_nothing_it_cannot_name(rig):
    rt, bot = rig
    keys = [key(bot.id, "ou_alice"), key(bot.id, "ou_alice", "oc_g")]
    for k in keys:
        rt.sessions.commit(k, question="q", answer="a", pointers=[], memo=Memo("q", (), (), "om_c"))
    ev = _new_button("", g=1)
    assert rt.dispatcher.handle(bot.id, ev)["toast"]["content"] == "已开始新会话"
    assert [rt.sessions.has_history(k) for k in keys] == [True, True], "认不出是哪个群：不去碰私聊那一个"


def test_card_report_actions_answer_with_the_no_report_toast_and_unusable_cards_are_ignored(rig):
    rt, bot = rig
    rt.base = dataclasses.replace(rt.base, writeback_enabled=False)         # 写回开着时的行为在 test_larkbot_report.py
    toast = {"toast": {"type": "info", "content": "这里没有开通报告缺陷"}}
    assert rt.dispatcher.handle(bot.id, card_event("report", event_id="ev_a")) == toast
    assert rt.dispatcher.handle(bot.id, card_event("report_submit", event_id="ev_b", form={"detail": "x"})) == toast
    for n, edit in enumerate([
        lambda ev: ev["header"].update(event_id=""), lambda ev: ev["event"].update(operator=None),
        lambda ev: ev["event"]["operator"].update(open_id=""), lambda ev: ev["event"].update(action="x"),
        lambda ev: ev["event"]["action"].update(value="new"), lambda ev: ev["event"]["action"].update(value={"A": "new"}),
        lambda ev: ev["event"]["action"]["value"].update(a=["new"]),
    ]):
        ev = card_event("new", event_id=f"ev_bad{n}"); edit(ev)
        assert rt.dispatcher.handle(bot.id, ev) is None, n
    assert drain(rt.says) == []


def test_menu_report_and_unusable_menu_events(rig):
    rt, bot = rig
    rt.base = dataclasses.replace(rt.base, writeback_enabled=False)
    rt.dispatcher.handle(bot.id, menu_event("report"))
    (say,) = drain(rt.says)
    assert (say.hint, say.chat_id, say.open_id) == ("no_report", "", "ou_alice")
    for n, edit in enumerate([
        lambda ev: ev["header"].update(event_id=None), lambda ev: ev["event"].update(operator="x"),
        lambda ev: ev["event"]["operator"].update(operator_id=None), lambda ev: ev["event"]["operator"]["operator_id"].update(open_id=""),
        lambda ev: ev["event"].update(event_key=None),
    ]):
        ev = menu_event("new_session", event_id=f"ev_bad{n}"); edit(ev)
        assert rt.dispatcher.handle(bot.id, ev) is None, n
    assert drain(rt.says) == []


def test_a_passive_hint_comes_back_when_the_ten_minute_window_is_over(rig):
    """被动提示 10 分钟一次，用的是节流自己的钟。"""
    rt, bot = rig
    now = [0.0]; rt.hints = guards.HintThrottle(clock=lambda: now[0])
    ev = lambda i: message_event(message_type="image", content={}, message_id=f"om_t{i}")
    for i, t in enumerate((0.0, 599.0, 600.0)):
        now[0] = t; rt.dispatcher.handle(bot.id, ev(i))
    assert [s.hint for s in drain(rt.says)] == ["text_only", "text_only"]


def test_say_is_throttled_per_place_and_per_hint_and_a_full_queue_drops_quietly(rig):
    rt, bot = rig
    for _ in range(2): rt.say(bot.id, "busy", chat_id="oc_a")
    rt.say(bot.id, "busy", chat_id="oc_b"); rt.say(bot.id, "rate", chat_id="oc_a")
    for _ in range(2): rt.say(bot.id, "busy", open_id="ou_x")
    for _ in range(2): rt.say(bot.id, "new_session", chat_id="oc_a", reply_to="om_1")
    assert [(s.hint, s.chat_id, s.open_id, s.reply_to) for s in drain(rt.says)] == [
        ("busy", "oc_a", "", ""), ("busy", "oc_b", "", ""), ("rate", "oc_a", "", ""), ("busy", "", "ou_x", ""),
        ("new_session", "oc_a", "", "om_1"), ("new_session", "oc_a", "", "om_1")]
    for n in range(dispatch.SAY_QUEUE + 20):
        rt.say(bot.id, "new_session", chat_id=f"oc_{n}")
    assert rt.says.qsize() == dispatch.SAY_QUEUE


def test_every_hint_the_dispatcher_can_say_exists_and_only_the_passive_ones_are_throttled():
    assert dispatch.THROTTLED == {"p2p_only", "chat_pending", "text_only", "too_long", "busy", "rate", "queue_full", "form_failed"}
    assert dispatch.THROTTLED <= set(cards.HINTS) and {"new_session", "no_report"} <= set(cards.HINTS)
    assert "usage" not in cards.HINTS, "帮助是按机器人现拼的（cards.usage_text），不在固定文案里"
    assert not dispatch.THROTTLED & {"usage", "new_session", "no_report"}
    assert (dispatch.ASK_QUEUE, dispatch.SAY_QUEUE, dispatch.QUESTION_MAX, dispatch.STALE_SECONDS) == (40, 200, 4000, 600)


def test_a_job_that_cannot_be_queued_never_keeps_the_in_flight_slot_and_nothing_escapes(rig, caplog):
    rt, bot = rig

    class Broken:
        def put_nowait(self, job):
            raise RuntimeError("QSENTINEL 队列坏了")

    rt.asks = Broken()
    assert rt.dispatcher.handle(bot.id, message_event()) is None
    assert rt.limiter.admit(bot.id, "ou_alice") is None, "出了意外也把在途还回去（不是 busy）"
    assert "QSENTINEL" not in caplog.text and "RuntimeError" in caplog.text


def test_a_failure_while_sending_a_hint_is_contained_and_never_logs_the_question(rig, monkeypatch, caplog):
    rt, bot = rig

    def broken(*a, **k):
        raise ValueError("QSENTINEL 提示发不了")

    monkeypatch.setattr(rt, "say", broken)
    rt.base = dataclasses.replace(rt.base, writeback_enabled=False)
    for ev in (message_event("新会话"), message_event(message_type="image", content={}, message_id="om_2"), menu_event("new_session")):
        assert rt.dispatcher.handle(bot.id, ev) is None
    assert rt.dispatcher.handle(bot.id, card_event("report")) == {"toast": {"type": "info", "content": "这里没有开通报告缺陷"}}, "卡片的应答不靠 say"
    assert caplog.text.count("ValueError") == 3 and "QSENTINEL" not in caplog.text


def test_an_event_type_made_up_by_the_other_side_is_not_logged_verbatim(rig, caplog):
    caplog.set_level(logging.DEBUG, logger="canon")
    rt, bot = rig
    rt.dispatcher.handle(bot.id, {"header": {"event_type": "QSENTINEL7781 乱写的类型"}, "event": {}})
    rt.dispatcher.handle(bot.id, {"header": {"event_type": "im.message.message_read_v1"}, "event": {}})
    assert "QSENTINEL" not in caplog.text and "im.message.message_read_v1" in caplog.text


def test_jobs_do_not_show_the_question_in_their_repr(rig):
    rt, bot = rig
    rt.dispatcher.handle(bot.id, message_event())
    (job,) = drain(rt.asks)
    assert job.text == Q and "QSENTINEL" not in repr(job)


def test_guards_edges():
    d = guards.Dedupe()
    assert d.seen(1, "x") is False and d.seen(2, "x") is False and d.seen(1, "x") is True, "各机器人各记各的"
    now = [0.0]; r = guards.RateLimiter(clock=lambda: now[0])
    assert r.admit(1, "u") is None and r.admit(1, "u") == "busy" and r.admit(1, "v") is None and r.admit(2, "u") is None
    r.leave(1, "u"); r.leave(1, "u"); r.leave(1, "nobody")                 # 多还、还没借过的也不出错
    for i in range(1, 6):                                                    # 每分钟 6 问：第 7 问（含上面那一问）被拒
        now[0] += 1.0; assert r.admit(1, "u") is None, i; r.leave(1, "u")
    assert r.admit(1, "u") == "rate"
    now[0] += 60.0; assert r.admit(1, "u") is None, "一分钟过去又可以问了"
    now[0] = 90_000.0; r.leave(1, "u"); assert r.admit(1, "u") is None, "一天过去，计数清零"
    t = [0.0]; h = guards.HintThrottle(clock=lambda: t[0], window=10.0)
    assert [h.allow(1, "oc_a", "busy"), h.allow(1, "oc_a", "busy"), h.allow(2, "oc_a", "busy"), h.allow(1, "oc_a", "rate")] == [True, False, True, True]
    t[0] = 9.9; assert h.allow(1, "oc_a", "busy") is False
    t[0] = 10.0; assert h.allow(1, "oc_a", "busy") is True


def test_the_limiter_forgets_people_who_stopped_asking():
    now = [0.0]; r = guards.RateLimiter(clock=lambda: now[0])
    for n in range(50):
        assert r.admit(1, f"u{n}") is None; r.leave(1, f"u{n}")
    now[0] += 2 * 86_400.0
    assert r.admit(1, "late") is None
    assert len(r._asked) == 1 and len(r._bots) == 1


def test_dispatch_never_waits(rig, monkeypatch):
    """分流这条路上没有网络、没有库：把它们都换成一碰就炸，2000 条消息照样不抛、总共不到 2 秒。"""
    rt, bot = rig

    touched = []                                    # 分流里有 except 兜着：光让它们抛看不出来，得记下谁被碰了

    def forbidden(*a, **k):
        touched.append(a)
        raise AssertionError("分流不许碰库与网络")

    monkeypatch.setattr(rt, "open", forbidden)
    monkeypatch.setattr(rt, "live", forbidden)
    monkeypatch.setattr("canon.core.db.connect", forbidden)
    monkeypatch.setattr(FakeLarkHttp, "__call__", forbidden)
    rt._request.explode = RuntimeError("分流不许碰网络")
    started = time.perf_counter()
    for n in range(2000):
        who = f"ou_w{n}"
        assert rt.dispatcher.handle(bot.id, message_event(message_id=f"om_w{n}", open_id=who, chat_id=f"oc_{who}")) is None
    assert rt.dispatcher.handle(bot.id, card_event("new", event_id="ev_w")) is not None
    assert rt.dispatcher.handle(bot.id, menu_event("new_session", event_id="ev_wm")) is None
    assert time.perf_counter() - started < 2.0
    assert touched == [] and rt.asks.qsize() == dispatch.ASK_QUEUE


# ── 修复轮 1：队列满被拒的不占额度；外部租户那道闸两边都得有 ──


def test_rejections_from_a_full_queue_do_not_use_up_anyones_budget(rig):
    """队列满时大家反复重试：每次被拒的那一问都把记下的次数退回去，不然几分钟就烧光机器人一小时的 300 问。"""
    rt, bot = rig
    send = lambda mid, who: rt.dispatcher.handle(bot.id, message_event(message_id=mid, open_id=who, chat_id=f"oc_{who}"))
    for n in range(40): send(f"om_f{n}", f"ou_f{n}")                     # 填满队列
    assert rt.asks.qsize() == 40
    for n in range(10): send(f"om_rep{n}", "ou_rep")                     # 同一个人反复撞满的队列：不是 busy、也不会被算成问太快
    for n in range(400): send(f"om_r{n}", f"ou_r{n}")                    # 再来 400 个人，远超每小时 300
    assert {s.hint for s in drain(rt.says)} == {"queue_full"}, "只有排队满，没有一句 rate"
    for job in drain(rt.asks): rt.limiter.leave(bot.id, job.open_id)    # worker 把那 40 问都答完了
    send("om_again", "ou_rep"); send("om_new", "ou_new")
    assert {job.open_id for job in drain(rt.asks)} == {"ou_rep", "ou_new"} and drain(rt.says) == [], "队列空了，同一个人与别人都能马上再问"


def test_refund_gives_back_exactly_what_that_admit_counted_and_only_for_a_slot_actually_held():
    now = [0.0]; r = guards.RateLimiter(clock=lambda: now[0])
    for _ in range(10):                                                  # 一问都没真排上队：每次都退
        assert r.admit(1, "u") is None; r.leave(1, "u", refund=True)
    for n in range(300): assert r.admit(1, f"v{n}") is None              # 机器人这一小时的 300 个名额一个没被占
    assert r.admit(1, "w") == "rate"
    r = guards.RateLimiter(clock=lambda: now[0])
    for _ in range(6): assert r.admit(1, "u") is None; r.leave(1, "u")  # 真问了 6 次、正常答完：不退
    r.leave(1, "u", refund=True)                                         # 没有在途的名额：什么都不退
    assert r.admit(1, "u") == "rate"
    r = guards.RateLimiter(clock=lambda: now[0])
    for _ in range(5): assert r.admit(1, "u") is None; r.leave(1, "u")
    assert r.admit(1, "u") is None; r.leave(1, "u", refund=True)         # 第 6 问没排上：只退它自己那一次
    assert r.admit(1, "u") is None; r.leave(1, "u")
    assert r.admit(1, "u") == "rate"
    for n in range(300): assert r.admit(2, f"v{n}") is None              # 退的也含机器人那一小时的账：每人各一问，满 300 才拒
    assert r.admit(2, "w") == "rate"


def test_the_tenant_gate_needs_both_sides_to_name_the_same_tenant(rig):
    rt, bot = rig
    both_missing = message_event(message_id="om_a")
    del both_missing["header"]["tenant_key"]; del both_missing["event"]["sender"]["tenant_key"]
    header_only = message_event(message_id="om_b"); del header_only["event"]["sender"]["tenant_key"]
    sender_only = message_event(message_id="om_c"); del sender_only["header"]["tenant_key"]
    both_empty = message_event(message_id="om_d", tenant="", sender_tenant="")
    both_null = message_event(message_id="om_e", tenant=None, sender_tenant=None)
    for ev in (both_missing, header_only, sender_only, both_empty, both_null):
        assert rt.dispatcher.handle(bot.id, ev) is None
    assert drain(rt.asks) == [] and drain(rt.says) == []
    rt.dispatcher.handle(bot.id, message_event(message_id="om_ok"))
    assert len(drain(rt.asks)) == 1


# ── 任务 7：停止、压缩、帮助写全、菜单 ──


def _commit(rt, k):
    rt.sessions.commit(k, question="q", answer="a", pointers=[], memo=Memo("q", (), (), "om_c"))


@pytest.mark.parametrize("word", ["停止", "/STOP", " /stop "])
def test_stop_marks_the_in_flight_ask_and_says_so(rig, word):
    rt, bot = rig
    assert rt.limiter.admit(bot.id, "ou_alice") is None                    # 她有一问在途
    rt.dispatcher.handle(bot.id, message_event(word))
    assert rt.limiter.stopped(bot.id, "ou_alice") is True
    assert drain(rt.says) == [dispatch.Say(bot.id, "stopped", chat_id="oc_p2p_alice")], "不过限流器（不是 busy）"
    assert drain(rt.asks) == [] and rt.limiter.stopped(bot.id, "ou_bob") is False, "只停她自己的"


def test_stop_with_nothing_in_flight_leaves_no_mark(rig):
    """Review Focus 5：没有在途时发「停止」，不留记号，下一问照常答。"""
    rt, bot = rig
    rt.dispatcher.handle(bot.id, message_event("停止"))
    assert [s.hint for s in drain(rt.says)] == ["nothing_to_stop"]
    assert rt.limiter.stopped(bot.id, "ou_alice") is False
    rt.dispatcher.handle(bot.id, message_event(message_id="om_2"))       # 下一问：放行、入队
    (job,) = drain(rt.asks)
    assert job.open_id == "ou_alice" and drain(rt.says) == []
    assert rt.limiter.stopped(bot.id, "ou_alice") is False, "放行之后也没有残留的「停」"


def test_leave_clears_the_stop_mark():
    r = guards.RateLimiter()
    assert r.admit(1, "u") is None and r.stop(1, "u") is True and r.stopped(1, "u") is True
    assert r.stopped(1, "v") is False and r.stopped(2, "u") is False
    r.leave(1, "u")
    assert r.stopped(1, "u") is False
    assert r.admit(1, "u") is None and r.stopped(1, "u") is False, "下一问不被上一次的「停」误伤"
    assert r.stop(1, "u") is True
    r.leave(1, "u", refund=True)
    assert r.stopped(1, "u") is False, "退次数的 leave 也清"
    assert r.stop(1, "u") is False and r.stopped(1, "u") is False, "没有在途：什么都不记"


def test_compact_command_queues_a_manual_job_or_says_too_short(rig):
    rt, bot = rig
    rt.dispatcher.handle(bot.id, message_event("压缩"))                     # 没上文
    assert drain(rt.says) == [dispatch.Say(bot.id, "compact_none", chat_id="oc_p2p_alice", open_id="ou_alice")]
    assert drain(rt.asks) == []
    _commit(rt, key(bot.id, "ou_alice"))
    rt.dispatcher.handle(bot.id, message_event("/Compact", message_id="om_2"))
    assert drain(rt.asks) == [dispatch.Compact(bot.id, "ou_alice", scope="", manual=True, chat_id="oc_p2p_alice")]
    assert drain(rt.says) == []
    assert rt.limiter.admit(bot.id, "ou_alice") is None, "不过限流器：在途没被占"
    rt.limiter.leave(bot.id, "ou_alice")
    for n in range(dispatch.ASK_QUEUE):
        rt.asks.put_nowait(dispatch.Compact(bot.id, f"ou_{n}"))
    rt.dispatcher.handle(bot.id, message_event("压缩", message_id="om_3"))  # 队列满
    assert [(s.hint, s.chat_id) for s in drain(rt.says)] == [("queue_full", "oc_p2p_alice")]
    assert rt.asks.qsize() == dispatch.ASK_QUEUE
    assert rt.limiter.admit(bot.id, "ou_alice") is None, "没排上的压缩也没占在途"


def test_group_commands_need_the_mention_and_use_the_group_session(rig, conn):
    rt, bot = rig
    store.update_bot(conn, rt.base, bot.id, group_enabled=True, actor="t"); store.set_open_id(conn, bot.id, "ou_bot_self")
    store.note_pending_chat(conn, bot.id, "oc_g", asked_by="ou_alice"); store.allow_chat(conn, bot.id, "oc_g", actor="t"); rt.load()
    at = [{"key": "@_user_1", "id": {"open_id": "ou_bot_self"}, "name": "客服助手"}]

    def group(text, mid, **kw):
        return message_event(text, chat_type="group", chat_id="oc_g", message_id=mid, **kw)

    _commit(rt, key(bot.id, "ou_alice", "oc_g"))
    assert rt.limiter.admit(bot.id, "ou_alice") is None
    rt.dispatcher.handle(bot.id, group("压缩", "om_g0"))                     # 没 @ 机器人：不理
    rt.dispatcher.handle(bot.id, group("停止", "om_g1"))
    assert drain(rt.asks) == [] and drain(rt.says) == [] and rt.limiter.stopped(bot.id, "ou_alice") is False
    rt.dispatcher.handle(bot.id, group("@_user_1 压缩", "om_g2", mentions=at))
    assert drain(rt.asks) == [dispatch.Compact(bot.id, "ou_alice", scope="oc_g", manual=True, chat_id="oc_g", reply_to="om_g2")]
    rt.dispatcher.handle(bot.id, group("@_user_1 /stop", "om_g3", mentions=at))
    assert drain(rt.says) == [dispatch.Say(bot.id, "stopped", chat_id="oc_g", reply_to="om_g3")]
    rt.dispatcher.handle(bot.id, message_event("压缩", message_id="om_p"))  # 私聊：群里的上文不算她私聊的
    assert [s.hint for s in drain(rt.says)] == ["compact_none"] and drain(rt.asks) == []


def test_menu_keys_stop_compact_help(rig):
    rt, bot = rig
    rt.dispatcher.handle(bot.id, menu_event("help", event_id="ev_h"))
    rt.dispatcher.handle(bot.id, menu_event("stop", event_id="ev_s1"))          # 没有在途
    assert rt.limiter.admit(bot.id, "ou_alice") is None
    rt.dispatcher.handle(bot.id, menu_event("stop", event_id="ev_s2"))
    rt.dispatcher.handle(bot.id, menu_event("compact", event_id="ev_c1"))       # 没上文
    assert [(s.hint, s.chat_id, s.open_id, s.reply_to) for s in drain(rt.says)] == [
        ("usage", "", "ou_alice", ""), ("nothing_to_stop", "", "ou_alice", ""),
        ("stopped", "", "ou_alice", ""), ("compact_none", "", "ou_alice", "")]
    assert rt.limiter.stopped(bot.id, "ou_alice") is True and drain(rt.asks) == []
    _commit(rt, key(bot.id, "ou_alice", "oc_g"))
    rt.dispatcher.handle(bot.id, menu_event("compact", event_id="ev_c2"))       # 菜单只认私聊的会话
    assert [s.hint for s in drain(rt.says)] == ["compact_none"] and drain(rt.asks) == []
    _commit(rt, key(bot.id, "ou_alice"))
    rt.dispatcher.handle(bot.id, menu_event("compact", event_id="ev_c3"))
    assert drain(rt.asks) == [dispatch.Compact(bot.id, "ou_alice", scope="", manual=True, chat_id="")] and drain(rt.says) == []


def test_help_lists_every_command():
    assert (dispatch.STOP, dispatch.COMPACT) == (("停止", "/stop"), ("压缩", "/compact"))
    for alias in ("/new", "/stop", "/compact", "/report", "/help"):
        assert alias in cards.USAGE_BODY, alias
    for words in (dispatch.NEW, dispatch.STOP, dispatch.COMPACT, dispatch.REPORT, dispatch.HELP):
        assert f"{words[0]}（{words[1]}）" in cards.USAGE_BODY, words
    assert cards.USAGE_BODY == (
        "直接发问题就行，我会边查边写。\n"
        "可以用的指令（群里要先 @ 我）：\n"
        "· 新会话（/new）：清掉上文，重新开始\n"
        "· 停止（/stop）：中止正在回答的这一问\n"
        "· 压缩（/compact）：把较早的对话压成摘要，腾出上文\n"
        "· 报告缺陷（/report）：对最近一次回答提意见\n"
        "· 帮助（/help）：看这份说明\n"
        "本机器人只回答它可见范围内的知识库内容。"
    )
    assert (cards.HINTS["stopped"], cards.HINTS["nothing_to_stop"]) == ("已停止", "现在没有正在回答的问题")
    assert cards.HINTS["busy"] == "上一个问题还在查，稍等（发「停止」可以中止）"
    assert cards.HINTS["compact_none"] == "现在不用压缩：对话还很短，或者刚压缩过"
    assert cards.NOTES["stopped"] == "已停止回答"
    assert not dispatch.THROTTLED & {"stopped", "nothing_to_stop", "compact_none"}, "指令的回复每次都回"
