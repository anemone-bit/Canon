"""流式推送的零件：进度口径、两种卡面（卡片实体 / IM 分段）、只推最新值的推送器。"""

import json
import logging
import threading
import time

import pytest
from larkbot_helpers import SECRET, FakeLarkHttp, wait_until

from canon.agent.chat import TextEvent, ToolEvent
from canon.larkbot import cards, live
from canon.larkbot.api import BotClient
from canon.notify.lark import LarkError

SITE = "https://kb.example.com"
TITLE = "助手"


def client(http):
    return BotClient("https://open.larksuite.com", "cli_test0001", SECRET, request=http)


def stream_board(http, *, title=TITLE, site=SITE):
    """假 Lark 上建一张流式卡、发出去，配一个 ``StreamBoard``。回 ``(board, card_id, message_id)``。"""
    http.cardkit = True
    c = client(http)
    card_id = c.create_card(cards.live_card(title, cards.NOTES["searching"]))
    mid = c.send("oc_1", "chat_id", "interactive", {"type": "card", "data": {"card_id": card_id}})
    return live.StreamBoard(c, card_id, mid, title, site=site), card_id, mid


def segment_board(http, *, title=TITLE, site=SITE):
    c = client(http)
    mid = c.send("oc_1", "chat_id", "interactive", cards.placeholder_card(title))
    return live.SegmentBoard(c, mid, title, site=site), mid


def cardkit_calls(http):
    return [(m, p, d) for m, p, d in http.calls if "/cardkit/" in p]


@pytest.fixture
def instant(monkeypatch):
    """推送间隔调成 0：autouse 夹具把它们压到一小时，要测中途推送的用例自己放开。"""
    monkeypatch.setattr(live, "STREAM_EVERY", 0.0)
    monkeypatch.setattr(live, "SEGMENT_EVERY", 0.0)


# ── 进度 ──


def test_progress_counts_like_the_web_summary():
    p = live.Progress()
    p.feed(ToolEvent("search_kb", {"query": "退款"}, "start"))
    p.feed(ToolEvent("search_kb", {"query": "退款"}, "ok"))
    p.feed(ToolEvent("get_doc", {"basename": "a"}, "start"))
    p.feed(ToolEvent("get_doc", {"basename": "a"}, "ok"))
    p.feed(ToolEvent("get_doc", {"basename": "a"}, "ok"))      # 同一篇读两次只数一篇
    p.feed(ToolEvent("get_doc", {"basename": "b"}, "error"))   # 读失败的不数
    assert p.line() == "正在查知识库… 检索 1 次 · 读了 1 篇"
    p.feed(TextEvent(""))                                      # 空增量不算开始写
    assert p.line() == "正在查知识库… 检索 1 次 · 读了 1 篇"
    p.feed(TextEvent("好"))
    assert p.line() == "正在写回答…（检索 1 次 · 读了 1 篇）"
    p.feed(ToolEvent("search_kb", {"query": "再查"}, "start"))  # 又去查了：回到「查」
    assert p.line() == "正在查知识库… 检索 2 次 · 读了 1 篇"
    p.restart()
    assert p.line() == "对话太长，正在按新会话重答…"
    p.feed(ToolEvent("search_kb", {"query": "x"}, "start"))     # 重答之后一直是 retrying
    assert p.line() == "对话太长，正在按新会话重答…（检索 1 次）"


def test_progress_ignores_other_events():
    p = live.Progress()
    p.feed(object())
    p.feed(ToolEvent("get_doc", {}, "start"))                   # 读文档的 start 不算检索
    assert p.line() == "正在查知识库…"


# ── 卡面：流式卡片实体 ──


