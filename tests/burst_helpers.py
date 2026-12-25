"""一波同时到的请求：试错限流的用例共用。"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from canon.identity import auth


def burst[T](n: int, send: Callable[[], T]) -> list[T]:
    """``n`` 个线程对齐了一起发，按发起的顺序返回结果。"""
    gate = threading.Barrier(n)

    def one(_: int) -> T:
        gate.wait()
        return send()

    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(one, range(n)))


def slow_verify(monkeypatch, seconds: float = 0.05) -> list[str]:
    """验密码放慢到线上的量级（夹具里的哈希快得撞不上），返回一本流水：每验一次记一笔。"""
    real, calls = auth.verify_password, []

    def slow(password_hash, password):
        calls.append(password)
        time.sleep(seconds)
        return real(password_hash, password)

    monkeypatch.setattr(auth, "verify_password", slow)
    return calls
