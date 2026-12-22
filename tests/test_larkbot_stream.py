"""回答流式化（任务 4）：先试流式卡片（卡片实体），不行就在 IM 占位卡上分段刷新；答的过程中往卡上推进度与正文、
隔一阵复查机器人（停用 / 群关 / 角色收窄就中止），最后整张换成回答卡。"""

import json
import logging
import threading

import pytest
from conftest import ScriptedProvider, _kb_copy, text_turn, tool_turn
from larkbot_helpers import Q, FakeLarkHttp, base, ensure_role, make_bot, save_bots, wait_until

from canon.agent.llm.base import ProviderError, Stop, TextDelta
from canon.larkbot import answer, cards, live, store
from canon.larkbot.dispatch import Ask
from canon.larkbot.runtime import Runtime
from canon.larkbot.sessions import key

DOC = "crm-库表结构"                               # 在 program/databases 下；support 角色只放行 program
GET = tool_turn("get_doc", {"basename": DOC})
ANSWER = text_turn(f"客户表有三个字段 [[{DOC}]]")
ABORTED = "这次回答已中止"


class Rig:
    def __init__(self, rt, bot, http, conn):
        self.rt, self.bot, self.http, self.conn = rt, bot, http, conn

    def ask(self, provider, *, text=Q, mid="om_1", who="ou_alice", chat_id="", chat_type="p2p"):
        """跑一问（在调用它的线程里），回假 Lark 收到的消息。"""
        self.rt.provider = provider
        self.rt.limiter.admit(self.bot.id, who)
        answer.run_ask(self.rt, Ask(self.bot.id, who, "on_x", chat_id or f"oc_p2p_{who}", chat_type, mid, text))
        return self.http.sent()

    def go(self, *turns, **kw):
        return self.ask(ScriptedProvider(*turns), **kw)

    def usage(self):
        return [tuple(r) for r in self.conn.execute("SELECT what, status, n FROM bot_usage_daily")]


@pytest.fixture
def build(indexed_mini, mini_kb, tmp_path):
    """同 ``test_larkbot_answer`` 的 ``rig``，多一个开关：假 Lark 能不能用卡片实体（``cardkit``）；``kw`` 给 Settings。"""
    conn, _ = indexed_mini

    def make(*, cardkit=True, **kw):
        b = base(tmp_path, kb_root=_kb_copy(tmp_path, mini_kb), **kw)
        ensure_role(conn, "support", ["program"])
        bot = make_bot(conn, b)
        http = FakeLarkHttp()
        http.cardkit = cardkit
        rt = Runtime(b, request=http)
        rt.load()
        return Rig(rt, bot, http, conn)

    return make


@pytest.fixture
def rig(build):
    return build(cardkit=True)


def scripted(*steps):
    """一幕：字符串吐成一个 ``TextDelta``，可调用的就在那一刻调一下（模型「写到一半」），最后 ``end_turn``。"""
    for step in steps:
        if callable(step):
            step()
        else:
            yield TextDelta(step)
    yield Stop("end_turn")


def cardkit_calls(http):
    return [(m, p, d) for m, p, d in http.calls if "/cardkit/" in p]


def elements(card):
    """卡片 JSON 里带 ``element_id`` 的元素 → 它的文字。"""
    return {e["element_id"]: e.get("content", "") for e in card["body"]["elements"] if "element_id" in e}


def shown(rig, card_id="card_1"):
    """使用者此刻看到的那张卡：流式卡看卡片实体，分段刷新看最后一条消息。"""
    if rig.http.cardkit:
        return rig.http.cards[card_id]["card"]
    return rig.http.sent()[-1]["content"]


# ── 两条路怎么选 ──


