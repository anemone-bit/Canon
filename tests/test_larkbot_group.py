import pytest
from conftest import ScriptedProvider, text_turn
from larkbot_helpers import Q, card_event, message_event
import test_larkbot_answer
from test_larkbot_answer import ANSWER, DOC, GET
from test_larkbot_dispatch import drain
from canon.larkbot import answer, cards, dispatch, report, store
from canon.larkbot.dispatch import NotePending, OpenForm
from canon.larkbot.sessions import key

rig = test_larkbot_answer.rig                         # 夹具：同一个对象换个绑定，pytest 照样按名字找到；不用 import rig（用例的参数会被 F811 当成重定义）
AT = [{"key": "@_user_1", "id": {"open_id": "ou_bot_self"}, "name": "客服助手"}]
def at(text=Q, **kw): return message_event(f"@_user_1 {text}", chat_type="group", chat_id="oc_g", mentions=AT, **kw)

@pytest.fixture
def grig(rig):
    """开了群聊、知道自己 open_id 的机器人；allow() 把 oc_g 开通。"""
    rt, bot, http, go, conn = rig
    store.update_bot(conn, rt.base, bot.id, group_enabled=True, actor="t"); store.set_open_id(conn, bot.id, "ou_bot_self"); rt.load()
    def allow():
        store.note_pending_chat(conn, bot.id, "oc_g", asked_by="ou_alice"); store.allow_chat(conn, bot.id, "oc_g", actor="henry"); rt.load()
    return rt, bot, http, conn, allow

def test_group_messages_that_do_not_mention_this_bot_are_ignored(grig):
    rt, bot, http, conn, allow = grig; allow()
    other = [{"key": "@_user_1", "id": {"open_id": "ou_someone"}, "name": "张三"}]
    for ev in (message_event(chat_type="group", chat_id="oc_g"), message_event("@_user_1 hi", chat_type="group", chat_id="oc_g", mentions=other, message_id="om_2")):
        assert rt.dispatcher.handle(bot.id, ev) is None
    assert drain(rt.asks) == [] and drain(rt.says) == []

def test_a_bot_without_group_enabled_or_without_its_open_id(rig):
    rt, bot, http, go, conn = rig
    rt.dispatcher.handle(bot.id, at()); assert drain(rt.says) == [], "还不知道自己的 open_id：不理"
    store.set_open_id(conn, bot.id, "ou_bot_self"); rt.load()
    rt.dispatcher.handle(bot.id, at(message_id="om_2"))
    (say,) = drain(rt.says)
    assert (say.hint, say.chat_id, say.reply_to) == ("p2p_only", "oc_g", "om_2") and drain(rt.asks) == []

def test_an_unlisted_group_is_noted_pending_and_told_once(grig):
    rt, bot, http, conn, allow = grig
    http.chats["oc_g"] = "运营日常群"
    for i in range(3): rt.dispatcher.handle(bot.id, at(message_id=f"om_{i}"))
    (job,) = drain(rt.says)
    answer.note_pending(rt, job)
    assert tuple(conn.execute("SELECT name, status, asked_by FROM bot_chat").fetchone()) == ("运营日常群", "pending", "ou_alice")
    (said,) = http.sent()
    assert said["via"] == "reply" and said["content"] == {"text": cards.HINTS["chat_pending"]} and drain(rt.asks) == []

def test_an_allowed_group_gets_the_answer_under_the_question(grig):
    rt, bot, http, conn, allow = grig; allow()
    rt.dispatcher.handle(bot.id, at())
    (job,) = drain(rt.asks)
    assert (job.chat_type, job.chat_id, job.text) == ("group", "oc_g", Q)
    rt.provider = ScriptedProvider(GET, ANSWER); answer.run_ask(rt, job)
    first, last = http.sent()
    assert first["via"] == "reply" and "本群所有成员可见" in cards.texts(last["content"])
    assert cards.actions(last["content"]) == [{"a": "report", "g": 1}, {"a": "new", "g": 1}] and "所有群成员都看得到" in rt.provider.seen[0]["system"]

