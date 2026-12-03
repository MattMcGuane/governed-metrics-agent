"""Build a provider from a name or from config/models.yaml.

Callers should depend on the Provider protocol and a role name
(router, sql_writer), not on a specific vendor class. Swap vendors by
editing the YAML (or pointing MODELS_CONFIG at another file). Groq is
the public-demo option (config/models.public.yaml); xAI stays the local default.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yaml

from governed_metrics_agent.llm.base import Completion, Message
from governed_metrics_agent.llm.errors import MissingAPIKeyError

DEFAULT_MODELS_PATH = Path(__file__).resolve().parents[3] / "config" / "models.yaml"

KNOWN_PROVIDERS = ("xai", "openai", "anthropic", "gemini", "groq", "fake")


@dataclass(frozen=True)
class RoleSpec:
    name: str
    provider: str
    model: str
    reasoning_effort: str | None = None


@dataclass(frozen=True)
class ModelsConfig:
    path: Path
    roles: dict[str, RoleSpec]


def load_models_config(path: Path | None = None) -> ModelsConfig:
    """Load role → provider+model mapping.

    Path resolution: explicit argument, else MODELS_CONFIG, else
    config/models.yaml in the repo.
    """
    resolved = path
    if resolved is None:
        env = os.environ.get("MODELS_CONFIG")
        resolved = Path(env) if env else DEFAULT_MODELS_PATH
    raw = yaml.safe_load(Path(resolved).read_text()) or {}
    roles: dict[str, RoleSpec] = {}
    for name, row in (raw.get("roles") or {}).items():
        provider = str(row["provider"]).strip().lower()
        if provider not in KNOWN_PROVIDERS:
            known = ", ".join(KNOWN_PROVIDERS)
            raise ValueError(f"Unknown provider {provider!r} in role {name!r}. Known: {known}")
        effort = row.get("reasoning_effort")
        roles[name] = RoleSpec(
            name=name,
            provider=provider,
            model=str(row["model"]),
            reasoning_effort=None if effort in (None, "") else str(effort),
        )
    if not roles:
        raise ValueError(f"No roles defined in {resolved}")
    return ModelsConfig(path=Path(resolved), roles=roles)


def make_provider(
    name: str,
    *,
    client: Any | None = None,
    clients: dict[str, Any] | None = None,
    **kwargs: Any,
) -> Any:
    """Construct a provider by short name (xai, openai, anthropic, gemini, groq, fake).

    Pass `client=` to inject a mock (used in tests; no network, no key).
    Pass `clients=` when the name is looked up from a mapping, same idea.
    """
    key = name.strip().lower()
    injected = client
    if injected is None and clients is not None:
        injected = clients.get(key)
    builders: dict[str, Callable[..., Any]] = {
        "xai": _build_xai,
        "openai": _build_openai,
        "anthropic": _build_anthropic,
        "gemini": _build_gemini,
        "groq": _build_groq,
        "fake": _build_fake,
    }
    if key not in builders:
        known = ", ".join(KNOWN_PROVIDERS)
        raise ValueError(f"Unknown provider {name!r}. Known: {known}")
    return builders[key](client=injected, **kwargs)


def provider_for_role(
    role: str,
    config: ModelsConfig | Path | None = None,
    *,
    client: Any | None = None,
    clients: dict[str, Any] | None = None,
    **kwargs: Any,
) -> tuple[Any, RoleSpec]:
    """Return (provider, RoleSpec) for a named role in models.yaml."""
    if not isinstance(config, ModelsConfig):
        config = load_models_config(config)
    if role not in config.roles:
        known = ", ".join(sorted(config.roles)) or "(none)"
        raise KeyError(f"Unknown role {role!r}. Known: {known}")
    spec = config.roles[role]
    provider = make_provider(spec.provider, client=client, clients=clients, **kwargs)
    return provider, spec


class BoundRole:
    """A provider pre-bound to a role's model and default reasoning effort."""

    def __init__(self, provider: Any, spec: RoleSpec) -> None:
        self.provider = provider
        self.spec = spec

    def complete(
        self,
        messages: list[Message],
        *,
        prompt_cache_key: str | None = None,
        reasoning_effort: str | None = None,
        model: str | None = None,
    ) -> Completion:
        return self.provider.complete(
            messages,
            model=model or self.spec.model,
            prompt_cache_key=prompt_cache_key,
            reasoning_effort=(
                self.spec.reasoning_effort if reasoning_effort is None else reasoning_effort
            ),
        )


def bind_role(
    role: str,
    config: ModelsConfig | Path | None = None,
    *,
    client: Any | None = None,
    clients: dict[str, Any] | None = None,
    **kwargs: Any,
) -> BoundRole:
    provider, spec = provider_for_role(
        role, config, client=client, clients=clients, **kwargs
    )
    return BoundRole(provider, spec)


def _build_xai(client: Any | None = None, **kwargs: Any) -> Any:
    from governed_metrics_agent.llm.xai import XAIProvider

    return XAIProvider(client=client, **kwargs)


def _build_openai(client: Any | None = None, **kwargs: Any) -> Any:
    from governed_metrics_agent.llm.openai_provider import OpenAIProvider

    return OpenAIProvider(client=client, **kwargs)


def _build_anthropic(client: Any | None = None, **kwargs: Any) -> Any:
    from governed_metrics_agent.llm.anthropic_provider import AnthropicProvider

    return AnthropicProvider(client=client, **kwargs)


def _build_gemini(client: Any | None = None, **kwargs: Any) -> Any:
    from governed_metrics_agent.llm.gemini_provider import GeminiProvider

    return GeminiProvider(client=client, **kwargs)


def _build_groq(client: Any | None = None, **kwargs: Any) -> Any:
    from governed_metrics_agent.llm.groq import GroqProvider

    return GroqProvider(client=client, **kwargs)


def _build_fake(client: Any | None = None, **kwargs: Any) -> Any:
    from governed_metrics_agent.llm.fake import FakeProvider

    # `client` is ignored; FakeProvider never talks to a network.
    kwargs.pop("api_key", None)
    return FakeProvider(**kwargs)


# Re-export so callers can catch a missing key without importing a vendor module.
__all__ = [
    "BoundRole",
    "KNOWN_PROVIDERS",
    "MissingAPIKeyError",
    "ModelsConfig",
    "RoleSpec",
    "bind_role",
    "load_models_config",
    "make_provider",
    "provider_for_role",
]
