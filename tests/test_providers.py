"""Mocked tests for OpenAI, Anthropic, Gemini, and config-driven swaps.

These tests inject fake clients. They do not call a live API and do not
need (or read, beyond a dummy value we set ourselves) any API key.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from governed_metrics_agent.llm.anthropic_provider import (
    AnthropicProvider,
    usage_from_anthropic,
)
from governed_metrics_agent.llm.base import Message
from governed_metrics_agent.llm.errors import MissingAPIKeyError
from governed_metrics_agent.llm.factory import (
    bind_role,
    load_models_config,
    make_provider,
)
from governed_metrics_agent.llm.gemini_provider import GeminiProvider, usage_from_gemini
from governed_metrics_agent.llm.openai_provider import OpenAIProvider
from governed_metrics_agent.llm.xai import XAIProvider


def _messages() -> list[Message]:
    return [
        Message(role="system", content="You route questions."),
        Message(role="user", content="What is GMV?"),
    ]


class _OpenAICompatClient:
    def __init__(self, text: str = "ok", usage: Any | None = "default") -> None:
        self.captured: dict[str, Any] = {}
        if usage == "default":
            usage = SimpleNamespace(
                input_tokens=12,
                output_tokens=4,
                input_tokens_details=SimpleNamespace(cached_tokens=3),
                output_tokens_details=SimpleNamespace(reasoning_tokens=1),
            )
        self._usage = usage
        self._text = text

        outer = self

        class responses:  # noqa: N801
            @staticmethod
            def create(**kwargs):
                outer.captured.update(kwargs)
                return SimpleNamespace(output_text=outer._text, usage=outer._usage)

        self.responses = responses


class _AnthropicClient:
    def __init__(self) -> None:
        self.captured: dict[str, Any] = {}

        outer = self

        class messages:  # noqa: N801
            @staticmethod
            def create(**kwargs):
                outer.captured.update(kwargs)
                return SimpleNamespace(
                    content=[SimpleNamespace(type="text", text="REFUSE")],
                    usage=SimpleNamespace(
                        input_tokens=20,
                        output_tokens=5,
                        cache_read_input_tokens=8,
                        cache_creation_input_tokens=0,
                    ),
                )

        self.messages = messages


class _GeminiClient:
    def __init__(self) -> None:
        self.captured: dict[str, Any] = {}

        outer = self

        class models:  # noqa: N801
            @staticmethod
            def generate_content(**kwargs):
                outer.captured.update(kwargs)
                return SimpleNamespace(
                    text='{"sql": "SELECT 1"}',
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=30,
                        cached_content_token_count=10,
                        candidates_token_count=6,
                        thoughts_token_count=2,
                    ),
                )

        self.models = models


def test_openai_provider_requires_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(MissingAPIKeyError, match="OPENAI_API_KEY"):
        OpenAIProvider()


def test_anthropic_provider_requires_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(MissingAPIKeyError, match="ANTHROPIC_API_KEY"):
        AnthropicProvider()


def test_gemini_provider_requires_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with pytest.raises(MissingAPIKeyError, match="GEMINI_API_KEY"):
        GeminiProvider()


def test_openai_provider_uses_injected_client() -> None:
    client = _OpenAICompatClient(text='{"route": "sql"}')
    provider = OpenAIProvider(client=client)
    result = provider.complete(
        _messages(),
        model="gpt-6-luna",
        prompt_cache_key="metrics-v1",
        reasoning_effort="low",
    )
    assert result.text == '{"route": "sql"}'
    assert client.captured["model"] == "gpt-6-luna"
    assert client.captured["prompt_cache_key"] == "metrics-v1"
    assert client.captured["reasoning"] == {"effort": "low"}
    assert result.usage.model == "gpt-6-luna"
    assert result.usage.input_tokens == 12
    assert result.usage.cached_input_tokens == 3
    assert result.usage.output_tokens == 4
    assert result.usage.reasoning_tokens == 1
    assert result.usage.billed_usd is None  # OpenAI does not send xAI ticks
    assert result.usage.latency_ms >= 0


def test_anthropic_provider_uses_injected_client() -> None:
    client = _AnthropicClient()
    provider = AnthropicProvider(client=client)
    result = provider.complete(
        _messages(),
        model="claude-haiku-5-5",
        prompt_cache_key="ignored-by-anthropic",
    )
    assert result.text == "REFUSE"
    assert client.captured["model"] == "claude-haiku-5-5"
    assert client.captured["system"] == "You route questions."
    assert client.captured["messages"][0]["role"] == "user"
    # prompt_cache_key is accepted for interface compatibility, not sent.
    assert "prompt_cache_key" not in client.captured
    # input_tokens is the full prompt, including the cache-read portion.
    assert result.usage.input_tokens == 28
    assert result.usage.cached_input_tokens == 8
    assert result.usage.output_tokens == 5
    assert result.usage.model == "claude-haiku-5-5"


def test_gemini_provider_uses_injected_client() -> None:
    client = _GeminiClient()
    provider = GeminiProvider(client=client)
    result = provider.complete(
        _messages(),
        model="gemini-3.1-flash-lite",
        prompt_cache_key="ignored-by-gemini",
    )
    assert result.text == '{"sql": "SELECT 1"}'
    assert client.captured["model"] == "gemini-3.1-flash-lite"
    contents = client.captured["contents"]
    assert contents[0]["role"] == "user"
    assert "You route questions." in contents[0]["parts"][0]["text"]
    assert result.usage.input_tokens == 30
    assert result.usage.cached_input_tokens == 10
    assert result.usage.output_tokens == 6
    assert result.usage.reasoning_tokens == 2


def test_usage_from_anthropic_dict_shape() -> None:
    usage = usage_from_anthropic(
        "claude-haiku-5-5",
        {"usage": {"input_tokens": 4, "output_tokens": 2, "cache_read_input_tokens": 6}},
        latency_ms=3.0,
    )
    assert usage.input_tokens == 10
    assert usage.cached_input_tokens == 6
    assert usage.output_tokens == 2
    assert usage.latency_ms == 3.0


def test_usage_from_gemini_dict_shape() -> None:
    usage = usage_from_gemini(
        "gemini-3.1-flash-lite",
        {
            "usage_metadata": {
                "prompt_token_count": 9,
                "cached_content_token_count": 2,
                "candidates_token_count": 3,
                "thoughts_token_count": 1,
            }
        },
        latency_ms=4.0,
    )
    assert usage.input_tokens == 9
    assert usage.cached_input_tokens == 2
    assert usage.output_tokens == 3
    assert usage.reasoning_tokens == 1


def test_repo_models_yaml_defaults_to_xai() -> None:
    config = load_models_config()
    assert config.roles["router"].provider == "xai"
    assert config.roles["router"].model == "grok-4.3"
    assert config.roles["router"].reasoning_effort == "none"
    assert config.roles["sql_writer"].provider == "xai"
    assert config.roles["sql_writer"].model == "grok-4.7"


def test_swapping_models_yaml_changes_provider_without_code_changes(tmp_path) -> None:
    """The call site stays the same; only the YAML changes."""
    openai_yaml = tmp_path / "openai.yaml"
    openai_yaml.write_text(
        "roles:\n"
        "  router:\n"
        "    provider: openai\n"
        "    model: gpt-6-luna\n"
    )
    anthropic_yaml = tmp_path / "anthropic.yaml"
    anthropic_yaml.write_text(
        "roles:\n"
        "  router:\n"
        "    provider: anthropic\n"
        "    model: claude-haiku-5-5\n"
    )
    gemini_yaml = tmp_path / "gemini.yaml"
    gemini_yaml.write_text(
        "roles:\n"
        "  router:\n"
        "    provider: gemini\n"
        "    model: gemini-3.1-flash-lite\n"
    )
    xai_yaml = tmp_path / "xai.yaml"
    xai_yaml.write_text(
        "roles:\n"
        "  router:\n"
        "    provider: xai\n"
        "    model: grok-4.3\n"
        "    reasoning_effort: none\n"
    )

    clients = {
        "openai": _OpenAICompatClient(text="openai-route"),
        "anthropic": _AnthropicClient(),
        "gemini": _GeminiClient(),
        "xai": _OpenAICompatClient(text="xai-route"),
    }
    messages = _messages()

    # Identical call pattern for every config file:
    def run(path):
        role = bind_role("router", path, clients=clients)
        return role, role.complete(messages)

    openai_role, openai_out = run(openai_yaml)
    anthropic_role, anthropic_out = run(anthropic_yaml)
    gemini_role, gemini_out = run(gemini_yaml)
    xai_role, xai_out = run(xai_yaml)

    assert isinstance(openai_role.provider, OpenAIProvider)
    assert isinstance(anthropic_role.provider, AnthropicProvider)
    assert isinstance(gemini_role.provider, GeminiProvider)
    assert isinstance(xai_role.provider, XAIProvider)

    assert openai_role.spec.model == "gpt-6-luna"
    assert anthropic_role.spec.model == "claude-haiku-5-5"
    assert gemini_role.spec.model == "gemini-3.1-flash-lite"
    assert xai_role.spec.model == "grok-4.3"

    assert openai_out.text == "openai-route"
    assert openai_out.usage.model == "gpt-6-luna"
    assert anthropic_out.text == "REFUSE"
    assert anthropic_out.usage.model == "claude-haiku-5-5"
    assert gemini_out.text == '{"sql": "SELECT 1"}'
    assert gemini_out.usage.model == "gemini-3.1-flash-lite"
    assert xai_out.text == "xai-route"
    assert xai_out.usage.model == "grok-4.3"
    assert xai_out.usage.reasoning_tokens == 1


def test_models_config_env_override(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    alt = tmp_path / "alt.yaml"
    alt.write_text(
        "roles:\n"
        "  router:\n"
        "    provider: fake\n"
        "    model: fake-router\n"
    )
    monkeypatch.setenv("MODELS_CONFIG", str(alt))
    role = bind_role("router")
    result = role.complete([Message(role="user", content="ping")])
    assert role.spec.provider == "fake"
    assert result.usage.model == "fake-router"
    assert result.text  # FakeProvider default reply


def test_make_provider_rejects_unknown_name() -> None:
    with pytest.raises(ValueError, match="Unknown provider"):
        make_provider("not-a-vendor")


def test_injected_client_skips_env_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    # Dummy values so a regression that constructed a real client would
    # still not print secrets; we never assert or log the values.
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-not-used")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "dummy-not-used")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-not-used")
    openai = OpenAIProvider(client=_OpenAICompatClient())
    anthropic = AnthropicProvider(client=_AnthropicClient())
    gemini = GeminiProvider(client=_GeminiClient())
    assert openai.complete(_messages(), model="gpt-6-luna").text
    assert anthropic.complete(_messages(), model="claude-haiku-5-5").text
    assert gemini.complete(_messages(), model="gemini-3.1-flash-lite").text
