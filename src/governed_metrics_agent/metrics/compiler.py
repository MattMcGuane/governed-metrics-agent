"""Deterministic compiler: validated request + catalog -> parameterised DuckDB SQL.

The model never writes SQL. It names a metric, dimensions, a time range and
filters; this module looks each name up in the catalog and builds the query.
Anything not in the catalog is rejected before SQL exists.

Shape of the output:

    SELECT [CAST(date_trunc(<grain>, <time_column>) AS DATE) AS period,]
           [<dimension sql> AS <dimension name>, ...]
           <metric expression> AS value
    FROM <metric from>
    WHERE <metric filters> AND <time range> AND <request filters>
    GROUP BY 1..n
    ORDER BY ...
    LIMIT <row cap + 1>      (the extra row only detects truncation)

All request values are bound as `?` parameters. Only catalog text and enum
values (grain, operators) are ever interpolated.

Time range is half-open: start <= t < end (end exclusive). Dates are ISO
YYYY-MM-DD and are compared as timestamps at 00:00:00.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

from governed_metrics_agent.metrics.loader import Catalog, Metric

GRAINS = ("day", "week", "month", "quarter", "year")
OPS = {"=": "=", "!=": "<>", ">": ">", ">=": ">=", "<": "<", "<=": "<=", "in": "IN", "not_in": "NOT IN"}
MAX_DIMENSIONS = 3
MAX_FILTERS = 5
MAX_IN_VALUES = 50
DEFAULT_ROW_CAP = 1000


class RequestError(ValueError):
    """The request names something outside the catalog or is malformed."""


@dataclass(frozen=True)
class TimeRange:
    start: dt.date | None = None
    end: dt.date | None = None
    grain: str | None = None


@dataclass(frozen=True)
class Filter:
    dimension: str
    op: str
    value: Any


@dataclass(frozen=True)
class MetricRequest:
    metric: str
    dimensions: tuple[str, ...] = ()
    time_range: TimeRange | None = None
    filters: tuple[Filter, ...] = ()


@dataclass(frozen=True)
class CompiledQuery:
    metric_id: str
    sql: str
    params: tuple[Any, ...]
    columns: tuple[str, ...]
    row_cap: int = DEFAULT_ROW_CAP
    notes: tuple[str, ...] = field(default_factory=tuple)


def _date(value: Any, where: str) -> dt.date | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise RequestError(f"{where} must be an ISO date string YYYY-MM-DD or null")
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise RequestError(f"{where} {value!r} is not a valid YYYY-MM-DD date") from exc


def _scalar(value: Any, where: str) -> Any:
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return value
    if isinstance(value, str) and len(value) <= 200:
        return value
    raise RequestError(f"{where} must be a short string, number, or boolean")


def validate_request(catalog: Catalog, raw: Any) -> MetricRequest:
    """Turn untrusted parsed JSON into a MetricRequest or raise RequestError.

    Strict: unknown keys (including anything like `sql`) are rejected.
    """
    if not isinstance(raw, dict):
        raise RequestError("request must be a JSON object")
    allowed = {"metric", "dimensions", "time_range", "filters"}
    extra = sorted(set(raw) - allowed)
    if extra:
        raise RequestError(f"unknown request key(s) {extra}; allowed: {sorted(allowed)}")
    mid = raw.get("metric")
    if not isinstance(mid, str) or mid not in catalog.metrics:
        known = ", ".join(catalog.metrics)
        raise RequestError(f"unknown metric {mid!r}; catalog has: {known}")
    metric = catalog.metrics[mid]

    dims_raw = raw.get("dimensions") or []
    if not isinstance(dims_raw, list) or not all(isinstance(d, str) for d in dims_raw):
        raise RequestError("dimensions must be a list of names")
    if len(dims_raw) != len(set(dims_raw)):
        raise RequestError("dimensions contains duplicates")
    if len(dims_raw) > MAX_DIMENSIONS:
        raise RequestError(f"at most {MAX_DIMENSIONS} dimensions")
    for d in dims_raw:
        if d not in metric.dimensions:
            raise RequestError(
                f"unknown dimension {d!r} for metric {mid!r}; allowed: {sorted(metric.dimensions)}"
            )

    tr: TimeRange | None = None
    tr_raw = raw.get("time_range")
    if tr_raw is not None:
        if not isinstance(tr_raw, dict):
            raise RequestError("time_range must be an object or null")
        extra = sorted(set(tr_raw) - {"start", "end", "grain"})
        if extra:
            raise RequestError(f"unknown time_range key(s) {extra}")
        start, end = _date(tr_raw.get("start"), "time_range.start"), _date(tr_raw.get("end"), "time_range.end")
        grain = tr_raw.get("grain")
        if grain is not None and grain not in GRAINS:
            raise RequestError(f"time_range.grain {grain!r} must be one of {list(GRAINS)} or null")
        if start and end and start >= end:
            raise RequestError("time_range.start must be before time_range.end (end is exclusive)")
        if (start or end or grain) and metric.time_column is None:
            raise RequestError(f"metric {mid!r} has no time_column, so it cannot take a time_range")
        tr = TimeRange(start, end, grain) if (start or end or grain) else None

    filters_raw = raw.get("filters") or []
    if not isinstance(filters_raw, list):
        raise RequestError("filters must be a list")
    if len(filters_raw) > MAX_FILTERS:
        raise RequestError(f"at most {MAX_FILTERS} filters")
    filters: list[Filter] = []
    for i, f in enumerate(filters_raw):
        where = f"filters[{i}]"
        if not isinstance(f, dict) or set(f) != {"dimension", "op", "value"}:
            raise RequestError(f"{where} must be an object with exactly dimension, op, value")
        if f["dimension"] not in metric.dimensions:
            raise RequestError(
                f"{where}: unknown dimension {f['dimension']!r} for metric {mid!r}; "
                f"allowed: {sorted(metric.dimensions)}"
            )
        if f["op"] not in OPS:
            raise RequestError(f"{where}: op {f['op']!r} must be one of {list(OPS)}")
        if f["op"] in ("in", "not_in"):
            vals = f["value"]
            if not isinstance(vals, list) or not 1 <= len(vals) <= MAX_IN_VALUES:
                raise RequestError(f"{where}: value must be a list of 1..{MAX_IN_VALUES} items for {f['op']}")
            value: Any = [_scalar(v, f"{where}.value[]") for v in vals]
        else:
            value = _scalar(f["value"], f"{where}.value")
        filters.append(Filter(f["dimension"], f["op"], value))

    return MetricRequest(mid, tuple(dims_raw), tr, tuple(filters))


def compile_request(
    catalog: Catalog, request: MetricRequest, row_cap: int = DEFAULT_ROW_CAP
) -> CompiledQuery:
    """Build parameterised SQL. Re-checks names so a hand-built request is safe too."""
    metric: Metric | None = catalog.metrics.get(request.metric)
    if metric is None:
        raise RequestError(f"unknown metric {request.metric!r}")
    if metric.is_unsupported:
        raise RequestError(
            f"metric {metric.id!r} is defined but this dataset has no data for it: "
            f"{metric.unsupported_reason}"
        )
    for d in request.dimensions:
        if d not in metric.dimensions:
            raise RequestError(f"unknown dimension {d!r} for metric {metric.id!r}")
    if not 1 <= row_cap <= 100_000:
        raise RequestError("row_cap must be between 1 and 100000")

    select: list[str] = []
    columns: list[str] = []
    order: list[str] = []
    params: list[Any] = []
    where: list[str] = [f"({f})" for f in metric.filters]
    notes: list[str] = []

    tr = request.time_range
    if tr and tr.grain:
        if tr.grain not in GRAINS or metric.time_column is None:
            raise RequestError("invalid grain or metric without time_column")
        select.append(f"CAST(date_trunc('{tr.grain}', CAST({metric.time_column} AS TIMESTAMP)) AS DATE) AS period")
        columns.append("period")
        order.append("period")
    if tr and tr.start:
        where.append(f"CAST({metric.time_column} AS TIMESTAMP) >= CAST(? AS TIMESTAMP)")
        params.append(tr.start.isoformat())
    if tr and tr.end:
        where.append(f"CAST({metric.time_column} AS TIMESTAMP) < CAST(? AS TIMESTAMP)")
        params.append(tr.end.isoformat())

    for d in request.dimensions:
        select.append(f"{metric.dimensions[d]} AS {d}")
        columns.append(d)
    select.append(f"{metric.expression} AS value")
    columns.append("value")

    for f in request.filters:
        if f.dimension not in metric.dimensions or f.op not in OPS:
            raise RequestError(f"invalid filter {f!r}")
        expr = f"({metric.dimensions[f.dimension]})"
        if f.op in ("in", "not_in"):
            marks = ", ".join("?" for _ in f.value)
            where.append(f"{expr} {OPS[f.op]} ({marks})")
            params.extend(f.value)
        else:
            where.append(f"{expr} {OPS[f.op]} ?")
            params.append(f.value)

    n_group = len(select) - 1
    sql = f"SELECT {', '.join(select)} FROM {metric.from_clause}"
    if where:
        sql += " WHERE " + " AND ".join(where)
    if n_group:
        sql += " GROUP BY " + ", ".join(str(i) for i in range(1, n_group + 1))
    order.append("value DESC")
    order.extend(request.dimensions)  # deterministic tie-break
    sql += " ORDER BY " + ", ".join(order)
    sql += f" LIMIT {int(row_cap) + 1}"  # one sentinel row so the runner can flag truncation

    if request.dimensions:
        notes.append(f"{metric.id}: grouped rows may overlap if a dimension needs a one-to-many join; see the metric description")
    return CompiledQuery(metric.id, sql, tuple(params), tuple(columns), row_cap, tuple(notes))


@dataclass(frozen=True)
class Scope:
    """The orders an answer covers: the metric's FROM, plus ONLY the request's
    time range and filters. The metric's own baked-in filters are left out on
    purpose, so a data check can see orders the metric excluded (for example a
    delivered order with no payment, which final_sales leaves out)."""

    metric_id: str
    from_clause: str
    where: tuple[str, ...]
    params: tuple[Any, ...]


def compile_scope(catalog: Catalog, request: MetricRequest) -> Scope:
    metric = catalog.metrics.get(request.metric)
    if metric is None:
        raise RequestError(f"unknown metric {request.metric!r}")
    if metric.is_unsupported:
        raise RequestError(f"metric {metric.id!r} is unsupported and has no scope")
    where: list[str] = []
    params: list[Any] = []
    tr = request.time_range
    if tr and (tr.start or tr.end) and metric.time_column is None:
        raise RequestError(f"metric {metric.id!r} has no time_column")
    if tr and tr.start:
        where.append(f"CAST({metric.time_column} AS TIMESTAMP) >= CAST(? AS TIMESTAMP)")
        params.append(tr.start.isoformat())
    if tr and tr.end:
        where.append(f"CAST({metric.time_column} AS TIMESTAMP) < CAST(? AS TIMESTAMP)")
        params.append(tr.end.isoformat())
    for f in request.filters:
        if f.dimension not in metric.dimensions or f.op not in OPS:
            raise RequestError(f"invalid filter {f!r}")
        expr = f"({metric.dimensions[f.dimension]})"
        if f.op in ("in", "not_in"):
            marks = ", ".join("?" for _ in f.value)
            where.append(f"{expr} {OPS[f.op]} ({marks})")
            params.extend(f.value)
        else:
            where.append(f"{expr} {OPS[f.op]} ?")
            params.append(f.value)
    return Scope(metric.id, metric.from_clause, tuple(where), tuple(params))