def test_stream_board_pushes_only_what_changed_with_growing_sequence():
    http = FakeLarkHttp()
    board, cid, _ = stream_board(http)
    base = len(http.calls)
    board.show("p1", "")
    assert len(http.calls) - base == 1                           # 空正文不推：只有进度行
    board.show("p1", "你好")
    assert len(http.calls) - base == 2                           # 进度没变：只有正文
    board.show("p1", "你好")
    assert len(http.calls) - base == 2                           # 原样再来：不发
    board.show("p2", "你好啊")
    assert len(http.calls) - base == 4
    pushed = http.calls[base:]
    assert [(m, p.rsplit("/", 2)[-2]) for m, p, _ in pushed] == [("PUT", "progress"), ("PUT", "body"), ("PUT", "progress"), ("PUT", "body")]
    assert [d["sequence"] for _, _, d in pushed] == [1, 2, 3, 4]
    assert http.cards[cid]["elements"] == {"progress": "p2", "body": "你好啊"}


def test_stream_board_pushes_the_progress_line_even_if_it_equals_the_one_the_card_was_built_with():
    http = FakeLarkHttp()
    board, cid, _ = stream_board(http)
    base = len(http.calls)
    board.show(cards.NOTES["searching"], "")
    assert len(http.calls) - base == 1                           # 刚建好算「什么都没推过」


def test_a_failed_push_is_not_remembered_as_done():
    http = FakeLarkHttp()
    board, cid, _ = stream_board(http)
    http.fail(f"/cardkit/v1/cards/{cid}/elements/body", 300313)
    with pytest.raises(LarkError):
        board.show("p1", "你好")
    base = len(http.calls)
    board.show("p1", "你好")                                      # 进度已经推上去了，正文还欠着
    assert [p.rsplit("/", 2)[-2] for _, p, _ in http.calls[base:]] == ["body"]
    assert http.cards[cid]["elements"] == {"progress": "p1", "body": "你好"}


def test_a_half_written_foreign_link_is_defanged_in_every_push():
    full = "见 [官网](https://evil.example/path) 与 [[crm-库表结构#字段]]，本站 [说明](https://kb.example.com/doc/a)"
    http = FakeLarkHttp()
    stream, _cid, _ = stream_board(http, site=SITE)
    seg, _mid = segment_board(http, site=SITE)
    base = len(http.calls)
    pushed_stream: list[str] = []
    pushed_seg: list[str] = []
    for n in range(1, len(full) + 1):
        before = len(http.calls)
        stream.show("p", full[:n])
        pushed_stream += [d["content"] for _, p, d in http.calls[before:] if p.endswith("/elements/body/content")]
        before = len(http.calls)
        seg.show("p", full[:n])
        pushed_seg += [d["content"] for m, _, d in http.calls[before:] if m == "PATCH"]
    assert len(http.calls) > base and pushed_stream and pushed_seg
    for text in pushed_stream + pushed_seg:
        assert "https://evil" not in text
    assert "](https://kb.example.com/doc/a)" in pushed_stream[-1]
    assert "](https://kb.example.com/doc/a)" in pushed_seg[-1]


def test_stream_restart_replaces_the_card_and_typing_resumes():
    http = FakeLarkHttp()
    board, cid, _ = stream_board(http)
    board.show("正在写回答…", "第一遍写的")
    board.restart(cards.NOTES["overflow_retrying"])
    assert http.cards[cid]["elements"] == {"progress": "对话太长，正在按新会话重答…", "body": ""}
    assert http.cards[cid]["streaming"] is True
    board.show("对话太长，正在按新会话重答…", "新的")              # 进度行没变：只推正文
    assert http.cards[cid]["elements"] == {"progress": "对话太长，正在按新会话重答…", "body": "新的"}
    seqs = [d["sequence"] for _, _, d in cardkit_calls(http) if "sequence" in d]   # 建卡那次没有
    assert seqs == [1, 2, 3, 4]


def test_stream_restart_does_not_raise_and_logs_only_the_code(caplog):
    http = FakeLarkHttp()
    board, cid, _ = stream_board(http)
    board.show("p", "正文SENTINEL")
    http.fail(f"/cardkit/v1/cards/{cid}", 300301, "msg-secret")
    with caplog.at_level(logging.INFO, logger="canon.larkbot"):
        board.restart("再来")
    assert "300301" in caplog.text and "正文SENTINEL" not in caplog.text and TITLE in caplog.text


