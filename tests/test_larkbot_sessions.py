import dataclasses
from canon.agent import chat
from canon.core.config import LlmSettings, Settings
from canon.identity.access import viewer_for
from canon.larkbot import sessions
from canon.larkbot.sessiondb import Drop, Save, Snapshot, Stored
from canon.larkbot.sessions import Memo, SessionStore, key

K = key(1, "ou_a")
M = lambda mid="om_c1": Memo("问", ("doc",), ("program/databases",), mid)
PTR = {"role": "tool", "tool": "get_doc", "args": {"basename": "crm-库表结构"}}

def fill(store, k=K, n=1, size=10):
    for i in range(n):
        store.commit(k, question=f"问{i}" + "字" * size, answer=f"答{i}" + "字" * size, pointers=[PTR], memo=M(f"om_c{i}"))

def test_a_follow_up_carries_text_and_pointers_but_no_tool_bodies():
    s = SessionStore(); fill(s)
    history, info = s.begin(K, budget=16_000)
    assert [h["role"] for h in history] == ["user", "assistant", "tool", "assistant"] and info == {"expired": False, "dropped": 0, "compacted": False}
    assert history[2] == PTR and all(set(h) <= {"role", "content", "tool", "args"} for h in history)
    history.clear(); assert s.has_history(K), "拿到的是副本"

def test_the_shape_rebuilds_into_a_well_formed_request(conn, tmp_path):
    """丢轮、提交都不产生畸形序列：交给 chat.rebuild 后 assistant 的 tool_calls 与 tool 结果一一配对。"""
    s = SessionStore(); fill(s, n=3)
    history, info = s.begin(K, budget=40)
    msgs, _ = chat.rebuild(conn, viewer_for("u", ("admin",)), Settings(kb_root=tmp_path, db_path=tmp_path / "index.db"), history)
    tools = [m for m in msgs if m.role == "tool"]
    assert info["dropped"] == 2 and len(tools) == 1 and msgs[0].role == "user"
    for i, m in enumerate(msgs):
        if m.role == "tool":
            assert any(c.id == m.tool_call_id for prev in msgs[:i] if prev.role == "assistant" for c in prev.tool_calls)

def test_idle_sessions_expire_and_say_so():
    now = [0.0]; s = SessionStore(clock=lambda: now[0]); fill(s)
    now[0] = 1799.0; assert s.begin(K, budget=16_000)[1]["expired"] is False
    now[0] = 1799.0 + 1801.0
    history, info = s.begin(K, budget=16_000)
    assert history == [] and info["expired"] is True and not s.has_history(K)
    assert s.begin(K, budget=16_000)[1]["expired"] is False, "只说一次"

def test_text_over_budget_drops_whole_oldest_rounds_and_keeps_at_least_one():
    s = SessionStore(); fill(s, n=4, size=100)          # 每轮约 200 多个估算 token
    history, info = s.begin(K, budget=500)
    assert info["dropped"] == 2 and [h["content"][:2] for h in history if h["role"] == "user"] == ["问2", "问3"]
    assert s.begin(K, budget=500)[1]["dropped"] == 0, "裁掉的轮已经从会话里删了，不重复报"
    history, info = s.begin(K, budget=1)
    assert info["dropped"] == 1 and [h["content"][:2] for h in history if h["role"] == "user"] == ["问3"]

def test_caps_on_rounds_memos_and_sessions():
    s = SessionStore(max_rounds=20, max_sessions=3); fill(s, n=25)
    assert len(sessions.rounds(s.begin(K, budget=10**9)[0])) == 20
    assert s.memo(K).card_message_id == "om_c24" and s.memo(K, "om_c20").card_message_id == "om_c20" and s.memo(K, "om_c19") is None
    for i in range(2, 6):
        fill(s, key(1, f"ou_{i}"))
    assert len(s) == 3 and not s.has_history(K), "最久没用的被丢"

def test_people_in_a_group_do_not_share_and_a_bot_can_be_cleared():
    s = SessionStore()
    fill(s, key(1, "ou_a", "oc_g")); fill(s, key(1, "ou_b", "oc_g")); fill(s, key(1, "ou_a")); fill(s, key(2, "ou_a"))
    assert s.reset(key(1, "ou_a", "oc_g")) and s.has_history(key(1, "ou_b", "oc_g")) and s.has_history(key(1, "ou_a"))
    assert s.clear_bot(1) == 2 and len(s) == 1

def test_text_budget_follows_the_window(tmp_path):
    llm = LlmSettings(provider="openai", base_url=None, api_key="k", model="m")
    mk = lambda n: Settings(kb_root=tmp_path, db_path=tmp_path / "x.db", llm=dataclasses.replace(llm, context_tokens=n))
    assert [sessions.text_budget(mk(n)) for n in (0, 131_072, 20_000)] == [16_000, 16_000, 2952]
    assert sessions.text_budget(Settings(kb_root=tmp_path, db_path=tmp_path / "x.db")) == 16_000

def test_what_goes_in_and_out_is_copied_and_pointers_carry_no_result_body():
    s = SessionStore()
    args = {"basename": "crm-库表结构", "sections": ["a"]}
    s.commit(K, question="问", answer="答", pointers=[{"role": "tool", "tool": "get_doc", "args": args, "result": "BODYSENTINEL", "tool_call_id": "c1"}], memo=M())
    args["sections"].append("改了调用方的那份")
    history, _ = s.begin(K, budget=16_000)
    assert history[2] == {"role": "tool", "tool": "get_doc", "args": {"basename": "crm-库表结构", "sections": ["a"]}}
    history[2]["args"]["sections"].append("改了拿到的副本")
    assert s.begin(K, budget=16_000)[0][2]["args"]["sections"] == ["a"]
    s.commit(K, question="再问", answer="再答", pointers=[], memo=M("om_c2"))        # 没有指针：不留空的 assistant
    assert [h["role"] for h in s.begin(K, budget=16_000)[0]] == ["user", "assistant", "tool", "assistant", "user", "assistant"]

def test_trim_never_splits_a_round_and_leaves_the_input_alone():
    history = []
    for i in range(3):
        history += [{"role": "user", "content": f"问{i}" + "字" * 50}, {"role": "assistant", "content": ""}, PTR, {"role": "assistant", "content": "答" * 50}]
    before = [dict(h) for h in history]
    kept, dropped = sessions.trim(history, 120)
    assert dropped == 2 and kept == history[8:] and history == before
    assert [len(r) for r in sessions.rounds(history)] == [4, 4, 4]
    assert sessions.rounds([PTR, *history[:4]])[0] == [PTR], "排在第一个 user 之前的零散条目自成一轮，不并进下一轮"
    assert sessions.trim([], 1) == ([], 0)

