import re
import json, pytest
from canon.larkbot import cards, store
from canon.larkbot.cards import Source

SITE = "https://kb.example.com"

@pytest.mark.parametrize("raw,kept,gone", [
    ("<at id=all></at> 大家好", "＜at id=all>＜/at> 大家好", "<"),
    ("见 [原文](https://kb.example.com/doc/a#b)", "[原文](https://kb.example.com/doc/a#b)", None),
    ("见 [原文](https://KB.example.com/doc/a)", "[原文](https://KB.example.com/doc/a)", None),
    ("见 [原文](https://kb.example.com.evil.com/x)", "见 原文", "evil.com"),
    ("见 [原文](https://kb.example.com@evil.com/x)", "见 原文", "evil.com"),
    ("见 [原文](http://kb.example.com/doc/a)", "见 原文", "http://kb"),
    ("见 [原文](https://kb.example.com:8443/doc/a)", "见 原文", ":8443"),
    ("见 [原文](//kb.example.com/x) [二](javascript:alert(1)) [三](/doc/x)", "见 原文 二 三", "javascript"),
    ("图 ![示意](https://evil.com/a.png)", "图 示意", "evil.com"),
    ("裸地址 https://evil.com/x 与 https://kb.example.com/doc/a", "https://kb.example.com/doc/a", "https://evil.com"),
    ("依据见 [[crm-库表结构#客户表]] 与 [[README]]", "依据见 「crm-库表结构 · 客户表」 与 「README」", "[["),
])
def test_sanitize(raw, kept, gone):
    out = cards.sanitize(raw, site=SITE)
    assert kept in out and (gone is None or gone not in out)

def test_sanitize_without_a_site_keeps_no_link_and_truncates_long_text():
    assert cards.sanitize("[a](https://kb.example.com/x)") == "a"
    out = cards.sanitize("字" * 5000, site=SITE)
    assert out.endswith("…（回答较长，已截断）") and len(out) == 3000 + len("…（回答较长，已截断）")

def test_the_answer_card_shows_body_sources_flags_and_two_buttons():
    card = cards.answer_card("客服助手", body="退款审核分两级 [[a#b]]", site=SITE, sources=[
        Source("付款与退款-速览", "退款审核", True, False), Source("REQ-939", None, False, False), Source("account", None, True, True)])
    text = cards.texts(card)
    assert text.startswith("客服助手") and "退款审核分两级 「a · b」" in text and "只基于本机器人可见的知识库内容" in text
    assert "出处" in text and "1. " in text and "⚠ 未核实" in text and "⚠ 超过 90 天未核对" in text
    assert f"{SITE}/doc/%E4%BB%98%E6%AC%BE%E4%B8%8E%E9%80%80%E6%AC%BE-%E9%80%9F%E8%A7%88#%E9%80%80%E6%AC%BE%E5%AE%A1%E6%A0%B8" in json.dumps(card, ensure_ascii=False)
    assert cards.actions(card) == [{"a": "report"}, {"a": "new"}] and cards.color(card) == "blue"

@pytest.mark.parametrize("kw,present,absent", [
    ({"link_sources": False}, "付款与退款-速览", "kb.example.com/doc"),
    ({"site": ""}, "付款与退款-速览", "/doc/"),
    ({"can_report": False}, "新会话", "报告缺陷"),
    ({"group": True}, "本群所有成员可见", None),
    ({"no_basis": True, "sources": []}, "没有在本机器人可见的范围里找到依据", "出处"),
    ({"unsourced": 2}, "有 2 处引用没能对上本次检索，请以原文为准", None),
    ({"top_notes": ["距上次提问已超过 30 分钟，已按新会话处理"], "foot_notes": ["对话较长，较早的几轮已不再带入；发「新会话」可以重新开始"]}, "已按新会话处理", None),
    ({"degraded": "deadline", "hits": [{"basename": "命中一"}, {"basename": "命中二"}]}, "查得太久，先给出已找到的", None),
])
def test_answer_card_variants(kw, present, absent):
    args = {"body": "正文", "site": SITE, "sources": [Source("付款与退款-速览", None, True, False)], **kw}
    card = cards.answer_card("客服助手", **args)
    blob = cards.texts(card) + json.dumps(card, ensure_ascii=False)
    assert present in blob and (absent is None or absent not in blob)
    if kw.get("degraded") or kw.get("no_basis"):
        assert cards.color(card) == "orange"

