"""Strict loader for the metrics catalog (metrics.yaml / metrics.example.yaml).

Unknown keys are errors, not warnings: a typo like `filter:` for `filters:`
would otherwise silently drop a business rule.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from governed_metrics_agent.metrics.guard import UnsafeSQLError, assert_fragment_safe

REPO_ROOT = Path(__file__).resolve().parents[3]
REAL_CATALOG = REPO_ROOT / "metrics" / "metrics.yaml"
EXAMPLE_CATALOG = REPO_ROOT / "metrics" / "metrics.example.yaml"

SUPPORTED_VERSION = 1
TOP_KEYS = {"version", "metrics", "refusals"}
METRIC_REQUIRED = {"label", "description", "owner", "expression", "from"}
METRIC_OPTIONAL = {"filters", "time_column", "dimensions"}
REFUSAL_REQUIRED = {"topic", "reason"}
REFUSAL_OPTIONAL = {"pattern"}
RESERVED_DIMENSIONS = {"period", "value"}
_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_AGG_RE = re.compile(
    r"\b(count|sum|avg|mean|min|max|median|mode|stddev\w*|var_\w+|variance|"
    r"any_value|first|last|arg_min|arg_max|bool_and|bool_or|quantile\w*|"
    r"approx_\w+|string_agg|list)\s*\(",
    re.IGNORECASE,
)


class CatalogError(ValueError):
    """The metrics YAML is invalid. The message names the file path inside it."""


@dataclass(frozen=True)
class Metric:
    id: str
    label: str
    description: str
    owner: str
    expression: str
    from_clause: str
    filters: tuple[str, ...] = ()
    time_column: str | None = None
    dimensions: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Refusal:
    topic: str
    reason: str
    pattern: re.Pattern[str] | None = None


@dataclass(frozen=True)
class Catalog:
    version: int
    metrics: dict[str, Metric]
    refusals: tuple[Refusal, ...]
    source: Path | None = None
    is_example: bool = False


def default_catalog_path() -> Path:
    """metrics/metrics.yaml if it exists, else the labelled example."""
    return REAL_CATALOG if REAL_CATALOG.is_file() else EXAMPLE_CATALOG


def load_catalog(path: Path | str | None = None) -> Catalog:
    p = Path(path) if path else default_catalog_path()
    try:
        raw = yaml.safe_load(p.read_text())
    except yaml.YAMLError as exc:
        raise CatalogError(f"{p}: not valid YAML: {exc}") from exc
    catalog = parse_catalog(raw, source=str(p))
    return Catalog(
        version=catalog.version,
        metrics=catalog.metrics,
        refusals=catalog.refusals,
        source=p,
        is_example=p.name.endswith(".example.yaml"),
    )


def _err(source: str, where: str, msg: str) -> CatalogError:
    return CatalogError(f"{source}: {where}: {msg}")


def _check_keys(obj: dict, required: set[str], optional: set[str], source: str, where: str) -> None:
    unknown = sorted(set(obj) - required - optional)
    if unknown:
        allowed = ", ".join(sorted(required | optional))
        raise _err(source, where, f"unknown key(s) {unknown}; allowed: {allowed}")
    missing = sorted(required - set(obj))
    if missing:
        raise _err(source, where, f"missing required key(s) {missing}")


def _str(value: Any, source: str, where: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise _err(source, where, "must be a non-empty string")
    return " ".join(value.split())  # collapse YAML folded whitespace


def _safe_sql(value: Any, source: str, where: str) -> str:
    text = _str(value, source, where)
    try:
        assert_fragment_safe(text, where)
    except UnsafeSQLError as exc:
        raise _err(source, where, str(exc)) from exc
    return text


def parse_catalog(raw: Any, source: str = "<catalog>") -> Catalog:
    if not isinstance(raw, dict):
        raise _err(source, "top level", "must be a mapping")
    _check_keys(raw, {"version", "metrics"}, TOP_KEYS - {"version", "metrics"}, source, "top level")
    if raw["version"] != SUPPORTED_VERSION or isinstance(raw["version"], bool):
        raise _err(source, "version", f"must be {SUPPORTED_VERSION}, got {raw['version']!r}")
    if not isinstance(raw["metrics"], dict) or not raw["metrics"]:
        raise _err(source, "metrics", "must be a non-empty mapping of id -> definition")

    metrics: dict[str, Metric] = {}
    for mid, body in raw["metrics"].items():
        where = f"metrics.{mid}"
        if not isinstance(mid, str) or not _ID_RE.match(mid):
            raise _err(source, where, "metric id must match [a-z][a-z0-9_]*")
        if not isinstance(body, dict):
            raise _err(source, where, "must be a mapping")
        _check_keys(body, METRIC_REQUIRED, METRIC_OPTIONAL, source, where)

        expression = _safe_sql(body["expression"], source, f"{where}.expression")
        if not _AGG_RE.search(expression):
            raise _err(source, f"{where}.expression", "must be an aggregate (e.g. COUNT(...), SUM(...))")
        from_clause = _safe_sql(body["from"], source, f"{where}.from")
        if re.search(r"\b(where|group\s+by|order\s+by|limit|having)\b", from_clause, re.IGNORECASE):
            raise _err(source, f"{where}.from", "must be tables and joins only; put predicates in `filters`")

        raw_filters = body.get("filters") or []
        if not isinstance(raw_filters, list):
            raise _err(source, f"{where}.filters", "must be a list of SQL predicates")
        filters = tuple(
            _safe_sql(f, source, f"{where}.filters[{i}]") for i, f in enumerate(raw_filters)
        )

        time_column = body.get("time_column")
        if time_column is not None:
            time_column = _safe_sql(time_column, source, f"{where}.time_column")

        raw_dims = body.get("dimensions") or {}
        if not isinstance(raw_dims, dict):
            raise _err(source, f"{where}.dimensions", "must be a mapping of name -> SQL expression")
        dims: dict[str, str] = {}
        for name, expr in raw_dims.items():
            if not isinstance(name, str) or not _ID_RE.match(name):
                raise _err(source, f"{where}.dimensions", f"name {name!r} must match [a-z][a-z0-9_]*")
            if name in RESERVED_DIMENSIONS:
                raise _err(source, f"{where}.dimensions.{name}", "name is reserved for output columns")
            dims[name] = _safe_sql(expr, source, f"{where}.dimensions.{name}")

        metrics[mid] = Metric(
            id=mid,
            label=_str(body["label"], source, f"{where}.label"),
            description=_str(body["description"], source, f"{where}.description"),
            owner=_str(body["owner"], source, f"{where}.owner"),
            expression=expression,
            from_clause=from_clause,
            filters=filters,
            time_column=time_column,
            dimensions=dims,
        )

    refusals: list[Refusal] = []
    raw_ref = raw.get("refusals") or []
    if not isinstance(raw_ref, list):
        raise _err(source, "refusals", "must be a list")
    for i, item in enumerate(raw_ref):
        where = f"refusals[{i}]"
        if not isinstance(item, dict):
            raise _err(source, where, "must be a mapping with topic and reason")
        _check_keys(item, REFUSAL_REQUIRED, REFUSAL_OPTIONAL, source, where)
        pattern = None
        if item.get("pattern") is not None:
            try:
                pattern = re.compile(_str(item["pattern"], source, f"{where}.pattern"), re.IGNORECASE)
            except re.error as exc:
                raise _err(source, f"{where}.pattern", f"invalid regex: {exc}") from exc
        refusals.append(
            Refusal(
                topic=_str(item["topic"], source, f"{where}.topic"),
                reason=_str(item["reason"], source, f"{where}.reason"),
                pattern=pattern,
            )
        )

    return Catalog(version=SUPPORTED_VERSION, metrics=metrics, refusals=tuple(refusals))
