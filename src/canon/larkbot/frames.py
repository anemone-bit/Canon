"""长连接的帧：编码、解码、心跳帧、回执帧、分片合包。纯函数，不碰网络。

帧是 protobuf（proto2）的 ``pbbp2.Frame``，字段很少，这里手写编解码，不引 protobuf 运行时：

    1 SeqID uint64 · 2 LogID uint64 · 3 service int32 · 4 method int32（以上必填）
    5 headers repeated Header{1 key string, 2 value string}
    6 payload_encoding string · 7 payload_type string · 8 payload bytes · 9 LogIDNew string

字节与官方 SDK（lark-oapi 1.9.0）逐字节一致，基准在 ``tests/fixtures/larkbot/frames.json``。
"""

from __future__ import annotations

import base64
import dataclasses
import json
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

CONTROL, DATA = 0, 1

_U64 = (1 << 64) - 1
_VARINT_MAX = 10  # 64 位 varint 最多 10 个字节

# wire type
_VARINT, _I64, _LEN, _I32 = 0, 1, 2, 5


class FrameError(ValueError):
    """帧解不开：截断、乱码、字段的 wire type 不对。"""


@dataclass(frozen=True, slots=True)
class Frame:
    seq_id: int = 0
    log_id: int = 0
    service: int = 0
    method: int = 0
    headers: tuple[tuple[str, str], ...] = ()
    payload_encoding: str = ""
    payload_type: str = ""
    payload: bytes = b""
    log_id_new: str = ""

    def header(self, key: str, default: str = "") -> str:
        for k, v in self.headers:
            if k == key:
                return v
        return default


# ── 编码 ─────────────────────────────────────────────────────────


def _varint(value: int) -> bytes:
    value &= _U64  # int32 负数按 64 位补码写，10 个字节
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _tag(field: int, wire: int) -> bytes:
    return _varint(field << 3 | wire)


def _bytes_field(field: int, data: bytes) -> bytes:
    return _tag(field, _LEN) + _varint(len(data)) + data


def _header(key: str, value: str) -> bytes:
    return _bytes_field(1, key.encode("utf-8")) + _bytes_field(2, value.encode("utf-8"))


def encode(frame: Frame) -> bytes:
    """字段号 1–4 总是写（哪怕是 0），5 按 headers 逐个写，6–9 非空才写。"""
    out = bytearray()
    out += _tag(1, _VARINT) + _varint(frame.seq_id)
    out += _tag(2, _VARINT) + _varint(frame.log_id)
    out += _tag(3, _VARINT) + _varint(frame.service)
    out += _tag(4, _VARINT) + _varint(frame.method)
    for key, value in frame.headers:
        out += _bytes_field(5, _header(key, value))
    if frame.payload_encoding:
        out += _bytes_field(6, frame.payload_encoding.encode("utf-8"))
    if frame.payload_type:
        out += _bytes_field(7, frame.payload_type.encode("utf-8"))
    if frame.payload:
        out += _bytes_field(8, frame.payload)
    if frame.log_id_new:
        out += _bytes_field(9, frame.log_id_new.encode("utf-8"))
    return bytes(out)


# ── 解码 ─────────────────────────────────────────────────────────


def _read_varint(raw: bytes, pos: int) -> tuple[int, int]:
    value = shift = 0
    for i in range(_VARINT_MAX):
        if pos + i >= len(raw):
            raise FrameError("帧被截断了（varint）")
        b = raw[pos + i]
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value & _U64, pos + i + 1
        shift += 7
    raise FrameError("varint 超过 10 个字节")


def _fields(raw: bytes) -> list[tuple[int, int, Any]]:
    """把一段 protobuf 拆成 (字段号, wire type, 值)；长度型的值是 bytes。"""
    out: list[tuple[int, int, Any]] = []
    pos = 0
    while pos < len(raw):
        key, pos = _read_varint(raw, pos)
        field, wire = key >> 3, key & 7
        if field == 0:
            raise FrameError("字段号是 0")
        if wire == _VARINT:
            value, pos = _read_varint(raw, pos)
        elif wire == _LEN:
            length, pos = _read_varint(raw, pos)
            if pos + length > len(raw):
                raise FrameError("帧被截断了（长度字段）")
            value, pos = raw[pos : pos + length], pos + length
        elif wire in (_I64, _I32):
            size = 8 if wire == _I64 else 4
            if pos + size > len(raw):
                raise FrameError("帧被截断了（定长字段）")
            value, pos = raw[pos : pos + size], pos + size
        else:
            raise FrameError(f"不支持的 wire type {wire}")
        out.append((field, wire, value))
    return out


def _int32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - (1 << 32) if value >= 1 << 31 else value


def _text(value: bytes) -> str:
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        raise FrameError("字符串不是 UTF-8") from None