def test_lists_are_capped_at_eight_and_the_card_stays_under_30_kb():
    many = [Source(f"文档{i}", "小节" * 200, True, False) for i in range(40)]
    card = cards.answer_card("客服助手", body="字" * 3000, site=SITE, sources=many, degraded="max_steps", hits=[{"basename": "命" * 500}] * 40)
    assert cards.texts(card).count("文档") <= 8 and len(json.dumps(card, ensure_ascii=False).encode()) <= 30_000

def test_names_in_the_source_list_are_sanitized_too():
    card = cards.answer_card("客服助手", body="x", site=SITE, sources=[Source("a<at id=all></at>", "b](https://evil.com)", True, False)])
    blob = json.dumps(card, ensure_ascii=False)
    assert "<at" not in blob and "](https://evil.com" not in blob
    assert "b］（https:" in cards.texts(card) and "https://evil.com" not in blob, "括号换成全角，`](` 截不断链接；名字里的裸地址也插了零宽空格"

def test_placeholder_note_and_uuid():
    assert "正在查知识库…" in cards.texts(cards.placeholder_card("客服助手")) and cards.actions(cards.placeholder_card("客服助手")) == []
    assert "这次没答上来，稍后再试" in cards.texts(cards.note_card("客服助手", cards.NOTES["failed"], color="red"))
    u = cards.reply_uuid("cli_a", "om_1", "ph")
    assert len(u) == 40 and u == cards.reply_uuid("cli_a", "om_1", "ph") != cards.reply_uuid("cli_a", "om_1", "ans")
    assert set(cards.HINTS) >= {"p2p_only", "chat_pending", "text_only", "too_long", "busy", "rate", "queue_full", "new_session", "no_report", "no_llm", "no_scope", "form_failed"}
    assert "usage" not in cards.HINTS and "expired" not in cards.NOTES, "帮助文案与过期说明随机器人的设置变，不再是固定文案"

def _bot(**kw):
    return store.Bot(1, "客服助手", "lark", "cli_a", ("support",), True, False, True, "", "t", "2026-12-11T10:00:00+08:00", None, None, **kw)

def test_duration_text():
    got = [cards.duration_text(m) for m in (5, 30, 60, 90, 1440, 2880, 10080)]
    assert got == ["5 分钟", "30 分钟", "1 小时", "90 分钟", "1 天", "2 天", "7 天"]
    assert cards.duration_text(120) == "2 小时" and cards.duration_text(1500) == "25 小时"

def test_usage_text_default_and_custom():
    default = cards.usage_text(_bot())
    assert default.startswith(cards.USAGE_BODY + "\n\n")
    assert default.endswith("不保存对话内容：上下文只在内存里，闲置 30 分钟或服务重启后清空；另外记录使用次数与你的 Lark 姓名。")
    custom = cards.usage_text(_bot(help_text="请直接提问", keep_context=True, idle_minutes=120))
    assert custom == "请直接提问\n\n对话上下文会加密保存，闲置 2 小时后删除，服务重启也能接着聊；另外记录使用次数与你的 Lark 姓名。"
    assert cards.USAGE_BODY not in custom
    # 不存库的自定义文案、存库的默认文案：只有末尾那句随「存不存库」与闲置时长变
    assert cards.usage_text(_bot(help_text="x", idle_minutes=1440)).endswith("闲置 1 天或服务重启后清空；另外记录使用次数与你的 Lark 姓名。")
    assert cards.usage_text(_bot(keep_context=True)).startswith(cards.USAGE_BODY + "\n\n对话上下文会加密保存，闲置 30 分钟后删除")

