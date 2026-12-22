"""后台压缩（任务 6）：调模型把会话较早的几轮写成摘要；答完会话快满了自动排一个，手动的回一句。"""

import dataclasses, logging, threading, pytest
from conftest import ScriptedProvider, _kb_copy, text_turn, tool_turn
from larkbot_helpers import LLM, Q, FakeLarkHttp, base, ensure_role, make_bot, wait_until
from canon.agent.llm.base import ProviderError, Stop, TextDelta
from canon.larkbot import answer, cards, compact, sessions, store
from canon.larkbot.dispatch import Ask, Compact, Say
from canon.larkbot.runtime import Runtime
from canon.larkbot.sessions import SUMMARY_LEAD, Fold, Memo, key

DOC = "crm-库表结构"
GET = tool_turn("get_doc", {"basename": DOC})
ANSWER = text_turn(f"客户表有三个字段 [[{DOC}]]")
PTR = {"role": "tool", "tool": "get_doc", "args": {"basename": DOC}}
SUMMARY = "【在聊什么】客户表"

@pytest.fixture
def rig(indexed_mini, mini_kb, tmp_path):
    """同 test_larkbot_answer 的 rig，只是模型窗口配成 8192 + 400：会话文字的预算（``sessions.text_budget``）是 100。"""
    conn, _ = indexed_mini
    b = base(tmp_path, kb_root=_kb_copy(tmp_path, mini_kb), llm=dataclasses.replace(LLM, context_tokens=8192 + 400))
    ensure_role(conn, "support", ["program"]); bot = make_bot(conn, b)
    http = FakeLarkHttp(); rt = Runtime(b, request=http); rt.load()
    assert sessions.text_budget(rt.live(conn)) == 100
    def go(*turns, text=Q, mid="om_1", who="ou_alice", chat_id="", chat_type="p2p"):
        rt.provider = ScriptedProvider(*turns)
        rt.limiter.admit(bot.id, who)
        answer.run_ask(rt, Ask(bot.id, who, "on_x", chat_id or f"oc_p2p_{who}", chat_type, mid, text))
        return http.sent()
    return rt, bot, http, go, conn

@pytest.fixture
def usage_lines():
    """使用日志的每一行（``canon.usage`` 不往根 logger 传，caplog 收不到；同 test_larkbot_records）。"""
    got: list[str] = []
    class Grab(logging.Handler):
        def emit(self, record): got.append(record.getMessage())
    handler, logger = Grab(), logging.getLogger("canon.usage")
    logger.addHandler(handler)
    try:
        yield got
    finally:
        logger.removeHandler(handler)

def drain(q):
    return [q.get_nowait() for _ in range(q.qsize())]

def fill(rt, k, n, *, word="问", pointers=()):
    """直接往会话里提交 n 轮（不经模型）；不带指针时每轮只有几个 token。"""
    for i in range(n):
        rt.sessions.commit(k, question=f"{word}{i}", answer=f"答{i}", pointers=list(pointers), memo=Memo(f"{word}{i}", (), (), f"om_f{i}"))

def users(history):
    return [h["content"] for h in history if h["role"] == "user"]

def compactions(lines):
    return [line for line in lines if "Lark 压缩对话" in line]

# ── 交给模型的文字 ──────────────────────────────────────────────────────

def test_transcript_lists_rounds_docs_and_the_old_summary():
    long = "答" * (compact.ENTRY_MAX + 10)
    piece = Fold(7, "【在聊什么】旧的摘要", (
        ({"role": "user", "content": "客户表有哪些字段"}, {"role": "assistant", "content": ""}, PTR,
         {"role": "tool", "tool": "search_kb", "args": {"query": "客户"}}, PTR,
         {"role": "tool", "tool": "get_doc", "args": {"basename": "crm-业务与数据流转"}},
         {"role": "assistant", "content": "有三个字段"}),
        ({"role": "user", "content": "那订单表呢"}, {"role": "assistant", "content": long}),
    ))
    assert compact.transcript(piece).split("\n") == [
        "已有的摘要：", "【在聊什么】旧的摘要", "",
        "接下来的几轮对话：",
        "第 1 轮", "使用者：客户表有哪些字段", f"读过的文档：{DOC}、crm-业务与数据流转", "机器人：有三个字段",
        "第 2 轮", "使用者：那订单表呢", "机器人：" + "答" * compact.ENTRY_MAX + "…",
    ]
    stray = Fold(1, "", (({"role": "assistant", "content": "零散的一句"},), ({"role": "user", "content": "没答上"}, {"role": "assistant", "content": ""})))
    assert compact.transcript(stray).split("\n") == [
        "已有的摘要：", "（无）", "", "接下来的几轮对话：", "第 1 轮", "机器人：零散的一句", "第 2 轮", "使用者：没答上"]

