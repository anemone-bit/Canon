import dataclasses, json, logging, threading, types, pytest
from larkbot_helpers import Q, card_event, ensure_role, make_bot, menu_event, message_event, wait_until
import test_larkbot_answer
from conftest import text_turn, tool_turn
from test_larkbot_answer import ANSWER, DOC, GET
from test_larkbot_dispatch import drain
from canon.core import usage_stats
from canon.larkbot import cards, report, store
from canon.larkbot.dispatch import OpenForm
from canon.larkbot.sessions import key
from canon.writeback import contributions

rig = test_larkbot_answer.rig                         # 夹具：同一个对象换个绑定，pytest 照样按名字找到；不用 import rig（用例的参数会被 F811 当成重定义）
OUTSIDE = "crm-业务与数据流转"                         # business_documentation 下，support 角色看不见

@pytest.fixture
def filed(rig):
    """问过一次、表单已发出。"""
    rt, bot, http, go, conn = rig
    go(GET, ANSWER)
    report.open_form(rt, OpenForm(bot.id, "ou_alice", "oc_p2p_ou_alice", "p2p", http.sent()[-1]["id"]))
    form = http.sent()[-1]
    return rt, bot, http, conn, form, lambda **values: report.submit(rt, bot.id, "ou_alice", form["id"], values)

def count(conn): return conn.execute("SELECT count(*) FROM contribution").fetchone()[0]

def test_the_form_goes_to_the_person_offers_the_cited_docs_and_prefills_the_question(filed):
    rt, bot, http, conn, form, submit = filed
    text = cards.texts(form["content"])
    assert (form["via"], form["to"]) == ("send", "ou_alice")
    assert DOC in text and "不针对某一篇（库里缺内容）" in text and f"我问的是：{Q}" in text and "会记下你的 Lark 姓名" in text
    assert cards.actions(form["content"]) == [{"a": "report_submit"}]

def test_submit_files_a_contribution_signed_by_the_bot_with_the_reporter(filed):
    rt, bot, http, conn, form, submit = filed
    store.set_user_name(conn, bot.id, "ou_alice", "张三")
    out = submit(target=DOC, type="outdated", desc="字段少了一个")
    (c,) = conn.execute("SELECT * FROM contribution").fetchall()
    assert (c["author"], c["channel"], c["type"], c["target_basename"], c["bot_id"], c["reporter_id"], c["reporter_name"]) == \
           ("bot:客服助手", "web", "outdated", DOC, bot.id, "ou_alice", "张三")
    assert out["toast"]["type"] == "success" and f"已提交，编号 #{c['id']}" in cards.texts(out["card"]["data"])
    assert store.usage_today(conn, bot.id, "ou_alice", store.REPORT, "成功") == 1
    assert submit(target=DOC, type="error", desc="再交一次")["toast"]["type"] == "error" and count(conn) == 1, "一张表单只能交一次"

@pytest.mark.parametrize("values,word", [
    ({"target": OUTSIDE, "type": "error", "desc": "x"}, "只能选这次回答引用过的文档"),
    ({"target": DOC, "type": "rewrite", "desc": "x"}, "类型不对"),
    ({"target": DOC, "type": "missing", "desc": "x"}, "类型不对"),            # 针对某一篇时不许 missing
    ({"target": DOC, "type": "error", "desc": "   "}, "description"),
    ({"target": DOC, "type": "error", "desc": "字" * 4001}, "4000"),
])
def test_tampered_or_invalid_values_are_refused_and_the_form_stays(filed, values, word):
    rt, bot, http, conn, form, submit = filed
    out = submit(**values)
    assert out["toast"]["type"] == "error" and word in out["toast"]["content"] and "card" not in out and count(conn) == 0
    assert submit(target=DOC, type="error", desc="这回对了")["toast"]["type"] == "success", "表单还能用"

def test_a_doc_the_bot_can_no_longer_see_is_refused(filed):
    rt, bot, http, conn, form, submit = filed
    ensure_role(conn, "support", ["llm"])                                    # 表单发出之后角色被调小
    out = submit(target=DOC, type="error", desc="x")
    assert out == {"toast": {"type": "error", "content": f"{DOC} 不存在，或不在你的可见范围内"}} and count(conn) == 0
    report.open_form(rt, OpenForm(bot.id, "ou_alice", "oc_p2p_ou_alice", "p2p"))             # 再开一张：选项里也不该有它了
    assert DOC not in cards.texts(http.sent()[-1]["content"])