def test_stream_path_sends_a_card_entity_then_replaces_it_with_the_answer(rig):
    (sent,) = rig.go(GET, ANSWER)
    assert (sent["via"], sent["content"]) == ("send", {"type": "card", "data": {"card_id": "card_1"}})
    assert sent["uuid"] == cards.reply_uuid(rig.bot.app_id, "om_1", "phs")
    created = json.loads(cardkit_calls(rig.http)[0][2]["data"])
    assert created == cards.live_card(rig.bot.name, cards.NOTES["searching"]), "建的是带进度行与正文区的流式卡"
    entity = rig.http.cards["card_1"]
    text = cards.texts(entity["card"])
    assert entity["streaming"] is False, "收尾换上的回答卡关了流式"
    assert "客户表有三个字段" in text and DOC in text and cards.actions(entity["card"])[-1] == {"a": "new"}
    assert rig.rt.sessions.memo(key(rig.bot.id, "ou_alice")).card_message_id == sent["id"]
    assert rig.rt.stream_usable(rig.bot.id)
    assert rig.rt.limiter.admit(rig.bot.id, "ou_alice") is None, "在途已归还"


def test_no_cardkit_falls_back_to_segment_and_remembers_it(build):
    rig = build(cardkit=False)
    first, last = rig.go(GET, ANSWER)
    assert (first["via"], last["via"]) == ("send", "patch") and last["id"] == first["id"]
    assert first["uuid"] == cards.reply_uuid(rig.bot.app_id, "om_1", "ph") and "正在查知识库…" in cards.texts(first["content"])
    assert "客户表有三个字段" in cards.texts(last["content"])
    assert len(cardkit_calls(rig.http)) == 1 and rig.rt.stream_usable(rig.bot.id) is False
    rig.go(text_turn("好"), mid="om_2")
    assert len(cardkit_calls(rig.http)) == 1, "记住了：十分钟内不再试"


def test_kill_switch_never_tries_the_stream_card(build):
    rig = build(cardkit=True, lark_bot_stream=False)
    first, last = rig.go(GET, ANSWER)
    assert cardkit_calls(rig.http) == []
    assert first["uuid"] == cards.reply_uuid(rig.bot.app_id, "om_1", "ph") and last["via"] == "patch"
    assert "客户表有三个字段" in cards.texts(last["content"])


def test_the_saved_stream_switch_applies_from_the_next_question(rig):
    def created():
        return [p for m, p, _ in cardkit_calls(rig.http) if (m, p) == ("POST", "/open-apis/cardkit/v1/cards")]

    rig.go(GET, ANSWER)
    assert len(created()) == 1, "默认开着：这一问建了卡片实体"
    save_bots(rig.conn, rig.rt.base, stream=False)    # 同一个 Runtime、不重启：后台关了流式卡片
    sent = rig.go(GET, ANSWER, mid="om_2")[1:]
    assert len(created()) == 1, "下一问不再建卡片实体"
    assert sent[0]["uuid"] == cards.reply_uuid(rig.bot.app_id, "om_2", "ph") and "正在查知识库…" in cards.texts(sent[0]["content"])
    assert sent[-1]["via"] == "patch" and "客户表有三个字段" in cards.texts(sent[-1]["content"])
    assert rig.rt.status(rig.bot.id)["reason"] == "" and rig.rt.stream_usable(rig.bot.id), "总闸不是故障：不记说明、不记失败"
    save_bots(rig.conn, rig.rt.base, stream=True)
    rig.go(GET, ANSWER, mid="om_3")
    assert len(created()) == 2, "存回开着：再下一问又建卡片实体"


# ── 中途推送 ──


def test_midway_pushes_show_progress_then_typed_text(rig, monkeypatch):
    monkeypatch.setattr(live, "STREAM_EVERY", 0.0)
    seen = {}

    def midway():
        wait_until(lambda: rig.http.cards["card_1"]["elements"].get("body") == "客户表", what="半截正文推上卡")
        seen.update(rig.http.cards["card_1"]["elements"])

    sent = rig.go(GET, scripted("客户表", midway, f"有三个字段 [[{DOC}]]"))
    assert seen["body"] == "客户表"
    assert seen["progress"].startswith("正在写回答…") and "读了 1 篇" in seen["progress"]
    entity = rig.http.cards["card_1"]
    assert len(sent) == 1 and entity["streaming"] is False
    assert "客户表有三个字段" in cards.texts(entity["card"]) and cards.actions(entity["card"])[-1] == {"a": "new"}