# ── 卡面：收尾 ──


def test_stream_finish_replaces_the_card_in_one_step():
    http = FakeLarkHttp()
    board, cid, _ = stream_board(http)
    board.show("p", "正文")
    card = cards.answer_card(TITLE, body="好", site=SITE)
    assert board.finish(card) is True and board.closed is True
    assert http.cards[cid]["streaming"] is False
    assert http.cards[cid]["card"] == cards.settled(card)
    base = len(http.calls)
    board.show("p2", "别的")
    board.restart("别的")
    assert len(http.calls) == base                               # 收尾之后什么都不发
    assert board.finish(card) is False and len(http.calls) == base


def test_stream_finish_falls_back_to_settings_off_then_im_patch():
    http = FakeLarkHttp()
    board, cid, mid = stream_board(http)
    board.show("p", "正文")
    card = cards.answer_card(TITLE, body="好", site=SITE)
    http.fail(f"/cardkit/v1/cards/{cid}", 300301, times=1)       # 整卡替换那一次被拒
    assert board.finish(card) is True
    tail = http.calls[-3:]
    assert [(m, p) for m, p, _ in tail] == [
        ("PUT", f"/open-apis/cardkit/v1/cards/{cid}"),
        ("PATCH", f"/open-apis/cardkit/v1/cards/{cid}/settings"),
        ("PATCH", f"/open-apis/im/v1/messages/{mid}"),
    ]
    seqs = [d["sequence"] for _, _, d in tail[:2]]
    assert seqs[0] < seqs[1] and seqs[0] > 2                      # 被拒的也用掉一个号，后面的接着往上
    assert json.loads(tail[2][2]["content"]) == card

    # 另起一张卡、一个新卡面：整卡替换与 IM PATCH 都被拒 → False
    board2, cid2, _ = stream_board(http)
    http.fail(f"/cardkit/v1/cards/{cid2}", 300301, times=1)
    http.fail("/im/v1/messages", 230001, times=1)
    assert board2.finish(card) is False and board2.closed is True


def test_stream_finish_failures_log_only_codes(caplog):
    http = FakeLarkHttp()
    board, cid, _ = stream_board(http)
    http.fail(f"/cardkit/v1/cards/{cid}", 300301, "SECRETMSG", times=1)
    http.fail("/im/v1/messages", 230001, "SECRETMSG", times=1)
    with caplog.at_level(logging.INFO, logger="canon.larkbot"):
        assert board.finish(cards.answer_card(TITLE, body="正文SENTINEL", site=SITE)) is False
    assert "300301" in caplog.text and "230001" in caplog.text
    assert "SECRETMSG" not in caplog.text and "正文SENTINEL" not in caplog.text


# ── 卡面：IM 分段刷新 ──


def test_segment_board_patches_the_whole_card():
    http = FakeLarkHttp()
    board, mid = segment_board(http)
    base = len(http.calls)
    board.show("正在写回答…", "你好 [x](https://evil.example/a)")
    assert len(http.calls) - base == 1
    method, path, data = http.calls[-1]
    assert (method, path) == ("PATCH", f"/open-apis/im/v1/messages/{mid}")
    assert json.loads(data["content"]) == cards.live_card(TITLE, "正在写回答…", "你好 [x](https://evil.example/a)", site=SITE, streaming=False)
    board.show("正在写回答…", "你好 [x](https://evil.example/a)")   # 原样再来：不发
    assert len(http.calls) - base == 1
    board.show("正在写回答…", "你好啊")
    assert len(http.calls) - base == 2


def test_segment_restart_puts_the_placeholder_back_and_does_not_repeat_it():
    http = FakeLarkHttp()
    board, mid = segment_board(http)
    board.show("正在写回答…", "第一遍写的")
    board.restart(cards.NOTES["overflow_retrying"])
    assert json.loads(http.calls[-1][2]["content"]) == cards.placeholder_card(TITLE, cards.NOTES["overflow_retrying"])
    base = len(http.calls)
    board.show(cards.NOTES["overflow_retrying"], "")             # 卡上已经是它
    assert len(http.calls) == base
    http.fail("/im/v1/messages", 230001, times=1)
    board.restart("再来")                                         # 不抛
    assert board.closed is False


