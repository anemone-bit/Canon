import datetime, sqlite3, pytest
from larkbot_helpers import SECRET, base, ensure_role, make_bot
from canon.core import secretbox
from canon.larkbot import state, store

@pytest.fixture
def env(conn, tmp_path):
    ensure_role(conn, "support", ["support"]); ensure_role(conn, "dev", ["services"])
    return conn, base(tmp_path)

def test_create_reads_back_and_the_secret_is_only_ciphertext(env):
    conn, b = env
    bot = make_bot(conn, b, " 客服助手 ", roles=["support", "support"])
    assert (bot.name, bot.signature, bot.roles, bot.enabled, bot.group_enabled, bot.link_sources) == ("客服助手", "bot:客服助手", ("support",), True, False, True)
    assert bot.base_url == "https://open.larksuite.com"
    raw = conn.execute("SELECT secret_enc FROM bot").fetchone()[0]
    assert raw.startswith("v1:") and "SENTINEL" not in raw and store.secret_of(conn, b, bot.id) == SECRET
    assert "SENTINEL" not in repr(bot)

@pytest.mark.parametrize("name", ["", " ", "a b", "a:b", "a,b", "a/b", "换\n行", "x" * 31])
def test_bad_names_are_refused(env, name):
    with pytest.raises(store.BotError):
        make_bot(*env, name)

@pytest.mark.parametrize("kw", [{"platform": "slack"}, {"app_id": "cli bad"}, {"app_id": ""}, {"app_secret": ""},
                                {"app_secret": "含 空白"}, {"app_secret": "中文"}, {"app_secret": "x" * 4097},
                                {"roles": []}, {"roles": ["nope"]}, {"roles": ["support", "admin"]}])
def test_bad_fields_are_refused_without_echoing_the_secret(env, kw):
    with pytest.raises(store.BotError) as err:
        make_bot(*env, **kw)
    assert kw.get("app_secret", "@@") not in str(err.value) or not kw.get("app_secret")

def test_duplicates_conflict_and_no_master_key_cannot_save(env, tmp_path):
    conn, b = env
    make_bot(conn, b)
    with pytest.raises(store.Conflict): make_bot(conn, b, app_id="cli_other")          # 同名
    with pytest.raises(store.Conflict): make_bot(conn, b, "另一个")                     # 同 App ID
    with pytest.raises(store.SecretUnavailable): make_bot(conn, base(tmp_path, secret_key=""), "三号", app_id="cli_3")

GOOD = {"name": "客服助手", "platform": "lark", "app_id": "cli_test0001", "app_secret": SECRET, "roles": ["support"]}

@pytest.mark.parametrize("kw", [{}, {"name": "a b"}, {"platform": "slack"}, {"app_id": "cli bad"}, {"app_secret": "含 空白"},
                                {"roles": []}, {"roles": ["support", "admin"]}, {"no_key": True}, {"taken": True}])
def test_validate_new_writes_nothing_and_agrees_with_create_bot(env, tmp_path, kw):
    conn, b = env
    if kw.get("taken"): make_bot(conn, b, app_id="cli_first")                  # 名称已被占用
    if kw.get("no_key"): b = base(tmp_path, secret_key="")
    new = {**GOOD, **{k: v for k, v in kw.items() if k not in ("taken", "no_key")}}
    def outcome(fn):
        try: fn()
        except store.BotError as exc: return type(exc)
    rows = lambda: conn.execute("SELECT count(*) FROM bot").fetchone()[0]
    before = rows(); got = outcome(lambda: store.validate_new(conn, b, **new))
    assert rows() == before, "只校验，不写库"
    assert got == outcome(lambda: store.create_bot(conn, b, **new, actor="t")), "放行与否、拒成哪一种异常，都与 create_bot 一致"

def test_validate_secret_checks_a_new_secret_without_touching_the_row(env, tmp_path):
    conn, b = env
    bot = make_bot(conn, b)
    with pytest.raises(store.BotError): store.validate_secret(b, "含 空白")
    with pytest.raises(store.SecretUnavailable): store.validate_secret(base(tmp_path, secret_key=""), "NEWSECRETSENTINEL2")
    assert store.validate_secret(b, " NEWSECRETSENTINEL2 ") is None and store.secret_of(conn, b, bot.id) == SECRET