def test_expired_note_names_the_real_idle_time():
    assert cards.expired_note(30) == "距上次提问已超过 30 分钟，已按新会话处理"
    assert cards.expired_note(120) == "距上次提问已超过 2 小时，已按新会话处理"
    assert cards.expired_note(10080) == "距上次提问已超过 7 天，已按新会话处理"

# ── 修复轮 1：每个 https?: 单独判断；保留的链接地址必须干净 ──

@pytest.mark.parametrize("raw,site,own", [
    ("见https://a.com/x和https://evil.com/y", "", None),
    ("https://a.com,https://evil.com", "", None),
    ("参考https://kb.example.com/doc/a以及https://evil.com/p", SITE, "https://kb.example.com/doc/a"),
    ("（https://kb.example.com/doc/a）https://evil.com", SITE, "https://kb.example.com/doc/a"),
    ("[https://a.com中https://evil.com](https://evil.com)", SITE, None),
    ("HTTPS://kb.example.com/doc/a与HTTP://evil.com/p", SITE, "HTTPS://kb.example.com/doc/a"),
])
def test_every_address_in_a_run_of_text_is_judged_on_its_own(raw, site, own):
    out = cards.sanitize(raw, site=site)
    assert "https://evil.com" not in out and "HTTP://evil.com" not in out
    if own is not None:
        assert own in out


def test_a_source_name_with_two_addresses_is_defanged_at_both():
    card = cards.answer_card("客服助手", body="x", site=SITE, sources=[Source("见https://a.com/x和https://evil.com/y", None, True, False)])
    blob = json.dumps(card, ensure_ascii=False)
    assert "https://evil.com" not in blob and "https://a.com" not in blob


@pytest.mark.parametrize("raw", [
    "[x](https://kb.example.com/(a)https://evil.com)",
    "[x](https://kb.example.com/a][y](https://evil.com))",
    "[x](https://kb.example.com/a<b)",
    "[x](https://kb.example.com/a https://kb.example.com/b)",
    "[x](https://kb.example.com/a?u=https://evil.com)",
])
def test_a_link_address_that_smuggles_in_brackets_or_a_second_address_is_dropped(raw):
    out = cards.sanitize(raw, site=SITE)
    assert "https://evil.com" not in out and "](" not in out and "https://kb.example.com/(" not in out
    assert out.startswith("x")


def test_a_clean_own_site_link_is_still_kept_verbatim():
    link = "[原文](https://kb.example.com/doc/%E5%85%A5#%E5%87%BA)"
    assert cards.sanitize(f"见 {link}", site=SITE) == f"见 {link}"

# ── 修复轮 2：主机段只在 ASCII 空白与 / ? # 处终止；拼接处不能长出新链接 ──

@pytest.mark.parametrize("raw", [
    "https://kb.example.com\\@evil.com/x",
    "https://kb.example.com\x85@evil.com/x",
    "https://kb.example.com @evil.com/x",
    "https://kb.example.com\x0b@evil.com/x",
    "https://kb.example.com\x1f@evil.com/x",
])
def test_a_host_run_that_holds_a_backslash_or_a_unicode_space_is_not_taken_for_our_site(raw):
    out = cards.sanitize(raw, site=SITE)
    assert "https:​//kb.example.com" in out and "https://kb.example.com" not in out


def test_an_own_site_address_followed_by_ascii_whitespace_or_a_slash_is_kept():
    raw = "a https://kb.example.com\nb https://kb.example.com\tc https://kb.example.com d https://kb.example.com/doc/x\r\n"
    assert cards.sanitize(raw, site=SITE) == raw


@pytest.mark.parametrize("site", [SITE, ""])
@pytest.mark.parametrize("raw", [
    "[z][(http:evil.com)](y)",
    "[z][](y)(http:evil.com)",
    "[z][(//evil.com/x)](y)",
    "[z][(javascript:alert(1))](y)",
    "[z]![](y)(http:evil.com)",
    "[z][[a]](http:evil.com)",
])
def test_dropping_a_link_never_joins_its_neighbours_into_a_new_one(raw, site):
    out = cards.sanitize(raw, site=site)
    assert "](" not in out and out.lstrip("[").startswith("z")