def test_summarize_sends_one_user_message_no_tools_and_the_fixed_prompt():
    piece = Fold(1, "", (({"role": "user", "content": "客户表有哪些字段"}, {"role": "assistant", "content": "有三个字段"}),))
    timeouts = []
    class Timed(ScriptedProvider):
        def stream(self, *, system, messages, tools, timeout=None):
            timeouts.append(timeout)
            yield from super().stream(system=system, messages=messages, tools=tools, timeout=timeout)
    provider = Timed([TextDelta("  【在聊什么】"), TextDelta("客户表 \n"), Stop("end_turn"), TextDelta("不该读到")])
    assert compact.summarize(provider, piece) == SUMMARY
    (seen,) = provider.seen
    assert seen["system"] == compact.SYSTEM and seen["tools"] == [] and compact.DEADLINE_SECONDS == 45.0 and timeouts == [45.0]
    assert [m.role for m in seen["messages"]] == ["user"] and seen["messages"][0].content == compact.transcript(piece)
    assert compact.SYSTEM.startswith("你在替一个知识库问答机器人整理它和一位使用者的对话记录。")
    assert "  【还没解决的】使用者问了但还没得到答案的问题\n- 全文不超过 800 个字；" in compact.SYSTEM
    assert compact.SYSTEM.endswith("- 直接输出摘要，不要开场白。")
    with pytest.raises(ProviderError):
        compact.summarize(ScriptedProvider(text_turn("  \n ")), piece)

# ── 自动：答完看一眼该不该压 ──────────────────────────────────────────────

def test_an_answer_that_fills_the_session_queues_a_background_compaction(rig):
    rt, bot, http, go, conn = rig
    go(GET, ANSWER)
    assert drain(rt.asks) == [], "只有一轮：不该压"
    go(GET, ANSWER, mid="om_2")
    (job,) = drain(rt.asks)
    assert job == Compact(bot.id, "ou_alice") and job.manual is False and job.scope == ""
    assert rt.limiter.admit(bot.id, "ou_alice") is None, "在途早就还了，不用等压缩"

def test_after_compaction_the_next_question_carries_the_summary_and_says_so_once(rig):
    rt, bot, http, go, conn = rig
    go(GET, ANSWER); go(GET, ANSWER, mid="om_2")
    (job,) = drain(rt.asks)
    rt.provider = ScriptedProvider(text_turn(SUMMARY))
    compact.run_compact(rt, job)
    assert rt.provider.calls == 1
    card = go(text_turn("好"), text="再问一句", mid="om_3")[-1]["content"]
    seen = rt.provider.seen[0]
    first, ack = seen["messages"][:2]
    assert (first.role, first.content) == ("user", SUMMARY_LEAD + SUMMARY) and ack.content == sessions.SUMMARY_ACK
    assert [m.content for m in seen["messages"] if m.role == "user"][1:] == [Q, "再问一句"], "最早那一轮已经压进摘要，最近一轮原样带着"
    assert SUMMARY not in seen["system"] and "【在聊什么】" not in seen["system"], "摘要不进系统提示词"
    assert cards.NOTES["compacted"] == "对话较长，较早的几轮已压缩成摘要；发「新会话」可以重新开始"
    assert "较早的几轮已压缩成摘要" in cards.texts(card)
    assert "较早的几轮已压缩成摘要" not in cards.texts(go(text_turn("嗯"), text="又问一句", mid="om_4")[-1]["content"]), "只说一次"

def test_after_a_retry_the_footer_does_not_claim_a_compaction(rig):
    """压过之后的那一问撞窗重答：会话整个清了，页脚不能再说「已压缩成摘要」。"""
    rt, bot, http, go, conn = rig
    go(GET, ANSWER); go(GET, ANSWER, mid="om_2")
    (job,) = drain(rt.asks)
    rt.provider = ScriptedProvider(text_turn(SUMMARY)); compact.run_compact(rt, job)
    class Overflow(ScriptedProvider):
        def stream(self, *, system, messages, tools, timeout=None):
            if len([m for m in messages if m.role == "user"]) > 1:
                raise ProviderError("maximum context length is 8192")
            yield from text_turn("重答好了")
    rt.provider = Overflow(); rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_3", "追问"))
    last = cards.texts(http.sent()[-1]["content"])
    assert cards.NOTES["overflow_retried"] in last and "重答好了" in last
    assert cards.NOTES["compacted"] not in last

# ── 压缩任务本身 ──────────────────────────────────────────────────────