def test_segment_midway_pushes_patch_the_placeholder(build, monkeypatch):
    monkeypatch.setattr(live, "SEGMENT_EVERY", 0.0)
    rig = build(cardkit=False)
    seen = []

    def midway():
        def pushed():
            return [s for s in rig.http.sent() if s["via"] == "patch" and "客户表" in cards.texts(s["content"])]
        wait_until(pushed, what="半截正文推上卡")
        seen.append(pushed()[0])

    sent = rig.go(scripted("客户表", midway, "有三个字段"))
    (halfway,) = seen
    text = cards.texts(halfway["content"])
    assert "正在写回答…" in text and "有三个字段" not in text and halfway["id"] == sent[0]["id"]
    assert sent.index(halfway) < len(sent) - 1, "中途那次在最终回答卡之前"
    assert sent[-1]["via"] == "patch" and "客户表有三个字段" in cards.texts(sent[-1]["content"])


def test_overflow_retry_clears_the_stream_card_and_continues(rig):
    rig.go(GET, ANSWER)

    class Overflow(ScriptedProvider):                 # 带着上文的那次请求撞窗，不带上文的正常
        def stream(self, *, system, messages, tools, timeout=None):
            if len([m for m in messages if m.role == "user"]) > 1:
                raise ProviderError("maximum context length is 8192")
            yield from text_turn("重答好了")

    rig.ask(Overflow(), text="追问", mid="om_2")
    puts = [json.loads(d["card"]["data"]) for m, p, d in rig.http.calls if (m, p) == ("PUT", "/open-apis/cardkit/v1/cards/card_2")]
    assert len(puts) == 2, "一次清卡、一次收尾"
    assert elements(puts[0]) == {"progress": "对话太长，正在按新会话重答…", "body": ""}
    entity = rig.http.cards["card_2"]
    lines = cards.texts(entity["card"]).splitlines()
    assert lines[1] == "对话太长，已按新会话回答" and "重答好了" in lines and entity["streaming"] is False


# ── 答的过程中复查 ──


@pytest.mark.parametrize("cardkit", [True, False], ids=["stream", "segment"])
def test_bot_disabled_mid_answer_aborts_and_stops_reading_the_model(build, monkeypatch, cardkit):
    monkeypatch.setattr(answer, "RECHECK_EVERY", 0.0)
    rig = build(cardkit=cardkit)
    reached = []

    def disable():                                    # 写到一半：管理员（另一条库连接）停用了机器人
        store.update_bot(rig.conn, rig.rt.base, rig.bot.id, enabled=False, actor="t")

    sent = rig.go(scripted("客户表", disable, "有三个字段", lambda: reached.append("又来取了"), "不该被读到"))
    assert reached == [], "复查到停用就不再读模型"
    text = cards.texts(shown(rig))
    assert ABORTED in text and "客户表" not in text and cards.actions(shown(rig)) == []
    if cardkit:
        assert len(sent) == 1 and rig.http.cards["card_1"]["streaming"] is False
    else:
        assert [s["via"] for s in sent] == ["send", "patch"]
    assert not rig.rt.sessions.has_history(key(rig.bot.id, "ou_alice"))
    assert rig.usage() == [("提问", "出错", 1)], "只记一次「出错」"
    assert rig.rt.limiter.admit(rig.bot.id, "ou_alice") is None, "在途已归还"


