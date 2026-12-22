import base64
import json
from pathlib import Path

import pytest

from canon.larkbot import frames
from canon.larkbot.frames import Frame

FIX = json.loads((Path(__file__).parent / "fixtures/larkbot/frames.json").read_text(encoding="utf-8"))
BODY = '{"schema":"2.0","header":{"event_type":"im.message.receive_v1"},"event":{"x":"中文"}}'.encode()
EVENT = Frame(
    7, 2**40 + 5, 33554678, 1,
    (("type", "event"), ("message_id", "m-1"), ("sum", "1"), ("seq", "0"), ("trace_id", "t-1")),
    payload=BODY,
)
FULL = Frame(2**63 + 1, 1, -1, 1, (("type", "event"),), "gzip", "json", b"\x00\xff", "L-9")


@pytest.mark.parametrize("name,frame", [("ping", frames.ping(33554678)), ("event", EVENT), ("full", FULL)])
def test_bytes_match_the_official_sdk(name, frame):
    raw = bytes.fromhex(FIX[name])
    assert frames.encode(frame) == raw and frames.decode(raw) == frame


def test_unknown_fields_are_skipped():
    extra = bytes.fromhex(FIX["event"]) + b"\x78\x05" + b"\x82\x01\x02ab"  # 字段 15（varint）与 16（bytes）
    assert frames.decode(extra) == EVENT


@pytest.mark.parametrize("raw", [b"\x08", b"\x2a\x05ab", b"\xff" * 11, b"\x0b"])
def test_truncated_or_garbage_raises_frameerror(raw):
    with pytest.raises(frames.FrameError):
        frames.decode(raw)


def test_ack_echoes_the_frame_and_carries_code_and_base64_data():
    a = frames.ack(EVENT, data={"toast": {"type": "info", "content": "好"}}, elapsed_ms=12)
    assert (a.seq_id, a.log_id, a.service, a.method) == (7, 2**40 + 5, 33554678, 1)
    assert a.headers == EVENT.headers + (("biz_rt", "12"),)
    body = json.loads(a.payload)
    assert body["code"] == 200 and json.loads(base64.b64decode(body["data"])) == {"toast": {"type": "info", "content": "好"}}
    assert "data" not in json.loads(frames.ack(EVENT).payload)


def test_reassembler_joins_fragments_in_seq_order_and_forgets_stale_ones():
    now = [0.0]
    r = frames.Reassembler(ttl=10, limit=2, clock=lambda: now[0])

    def part(mid, seq, data, total=2):
        return Frame(1, 1, 1, 1, (("type", "event"), ("message_id", mid), ("sum", str(total)), ("seq", str(seq))), payload=data)

    assert r.feed(EVENT) == BODY  # sum = 1：原样
    assert r.feed(part("a", 1, b"world")) is None and r.feed(part("a", 0, b"hello ")) == b"hello world"
    assert r.feed(part("b", 0, b"x")) is None
    now[0] = 11.0
    assert r.feed(part("b", 1, b"y")) is None, "超时的半截包已经丢了，后一半到了也拼不出来"
    for mid in ("c", "d", "e"):
        r.feed(part(mid, 0, b"1"))
    assert r.feed(part("c", 1, b"2")) is None, "同时在攒的超过 limit，最旧的被丢"


def _part(headers, data=b"x"):
    return Frame(1, 1, 1, 1, (("type", "event"), *headers), payload=data)


@pytest.mark.parametrize(
    "second",
    [
        (("message_id", "a"), ("sum", "3"), ("seq", "2")),  # seq 在新 sum 里合法、在老 sum 里越界：曾经 KeyError
        (("message_id", "a"), ("sum", "3"), ("seq", "1")),  # sum 变大，seq 仍在两边都合法
    ],
)
def test_reassembler_rejects_a_changed_sum_with_frameerror_and_drops_the_entry(second):
    r = frames.Reassembler()
    assert r.feed(_part((("message_id", "a"), ("sum", "2"), ("seq", "0")), b"hello ")) is None
    with pytest.raises(frames.FrameError):
        r.feed(_part(second))
    # 条目已经删了：之后同一 message_id 重新开始攒，不会和被拒之前的那一片拼在一起
    assert r.feed(_part((("message_id", "a"), ("sum", "2"), ("seq", "1")), b"world")) is None


def test_reassembler_rejects_a_sum_that_shrinks_even_when_seq_fits():
    r = frames.Reassembler()
    assert r.feed(_part((("message_id", "a"), ("sum", "3"), ("seq", "0")))) is None
    with pytest.raises(frames.FrameError):
        r.feed(_part((("message_id", "a"), ("sum", "2"), ("seq", "1"))))


@pytest.mark.parametrize("mid_header", [(), (("message_id", ""),)], ids=["missing", "empty"])
def test_reassembler_rejects_multipart_without_message_id(mid_header):
    r = frames.Reassembler()
    with pytest.raises(frames.FrameError):
        r.feed(_part(mid_header + (("sum", "2"), ("seq", "0"))))
    # 没有记下任何东西：两条互不相干的「无 id」多片消息不会撞在一起
    with pytest.raises(frames.FrameError):
        r.feed(_part(mid_header + (("sum", "2"), ("seq", "1"))))
    # 单片消息不需要 message_id
    assert r.feed(_part(mid_header + (("sum", "1"), ("seq", "0")), b"whole")) == b"whole"
    assert r.feed(_part((), b"bare")) == b"bare"