def test_not_about_one_doc_is_always_missing_and_lands_in_the_cited_dir(filed):
    rt, bot, http, conn, form, submit = filed
    assert submit(target=cards.NONE_TARGET, type="error", desc="缺退款审核的说明")["toast"]["type"] == "success"
    assert tuple(conn.execute("SELECT type, target_basename, target_dir FROM contribution").fetchone()) == ("missing", None, "program/databases")

def test_pick_directory_takes_the_first_tier_the_bot_can_see(rig):
    rt, bot, http, go, conn = rig
    narrow, pick = store.viewer_for(conn, bot), report.pick_directory        # support：只放行 program，看不见根目录
    assert pick(conn, narrow, ["program/pages", "program/databases", "program/databases"]) == "program/databases"   # 出现最多的
    assert pick(conn, narrow, ["program/pages", "program/databases"]) == "program/pages"                              # 并列取先出现的
    third = pick(conn, narrow, ["business_documentation/platform/crm"])      # 第一档看不见、根也看不见 → 第三档
    assert third == pick(conn, narrow, []) and third != "." and narrow.can_see_dir(third) and third.count("/") <= 1
    ensure_role(conn, "wide", ["*"])                                         # 全库放行
    wide = store.viewer_for(conn, make_bot(conn, rt.base, "宽助手", roles=("wide",), app_id="cli_test0002"))
    assert pick(conn, wide, ["sensitive"]) == "." and pick(conn, wide, []) == "."                                     # 不入库的目录跳过 → 第二档

def test_a_narrow_bot_that_was_never_asked_can_still_report(rig):
    """点名的那条：看不见根目录、又没有命中，后端不能拒。"""
    rt, bot, http, go, conn = rig
    report.open_form(rt, OpenForm(bot.id, "ou_alice", "oc_p2p_ou_alice", "p2p"))
    form = http.sent()[-1]
    assert DOC not in cards.texts(form["content"]) and "我问的是" not in cards.texts(form["content"])
    assert report.submit(rt, bot.id, "ou_alice", form["id"], {"target": cards.NONE_TARGET, "desc": "库里缺退款流程"})["toast"]["type"] == "success"
    where = conn.execute("SELECT target_dir FROM contribution").fetchone()[0]
    assert where != "." and store.viewer_for(conn, bot).can_see_dir(where)

def test_both_daily_caps(filed, monkeypatch):
    rt, bot, http, conn, form, submit = filed
    for _ in range(10):
        store.bump_usage(conn, bot.id, "ou_alice", store.REPORT, "成功")
    assert submit(target=DOC, type="error", desc="x")["toast"] == {"type": "error", "content": "今天已经报告了 10 条，明天再来"} and count(conn) == 0
    conn.execute("DELETE FROM bot_usage_daily"); monkeypatch.setattr(contributions, "DAILY_LIMIT", 0)   # 机器人当天的名额用完
    out = submit(target=DOC, type="error", desc="x")
    assert out == {"toast": {"type": "error", "content": "这个机器人今天收的报告满了，明天再来"}} and count(conn) == 0
    assert "每人每天" not in out["toast"]["content"], "不是这个人自己的上限，别让他以为是"

def test_someone_elses_form_and_an_expired_form_are_refused(rig):
    rt, bot, http, go, conn = rig
    now = [0.0]; rt.forms = report.Forms(clock=lambda: now[0])
    report.open_form(rt, OpenForm(bot.id, "ou_alice", "oc_p2p_ou_alice", "p2p")); fid = http.sent()[-1]["id"]
    ok = {"target": cards.NONE_TARGET, "desc": "x"}
    assert report.submit(rt, bot.id, "ou_bob", fid, ok)["toast"]["type"] == "error"
    now[0] = 1801.0
    assert "表单已过期" in report.submit(rt, bot.id, "ou_alice", fid, ok)["toast"]["content"] and count(conn) == 0

