import dataclasses, json, threading, pytest
from conftest import ScriptedProvider, _kb_copy, text_turn, tool_turn
from larkbot_helpers import Q, FakeLarkHttp, base, ensure_role, make_bot, message_event, save_bots, wait_until
from canon.agent.llm.base import ProviderError, Stop, TextDelta
from canon.larkbot import answer, cards, sessions, store
from canon.larkbot.dispatch import Ask
from canon.larkbot.runtime import Runtime
from canon.larkbot.sessions import key

DOC = "crm-库表结构"                               # 在 program/databases 下；support 角色只放行 program
GET = tool_turn("get_doc", {"basename": DOC})
ANSWER = text_turn(f"客户表有三个字段 [[{DOC}]]")

@pytest.fixture
def rig(indexed_mini, mini_kb, tmp_path):
    conn, _ = indexed_mini                          # conftest：已经索引好 mini_kb 的连接
    b = base(tmp_path, kb_root=_kb_copy(tmp_path, mini_kb))   # kb_root 用副本，绝不指向仓库里的 mini_kb 原件（任务 14 的报告缺陷会走写回，原因见 conftest 的 _kb_copy）；db_path 默认就是这条连接的那个文件
    ensure_role(conn, "support", ["program"]); bot = make_bot(conn, b)
    http = FakeLarkHttp(); rt = Runtime(b, request=http); rt.load()
    def go(*turns, text=Q, mid="om_1", who="ou_alice", explode=None):
        rt.provider = ScriptedProvider(*turns, explode=explode)   # 这个假 provider 的 stream 要先加上 timeout=None 参数（改 conftest）
        rt.limiter.admit(bot.id, who)
        answer.run_ask(rt, Ask(bot.id, who, "on_x", f"oc_p2p_{who}", "p2p", mid, text))
        return http.sent()
    return rt, bot, http, go, conn

def test_placeholder_then_the_answer_replaces_it_in_place(rig):
    rt, bot, http, go, conn = rig
    first, second = go(GET, ANSWER)
    assert (first["via"], second["via"]) == ("send", "patch") and "正在查知识库…" in cards.texts(first["content"])
    text = cards.texts(second["content"])
    assert "客户表有三个字段" in text and DOC in text and cards.actions(second["content"])[-1] == {"a": "new"}
    assert first["uuid"] == cards.reply_uuid(bot.app_id, "om_1", "ph")
    assert rt.sessions.has_history(key(bot.id, "ou_alice")) and rt.limiter.admit(bot.id, "ou_alice") is None, "在途已归还"

def test_a_follow_up_sends_the_previous_round_to_the_model(rig):
    rt, bot, http, go, conn = rig
    go(GET, ANSWER); go(text_turn("二级审核由风控做"), text="那二级审核谁来做", mid="om_2")
    roles = [m.role for m in rt.provider.seen[0]["messages"]]
    assert roles == ["user", "assistant", "tool", "assistant", "user"]
    assert DOC in rt.provider.seen[0]["messages"][2].content, "工具结果是按机器人当下的角色重取的"
    assert "你是「客服助手」" in rt.provider.seen[0]["system"] and len(rt.provider.seen[0]["tools"]) == 8

def test_the_wall_holds_everywhere(rig):
    """范围外的文档：取不到、不进出处、追问时重取不到；角色调小后旧指针也取不回。"""
    rt, bot, http, go, conn = rig
    out = go(tool_turn("get_doc", {"basename": "crm-业务与数据流转"}), text_turn("见 [[crm-业务与数据流转]]"))
    card = out[-1]["content"]
    assert "有 1 处引用没能对上本次检索" in cards.texts(card) and "出处" not in cards.texts(card)
    go(GET, ANSWER, mid="om_2")
    ensure_role(conn, "support", ["llm"])           # 同一个角色的范围被调小：机器人没变，会话还在
    go(text_turn("嗯"), mid="om_3")
    replayed = [m.content for m in rt.provider.seen[0]["messages"] if m.role == "tool"]
    assert len(replayed) == 2 and all('"found": false' in c for c in replayed)

def test_a_disabled_bot_no_scope_and_no_model_send_no_card(rig):
    rt, bot, http, go, conn = rig
    hints = lambda: [rt.says.get_nowait().hint for _ in range(rt.says.qsize())]
    store.update_bot(conn, rt.base, bot.id, enabled=False, actor="t"); rt.load()
    assert go(ANSWER) == [] and hints() == [], "停用：什么都不发"
    store.update_bot(conn, rt.base, bot.id, enabled=True, actor="t"); rt.load()
    conn.execute("DELETE FROM role WHERE name = 'support'")          # 绕过接口把角色行删了（role_scope 还在）
    assert go(ANSWER, mid="om_2") == [] and hints() == ["no_scope"]
    ensure_role(conn, "support", ["program"])
    rt.base = dataclasses.replace(rt.base, llm=None); rt.provider = None; rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_3", Q))
    assert http.sent() == [] and hints() == ["no_llm"] and rt.limiter.admit(bot.id, "ou_alice") is None