def test_an_idle_session_has_no_history_and_no_memo_and_begin_still_reports_it_once():
    """备忘随会话一起过期：原先过期后、下一问之前备忘仍在，现在不留。"""
    now = [0.0]; s = SessionStore(clock=lambda: now[0]); fill(s, n=2)
    now[0] = 1799.0
    assert s.has_history(K) and s.memo(K).card_message_id == "om_c1" and s.memo(K, "om_c0").card_message_id == "om_c0"
    now[0] = 1801.0
    assert not s.has_history(K) and len(s) == 1, "读的人看不到上文，但不替 begin 清掉、也不抢它的「已过期」"
    assert s.memo(K) is None and s.memo(K, "om_c0") is None, "过了闲置时长，备忘也作废"
    history, info = s.begin(K, budget=16_000)
    assert history == [] and info["expired"] is True
    assert s.memo(K) is None and s.begin(K, budget=16_000)[1]["expired"] is False

def test_a_commit_without_begin_on_an_idle_session_starts_over_and_begin_renews():
    now = [0.0]; s = SessionStore(clock=lambda: now[0]); fill(s, n=2)
    now[0] = 1801.0
    s.commit(K, question="新问", answer="新答", pointers=[], memo=M("om_new"))        # 没经过 begin 的提交：不接在过期的上文后面
    history, info = s.begin(K, budget=16_000)
    assert [h["content"] for h in history] == ["新问", "新答"] and info == {"expired": False, "dropped": 0, "compacted": False} and s.memo(K).card_message_id == "om_new"
    now[0] = 1801.0 + 1700.0
    assert s.has_history(K), "begin 算用过，会续命；has_history 与 memo 不续命"
    now[0] += 200.0
    assert not s.has_history(K)

OTHER = key(2, "ou_a")

def test_an_answer_that_straddles_clear_bot_is_not_written_back():
    """begin → 模型按旧角色答 → 管理员改角色、clear_bot → commit：这一轮丢掉，会话不复活。"""
    s = SessionStore(); fill(s)                                   # 有上文的追问
    s.begin(K, budget=16_000)
    assert s.clear_bot(1) == 1
    s.commit(K, question="旧角色的问", answer="旧角色的答", pointers=[PTR], memo=M("om_old"))
    assert not s.has_history(K) and s.memo(K) is None and len(s) == 0
    s.begin(K, budget=16_000)                                     # 第一问（原来没有会话）也一样：clear_bot 不管有没有会话都算一代
    assert s.clear_bot(1) == 0
    s.commit(K, question="旧角色的问", answer="旧角色的答", pointers=[], memo=M("om_old"))
    assert not s.has_history(K) and s.memo(K) is None and len(s) == 0
    s.commit(K, question="问", answer="答", pointers=[], memo=M("om_c0"))   # 记录用掉了：之后不 begin 的提交照常
    assert s.has_history(K) and s.memo(K).card_message_id == "om_c0"
    s.begin(K, budget=16_000); s.clear_bot(1); s.commit(K, question="x", answer="x", pointers=[], memo=M("om_x"))
    s.begin(K, budget=16_000)                                     # 清过之后新一问：新的一代，正常提交
    s.commit(K, question="新问", answer="新答", pointers=[], memo=M("om_new"))
    assert s.memo(K).card_message_id == "om_new" and s.begin(K, budget=16_000)[0][-1]["content"] == "新答"

def test_clear_bot_does_not_touch_other_bots_in_flight_answers():
    s = SessionStore(); fill(s, OTHER)
    s.begin(OTHER, budget=16_000); s.begin(K, budget=16_000)
    s.clear_bot(1)
    s.commit(OTHER, question="问", answer="答", pointers=[], memo=M("om_other"))
    assert s.memo(OTHER).card_message_id == "om_other" and len(s.begin(OTHER, budget=16_000)[0]) == 6   # 原来那轮 4 条 + 这轮 2 条

def test_a_reset_voids_the_commit_of_a_round_that_began_before_it_but_a_commit_without_begin_always_commits():
    """终审 F9：问答进行中说「新会话」，正在答的那一轮不能成为新会话的第一轮（原先这里断言它照常提交）。"""
    s = SessionStore(); fill(s)
    s.begin(K, budget=16_000)
    assert s.reset(K)                                             # 使用者说「新会话」：清了会话，也作废这一问的登记
    s.commit(K, question="问", answer="答", pointers=[], memo=M("om_re"))
    assert not s.has_history(K) and s.memo(K) is None and len(s) == 0 and K not in s._pending, "这一轮丢掉；作废记录随 commit 用掉"
    s.commit(K, question="问", answer="答", pointers=[], memo=M("om_after"))   # 记录用掉了：之后不 begin 的提交照常
    assert s.has_history(K) and s.memo(K).card_message_id == "om_after"
    s.clear_bot(1)                                                # 没有 begin 记录的提交不看代际
    fill(s)
    assert s.has_history(K)

def test_reset_voids_only_that_key_and_only_what_began_before_it():
    other = key(1, "ou_b")
    s = SessionStore(); fill(s); fill(s, other)
    s.begin(K, budget=16_000); s.begin(other, budget=16_000)
    s.reset(K)
    s.commit(K, question="旧问", answer="旧答", pointers=[], memo=M("om_old"))
    s.commit(other, question="别人的", answer="答", pointers=[], memo=M("om_other"))
    assert s.memo(K) is None and s.memo(other).card_message_id == "om_other", "只作废被 reset 的那个 key"
    s.begin(K, budget=16_000)                                     # reset 之后新开始的一问：正常提交
    s.commit(K, question="新问", answer="新答", pointers=[], memo=M("om_new"))
    assert s.memo(K).card_message_id == "om_new" and s.begin(K, budget=16_000)[0][0]["content"] == "新问"

def test_a_reset_with_nothing_in_flight_leaves_no_record_and_a_retry_reset_then_begin_commits():
    s = SessionStore(); fill(s)
    assert s.reset(K) and K not in s._pending                     # 没有在途的一问：不留作废记录
    fill(s); s.begin(K, budget=16_000)                            # 撞窗重答：reset 再 begin，登记换成新的，提交正常
    s.reset(K); s.begin(K, budget=16_000)
    s.commit(K, question="重答", answer="答", pointers=[], memo=M("om_retry"))
    assert s.memo(K).card_message_id == "om_retry"

def test_begin_records_do_not_pile_up():
    s = SessionStore(max_sessions=3)
    for i in range(10):
        s.begin(key(1, f"ou_{i}"), budget=1)                      # 问到一半出错、没有 commit 的
    assert len(s._pending) <= 3
    s.begin(K, budget=1); s.reset(K)
    assert s._pending[K] == sessions._VOIDED                      # reset 把在途的登记改成「作废」（不是真实的代际），不是留一条活的
    s.commit(K, question="q", answer="a", pointers=[], memo=M())
    assert K not in s._pending and not s.has_history(K)           # 作废的提交丢掉这一轮，记录随之用掉
    fill(s, key(1, "ou_p")); s.begin(key(1, "ou_p"), budget=1)
    s.commit(key(1, "ou_p"), question="q", answer="a", pointers=[], memo=M())
    assert key(1, "ou_p") not in s._pending
    s = SessionStore(max_sessions=3); fill(s); s.begin(K, budget=1)
    assert K in s._pending
    for i in range(3):                                            # 会话被 LRU 挤掉时，它的记录一起走
        fill(s, key(3, f"ou_{i}"))
    assert not s.has_history(K) and K not in s._pending