def test_segment_finish_reports_failure():
    http = FakeLarkHttp()
    board, mid = segment_board(http)
    card = cards.answer_card(TITLE, body="好", site=SITE)
    assert board.finish(card) is True
    assert json.loads(http.calls[-1][2]["content"]) == card
    base = len(http.calls)
    board.show("p", "x")
    assert len(http.calls) == base and board.finish(card) is False

    board2, _ = segment_board(http)
    http.fail("/im/v1/messages", 230001, times=1)
    assert board2.finish(card) is False and board2.closed is True


class Abandoning:
    """包一层假 Lark：``drop`` 打开时，下一次 IM PATCH 在客户端超时放弃（Lark 那头可能晚点照样处理）；记下每次 PATCH 发出的时刻。"""

    def __init__(self, http):
        self.http = http
        self.drop = False
        self.dropped_at: float | None = None
        self.patched_at: list[float] = []

    def __call__(self, method, url, headers, body, timeout):
        if method == "PATCH" and "/im/v1/messages/" in url:
            if self.drop:
                self.drop = False
                self.dropped_at = time.monotonic()
                raise TimeoutError("read timed out")
            self.patched_at.append(time.monotonic())
        return self.http(method, url, headers, body, timeout)


def test_segment_board_waits_out_an_abandoned_patch_before_the_final_card(monkeypatch):
    monkeypatch.setattr(live, "SETTLE_SECONDS", 0.3)
    http = FakeLarkHttp()
    lark = Abandoning(http)
    board, mid = segment_board(lark)
    lark.drop = True
    with pytest.raises(LarkError) as caught:
        board.show("正在写回答…", "写到一半的正文")
    assert caught.value.code is None                              # 不知道 Lark 收没收到
    base = len(http.calls)
    board.show("正在写回答…", "写到一半的正文，又多了几个字")
    board.restart(cards.NOTES["overflow_retrying"])
    assert len(http.calls) == base, "这张卡不再中途推：路上最多一张旧卡"
    card = cards.answer_card(TITLE, body="完整的回答", site=SITE)
    assert board.finish(card) is True
    assert lark.patched_at[-1] >= lark.dropped_at + 0.3, "收尾等过了那次没回音的推送"
    last = http.sent()[-1]
    assert (last["via"], last["id"], last["content"]) == ("patch", mid, card)


def test_a_definite_rejection_does_not_freeze_the_segment_board(monkeypatch):
    monkeypatch.setattr(live, "SETTLE_SECONDS", 1.0)
    http = FakeLarkHttp()
    board, mid = segment_board(http)
    http.fail("/im/v1/messages", 230001, times=1)
    with pytest.raises(LarkError) as caught:
        board.show("正在写回答…", "写到一半的正文")
    assert caught.value.code == 230001                            # 明确被拒：Lark 不会再处理它
    base = len(http.calls)
    board.show("正在写回答…", "写到一半的正文")
    assert len(http.calls) == base + 1, "下一次照常推"
    card = cards.answer_card(TITLE, body="完整的回答", site=SITE)
    started = time.monotonic()
    assert board.finish(card) is True
    assert time.monotonic() - started < 0.5, "收尾不等"
    assert http.sent()[-1]["content"] == card


def test_every_reads_the_module_variable_each_time(monkeypatch):
    http = FakeLarkHttp()
    stream, _, _ = stream_board(http)
    seg, _ = segment_board(http)
    monkeypatch.setattr(live, "STREAM_EVERY", 7.0)
    monkeypatch.setattr(live, "SEGMENT_EVERY", 9.0)
    assert (stream.every, seg.every) == (7.0, 9.0)
    monkeypatch.setattr(live, "STREAM_EVERY", 8.0)
    assert stream.every == 8.0