@pytest.mark.parametrize("turns,explode,word,answered", [
    ((), "网关 502 sk-LEAKSENTINEL", "模型暂时不可用", False),
    ((tool_turn("search_kb", {"query": "crm"}),) + (tool_turn("get_index", {}),) * 16, None, "检索步数用尽，回答可能不完整", False),   # 上限默认 16：第 17 次还要调工具
    (([Stop("end_turn")],), None, "这次没有得到回答，换个问法再试试", False),
    ((tool_turn("search_kb", {"query": "zz不存在qq"}), text_turn("我检索不到")), None, "没有在本机器人可见的范围里找到依据", True),
])
def test_degraded_empty_and_no_basis_cards(rig, turns, explode, word, answered):
    rt, bot, http, go, conn = rig
    card = go(*turns, explode=explode)[-1]["content"]
    blob = cards.texts(card) + json.dumps(card, ensure_ascii=False)
    assert word in blob and "LEAKSENTINEL" not in blob and "网关" not in blob, "不带模型报错的原文"
    assert "crm-业务与数据流转" not in blob, "降级时列出来的『已经搜到的』也只有机器人看得见的"
    assert rt.sessions.has_history(key(bot.id, "ou_alice")) is answered

def test_overflow_with_history_clears_and_retries_once_as_a_new_session(rig):
    rt, bot, http, go, conn = rig
    go(GET, ANSWER)
    class Overflow(ScriptedProvider):                 # 带着上文的那次请求撞窗，不带上文的正常
        def stream(self, *, system, messages, tools, timeout=None):
            if len([m for m in messages if m.role == "user"]) > 1:
                raise ProviderError("maximum context length is 8192")
            yield from text_turn("重答好了")
    rt.provider = Overflow(); rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_2", "追问"))
    texts = [cards.texts(s["content"]) for s in http.sent()[2:]]
    assert any("对话太长，正在按新会话重答…" in t for t in texts) and "对话太长，已按新会话回答" in texts[-1] and "重答好了" in texts[-1]
    history, _ = rt.sessions.begin(key(bot.id, "ou_alice"), budget=10**9)
    assert [h["content"] for h in history if h["role"] == "user"] == ["追问"]

def test_overflow_on_the_first_question_just_degrades(rig):
    rt, bot, http, go, conn = rig
    out = go(explode="maximum context length is 8192")
    assert "对话太长，模型处理不了" in cards.texts(out[-1]["content"]) and len(out) == 2, "没有上文：不重答"

def test_a_retry_that_overflows_again_degrades_and_is_not_tried_a_third_time(rig):
    rt, bot, http, go, conn = rig
    go(GET, ANSWER)
    out = go(mid="om_2", explode="maximum context length is 8192")          # 带上文撞窗，只带这一问重答还撞
    last = cards.texts(out[-1]["content"])
    assert rt.provider.calls == 2 and "对话太长，模型处理不了" in last
    assert cards.NOTES["overflow_retried"] not in last, "重答又撞窗：没有「已按新会话回答」，不能自相矛盾"
    assert cards.NOTES["trimmed"] not in last
    assert not rt.sessions.has_history(key(bot.id, "ou_alice")), "会话已经清了，下一问从头来"

def test_the_retry_registers_with_begin_again_so_a_role_change_during_it_discards_the_answer(rig):
    """撞窗重答前 reset 把 begin 的登记清掉了：重答要再 begin 一次，不然重答期间机器人改了角色，旧范围下的回答还会被写回会话。"""
    rt, bot, http, go, conn = rig
    go(GET, ANSWER)
    class Retry(ScriptedProvider):
        def stream(self, *, system, messages, tools, timeout=None):
            if len([m for m in messages if m.role == "user"]) > 1:
                raise ProviderError("maximum context length is 8192")
            rt.sessions.clear_bot(bot.id)             # 重答进行中：机器人被改了（停用 / 换角色都会走到这里）
            yield from text_turn("重答好了")
    rt.provider = Retry(); rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_2", "追问"))
    assert "重答好了" in cards.texts(http.sent()[-1]["content"])
    assert not rt.sessions.has_history(key(bot.id, "ou_alice")), "旧范围下答出来的，不写回"

def test_after_a_retry_the_footer_does_not_claim_earlier_rounds_were_trimmed(rig, monkeypatch):
    """第一次 begin 裁掉了较早的轮；撞窗重答把会话整个清了、不带任何上文，页脚不能再说「较早的几轮已不再带入」。"""
    rt, bot, http, go, conn = rig
    go(GET, ANSWER); go(text_turn("好"), mid="om_2")
    monkeypatch.setattr(sessions, "text_budget", lambda settings: 20)         # 两轮超预算：第一次 begin 丢掉最早的一轮
    class Overflow(ScriptedProvider):
        def stream(self, *, system, messages, tools, timeout=None):
            if len([m for m in messages if m.role == "user"]) > 1:
                raise ProviderError("maximum context length is 8192")
            yield from text_turn("重答好了")
    rt.provider = Overflow(); rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_3", "追问"))
    last = cards.texts(http.sent()[-1]["content"])
    assert cards.NOTES["overflow_retried"] in last and "重答好了" in last
    assert cards.NOTES["trimmed"] not in last

