"""Small LLM provider interface.

Every implementation must return text plus a usage record so the cost
logger can work the same way for FakeProvider, xAI, OpenAI, Anthropic,
and Gemini. Swap the concrete class via config/models.yaml; do not
branch on vendor in call sites.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class Message:
    role: str
    content: str


@dataclass(frozen=True)
class Usage:
    """Token and latency record for one model call.

    `input_tokens` is the full prompt, including any cached prefix.
    `cached_input_tokens` is the subset served from cache (0 on a miss).
    `output_tokens` includes reasoning tokens when the model reports them
    separately; `reasoning_tokens` is that breakdown, if known.

    `billed_usd` is only set when the provider told us the actual charge
    (xAI's cost_in_usd_ticks). Estimated dollars come from the price table
    in the cost logger, not from this field.
    """

    model: str
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    latency_ms: float
    reasoning_tokens: int = 0
    billed_usd: float | None = None


@dataclass(frozen=True)
class Completion:
    text: str
    usage: Usage
    raw: object | None = field(default=None, compare=False, repr=False)


class Provider(Protocol):
    def complete(
        self,
        messages: list[Message],
        *,
        model: str,
        prompt_cache_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> Completion:
        """Return the model's text and a usage record.

        `prompt_cache_key` is passed through to providers that support
        routing a conversation onto the same cache shard (xAI and OpenAI:
        prompt_cache_key). Anthropic and Gemini use different cache APIs,
        so those implementations accept the argument and ignore it.
        `reasoning_effort` is optional (xAI: none/low/medium/high/xhigh).
        """
