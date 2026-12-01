import os
from types import SimpleNamespace

import pytest

from governed_metrics_agent.llm.base import Message
from governed_metrics_agent.llm.fake import FakeProvider
from governed_metrics_agent.llm.xai import (
    MissingAPIKeyError,
    XAIProvider,
    usage_from_response,
)


def test_fake_provider_returns_configured_reply_and_usage() -> None:
    prompt = "hello " * 20
    provider = FakeProvider(replies={prompt: "world"}, cached_input_tokens=2)
    result = provider.complete(
        [Message(role="user", content=prompt)],
        model="grok-4.3",
    )
    assert result.text == "world"
    assert result.usage.model == "grok-4.3"
    assert result.usage.input_tokens >= 1
    assert result.usage.cached_input_tokens == 2
    assert result.usage.output_tokens >= 1
    assert result.usage.latency_ms >= 0
    assert result.usage.billed_usd is None
    assert len(provider.calls) == 1


def test_xai_provider_requires_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    with pytest.raises(MissingAPIKeyError, match="console.x.ai"):
        XAIProvider()


def test_xai_provider_uses_injected_client() -> None:
    captured = {}

    class FakeClient:
        class responses:
            @staticmethod
            def create(**kwargs):
                captured.update(kwargs)
                return SimpleNamespace(
                    output_text="ok",
                    usage=SimpleNamespace(
                        input_tokens=10,
                        output_tokens=3,
                        input_tokens_details=SimpleNamespace(cached_tokens=4),
                        output_tokens_details=SimpleNamespace(reasoning_tokens=1),
                        cost_in_usd_ticks=20_000_000,  # $0.002
                    ),
                )

    provider = XAIProvider(client=FakeClient())
    result = provider.complete(
        [Message(role="system", content="sys"), Message(role="user", content="q")],
        model="grok-4.7",
        prompt_cache_key="eval-batch",
        reasoning_effort="none",
    )
    assert result.text == "ok"
    assert captured["model"] == "grok-4.7"
    assert captured["prompt_cache_key"] == "eval-batch"
    assert captured["reasoning"] == {"effort": "none"}
    assert captured["input"][0]["role"] == "system"
    assert result.usage.input_tokens == 10
    assert result.usage.cached_input_tokens == 4
    assert result.usage.output_tokens == 3
    assert result.usage.reasoning_tokens == 1
    assert result.usage.billed_usd == pytest.approx(0.002)
    assert result.usage.latency_ms >= 0


def test_usage_from_response_accepts_chat_completions_shape() -> None:
    response = {
        "usage": {
            "prompt_tokens": 8,
            "completion_tokens": 2,
            "prompt_tokens_details": {"cached_tokens": 5},
            "cost_in_usd_ticks": 10_000_000_000,  # $1.00
        }
    }
    usage = usage_from_response("grok-4.3", response, latency_ms=12.5)
    assert usage.input_tokens == 8
    assert usage.cached_input_tokens == 5
    assert usage.output_tokens == 2
    assert usage.billed_usd == pytest.approx(1.0)
    assert usage.latency_ms == 12.5


def test_xai_provider_does_not_read_env_when_client_injected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Even if a key is accidentally set, tests should be able to inject a client.
    monkeypatch.setenv("XAI_API_KEY", "should-not-be-used")

    class FakeClient:
        class responses:
            @staticmethod
            def create(**kwargs):
                return SimpleNamespace(output_text="x", usage=None)

    provider = XAIProvider(client=FakeClient())
    result = provider.complete([Message(role="user", content="q")], model="grok-4.3")
    assert result.text == "x"
    # And we never print or log the env value.
    assert os.environ.get("XAI_API_KEY") == "should-not-be-used"
