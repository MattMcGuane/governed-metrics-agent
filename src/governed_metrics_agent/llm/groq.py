"""Groq provider, using the existing OpenAI-compatible client (Chat Completions).

Auth: GROQ_API_KEY. Base URL: https://api.groq.com/openai/v1
No extra package: this is `openai.OpenAI(base_url=..., api_key=...)` talking
to Groq's Chat Completions API (Groq does not speak the Responses API).

JSON mode (`response_format: {type: json_object}`) is on by default because
the router must return one JSON object. gpt-oss also supports json_schema;
the agent still fail-closes if the JSON does not validate. Retries are
disabled so a 429 is shown once, never looped.
"""

from __future__ import annotations

import os
import time
from typing import Any

from governed_metrics_agent.llm.base import Completion, Message
from governed_metrics_agent.llm.errors import MissingAPIKeyError, ModelBusyError
from governed_metrics_agent.llm.openai_compatible import (
    output_text_from_response,
    usage_from_response,
)

GROQ_DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_RESPONSE_FORMAT: dict[str, str] = {"type": "json_object"}

_HELP = (
    "GROQ_API_KEY is not set. Create a key at https://console.groq.com/keys "
    "and export GROQ_API_KEY in your shell. Do not commit the key."
)


def is_rate_limit(exc: BaseException) -> bool:
    """True when the provider (or SDK) reports HTTP 429. Does not inspect secret-bearing bodies."""
    if getattr(exc, "status_code", None) == 429:
        return True
    if type(exc).__name__ in {"RateLimitError", "TooManyRequestsError"}:
        return True
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None) == 429


def _chat_text(response: Any) -> str:
    text = output_text_from_response(response)
    if text:
        return text
    choices = getattr(response, "choices", None)
    if choices is None and isinstance(response, dict):
        choices = response.get("choices")
    if not choices:
        return ""
    first = choices[0]
    message = getattr(first, "message", None)
    if message is None and isinstance(first, dict):
        message = first.get("message") or {}
        return str(message.get("content") or "")
    return str(getattr(message, "content", None) or "")


class GroqProvider:
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = GROQ_DEFAULT_BASE_URL,
        client: Any | None = None,
        timeout_s: float = 60.0,
        response_format: dict[str, Any] | None = DEFAULT_RESPONSE_FORMAT,
    ) -> None:
        key = api_key if api_key is not None else os.environ.get("GROQ_API_KEY")
        if client is None and not key:
            raise MissingAPIKeyError(_HELP)
        if client is not None:
            self._client = client
        else:
            from openai import OpenAI

            # max_retries=0: a 429 is surfaced once, never retried in a loop.
            self._client = OpenAI(api_key=key, base_url=base_url, timeout=timeout_s, max_retries=0)
        self.base_url = base_url
        self.api_key_env = "GROQ_API_KEY"
        self.response_format = response_format

    def complete(
        self,
        messages: list[Message],
        *,
        model: str,
        prompt_cache_key: str | None = None,  # accepted and ignored (Groq has no prompt_cache_key)
        reasoning_effort: str | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> Completion:
        payload = [{"role": m.role, "content": m.content} for m in messages]
        kwargs: dict[str, Any] = {"model": model, "messages": payload}
        fmt = self.response_format if response_format is None else response_format
        if fmt:
            kwargs["response_format"] = fmt
        if reasoning_effort:
            kwargs["reasoning_effort"] = reasoning_effort

        started = time.perf_counter()
        try:
            response = self._client.chat.completions.create(**kwargs)
        except Exception as exc:  # noqa: BLE001 - map 429; do not include the error body (may carry secrets)
            if is_rate_limit(exc):
                raise ModelBusyError() from None
            raise
        latency_ms = (time.perf_counter() - started) * 1000
        text = _chat_text(response)
        usage = usage_from_response(model, response, latency_ms)
        return Completion(text=text or "", usage=usage, raw=response)
