"""Load the checked price table and estimate dollars from token counts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from governed_metrics_agent.llm.base import Usage

# Default location relative to the repo root.
DEFAULT_PRICES_PATH = Path(__file__).resolve().parents[3] / "config" / "prices.yaml"


@dataclass(frozen=True)
class ModelRates:
    input_per_mtok: float
    cached_input_per_mtok: float
    output_per_mtok: float
    long_input_per_mtok: float | None = None
    long_cached_input_per_mtok: float | None = None
    long_output_per_mtok: float | None = None
    long_context_threshold: int | None = None


@dataclass(frozen=True)
class PriceBook:
    provider: str
    date_checked: str
    source: str
    models: dict[str, ModelRates]
    usd_ticks_per_dollar: int = 10_000_000_000

    @classmethod
    def load(cls, path: Path | None = None) -> "PriceBook":
        path = path or DEFAULT_PRICES_PATH
        raw = yaml.safe_load(Path(path).read_text())
        models = {}
        for name, row in (raw.get("models") or {}).items():
            models[name] = ModelRates(
                input_per_mtok=float(row["input_per_mtok"]),
                cached_input_per_mtok=float(row["cached_input_per_mtok"]),
                output_per_mtok=float(row["output_per_mtok"]),
                long_input_per_mtok=_maybe_float(row.get("long_input_per_mtok")),
                long_cached_input_per_mtok=_maybe_float(row.get("long_cached_input_per_mtok")),
                long_output_per_mtok=_maybe_float(row.get("long_output_per_mtok")),
                long_context_threshold=_maybe_int(row.get("long_context_threshold")),
            )
        return cls(
            provider=raw.get("provider", "unknown"),
            date_checked=str(raw.get("date_checked", "")),
            source=str(raw.get("source", "")),
            models=models,
            usd_ticks_per_dollar=int(raw.get("usd_ticks_per_dollar", 10_000_000_000)),
        )

    def rates_for(self, model: str) -> ModelRates:
        if model not in self.models:
            known = ", ".join(sorted(self.models)) or "(none)"
            raise KeyError(f"No prices for model {model!r}. Known: {known}")
        return self.models[model]


def _maybe_float(value: Any) -> float | None:
    return None if value is None else float(value)


def _maybe_int(value: Any) -> int | None:
    return None if value is None else int(value)


def estimate_usd(usage: Usage, book: PriceBook) -> float:
    """Estimate cost from list prices.

    Uncached input = input_tokens - cached_input_tokens.
    If the prompt (input_tokens, including cached) reaches the model's
    long-context threshold, long-context rates apply to the whole request.
    Reasoning tokens are already inside output_tokens on xAI; we do not
    add them a second time.
    """
    rates = book.rates_for(usage.model)
    long = (
        rates.long_context_threshold is not None
        and usage.input_tokens >= rates.long_context_threshold
        and rates.long_input_per_mtok is not None
    )
    if long:
        input_rate = rates.long_input_per_mtok
        cached_rate = rates.long_cached_input_per_mtok or rates.cached_input_per_mtok
        output_rate = rates.long_output_per_mtok or rates.output_per_mtok
    else:
        input_rate = rates.input_per_mtok
        cached_rate = rates.cached_input_per_mtok
        output_rate = rates.output_per_mtok

    cached = min(usage.cached_input_tokens, usage.input_tokens)
    uncached = usage.input_tokens - cached
    return (
        uncached * input_rate
        + cached * cached_rate
        + usage.output_tokens * output_rate
    ) / 1_000_000


def ticks_to_usd(ticks: int, book: PriceBook) -> float:
    return ticks / book.usd_ticks_per_dollar
