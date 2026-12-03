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
TOP_KEYS = {"version", "metrics", "refusals", "ambiguous_terms", "checks"}
SEVERITIES = ("critical", "warning")
CHECK_REQUIRED = {"id", "description", "severity", "applies_to", "orders_sql"}
CHECK_OPTIONAL = {"unit"}
ACTIVE = "active"
UNSUPPORTED = "unsupported"
METRIC_STATUSES = {ACTIVE, UNSUPPORTED}
ACTIVE_REQUIRED = {"label", "description", "owner", "expression", "from"}
ACTIVE_OPTIONAL = {"filters", "time_column", "dimensions", "status"}
UNSUPPORTED_REQUIRED = {"label", "description", "owner", "status", "unsupported_reason"}
UNSUPPORTED_OPTIONAL = {"expression", "from", "filters", "time_column", "dimensions"}
AMBIGUOUS_REQUIRED = {"term", "question", "options"}
AMBIGUOUS_OPTIONAL: set[str] = set()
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
    status: str = "active"
    unsupported_reason: str | None = None

    @property
    def is_unsupported(self) -> bool:
        return self.status == UNSUPPORTED


@dataclass(frozen=True)
class Refusal:
    topic: str
    reason: str
    pattern: re.Pattern[str] | None = None


@dataclass(frozen=True)
class AmbiguousTerm:
    term: str
    question: str
    options: tuple[str, ...]  # metric ids


@dataclass(frozen=True)
class Check:
    """A plain-language "this should never happen" rule over orders.

    `orders_sql` is a SELECT returning the order_id of every violating order.
    The runner intersects it with the question's scope (time range + filters).
    `applies_to` is None for all metrics, else the metric ids that show it.
    """

    id: str
    description: str
    severity: str
    applies_to: tuple[str, ...] | None
    orders_sql: str
    unit: str = "orders"

    def applies(self, metric_id: str) -> bool:
        return self.applies_to is None or metric_id in self.applies_to


@dataclass(frozen=True)
class Catalog:
    version: int
    metrics: dict[str, Metric]
    refusals: tuple[Refusal, ...]
    ambiguous_terms: tuple[AmbiguousTerm, ...] = ()
    checks: tuple[Check, ...] = ()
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
        ambiguous_terms=catalog.ambiguous_terms,
        checks=catalog.checks,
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
        metrics[mid] = _parse_metric(mid, body, source, where)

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

    ambiguous = _parse_ambiguous_terms(raw.get("ambiguous_terms") or [], metrics, source)
    return Catalog(
        version=SUPPORTED_VERSION,
        metrics=metrics,
        refusals=tuple(refusals),
        ambiguous_terms=ambiguous,
        checks=_parse_checks(raw.get("checks") or [], metrics, source),
    )


def _parse_checks(raw_checks: Any, metrics: dict[str, Metric], source: str) -> tuple[Check, ...]:
    if not isinstance(raw_checks, list):
        raise _err(source, "checks", "must be a list")
    seen: set[str] = set()
    checks: list[Check] = []
    for i, item in enumerate(raw_checks):
        where = f"checks[{i}]"
        if not isinstance(item, dict):
            raise _err(source, where, "must be a mapping")
        _check_keys(item, CHECK_REQUIRED, CHECK_OPTIONAL, source, where)
        cid = item["id"]
        if not isinstance(cid, str) or not _ID_RE.match(cid):
            raise _err(source, f"{where}.id", "must match [a-z][a-z0-9_]*")
        if cid in seen:
            raise _err(source, f"{where}.id", f"duplicate check id {cid!r}")
        seen.add(cid)
        severity = item["severity"]
        if severity not in SEVERITIES:
            raise _err(source, f"{where}.severity", f"must be one of {list(SEVERITIES)}")
        applies = item["applies_to"]
        if applies == "all":
            applies_to = None
        elif isinstance(applies, list) and applies:
            for mid in applies:
                if not isinstance(mid, str) or mid not in metrics:
                    known = ", ".join(metrics) or "(none)"
                    raise _err(source, f"{where}.applies_to", f"unknown metric {mid!r}; catalog has: {known}")
            applies_to = tuple(applies)
        else:
            raise _err(source, f"{where}.applies_to", "must be 'all' or a non-empty list of metric ids")
        sql = _safe_sql(item["orders_sql"], source, f"{where}.orders_sql")
        if not re.match(r"^(select|with)\b", sql, re.IGNORECASE):
            raise _err(source, f"{where}.orders_sql", "must be a SELECT that returns order_id")
        checks.append(
            Check(
                id=cid,
                description=_str(item["description"], source, f"{where}.description"),
                severity=severity,
                applies_to=applies_to,
                orders_sql=sql,
                unit=_str(item.get("unit", "orders"), source, f"{where}.unit"),
            )
        )
    return tuple(checks)