@pytest.mark.parametrize("cardkit", [True, False], ids=["stream", "segment"])
def test_roles_narrowed_mid_answer_shows_changed(build, monkeypatch, cardkit):
    monkeypatch.setattr(answer, "RECHECK_EVERY", 0.0)
    rig = build(cardkit=cardkit)
    reached = []

    def narrow():
        ensure_role(rig.conn, "narrow", ["llm"])
        store.update_bot(rig.conn, rig.rt.base, rig.bot.id, roles=["narrow"], actor="t")

    rig.go(scripted("客户表", narrow, "有三个字段", lambda: reached.append("又来取了"), "不该被读到"))
    card = shown(rig)
    assert reached == [] and "机器人的配置变了，请重新提问" in cards.texts(card) and "客户表" not in cards.texts(card)
    assert cards.color(card) == "orange"
    assert not rig.rt.sessions.has_history(key(rig.bot.id, "ou_alice")) and rig.usage() == [("提问", "出错", 1)]
    assert rig.rt.limiter.admit(rig.bot.id, "ou_alice") is None


# ── Lark 那边出岔子 ──


def test_a_stalled_push_still_delivers_the_answer(rig, monkeypatch):
    """Review Focus 1：推送卡住（Lark 不回），模型照样读完；放行之后收尾照常交付，不会有推送落在回答卡之后。"""
    monkeypatch.setattr(live, "STREAM_EVERY", 0.0)
    gate = rig.http.stall("/elements/")
    read_all = threading.Event()

    def turn():
        yield TextDelta("客户表")
        wait_until(lambda: any("/elements/" in p for _, p, _ in rig.http.calls), what="一次推送卡住")
        yield TextDelta(f"有三个字段 [[{DOC}]]")
        yield Stop("end_turn")
        read_all.set()                                # 走到这里 = 这一幕被读完了（读的那边又来取了一次）

    provider = ScriptedProvider(turn())
    worker = threading.Thread(target=rig.ask, args=(provider,), daemon=True)
    worker.start()
    try:
        assert read_all.wait(3), "推送卡着，模型照样读完"
        assert provider.calls == 1 and not gate.is_set()
    finally:
        gate.set()
    worker.join(3)
    assert not worker.is_alive()
    entity = rig.http.cards["card_1"]
    assert entity["streaming"] is False and "客户表有三个字段" in cards.texts(entity["card"])
    assert cardkit_calls(rig.http)[-1][:2] == ("PUT", "/open-apis/cardkit/v1/cards/card_1"), "最后一个卡片请求是收尾的整卡替换"


def test_when_the_stream_card_cannot_be_finished_the_answer_is_sent_again(rig):
    """Review Focus 3：整卡替换被拒 → 关流式 + IM PATCH；PATCH 也不行 → 另发一条。"""
    rig.http.fail("/cardkit/v1/cards/card_1", 300500)       # 中途不推（间隔一小时）：这张卡上第一个请求就是收尾的整卡替换
    rig.http.fail("/im/v1/messages/om_r1", 230001)          # 那条消息的 IM PATCH 也被拒
    first, again = rig.go(GET, ANSWER)
    assert first["content"] == {"type": "card", "data": {"card_id": "card_1"}}
    assert (again["via"], again["msg_type"]) == ("send", "interactive")
    assert again["uuid"] == cards.reply_uuid(rig.bot.app_id, "om_1", "ans")
    assert "客户表有三个字段" in cards.texts(again["content"])
    assert rig.http.cards["card_1"]["streaming"] is False, "关流式那一步成了"
    assert rig.rt.sessions.memo(key(rig.bot.id, "ou_alice")).card_message_id == again["id"]