def test_text_of_questions_and_answers_stays_out_of_repr():
    assert "QSENTINEL" not in repr(Memo("QSENTINEL", (), (), "om"))
    s = SessionStore()
    s.commit(K, question="QSENTINEL问", answer="QSENTINEL答", pointers=[{"role": "tool", "tool": "search_kb", "args": {"query": "QSENTINEL"}}], memo=Memo("QSENTINEL问", (), (), "om"))
    inner = s._sessions[K]
    assert "QSENTINEL" not in repr(inner) and "QSENTINEL" not in repr(s) and "QSENTINEL" not in repr(inner.memos[0])

def test_many_threads_do_not_corrupt_the_store():
    import threading
    s = SessionStore(max_sessions=50); errors = []
    def worker(n):
        try:
            for i in range(200):
                k = key(n % 3, f"ou_{i % 7}")
                s.commit(k, question=f"问{i}", answer="答", pointers=[PTR], memo=M(f"om_{i}"))
                history, _ = s.begin(k, budget=300)
                assert not history or (history[0]["role"] == "user" and history[-1]["role"] == "assistant")   # 别的线程可能刚好清了这个机器人
                s.memo(k); s.has_history(k); len(s)
                if i % 25 == 0:
                    s.clear_bot(n % 3)
        except Exception as exc:    # noqa: BLE001
            errors.append(exc)
    threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert errors == [] and len(s) <= 50

# ── F9 残留：撞窗重答（reset 再 begin）不能把作废的登记洗成新的 ──────────────

def test_a_retry_after_a_user_reset_keeps_the_round_voided():
    """begin → 使用者说「新会话」→ 撞窗重答 → commit：重答出来的这一轮也不进新会话（原先重答的 reset+begin 把作废标记盖成了当前代际）。"""
    s = SessionStore(); fill(s)
    s.begin(K, budget=16_000)                                     # 这一问带着上文开始
    s.reset(K)                                                    # 使用者在这期间说了「新会话」：登记作废
    s.restart(K)                                                  # 第一次作答撞窗，重答
    s.commit(K, question="在途的这一问", answer="答", pointers=[], memo=M("om_retry"))
    assert not s.has_history(K) and s.memo(K) is None and len(s) == 0 and K not in s._pending

def test_a_retry_without_a_user_reset_still_commits_and_still_clears_the_old_session():
    s = SessionStore(); fill(s)
    s.begin(K, budget=16_000)
    s.restart(K)                                                  # 撞窗重答：旧会话清掉、重新登记
    assert not s.has_history(K) and s._pending[K] == s._gen.get(1, 0)
    s.commit(K, question="重答的这一问", answer="答", pointers=[], memo=M("om_retry"))
    assert s.has_history(K) and s.memo(K).card_message_id == "om_retry"
    assert [h["content"] for h in s.begin(K, budget=16_000)[0] if h["role"] == "user"] == ["重答的这一问"], "旧上文已经清掉"

def test_a_role_change_during_the_retry_still_discards_it():
    s = SessionStore(); fill(s)
    s.begin(K, budget=16_000); s.restart(K)
    s.clear_bot(1)                                                # 重答进行中机器人被改了
    s.commit(K, question="x", answer="x", pointers=[], memo=M("om_x"))
    assert not s.has_history(K)

def test_restart_with_nothing_registered_registers_a_fresh_one_and_leaves_other_keys_alone():
    other = key(1, "ou_b")
    s = SessionStore(); fill(s, other)
    s.restart(K)
    assert s._pending[K] == s._gen.get(1, 0) and s.has_history(other)
    s.commit(K, question="q0", answer="a0", pointers=[], memo=M("om_0"))               # 把 restart 的登记用掉
    s.reset(K); s.restart(K)                                      # 作废标记只跟「在途的登记」走：reset 时没有在途的，就没有标记要带
    s.commit(K, question="q", answer="a", pointers=[], memo=M("om_ok"))
    assert s.memo(K).card_message_id == "om_ok"

# ── 滚动摘要（压缩）：取走副本、带编号写回 ──────────────────────────────

TAGS = "甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉"

def even(store, n, k=K, start=0):
    """``n`` 轮、每轮估算正好 100（问、答各 50 个汉字，没有指针）；第 i 轮的问题以 ``TAGS[i]`` 打头。"""
    for i in range(start, start + n):
        store.commit(k, question=TAGS[i] + "问" * 49, answer="答" * 50, pointers=[], memo=M(f"om_e{i}"))

def tiny(store, n, k=K, start=0):
    """``n`` 轮很短的：每轮估算 2；第 i 轮的问题就是 ``TAGS[i]`` 一个字。"""
    for i in range(start, start + n):
        store.commit(k, question=TAGS[i], answer="好", pointers=[], memo=M())

def tags(history):
    """各轮问题的头一个字；摘要那条是「【」。"""
    return [h["content"][0] for h in history if h["role"] == "user"]

def heads(fold):
    return [r[0]["content"][0] for r in fold.rounds]

def pair(text):
    return [{"role": "user", "content": sessions.SUMMARY_LEAD + text}, {"role": "assistant", "content": sessions.SUMMARY_ACK}]

def test_begin_prepends_the_summary_round_and_reports_compaction_once(conn, tmp_path):
    now = [0.0]; s = SessionStore(clock=lambda: now[0]); even(s, 3)
    f = s.take(K, budget=16_000, manual=True)
    assert s.fold(K, f.token, "摘要甲")
    history, info = s.begin(K, budget=16_000)
    assert history[:2] == pair("摘要甲") and tags(history) == ["【", "丙"]
    assert info == {"expired": False, "dropped": 0, "compacted": True}
    assert tags(s._sessions[K].history) == ["丙"], "会话里存的历史不含摘要那两条"
    history, info = s.begin(K, budget=16_000)
    assert info["compacted"] is False and history[:2] == pair("摘要甲"), "压过只说一次；摘要还在"
    msgs, _ = chat.rebuild(conn, viewer_for("u", ("admin",)), Settings(kb_root=tmp_path, db_path=tmp_path / "index.db"), history)
    assert [m.role for m in msgs] == ["user", "assistant", "user", "assistant"] and msgs[0].content == sessions.SUMMARY_LEAD + "摘要甲"
    assert s.begin(key(1, "ou_none"), budget=16_000)[1] == {"expired": False, "dropped": 0, "compacted": False}
    even(s, 1, start=3)
    g = s.take(K, budget=16_000, manual=True)
    assert s.fold(K, g.token, "摘要乙")                            # 又压了一次，还没人 begin 就过期了
    now[0] = 1801.0
    assert s.begin(K, budget=16_000) == ([], {"expired": True, "dropped": 0, "compacted": False})