def test_a_failed_compaction_leaves_the_session_alone(rig, caplog, usage_lines):
    rt, bot, http, go, conn = rig
    k = key(bot.id, "ou_alice")
    go(GET, ANSWER); go(GET, ANSWER, mid="om_2")
    (job,) = drain(rt.asks)
    caplog.set_level(logging.DEBUG)
    rt.provider = ScriptedProvider(explode=f"网关炸了 {Q}")
    compact.run_compact(rt, job)
    assert rt.provider.calls == 1
    assert rt.sessions.due(k, budget=100), "放回去了：还是该压，下次还能再压"
    history = rt.sessions.begin(k, budget=10**9)[0]
    assert users(history) == [Q, Q] and not any(h["content"].startswith(SUMMARY_LEAD) for h in history if h["role"] == "user")
    (line,) = compactions(usage_lines)
    assert line.startswith("bot:客服助手 - Lark 压缩对话 出错") and "轮数=1" in line and "lark=ou_alice" in line
    assert [tuple(r) for r in conn.execute("SELECT what FROM bot_usage_daily")] == [("提问",)], "压缩不记进每天的用量"
    blob = caplog.text + "\n".join(usage_lines)
    assert "QSENTINEL" not in blob and "网关炸了" not in blob and "客户表" not in blob

def test_summary_is_dropped_when_the_bot_changes_mid_compaction(rig, usage_lines):
    rt, bot, http, go, conn = rig
    go(GET, ANSWER); go(GET, ANSWER, mid="om_2")
    (job,) = drain(rt.asks)
    class Changing(ScriptedProvider):
        def stream(self, *, system, messages, tools, timeout=None):
            rt.sessions.clear_bot(bot.id)                 # 写摘要的这一阵子：机器人被改了（停用 / 换角色都会走到这里）
            yield from super().stream(system=system, messages=messages, tools=tools, timeout=timeout)
    rt.provider = Changing(text_turn(SUMMARY))
    compact.run_compact(rt, job)
    assert "压缩对话 出错" in compactions(usage_lines)[0], "写回被拒"
    go(text_turn("好"), text="再问一句", mid="om_3")
    assert [m.content for m in rt.provider.seen[0]["messages"] if m.role == "user"] == ["再问一句"], "旧摘要没有写进新会话"

def test_a_stale_background_job_does_not_compact_a_session_that_is_no_longer_due(rig, usage_lines):
    rt, bot, http, go, conn = rig
    k = key(bot.id, "ou_alice")
    fill(rt, k, 7)                                        # 7 轮、每轮几个 token：不 due（自动 take 自己却会压掉最早一轮）
    assert not rt.sessions.due(k, budget=100)
    rt.provider = ScriptedProvider(text_turn(SUMMARY))
    compact.run_compact(rt, Compact(bot.id, "ou_alice"))
    assert rt.provider.calls == 0 and compactions(usage_lines) == []
    history = rt.sessions.begin(k, budget=10**9)[0]
    assert users(history) == [f"问{i}" for i in range(7)]
    assert drain(rt.says) == [], "自动的不出声"

def test_manual_compaction_replies(rig, usage_lines):
    rt, bot, http, go, conn = rig
    k = key(bot.id, "ou_alice")
    job = Compact(bot.id, "ou_alice", manual=True, chat_id="oc_p2p_ou_alice")
    said = lambda: drain(rt.says)
    reply = lambda hint: [Say(bot.id, hint, chat_id="oc_p2p_ou_alice", open_id="ou_alice")]
    fill(rt, k, 2)
    rt.provider = ScriptedProvider(text_turn(SUMMARY))
    compact.run_compact(rt, job)
    assert said() == reply("compacted") and cards.HINTS["compacted"] == "已把之前的对话压缩成摘要，最近一轮原样保留"
    assert users(rt.sessions.begin(k, budget=10**9)[0]) == [SUMMARY_LEAD + SUMMARY, "问1"]
    rt.provider = ScriptedProvider(text_turn("不该调"))
    compact.run_compact(rt, job)                          # 只剩一轮
    assert said() == reply("compact_none") and rt.provider.calls == 0 and cards.HINTS["compact_none"] == "现在不用压缩：对话还很短，或者刚压缩过"
    fill(rt, k, 2, word="又")
    rt.provider = ScriptedProvider(explode="炸了")
    compact.run_compact(rt, job)
    assert said() == reply("compact_failed") and cards.HINTS["compact_failed"] == "这次没压缩成，对话照旧"
    rt.base = dataclasses.replace(rt.base, llm=None); rt.provider = None
    compact.run_compact(rt, job)                          # 没配模型：按失败算
    assert said() == reply("compact_failed")
    assert [line.split()[4] for line in compactions(usage_lines)] == ["成功", "出错", "出错"], "没调模型的（太短）不记"
    assert users(rt.sessions.begin(k, budget=10**9)[0]) == [SUMMARY_LEAD + SUMMARY, "问1", "又0", "又1"], "失败的都放回去了"