def test_stream_send_failure_falls_back_to_placeholder_and_marks_stream_failed(rig):
    rig.http.fail("/im/v1/messages", 230099)                # 建卡成了，用 card_id 发的那一条被拒（只这一次）
    first, last = rig.go(GET, ANSWER)
    assert [m for m, _, _ in cardkit_calls(rig.http)] == ["POST"], "卡建了，之后没再碰它"
    assert first["uuid"] == cards.reply_uuid(rig.bot.app_id, "om_1", "ph") and "正在查知识库…" in cards.texts(first["content"])
    assert last["via"] == "patch" and last["id"] == first["id"] and "客户表有三个字段" in cards.texts(last["content"])
    assert rig.rt.stream_usable(rig.bot.id) is False
    assert rig.rt.sessions.has_history(key(rig.bot.id, "ou_alice"))


def test_both_paths_failing_sends_nothing_and_does_not_blame_the_stream(rig):
    rig.http.fail("/im/v1/messages", 230013, times=2)       # 两次发送都被拒：Lark 连不上这个人，不是流式卡片的毛病
    provider = ScriptedProvider(GET, ANSWER)
    assert rig.ask(provider) == [] and provider.calls == 0
    assert [m for m, p, _ in cardkit_calls(rig.http) if p == "/open-apis/cardkit/v1/cards"] == ["POST"], "建卡试过一次（成了）"
    posts = [p for m, p, _ in rig.http.calls if m == "POST" and "/im/v1/messages" in p]
    assert len(posts) == 2, "两条路都试过：用 card_id 发一次、IM 占位卡发一次"
    assert rig.rt.stream_usable(rig.bot.id) is True
    assert rig.usage() == [("提问", "出错", 1)] and rig.rt.limiter.admit(rig.bot.id, "ou_alice") is None


def test_the_overflow_retry_pushes_through_a_fresh_pusher(rig, monkeypatch):
    """撞窗重答换一个新的推送器：重答写的字照样中途推上卡，第一次作答的字在清卡之后不再出现。"""
    rig.go(GET, ANSWER)                               # 先有一轮上文（间隔还是一小时：这一问中途不推）
    monkeypatch.setattr(live, "STREAM_EVERY", 0.0)
    monkeypatch.setattr(live, "SEGMENT_EVERY", 0.0)
    path = "/open-apis/cardkit/v1/cards/card_2"

    def body():
        return rig.http.cards["card_2"]["elements"].get("body")

    class Overflow(ScriptedProvider):
        def stream(self, *, system, messages, tools, timeout=None):
            if len([m for m in messages if m.role == "user"]) > 1:        # 第一次作答（带上文）：写了几个字再撞窗
                yield TextDelta("第一次的字")
                wait_until(lambda: body() == "第一次的字", what="第一次作答的字推上卡")
                raise ProviderError("maximum context length is 8192")
            yield TextDelta("重答的字")
            wait_until(lambda: body() == "重答的字", what="重答的字中途推上卡")
            yield TextDelta("，写完了")
            yield Stop("end_turn")

    def pushers():
        return {t for t in threading.enumerate() if t.name == "larkbot-push" and t.is_alive()}

    before = pushers()
    rig.ask(Overflow(), text="追问", mid="om_2")
    wait_until(lambda: not pushers() - before, what="这一问起过的推送线程（重答前的那个也算）都停了")
    calls = [(m, p, d) for m, p, d in rig.http.calls if p.startswith(path)]
    cleared = next(i for i, (m, p, _) in enumerate(calls) if (m, p) == ("PUT", path))
    pushed = [d["content"] for _, p, d in calls[cleared + 1:] if p.endswith("/content")]
    assert any("重答的字" in c for c in pushed), "重答期间有中途推送"
    assert not any("第一次的字" in c for c in pushed), "清卡之后的推送都不带第一次作答的字"
    final = cards.texts(rig.http.cards["card_2"]["card"])
    assert "重答的字，写完了" in final and "第一次的字" not in final