def test_due_at_seventy_percent_or_more_than_twelve_rounds():
    s = SessionStore(); even(s, 7)                                # 700：正好 70%
    assert not s.due(K, budget=1000)
    tiny(s, 1, start=7)                                           # 702：超过了
    assert s.due(K, budget=1000)
    # 轮数：12 轮不算多、13 轮算多——哪怕加起来远不到 70%（26 估算，预算 16 000）
    s = SessionStore(); tiny(s, 12)
    assert not s.due(K, budget=16_000)
    tiny(s, 1, start=12)
    assert s.due(K, budget=16_000)
    s = SessionStore(); s.commit(K, question="问" * 5000, answer="答" * 5000, pointers=[], memo=M())
    assert not s.due(K, budget=1000), "只有 1 轮：再大也没有可压的"
    assert not s.due(key(1, "ou_none"), budget=1000)
    now = [0.0]; s = SessionStore(clock=lambda: now[0]); even(s, 9)
    now[0] = 1000.0; assert s.due(K, budget=1000)
    now[0] = 1801.0
    assert not s.due(K, budget=1000) and len(s) == 1, "过期了不 due；due 只读：不续命，也不替 begin 清掉"

def test_take_keeps_recent_rounds_within_forty_percent_and_at_least_one():
    s = SessionStore(); even(s, 9)
    f = s.take(K, budget=1000)                                    # 留最近 4 轮 = 400 = 40%
    assert f.token > 0 and f.summary == "" and heads(f) == list("甲乙丙丁戊") and all(len(r) == 2 for r in f.rounds)
    f.rounds[0][0]["content"] = "改了拿到的副本"
    s.release(K, f.token)
    assert heads(s.take(K, budget=1000)) == list("甲乙丙丁戊"), "交出去的是副本"
    s = SessionStore(); even(s, 2); s.commit(K, question="大" * 300, answer="答" * 200, pointers=[], memo=M())
    assert heads(s.take(K, budget=1000)) == ["甲", "乙"], "最近一轮自己就超过 40%（500）：仍留它 1 轮"
    # take / fold 不续命、不动「最近用过」的次序
    now = [0.0]; s = SessionStore(clock=lambda: now[0], max_sessions=2); even(s, 3); fill(s, key(1, "ou_b"))
    now[0] = 1000.0
    f = s.take(K, budget=16_000, manual=True); s.release(K, f.token)
    f = s.take(K, budget=16_000, manual=True); assert s.fold(K, f.token, "摘要")
    now[0] = 1801.0
    assert not s.has_history(K)
    fill(s, key(1, "ou_c"))                                       # 第三个会话挤掉最久没用的：仍是 K
    assert K not in s._sessions and key(1, "ou_b") in s._sessions

def test_auto_take_keeps_at_most_six_rounds():
    s = SessionStore(); tiny(s, 13)                               # 13 轮很短的：合计 26，全在 40% 以内
    assert heads(s.take(K, budget=16_000)) == list(TAGS[:7]), "体积放得下也最多原样留 6 轮"
    s = SessionStore(); tiny(s, 7)
    assert not s.due(K, budget=16_000), "7 轮、体积很小：还不到该压的时候"
    assert heads(s.take(K, budget=16_000)) == [TAGS[0]], "直接取：同样只留 6 轮"

def test_manual_take_keeps_only_the_last_round():
    s = SessionStore(); even(s, 3)
    assert s.take(K, budget=16_000) is None, "自动：300 全在 40% 以内，没有可压的"
    assert heads(s.take(K, budget=16_000, manual=True)) == ["甲", "乙"]
    s = SessionStore(); even(s, 1)
    assert s.take(K, budget=16_000, manual=True) is None and s.take(key(1, "ou_none"), budget=16_000, manual=True) is None

def test_take_is_exclusive_until_fold_release_or_five_minutes():
    now = [0.0]; s = SessionStore(clock=lambda: now[0]); even(s, 9)
    f = s.take(K, budget=1000)
    assert s.take(K, budget=1000) is None and s.take(K, budget=1000, manual=True) is None and not s.due(K, budget=1000)
    s.release(K, 0); s.release(K, f.token + 1)                    # 编号对不上：什么都不做
    assert s.take(K, budget=1000) is None
    s.release(K, f.token)
    assert s.due(K, budget=1000)
    g = s.take(K, budget=1000)
    assert g.token > f.token
    s.release(K, f.token)                                         # 旧编号放不掉新的这一份
    assert s.take(K, budget=1000) is None
    now[0] = 299.0
    assert s.take(K, budget=1000) is None and not s.due(K, budget=1000)
    now[0] = 301.0                                                # 5 分钟没写回：当它没了
    assert s.due(K, budget=1000)
    h = s.take(K, budget=1000)
    assert h is not None and h.token > g.token
    assert not s.fold(K, g.token, "迟到的摘要") and s.fold(K, h.token, "摘要")

def test_fold_replaces_the_taken_rounds_with_the_summary():
    s = SessionStore(); even(s, 3)
    f = s.take(K, budget=16_000, manual=True)                     # 取走甲乙
    even(s, 1, start=3)                                           # 写摘要期间又答了一轮（丁）
    assert s.fold(K, f.token, "摘要甲")
    history, info = s.begin(K, budget=16_000)
    assert history[:2] == pair("摘要甲") and tags(history) == ["【", "丙", "丁"] and info["compacted"] is True
    assert [h["content"] for h in history[2:4]] == [TAGS[2] + "问" * 49, "答" * 50]
    assert not s.fold(K, f.token, "又写一次"), "编号写回过就作废"
    even(s, 1, start=4)
    g = s.take(K, budget=16_000, manual=True)
    assert g.summary == "摘要甲" and heads(g) == ["丙", "丁"], "再压一次：现有摘要一起交出去"

def test_fold_is_refused_after_reset_expiry_or_clear_bot():
    """压缩期间会话变了（新会话、撞窗重答、机器人改了角色、过期）：旧摘要不许写进新会话。"""
    now = [0.0]

    def taken():
        s = SessionStore(clock=lambda: now[0]); even(s, 3)
        return s, s.take(K, budget=16_000, manual=True)

    def fresh(s):
        history, info = s.begin(K, budget=16_000)
        assert tags(history) == ["丁"] and info["compacted"] is False, "新会话里没有旧摘要"

    s, f = taken(); assert s.reset(K)
    assert not s.fold(K, f.token, "旧摘要")
    even(s, 1, start=3)
    assert not s.fold(K, f.token, "旧摘要"); fresh(s)
    s, f = taken(); s.restart(K); even(s, 1, start=3)
    assert not s.fold(K, f.token, "旧摘要"); fresh(s)
    s, f = taken(); assert s.clear_bot(1) == 1; even(s, 1, start=3)
    assert not s.fold(K, f.token, "旧摘要"); fresh(s)
    s, f = taken(); now[0] = 1801.0
    assert not s.fold(K, f.token, "旧摘要"), "过期了：不写回"
    even(s, 1, start=3)                                           # 没经过 begin 的提交：换成新会话
    assert not s.fold(K, f.token, "旧摘要"); fresh(s)

