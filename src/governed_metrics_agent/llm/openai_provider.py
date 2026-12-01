"""OpenAI provider, using the official OpenAI Python SDK and the Responses API."""

from __future__ import annotations

from typing import Any

from governed_metrics_agent.llm.openai_compatible import OpenAICompatibleProvider

OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"

_HELP = (
    "OPENAI_API_KEY is not set. Create a key at https://platform.openai.com "
    "and export OPENAI_API_KEY in your shell. Do not commit the key."
)


class OpenAIProvider(OpenAICompatibleProvider):
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = OPENAI_DEFAULT_BASE_URL,
        client: Any | None = None,
        timeout_s: float = 3600.0,
    ) -> None:
        super().__init__(
            api_key=api_key,
            api_key_env="OPENAI_API_KEY",
            base_url=base_url,
            client=client,
            timeout_s=timeout_s,
            missing_key_help=_HELP,
        )