def test_a_bare_address_that_only_appears_once_a_link_is_dropped_is_still_defanged():
    out = cards.sanitize("https:[//evil.com](y) 与 https://[x](y)evil.com", site=SITE)
    assert "https://evil.com" not in out and "https://x" not in out and "](" not in out


def test_an_own_site_link_right_next_to_a_dropped_one_stays_and_the_other_is_text():
    out = cards.sanitize("[a](https://kb.example.com/doc/x)[b](https://evil.com)", site=SITE)
    assert out == "[a](https://kb.example.com/doc/x)b"


def test_forged_placeholder_characters_in_the_input_do_nothing():
    assert cards.sanitize("a0b", site=SITE) == "a0b"
    out = cards.sanitize("7 [a](https://kb.example.com/doc/x) 0", site=SITE)
    assert out == "7 [a](https://kb.example.com/doc/x) 0"

# ── 修复轮 3：截断之后再拆一次裸地址；私用区字符在第一步之前剔除 ──

def test_a_cut_that_lands_inside_our_own_host_leaves_no_shorter_host_unguarded():
    text = "字" * (cards.BODY_MAX - 21) + "https://kb.example.com/doc/x"
    out = cards.sanitize(text, site=SITE)
    assert out.endswith("…（回答较长，已截断）") and "https://kb.example.co" not in out
    assert "https:\u200b//kb.example.co" in out


def test_a_cut_that_lands_exactly_after_our_whole_host_keeps_it():
    out = cards.sanitize("字" * (cards.BODY_MAX - 22) + "https://kb.example.com/doc/x", site=SITE)
    assert out == "字" * (cards.BODY_MAX - 22) + "https://kb.example.com" + cards.NOTES["truncated"]


def test_a_kept_link_cut_in_the_middle_has_its_address_defanged():
    out = cards.sanitize("字" * (cards.BODY_MAX - 25) + "[a](https://kb.example.com/doc/x)", site=SITE)
    assert out.endswith("…（回答较长，已截断）") and "https://kb.example.co" not in out
    assert "[a](https:\u200b//kb.example.co" in out


def test_halving_the_body_of_an_oversized_card_defangs_an_address_it_cuts_through():
    k = 1400
    body = "字" * k + SITE + "/doc/x" + "字" * (k + 14)   # 对半砍的切点正好落在 https://kb.example.co 之后
    card = cards.answer_card("客服助手", body=body, site=SITE, link_sources=False, sources=[Source("名" * 950, None, True, False)] * 8)
    blob = json.dumps(card, ensure_ascii=False)
    assert len(blob.encode()) <= 30_000 and "…（回答较长，已截断）" in blob
    assert "https:\u200b//kb.example.co" in blob, "正文确实被对半砍、而且切点在本站地址里"
    assert re.search(r"https://kb\.example\.co(?!m)", blob) is None


@pytest.mark.parametrize("raw,expected", [
    ("!\ue000[a](https://kb.example.com/x.png)", "a"),
    ("[\ue000[a]]", "「a」"),
    ("!\ue001[a](https://evil.com/x.png)", "a"),
])
def test_forged_placeholder_characters_cannot_split_a_token_past_the_earlier_steps(raw, expected):
    assert cards.sanitize(raw, site=SITE) == expected


def test_report_form_and_done_cards():
    form = cards.report_form("客服助手", docs=["a<b", "c"], question="怎么 <at id=all></at>")
    text = cards.texts(form)
    assert "报告缺陷" in text and "a＜b" in text and "不针对某一篇（库里缺内容）" in text and all(label in text for _, label in cards.REPORT_TYPES)
    assert "我问的是：怎么 ＜at id=all>＜/at>" in text and "<at" not in json.dumps(form, ensure_ascii=False) and cards.actions(form) == [{"a": "report_submit"}]
    assert "我问的是" not in cards.texts(cards.report_form("客服助手", docs=[]))
    assert "已提交，编号 #12。审核人处理后会更新知识库" in cards.texts(cards.report_done("客服助手", 12))