def _narrow_role(rt, bot, conn):
    """把机器人的角色换成只放行 llm 的 narrow：support 的 program 范围对它不再生效（与管理接口改角色同一条路：写库 + 对账）。"""
    ensure_role(conn, "narrow", ["llm"])
    store.update_bot(conn, rt.base, bot.id, roles=["narrow"], actor="t"); rt.load()

def test_the_retry_is_answered_under_the_scope_the_bot_has_now(rig):
    """第一次带上文作答期间管理员改了角色：重答不能还用第 2 步按旧角色造的 Viewer（旧范围下的回答不许写回会话）。"""
    rt, bot, http, go, conn = rig
    go(GET, ANSWER)
    class Switch(ScriptedProvider):
        def stream(self, *, system, messages, tools, timeout=None):
            if len([m for m in messages if m.role == "user"]) > 1:
                _narrow_role(rt, bot, conn)               # 第一次作答期间：改了角色（对账里 clear_bot 了），然后撞窗
                raise ProviderError("maximum context length is 8192")
            yield from super().stream(system=system, messages=messages, tools=tools, timeout=timeout)
    rt.provider = Switch(GET, ANSWER); rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_2", "追问"))
    last = cards.texts(http.sent()[-1]["content"])
    assert "有 1 处引用没能对上本次检索" in last and "出处" not in last, "重答是按现在的角色取的：DOC 不在范围里"
    replayed = rt.sessions.begin(key(bot.id, "ou_alice"), budget=10**9)[0]
    assert [h["content"] for h in replayed if h["role"] == "user"] == ["追问"], "旧的一轮已经清了，写回的只有按新范围答的这一轮"

def test_a_bot_disabled_during_the_first_attempt_is_not_retried(rig):
    """第一次作答时被停用、又撞窗：不重答（不白调一次模型、不改卡片）、不发回答。"""
    rt, bot, http, go, conn = rig
    go(GET, ANSWER)
    calls = []
    class DisableThenOverflow(ScriptedProvider):
        def stream(self, *, system, messages, tools, timeout=None):
            calls.append(1)
            store.update_bot(conn, rt.base, bot.id, enabled=False, actor="t")
            raise ProviderError("maximum context length is 8192")
            yield
    rt.provider = DisableThenOverflow(); rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_2", "追问"))
    assert len(calls) == 1, "没有重答"
    rest = http.sent()[2:]
    assert [s["via"] for s in rest] == ["send", "patch"], "占位卡之后只有一次更新：换成「已中止」，没有「正在重答」，也没有回答"
    assert "这次回答已中止" in cards.texts(rest[-1]["content"]) and "正在按新会话重答" not in cards.texts(rest[-1]["content"])
    assert not rt.sessions.has_history(key(bot.id, "ou_alice"))
    assert rt.limiter.admit(bot.id, "ou_alice") is None

def test_a_role_change_between_building_the_scope_and_begin_is_picked_up(rig, monkeypatch):
    """Viewer 在发占位卡之前造的，begin 在占位卡发出之后：这中间改了角色，提问用的得是 begin 之后重读出来的范围。"""
    rt, bot, http, go, conn = rig
    real = rt.sessions.begin
    def begin(k, *, budget):
        _narrow_role(rt, bot, conn)
        return real(k, budget=budget)
    monkeypatch.setattr(rt.sessions, "begin", begin)
    last = cards.texts(go(GET, ANSWER)[-1]["content"])
    assert "有 1 处引用没能对上本次检索" in last and "出处" not in last

def test_no_scope_found_after_begin_ends_with_the_failed_card_and_no_model_call(rig, monkeypatch):
    rt, bot, http, go, conn = rig
    real = rt.sessions.begin
    def begin(k, *, budget):
        conn.execute("DELETE FROM role WHERE name = 'support'")           # 占位卡之后、begin 之前：角色没了
        return real(k, budget=budget)
    monkeypatch.setattr(rt.sessions, "begin", begin)
    out = go(GET, ANSWER)
    assert [s["via"] for s in out] == ["send", "patch"] and "这次没答上来，稍后再试" in cards.texts(out[-1]["content"])
    assert rt.provider.calls == 0 and not rt.sessions.has_history(key(bot.id, "ou_alice"))
    assert rt.limiter.admit(bot.id, "ou_alice") is None

