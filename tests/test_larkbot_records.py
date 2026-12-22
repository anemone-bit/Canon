import dataclasses, datetime, json, logging, threading, pytest
from conftest import ScriptedProvider, text_turn, tool_turn
from larkbot_helpers import Q, wait_until
import test_larkbot_answer
from test_larkbot_answer import DOC, GET, ANSWER
from canon.agent.llm.base import ProviderError, Stop
from canon.core import audit, gap_log, usage_stats
from canon.larkbot import answer, cards, store
from canon.larkbot.api import BotClient
from canon.larkbot.dispatch import Ask, FillNames

rig = test_larkbot_answer.rig                         # 夹具：同一个对象换个绑定，pytest 照样按它的名字找到；不用 import rig（用例的参数会被 F811 当成重定义）
SAID = text_turn(f"ASENTINEL4410 见 [[{DOC}]]")       # 回答也带特征串

def dump(conn) -> str:
    """全库每张表的每一行。"""
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    return "\n".join(json.dumps([tuple(r) for r in conn.execute(f'SELECT * FROM "{t}"')], ensure_ascii=False, default=str) for t in tables)

@pytest.fixture
def usage_lines():
    """使用日志的每一行。canon.usage 这个 logger 设了 propagate=False，caplog（挂在根 logger 上）收不到它；
    照 tests/test_usage.py 的 lines 夹具，直接往它身上挂一个 handler。"""
    got: list[str] = []
    class Grab(logging.Handler):
        def emit(self, record): got.append(record.getMessage())
    handler, logger = Grab(), logging.getLogger("canon.usage")
    logger.addHandler(handler)
    try:
        yield got
    finally:
        logger.removeHandler(handler)

def test_one_ask_leaves_one_row_everywhere_and_the_words_nowhere(rig, caplog, usage_lines):
    rt, bot, http, go, conn = rig
    http.names["ou_alice"] = "张三"; caplog.set_level(logging.INFO)
    go(tool_turn("search_kb", {"query": "crm 客户"}), GET, SAID)        # 模型用别的词去搜
    usage_stats.flush(conn); gap_log.flush(conn)
    assert [tuple(r) for r in conn.execute("SELECT open_id, union_id, name FROM bot_user")] == [("ou_alice", "on_x", "张三")]
    assert [tuple(r) for r in conn.execute("SELECT open_id, what, status, n FROM bot_usage_daily")] == [("ou_alice", "提问", "成功", 1)]
    assert [tuple(r) for r in conn.execute("SELECT user, channel, what, status, n FROM usage_daily")] == [("bot:客服助手", "Lark", "提问", "成功", 1)]
    (a,) = conn.execute("SELECT actor, detail FROM audit WHERE action = 'agent_ask'").fetchall()
    d = json.loads(a["detail"])
    assert a["actor"] == "bot:客服助手" and (d["lark_open_id"], d["lark_name"], d["chat_type"]) == ("ou_alice", "张三", "p2p") and DOC in d["docs"]
    (line,) = [x for x in usage_lines if "Lark 提问" in x]
    assert line.startswith("bot:客服助手 - Lark 提问 成功") and "lark=ou_alice" in line and "工具=" in line
    everything = (dump(conn) + caplog.text + "\n".join(usage_lines)).lower()          # 库、别的日志、使用日志三处都搜
    assert "qsentinel" not in everything and "asentinel" not in everything

def test_a_zero_hit_search_term_is_the_only_place_the_words_may_land(rig, caplog, usage_lines):
    """D-BT27：模型把问题原样拿去搜且零命中 → 只进 kb_gap.text，那几行没有任何身份。"""
    rt, bot, http, go, conn = rig
    caplog.set_level(logging.INFO)
    go(tool_turn("search_kb", {"query": Q}), text_turn("我检索不到"))
    usage_stats.flush(conn); gap_log.flush(conn)
    gaps = conn.execute("SELECT * FROM kb_gap").fetchall()
    assert any("qsentinel" in g["text"].lower() for g in gaps) and {g["channels"] for g in gaps} == {"Lark"}
    assert not any("ou_alice" in str(v) or "客服助手" in str(v) for g in gaps for v in tuple(g))
    conn.execute("DELETE FROM kb_gap")
    assert usage_lines and "qsentinel" not in (dump(conn) + caplog.text + "\n".join(usage_lines)).lower()