def test_three_ways_in_and_the_submit_callback(rig):
    rt, bot, http, go, conn = rig
    assert rt.dispatcher.handle(bot.id, card_event("report", message_id="om_card9"))["toast"]["content"] == "请填写表单"
    rt.dispatcher.handle(bot.id, message_event("/report", message_id="om_r1")); rt.dispatcher.handle(bot.id, menu_event("report"))
    jobs = drain(rt.says)
    assert [type(j).__name__ for j in jobs] == ["OpenForm"] * 3 and [j.card_message_id for j in jobs] == ["om_card9", "", ""]
    report.open_form(rt, jobs[1]); fid = http.sent()[-1]["id"]
    out = rt.dispatcher.handle(bot.id, card_event("report_submit", message_id=fid, event_id="ev_s", form={"target": cards.NONE_TARGET, "desc": "缺一篇"}))
    assert out["toast"]["type"] == "success" and "已提交，编号 #" in cards.texts(out["card"]["data"])

def test_without_writeback_there_is_no_way_in(rig):
    rt, bot, http, go, conn = rig
    rt.base = dataclasses.replace(rt.base, writeback_enabled=False)
    assert cards.actions(go(GET, ANSWER)[-1]["content"]) == [{"a": "new"}]
    assert rt.dispatcher.handle(bot.id, card_event("report"))["toast"]["content"] == "这里没有开通报告缺陷"
    rt.dispatcher.handle(bot.id, message_event("报告缺陷", message_id="om_r1")); rt.dispatcher.handle(bot.id, menu_event("report"))
    assert [j.hint for j in drain(rt.says)] == ["no_report", "no_report"]


# ── 下面是本任务补的：入口的细节、提交时重新判的几道闸、不留原文 ──

def test_the_group_flag_only_picks_the_toast_and_the_session_key(rig):
    """``g`` 是按钮自带的（客户端送回来的，不可信）：只挑提示语、认会话，不参与任何权限判断。"""
    rt, bot, http, go, conn = rig
    ev = card_event("report", message_id="om_card9", chat_id="oc_group1"); ev["event"]["action"]["value"]["g"] = True
    assert rt.dispatcher.handle(bot.id, ev)["toast"]["content"] == "表单已私信给你；没收到就先私聊本机器人一次"
    (job,) = drain(rt.says)
    assert (job.chat_type, job.chat_id, job.card_message_id, job.open_id) == ("group", "oc_group1", "om_card9", "ou_alice")
    ev = card_event("report", message_id="om_card9", chat_id="oc_group1", event_id="ev_2"); ev["event"]["action"]["value"]["g"] = "false"
    assert rt.dispatcher.handle(bot.id, ev)["toast"]["content"] == "请填写表单", "只认真值的 g"

def test_a_full_queue_says_so_instead_of_promising_a_form(rig):
    rt, bot, http, go, conn = rig
    while not rt.says.full():
        rt.says.put_nowait(OpenForm(bot.id, "ou_x", "oc", "p2p"))
    assert rt.dispatcher.handle(bot.id, card_event("report"))["toast"]["content"] == cards.HINTS["queue_full"]

def test_in_a_group_the_form_looks_for_the_memo_under_the_group_key_and_goes_to_the_person(rig):
    rt, bot, http, go, conn = rig
    from canon.larkbot.sessions import Memo, key
    rt.sessions.commit(key(bot.id, "ou_alice", "oc_g"), question="群里的问题", answer="a", pointers=[], memo=Memo("群里的问题", (DOC,), ("program/databases",), "om_gcard"))
    report.open_form(rt, OpenForm(bot.id, "ou_alice", "oc_g", "group", "om_gcard"))
    (form,) = http.sent()
    assert (form["via"], form["to"]) == ("send", "ou_alice") and DOC in cards.texts(form["content"]) and "我问的是：群里的问题" in cards.texts(form["content"])
    report.open_form(rt, OpenForm(bot.id, "ou_bob", "oc_g", "group", "om_gcard"))      # 别人点这张卡：他自己的 key 下没有备忘 → 空表单
    other = http.sent()[-1]
    assert other["to"] == "ou_bob" and DOC not in cards.texts(other["content"]) and "我问的是" not in cards.texts(other["content"])

def test_a_group_form_that_cannot_be_delivered_says_so_under_the_card(rig):
    rt, bot, http, go, conn = rig
    http.fail("/open-apis/im/v1/messages?receive_id_type=open_id", 230013, times=5)
    report.open_form(rt, OpenForm(bot.id, "ou_alice", "oc_g", "group", "om_gcard"))
    (say,) = drain(rt.says)
    assert (say.hint, say.chat_id, say.reply_to) == ("form_failed", "oc_g", "om_gcard") and http.sent() == []
    report.open_form(rt, OpenForm(bot.id, "ou_alice", "oc_p2p_ou_alice", "p2p"))        # 私聊里发不出去：没有别的路，只记一笔
    assert drain(rt.says) == []