def test_people_in_one_group_do_not_share_and_private_chat_is_separate(grig):
    rt, bot, http, conn, allow = grig; allow()
    def ask_in_group(who, text, mid, *turns):
        rt.dispatcher.handle(bot.id, at(text, open_id=who, message_id=mid))
        (job,) = drain(rt.asks)
        rt.provider = ScriptedProvider(*turns); answer.run_ask(rt, job)
        return rt.provider
    ask_in_group("ou_alice", "A1 第一问", "om_a1", GET, ANSWER)
    ask_in_group("ou_bob", "B1 第一问", "om_b1", text_turn("好的"))
    rt.dispatcher.handle(bot.id, message_event("P1 私聊", open_id="ou_alice", chat_id="oc_p2p_ou_alice", message_id="om_p1"))
    (job,) = drain(rt.asks)
    rt.provider = ScriptedProvider(text_turn("好的")); answer.run_ask(rt, job)
    assert len(rt.sessions) == 3
    followup = ask_in_group("ou_alice", "A2 追问", "om_a2", text_turn("嗯"))
    users = [m.content for m in followup.seen[0]["messages"] if m.role == "user"]
    assert users == ["A1 第一问", "A2 追问"], "只带她在群里的两条：不带 bob 的，也不带她的私聊"
    mine, private, bobs = key(bot.id, "ou_alice", "oc_g"), key(bot.id, "ou_alice"), key(bot.id, "ou_bob", "oc_g")
    rt.dispatcher.handle(bot.id, at("新会话", open_id="ou_alice", message_id="om_new"))
    (say,) = drain(rt.says)
    assert (say.hint, say.chat_id, say.reply_to) == ("new_session", "oc_g", "om_new")
    assert [rt.sessions.has_history(k) for k in (mine, private, bobs)] == [False, True, True], "只清这个键"

@pytest.mark.parametrize("close", ["group_enabled", "chat_removed"])
def test_group_turned_off_mid_answer_sends_nothing_more(grig, close):
    rt, bot, http, conn, allow = grig; allow()
    rt.dispatcher.handle(bot.id, at()); (job,) = drain(rt.asks)
    class Closing(ScriptedProvider):
        def stream(self, *, system, messages, tools, timeout=None):
            if close == "group_enabled": store.update_bot(conn, rt.base, bot.id, group_enabled=False, actor="t")
            else: store.remove_chat(conn, bot.id, "oc_g")
            yield from super().stream(system=system, messages=messages, tools=tools, timeout=timeout)
    rt.provider = Closing(GET, ANSWER); answer.run_ask(rt, job)
    out = http.sent()
    assert [s["via"] for s in out] == ["reply", "patch"], "占位卡换成「已中止」：回答不发"
    assert "这次回答已中止" in cards.texts(out[-1]["content"]) and "客户表有三个字段" not in cards.texts(out[-1]["content"])
    assert not rt.sessions.has_history(key(bot.id, "ou_alice", "oc_g")) and rt.limiter.admit(bot.id, "ou_alice") is None
    assert [tuple(r) for r in conn.execute("SELECT what, status, n FROM bot_usage_daily")] == [("提问", "出错", 1)], "记一次，算出错"

@pytest.mark.parametrize("close", ["group_enabled", "chat_removed"])
def test_a_group_closed_before_the_model_is_called_costs_no_model_call(grig, monkeypatch, close):
    """第 4 步 begin 之后、调模型之前：群已经关了就不白花一次模型（同机器人被停用那条）。"""
    rt, bot, http, conn, allow = grig; allow()
    rt.dispatcher.handle(bot.id, at()); (job,) = drain(rt.asks)
    real = rt.sessions.begin
    def begin(k, *, budget):
        if close == "group_enabled": store.update_bot(conn, rt.base, bot.id, group_enabled=False, actor="t")
        else: store.remove_chat(conn, bot.id, "oc_g")
        return real(k, budget=budget)
    monkeypatch.setattr(rt.sessions, "begin", begin)
    rt.provider = ScriptedProvider(GET, ANSWER); answer.run_ask(rt, job)
    out = http.sent()
    assert rt.provider.calls == 0 and [s["via"] for s in out] == ["reply", "patch"]
    assert "这次回答已中止" in cards.texts(out[-1]["content"]) and "客户表有三个字段" not in cards.texts(out[-1]["content"])
    assert not rt.sessions.has_history(key(bot.id, "ou_alice", "oc_g")) and rt.limiter.admit(bot.id, "ou_alice") is None
    assert [tuple(r) for r in conn.execute("SELECT what, status, n FROM bot_usage_daily")] == [("提问", "出错", 1)]

def test_a_private_chat_ignores_the_group_gates(rig):
    """群的两道闸只管群：私聊里群聊没开、没有任何群开通，照样答。"""
    rt, bot, http, go, conn = rig
    assert store.chat_status(conn, bot.id, "oc_p2p_ou_alice") is None and rt.bot(bot.id).group_enabled is False
    out = go(GET, ANSWER)
    assert [s["via"] for s in out] == ["send", "patch"] and "客户表有三个字段" in cards.texts(out[-1]["content"])

