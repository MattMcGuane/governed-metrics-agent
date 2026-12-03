"""Governed metrics layer: strict catalog loader, deterministic compiler, read-only runner."""

from governed_metrics_agent.metrics.compiler import (
    CompiledQuery,
    Filter,
    MetricRequest,
    RequestError,
    TimeRange,
    compile_request,
    validate_request,
)
from governed_metrics_agent.metrics.guard import UnsafeSQLError
from governed_metrics_agent.metrics.loader import (
    Catalog,
    AmbiguousTerm,
    Check,
    CatalogError,
    Metric,
    Refusal,
    format_clarification,
    match_ambiguous_term,
    default_catalog_path,
    load_catalog,
    parse_catalog,
)
from governed_metrics_agent.metrics.runner import (
    QueryTimeout,
    RunResult,
    check_catalog,
    connect_readonly,
    execute_readonly,
    run,
    run_compiled,
)

__all__ = [
    "Catalog",
    "CompiledQuery",
    "Filter",
    "MetricRequest",
    "QueryTimeout",
    "RequestError",
    "RunResult",
    "TimeRange",
    "check_catalog",
    "compile_request",
    "connect_readonly",
    "execute_readonly",
    "run",
    "run_compiled",
    "validate_request",
    "AmbiguousTerm",
    "Check",
    "CatalogError",
    "Metric",
    "Refusal",
    "format_clarification",
    "match_ambiguous_term",
    "UnsafeSQLError",
    "default_catalog_path",
    "load_catalog",
    "parse_catalog",
]