def test_a_bot_disabled_before_the_first_model_call_sends_nothing_more(rig, monkeypatch):
    rt, bot, http, go, conn = rig
    real = rt.sessions.begin
    def begin(k, *, budget):
        store.update_bot(conn, rt.base, bot.id, enabled=False, actor="t")
        return real(k, budget=budget)
    monkeypatch.setattr(rt.sessions, "begin", begin)
    out = go(GET, ANSWER)
    assert [s["via"] for s in out] == ["send", "patch"], "占位卡换成「已中止」"
    assert "这次回答已中止" in cards.texts(out[-1]["content"]) and "客户表有三个字段" not in cards.texts(out[-1]["content"])
    assert rt.provider.calls == 0, "停用了就不调模型"

def test_notes_for_idle_expiry_and_trimmed_rounds(rig, monkeypatch):
    rt, bot, http, go, conn = rig
    now = [0.0]; rt.sessions = sessions.SessionStore(clock=lambda: now[0])
    go(GET, ANSWER); now[0] = 1801.0
    assert cards.expired_note(30) in cards.texts(go(GET, ANSWER, mid="om_2")[-1]["content"])
    monkeypatch.setattr(sessions, "text_budget", lambda settings: 20)
    assert cards.NOTES["trimmed"] not in cards.texts(go(text_turn("好"), mid="om_3")[-1]["content"]), "只有一轮：留着，不提示"
    last = go(text_turn("好"), mid="om_4")[-1]["content"]
    assert cards.NOTES["trimmed"] in cards.texts(last) and cards.color(last) == "blue", "两轮超了预算：最早的一轮被丢；丢轮不是降级"

def test_lark_failures_never_kill_the_worker(rig):
    """Review Focus 2：更新不了就另发；连另发都不行就认了，下一问照常。"""
    rt, bot, http, go, conn = rig
    http.fail("/im/v1/messages/", 230001, times=1)                     # 带尾斜杠 = 更新那一条（PATCH）：失败一次
    out = go(GET, ANSWER)
    assert [s["via"] for s in out] == ["send", "send"] and out[-1]["uuid"] == cards.reply_uuid(bot.app_id, "om_1", "ans")
    http.fail("/im/v1/messages", 230013, times=99)                     # 这个人不在可用范围：占位卡都发不出去
    go(ANSWER, mid="om_2")                                             # 不抛
    assert rt.provider.calls == 0, "占位卡发不出去就不调模型"
    http.heal()
    assert "客户表" in cards.texts(go(GET, ANSWER, mid="om_3")[-1]["content"])

def test_an_answer_that_cannot_be_delivered_is_not_remembered_and_the_person_is_free_again(rig):
    """回答连另发都送不出去：这一问算出错、不重试；用户没看到的回答不能进会话；在途归还。"""
    rt, bot, http, go, conn = rig
    class Lost(ScriptedProvider):
        def stream(self, **kw):
            http.fail("/im/v1/messages", 230013, times=99)             # 占位卡已经出去了，之后更新、另发都失败
            yield from text_turn("答了但送不到")
    rt.provider = Lost(); rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_1", Q))
    assert [s["via"] for s in http.sent()] == ["send"], "只有占位卡"
    assert not rt.sessions.has_history(key(bot.id, "ou_alice"))
    assert rt.limiter.admit(bot.id, "ou_alice") is None

def test_a_bot_disabled_mid_answer_sends_nothing_more(rig):
    """Review Focus 4。"""
    rt, bot, http, go, conn = rig
    class Slow(ScriptedProvider):
        def stream(self, **kw):
            store.update_bot(conn, rt.base, bot.id, enabled=False, actor="t")
            yield from text_turn("答了也不该发")
    rt.provider = Slow(); rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_1", Q))
    out = http.sent()
    assert [s["via"] for s in out] == ["send", "patch"], "占位卡换成「已中止」，回答不发"
    assert "这次回答已中止" in cards.texts(out[-1]["content"]) and "答了也不该发" not in cards.texts(out[-1]["content"])
    assert rt.limiter.admit(bot.id, "ou_alice") is None

def test_any_other_exception_becomes_the_failed_card(rig, monkeypatch, caplog):
    rt, bot, http, go, conn = rig
    monkeypatch.setattr(answer, "ask", lambda *a, **k: (_ for _ in ()).throw(RuntimeError(f"炸了 {Q}")))
    assert "这次没答上来，稍后再试" in cards.texts(go(ANSWER)[-1]["content"]) and "QSENTINEL" not in caplog.text
    assert rt.limiter.admit(bot.id, "ou_alice") is None, "出了意外也要还在途"

