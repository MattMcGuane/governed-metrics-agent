"""Data-validation layer: checks and the reconciliation invariant.

Everything here is deterministic SQL run by code AFTER the model call, so it
costs no tokens and does not touch the cached prompt prefix.

  * Catalog `checks:` are rules a person wrote ("this should never happen").
    Each returns the order_ids that break the rule. We intersect them with the
    SCOPE of the question (its time range and filters) and count.
  * Reconciliation is built in, not YAML: final + cancelled + open sales must
    equal total sales for the same period. Any gap is a CRITICAL flag.

A check that fails to run is reported (as a critical "could not be evaluated"
flag), never silently dropped: an unverified answer is worse than a noisy one.

Scope = the answered metric's FROM + the request's time range and filters.
The metric's own baked-in filters are deliberately NOT applied, so a check can
see the orders a metric excluded. Dimensions the question groups by are
ignored: flags describe the whole period, not each group.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from governed_metrics_agent.metrics.compiler import (
    MetricRequest,
    RequestError,
    TimeRange,
    compile_request,
    compile_scope,
)
from governed_metrics_agent.metrics.guard import assert_single_select
from governed_metrics_agent.metrics.loader import Catalog, Check
from governed_metrics_agent.metrics.runner import (
    DEFAULT_TIMEOUT_S,
    connect_readonly,
    execute_readonly,
)

CRITICAL = "critical"
WARNING = "warning"
RECONCILIATION_ID = "reconciliation"
# final + cancelled + open must equal total (ids come from Matthew's catalog).
RECON_TOTAL = "total_sales"
RECON_PARTS = ("final_sales", "cancelled_sales", "open_sales")
DEFAULT_DRILL_LIMIT = 50
MAX_DRILL_LIMIT = 1000


@dataclass(frozen=True)
class Flag:
    check_id: str
    severity: str
    message: str
    count: int | None = None  # violating orders, or the reconciliation gap
    error: str | None = None  # set when the check could not be evaluated
    kind: str = "check"  # check | reconciliation


@dataclass(frozen=True)
class FlagReport:
    flags: tuple[Flag, ...] = ()
    reconciliation_skipped: str | None = None  # why reconciliation could not run

    @property
    def critical(self) -> tuple[Flag, ...]:
        return tuple(f for f in self.flags if f.severity == CRITICAL)

    @property
    def warnings(self) -> tuple[Flag, ...]:
        return tuple(f for f in self.flags if f.severity == WARNING)


def _plural(n: int) -> str:
    return f"{n:,} order" if n == 1 else f"{n:,} orders"


def wrap_check_sql(catalog: Catalog, check: Check, request: MetricRequest, *, count: bool, limit: int = 0) -> tuple[str, tuple[Any, ...]]:
    """Intersect a check's violating order_ids with the question's scope."""
    scope = compile_scope(catalog, request)
    where = f" WHERE {' AND '.join(scope.where)}" if scope.where else ""
    head = (
        f"WITH scope AS (SELECT DISTINCT o.order_id AS order_id FROM {scope.from_clause}{where}), "
        f"flagged AS ({check.orders_sql}) "
    )
    if count:
        body = "SELECT COUNT(DISTINCT f.order_id) AS n FROM flagged f JOIN scope s ON s.order_id = f.order_id"
    else:
        body = (
            "SELECT DISTINCT f.order_id AS order_id FROM flagged f JOIN scope s ON s.order_id = f.order_id "
            f"ORDER BY 1 LIMIT {int(limit) + 1}"
        )
    return head + body, scope.params


def run_checks(
    catalog: Catalog,
    request: MetricRequest,
    db_path: Path | str,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> FlagReport:
    """Evaluate every applicable check plus reconciliation for one answered request."""
    flags: list[Flag] = []
    con = connect_readonly(db_path)
    try:
        for check in catalog.checks:
            if not check.applies(request.metric):
                continue
            try:
                sql, params = wrap_check_sql(catalog, check, request, count=True)
                _, rows, _, _ = execute_readonly(con, sql, params, 1, timeout_s)
                n = int(rows[0][0])
            except Exception as exc:  # noqa: BLE001 - reported, not swallowed
                flags.append(
                    Flag(check.id, CRITICAL, f"check {check.id!r} could not be evaluated: {exc}", error=str(exc))
                )
                continue
            if n:
                flags.append(Flag(check.id, check.severity, check.description, n))

        recon_flag, skipped = reconcile(catalog, request, con, timeout_s) if request.metric in (RECON_TOTAL, *RECON_PARTS) else (None, None)
        if recon_flag is not None:
            flags.append(recon_flag)
    finally:
        con.close()
    # critical first, then by catalog order (stable)
    ordered = sorted(flags, key=lambda f: 0 if f.severity == CRITICAL else 1)
    return FlagReport(tuple(ordered), skipped)


def reconcile(
    catalog: Catalog, request: MetricRequest, con: Any, timeout_s: float = DEFAULT_TIMEOUT_S
) -> tuple[Flag | None, str | None]:
    """final + cancelled + open == total for the question's period and filters.

    Returns (flag or None, skip reason or None). Missing/unsupported metric
    ids, or filters the other metrics cannot take, skip the check with a reason
    rather than raising.
    """
    needed = (RECON_TOTAL, *RECON_PARTS)
    missing = [m for m in needed if m not in catalog.metrics or catalog.metrics[m].is_unsupported]
    if missing:
        return None, f"reconciliation skipped: catalog lacks supported metric(s) {missing}"

    counts: dict[str, int] = {}
    try:
        for mid in needed:
            tr = request.time_range
            req = MetricRequest(mid, (), TimeRange(tr.start, tr.end, None) if tr else None, request.filters)
            q = compile_request(catalog, req, row_cap=1)
            _, rows, _, _ = execute_readonly(con, q.sql, q.params, 1, timeout_s)
            counts[mid] = int(rows[0][0]) if rows else 0
    except RequestError as exc:
        return None, f"reconciliation skipped: {exc}"
    except Exception as exc:  # noqa: BLE001 - a broken invariant query is reported
        return Flag(RECONCILIATION_ID, CRITICAL, f"reconciliation could not be evaluated: {exc}", error=str(exc), kind="reconciliation"), None

    parts = sum(counts[m] for m in RECON_PARTS)
    gap = counts[RECON_TOTAL] - parts
    if gap == 0:
        return None, None
    msg = (
        f"reconciliation gap of {abs(gap):,}: final + cancelled + open sales = {parts:,} "
        f"but total sales = {counts[RECON_TOTAL]:,}"
    )
    return Flag(RECONCILIATION_ID, CRITICAL, msg, gap, kind="reconciliation"), None


def list_flagged_orders(
    catalog: Catalog,
    check_id: str,
    request: MetricRequest,
    db_path: Path | str,
    limit: int = DEFAULT_DRILL_LIMIT,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> tuple[Check, list[str], bool]:
    """Drill-down: order ids that break one check within the question's scope.

    Returns (check, order_ids, truncated). `limit` is capped at MAX_DRILL_LIMIT.
    """
    checks = {c.id: c for c in catalog.checks}
    if check_id not in checks:
        raise RequestError(f"unknown check {check_id!r}; catalog has: {', '.join(checks) or '(none)'}")
    limit = max(1, min(int(limit), MAX_DRILL_LIMIT))
    check = checks[check_id]
    sql, params = wrap_check_sql(catalog, check, request, count=False, limit=limit)
    con = connect_readonly(db_path)
    try:
        _, rows, _, _ = execute_readonly(con, sql, params, limit + 1, timeout_s)
    finally:
        con.close()
    ids = [r[0] for r in rows]
    return check, ids[:limit], len(ids) > limit


def check_checks(catalog: Catalog, db_path: Path | str) -> list[str]:
    """For `--check`: every check must compile and return a single order_id column."""
    problems: list[str] = []
    base = next((m for m in catalog.metrics.values() if not m.is_unsupported), None)
    if base is None:
        return ["no supported metric to scope checks against"] if catalog.checks else []
    req = MetricRequest(base.id)
    con = connect_readonly(db_path)
    try:
        for check in catalog.checks:
            try:
                con_cols = con.execute(f"SELECT * FROM ({check.orders_sql}) AS t LIMIT 0").description
                names = [d[0] for d in con_cols]
                if names != ["order_id"]:
                    problems.append(f"check {check.id}: orders_sql must return exactly one column named order_id, got {names}")
                    continue
                sql, params = wrap_check_sql(catalog, check, req, count=True)
                assert_single_select(con, sql)
                con.execute("EXPLAIN " + sql, list(params))
            except Exception as exc:  # noqa: BLE001
                problems.append(f"check {check.id}: {exc}")
    finally:
        con.close()
    return problems


SEVERITY_LABELS = {CRITICAL: "CRITICAL_FINANCIAL", WARNING: "WARNING"}


def plural_orders(n: int) -> str:
    return _plural(n)


def reconciliation_note(report: FlagReport, flag: Flag) -> str:
    """"; same count as <check id>" when a critical check explains the gap."""
    same = [x.check_id for x in report.critical if x.kind == "check" and x.count == abs(flag.count or 0)]
    return f"; same count as {same[0]}" if same else ""


def format_flags(report: FlagReport) -> list[str]:
    """Lines for the flags section that follows the answer. Empty when clean.

    CRITICAL flags are listed first, then WARNING lines. Zero-count checks
    are already omitted from the report, so this is silent when nothing fired.
    """
    if not report.flags:
        return []
    crit = SEVERITY_LABELS[CRITICAL]
    lines = ["Data flags for this period:"]
    for f in report.critical:
        if f.error:
            lines.append(f"{crit}: {f.message}")
        elif f.kind == "reconciliation":
            lines.append(f"{crit}: {f.message}{reconciliation_note(report, f)}.")
        else:
            lines.append(f"{crit}: {_plural(f.count or 0)}: {f.message}. [{f.check_id}]")
    for f in report.warnings:
        lines.append(f"{SEVERITY_LABELS[WARNING]}: {_plural(f.count or 0)}: {f.message}. [{f.check_id}]")
    return lines