def test_update_reports_what_changed_and_a_new_secret_reencrypts(env):
    conn, b = env
    bot = make_bot(conn, b)
    got, changed = store.update_bot(conn, b, bot.id, roles=["dev"], enabled=True, app_secret="NEWSECRETSENTINEL2", actor="henry")
    assert set(changed) == {"roles", "app_secret"} and got.roles == ("dev",) and got.updated_by == "henry"
    assert store.secret_of(conn, b, bot.id) == "NEWSECRETSENTINEL2"
    assert store.update_bot(conn, b, bot.id, enabled=True, actor="henry")[1] == ()

def test_a_different_master_key_or_a_moved_ciphertext_does_not_open(env, tmp_path):
    conn, b = env
    one, two = make_bot(conn, b), make_bot(conn, b, "二号", app_id="cli_two")
    other = base(tmp_path, secret_key=secretbox.generate_key())
    assert not store.secret_ok(conn, other, one.id)
    with pytest.raises(store.SecretUnavailable): store.secret_of(conn, other, one.id)
    conn.execute("UPDATE bot SET secret_enc = (SELECT secret_enc FROM bot WHERE id = ?) WHERE id = ?", (one.id, two.id))
    assert not store.secret_ok(conn, b, two.id), "aad 绑在 App ID 上"

def test_the_viewer_comes_only_from_roles_that_still_exist(env):
    conn, b = env
    bot = make_bot(conn, b, roles=["support", "dev"])
    v = store.viewer_for(conn, bot)
    assert v.user_id == "bot:客服助手" and v.roles == ("dev", "support") and not v.write_allowed and not v.is_admin
    conn.execute("DELETE FROM role WHERE name = 'dev'")                 # 绕过接口直接删：role_scope 的行还在
    v = store.viewer_for(conn, store.get_bot(conn, bot.id))
    assert v.roles == ("support",) and not v.can_see_dir("services"), "已删角色的范围不再生效"
    conn.execute("DELETE FROM role WHERE name = 'support'")
    assert store.viewer_for(conn, store.get_bot(conn, bot.id)) is None
    assert store.bots_using_role(conn, "dev") == ["客服助手"]