@pytest.fixture
def usage_lines():
    """使用日志的每一行（``canon.usage`` 不往上传，caplog 收不到；照 ``test_larkbot_records`` 直接挂 handler）。"""
    got = []

    class Grab(logging.Handler):
        def emit(self, record):
            got.append(record.getMessage())

    handler, logger = Grab(), logging.getLogger("canon.usage")
    logger.addHandler(handler)
    try:
        yield got
    finally:
        logger.removeHandler(handler)


def audits(conn):
    return [json.loads(r[0]) for r in conn.execute("SELECT detail FROM audit WHERE action = 'agent_ask' ORDER BY id")]


@pytest.mark.parametrize("source", ["watch", "observer"])
def test_an_aborted_ask_still_leaves_an_audit_row(rig, monkeypatch, usage_lines, source):
    """先一步工具、再写字，写到一半中止：chat.run 自己收场，照常留一行 agent_ask 审计（带 halted），不再往下读模型。"""
    reached = []
    turn = ["客户表", "有三个字段", lambda: reached.append("又来取了"), "不该被读到"]
    before = len(audits(rig.conn))
    if source == "watch":                             # _Watch 复查到停用
        monkeypatch.setattr(answer, "RECHECK_EVERY", 0.0)
        turn.insert(1, lambda: store.update_bot(rig.conn, rig.rt.base, rig.bot.id, enabled=False, actor="t"))
        rig.go(GET, scripted(*turn))
    else:                                             # 直接给 ask 一个喊停的观察者
        viewer = store.viewer_for(rig.conn, rig.bot)
        out = answer.ask(rig.conn, rig.rt.base, rig.bot, viewer, text=Q, history=[], open_id="ou_alice",
                         provider=ScriptedProvider(GET, scripted(*turn)), on_event=lambda event, text: text != "客户表有三个字段")
    rows = audits(rig.conn)[before:]
    assert len(rows) == 1, "中止的一问也留恰好一行 agent_ask"
    (detail,) = rows
    assert detail["halted"] is True and detail["steps"] == 1 and "get_doc" in detail["tools"]
    assert detail["lark_open_id"] == "ou_alice"
    blob = json.dumps(detail, ensure_ascii=False)
    for secret in ("QSENTINEL", "退款审核", "客户表", "有三个字段"):
        assert secret not in blob, secret
    assert reached == [], "喊停之后模型不再被读"
    if source == "watch":
        (line,) = [x for x in usage_lines if "Lark 提问" in x]
        assert "步数=1" in line and "结束=aborted" in line, "使用日志的步数是真的（不再恒为 0）"
    else:
        assert (out.stop, out.steps, out.text) == ("aborted", 1, "客户表有三个字段")
        assert out.fallback is None and out.hits == [], "喊停之后的「到点」降级不算真降级"
        assert out.tools == ["get_doc"] and not out.answered


def test_an_unhalted_ask_has_no_halted_key_in_its_audit_row(rig):
    rig.go(GET, ANSWER)
    (detail,) = audits(rig.conn)
    assert "halted" not in detail and detail["stop"] == "end_turn"


def test_an_aborted_outcome_is_not_answered():
    assert answer.Outcome(text="写了一半", stop="end_turn").answered
    halted = answer.Outcome(text="写了一半", stop="aborted")
    assert not halted.answered and halted.status == "出错"


def test_unexpected_error_mid_stream_ends_the_card_as_failed(rig, caplog):
    def turn():
        yield TextDelta("客户表")
        raise RuntimeError(f"炸了 {Q}")

    rig.go(turn())
    entity = rig.http.cards["card_1"]
    assert entity["streaming"] is False and "这次没答上来，稍后再试" in cards.texts(entity["card"])
    assert cards.color(entity["card"]) == "red" and "QSENTINEL" not in caplog.text
    assert rig.usage() == [("提问", "出错", 1)] and rig.rt.limiter.admit(rig.bot.id, "ou_alice") is None


