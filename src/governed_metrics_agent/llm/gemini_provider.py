"""Google Gemini provider, using the official `google-genai` SDK.

Auth: GEMINI_API_KEY (GOOGLE_API_KEY is also accepted; if both are set the
official SDK prefers GOOGLE_API_KEY). Lazy-imports the SDK.

Caching semantics differ: Gemini uses implicit and/or explicit context
caches, not a `prompt_cache_key`. That argument is accepted and ignored.
Usage: usage_metadata.prompt_token_count (includes cached tokens),
cached_content_token_count, candidates_token_count, thoughts_token_count.
Thinking tokens are billed as output; we do not add them twice.
"""

from __future__ import annotations

import os
import time
from typing import Any

from governed_metrics_agent.llm.base import Completion, Message, Usage
from governed_metrics_agent.llm.errors import MissingAPIKeyError

_HELP = (
    "GEMINI_API_KEY is not set (GOOGLE_API_KEY is also accepted). "
    "Create a key in Google AI Studio (https://aistudio.google.com) and "
    "export GEMINI_API_KEY in your shell. Do not commit the key."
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


def usage_from_gemini(model: str, response: Any, latency_ms: float) -> Usage:
    meta = getattr(response, "usage_metadata", None)
    if meta is None and isinstance(response, dict):
        meta = response.get("usage_metadata") or response.get("usageMetadata")
    if meta is None:
        return Usage(
            model=model,
            input_tokens=0,
            cached_input_tokens=0,
            output_tokens=0,
            latency_ms=latency_ms,
        )
    prompt = _n(meta, "prompt_token_count", "promptTokenCount")
    cached = _n(meta, "cached_content_token_count", "cachedContentTokenCount")
    candidates = _n(meta, "candidates_token_count", "candidatesTokenCount")
    thoughts = _n(meta, "thoughts_token_count", "thoughtsTokenCount")
    # Official pricing: output includes thinking tokens. Some responses
    # report candidates only (thinking already included); if thoughts is
    # present and candidates does not already cover it, add it.
    output = candidates
    if thoughts and candidates and thoughts > candidates:
        output = thoughts
    elif thoughts and not candidates:
        output = thoughts
    return Usage(
        model=model,
        input_tokens=prompt,
        cached_input_tokens=cached,
        output_tokens=output,
        latency_ms=latency_ms,
        reasoning_tokens=thoughts,
    )


def _resolve_key(api_key: str | None) -> str | None:
    if api_key is not None:
        return api_key
    # Official SDK: GOOGLE_API_KEY wins if both are set. We still *prefer*
    # documenting GEMINI_API_KEY, and we honor the official precedence.
    google = os.environ.get("GOOGLE_API_KEY")
    gemini = os.environ.get("GEMINI_API_KEY")
    if google:
        return google
    return gemini


class GeminiProvider:
    def __init__(self, api_key: str | None = None, client: Any | None = None) -> None:
        key = _resolve_key(api_key)
        if client is None and not key:
            raise MissingAPIKeyError(_HELP)
        if client is not None:
            self._client = client
        else:
            try:
                from google import genai
            except ImportError as exc:
                raise ImportError(
                    "The Gemini provider requires the official SDK. "
                    "Install it with: pip install 'governed-metrics-agent[gemini]'"
                ) from exc
            self._client = genai.Client(api_key=key)

    def complete(
        self,
        messages: list[Message],
        *,
        model: str,
        prompt_cache_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> Completion:
        _ = prompt_cache_key
        _ = reasoning_effort
        contents = _gemini_contents(messages)
        started = time.perf_counter()
        response = self._client.models.generate_content(model=model, contents=contents)
        latency_ms = (time.perf_counter() - started) * 1000
        text = getattr(response, "text", None) or ""
        usage = usage_from_gemini(model, response, latency_ms)
        return Completion(text=text, usage=usage, raw=response)


def _gemini_contents(messages: list[Message]) -> list[dict[str, str]]:
    """Map our Message list into the generate_content `contents` shape.

    System messages are prefixed onto the first user turn. This is a
    lowest-common-denominator mapping, not a full Gemini role transcript.
    """
    system = [m.content for m in messages if m.role == "system"]
    prefix = "\n\n".join(system)
    contents: list[dict[str, str]] = []
    for m in messages:
        if m.role == "system":
            continue
        role = "user" if m.role == "user" else "model"
        text = m.content
        if prefix and role == "user" and not contents:
            text = f"{prefix}\n\n{text}" if text else prefix
            prefix = ""
        contents.append({"role": role, "parts": [{"text": text}]})
    if prefix and not contents:
        contents.append({"role": "user", "parts": [{"text": prefix}]})
    return contents
