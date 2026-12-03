"""Governed metrics layer: strict catalog loader, deterministic compiler, read-only runner."""

from governed_metrics_agent.metrics.guard import UnsafeSQLError
from governed_metrics_agent.metrics.loader import (
    Catalog,
    CatalogError,
    Metric,
    Refusal,
    default_catalog_path,
    load_catalog,
    parse_catalog,
)

__all__ = [
    "Catalog",
    "CatalogError",
    "Metric",
    "Refusal",
    "UnsafeSQLError",
    "default_catalog_path",
    "load_catalog",
    "parse_catalog",
]