def test_group_stream_card_is_a_reply_under_the_question(rig):
    store.update_bot(rig.conn, rig.rt.base, rig.bot.id, group_enabled=True, actor="t")
    store.note_pending_chat(rig.conn, rig.bot.id, "oc_g1", asked_by="ou_alice")
    store.allow_chat(rig.conn, rig.bot.id, "oc_g1", actor="t")
    (sent,) = rig.go(GET, ANSWER, chat_id="oc_g1", chat_type="group", mid="om_g1")
    assert (sent["via"], sent["to"], sent["content"]) == ("reply", "om_g1", {"type": "card", "data": {"card_id": "card_1"}})
    assert sent["uuid"] == cards.reply_uuid(rig.bot.app_id, "om_g1", "phs")
    final = rig.http.cards["card_1"]["card"]
    assert "本群所有成员可见" in cards.texts(final) and cards.actions(final)[-1] == {"a": "new", "g": 1}
    assert rig.rt.sessions.has_history(key(rig.bot.id, "ou_alice", "oc_g1"))


# ── ask 的观察者 ──


def test_ask_without_an_observer_is_unchanged_and_an_observer_can_stop_it(rig):
    viewer = store.viewer_for(rig.conn, rig.bot)

    def run(*turns, **kw):
        provider = ScriptedProvider(*turns)
        return answer.ask(rig.conn, rig.rt.base, rig.bot, viewer, text=Q, history=[], open_id="ou_alice", provider=provider, **kw)

    plain = run(GET, ANSWER)
    seen = []
    watched = run(GET, ANSWER, on_event=lambda event, text: seen.append((type(event).__name__, text)) is None)
    assert plain == watched, "只看不拦：结果与没有观察者时一样"
    assert plain.answered and plain.stop == "end_turn" and plain.steps == 1 and plain.docs == [DOC]
    assert seen[0] == ("ToolEvent", "") and seen[-1] == ("DoneEvent", f"客户表有三个字段 [[{DOC}]]")

    reached, got = [], []

    def turn():
        yield TextDelta(" 一")
        yield TextDelta("二")
        reached.append("又来取了")
        yield TextDelta("三")
        yield Stop("end_turn")

    def stop_at_second(event, text):
        got.append(text)
        return len(got) < 2

    out = run(turn(), on_event=stop_at_second)
    assert out.stop == "aborted" and out.text == "一二" and got == [" 一", " 一二"], "正文没 strip 地给观察者；结果里照旧 strip"
    assert reached == [], "喊停之后不再读"