def test_rounds_trimmed_during_a_fold_are_not_removed_twice():
    s = SessionStore(); even(s, 4)
    f = s.take(K, budget=16_000, manual=True)                     # 取走甲乙丙
    even(s, 2, start=4)                                           # 又答了两轮：甲…己 共 600
    assert s.begin(K, budget=400)[1]["dropped"] == 2              # 预算调小：硬裁掉甲乙（取走的 3 轮里的 2 轮）
    assert s.fold(K, f.token, "摘要甲")
    assert tags(s.begin(K, budget=16_000)[0]) == ["【", "丁", "戊", "己"], "只再删丙"
    s = SessionStore(max_rounds=4); even(s, 4)                    # 超过 max_rounds 被 commit 丢掉的也一样
    f = s.take(K, budget=16_000, manual=True)                     # 取走甲乙丙
    even(s, 2, start=4)                                           # 6 轮 > 4：commit 丢掉甲乙
    assert s.fold(K, f.token, "摘要甲")
    assert tags(s.begin(K, budget=16_000)[0]) == ["【", "丁", "戊", "己"]
    s = SessionStore(); even(s, 2)                                # 裁掉的比取走的还多：一轮都不再删，摘要照写
    f = s.take(K, budget=16_000, manual=True)                     # 取走甲
    even(s, 2, start=2)
    assert s.begin(K, budget=1)[1]["dropped"] == 3
    assert s.fold(K, f.token, "摘要甲")
    history = s.begin(K, budget=16_000)[0]
    assert history[:2] == pair("摘要甲") and tags(history) == ["【", "丁"]

def test_summary_counts_against_the_budget():
    big = "摘" * 400
    s = SessionStore(); even(s, 2)
    f = s.take(K, budget=16_000, manual=True); assert s.fold(K, f.token, big)   # 甲压进摘要，留乙
    even(s, 3, start=2)                                           # 乙丙丁戊 400，加上摘要 800
    t = SessionStore(); even(t, 4, start=1)                       # 同样的乙丙丁戊，没有摘要
    assert s.due(K, budget=900) and not t.due(K, budget=900), "摘要算进估算量：800 > 630，400 不到"
    hs, info_s = s.begin(K, budget=500)
    ht, info_t = t.begin(K, budget=500)
    assert info_t["dropped"] == 0 and info_s["dropped"] == 3, "同样的预算，有摘要的多裁几轮"
    assert tags(hs) == ["【", "戊"] and tags(ht) == list("乙丙丁戊")

def test_an_empty_summary_is_not_written_and_a_long_one_is_cut():
    s = SessionStore(); even(s, 3)
    f = s.take(K, budget=16_000, manual=True)
    assert not s.fold(K, f.token, "  \n ")
    history, info = s.begin(K, budget=16_000)
    assert tags(history) == list("甲乙丙") and info["compacted"] is False, "空摘要：不写、一轮都不删"
    g = s.take(K, budget=16_000, manual=True)
    assert g is not None, "空摘要当 release 处理：可以再取"
    assert s.fold(K, g.token, "\n" + "字" * 2000 + "\n")
    assert s._sessions[K].summary == "字" * 1500 == "字" * sessions.SUMMARY_MAX
    assert s.begin(K, budget=16_000)[0][0]["content"] == sessions.SUMMARY_LEAD + "字" * 1500

def test_summary_and_fold_stay_out_of_repr():
    assert "SENTINEL" not in repr(sessions.Fold(1, "SSENTINEL", (({"role": "user", "content": "QSENTINEL"},),)))
    s = SessionStore()
    for i in range(2):
        s.commit(K, question=f"QSENTINEL问{i}", answer="QSENTINEL答", pointers=[], memo=M())
    f = s.take(K, budget=16_000, manual=True)
    assert "QSENTINEL" not in repr(f)
    assert s.fold(K, f.token, "SSENTINEL摘要")
    s.commit(K, question="QSENTINEL再问", answer="QSENTINEL答", pointers=[], memo=M())
    g = s.take(K, budget=16_000, manual=True)
    assert g.summary == "SSENTINEL摘要" and "SENTINEL" not in repr(g)
    assert "SENTINEL" not in repr(s._sessions[K]) and "SENTINEL" not in repr(s)

# ── 会话快照：按机器人算闲置、发出存 / 删操作 ──────────
WALL0 = 1_700_000_000.0
OTHER_BOT = key(2, "ou_a")


def rig(*, keep=None, idle=None, **kw):
    """假钟 ``now``、假墙钟（跟着 ``now`` 走）、收 sink 操作的 ``ops``；``keep`` / ``idle`` 是 ``{机器人 id: 值}``，可以中途改。"""
    now, ops = [0.0], []
    keep = {} if keep is None else keep
    idle = {} if idle is None else idle
    store = SessionStore(clock=lambda: now[0], wall=lambda: WALL0 + now[0], keep_of=keep.get, idle_of=idle.get, sink=ops.append, **kw)
    return store, ops, now, keep, idle


def drops(ops):
    return [op for op in ops if isinstance(op, Drop)]


def saves(ops):
    return [op for op in ops if isinstance(op, Save)]


def kinds(ops):
    return [type(op).__name__ for op in ops]


def test_commit_emits_save_when_bot_keeps_context():
    s, ops, now, _, _ = rig(keep={1: (True, 2)})
    now[0] = 50.0
    fill(s)
    assert ops[0] == Drop(K), "新建的会话：第一个 Save 之前先删库里可能遗留的旧行"
    (op,) = saves(ops)
    assert isinstance(op, Save) and op.key == K and (op.epoch, op.version, op.used_at) == (2, 1, WALL0 + 50.0)
    assert [h["role"] for h in op.snapshot.history] == ["user", "assistant", "tool", "assistant"] and op.snapshot.history[2] == PTR
    assert op.snapshot.summary == "" and op.snapshot.compacted is False and [m.card_message_id for m in op.snapshot.memos] == ["om_c0"]
    now[0] = 80.0
    fill(s)
    assert [(o.version, o.used_at) for o in saves(ops)] == [(1, WALL0 + 50.0), (2, WALL0 + 80.0)]
    assert len(saves(ops)[1].snapshot.history) == 8 and len(saves(ops)[0].snapshot.history) == 4, "快照是发出那一刻的副本，后来的提交不改它"
    assert kinds(ops) == ["Drop", "Save", "Save"], "第二次提交接在已有的会话后面，不再先删"


def test_a_snapshot_is_a_deep_copy_of_the_session():
    s, ops, _, _, _ = rig(keep={1: (True, 0)})
    fill(s)
    snapshot = saves(ops)[0].snapshot
    snapshot.history[2]["args"]["basename"] = "改了快照"
    assert s.begin(K, budget=16_000)[0][2]["args"] == {"basename": "crm-库表结构"}, "改快照牵连不到会话"
    s._sessions[K].history[2]["args"]["basename"] = "改了会话"
    assert snapshot.history[2]["args"]["basename"] == "改了快照", "改会话牵连不到已经发出去的快照"