def test_a_pending_group_is_queued_once_per_group_with_the_question_message_to_reply_under(grig):
    rt, bot, http, conn, allow = grig
    other = lambda mid: message_event("@_user_1 hi", chat_type="group", chat_id="oc_other", mentions=AT, message_id=mid, open_id="ou_bob")
    rt.dispatcher.handle(bot.id, at(message_id="om_1")); rt.dispatcher.handle(bot.id, at(message_id="om_2"))
    rt.dispatcher.handle(bot.id, other("om_3")); rt.dispatcher.handle(bot.id, other("om_4"))
    jobs = drain(rt.says)
    assert [(j.bot_id, j.chat_id, j.open_id, j.reply_to) for j in jobs] == [(bot.id, "oc_g", "ou_alice", "om_1"), (bot.id, "oc_other", "ou_bob", "om_3")]
    assert drain(rt.asks) == [] and http.sent() == [], "分流只入队，不发话"

def test_note_pending_uses_the_known_name_fetches_the_group_name_once_and_never_raises(grig):
    rt, bot, http, conn, allow = grig
    store.touch_user(conn, bot.id, "ou_alice"); store.set_user_name(conn, bot.id, "ou_alice", "张三")
    job = NotePending(bot.id, "oc_g", "ou_alice", "om_1")
    answer.note_pending(rt, job)                                            # 假 Lark 里没有这个群：群名存空串
    assert tuple(conn.execute("SELECT name, status, asked_by FROM bot_chat").fetchone()) == ("", "pending", "张三")
    http.chats["oc_g"] = "后来才有名字"
    answer.note_pending(rt, job)                                            # 见过这个群了：不再取群名
    assert conn.execute("SELECT name FROM bot_chat").fetchone()[0] == "" and sum(1 for _, p, _ in http.calls if "/im/v1/chats/" in p) == 1
    assert [s["via"] for s in http.sent()] == ["reply", "reply"]
    allow(); answer.note_pending(rt, job)                                   # 在这中间被开通了：不再说「还没开通」
    assert len(http.sent()) == 2 and conn.execute("SELECT status FROM bot_chat").fetchone()[0] == "allowed"
    http.explode = RuntimeError("断网")
    answer.note_pending(rt, NotePending(bot.id, "oc_new", "ou_alice", "om_9"))   # 取群名、回话都失败：不抛，那一行照样记下
    assert store.chat_status(conn, bot.id, "oc_new") == "pending"

def test_the_group_branch_of_dispatch_never_touches_the_database_or_the_network(grig, monkeypatch):
    rt, bot, http, conn, allow = grig; allow()
    touched = []
    def forbidden(*a, **k):
        touched.append(a); raise AssertionError("分流不许碰库、网络，也不许对账")
    for name in ("open", "live", "reconcile"): monkeypatch.setattr(rt, name, forbidden)
    monkeypatch.setattr("canon.core.db.connect", forbidden); monkeypatch.setattr(type(http), "__call__", forbidden)
    rt.dispatcher.handle(bot.id, at(message_id="om_1"))                      # 已开通：入队一问
    rt.dispatcher.handle(bot.id, message_event("@_user_1 hi", chat_type="group", chat_id="oc_other", mentions=AT, message_id="om_2"))   # 没开通：入队登记
    rt.dispatcher.handle(bot.id, at("新会话", message_id="om_3"))
    assert touched == [] and rt.asks.qsize() == 1 and rt.says.qsize() == 2

def test_the_report_button_in_a_group_dms_the_form(grig):
    rt, bot, http, conn, allow = grig; allow()
    rt.dispatcher.handle(bot.id, at()); rt.provider = ScriptedProvider(GET, ANSWER); answer.run_ask(rt, drain(rt.asks)[0])
    ev = card_event("report", chat_id="oc_g", message_id=http.sent()[-1]["id"]); ev["event"]["action"]["value"]["g"] = 1
    assert rt.dispatcher.handle(bot.id, ev)["toast"]["content"] == "表单已私信给你；没收到就先私聊本机器人一次"
    (job,) = drain(rt.says)
    report.open_form(rt, job)
    assert (http.sent()[-1]["via"], http.sent()[-1]["to"]) == ("send", "ou_alice") and DOC in cards.texts(http.sent()[-1]["content"])
    http.fail("/im/v1/messages", 230013); report.open_form(rt, job)          # 私信发不出去
    (say,) = drain(rt.says)
    assert (say.hint, say.chat_id, say.reply_to) == ("form_failed", "oc_g", job.card_message_id)

# ── 终审 F2：群里的被动提示按（群, 人）节流，不是按整个群 ──────────────

def test_passive_hints_in_a_group_are_throttled_per_person_not_per_group(grig):
    rt, bot, http, conn, allow = grig; allow()
    long = "x" * (dispatch.QUESTION_MAX + 1)
    for who, mid in (("ou_alice", "om_1"), ("ou_bob", "om_2"), ("ou_alice", "om_3"), ("ou_bob", "om_4")):
        rt.dispatcher.handle(bot.id, at(long, open_id=who, message_id=mid))
    assert [(s.hint, s.chat_id, s.reply_to) for s in drain(rt.says)] == [("too_long", "oc_g", "om_1"), ("too_long", "oc_g", "om_2")], "A 与 B 各收一次，各自的第二次不收"