def test_the_name_is_fetched_once_and_a_failure_is_not_retried(rig):
    rt, bot, http, go, conn = rig                     # http.names 是空的：取姓名被拒
    go(SAID); go(SAID, mid="om_2")
    assert tuple(conn.execute("SELECT name, name_at IS NOT NULL FROM bot_user").fetchone()) == ("", 1)
    assert sum(1 for _, path, _ in http.calls if "/contact/v3/users/" in path) == 1

def test_two_asks_from_a_new_user_at_once_fetch_the_name_once(rig, monkeypatch):
    """多个 worker：同一个新用户连着两问，两条线程都看到「该取姓名了」——进程内只许有一条去取，另一条用当下存着的。"""
    rt, bot, http, go, conn = rig
    http.names["ou_alice"] = "张三"
    started, release, fetched = threading.Event(), threading.Event(), []
    real = BotClient.user_name
    def slow(self, open_id):
        fetched.append(open_id); started.set(); release.wait(10)      # 第一条线程卡在取姓名上
        return real(self, open_id)
    monkeypatch.setattr(BotClient, "user_name", slow)
    class Fine(ScriptedProvider):
        def stream(self, *, system, messages, tools, timeout=None):
            yield from text_turn("好的")
    rt.provider = Fine()
    def one(mid):
        rt.limiter.admit(bot.id, "ou_alice")
        answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", mid, Q))
    first = threading.Thread(target=one, args=("om_1",)); first.start()
    assert started.wait(10)
    second = threading.Thread(target=one, args=("om_2",)); second.start()
    second.join(5)
    stuck = second.is_alive()                          # 要是它也去取了，就卡在 slow 里
    release.set(); first.join(10); second.join(10)
    assert not stuck and not first.is_alive() and not second.is_alive()
    assert fetched == ["ou_alice"] and sum(1 for _, path, _ in http.calls if "/contact/v3/users/" in path) == 1
    assert store.user_name(conn, bot.id, "ou_alice") == "张三"
    assert conn.execute("SELECT n FROM bot_usage_daily WHERE what = '提问'").fetchone()["n"] == 2
    assert answer._NAME_FETCHING == set(), "取完就还槽"

def test_a_worker_that_saw_it_due_a_hair_too_early_does_not_fetch_again(rig):
    """B 看到「该取了」之后、占到位之前，A 刚好取完存好：B 占位后再看一眼，不再取。"""
    rt, bot, http, go, conn = rig
    job = Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_1", Q)
    store.touch_user(conn, bot.id, "ou_alice", union_id="on_x")
    store.set_user_name(conn, bot.id, "ou_alice", "张三")            # 别的 worker 在这中间取完了
    answer._fetch_name(conn, rt.client(bot.id), bot, job)
    assert not any("/contact/v3/users/" in path for _, path, _ in http.calls)
    assert store.user_name(conn, bot.id, "ou_alice") == "张三"

def test_failures_and_refusals_are_counted_as_such(rig):
    rt, bot, http, go, conn = rig
    go(explode="网关 502")                                                    # 模型坏了
    go([Stop("end_turn")], mid="om_2")                                        # 空回答
    http.fail("/im/v1/messages", 230013, times=1); go(SAID, mid="om_3")       # 占位卡发不出去
    conn.execute("DELETE FROM role WHERE name = 'support'"); go(SAID, mid="om_4")   # 没有可见范围
    assert {tuple(r) for r in conn.execute("SELECT status, n FROM bot_usage_daily WHERE what = '提问'")} == {("出错", 3), ("被拒", 1)}

def test_no_model_is_a_refusal_and_a_disabled_bot_is_nothing_at_all(rig):
    rt, bot, http, go, conn = rig
    store.update_bot(conn, rt.base, bot.id, enabled=False, actor="t"); rt.load()
    go(SAID)                                                                  # 停用：第 1 步就走了，什么都不记
    assert conn.execute("SELECT count(*) FROM bot_usage_daily").fetchone()[0] == 0
    store.update_bot(conn, rt.base, bot.id, enabled=True, actor="t"); rt.load()
    rt.provider = None; rt.base = dataclasses.replace(rt.base, llm=None); rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_2", Q))
    assert [tuple(r) for r in conn.execute("SELECT what, status, n FROM bot_usage_daily")] == [("提问", "被拒", 1)]