def test_no_save_when_bot_does_not_keep_context():
    for keep in ({1: (False, 0)}, {}):                            # keep_of 回 (False, 0) 或 None（不认识这个机器人）
        s, ops, _, _, _ = rig(keep=keep)
        even(s, 4)
        f = s.take(K, budget=16_000, manual=True)
        assert f is not None and s.fold(K, f.token, "摘要")
        even(s, 2, start=4)
        assert s.begin(K, budget=1)[1]["dropped"] > 0             # 整轮裁掉
        assert ops == []
    ops = []
    s = SessionStore(sink=ops.append)                             # 没给 keep_of：不存
    even(s, 2)
    assert ops == []
    s = SessionStore(keep_of=lambda bot: (True, 0))               # 没给 sink：什么也不发，也不出错
    even(s, 2)
    assert s.has_history(K)


def test_commit_uses_epoch_captured_at_begin():
    s, ops, _, keep, _ = rig(keep={1: (True, 3)})
    s.begin(K, budget=16_000)
    keep[1] = (True, 4)                                           # 这一问答的时候上下文代变了（取消存库又勾上之类）
    s.commit(K, question="问", answer="答", pointers=[], memo=M())
    assert [(o.epoch, o.version) for o in saves(ops)] == [(3, 1)], "带的是 begin 那一刻的代，写库时对不上就写不进去"
    s.commit(K, question="问二", answer="答二", pointers=[], memo=M("om_2"))
    assert ops[-1].epoch == 4, "没有 begin 记录的提交用当下的代"
    s.begin(K, budget=16_000)
    keep[1] = (False, 4)                                          # 答的时候被取消了存库：这一轮不存
    s.commit(K, question="问三", answer="答三", pointers=[], memo=M("om_3"))
    assert len(saves(ops)) == 2


def test_fold_and_trim_emit_save_with_increasing_version():
    s, ops, _, keep, _ = rig(keep={1: (True, 1)})
    even(s, 3)                                                    # 版本 1..3，代 1
    keep[1] = (True, 2)
    history, info = s.begin(K, budget=16_000)
    assert info["dropped"] == 0 and len(saves(ops)) == 3, "没有裁：不发"
    f = s.take(K, budget=16_000, manual=True)
    assert s.fold(K, f.token, "摘要甲")
    op = ops[-1]
    assert (op.version, op.epoch, op.snapshot.summary, op.snapshot.compacted) == (4, 2, "摘要甲", True), "fold 用 begin 刷新过的代"
    assert tags(op.snapshot.history) == ["丙"] and op.used_at == WALL0, "fold 不续命：used_at 还是最后一次 begin / commit 的"
    assert not s.fold(K, f.token, "又写一次") and len(saves(ops)) == 4, "写回失败不发"
    g = s.take(K, budget=16_000, manual=True)
    assert g is None
    even(s, 3, start=3)                                           # 版本 5..7
    history, info = s.begin(K, budget=300)                        # 丙丁戊己 400 + 摘要：预算不够，整轮裁掉
    assert info["dropped"] == 2 and tags(history) == ["【", "戊", "己"]
    op = ops[-1]
    assert op.version == 8 and tags(op.snapshot.history) == ["戊", "己"] and op.snapshot.summary == "摘要甲" and op.snapshot.compacted is False, "「压过」那句 begin 说过之后就没了"
    assert [o.version for o in saves(ops)] == [1, 2, 3, 4, 5, 6, 7, 8]
    h = s.take(K, budget=16_000, manual=True)
    assert s.fold(K, h.token, "   ") is False and len(saves(ops)) == 8, "空摘要：不写回、不发"


def test_an_unfinished_fold_or_a_discarded_commit_emits_nothing():
    s, ops, _, _, _ = rig(keep={1: (True, 0)})
    even(s, 3)
    f = s.take(K, budget=16_000, manual=True)
    s.release(K, f.token)
    assert len(saves(ops)) == 3
    s.begin(K, budget=16_000)
    s.clear_bot(1)                                                # 问答进行中机器人改了角色：这一轮丢掉，不存也不删（库里的行 update_bot 已经删了）
    s.commit(K, question="x", answer="x", pointers=[], memo=M())
    assert len(saves(ops)) == 3 and len(drops(ops)) == 1 and not s.has_history(K)


def test_a_commit_that_replaces_an_expired_session_starts_over_and_clears_the_old_row_first():
    """过期了没人 begin、直接又 commit：换成新会话。新会话版本从 1 数起，所以先发 Drop 把库里旧行删掉。"""
    s, ops, now, _, _ = rig(keep={1: (True, 0)})
    fill(s); fill(s)
    now[0] = 1801.0
    ops.clear()
    s.commit(K, question="新问", answer="新答", pointers=[], memo=M("om_new"))
    assert kinds(ops) == ["Drop", "Save"] and ops[0] == Drop(K)
    assert ops[1].version == 1 and [h["content"] for h in ops[1].snapshot.history] == ["新问", "新答"]


def test_reset_restart_stale_begin_and_eviction_emit_drop():
    for keep in ({}, {1: (True, 0)}):                             # Drop 不看 keep_of
        s, ops, now, _, _ = rig(keep=keep, max_sessions=2)
        fill(s); ops.clear()
        assert s.reset(K) and drops(ops) == [Drop(K)]
        fill(s); ops.clear()
        s.restart(K)
        assert drops(ops) == [Drop(K)]
        fill(s); ops.clear()
        now[0] = 1801.0
        assert s.begin(K, budget=16_000)[1]["expired"] is True and drops(ops) == [Drop(K)]
        s.begin(K, budget=16_000)
        assert drops(ops) == [Drop(K)], "只说一次，也只删一次"
        a, b, c = key(1, "ou_a"), key(1, "ou_b"), key(1, "ou_c")
        fill(s, a); fill(s, b); ops.clear()
        fill(s, c)                                                # 第三个挤掉最久没用的
        assert len(s) == 2 and drops(ops) == ([Drop(c)] if keep else []) + [Drop(a)], "勾了存库的话，新会话 c 自己先有一个 Drop"


def test_reset_and_restart_emit_drop_even_when_the_key_is_not_in_memory():
    """库里可能还留着它的行（预读没读成之类）：删一行很便宜，不看内存里有没有。"""
    s, ops, _, _, _ = rig()
    assert s.reset(K) is False and ops == [Drop(K)]
    s.restart(K)
    assert ops == [Drop(K), Drop(K)] and s._pending[K] == s._gen.get(1, 0), "restart 照常重新登记这一问"