def test_no_scope_or_a_gone_bot_gets_no_form(rig):
    rt, bot, http, go, conn = rig
    conn.execute("DELETE FROM role WHERE name = 'support'")
    report.open_form(rt, OpenForm(bot.id, "ou_alice", "oc_p2p_ou_alice", "p2p"))
    assert [s.hint for s in drain(rt.says)] == ["no_scope"] and http.sent() == []
    store.delete_bot(conn, bot.id); rt.load()
    report.open_form(rt, OpenForm(bot.id, "ou_alice", "oc_p2p_ou_alice", "p2p"))
    assert drain(rt.says) == [] and http.sent() == []

def test_submit_rechecks_the_bot_the_switch_and_the_scope(filed):
    rt, bot, http, conn, form, submit = filed
    ok = {"target": cards.NONE_TARGET, "desc": "x"}
    rt.base = dataclasses.replace(rt.base, writeback_enabled=False)
    assert submit(**ok)["toast"]["content"] == cards.HINTS["no_report"]
    rt.base = dataclasses.replace(rt.base, writeback_enabled=True)
    conn.execute("DELETE FROM role WHERE name = 'support'")
    assert submit(**ok)["toast"]["content"] == cards.HINTS["no_scope"]
    ensure_role(conn, "support", ["program"])
    store.update_bot(conn, rt.base, bot.id, enabled=False, actor="t")
    assert submit(**ok)["toast"]["content"] == "这个机器人已停用"
    store.update_bot(conn, rt.base, bot.id, enabled=True, actor="t")
    store.delete_bot(conn, bot.id)
    assert submit(**ok)["toast"]["content"] == "这个机器人已停用" and count(conn) == 0

def test_a_bot_with_no_directory_to_hang_a_report_on_says_so(rig, monkeypatch):
    rt, bot, http, go, conn = rig
    report.open_form(rt, OpenForm(bot.id, "ou_alice", "oc_p2p_ou_alice", "p2p")); fid = http.sent()[-1]["id"]
    monkeypatch.setattr(report, "pick_directory", lambda *a, **k: None)
    out = report.submit(rt, bot.id, "ou_alice", fid, {"target": cards.NONE_TARGET, "desc": "x"})
    assert out["toast"]["content"] == "这个机器人没有可以挂缺陷的目录" and count(conn) == 0

def test_form_values_of_the_wrong_shape_are_refused_not_crashed(filed):
    rt, bot, http, conn, form, submit = filed
    for values in ({"target": DOC, "type": "error", "desc": 123}, {"target": ["a"], "type": "error", "desc": "x"},
                   {"target": DOC, "type": ["error"], "desc": "x"}, {}):
        assert submit(**values)["toast"]["type"] == "error", values
    assert count(conn) == 0 and submit(target=DOC, type="error", desc="对了")["toast"]["type"] == "success"

def dump(conn, *, skip=()) -> str:
    """全库每张表的每一行（``skip`` 里的表不看）。"""
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'") if r[0] not in skip]
    return "\n".join(json.dumps([tuple(r) for r in conn.execute(f'SELECT * FROM "{t}"')], ensure_ascii=False, default=str) for t in tables)

@pytest.fixture
def usage_lines():
    got: list[str] = []
    class Grab(logging.Handler):
        def emit(self, record): got.append(record.getMessage())
    handler, logger = Grab(), logging.getLogger("canon.usage")
    logger.addHandler(handler)
    try:
        yield got
    finally:
        logger.removeHandler(handler)

