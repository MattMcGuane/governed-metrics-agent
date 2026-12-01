"""Shared OpenAI-compatible Responses API client (OpenAI and xAI).

Both providers speak the same client: `openai.OpenAI(base_url=..., api_key=...)`
and `client.responses.create`. Caching keys and usage field names are similar;
billed ticks (`cost_in_usd_ticks`) are an xAI extension that we record when
present and ignore when not.
"""

from __future__ import annotations

import os
import time
from typing import Any

from governed_metrics_agent.llm.base import Completion, Message, Usage
from governed_metrics_agent.llm.errors import MissingAPIKeyError

USD_TICKS_PER_DOLLAR = 10_000_000_000


def _ticks_to_usd(ticks: Any) -> float | None:
    if ticks is None:
        return None
    return int(ticks) / USD_TICKS_PER_DOLLAR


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


def usage_from_response(model: str, response: Any, latency_ms: float) -> Usage:
    """Pull token fields out of a Responses API (or Chat Completions) object."""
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


def output_text_from_response(response: Any) -> str:
    text = getattr(response, "output_text", None)
    if text:
        return text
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
                piece = getattr(part, "text", None)
                if piece:
                    chunks.append(piece)
    return "".join(chunks)


class OpenAICompatibleProvider:
    """Responses API wrapper used by both the OpenAI and xAI providers."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        api_key_env: str,
        base_url: str,
        client: Any | None = None,
        timeout_s: float = 3600.0,
        missing_key_help: str | None = None,
    ) -> None:
        key = api_key if api_key is not None else os.environ.get(api_key_env)
        if client is None and not key:
            raise MissingAPIKeyError(
                missing_key_help
                or (
                    f"{api_key_env} is not set. Export it in your shell and "
                    "do not commit the key."
                )
            )
        if client is not None:
            self._client = client
        else:
            from openai import OpenAI

            self._client = OpenAI(api_key=key, base_url=base_url, timeout=timeout_s)
        self.base_url = base_url
        self.api_key_env = api_key_env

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
        text = output_text_from_response(response)
        usage = usage_from_response(model, response, latency_ms)
        return Completion(text=text or "", usage=usage, raw=response)