def test_a_busy_hint_reaches_each_person_who_is_still_waiting_in_the_group(grig):
    rt, bot, http, conn, allow = grig; allow()
    for who, mid in (("ou_alice", "om_1"), ("ou_alice", "om_2"), ("ou_bob", "om_3"), ("ou_bob", "om_4"), ("ou_alice", "om_5")):
        rt.dispatcher.handle(bot.id, at(open_id=who, message_id=mid))
    assert [(s.hint, s.reply_to) for s in drain(rt.says)] == [("busy", "om_2"), ("busy", "om_4")]
    assert [j.open_id for j in drain(rt.asks)] == ["ou_alice", "ou_bob"]

def test_group_level_hints_stay_throttled_per_group(grig):
    rt, bot, http, conn, allow = grig                                         # 群还没开通
    for who, mid in (("ou_alice", "om_1"), ("ou_bob", "om_2")): rt.dispatcher.handle(bot.id, at(open_id=who, message_id=mid))
    assert [type(j).__name__ for j in drain(rt.says)] == ["NotePending"], "「还没开通」：同一个群 10 分钟一次，不分人"
    store.update_bot(conn, rt.base, bot.id, group_enabled=False, actor="t"); rt.load()
    for who, mid in (("ou_alice", "om_3"), ("ou_bob", "om_4")): rt.dispatcher.handle(bot.id, at(open_id=who, message_id=mid))
    assert [s.hint for s in drain(rt.says)] == ["p2p_only"], "「只支持私聊」同样按群"

def test_say_keys_personal_hints_by_group_and_person_and_the_group_ones_by_group(grig):
    rt, bot, http, conn, allow = grig
    assert dispatch.GROUP_HINTS == {"p2p_only", "chat_pending"} and dispatch.GROUP_HINTS < dispatch.THROTTLED
    for who in ("ou_a", "ou_b", "ou_a"): rt.say(bot.id, "form_failed", chat_id="oc_g", reply_to="om_1", person=who)
    for who in ("ou_a", "ou_b"): rt.say(bot.id, "p2p_only", chat_id="oc_g", reply_to="om_1", person=who)
    rt.say(bot.id, "form_failed", chat_id="oc_other", reply_to="om_2", person="ou_a")
    assert [(s.hint, s.chat_id) for s in drain(rt.says)] == [("form_failed", "oc_g"), ("form_failed", "oc_g"), ("p2p_only", "oc_g"), ("form_failed", "oc_other")]

def test_a_failed_form_is_told_to_each_person_in_the_group(grig):
    rt, bot, http, conn, allow = grig; allow()
    http.fail("/im/v1/messages", 230013, times=3)
    for who in ("ou_alice", "ou_bob", "ou_alice"): report.open_form(rt, OpenForm(bot.id, who, "oc_g", "group", "om_card"))
    assert [(s.hint, s.chat_id) for s in drain(rt.says)] == [("form_failed", "oc_g"), ("form_failed", "oc_g")], "A 与 B 各一次，A 的第二次不再说"

# ── 终审 F7：排队期间群被关了，占位卡不该发出去 ──────────────

@pytest.mark.parametrize("close", ["group_enabled", "chat_removed"])
def test_a_group_closed_while_the_ask_was_queued_gets_no_placeholder_card(grig, close):
    rt, bot, http, conn, allow = grig; allow()
    rt.dispatcher.handle(bot.id, at()); (job,) = drain(rt.asks)
    if close == "group_enabled": store.update_bot(conn, rt.base, bot.id, group_enabled=False, actor="t")
    else: store.remove_chat(conn, bot.id, "oc_g")
    rt.provider = ScriptedProvider(GET, ANSWER); answer.run_ask(rt, job)
    assert http.sent() == [] and rt.provider.calls == 0 and drain(rt.says) == [], "安静作罢：群里不留一张永远停在「正在查知识库…」的卡"
    assert not rt.sessions.has_history(key(bot.id, "ou_alice", "oc_g")) and rt.limiter.admit(bot.id, "ou_alice") is None, "在途已归还"
    assert [tuple(r) for r in conn.execute("SELECT what, status, n FROM bot_usage_daily")] == [("提问", "出错", 1)], "记一次，算出错（与调模型之前那处复查一致）"

def test_a_private_ask_is_not_held_up_by_the_group_gates(rig):
    rt, bot, http, go, conn = rig
    assert store.chat_status(conn, bot.id, "oc_p2p_ou_alice") is None and rt.bot(bot.id).group_enabled is False
    assert [s["via"] for s in go(GET, ANSWER)] == ["send", "patch"]
