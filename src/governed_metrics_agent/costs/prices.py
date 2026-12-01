"""Load the checked price table and estimate dollars from token counts."""

from __future__ import annotations

from dataclasses import dataclass, field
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
    provider: str = ""
    deprecated: bool = False


@dataclass(frozen=True)
class PriceBook:
    date_checked: str
    source: str
    models: dict[str, ModelRates]
    sources: dict[str, str] = field(default_factory=dict)
    usd_ticks_per_dollar: int = 10_000_000_000
    # Kept for older callers; new tables are multi-provider.
    provider: str = "multi"

    @classmethod
    def load(cls, path: Path | None = None) -> "PriceBook":
        path = path or DEFAULT_PRICES_PATH
        raw = yaml.safe_load(Path(path).read_text())
        models: dict[str, ModelRates] = {}
        sources: dict[str, str] = {}

        if raw.get("providers"):
            for pname, pdata in raw["providers"].items():
                sources[pname] = str(pdata.get("source") or "")
                for name, row in (pdata.get("models") or {}).items():
                    models[name] = _rates_from_row(row, provider=pname)
            source = "; ".join(s for s in sources.values() if s)
        else:
            # Older single-provider layout (models at the top level).
            sources[str(raw.get("provider") or "unknown")] = str(raw.get("source") or "")
            for name, row in (raw.get("models") or {}).items():
                models[name] = _rates_from_row(row, provider=str(raw.get("provider") or ""))
            source = str(raw.get("source") or "")

        return cls(
            date_checked=str(raw.get("date_checked", "")),
            source=source,
            sources=sources,
            models=models,
            usd_ticks_per_dollar=int(raw.get("usd_ticks_per_dollar", 10_000_000_000)),
            provider=str(raw.get("provider") or "multi"),
        )

    def rates_for(self, model: str) -> ModelRates:
        if model not in self.models:
            known = ", ".join(sorted(self.models)) or "(none)"
            raise KeyError(f"No prices for model {model!r}. Known: {known}")
        return self.models[model]


def _rates_from_row(row: dict[str, Any], provider: str = "") -> ModelRates:
    return ModelRates(
        input_per_mtok=float(row["input_per_mtok"]),
        cached_input_per_mtok=float(row["cached_input_per_mtok"]),
        output_per_mtok=float(row["output_per_mtok"]),
        long_input_per_mtok=_maybe_float(row.get("long_input_per_mtok")),
        long_cached_input_per_mtok=_maybe_float(row.get("long_cached_input_per_mtok")),
        long_output_per_mtok=_maybe_float(row.get("long_output_per_mtok")),
        long_context_threshold=_maybe_int(row.get("long_context_threshold")),
        provider=provider,
        deprecated=bool(row.get("deprecated")),
    )


def _maybe_float(value: Any) -> float | None:
    return None if value is None else float(value)


def _maybe_int(value: Any) -> int | None:
    return None if value is None else int(value)


def estimate_usd(usage: Usage, book: PriceBook) -> float:
    """Estimate cost from list prices.

    Uncached input = input_tokens - cached_input_tokens.
    If the prompt (input_tokens, including cached) reaches the model's
    long-context threshold, long-context rates apply to the whole request.
    Reasoning tokens are already inside output_tokens when the provider
    bills them that way; we do not add them a second time.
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