def test_a_report_is_counted_everywhere_and_the_reporters_words_land_only_in_the_contribution(filed, caplog, usage_lines):
    rt, bot, http, conn, form, submit = filed
    caplog.set_level(logging.INFO)
    submit(target=DOC, type="error", desc="RSENTINEL5 自己写的说明")
    usage_stats.flush(conn)
    assert [tuple(r) for r in conn.execute("SELECT user, channel, what, status, n FROM usage_daily WHERE what = '报告缺陷'")] == [("bot:客服助手", "Lark", "报告缺陷", "成功", 1)]
    (line,) = [x for x in usage_lines if "Lark 报告缺陷" in x]
    assert line.startswith("bot:客服助手 - Lark 报告缺陷 成功") and "lark=ou_alice" in line and "编号=" in line
    assert conn.execute("SELECT description FROM contribution").fetchone()[0] == "RSENTINEL5 自己写的说明", "说明是报告人自己写的，本来就是这条记录的内容"
    elsewhere = (dump(conn, skip=("contribution",)) + caplog.text + "\n".join(usage_lines)).lower()
    assert "rsentinel5" not in elsewhere, "审计、时间线、用量、日志里都没有它"
    assert "qsentinel" not in (dump(conn) + caplog.text + "\n".join(usage_lines)).lower(), "表单里默认填的「我问的是」不进库不进日志"

def test_an_unexpected_failure_is_a_fixed_sentence_and_logs_only_the_type(filed, monkeypatch, caplog):
    rt, bot, http, conn, form, submit = filed
    def boom(*a, **k): raise RuntimeError("QSENTINEL7781 数据库炸了 /srv/secret/path")
    monkeypatch.setattr(contributions, "submit", boom)
    with caplog.at_level(logging.DEBUG):
        out = submit(target=DOC, type="error", desc="QSENTINEL7781 x")
    assert out == {"toast": {"type": "error", "content": "提交失败，稍后再试"}}
    assert "RuntimeError" in caplog.text and "QSENTINEL" not in caplog.text and "/srv/secret" not in caplog.text
    assert rt.forms.get(bot.id, "ou_alice", form["id"]) is not None, "表单留着，可以再试"

def test_the_say_thread_opens_forms(rig):
    rt, bot, http, go, conn = rig
    stop = threading.Event(); worker = threading.Thread(target=rt._say_worker, args=(stop,), daemon=True); worker.start()
    try:
        rt.says.put_nowait(OpenForm(bot.id, "ou_alice", "oc_p2p_ou_alice", "p2p"))
        wait_until(lambda: len(http.sent()) == 1, what="表单发出去")
        assert cards.actions(http.sent()[0]["content"]) == [{"a": "report_submit"}]
    finally:
        stop.set(); worker.join(3)

def test_forms_drop_the_oldest_past_the_cap(monkeypatch):
    monkeypatch.setattr(report, "FORMS_MAX", 2)
    forms = report.Forms()
    for n in range(3):
        forms.put(f"om_{n}", report.Form(1, "ou_a", (), ()))
    assert [forms.get(1, "ou_a", f"om_{n}") is not None for n in range(3)] == [False, True, True]
    forms.drop("om_1"); forms.drop("om_nope")
    assert forms.get(1, "ou_a", "om_1") is None and forms.get(2, "ou_a", "om_2") is None, "机器人对不上也取不到"