def test_a_bot_deleted_mid_answer_does_not_blow_up_the_worker(rig):
    """Review Focus 4：用量的外键写不进去，吞掉；不发回答；在途归还。"""
    rt, bot, http, go, conn = rig
    class Deleting(ScriptedProvider):
        def stream(self, **kw):
            store.delete_bot(conn, bot.id)
            yield from text_turn("答了也不该发")
    rt.provider = Deleting(); rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_1", Q))
    out = http.sent()
    assert [s["via"] for s in out] == ["send", "patch"] and conn.execute("SELECT count(*) FROM bot_usage_daily").fetchone()[0] == 0
    assert "这次回答已中止" in cards.texts(out[-1]["content"]) and "答了也不该发" not in cards.texts(out[-1]["content"])
    assert rt.limiter.admit(bot.id, "ou_alice") is None

def test_record_never_raises_even_when_the_database_is_gone(rig):
    rt, bot, http, go, conn = rig
    dead = rt.open(); dead.close()                                            # 已经关掉的连接：什么都做不了
    answer.record(dead, bot, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_1", Q), "成功", 1.5)
    assert answer.note_user(dead, rt.client(bot.id), bot, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_1", Q)) == ""

def test_an_overflow_retry_is_counted_once(rig):
    rt, bot, http, go, conn = rig
    go(GET, ANSWER)
    class Overflow(ScriptedProvider):                 # 带着上文的那次请求撞窗，不带上文的正常
        def stream(self, *, system, messages, tools, timeout=None):
            if len([m for m in messages if m.role == "user"]) > 1:
                raise ProviderError("maximum context length is 8192")
            yield from text_turn("重答好了")
    rt.provider = Overflow(); rt.limiter.admit(bot.id, "ou_alice")
    answer.run_ask(rt, Ask(bot.id, "ou_alice", "on_x", "oc_p2p_ou_alice", "p2p", "om_2", "追问"))
    usage_stats.flush(conn)
    assert [tuple(r) for r in conn.execute("SELECT what, status, n FROM bot_usage_daily")] == [("提问", "成功", 2)], "两问，不是三次"
    assert [tuple(r) for r in conn.execute("SELECT what, status, n FROM usage_daily WHERE channel = 'Lark'")] == [("提问", "成功", 2)]
    stops = [json.loads(r["detail"])["stop"] for r in conn.execute("SELECT detail FROM audit WHERE action = 'agent_ask' ORDER BY id")]
    assert len(stops) == 3 and stops.count("error") == 1, "审计里两问三条：撞窗那次一条 error，重答一条"

# ── 取姓名：失败 1 小时后重试；批量补取 ──────────────────────────────
def _contacts(http):
    return sum(1 for _, path, _ in http.calls if "/contact/v3/users/" in path)

def test_a_failed_name_lookup_is_retried_an_hour_later_by_the_next_ask(rig):
    rt, bot, http, go, conn = rig                     # http.names 是空的：第一次取不到
    go(SAID); go(SAID, mid="om_2")
    assert _contacts(http) == 1, "一小时之内不连着重试"
    ago = (datetime.datetime.now(audit.CST) - datetime.timedelta(minutes=61)).isoformat(timespec="seconds")
    conn.execute("UPDATE bot_user SET name_at = ?", (ago,))
    http.names["ou_alice"] = "张三"                   # 这回取得到了
    go(SAID, mid="om_3")
    assert _contacts(http) == 2 and store.user_name(conn, bot.id, "ou_alice") == "张三"

def test_fill_names_fetches_up_to_batch(rig, caplog):
    rt, bot, http, go, conn = rig
    caplog.set_level(logging.INFO)
    t0 = datetime.datetime(2026, 12, 11, 8, tzinfo=audit.CST)
    for n in range(25):
        who = f"ou_{n:02d}"
        store.touch_user(conn, bot.id, who, now=t0 + datetime.timedelta(minutes=n))      # ou_24 最近用过
        http.names[who] = f"NAMESENTINEL{n:02d}"
    assert store.NAME_FILL_BATCH == 20
    assert answer.fill_names(rt, FillNames(bot.id)) == 20
    named = {r["open_id"]: r["name"] for r in conn.execute("SELECT open_id, name FROM bot_user WHERE name <> ''")}
    assert named == {f"ou_{n:02d}": f"NAMESENTINEL{n:02d}" for n in range(5, 25)}, "最近用过的 20 个"
    assert _contacts(http) == 20
    assert answer.fill_names(rt, FillNames(bot.id)) == 5, "下一轮补剩下的"
    assert answer.fill_names(rt, FillNames(bot.id)) == 0 and _contacts(http) == 25
    assert "namesentinel" not in caplog.text.lower(), "姓名不进日志"

def test_fill_names_skips_recent_failures_and_never_raises(rig, monkeypatch, caplog):
    rt, bot, http, go, conn = rig
    caplog.set_level(logging.INFO)
    now = datetime.datetime.now(audit.CST)
    ago = lambda minutes: now - datetime.timedelta(minutes=minutes)
    for who, failed in (("ou_recent", 30), ("ou_old", 90), ("ou_never", None)):
        store.touch_user(conn, bot.id, who)
        if failed is not None:
            store.set_user_name(conn, bot.id, who, "", now=ago(failed))
        http.names[who] = "张三"
    store.touch_user(conn, bot.id, "ou_known"); store.set_user_name(conn, bot.id, "ou_known", "李四", now=ago(60 * 24 * 30))
    store.touch_user(conn, bot.id, "ou_denied")                                          # 假 Lark 不认识它：取不到
    assert answer.fill_names(rt, FillNames(bot.id)) == 2, "取到了 ou_old 与 ou_never；ou_denied 取不到、不算"
    assert store.user_name(conn, bot.id, "ou_recent") == "" and store.user_name(conn, bot.id, "ou_known") == "李四"
    assert (store.user_name(conn, bot.id, "ou_old"), store.user_name(conn, bot.id, "ou_never")) == ("张三", "张三")
    assert conn.execute("SELECT name_at IS NOT NULL FROM bot_user WHERE open_id = 'ou_denied'").fetchone()[0] == 1, "取不到也记下时间"
    assert _contacts(http) == 3
    assert answer.fill_names(rt, FillNames(bot.id)) == 0 and _contacts(http) == 3, "刚失败的 ou_denied 一小时内不再取"
    def boom(self, open_id):
        raise RuntimeError("网络层炸了 SECRETWORDS")
    monkeypatch.setattr(BotClient, "user_name", boom)
    conn.execute("UPDATE bot_user SET name_at = NULL WHERE open_id = 'ou_denied'")
    assert answer.fill_names(rt, FillNames(bot.id)) == 0, "不抛"
    assert "secretwords" not in caplog.text.lower() and "RuntimeError" in caplog.text, "日志只有异常的类型名"
    assert answer._NAME_FETCHING == set(), "出错也还槽"

def test_fill_names_does_nothing_for_a_missing_or_disabled_bot(rig):
    rt, bot, http, go, conn = rig
    store.touch_user(conn, bot.id, "ou_x"); http.names["ou_x"] = "张三"
    assert answer.fill_names(rt, FillNames(99999)) == 0
    store.update_bot(conn, rt.base, bot.id, enabled=False, actor="t"); rt.load()
    assert answer.fill_names(rt, FillNames(bot.id)) == 0 and _contacts(http) == 0
    store.update_bot(conn, rt.base, bot.id, enabled=True, actor="t"); rt.load()
    rt._clients.pop(bot.id)                                                              # 没有客户端（Secret 解不开）
    assert answer.fill_names(rt, FillNames(bot.id)) == 0 and _contacts(http) == 0

def test_the_say_worker_runs_fill_names(rig):
    rt, bot, http, go, conn = rig
    store.touch_user(conn, bot.id, "ou_x"); http.names["ou_x"] = "张三"
    def refuse(url, **kw):                              # 长连接永远连不上：这条测试只看 say 线程
        raise ConnectionRefusedError()
    rt._connect = refuse
    rt.says.put_nowait(FillNames(bot.id))
    rt.start()
    try:
        wait_until(lambda: store.user_name(conn, bot.id, "ou_x") == "张三", what="姓名补上")
    finally:
        rt.stop()

# ── 补取群名：还空着的群（已开通的、待开通的）也在每小时那一轮里补上 ─────────────────────────────────────────

def _chat_calls(http):
    return sum(1 for _, path, _ in http.calls if "/im/v1/chats/" in path)

def _chat_names(conn):
    return {r["chat_id"]: r["name"] for r in conn.execute("SELECT chat_id, name FROM bot_chat")}

def test_fill_names_also_fills_empty_chat_names_of_allowed_and_pending_chats(rig, caplog):
    rt, bot, http, go, conn = rig
    caplog.set_level(logging.INFO)
    store.note_pending_chat(conn, bot.id, "oc_allowed", asked_by="ou_alice"); store.allow_chat(conn, bot.id, "oc_allowed", actor="t")
    store.note_pending_chat(conn, bot.id, "oc_pending", asked_by="ou_alice")
    store.note_pending_chat(conn, bot.id, "oc_named", asked_by="ou_alice", name="老名字")
    store.touch_user(conn, bot.id, "ou_x")
    http.chats.update({"oc_allowed": "CHATSENTINEL-A", "oc_pending": "CHATSENTINEL-P", "oc_named": "不该被取"})
    http.names["ou_x"] = "张三"
    assert answer.fill_names(rt, FillNames(bot.id)) == 1, "返回的仍是取到了几个使用者的姓名"
    assert _chat_names(conn) == {"oc_allowed": "CHATSENTINEL-A", "oc_pending": "CHATSENTINEL-P", "oc_named": "老名字"}
    assert store.user_name(conn, bot.id, "ou_x") == "张三" and _chat_calls(http) == 2, "有名字的群不重取"
    assert store.chat_status(conn, bot.id, "oc_allowed") == "allowed", "只补名字，不动状态"
    assert answer.fill_names(rt, FillNames(bot.id)) == 0 and _chat_calls(http) == 2, "补上了就不再取"
    assert "chatsentinel" not in caplog.text.lower(), "群名不进日志"

def test_fill_names_fetches_at_most_a_batch_of_chat_names_most_recently_seen_first(rig):
    rt, bot, http, go, conn = rig
    t0 = datetime.datetime(2026, 12, 11, 8, tzinfo=audit.CST)
    for n in range(25):
        chat = f"oc_{n:02d}"
        store.note_pending_chat(conn, bot.id, chat, asked_by="ou_alice", now=t0 + datetime.timedelta(minutes=n))      # oc_24 最近
        if n % 2:
            store.allow_chat(conn, bot.id, chat, actor="t")
        http.chats[chat] = f"群{n:02d}"
    assert store.NAME_FILL_BATCH == 20
    answer.fill_names(rt, FillNames(bot.id))
    named = {c for c, name in _chat_names(conn).items() if name}
    assert named == {f"oc_{n:02d}" for n in range(5, 25)} and _chat_calls(http) == 20, "最近见到的 20 个"
    answer.fill_names(rt, FillNames(bot.id))
    assert all(_chat_names(conn).values()) and _chat_calls(http) == 25, "下一轮补剩下的 5 个"

def test_a_failing_chat_name_fetch_leaves_the_name_empty_and_does_not_break_the_users_part(rig, monkeypatch, caplog):
    rt, bot, http, go, conn = rig
    caplog.set_level(logging.INFO)
    store.note_pending_chat(conn, bot.id, "oc_gone", asked_by="ou_alice")                   # 假 Lark 里没有这个群：232011
    store.note_pending_chat(conn, bot.id, "oc_ok", asked_by="ou_alice")
    store.touch_user(conn, bot.id, "ou_x")
    http.chats["oc_ok"] = "CHATSENTINEL-OK"; http.names["ou_x"] = "张三"
    assert answer.fill_names(rt, FillNames(bot.id)) == 1
    assert _chat_names(conn) == {"oc_gone": "", "oc_ok": "CHATSENTINEL-OK"} and store.user_name(conn, bot.id, "ou_x") == "张三"
    assert "232011" in caplog.text, "日志里有 Lark 的 code"
    assert answer.fill_names(rt, FillNames(bot.id)) == 0 and _chat_calls(http) == 3, "空着的下一轮（每小时）再试：没有记尝试时间"
    def boom(self, chat_id):
        raise RuntimeError("网络层炸了 CHATSENTINEL-BOOM")
    monkeypatch.setattr(BotClient, "chat_name", boom)
    store.touch_user(conn, bot.id, "ou_y"); http.names["ou_y"] = "李四"
    assert answer.fill_names(rt, FillNames(bot.id)) == 1, "不抛；使用者那一步不受影响"
    assert store.user_name(conn, bot.id, "ou_y") == "李四" and _chat_names(conn)["oc_gone"] == ""
    assert "RuntimeError" in caplog.text and "chatsentinel" not in caplog.text.lower(), "日志只有异常的类型名"

def test_a_failing_users_step_does_not_stop_the_chat_names(rig, monkeypatch):
    rt, bot, http, go, conn = rig
    store.note_pending_chat(conn, bot.id, "oc_ok", asked_by="ou_alice"); http.chats["oc_ok"] = "群名"
    store.touch_user(conn, bot.id, "ou_x")
    def boom(self, open_id):
        raise RuntimeError("网络层炸了")
    monkeypatch.setattr(BotClient, "user_name", boom)
    assert answer.fill_names(rt, FillNames(bot.id)) == 0
    assert _chat_names(conn) == {"oc_ok": "群名"}