def test_a_group_question_is_replied_under_the_message_and_keyed_by_the_group(rig):
    rt, bot, http, go, conn = rig
    store.update_bot(conn, rt.base, bot.id, group_enabled=True, actor="t")      # 群里的一问要过两道闸（任务 15）：开着群聊、这个群已开通
    store.note_pending_chat(conn, bot.id, "oc_g1", asked_by="ou_alice"); store.allow_chat(conn, bot.id, "oc_g1", actor="t")
    rt.provider = ScriptedProvider(GET, ANSWER); rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_g1", "group", "om_g1", Q))
    first, second = http.sent()
    assert (first["via"], first["to"], second["via"]) == ("reply", "om_g1", "patch")
    assert rt.sessions.has_history(key(bot.id, "ou_alice", "oc_g1")) and not rt.sessions.has_history(key(bot.id, "ou_alice"))
    assert "本群所有成员可见" in cards.texts(second["content"]) and "所有群成员都看得到" in rt.provider.seen[0]["system"]

def test_ask_builds_the_model_from_the_effective_settings_without_retries(rig, monkeypatch):
    """没注入 provider：按 settings.llm 造，SDK 重试关掉（90 秒的一问不能被重试拖成近三倍）。"""
    rt, bot, http, go, conn = rig
    seen = {}
    def fake(settings, **kw):
        seen.update(kw); return ScriptedProvider(ANSWER)
    monkeypatch.setattr(answer, "provider_for", fake)
    out = answer.ask(conn, rt.base, bot, store.viewer_for(conn, bot), text=Q, history=[], open_id="ou_alice")
    assert seen == {"max_retries": 0} and out.answered and out.stop == "end_turn"

def test_ask_without_a_usable_model_degrades_instead_of_raising(rig, monkeypatch):
    rt, bot, http, go, conn = rig
    out = answer.ask(conn, dataclasses.replace(rt.base, llm=None), bot, store.viewer_for(conn, bot), text=Q, history=[], open_id="x")
    assert out.fallback == "provider" and not out.answered and out.status == "出错"
    def boom(settings, **kw): raise ProviderError("不认识的接入方式")
    monkeypatch.setattr(answer, "provider_for", boom)
    assert answer.ask(conn, rt.base, bot, store.viewer_for(conn, bot), text=Q, history=[], open_id="x").fallback == "provider"

def test_outcome_collects_tools_pointers_docs_and_dirs(rig):
    rt, bot, http, go, conn = rig
    provider = ScriptedProvider(GET, tool_turn("get_doc", {"basename": DOC}), ANSWER)
    out = answer.ask(conn, rt.base, bot, store.viewer_for(conn, bot), text=Q, history=[], open_id="ou_alice", provider=provider)
    assert out.tools == ["get_doc"] and len(out.pointers) == 2 and out.pointers[0] == {"role": "tool", "tool": "get_doc", "args": {"basename": DOC}}
    assert out.docs == [DOC] and out.dirs == ["program/databases"] and out.steps == 2
    assert out.answered and out.status == "成功" and "QSENTINEL" not in repr(out) and "客户表" not in repr(out)

def asked(rig, *turns):
    """直接跑 ``ask``，收下观察者每次拿到的正文；顺带断言它一直是前一次的延续（流式卡片靠这个接着打字）。"""
    rt, bot, http, go, conn = rig
    seen = []
    out = answer.ask(conn, rt.base, bot, store.viewer_for(conn, bot), text=Q, history=[], open_id="ou_alice",
                     provider=ScriptedProvider(*turns), on_event=lambda event, text: seen.append(text) is None)
    assert all(later.startswith(earlier) for earlier, later in zip(seen, seen[1:], strict=False)), "只往后接，不改已有的字"
    return out, seen

def test_text_from_different_model_turns_is_separated_by_a_blank_line(rig):
    out, seen = asked(rig, [TextDelta("我先查一下。"), *GET], text_turn("结论：甲。"))
    assert out.text == "我先查一下。\n\n结论：甲。" and seen[-1] == out.text

@pytest.mark.parametrize("turns,expected", [
    ((GET, text_turn("结论：甲。")), "结论：甲。"),                                                   # 工具之前没有文字
    (([TextDelta("我先查一下。"), *GET], tool_turn("search_kb", {"query": "crm"}), text_turn("结论：甲。")),
     "我先查一下。\n\n结论：甲。"),                                                                    # 连着两个工具：只补一次
    (([TextDelta("我先查一下。\n\n"), *GET], text_turn("结论：甲。")), "我先查一下。\n\n结论：甲。"),  # 已经是空行：不再补
    (([TextDelta("我先查一下。\n"), *GET], text_turn("结论：甲。")), "我先查一下。\n\n结论：甲。"),    # 已有一个换行：只补一个
    (([TextDelta("我先查一下。"), *GET],), "我先查一下。"),                                           # 工具之后没有文字：不补
], ids=["nothing-before", "two-tools", "blank-line-already", "one-newline-already", "nothing-after"])
def test_no_blank_line_is_added_without_text_on_both_sides_of_a_tool(rig, turns, expected):
    out, seen = asked(rig, *turns)
    assert out.text == expected and seen[-1] == expected, "观察者拿到的正文（没 strip）也没有多出来的空行"

