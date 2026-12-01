"""Anthropic (Claude) provider, using the official `anthropic` SDK.

Auth: ANTHROPIC_API_KEY. Lazy-imports the SDK so installing this project
does not require the Anthropic package unless you actually use this provider.

Caching semantics differ from xAI/OpenAI: Anthropic uses `cache_control`
breakpoints on content blocks rather than a `prompt_cache_key`. The shared
`prompt_cache_key` argument is accepted and ignored here (lowest common
denominator). Usage fields: input_tokens, output_tokens,
cache_read_input_tokens, cache_creation_input_tokens.
"""

from __future__ import annotations

import os
import time
from typing import Any

from governed_metrics_agent.llm.base import Completion, Message, Usage
from governed_metrics_agent.llm.errors import MissingAPIKeyError

_HELP = (
    "ANTHROPIC_API_KEY is not set. Create a key in the Claude Console at "
    "https://platform.claude.com and export ANTHROPIC_API_KEY in your shell. "
    "Do not commit the key. There is no free self-serve API tier."
)


def usage_from_anthropic(model: str, response: Any, latency_ms: float) -> Usage:
    usage = getattr(response, "usage", None)
    if usage is None and isinstance(response, dict):
        usage = response.get("usage")
    if usage is None:
        return Usage(
            model=model,
            input_tokens=0,
            cached_input_tokens=0,
            output_tokens=0,
            latency_ms=latency_ms,
        )

    def _n(obj: Any, *names: str) -> int:
        if obj is None:
            return 0
        if isinstance(obj, dict):
            for name in names:
                if obj.get(name) is not None:
                    return int(obj[name])
            return 0
        for name in names:
            val = getattr(obj, name, None)
            if val is not None:
                return int(val)
        return 0

    # Anthropic's input_tokens is typically the uncached (and sometimes
    # cache-creation) portion; cache reads are a separate field. Our Usage
    # record treats input_tokens as the full prompt including the cache hit.
    cache_read = _n(usage, "cache_read_input_tokens")
    cache_write = _n(usage, "cache_creation_input_tokens")
    base_input = _n(usage, "input_tokens")
    input_tokens = base_input + cache_read
    return Usage(
        model=model,
        input_tokens=input_tokens,
        cached_input_tokens=cache_read,
        output_tokens=_n(usage, "output_tokens"),
        latency_ms=latency_ms,
        reasoning_tokens=0,
    )


class AnthropicProvider:
    def __init__(
        self,
        api_key: str | None = None,
        client: Any | None = None,
        max_tokens: int = 4096,
    ) -> None:
        key = api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY")
        if client is None and not key:
            raise MissingAPIKeyError(_HELP)
        if client is not None:
            self._client = client
        else:
            try:
                from anthropic import Anthropic
            except ImportError as exc:
                raise ImportError(
                    "The Anthropic provider requires the official SDK. "
                    "Install it with: pip install 'governed-metrics-agent[anthropic]'"
                ) from exc
            self._client = Anthropic(api_key=key)
        self.max_tokens = max_tokens

    def complete(
        self,
        messages: list[Message],
        *,
        model: str,
        prompt_cache_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> Completion:
        # prompt_cache_key is accepted for interface compatibility and ignored.
        _ = prompt_cache_key
        system_parts = [m.content for m in messages if m.role == "system"]
        chat = [
            {"role": m.role, "content": m.content}
            for m in messages
            if m.role != "system"
        ]
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": self.max_tokens,
            "messages": chat,
        }
        if system_parts:
            kwargs["system"] = "\n\n".join(system_parts)
        if reasoning_effort:
            kwargs["effort"] = reasoning_effort

        started = time.perf_counter()
        response = self._client.messages.create(**kwargs)
        latency_ms = (time.perf_counter() - started) * 1000
        text = _anthropic_text(response)
        usage = usage_from_anthropic(model, response, latency_ms)
        return Completion(text=text, usage=usage, raw=response)


def _anthropic_text(response: Any) -> str:
    content = getattr(response, "content", None)
    if content is None and isinstance(response, dict):
        content = response.get("content")
    if not content:
        return ""
    chunks: list[str] = []
    for block in content:
        if isinstance(block, dict):
            if block.get("type") == "text" and block.get("text"):
                chunks.append(block["text"])
        else:
            text = getattr(block, "text", None)
            if text:
                chunks.append(text)
    return "".join(chunks)