# ── 推送器 ──


class FakeBoard:
    """推送器要的那一小块：不碰网络。``script`` 里每项是 ``True``（成）或要抛的异常，用完都成功。"""

    message_id = "om_fake"
    title = TITLE

    def __init__(self, every=0.0, script=()):
        self._every = every
        self.closed = False
        self.calls: list[tuple[str, str]] = []
        self.times: list[float] = []
        self._script = list(script)
        self.entered = threading.Event()
        self.asked = threading.Event()
        self.release: threading.Event | None = None

    @property
    def every(self):
        """推送线程拿到待推的值、要算还差多久才到间隔时才会读它：读到了就记一笔。"""
        self.asked.set()
        return self._every

    def show(self, progress, body):
        self.calls.append((progress, body))
        self.times.append(time.monotonic())
        self.entered.set()
        if self.release is not None and len(self.calls) == 1:
            assert self.release.wait(3)
        outcome = self._script.pop(0) if self._script else True
        if outcome is not True:
            raise outcome

    def restart(self, progress): ...

    def finish(self, card):
        return True


def test_pusher_keeps_only_the_latest_value():
    board = FakeBoard()
    board.release = threading.Event()
    pusher = live.Pusher(board)
    try:
        pusher.offer("a", "1")
        assert board.entered.wait(3)                             # 第一次已经进了 show（卡在里面）
        for name in "bcd":
            pusher.offer(name, name)
        board.release.set()
        wait_until(lambda: len(board.calls) == 2, what="第二次推送")
        assert board.calls == [("a", "1"), ("d", "d")]
    finally:
        pusher.stop()


def test_pusher_waits_for_the_interval():
    board = FakeBoard(every=3600.0)
    pusher = live.Pusher(board)
    try:
        pusher.offer("a", "1")
        assert board.asked.wait(3)                               # 推送线程已经拿到待推的值、算过间隔了
        assert board.calls == []                                 # 还没到：不推
    finally:
        started = time.monotonic()
        pusher.stop()                                            # 等待能被立刻叫醒；在途的（没有）也没推
    assert time.monotonic() - started < 1.0
    assert board.calls == []


def test_the_first_push_also_waits_and_pushes_are_spaced():
    gap = 0.2
    slack = 0.01                                                 # 计时误差的余量；只断言下界，不会抖
    board = FakeBoard(every=gap)
    constructed = time.monotonic()
    pusher = live.Pusher(board)
    try:
        pusher.offer("a", "1")
        wait_until(lambda: len(board.times) == 1, what="第一次推送")
        pusher.offer("b", "2")                                   # 第一次推完之后才来第二个
        wait_until(lambda: len(board.times) == 2, what="第二次推送")
    finally:
        pusher.stop()
    assert board.calls == [("a", "1"), ("b", "2")]
    assert board.times[0] - constructed >= gap - slack           # 第一次推送也要等满间隔
    assert board.times[1] - board.times[0] >= gap - slack        # 两次之间也隔满


def test_pusher_gives_up_after_three_failures_in_a_row():
    board = FakeBoard(script=[LarkError("x", 1)] * 3)
    pusher = live.Pusher(board)
    try:
        for n in range(1, 4):
            pusher.offer(f"p{n}", "")
            wait_until(lambda n=n: len(board.calls) >= n, what=f"第 {n} 次推送")
        wait_until(lambda: pusher.dead, what="放弃")
        pusher.offer("p4", "")
        pusher._thread.join(1)
        assert not pusher._thread.is_alive() and len(board.calls) == 3
    finally:
        pusher.stop()


def test_a_success_in_between_resets_the_failure_count():
    err = LarkError("x", 1)
    board = FakeBoard(script=[err, err, True, err, err, True])
    pusher = live.Pusher(board)
    try:
        for n in range(1, 7):
            pusher.offer(f"p{n}", "")
            wait_until(lambda n=n: len(board.calls) >= n, what=f"第 {n} 次推送")
        assert not pusher.dead
    finally:
        pusher.stop()


