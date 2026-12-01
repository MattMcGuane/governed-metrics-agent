"""xAI (Grok) provider, using the official OpenAI-compatible client.

Auth: the XAI_API_KEY environment variable (or an explicit api_key=).
Base URL: https://api.x.ai/v1  (US regional: https://us.api.x.ai/v1, 1.1x price)

We use the Responses API (`client.responses.create`), which xAI documents
as the recommended path as of 2026-12-01. Chat Completions still works but
is deprecated.

This module does not make a request at import time. Instantiating
XAIProvider without a key raises a clear error so tests can assert that
path without talking to the network.
"""

from __future__ import annotations

import os
import time
from typing import Any

from governed_metrics_agent.llm.base import Completion, Message, Usage

XAI_DEFAULT_BASE_URL = "https://api.x.ai/v1"
USD_TICKS_PER_DOLLAR = 10_000_000_000


class MissingAPIKeyError(RuntimeError):
    """Raised when no XAI_API_KEY is available."""


def _ticks_to_usd(ticks: Any) -> float | None:
    if ticks is None:
        return None
    return int(ticks) / USD_TICKS_PER_DOLLAR


def usage_from_response(model: str, response: Any, latency_ms: float) -> Usage:
    """Pull token fields out of a Responses API (or similar) object.

    xAI documents:
      usage.input_tokens
      usage.output_tokens
      usage.input_tokens_details.cached_tokens
      usage.output_tokens_details.reasoning_tokens
      usage.cost_in_usd_ticks
    Chat Completions uses prompt_tokens / completion_tokens /
    prompt_tokens_details.cached_tokens instead. We accept both shapes
    so a future fallback does not break the logger.
    """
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

    def _get(obj: Any, *names: str, default: Any = 0) -> Any:
        if obj is None:
            return default
        if isinstance(obj, dict):
            for name in names:
                if name in obj and obj[name] is not None:
                    return obj[name]
            return default
        for name in names:
            if getattr(obj, name, None) is not None:
                return getattr(obj, name)
        return default

    input_tokens = int(_get(usage, "input_tokens", "prompt_tokens"))
    output_tokens = int(_get(usage, "output_tokens", "completion_tokens"))
    details = _get(usage, "input_tokens_details", "prompt_tokens_details", default=None)
    cached = int(_get(details, "cached_tokens", default=0) or 0)
    out_details = _get(usage, "output_tokens_details", "completion_tokens_details", default=None)
    reasoning = int(_get(out_details, "reasoning_tokens", default=0) or 0)
    billed = _ticks_to_usd(_get(usage, "cost_in_usd_ticks", default=None))
    return Usage(
        model=model,
        input_tokens=input_tokens,
        cached_input_tokens=cached,
        output_tokens=output_tokens,
        latency_ms=latency_ms,
        reasoning_tokens=reasoning,
        billed_usd=billed,
    )


class XAIProvider:
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = XAI_DEFAULT_BASE_URL,
        client: Any | None = None,
        timeout_s: float = 3600.0,
    ) -> None:
        key = api_key if api_key is not None else os.environ.get("XAI_API_KEY")
        if client is None and not key:
            raise MissingAPIKeyError(
                "XAI_API_KEY is not set. Create a separate xAI API account at "
                "https://console.x.ai, load credits, create a key on the API Keys "
                "page, and export XAI_API_KEY in your shell. Do not commit the key. "
                "A Grok consumer or X login is not an API key."
            )
        if client is not None:
            self._client = client
        else:
            from openai import OpenAI

            self._client = OpenAI(api_key=key, base_url=base_url, timeout=timeout_s)
        self.base_url = base_url

    def complete(
        self,
        messages: list[Message],
        *,
        model: str,
        prompt_cache_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> Completion:
        payload = [{"role": m.role, "content": m.content} for m in messages]
        kwargs: dict[str, Any] = {"model": model, "input": payload}
        if prompt_cache_key:
            kwargs["prompt_cache_key"] = prompt_cache_key
        if reasoning_effort:
            kwargs["reasoning"] = {"effort": reasoning_effort}

        started = time.perf_counter()
        response = self._client.responses.create(**kwargs)
        latency_ms = (time.perf_counter() - started) * 1000

        text = getattr(response, "output_text", None)
        if not text:
            text = _output_text_fallback(response)
        usage = usage_from_response(model, response, latency_ms)
        return Completion(text=text or "", usage=usage, raw=response)


def _output_text_fallback(response: Any) -> str:
    """Best-effort text extract if output_text is missing."""
    chunks: list[str] = []
    output = getattr(response, "output", None)
    if output is None and isinstance(response, dict):
        output = response.get("output")
    if not output:
        return ""
    for item in output:
        content = getattr(item, "content", None)
        if content is None and isinstance(item, dict):
            content = item.get("content")
        if not content:
            continue
        for part in content:
            if isinstance(part, dict):
                if part.get("type") in {"output_text", "text"} and part.get("text"):
                    chunks.append(part["text"])
            else:
                text = getattr(part, "text", None)
                if text:
                    chunks.append(text)
    return "".join(chunks)
