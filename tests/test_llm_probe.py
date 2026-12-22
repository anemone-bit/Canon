"""模型「测试」按钮背后的探测：一个小请求、失败变结果而不是异常、没注入 provider 时短超时不重试。"""

from conftest import ScriptedProvider, text_turn
from canon.agent.llm import probe as P
from canon.agent.llm.base import ProviderError
from canon.core.config import LlmSettings

LLM = LlmSettings(provider="openai", base_url=None, api_key="sk-x", model="m9")


def test_a_reply_means_ok_and_one_small_request_was_sent():
    fake = ScriptedProvider(text_turn("ok"))
    result = P.probe(LLM, provider=fake)
    assert (result.ok, result.model, result.kind) == (True, "m9", None) and result.ms >= 0
    assert fake.calls == 1 and fake.seen[0]["tools"] == [] and [m.content for m in fake.seen[0]["messages"]] == ["ping"]


def test_the_stream_is_closed_after_the_first_delta():
    closed = []

    class Endless:
        def stream(self, **kw):
            try:
                while True:
                    yield from text_turn("ok")
            finally:
                closed.append(True)

    assert P.probe(LLM, provider=Endless()).ok and closed == [True]


def test_a_provider_error_comes_back_as_a_result_not_an_exception():
    class Refuses:
        def stream(self, **kw):
            raise ProviderError("模型请求失败：模型服务拒绝了密钥（HTTP 401）", status=401, kind="auth")
            yield

    result = P.probe(LLM, provider=Refuses())
    assert (result.ok, result.kind, result.status, result.reason) == (False, "auth", 401, "模型请求失败：模型服务拒绝了密钥（HTTP 401）")


def test_an_unknown_provider_name_is_a_failed_result_too():
    bad = LlmSettings(provider="gemini", base_url=None, api_key="sk-x", model="m")
    result = P.probe(bad)
    assert (result.ok, result.kind) == (False, "other") and "不认识的接入方式" in result.reason


def test_without_an_injected_provider_it_builds_one_with_a_short_timeout_and_no_retries(monkeypatch):
    seen = {}
    monkeypatch.setattr(P, "provider_for", lambda llm, **kw: seen.update(kw) or ScriptedProvider(text_turn("ok")))
    assert P.probe(LLM).ok and seen == {"timeout": 15.0, "max_retries": 0}