def test_say_sends_text_to_the_chat_or_the_person_and_never_raises(rig):
    from canon.larkbot.dispatch import Say
    rt, bot, http, go, conn = rig
    answer.run_say(rt, Say(bot.id, "rate", chat_id="oc_p2p_ou_alice"))
    answer.run_say(rt, Say(bot.id, "new_session", open_id="ou_alice"))
    answer.run_say(rt, Say(bot.id, "busy", chat_id="oc_g1", reply_to="om_g1"))
    answer.run_say(rt, Say(bot.id, "no_such_hint", chat_id="oc_p2p_ou_alice"))   # 不认识的提示：不发
    sent = http.sent()
    assert [(s["via"], s["to"], s["msg_type"]) for s in sent] == [
        ("send", "oc_p2p_ou_alice", "text"), ("send", "ou_alice", "text"), ("reply", "om_g1", "text")]
    assert [s["content"]["text"] for s in sent] == [cards.HINTS["rate"], cards.HINTS["new_session"], cards.HINTS["busy"]]
    assert all(len(s["uuid"]) == 40 for s in sent)
    http.fail("/im/v1/messages", 230013, times=99)
    answer.run_say(rt, Say(bot.id, "rate", chat_id="oc_p2p_ou_alice"))            # 发不出去：不抛
    store.update_bot(conn, rt.base, bot.id, enabled=False, actor="t"); rt.load(); http.heal()
    answer.run_say(rt, Say(bot.id, "rate", chat_id="oc_p2p_ou_alice"))            # 停用了：不发
    assert len(http.sent()) == 3

def test_the_worker_threads_drain_the_queue_end_to_end(rig):
    rt, bot, http, go, conn = rig
    def refuse(url, **kw):                              # 长连接永远连不上：这条测试只看 worker
        raise ConnectionRefusedError()
    rt._connect = refuse
    rt.provider = ScriptedProvider(ANSWER)
    rt.start()
    try:
        names = {t.name for t in threading.enumerate()}
        assert {f"larkbot-ask-{n}" for n in range(1, 5)} | {"larkbot-say", "larkbot-loop"} <= names
        assert rt.handler(bot.id, message_event()) is None        # 分流只入队，不等模型
        wait_until(lambda: len(http.sent()) >= 2, what="占位卡与回答卡")
        first, second = http.sent()[:2]
        assert (first["via"], second["via"]) == ("send", "patch") and "客户表有三个字段" in cards.texts(second["content"])
        wait_until(lambda: rt.limiter.admit(bot.id, "ou_alice") is None, what="在途归还")      # 放行了就等于已还
        rt.limiter.leave(bot.id, "ou_alice")
        rt.dispatcher.handle(bot.id, message_event("新会话", message_id="om_2"))              # 回一句走另一条线程
        wait_until(lambda: len(http.sent()) >= 3, what="「已开始新会话」")
        assert http.sent()[2]["content"] == {"text": cards.HINTS["new_session"]}
    finally:
        rt.stop()
    assert [t.name for t in threading.enumerate() if t.name.startswith("larkbot-")] == []
    rt.start(); rt.stop()                                         # 停了还能再起、再停，不留线程
    assert [t.name for t in threading.enumerate() if t.name.startswith("larkbot-")] == []

# ── 终审 F8：答的这一阵子机器人被收窄了角色，旧范围的回答不送出 ──────────────

class Narrowing(ScriptedProvider):
    """模型一开口，管理员把机器人的角色改成 roles（答的这一阵子）；``"delete-dev"`` = 绕过接口把 dev 角色行删了。"""
    def __init__(self, conn, rt, bot, roles, *turns):
        super().__init__(*turns); self._hook = (conn, rt, bot, roles)
    def stream(self, *, system, messages, tools, timeout=None):
        conn, rt, bot, roles = self._hook
        if roles == "delete-dev": conn.execute("DELETE FROM role WHERE name = 'dev'")
        else: store.update_bot(conn, rt.base, bot.id, roles=roles, actor="t")
        yield from super().stream(system=system, messages=messages, tools=tools, timeout=timeout)

def start_with(rt, bot, conn, roles):
    ensure_role(conn, "dev", ["services"]); store.update_bot(conn, rt.base, bot.id, roles=roles, actor="t"); rt.load()

def ask_with(rt, bot, provider, mid="om_1"):
    rt.provider = provider; rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", mid, Q))