def test_a_fresh_session_of_a_keeping_bot_clears_the_old_row_before_its_first_save():
    """库里遗留的旧行（版本可能更高）会让新会话的 Save 被版本规矩挡掉；先 Drop 再 Save，先进先出的写库线程里就写得进去。"""
    s, ops, now, keep, _ = rig(keep={1: (True, 2)})
    fill(s)
    assert kinds(ops) == ["Drop", "Save"] and ops[0] == Drop(K) and ops[1].key == K and ops[1].version == 1
    fill(s)
    assert kinds(ops) == ["Drop", "Save", "Save"] and ops[2].version == 2, "接在已有会话后面的提交不先删"
    ops.clear()
    now[0] = 1801.0
    fill(s)                                                       # 原来的过期了：换成新会话
    assert kinds(ops) == ["Drop", "Save"] and ops[1].version == 1
    ops.clear()
    keep[1] = (False, 2)                                          # 不存库的机器人：新会话什么也不发
    fill(s, key(1, "ou_new")); fill(s, key(1, "ou_new2"))
    assert ops == []
    keep.clear()                                                  # keep_of 不认识的机器人：也不发
    fill(s, key(1, "ou_new3"))
    assert ops == []


def test_a_preloaded_sessions_first_save_is_not_preceded_by_a_drop():
    s, ops, now, _, _ = rig(keep={1: (True, 2)})
    stored = Stored(K, Snapshot(({"role": "user", "content": "问"}, {"role": "assistant", "content": "答"}), "", (), False), WALL0 - 10.0, 2, 7)
    s.preload([stored])
    s.commit(K, question="再问", answer="再答", pointers=[], memo=M())
    assert kinds(ops) == ["Save"] and ops[0].version == 8, "读回来的会话不算新建：版本接着库里的，不先删"
    ops.clear()
    now[0] = 100.0
    assert s.begin(K, budget=1)[1]["dropped"] == 1
    assert kinds(ops) == ["Save"] and ops[0].version == 9


def test_clear_bot_emits_nothing_because_the_rows_are_deleted_with_the_bot_update():
    s, ops, _, _, _ = rig(keep={1: (True, 0)})
    fill(s); ops.clear()
    assert s.clear_bot(1) == 1 and ops == []


def test_idle_is_per_bot():
    s, ops, now, _, idle = rig(idle={1: 300.0, 2: None})
    fill(s); fill(s, OTHER_BOT)
    now[0] = 299.0
    assert s.has_history(K) and s.has_history(OTHER_BOT)
    now[0] = 400.0
    assert not s.has_history(K) and s.has_history(OTHER_BOT), "机器人 1 闲置 300 秒；机器人 2 回 None 用默认的 1800 秒"
    assert s.begin(K, budget=16_000)[1]["expired"] is True
    assert s.begin(OTHER_BOT, budget=16_000)[1]["expired"] is False
    now[0] = 400.0 + 1801.0
    assert s.begin(OTHER_BOT, budget=16_000)[1]["expired"] is True
    s = SessionStore(clock=lambda: now[0], idle=60.0, idle_of=lambda bot: None)
    now[0] = 0.0
    fill(s); now[0] = 61.0
    assert not s.has_history(K), "idle_of 回 None：用构造时给的 idle"


def test_shortened_idle_expires_existing_sessions():
    s, ops, now, _, idle = rig(idle={1: 86400.0})
    fill(s)
    now[0] = 400.0
    assert s.has_history(K)
    idle[1] = 300.0                                               # 管理员把闲置从 1 天调成 5 分钟：下一问就按过期算
    assert not s.has_history(K)
    history, info = s.begin(K, budget=16_000)
    assert history == [] and info["expired"] is True and drops(ops) == [Drop(K)]


def test_memo_expires_with_session():
    s, ops, now, _, _ = rig()
    fill(s, n=2)
    now[0] = 1800.0
    assert s.memo(K).card_message_id == "om_c1" and s.memo(K, "om_c0").card_message_id == "om_c0"
    now[0] = 1801.0
    assert s.memo(K) is None and s.memo(K, "om_c0") is None and not s.has_history(K)
    assert len(s) == 1 and ops == [], "memo / has_history 只读：不清会话、不发操作"


def test_preload_restores_history_summary_memos_and_remaining_idle():
    s, ops, now, _, _ = rig(keep={1: (True, 2)})
    stored = Stored(K, Snapshot(({"role": "user", "content": "甲" + "问" * 9}, {"role": "assistant", "content": "答"}), "摘要乙", (M("om_old"),), True), WALL0 - 600.0, 2, 5)
    assert s.preload([stored]) == 1 and len(s) == 1
    assert s.preload([stored]) == 0, "已经在内存里的 key 跳过"
    assert s.memo(K).card_message_id == "om_old" and s.has_history(K)
    now[0] = 1199.0                                               # 已经闲置了 600 秒：还剩 1200 秒
    assert s.has_history(K) and s.memo(K) is not None
    now[0] = 1201.0
    assert not s.has_history(K) and s.memo(K) is None
    now[0] = 0.0
    s = SessionStore(clock=lambda: now[0], wall=lambda: WALL0 + now[0], keep_of=lambda bot: (True, 2), sink=ops.append)
    s.preload([stored])
    history, info = s.begin(K, budget=16_000)
    assert history[:2] == pair("摘要乙") and tags(history) == ["【", "甲"] and info == {"expired": False, "dropped": 0, "compacted": True}
    assert s._sessions[K].token == 0 and s._sessions[K].folding == 0, "读回来的会话没有在途的压缩"
    s.commit(K, question="再问", answer="再答", pointers=[], memo=M("om_new"))
    assert ops[-1].version == 6 and ops[-1].epoch == 2 and ops[-1].snapshot.summary == "摘要乙" and len(ops[-1].snapshot.history) == 4, "版本接着库里的数"


def test_preload_treats_a_used_at_in_the_future_as_just_used_and_keeps_the_most_recently_used_last():
    s, ops, now, _, _ = rig(max_sessions=2)
    mk = lambda who, used_at: Stored(key(1, who), Snapshot(({"role": "user", "content": "问"}, {"role": "assistant", "content": "答"}), "", (), False), used_at, 0, 1)
    assert s.preload([mk("ou_old", WALL0 - 300), mk("ou_future", WALL0 + 500), mk("ou_mid", WALL0 - 100)]) == 2, "超过上限的：只留最近用过的"
    assert list(s._sessions) == [key(1, "ou_mid"), key(1, "ou_future")], "最近用的排在后面"
    assert drops(ops) == [Drop(key(1, "ou_old"))], "放不下的，库里那一行也该删，免得挡住以后的写"
    now[0] = 1799.0
    assert s.has_history(key(1, "ou_future"))
    now[0] = 1801.0
    assert not s.has_history(key(1, "ou_future"))


def test_sweep_drops_stale_sessions_and_emits_drop():
    s, ops, now, _, _ = rig(keep={1: (True, 0), 2: (True, 0)}, idle={1: 300.0})
    fill(s); fill(s, OTHER_BOT); ops.clear()
    now[0] = 400.0
    assert s.sweep() == 1 and ops == [Drop(K)] and len(s) == 1 and s.has_history(OTHER_BOT)
    assert s.sweep() == 0 and len(ops) == 1
    now[0] = 2000.0
    assert s.sweep() == 1 and ops[-1] == Drop(OTHER_BOT) and len(s) == 0