def test_no_question_or_answer_text_in_logs_on_the_stream_path(rig, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(live, "STREAM_EVERY", 0.0)
    rig.http.fail("/elements/body/", 300500)                # 正文的第一次推送被拒

    def then_quiet():
        wait_until(lambda: any("/elements/body/" in p for _, p, _ in rig.http.calls), what="正文推送（被拒）")
        monkeypatch.setattr(live, "STREAM_EVERY", 3600.0)  # 之后不再中途推：下面注入的失败只会落在收尾上
        rig.http.fail("/cardkit/v1/cards/card_1", 300501)  # 收尾的整卡替换被拒 → 关流式 + IM PATCH

    sent = rig.go(scripted("ASENTINEL 客户表", then_quiet, "有三个字段"))
    assert sent[-1]["via"] == "patch" and "ASENTINEL 客户表有三个字段" in cards.texts(sent[-1]["content"])
    assert "卡片推送失败" in caplog.text and "code=300500" in caplog.text
    assert "卡片整卡替换失败" in caplog.text and "code=300501" in caplog.text
    for secret in ("QSENTINEL", "退款审核", "ASENTINEL", "客户表", "有三个字段"):
        assert secret not in caplog.text, secret


# ── 任务 7：使用者发「停止」 ──

STOPPED = "已停止回答"


def asks_logged(lines):
    return [line for line in lines if "Lark 提问" in line]


def settled(rig, who="ou_alice"):
    """在途已归还、「停」也清了：下一问照常放行。"""
    limiter = rig.rt.limiter
    return limiter.admit(rig.bot.id, who) is None and limiter.stopped(rig.bot.id, who) is False


@pytest.mark.parametrize("cardkit", [True, False], ids=["stream", "segment"])
def test_stop_mid_answer_cuts_the_model_and_shows_stopped(build, usage_lines, cardkit):
    rig = build(cardkit=cardkit)
    reached = []
    before = len(audits(rig.conn))

    def stop():                                       # 写到一半：使用者发了「停止」（分流记上「停」）
        assert rig.rt.limiter.stop(rig.bot.id, "ou_alice") is True

    sent = rig.go(GET, scripted("客户表", stop, "有三个字段", lambda: reached.append("又来取了"), "不该被读到"))
    assert reached == [], "发现「停」之后不再读模型"
    card = shown(rig)
    text = cards.texts(card)
    assert STOPPED in text and "客户表" not in text and cards.actions(card) == [] and cards.color(card) == "grey"
    if cardkit:
        assert len(sent) == 1 and rig.http.cards["card_1"]["streaming"] is False
    else:
        assert [s["via"] for s in sent] == ["send", "patch"]
    assert not rig.rt.sessions.has_history(key(rig.bot.id, "ou_alice")), "不进会话"
    assert rig.usage() == [("提问", "成功", 1)], "使用者自己停的：记「成功」，不算出错"
    (line,) = asks_logged(usage_lines)
    assert "结束=stopped" in line
    (detail,) = audits(rig.conn)[before:]
    assert detail["halted"] is True and detail["lark_open_id"] == "ou_alice", "停了的一问照样留 agent_ask 审计行"
    assert settled(rig)


def test_an_ask_stopped_while_queued_sends_no_card(rig, usage_lines):
    limiter = rig.rt.limiter
    assert limiter.admit(rig.bot.id, "ou_alice") is None and limiter.stop(rig.bot.id, "ou_alice") is True
    provider = ScriptedProvider(GET, ANSWER)
    rig.rt.provider = provider
    answer.run_ask(rig.rt, Ask(rig.bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_1", Q))
    assert rig.http.sent() == [] and cardkit_calls(rig.http) == [] and provider.calls == 0
    assert rig.usage() == [("提问", "成功", 1)]
    (line,) = asks_logged(usage_lines)
    assert "结束=stopped" in line and "步数=0" in line
    assert settled(rig), "在途已归还"


@pytest.mark.parametrize("when", ["before_the_last_event", "after_the_model_was_read"])
def test_stop_after_the_model_finished_but_before_delivery_shows_stopped(rig, monkeypatch, usage_lines, when):
    def stop():
        assert rig.rt.limiter.stop(rig.bot.id, "ou_alice") is True

    if when == "before_the_last_event":               # 假模型最后一幕在 Stop 之前记上「停」：最后几个事件上就看到了
        last = scripted(f"客户表有三个字段 [[{DOC}]]", stop)
    else:                                             # 模型读完、推送器停了之后才记上：交付之前那道闸看到
        last = ANSWER
        close = answer._Watch.close

        def close_then_stop(self):
            close(self)
            stop()

        monkeypatch.setattr(answer._Watch, "close", close_then_stop)
    rig.go(GET, last)
    entity = rig.http.cards["card_1"]
    text = cards.texts(entity["card"])
    assert STOPPED in text and "客户表" not in text and cards.actions(entity["card"]) == []
    assert entity["streaming"] is False
    assert not rig.rt.sessions.has_history(key(rig.bot.id, "ou_alice")), "不交付、不进会话"
    assert rig.usage() == [("提问", "成功", 1)]
    (line,) = asks_logged(usage_lines)
    assert "结束=stopped" in line
    assert settled(rig)


def test_a_stopped_outcome_is_not_answered():
    assert not answer.Outcome(text="写了一半", stop="stopped").answered