@pytest.mark.parametrize("narrowed", [["support"], ["dev"], "delete-dev"])
def test_a_bot_narrowed_while_answering_does_not_deliver_the_old_scope_answer(rig, narrowed):
    rt, bot, http, go, conn = rig
    start_with(rt, bot, conn, ["support", "dev"])
    ask_with(rt, bot, Narrowing(conn, rt, bot, narrowed, GET, ANSWER))
    first, last = http.sent()
    assert last["via"] == "patch" and last["id"] == first["id"], "占位卡原地换成说明，不另发"
    blob = cards.texts(last["content"])
    assert cards.NOTES["changed"] == "机器人的配置变了，请重新提问" and cards.NOTES["changed"] in blob
    assert "客户表有三个字段" not in blob and DOC not in blob
    assert cards.color(last["content"]) == "orange" and cards.actions(last["content"]) == []
    assert not rt.sessions.has_history(key(bot.id, "ou_alice")), "旧范围的回答不进会话"
    assert [tuple(r) for r in conn.execute("SELECT what, status, n FROM bot_usage_daily")] == [("提问", "出错", 1)]
    assert rt.limiter.admit(bot.id, "ou_alice") is None, "在途已归还"

@pytest.mark.parametrize("start,changed", [(["support"], ["support", "dev"]), (["support", "dev"], ["dev", "support"])])
def test_a_bot_whose_roles_only_widened_or_reordered_still_delivers(rig, start, changed):
    """只变宽（或只是换了顺序）不拦：作答时用的角色现在都还在。"""
    rt, bot, http, go, conn = rig
    start_with(rt, bot, conn, start)
    ask_with(rt, bot, Narrowing(conn, rt, bot, changed, GET, ANSWER))
    assert "客户表有三个字段" in cards.texts(http.sent()[-1]["content"]) and rt.sessions.has_history(key(bot.id, "ou_alice"))

# ── 终审 F9：问答在途时说「新会话」，正在答的这一轮不进新会话 ──────────────

def test_saying_new_session_while_an_answer_is_in_flight_keeps_that_round_out_of_the_new_session(rig):
    rt, bot, http, go, conn = rig
    class Interrupted(ScriptedProvider):
        def stream(self, *, system, messages, tools, timeout=None):
            rt.dispatcher.handle(bot.id, message_event("新会话", message_id="om_new"))       # 她在这一问还没答完时发了「新会话」
            yield from super().stream(system=system, messages=messages, tools=tools, timeout=timeout)
    rt.provider = Interrupted(GET, ANSWER); rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_1", Q))
    assert "客户表有三个字段" in cards.texts(http.sent()[-1]["content"]), "这一问照常答给她"
    assert [s.hint for s in (rt.says.get_nowait() for _ in range(rt.says.qsize()))] == ["new_session"]
    assert not rt.sessions.has_history(key(bot.id, "ou_alice")), "但它不能成为新会话的第一轮"
    go(text_turn("嗯"), text="一个新的问题", mid="om_2")
    assert [m.content for m in rt.provider.seen[0]["messages"] if m.role == "user"] == ["一个新的问题"], "下一问不带旧问题当上文"
    assert rt.sessions.has_history(key(bot.id, "ou_alice"))

def test_saying_new_session_during_the_first_attempt_also_keeps_the_re_answer_out_of_the_new_session(rig):
    """F9 残留：第一次作答期间说了「新会话」、随后撞窗重答——重答出来的这一轮同样不能成为新会话的第一轮。"""
    rt, bot, http, go, conn = rig
    go(GET, ANSWER)
    class Retry(ScriptedProvider):
        def stream(self, *, system, messages, tools, timeout=None):
            if len([m for m in messages if m.role == "user"]) > 1:                      # 第一次作答（带着上文）
                rt.dispatcher.handle(bot.id, message_event("新会话", message_id="om_new"))
                raise ProviderError("maximum context length is 8192")
            yield from text_turn("重答好了")
    rt.provider = Retry(); rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_2", "追问"))
    assert "重答好了" in cards.texts(http.sent()[-1]["content"]), "这一问照常答给她"
    assert not rt.sessions.has_history(key(bot.id, "ou_alice")), "但重答出来的也不能成为新会话的第一轮"

# ── 步数上限从设置来：每一问现取叠加后的设置，改了不用重启 ──────────────

class Looping(ScriptedProvider):
    """每一轮都调一次工具、永不收尾（照 test_chat_options::test_max_steps_can_be_lowered_per_run 那种）。"""
    def stream(self, *, system, messages, tools, timeout=None):
        self.calls += 1
        yield from tool_turn("get_index", {})

def test_the_step_limit_comes_from_the_settings(rig):
    rt, bot, http, go, conn = rig
    looping = Looping()
    out = answer.ask(conn, dataclasses.replace(rt.base, lark_bot_max_steps=2), bot, store.viewer_for(conn, bot),
                     text=Q, history=[], open_id="x", provider=looping)
    assert out.fallback == "max_steps" and out.stop == "max_steps" and out.steps == 2, "执行了 2 步工具，以「检索步数用尽」降级"
    assert looping.calls == 3, "chat.run 的口径：第 3 次问模型时它还要调工具、超了上限——这一轮的工具不再执行，就此收场"
    assert not hasattr(answer, "MAX_STEPS")