def test_without_an_injected_model_it_builds_one_without_retries(rig, monkeypatch):
    rt, bot, http, go, conn = rig
    seen = {}
    def fake(settings, **kw):
        seen.update(kw); return ScriptedProvider(text_turn(SUMMARY))
    monkeypatch.setattr(compact, "provider_for", fake)
    fill(rt, key(bot.id, "ou_alice"), 2); rt.provider = None
    compact.run_compact(rt, Compact(bot.id, "ou_alice", manual=True))
    assert seen == {"max_retries": 0} and [s.hint for s in drain(rt.says)] == ["compacted"]

def test_a_disabled_or_missing_bot_does_nothing(rig):
    rt, bot, http, go, conn = rig
    fill(rt, key(bot.id, "ou_alice"), 2)
    rt.provider = ScriptedProvider(text_turn(SUMMARY))
    compact.run_compact(rt, Compact(bot.id + 99, "ou_alice", manual=True))
    store.update_bot(conn, rt.base, bot.id, enabled=False, actor="t"); rt.load()
    compact.run_compact(rt, Compact(bot.id, "ou_alice", manual=True))
    assert rt.provider.calls == 0 and drain(rt.says) == []

def test_group_scope_compacts_only_the_group_session(rig):
    rt, bot, http, go, conn = rig
    p2p, grp = key(bot.id, "ou_alice"), key(bot.id, "ou_alice", "oc_g1")
    store.update_bot(conn, rt.base, bot.id, group_enabled=True, actor="t")
    store.note_pending_chat(conn, bot.id, "oc_g1", asked_by="ou_alice"); store.allow_chat(conn, bot.id, "oc_g1", actor="t")
    go(GET, ANSWER, mid="om_g1", chat_id="oc_g1", chat_type="group"); go(GET, ANSWER, mid="om_g2", chat_id="oc_g1", chat_type="group")
    assert drain(rt.asks) == [Compact(bot.id, "ou_alice", scope="oc_g1")], "群里的会话按群排"
    fill(rt, p2p, 3)
    rt.provider = ScriptedProvider(text_turn(SUMMARY))
    compact.run_compact(rt, Compact(bot.id, "ou_alice", scope="oc_g1", manual=True, chat_id="oc_g1", reply_to="om_g3"))
    assert drain(rt.says) == [Say(bot.id, "compacted", chat_id="oc_g1", open_id="ou_alice", reply_to="om_g3")]
    assert users(rt.sessions.begin(grp, budget=10**9)[0]) == [SUMMARY_LEAD + SUMMARY, Q]
    assert users(rt.sessions.begin(p2p, budget=10**9)[0]) == ["问0", "问1", "问2"], "她的私聊会话没动"

def test_the_ask_worker_runs_compaction_jobs(rig):
    rt, bot, http, go, conn = rig
    k = key(bot.id, "ou_alice")
    fill(rt, k, 3)
    assert rt.limiter.admit(bot.id, "ou_alice") is None              # 她有一问在途
    rt.provider = ScriptedProvider(text_turn(SUMMARY))
    stop = threading.Event(); worker = threading.Thread(target=rt._ask_worker, args=(stop,), daemon=True); worker.start()
    try:
        rt.asks.put_nowait(Compact(bot.id, "ou_alice", manual=True, chat_id="oc_p2p_ou_alice"))
        wait_until(lambda: rt.says.qsize() == 1, what="压缩做完、回一句")
    finally:
        stop.set(); worker.join(3)
    assert [s.hint for s in drain(rt.says)] == ["compacted"]
    assert users(rt.sessions.begin(k, budget=10**9)[0]) == [SUMMARY_LEAD + SUMMARY, "问2"]
    assert rt.limiter.admit(bot.id, "ou_alice") == "busy", "压缩不经过限流器：没占在途，也不还她那一问的在途"

def test_no_conversation_text_in_logs(rig, caplog, usage_lines):
    rt, bot, http, go, conn = rig
    caplog.set_level(logging.DEBUG)
    k = key(bot.id, "ou_alice")
    fill(rt, k, 3, word="QSENTINEL7781")
    rt.provider = ScriptedProvider(text_turn("【在聊什么】SSENTINEL5521"))
    compact.run_compact(rt, Compact(bot.id, "ou_alice", manual=True))
    fill(rt, k, 2, word="QSENTINEL7781又")
    rt.provider = ScriptedProvider(explode="上游报错 ESENTINEL3310 QSENTINEL7781")
    compact.run_compact(rt, Compact(bot.id, "ou_alice", manual=True))
    assert [line.split()[4] for line in compactions(usage_lines)] == ["成功", "出错"]
    assert "ProviderError" in caplog.text, "失败只记异常的类型名"
    blob = caplog.text + "\n".join(usage_lines)
    assert "QSENTINEL" not in blob and "SSENTINEL" not in blob and "ESENTINEL" not in blob