def _parse_metric(mid: str, body: dict[str, Any], source: str, where: str) -> Metric:
    status_raw = body.get("status", ACTIVE)
    if not isinstance(status_raw, str) or status_raw not in METRIC_STATUSES:
        raise _err(source, f"{where}.status", f"must be one of {sorted(METRIC_STATUSES)}")
    if status_raw == UNSUPPORTED:
        _check_keys(body, UNSUPPORTED_REQUIRED, UNSUPPORTED_OPTIONAL, source, where)
    else:
        _check_keys(body, ACTIVE_REQUIRED, ACTIVE_OPTIONAL, source, where)

    expression = from_clause = time_column = None
    filters: tuple[str, ...] = ()
    dims: dict[str, str] = {}
    if status_raw == ACTIVE or body.get("expression") is not None:
        expression = _safe_sql(body["expression"], source, f"{where}.expression")
        if not _AGG_RE.search(expression):
            raise _err(source, f"{where}.expression", "must be an aggregate (e.g. COUNT(...), SUM(...))")
    if status_raw == ACTIVE or body.get("from") is not None:
        from_clause = _safe_sql(body["from"], source, f"{where}.from")
        if re.search(r"\b(where|group\s+by|order\s+by|limit|having)\b", from_clause, re.IGNORECASE):
            raise _err(source, f"{where}.from", "must be tables and joins only; put predicates in `filters`")
    if "filters" in body or status_raw == ACTIVE:
        raw_filters = body.get("filters") or []
        if not isinstance(raw_filters, list):
            raise _err(source, f"{where}.filters", "must be a list of SQL predicates")
        filters = tuple(
            _safe_sql(f, source, f"{where}.filters[{i}]") for i, f in enumerate(raw_filters)
        )
    if body.get("time_column") is not None:
        time_column = _safe_sql(body["time_column"], source, f"{where}.time_column")
    raw_dims = body.get("dimensions") or {}
    if not isinstance(raw_dims, dict):
        raise _err(source, f"{where}.dimensions", "must be a mapping of name -> SQL expression")
    for name, expr in raw_dims.items():
        if not isinstance(name, str) or not _ID_RE.match(name):
            raise _err(source, f"{where}.dimensions", f"name {name!r} must match [a-z][a-z0-9_]*")
        if name in RESERVED_DIMENSIONS:
            raise _err(source, f"{where}.dimensions.{name}", "name is reserved for output columns")
        dims[name] = _safe_sql(expr, source, f"{where}.dimensions.{name}")

    reason = None
    if status_raw == UNSUPPORTED:
        reason = _str(body["unsupported_reason"], source, f"{where}.unsupported_reason")

    return Metric(
        id=mid,
        label=_str(body["label"], source, f"{where}.label"),
        description=_str(body["description"], source, f"{where}.description"),
        owner=_str(body["owner"], source, f"{where}.owner"),
        expression=expression or "",
        from_clause=from_clause or "",
        filters=filters,
        time_column=time_column,
        dimensions=dims,
        status=status_raw,
        unsupported_reason=reason,
    )


def _parse_ambiguous_terms(
    raw_terms: Any, metrics: dict[str, Metric], source: str
) -> tuple[AmbiguousTerm, ...]:
    if not isinstance(raw_terms, list):
        raise _err(source, "ambiguous_terms", "must be a list")
    seen: set[str] = set()
    terms: list[AmbiguousTerm] = []
    for i, item in enumerate(raw_terms):
        where = f"ambiguous_terms[{i}]"
        if not isinstance(item, dict):
            raise _err(source, where, "must be a mapping with term, question, options")
        _check_keys(item, AMBIGUOUS_REQUIRED, AMBIGUOUS_OPTIONAL, source, where)
        term = _str(item["term"], source, f"{where}.term").lower()
        if term in seen:
            raise _err(source, where, f"duplicate term {term!r}")
        seen.add(term)
        options_raw = item["options"]
        if not isinstance(options_raw, list) or len(options_raw) < 2:
            raise _err(source, f"{where}.options", "must be a list of at least two metric ids")
        options: list[str] = []
        for j, mid in enumerate(options_raw):
            if not isinstance(mid, str) or mid not in metrics:
                known = ", ".join(metrics) or "(none)"
                raise _err(source, f"{where}.options[{j}]", f"unknown metric {mid!r}; catalog has: {known}")
            if mid in options:
                raise _err(source, f"{where}.options[{j}]", f"duplicate metric id {mid!r}")
            options.append(mid)
        terms.append(
            AmbiguousTerm(
                term=term,
                question=_str(item["question"], source, f"{where}.question"),
                options=tuple(options),
            )
        )
    return tuple(terms)


def _mentions_metric(question: str, metric: Metric) -> bool:
    """True when the question already names this metric by label or id."""
    if re.search(rf"\b{re.escape(metric.label)}\b", question, re.IGNORECASE):
        return True
    if re.search(rf"\b{re.escape(metric.id)}\b", question, re.IGNORECASE):
        return True
    spaced = metric.id.replace("_", " ")
    if spaced != metric.id and re.search(rf"\b{re.escape(spaced)}\b", question, re.IGNORECASE):
        return True
    return False


def match_ambiguous_term(catalog: Catalog, question: str) -> AmbiguousTerm | None:
    """Return the first ambiguous term whose bare word appears, if no option is named.

    A question like "total sales last month" names the Total sales label, so it
    does not match. "how many sales?" or "what was revenue?" does.
    """
    for term in catalog.ambiguous_terms:
        # Any catalog metric label or id (not only this term's options) counts
        # as already named, so "returned sales" and "total sales last month"
        # do not trigger a clarification.
        if any(_mentions_metric(question, m) for m in catalog.metrics.values()):
            continue
        if re.search(rf"\b{re.escape(term.term)}\b", question, re.IGNORECASE):
            return term
    return None


def format_clarification(catalog: Catalog, term: AmbiguousTerm) -> str:
    lines = [f"Clarification needed: {term.question}", "", "Options:"]
    for mid in term.options:
        m = catalog.metrics[mid]
        lines.append(f"- {mid} — {m.label}: {m.description}")
    return "\n".join(lines)