def test_a_saved_step_limit_applies_from_the_next_question(rig):
    rt, bot, http, go, conn = rig
    save_bots(conn, rt.base, max_steps=1)              # 同一个 Runtime、不重启：后台存了步数上限
    last = cards.texts(go(GET, GET, ANSWER)[-1]["content"])
    assert "检索步数用尽" in last and "客户表有三个字段" not in last
    save_bots(conn, rt.base, max_steps=16)
    last = cards.texts(go(GET, GET, ANSWER, mid="om_2")[-1]["content"])
    assert "客户表有三个字段" in last and "检索步数用尽" not in last

# ── 机器人各自的帮助文案、闲置时长、补充提示词 ──────────────
def test_expired_note_uses_bot_idle(rig):
    """闲置 120 分钟的机器人：运行时的会话仓按它自己的时长算过期，回答卡顶上说的也是它的时长。"""
    rt, bot, http, go, conn = rig
    store.update_bot(conn, rt.base, bot.id, idle_minutes=120, actor="t"); rt.load()
    now = [0.0]; rt.sessions._clock = lambda: now[0]          # 运行时自己的会话仓（接着它的 idle_of），只换钟
    go(GET, ANSWER); now[0] = 1801.0                           # 超过默认的 30 分钟，没超过它的 2 小时
    assert "已按新会话处理" not in cards.texts(go(GET, ANSWER, mid="om_2")[-1]["content"])
    now[0] = 1801.0 + 7201.0
    note = "距上次提问已超过 2 小时，已按新会话处理"
    assert cards.expired_note(120) == note and note in cards.texts(go(GET, ANSWER, mid="om_3")[-1]["content"])

def test_the_runtime_session_store_follows_each_bots_idle_minutes_and_never_raises(rig, monkeypatch):
    rt, bot, http, go, conn = rig
    assert rt.sessions._idle_for(bot.id) == 1800.0
    store.update_bot(conn, rt.base, bot.id, idle_minutes=5, actor="t"); rt.load()
    assert rt.sessions._idle_for(bot.id) == 300.0
    store.update_bot(conn, rt.base, bot.id, idle_minutes=10080, actor="t"); rt.load()
    assert rt.sessions._idle_for(bot.id) == 10080 * 60.0
    assert rt.sessions._idle_for(99999) == sessions.IDLE_SECONDS, "快照里没有这个机器人：用默认"
    def broken(bot_id):
        raise RuntimeError("快照读不了")
    monkeypatch.setattr(rt, "bot", broken)
    assert rt.sessions._idle_for(bot.id) == sessions.IDLE_SECONDS, "idle_of 在会话仓的锁里调：不许抛"

def test_help_command_replies_per_bot_text(rig):
    rt, bot, http, go, conn = rig
    other = make_bot(conn, rt.base, "二号", app_id="cli_test0002", help_text="请直接提问", keep_context=True, idle_minutes=120)
    rt.load()
    for each, mid in ((bot, "om_h1"), (other, "om_h2")):
        rt.dispatcher.handle(each.id, message_event("帮助", message_id=mid))
    while not rt.says.empty():
        answer.run_say(rt, rt.says.get_nowait())
    first, second = [s["content"]["text"] for s in http.sent()]
    assert first == cards.usage_text(bot) and first.startswith(cards.USAGE_BODY) and "闲置 30 分钟或服务重启后清空" in first
    assert second == ("请直接提问\n\n对话上下文会加密保存，闲置 2 小时后删除，服务重启也能接着聊；"
                      "另外记录使用次数与你的 Lark 姓名。")
    assert "usage" not in cards.HINTS and all(s["msg_type"] == "text" for s in http.sent())

def test_answer_passes_extra_prompt(rig):
    rt, bot, http, go, conn = rig
    go(ANSWER)
    assert "管理员给这个机器人的补充要求" not in rt.provider.seen[0]["system"]
    store.update_bot(conn, rt.base, bot.id, extra_prompt="  每个回答最后加一句「以上」  ", actor="t"); rt.load()
    go(ANSWER, mid="om_2")
    system = rt.provider.seen[0]["system"]
    assert system.endswith("\n## 管理员给这个机器人的补充要求\n\n每个回答最后加一句「以上」\n\n以上补充要求和前面的规则冲突时，以前面的规则为准。\n")
    assert "你是「客服助手」" in system

def test_the_expired_note_still_shows_after_the_periodic_sweep_dropped_the_session(rig):
    """运行时每 10 分钟 sweep 一次：会话已经被丢掉了，回来的下一问卡片上仍说一次「已按新会话处理」，再下一问不说。"""
    rt, bot, http, go, conn = rig
    now = [0.0]; rt.sessions._clock = lambda: now[0]
    go(GET, ANSWER); now[0] = 1801.0
    assert rt.sessions.sweep() == 1 and len(rt.sessions) == 0
    note = cards.expired_note(30)
    assert note in cards.texts(go(GET, ANSWER, mid="om_2")[-1]["content"])
    assert note not in cards.texts(go(GET, ANSWER, mid="om_3")[-1]["content"]), "只说一次"