def _form_parts(form):
    """表单里的组件（只为认回调里 ``form_value`` 的键与选项的值——那是 ``cards`` 与 ``report.submit`` 之间的约定，``texts`` 看不到）。"""
    nodes = list(cards._walk(form))
    return [n for n in nodes if n.get("tag") == "select_static"], [n for n in nodes if n.get("tag") == "input"]


def test_report_form_component_names_are_the_form_value_keys_and_option_values_stay_verbatim():
    selects, inputs = _form_parts(cards.report_form("客服助手", docs=["a<b", "c"], question="q"))
    target, kind = selects
    assert (target["name"], kind["name"], inputs[0]["name"]) == ("target", "type", "desc")
    assert [o["value"] for o in target["options"]] == ["a<b", "c", cards.NONE_TARGET], "值是 basename 原样，显示的字才净化"
    assert [o["value"] for o in kind["options"]] == [k for k, _ in cards.REPORT_TYPES] and kind["initial_option"] == "error"
    assert "initial_option" not in target, "有引用的文档时不替人选"


def test_report_form_without_docs_defaults_to_not_about_one_doc_and_clips_a_long_question():
    selects, inputs = _form_parts(cards.report_form("客服助手", docs=[]))
    assert selects[0]["initial_option"] == cards.NONE_TARGET and [o["value"] for o in selects[0]["options"]] == [cards.NONE_TARGET]
    assert not inputs[0].get("default_value")
    long = _form_parts(cards.report_form("客服助手", docs=[], question="问" * 5000))[1][0]
    assert long["default_value"].startswith("我问的是：") and len(long["default_value"]) <= long["max_length"]


def test_report_done_is_green_and_carries_no_markup():
    done = cards.report_done("客服助手", 7)
    assert cards.color(done) == "green" and "<" not in json.dumps(done)


# ── 流式卡：进度行、两种卡面、收尾 ──


def test_progress_line_wording():
    assert cards.progress_line(0, 0) == "正在查知识库…"
    assert cards.progress_line(2, 1) == "正在查知识库… 检索 2 次 · 读了 1 篇"
    assert cards.progress_line(0, 1) == "正在查知识库… 读了 1 篇"
    assert cards.progress_line(3, 2, writing=True) == "正在写回答…（检索 3 次 · 读了 2 篇）"
    assert cards.progress_line(0, 0, writing=True) == "正在写回答…"
    assert cards.progress_line(1, 0, retrying=True) == "对话太长，正在按新会话重答…（检索 1 次）"
    assert cards.progress_line(0, 0, writing=True, retrying=True) == "对话太长，正在按新会话重答…"


def test_live_card_shapes():
    c = cards.live_card("助手", "正在查知识库…")
    assert c["config"] == {"streaming_mode": True, "update_multi": True, "streaming_config": cards.STREAMING_CONFIG}
    assert c["body"]["elements"] == [
        {"tag": "markdown", "content": "正在查知识库…", "element_id": "progress"},
        {"tag": "markdown", "content": "", "element_id": "body"},
    ]
    seg = cards.live_card("助手", "正在写回答…", "见 [x](https://evil.example/a)", site="https://kb.example.com", streaming=False)
    assert "config" not in seg and len(seg["body"]["elements"]) == 2
    assert "](https://evil" not in json.dumps(seg, ensure_ascii=False)
    assert cards.live_card("助手", cards.NOTES["searching"], streaming=False) == cards.placeholder_card("助手")


def test_settled_turns_streaming_off_without_touching_the_original():
    card = cards.answer_card("助手", body="好")
    done = cards.settled(card)
    assert done["config"] == {"update_multi": True, "streaming_mode": False} and "config" not in card
    assert done["body"] == card["body"] and done["header"] == card["header"]