def test_pusher_stop_is_idempotent_and_silences_offer():
    board = FakeBoard(every=3600.0)
    pusher = live.Pusher(board)
    pusher.offer("a", "1")
    assert board.asked.wait(3)
    pusher.stop()
    pusher.stop()                                                # 幂等
    assert pusher._pending is None                               # stop 丢掉了待推的
    pusher.offer("b", "2")
    assert pusher._pending is None                               # stop 之后的 offer 什么都不存
    assert board.calls == []


def test_a_stalled_push_does_not_block_offer_or_stop(instant):
    http = FakeLarkHttp()
    board, cid, _ = stream_board(http)
    gate = http.stall("/elements/")
    pusher = live.Pusher(board)
    try:
        pusher.offer("p", "正文")
        wait_until(lambda: any("/elements/" in p for _, p, _ in http.calls), what="那次推送进了假 Lark")
        started = time.monotonic()
        for n in range(100):
            pusher.offer("p", f"正文{n}")
        assert time.monotonic() - started < 0.5
    finally:
        gate.set()
        started = time.monotonic()
        pusher.stop()
    assert time.monotonic() - started < live.PUSH_TIMEOUT + 1


def test_nothing_lands_on_the_card_after_finish(instant):
    http = FakeLarkHttp()
    board, cid, _ = stream_board(http)
    gate = http.stall("/elements/")
    shows: list[tuple[str, str]] = []
    original = board.show

    def spy(progress, body):
        original(progress, body)
        shows.append((progress, body))

    board.show = spy
    pusher = live.Pusher(board)
    card = cards.answer_card(TITLE, body="好", site=SITE)
    done: list[bool] = []
    try:
        pusher.offer("p", "正文")
        wait_until(lambda: any("/elements/" in p for _, p, _ in http.calls), what="那次推送进了假 Lark")
        finisher = threading.Thread(target=lambda: done.append(board.finish(card)))
        finisher.start()                                         # 在等推送手里的锁
        gate.set()
        finisher.join(5)
        assert done == [True]
    finally:
        gate.set()
        pusher.stop()
    assert http.cards[cid]["streaming"] is False and http.cards[cid]["card"] == cards.settled(card)
    last = cardkit_calls(http)[-1]
    assert (last[0], last[1]) == ("PUT", f"/open-apis/cardkit/v1/cards/{cid}")
    pusher2 = live.Pusher(board)                                 # 收尾之后再有人来推
    try:
        pusher2.offer("p9", "迟到的")
        wait_until(lambda: len(shows) >= 2, what="迟到的那次进了 show")
    finally:
        pusher2.stop()
    assert cardkit_calls(http)[-1] == last and http.cards[cid]["card"] == cards.settled(card)


def test_push_failures_log_only_the_code(caplog):
    board = FakeBoard(script=[LarkError("MSGSENTINEL 正文", 300317)])
    with caplog.at_level(logging.INFO, logger="canon.larkbot"):
        pusher = live.Pusher(board)
        try:
            pusher.offer("进度", "正文SENTINEL")
            wait_until(lambda: "300317" in caplog.text, what="日志里有 code")
        finally:
            pusher.stop()
    assert "正文SENTINEL" not in caplog.text and "MSGSENTINEL" not in caplog.text and TITLE in caplog.text


def test_stall_can_be_used_again_on_the_same_path_after_the_first_gate_is_released():
    http = FakeLarkHttp()
    c = client(http)
    first = http.stall("/im/v1/messages")
    first.set()
    second = http.stall("/im/v1/messages")
    done = threading.Event()
    sender = threading.Thread(target=lambda: (c.send("oc_1", "chat_id", "text", {"text": "x"}), done.set()))
    sender.start()
    try:
        wait_until(lambda: any("/im/v1/messages" in p for _, p, _ in http.calls), what="请求进了假 Lark")
        assert not done.wait(0.2)                                # 第一道放行了，第二道还卡着它
    finally:
        second.set()
        sender.join(5)
    assert done.is_set() and len(http.sent()) == 1