def test_the_form_uuid_changes_with_the_minute_so_a_second_form_within_the_hour_still_goes_out(rig, monkeypatch):
    """Lark 对同一 uuid 1 小时内只认第一次：同一张回答卡 / 同一个人的文字指令，不同分钟各要一次表单 → uuid 不同；同一分钟内重复 → 相同。"""
    rt, bot, http, go, conn = rig
    now = [1_700_000_040.0]                                                # 正好是某一分钟的开头（28333334 × 60）
    monkeypatch.setattr(report, "time", types.SimpleNamespace(time=lambda: now[0], monotonic=lambda: 0.0))   # 拨钟，不真睡
    def uuids(job):
        report.open_form(rt, job)
        return http.sent()[-1]["uuid"]
    for n, card in enumerate(("om_card1", "")):                            # 同一张回答卡；同一个人的文字指令 / 菜单（没有卡）
        now[0] = 1_700_000_040.0 + 7200 * n                                # 每一轮都从某一分钟的开头起，隔得远远的
        job = OpenForm(bot.id, "ou_alice", "oc_p2p_ou_alice", "p2p", card)
        minute = int(now[0] // 60)
        first = uuids(job)
        now[0] += 30; assert uuids(job) == first, "同一分钟内：相同"
        now[0] += 60; later = uuids(job)
        assert later != first, "过了一分钟：不同"
        assert first == cards.reply_uuid(bot.app_id, card or "ou_alice", f"form:{minute}")

def test_the_none_target_report_goes_to_the_dir_with_the_most_cited_docs(rig):
    """第一档：「命中文档里出现最多的目录」数的是每篇引用的文档各一票。先引用的目录只有一篇、后引用的目录有两篇 → 挂后者，
    不是「第一个被引用的文档所在的目录」。走真的回答流程（备忘里的目录是回答时记下的，不是手工喂的）。"""
    from canon.indexing.indexer import Indexer
    rt, bot, http, go, conn = rig
    kb = rt.base.kb_root
    for name in ("crm-库表补充A", "crm-库表补充B"):                       # program/databases 下再放两篇（mini_kb 里每个目录只有一篇）
        (kb / "program" / "databases" / f"{name}.md").write_text(
            f"---\ndb: crm_db\nbaseline_date: 2026-08-27\nupdated: 2026-08-27\n---\n\n# {name}\n\n## 补充\n\n还有一张表。\n", encoding="utf-8")
    Indexer(conn).full_rebuild(kb, commit_sha="deadbeef")
    cited = ["crm-管理端界面地图", "crm-库表补充A", "crm-库表补充B"]          # program/pages、program/databases、program/databases
    go(*[tool_turn("get_doc", {"basename": name}) for name in cited], text_turn("见 " + "、".join(f"[[{name}]]" for name in cited)))
    memo = rt.sessions.memo(key(bot.id, "ou_alice"))
    assert memo.docs == tuple(cited) and memo.dirs == ("program/pages", "program/databases", "program/databases")
    report.open_form(rt, OpenForm(bot.id, "ou_alice", "oc_p2p_ou_alice", "p2p"))
    out = report.submit(rt, bot.id, "ou_alice", http.sent()[-1]["id"], {"target": cards.NONE_TARGET, "desc": "缺退款审核的说明"})
    assert out["toast"]["type"] == "success"
    assert conn.execute("SELECT type, target_basename, target_dir FROM contribution").fetchone()[:] == ("missing", None, "program/databases")

def test_someone_who_never_asked_is_recorded_and_named_when_the_form_opens(rig, caplog):
    """表单上写着「会记下你的 Lark 姓名」：直接从菜单 / 文字指令来报告的人，没经过提问那一步，姓名要在开表单时取到。"""
    rt, bot, http, go, conn = rig
    http.names["ou_newbie"] = "李四"; caplog.set_level(logging.INFO)
    report.open_form(rt, OpenForm(bot.id, "ou_newbie", "", "p2p"))                       # 菜单事件：没有 chat_id
    form = http.sent()[-1]
    assert (form["via"], form["to"]) == ("send", "ou_newbie")
    assert [tuple(r) for r in conn.execute("SELECT open_id, name FROM bot_user WHERE open_id = 'ou_newbie'")] == [("ou_newbie", "李四")]
    out = report.submit(rt, bot.id, "ou_newbie", form["id"], {"target": cards.NONE_TARGET, "desc": "缺一篇"})
    assert out["toast"]["type"] == "success"
    assert tuple(conn.execute("SELECT author, reporter_id, reporter_name FROM contribution").fetchone()) == ("bot:客服助手", "ou_newbie", "李四")
    assert "李四" not in caplog.text, "日志里没有姓名"

def test_a_failed_name_lookup_does_not_stop_the_form_and_is_not_retried_within_the_week(rig):
    rt, bot, http, go, conn = rig                                                          # 假 Lark 里没有这个人：取姓名回 41050
    contact = lambda: [c for c in http.calls if "/contact/v3/" in c[1]]
    report.open_form(rt, OpenForm(bot.id, "ou_nameless", "oc_p2p_ou_nameless", "p2p", "om_a"))
    first = http.sent()[-1]
    assert (first["via"], first["to"]) == ("send", "ou_nameless") and len(contact()) == 1
    assert [tuple(r) for r in conn.execute("SELECT open_id, name FROM bot_user WHERE open_id = 'ou_nameless'")] == [("ou_nameless", "")]
    report.open_form(rt, OpenForm(bot.id, "ou_nameless", "oc_p2p_ou_nameless", "p2p", "om_b"))
    assert len(http.sent()) == 2 and len(contact()) == 1, "失败存空串、7 天内不再取"
    out = report.submit(rt, bot.id, "ou_nameless", first["id"], {"target": cards.NONE_TARGET, "desc": "缺一篇"})
    assert out["toast"]["type"] == "success" and conn.execute("SELECT reporter_name FROM contribution").fetchone()[0] is None
