"""xAI (Grok) provider, using the official OpenAI-compatible client.

Auth: the XAI_API_KEY environment variable (or an explicit api_key=).
Base URL: https://api.x.ai/v1  (US regional: https://us.api.x.ai/v1, 1.1x price)
"""

from __future__ import annotations

from typing import Any

from governed_metrics_agent.llm.errors import MissingAPIKeyError
from governed_metrics_agent.llm.openai_compatible import (
    OpenAICompatibleProvider,
    output_text_from_response,
    usage_from_response,
)

# Re-export so existing tests and callers keep working.
__all__ = [
    "MissingAPIKeyError",
    "XAIProvider",
    "XAI_DEFAULT_BASE_URL",
    "usage_from_response",
    "output_text_from_response",
]

XAI_DEFAULT_BASE_URL = "https://api.x.ai/v1"

_HELP = (
    "XAI_API_KEY is not set. Create a separate xAI API account at "
    "https://console.x.ai, load credits, create a key on the API Keys "
    "page, and export XAI_API_KEY in your shell. Do not commit the key. "
    "A Grok consumer or X login is not an API key."
)


class XAIProvider(OpenAICompatibleProvider):
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = XAI_DEFAULT_BASE_URL,
        client: Any | None = None,
        timeout_s: float = 3600.0,
    ) -> None:
        super().__init__(
            api_key=api_key,
            api_key_env="XAI_API_KEY",
            base_url=base_url,
            client=client,
            timeout_s=timeout_s,
            missing_key_help=_HELP,
        )