def test_users_usage_and_chats(env):
    conn, b = env
    bot = make_bot(conn, b)
    day = lambda d, h=10: datetime.datetime(2026, 12, d, h, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
    assert store.touch_user(conn, bot.id, "ou_a", union_id="on_a", now=day(1)) is True
    store.set_user_name(conn, bot.id, "ou_a", "张三", now=day(1))
    assert store.touch_user(conn, bot.id, "ou_a", now=day(5)) is False and store.touch_user(conn, bot.id, "ou_a", now=day(9)) is True
    for _ in range(3): store.bump_usage(conn, bot.id, "ou_a", store.ASK, "成功", ms=1000, now=day(9))
    store.bump_usage(conn, bot.id, "ou_a", store.REPORT, "成功", now=day(9))
    assert store.usage_today(conn, bot.id, "ou_a", store.ASK, "成功", now=day(9, 23)) == 3
    assert store.usage_today(conn, bot.id, "ou_a", store.ASK, "成功", now=day(10, 1)) == 0
    (u,) = store.users(conn, bot.id, days=30, now=day(9))
    assert (u["name"], u["asks"], u["reports"], u["first_at"][:10], u["last_at"][:10]) == ("张三", 3, 1, "2026-12-01", "2026-12-09")
    assert store.note_pending_chat(conn, bot.id, "oc_g", asked_by="张三", now=day(8)) == "pending"
    store.allow_chat(conn, bot.id, "oc_g", actor="henry", now=day(9))
    assert store.chat_status(conn, bot.id, "oc_g") == "allowed" and store.note_pending_chat(conn, bot.id, "oc_g", asked_by="李四") == "allowed"
    store.delete_bot(conn, bot.id)
    assert [conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("bot_chat", "bot_user", "bot_usage_daily")] == [0, 0, 0]

def test_state_says_what_is_missing(tmp_path):
    assert state.state(base(tmp_path)).enabled
    s = state.state(base(tmp_path, lark_bots_enabled=False, secret_key="不是密钥", llm=None))
    assert not s.runnable and s.missing == ("「机器人问答」开关（系统设置里打开）", "主密钥 CANON_SECRET_KEY", "问答模型")
    s = state.state(base(tmp_path, llm=None))
    assert s.runnable and not s.enabled and s.missing == ("问答模型",)

def test_banner_names_the_enabled_bots_or_what_is_missing(env, tmp_path):
    conn, b = env
    assert state.banner(b, store.list_bots(conn)) == "Lark 机器人：已生效，启用 0 个"
    one, two = make_bot(conn, b), make_bot(conn, b, "研发助手", app_id="cli_two")
    store.update_bot(conn, b, two.id, enabled=False, actor="t")
    make_bot(conn, b, "三号", app_id="cli_3")
    assert state.banner(b, store.list_bots(conn)) == "Lark 机器人：已生效，启用 2 个（客服助手、三号）"
    assert state.banner(base(tmp_path, llm=None), []) == "Lark 机器人：没生效（缺 问答模型）"
    assert one.name in state.banner(b, [one]) and "SENTINEL" not in state.banner(b, [one])

def test_an_update_that_changes_nothing_leaves_the_row_alone(env):
    conn, b = env
    bot = make_bot(conn, b)
    got, changed = store.update_bot(conn, b, bot.id, roles=["support"], enabled=True, app_secret=SECRET, actor="henry")
    assert changed == () and got == bot and got.updated_by is None, "给了但与现在一样：不算改，不动 updated_*"
    got, changed = store.update_bot(conn, b, bot.id, enabled=False, group_enabled=True, link_sources=False, actor="henry")
    assert changed == ("enabled", "group_enabled", "link_sources") and (got.enabled, got.group_enabled, got.link_sources) == (False, True, False)
    with pytest.raises(store.NotFound): store.update_bot(conn, b, 999, enabled=True, actor="henry")
    with pytest.raises(store.NotFound): store.delete_bot(conn, 999)

def test_update_validates_a_new_secret_and_roles_before_writing_anything(env, tmp_path):
    conn, b = env
    bot = make_bot(conn, b)
    with pytest.raises(store.BotError): store.update_bot(conn, b, bot.id, enabled=False, app_secret="含 空白", actor="henry")
    with pytest.raises(store.BotError): store.update_bot(conn, b, bot.id, enabled=False, roles=["admin"], actor="henry")
    with pytest.raises(store.SecretUnavailable): store.update_bot(conn, base(tmp_path, secret_key=""), bot.id, app_secret="NEWSECRETSENTINEL2", actor="henry")
    assert store.get_bot(conn, bot.id) == bot and store.secret_of(conn, b, bot.id) == SECRET

def test_a_secret_that_cannot_be_opened_is_replaced_even_with_the_same_text(env, tmp_path):
    conn, b = env
    bot = make_bot(conn, b)
    other = base(tmp_path, secret_key=secretbox.generate_key())
    _, changed = store.update_bot(conn, other, bot.id, app_secret=SECRET, actor="henry")
    assert changed == ("app_secret",) and store.secret_ok(conn, other, bot.id) and not store.secret_ok(conn, b, bot.id)

def test_the_open_id_is_recorded_without_counting_as_an_admin_change(env):
    conn, b = env
    bot = make_bot(conn, b)
    assert bot.open_id == ""
    store.set_open_id(conn, bot.id, "ou_bot")
    got = store.get_bot(conn, bot.id)
    assert got.open_id == "ou_bot" and got.updated_by is None

def test_the_user_list_keeps_people_without_usage_and_a_failed_name_lookup_keeps_the_old_name(env):
    conn, b = env
    bot = make_bot(conn, b)
    day = lambda d: datetime.datetime(2026, 12, d, 10, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
    store.touch_user(conn, bot.id, "ou_old", now=day(1)); store.touch_user(conn, bot.id, "ou_new", now=day(8))
    store.set_user_name(conn, bot.id, "ou_old", "张三", now=day(1))
    store.bump_usage(conn, bot.id, "ou_old", store.ASK, "出错", now=day(1))                 # 区间之外
    store.bump_usage(conn, bot.id, "ou_new", store.ASK, "被拒", now=day(8))
    assert [(u["open_id"], u["asks"]) for u in store.users(conn, bot.id, days=7, now=day(9))] == [("ou_new", 1), ("ou_old", 0)]
    assert [u["asks"] for u in store.users(conn, bot.id, days=30, now=day(9))] == [1, 1]
    store.set_user_name(conn, bot.id, "ou_old", "", now=day(9))
    assert store.user_name(conn, bot.id, "ou_old") == "张三" and store.user_name(conn, bot.id, "ou_nobody") == ""
    assert store.touch_user(conn, bot.id, "ou_old", now=day(12)) is False, "取不到也更新了 name_at：不连着重试"

def test_a_failed_name_is_retried_after_an_hour_and_a_found_one_after_a_week(env):
    conn, b = env
    bot = make_bot(conn, b)
    t0 = datetime.datetime(2026, 12, 1, 10, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
    at = lambda **kw: t0 + datetime.timedelta(**kw)
    assert store.NAME_RETRY_HOURS == 1 and store.NAME_REFRESH_DAYS == 7
    assert store.touch_user(conn, bot.id, "ou_f", now=t0) is True
    store.set_user_name(conn, bot.id, "ou_f", "", now=t0)                       # 取不到：存空串，name_at 更新
    assert store.touch_user(conn, bot.id, "ou_f", now=at(minutes=59)) is False
    assert store.touch_user(conn, bot.id, "ou_f", now=at(minutes=61)) is True
    store.touch_user(conn, bot.id, "ou_g", now=t0); store.set_user_name(conn, bot.id, "ou_g", "张三", now=t0)
    assert store.touch_user(conn, bot.id, "ou_g", now=at(hours=2)) is False, "取到名字的不按 1 小时重取"
    assert store.touch_user(conn, bot.id, "ou_g", now=at(days=6)) is False
    assert store.touch_user(conn, bot.id, "ou_g", now=at(days=8)) is True
    store.set_user_name(conn, bot.id, "ou_g", "", now=at(days=8))               # 刷新失败：名字留着，仍按 7 天
    assert store.user_name(conn, bot.id, "ou_g") == "张三"
    assert store.touch_user(conn, bot.id, "ou_g", now=at(days=8, hours=2)) is False
    assert store.touch_user(conn, bot.id, "ou_g", now=at(days=16)) is True

def test_names_to_fill_are_the_nameless_and_due_newest_first_up_to_the_batch(env):
    conn, b = env
    bot = make_bot(conn, b)
    t0 = datetime.datetime(2026, 12, 1, 10, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
    at = lambda **kw: t0 + datetime.timedelta(**kw)
    for n in range(25):
        store.touch_user(conn, bot.id, f"ou_{n:02d}", now=at(minutes=n))      # 都没取过姓名；ou_24 最近
    assert store.NAME_FILL_BATCH == 20
    got = store.names_to_fill(conn, bot.id, now=at(days=1))
    assert got == [f"ou_{n:02d}" for n in range(24, 4, -1)], "按最近一次使用倒序、最多一批"
    assert store.names_to_fill(conn, bot.id, limit=3, now=at(days=1)) == ["ou_24", "ou_23", "ou_22"]
    store.set_user_name(conn, bot.id, "ou_24", "张三", now=t0)                  # 有名字的不取
    store.set_user_name(conn, bot.id, "ou_23", "", now=at(days=1, minutes=-30))  # 半小时前刚失败的不取
    store.set_user_name(conn, bot.id, "ou_22", "", now=at(days=1, minutes=-90))  # 一个半小时前失败的取
    assert store.names_to_fill(conn, bot.id, limit=3, now=at(days=1)) == ["ou_21", "ou_20", "ou_19"], "没取过的排在前面；失败过的（ou_22）排在它们后面"
    other = make_bot(conn, b, "二号", app_id="cli_test0002")
    assert store.names_to_fill(conn, other.id, now=at(days=1)) == [], "只看这个机器人自己的使用者"

def test_names_to_fill_tries_the_never_tried_first_then_the_oldest_attempt_so_nobody_starves(env):
    """最近活跃、一直取不到的人不能每一轮都占满一批，把没取过的人（或更早失败的人）挡在外面。"""
    conn, b = env
    bot = make_bot(conn, b)
    t0 = datetime.datetime(2026, 12, 1, 10, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
    at = lambda **kw: t0 + datetime.timedelta(**kw)
    for n in range(20):                                                       # 20 个最近活跃的，几个小时前取失败过
        store.touch_user(conn, bot.id, f"ou_busy{n:02d}", now=at(days=1, minutes=n))
        store.set_user_name(conn, bot.id, f"ou_busy{n:02d}", "", now=at(days=1, hours=-2, minutes=n))
    for n in range(5):                                                        # 5 个更早来过、一次都没取过的
        store.touch_user(conn, bot.id, f"ou_new{n}", now=at(minutes=n))
    got = store.names_to_fill(conn, bot.id, now=at(days=1, hours=2))
    assert len(got) == store.NAME_FILL_BATCH
    assert got[:5] == [f"ou_new{n}" for n in (4, 3, 2, 1, 0)], "没取过的先取（它们之间按最近使用倒序）"
    assert got[5:] == [f"ou_busy{n:02d}" for n in range(15)], "其余按上次尝试的先后、最早的先"
    store.set_user_name(conn, bot.id, "ou_busy00", "", now=at(days=1, hours=2))       # 刚又失败一次：排到最后（也还不到重试的时候）
    assert "ou_busy00" not in store.names_to_fill(conn, bot.id, now=at(days=1, hours=2, minutes=1))

def test_pending_chats_come_first_and_allowing_a_missing_chat_is_not_found(env):
    conn, b = env
    bot = make_bot(conn, b)
    day = lambda d: datetime.datetime(2026, 12, d, 10, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
    store.note_pending_chat(conn, bot.id, "oc_1", asked_by="张三", now=day(1))
    store.note_pending_chat(conn, bot.id, "oc_2", asked_by="李四", now=day(2))
    store.allow_chat(conn, bot.id, "oc_1", actor="henry", now=day(3))
    assert store.note_pending_chat(conn, bot.id, "oc_2", asked_by="王五", name="研发群", now=day(4)) == "pending"
    rows = store.list_chats(conn, bot.id)
    assert [(c["chat_id"], c["status"], c["name"], c["asked_by"]) for c in rows] == [("oc_2", "pending", "研发群", "李四"), ("oc_1", "allowed", "", "张三")]
    store.allow_chat(conn, bot.id, "oc_1", actor="someone-else", now=day(5))
    assert conn.execute("SELECT decided_by FROM bot_chat WHERE chat_id = 'oc_1'").fetchone()[0] == "henry"
    with pytest.raises(store.NotFound): store.allow_chat(conn, bot.id, "oc_none", actor="henry")
    store.remove_chat(conn, bot.id, "oc_2"); store.remove_chat(conn, bot.id, "oc_2")
    assert [c["chat_id"] for c in store.list_chats(conn, bot.id)] == ["oc_1"]

def test_usage_days_are_beijing_days(env):
    conn, b = env
    bot = make_bot(conn, b)
    utc = lambda d, h: datetime.datetime(2026, 12, d, h, tzinfo=datetime.timezone.utc)
    store.bump_usage(conn, bot.id, "ou_a", store.ASK, "成功", ms=5, now=utc(9, 15))            # 北京时间 12-09 23:00
    store.bump_usage(conn, bot.id, "ou_a", store.ASK, "成功", ms=7, now=utc(9, 16))            # 北京时间 12-10 00:00
    assert store.usage_today(conn, bot.id, "ou_a", store.ASK, "成功", now=utc(9, 15)) == 1
    assert store.usage_today(conn, bot.id, "ou_a", store.ASK, "成功", now=utc(9, 17)) == 1
    assert conn.execute("SELECT day, n, ms_sum FROM bot_usage_daily ORDER BY day").fetchall()[1][:] == ("2026-12-10", 1, 7)

def test_a_deleted_bots_id_is_never_reused(env):
    conn, b = env
    one, two = make_bot(conn, b), make_bot(conn, b, "二号", app_id="cli_two")
    store.delete_bot(conn, two.id)
    three = make_bot(conn, b, "三号", app_id="cli_3")
    assert three.id > two.id > one.id, "contribution.bot_id 没有外键：id 被复用，已删机器人的贡献就会算到新机器人头上"


# ── 每个机器人自己的四项设置 ──

IDLE_BAD = "闲置时长要是 5 到 10080 之间的整数（分钟）"
TEXT_FIELDS = [("help_text", "帮助文案"), ("extra_prompt", "补充提示词")]

def add_session(conn, bot_id, open_id="ou_a", chat_id="", epoch=0):
    conn.execute("INSERT INTO bot_session (bot_id, chat_id, open_id, epoch, payload, used_at, version) VALUES (?,?,?,?,?,?,?)",
                 (bot_id, chat_id, open_id, epoch, "v1:密文", 1.0, 1))

def session_count(conn, bot_id):
    return conn.execute("SELECT count(*) FROM bot_session WHERE bot_id = ?", (bot_id,)).fetchone()[0]

def epoch_of(conn, bot_id):
    return conn.execute("SELECT context_epoch FROM bot WHERE id = ?", (bot_id,)).fetchone()[0]

def test_new_bot_has_default_options(env):
    conn, b = env
    bot = make_bot(conn, b)
    assert (bot.keep_context, bot.idle_minutes, bot.help_text, bot.extra_prompt, bot.context_epoch) == (False, 30, "", "", 0)
    assert (store.IDLE_MIN_MINUTES, store.IDLE_MAX_MINUTES, store.IDLE_DEFAULT_MINUTES, store.TEXT_MAX) == (5, 10080, 30, 2000)

def test_create_with_options_reads_them_back(env):
    conn, b = env
    bot = make_bot(conn, b, keep_context=True, idle_minutes=120, help_text="  你好  ", extra_prompt="简短")
    assert (bot.keep_context, bot.idle_minutes, bot.help_text, bot.extra_prompt, bot.context_epoch) == (True, 120, "你好", "简短", 0)
    assert store.get_bot(conn, bot.id) == bot

def test_update_options_reports_changed_fields(env):
    conn, b = env
    bot = make_bot(conn, b)
    got, changed = store.update_bot(conn, b, bot.id, keep_context=True, idle_minutes=120, help_text="你好", extra_prompt="简短", actor="henry")
    assert changed == ("keep_context", "idle_minutes", "help_text", "extra_prompt")
    assert (got.keep_context, got.idle_minutes, got.help_text, got.extra_prompt, got.updated_by) == (True, 120, "你好", "简短", "henry")
    again, none = store.update_bot(conn, b, bot.id, keep_context=True, idle_minutes=120, help_text=" 你好\n", extra_prompt="简短", actor="x")
    assert none == () and again == got, "给了但与现在一样（清理之后一样也算）：不算改、不动 updated_*"
    _, changed = store.update_bot(conn, b, bot.id, help_text="", actor="henry")
    assert changed == ("help_text",) and store.get_bot(conn, bot.id).help_text == "", "传空串 = 清掉"

@pytest.mark.parametrize("bad", [4, 0, -1, 10081, True, False, "30", 30.0])
def test_idle_minutes_bounds(env, bad):
    conn, b = env
    bot = make_bot(conn, b)
    with pytest.raises(store.BotError) as err:
        store.update_bot(conn, b, bot.id, idle_minutes=bad, actor="t")
    assert str(err.value) == IDLE_BAD and err.value.status == 422
    with pytest.raises(store.BotError) as err:
        make_bot(conn, b, "二号", app_id="cli_two", idle_minutes=bad)
    assert str(err.value) == IDLE_BAD
    assert store.get_bot(conn, bot.id) == bot and conn.execute("SELECT count(*) FROM bot").fetchone()[0] == 1

@pytest.mark.parametrize("ok", [5, 10080, 30])
def test_idle_minutes_edges_pass(env, ok):
    conn, b = env
    bot = make_bot(conn, b, idle_minutes=ok)
    assert bot.idle_minutes == ok

@pytest.mark.parametrize("field,label", TEXT_FIELDS)
def test_text_normalized_and_limited(env, field, label):
    conn, b = env
    bot = make_bot(conn, b)
    def put(text):
        return store.update_bot(conn, b, bot.id, actor="t", **{field: text})[0]
    assert getattr(put("  第一行\r\n第二行  "), field) == "第一行\n第二行"
    assert getattr(put("甲\r乙\r\n丙"), field) == "甲\n乙\n丙", "单独的 \\r 也归成 \\n"
    assert getattr(put("   "), field) == ""
    assert getattr(put("a\tb\nc"), field) == "a\tb\nc"
    assert getattr(put("字" * 2000), field) == "字" * 2000
    assert getattr(put("  " + "字" * 2000 + "  "), field) == "字" * 2000, "长度按去掉首尾空白之后算"
    for text, why in (("字" * 2001, f"{label}最多 2000 个字"), ("a\x07b", f"{label}不能含控制字符"), ("a\x00b", f"{label}不能含控制字符"),
                      ("a\x7fb", f"{label}不能含控制字符"), ("\x0b甲", f"{label}不能含控制字符"), ("甲\x1f", f"{label}不能含控制字符")):
        with pytest.raises(store.BotError) as err:
            put(text)
        assert str(err.value) == why and text not in str(err.value) and err.value.status == 422
        with pytest.raises(store.BotError) as err:
            make_bot(conn, b, "二号", app_id="cli_two", **{field: text})
        assert str(err.value) == why
    with pytest.raises(store.BotError):
        put(123)
    assert getattr(store.get_bot(conn, bot.id), field) == "字" * 2000, "被拒的不写"

def test_options_never_reach_repr(env):
    conn, b = env
    bot = make_bot(conn, b, help_text="HELPSENTINEL", extra_prompt="PROMPTSENTINEL")
    assert "SENTINEL" not in repr(bot) and "SENTINEL" not in str(bot)

def test_role_change_bumps_epoch_and_deletes_sessions(env):
    conn, b = env
    one, two = make_bot(conn, b), make_bot(conn, b, "二号", app_id="cli_two")
    add_session(conn, one.id); add_session(conn, one.id, "ou_b", "oc_g"); add_session(conn, two.id)
    got, changed = store.update_bot(conn, b, one.id, roles=["dev"], actor="t")
    assert changed == ("roles",) and got.context_epoch == 1 and epoch_of(conn, one.id) == 1
    assert session_count(conn, one.id) == 0 and session_count(conn, two.id) == 1 and epoch_of(conn, two.id) == 0

def test_a_pure_role_reorder_is_no_change_and_keeps_epoch_and_sessions(env):
    """角色是一组（``check_roles`` 去重、排序）：换个顺序、写重复都不算改角色，不加代、不删会话。"""
    conn, b = env
    bot = make_bot(conn, b, roles=["support", "dev"])
    assert bot.roles == ("dev", "support")
    add_session(conn, bot.id); add_session(conn, bot.id, "ou_b", "oc_g")
    got, changed = store.update_bot(conn, b, bot.id, roles=["support", "dev"], actor="t")
    assert changed == () and got.roles == ("dev", "support") and got.context_epoch == 0
    assert epoch_of(conn, bot.id) == 0 and session_count(conn, bot.id) == 2
    got, changed = store.update_bot(conn, b, bot.id, roles=["dev", "support", "dev"], actor="t")
    assert changed == () and epoch_of(conn, bot.id) == 0 and session_count(conn, bot.id) == 2
    got, changed = store.update_bot(conn, b, bot.id, roles=["support"], actor="t")
    assert changed == ("roles",) and epoch_of(conn, bot.id) == 1 and session_count(conn, bot.id) == 0, "真改了才加代"

def test_disable_and_keep_context_off_bump_epoch(env):
    conn, b = env
    bot = make_bot(conn, b, keep_context=True)
    add_session(conn, bot.id)
    store.update_bot(conn, b, bot.id, help_text="x", idle_minutes=60, group_enabled=True, link_sources=False, actor="t")
    assert epoch_of(conn, bot.id) == 0 and session_count(conn, bot.id) == 1, "只改文字 / 时长 / 群 / 出处：不动会话"
    store.update_bot(conn, b, bot.id, keep_context=False, actor="t")
    assert epoch_of(conn, bot.id) == 1 and session_count(conn, bot.id) == 0
    add_session(conn, bot.id, epoch=1)
    store.update_bot(conn, b, bot.id, keep_context=True, actor="t")
    assert epoch_of(conn, bot.id) == 1 and session_count(conn, bot.id) == 1, "假→真不清"
    store.update_bot(conn, b, bot.id, enabled=False, actor="t")
    assert epoch_of(conn, bot.id) == 2 and session_count(conn, bot.id) == 0
    add_session(conn, bot.id, epoch=2)
    store.update_bot(conn, b, bot.id, enabled=True, actor="t")
    assert epoch_of(conn, bot.id) == 2 and session_count(conn, bot.id) == 1, "重新启用不清"
    store.update_bot(conn, b, bot.id, enabled=True, keep_context=True, actor="t")
    assert epoch_of(conn, bot.id) == 2, "没变就是没变"

def test_one_update_bumps_the_epoch_once(env):
    conn, b = env
    bot = make_bot(conn, b, keep_context=True)
    store.update_bot(conn, b, bot.id, roles=["dev"], enabled=False, keep_context=False, actor="t")
    assert epoch_of(conn, bot.id) == 1

def test_an_update_in_a_callers_transaction_does_not_nest_or_commit(env):
    conn, b = env
    bot = make_bot(conn, b)
    add_session(conn, bot.id)
    conn.execute("BEGIN IMMEDIATE")
    store.update_bot(conn, b, bot.id, roles=["dev"], actor="t")
    assert conn.in_transaction, "调用方开的事务由调用方收"
    assert epoch_of(conn, bot.id) == 1 and session_count(conn, bot.id) == 0
    conn.rollback()
    assert store.get_bot(conn, bot.id).roles == ("support",) and epoch_of(conn, bot.id) == 0 and session_count(conn, bot.id) == 1, "整组一起回滚"

def test_an_update_on_its_own_commits_and_leaves_no_open_transaction(env):
    conn, b = env
    bot = make_bot(conn, b)
    add_session(conn, bot.id)
    store.update_bot(conn, b, bot.id, roles=["dev"], actor="t")
    assert not conn.in_transaction
    other = sqlite3.connect(conn.execute("PRAGMA database_list").fetchone()["file"])
    try:
        assert other.execute("SELECT context_epoch FROM bot WHERE id = ?", (bot.id,)).fetchone()[0] == 1
        assert other.execute("SELECT count(*) FROM bot_session").fetchone()[0] == 0, "别的连接也看得到：真提交了"
    finally:
        other.close()

def test_a_refused_update_writes_nothing_and_keeps_the_sessions(env):
    conn, b = env
    bot = make_bot(conn, b)
    add_session(conn, bot.id)
    for kw in ({"idle_minutes": 3}, {"help_text": "字" * 2001}, {"extra_prompt": "a\x07"}):
        with pytest.raises(store.BotError):
            store.update_bot(conn, b, bot.id, roles=["dev"], actor="t", **kw)
    assert store.get_bot(conn, bot.id) == bot and session_count(conn, bot.id) == 1 and epoch_of(conn, bot.id) == 0
    assert not conn.in_transaction

def test_delete_bot_cascades_sessions(env):
    conn, b = env
    one, two = make_bot(conn, b), make_bot(conn, b, "二号", app_id="cli_two")
    add_session(conn, one.id); add_session(conn, two.id)
    store.delete_bot(conn, one.id)
    assert session_count(conn, one.id) == 0 and session_count(conn, two.id) == 1