_KNOWN_WIRE = {1: _VARINT, 2: _VARINT, 3: _VARINT, 4: _VARINT, 5: _LEN, 6: _LEN, 7: _LEN, 8: _LEN, 9: _LEN}


def _decode_header(raw: bytes) -> tuple[str, str]:
    key = value = ""
    for field, wire, data in _fields(raw):
        if field in (1, 2):
            if wire != _LEN:
                raise FrameError("帧头的 key / value 不是字符串")
            if field == 1:
                key = _text(data)
            else:
                value = _text(data)
    return key, value


def decode(raw: bytes) -> Frame:
    """不认识的字段号按 wire type 跳过；截断、乱码 → ``FrameError``。"""
    seq_id = log_id = service = method = 0
    headers: list[tuple[str, str]] = []
    payload_encoding = payload_type = log_id_new = ""
    payload = b""
    for field, wire, value in _fields(bytes(raw)):
        expected = _KNOWN_WIRE.get(field)
        if expected is None:
            continue
        if wire != expected:
            raise FrameError(f"字段 {field} 的 wire type 不对")
        if field == 1:
            seq_id = value
        elif field == 2:
            log_id = value
        elif field == 3:
            service = _int32(value)
        elif field == 4:
            method = _int32(value)
        elif field == 5:
            headers.append(_decode_header(value))
        elif field == 6:
            payload_encoding = _text(value)
        elif field == 7:
            payload_type = _text(value)
        elif field == 8:
            payload = bytes(value)
        elif field == 9:
            log_id_new = _text(value)
    return Frame(seq_id, log_id, service, method, tuple(headers), payload_encoding, payload_type, payload, log_id_new)


# ── 心跳与回执 ───────────────────────────────────────────────────


def ping(service_id: int) -> Frame:
    return Frame(service=service_id, method=CONTROL, headers=(("type", "ping"),))


def ack(frame: Frame, *, code: int = 200, data: dict | None = None, elapsed_ms: int = 0) -> Frame:
    """回执：原帧照抄（与官方 SDK 一样只换 payload），帧头末尾加 ``biz_rt``。

    payload 是 JSON ``{"code": code}``，``data`` 不是 None 时再加 ``"data": base64(JSON(data))``——
    卡片回调的 toast / 换卡就放在 data 里。
    """
    body: dict[str, Any] = {"code": code}
    if data is not None:
        body["data"] = base64.b64encode(json.dumps(data, ensure_ascii=False).encode("utf-8")).decode("ascii")
    return dataclasses.replace(
        frame,
        headers=frame.headers + (("biz_rt", str(elapsed_ms)),),
        payload=json.dumps(body, ensure_ascii=False).encode("utf-8"),
    )


# ── 分片合包 ─────────────────────────────────────────────────────


class Reassembler:
    """一条消息太大时 Lark 会分成几帧发（帧头 ``sum`` / ``seq`` / ``message_id``），这里攒齐了再拼。"""

    def __init__(self, *, ttl: float = 10.0, limit: int = 64, clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl = ttl
        self._limit = limit
        self._clock = clock
        # message_id → (第一片到达的时刻, 片数, {seq: 数据})；按到达先后排
        self._pending: OrderedDict[str, tuple[float, int, dict[int, bytes]]] = OrderedDict()

    def feed(self, frame: Frame) -> bytes | None:
        """``sum`` ≤ 1 → 直接回 payload；否则按 message_id 攒，齐了按 seq 拼好回；
        超过 ttl 没齐的、超过 limit 个在攒的，丢最旧的。
        多片却没有 message_id、或同一 message_id 的 sum 前后对不上 → FrameError（后一种同时丢掉已攒的那份）。"""
        try:
            total = int(frame.header("sum", "1") or "1")
            seq = int(frame.header("seq", "0") or "0")
        except ValueError:
            raise FrameError("帧头的 sum / seq 不是数字") from None
        if total <= 1:
            return frame.payload
        if not 0 <= seq < total:
            raise FrameError("帧头的 seq 超出 sum")
        mid = frame.header("message_id")
        if not mid:
            raise FrameError("多片消息没有 message_id，没法安全合包")
        now = self._clock()
        self._expire(now)
        entry = self._pending.get(mid)
        if entry is not None and entry[1] != total:  # sum 一致了，上面的 seq < total 就等于 seq < want
            del self._pending[mid]
            raise FrameError("同一 message_id 的分片 sum 前后对不上")
        if entry is None:
            entry = (now, total, {})
            self._pending[mid] = entry
            while len(self._pending) > self._limit:
                self._pending.popitem(last=False)
            if mid not in self._pending:
                return None
        _, want, parts = entry
        parts[seq] = frame.payload
        if len(parts) < want:
            return None
        del self._pending[mid]
        return b"".join(parts[i] for i in range(want))

    def _expire(self, now: float) -> None:
        while self._pending:
            mid, (started, _, _) = next(iter(self._pending.items()))
            if now - started <= self._ttl:
                return
            del self._pending[mid]