def test_sink_errors_are_swallowed(caplog):
    def boom(op):
        raise RuntimeError("QSENTINEL")

    s = SessionStore(keep_of=lambda bot: (True, 0), sink=boom)
    with caplog.at_level("DEBUG"):
        fill(s, n=2)                                              # 每次存都抛
        s.begin(K, budget=1)                                      # 整轮裁掉也存：同样抛
        f = s.take(K, budget=16_000, manual=True)
        assert f is None
        s.commit(K, question="再问", answer="再答", pointers=[], memo=M("om_x"))
        assert s.has_history(K) and s.memo(K).card_message_id == "om_x", "sink 抛了也照常提交"
        f = s.take(K, budget=16_000, manual=True)
        assert s.fold(K, f.token, "摘要") and s.begin(K, budget=16_000)[1]["compacted"] is True, "fold 也一样"
        assert s.reset(K) and not s.has_history(K), "删也一样"
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "RuntimeError" in text and "QSENTINEL" not in text


def test_sink_is_called_inside_the_lock_so_the_order_matches_what_happened():
    s = SessionStore(keep_of=lambda bot: (True, 0))
    seen = []
    s._sink = lambda op: seen.append((s._lock.locked(), type(op).__name__))
    fill(s); s.reset(K)
    assert seen == [(True, "Drop"), (True, "Save"), (True, "Drop")]


def test_the_epoch_taken_at_begin_goes_and_comes_with_the_begin_record():
    s, _, _, _, _ = rig(keep={1: (True, 3)}, max_sessions=3)
    for i in range(10):
        s.begin(key(1, f"ou_{i}"), budget=1)                      # 问到一半出错、没有 commit 的
    assert len(s._epochs) <= 3 and set(s._epochs) <= set(s._pending)
    fill(s); s.begin(K, budget=1)
    assert s._epochs[K] == 3
    s.commit(K, question="q", answer="a", pointers=[], memo=M())
    assert K not in s._epochs and K not in s._pending
    s.begin(K, budget=1)
    for i in range(3):                                            # 会话被 LRU 挤掉时，登记与它记的代一起走
        fill(s, key(3, f"ou_{i}"))
    assert K not in s._epochs and K not in s._pending
    s2 = SessionStore(keep_of=lambda bot: None)                   # keep_of 不认识的机器人：不记代，commit 用当下的
    s2.begin(K, budget=1)
    assert K in s2._pending and K not in s2._epochs


# ── 过期的墓碑：sweep 清掉会话之后，下一问仍说一次「已按新会话处理」 ──


def test_the_expired_note_survives_a_sweep_and_is_said_exactly_once():
    s, ops, now, _, _ = rig()
    fill(s)
    now[0] = 1801.0
    assert s.sweep() == 1 and len(s) == 0
    assert not s.has_history(K) and s.memo(K) is None, "墓碑不是会话：没有上文、没有备忘"
    history, info = s.begin(K, budget=16_000)
    assert history == [] and info == {"expired": True, "dropped": 0, "compacted": False}
    assert s.begin(K, budget=16_000)[1]["expired"] is False, "只说一次"


def test_a_stale_begin_reports_directly_and_leaves_no_tombstone_to_report_again():
    s, _, now, _, _ = rig()
    fill(s)
    now[0] = 1801.0
    assert s.begin(K, budget=16_000)[1]["expired"] is True
    assert s.sweep() == 0 and s.begin(K, budget=16_000)[1]["expired"] is False


def test_commit_reset_restart_and_clear_bot_after_a_sweep_leave_no_note():
    def swept():
        s, _, now, _, _ = rig()
        fill(s); fill(s, OTHER_BOT)
        now[0] = 1801.0
        assert s.sweep() == 2
        return s

    s = swept()
    s.commit(K, question="q", answer="a", pointers=[], memo=M())            # 没经过 begin 的提交：新会话开始了，墓碑作废
    now_history, info = s.begin(K, budget=16_000)
    assert info["expired"] is False and [h["content"] for h in now_history] == ["q", "a"]
    assert s.begin(OTHER_BOT, budget=16_000)[1]["expired"] is True, "别的 key 的墓碑不动"

    s = swept()
    assert s.reset(K) is False, "内存里本来就没有"
    assert s.begin(K, budget=16_000)[1]["expired"] is False

    s = swept()
    s.restart(K)
    assert s.begin(K, budget=16_000)[1]["expired"] is False

    s = swept()
    assert s.clear_bot(1) == 0, "返回值仍只数会话"
    assert s.begin(K, budget=16_000)[1]["expired"] is False, "停用 / 改角色之后不说「已按新会话处理」"
    assert s.begin(OTHER_BOT, budget=16_000)[1]["expired"] is True, "别的机器人的墓碑留着"


def test_tombstones_are_capped_at_max_sessions_dropping_the_oldest():
    s, _, now, _, _ = rig(max_sessions=3)
    first = [key(1, f"ou_{i}") for i in range(3)]
    second = [key(1, f"ou_{i}") for i in range(3, 6)]
    for k in first:
        fill(s, k)
    now[0] = 1801.0
    assert s.sweep() == 3
    for k in second:
        fill(s, k)
    now[0] = 3700.0
    assert s.sweep() == 3
    assert len(s._tombs) == 3
    assert [s.begin(k, budget=1)[1]["expired"] for k in first] == [False] * 3, "最早埋下的被挤掉"
    assert [s.begin(k, budget=1)[1]["expired"] for k in second] == [True] * 3


def test_a_tombstone_older_than_a_day_is_gone():
    s, _, now, _, _ = rig()
    fill(s); fill(s, OTHER_BOT)
    now[0] = 1801.0
    assert s.sweep() == 2 and len(s._tombs) == 2
    now[0] = 1801.0 + 86400.0 - 1
    s.sweep()
    assert len(s._tombs) == 2, "一天之内还留着"
    now[0] = 1801.0 + 86400.0 + 1
    s.sweep()
    assert not s._tombs
    assert s.begin(K, budget=16_000)[1]["expired"] is False


def test_a_tombstone_that_sweep_has_not_yet_pruned_does_not_report_after_a_day():
    s, _, now, _, _ = rig()
    fill(s)
    now[0] = 1801.0
    s.sweep()
    now[0] = 1801.0 + 86400.0 + 1
    assert s.begin(K, budget=16_000)[1]["expired"] is False and not s._tombs


def test_tombstones_hold_no_text_and_do_not_resurrect_a_session():
    s, ops, now, _, _ = rig(keep={1: (True, 0)})
    fill(s)
    now[0] = 1801.0
    s.sweep(); ops.clear()
    assert "字" not in repr(s._tombs) and "问" not in repr(s._tombs)
    s.begin(K, budget=16_000)
    assert len(s) == 0 and ops == [], "begin 说完墓碑什么也不发"
