"""Deterministic provider for tests and offline scaffolding.

It never calls a network. Token counts are a rough character/4 estimate
so the cost logger has something to record. They are not real tokenizer
counts and must not be used as a billing claim.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from governed_metrics_agent.llm.base import Completion, Message, Usage


class FakeProvider:
    def __init__(
        self,
        replies: dict[str, str] | None = None,
        default_reply: str = "FAKE_PROVIDER_DEFAULT",
        cached_input_tokens: int = 0,
        model_alias: str | None = None,
        reply_fn: Callable[[list[Message]], str] | None = None,
    ) -> None:
        self.replies = replies or {}
        self.default_reply = default_reply
        self.cached_input_tokens = cached_input_tokens
        self.model_alias = model_alias
        self.reply_fn = reply_fn
        self.calls: list[list[Message]] = []

    def complete(
        self,
        messages: list[Message],
        *,
        model: str,
        prompt_cache_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> Completion:
        started = time.perf_counter()
        self.calls.append(list(messages))
        if self.reply_fn is not None:
            text = self.reply_fn(messages)
        else:
            last = messages[-1].content if messages else ""
            text = self.replies.get(last, self.default_reply)
        prompt = "\n".join(m.content for m in messages)
        input_tokens = max(1, len(prompt) // 4)
        cached = min(self.cached_input_tokens, input_tokens)
        output_tokens = max(1, len(text) // 4)
        latency_ms = (time.perf_counter() - started) * 1000
        usage = Usage(
            model=self.model_alias or model,
            input_tokens=input_tokens,
            cached_input_tokens=cached,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
        )
        return Completion(text=text, usage=usage)
