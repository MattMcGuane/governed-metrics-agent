"""Run a compiled query read-only, with a row cap and a wall-clock timeout."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from governed_metrics_agent.metrics.compiler import (
    CompiledQuery,
    MetricRequest,
    compile_request,
    validate_request,
)
from governed_metrics_agent.metrics.guard import assert_single_select
from governed_metrics_agent.metrics.loader import Catalog

DEFAULT_TIMEOUT_S = 30.0


class QueryTimeout(RuntimeError):
    pass


@dataclass(frozen=True)
class RunResult:
    metric_id: str
    sql: str
    params: tuple[Any, ...]
    columns: tuple[str, ...]
    rows: list[tuple]
    truncated: bool
    elapsed_ms: float
    notes: tuple[str, ...] = ()


def connect_readonly(db_path: Path | str) -> duckdb.DuckDBPyConnection:
    """Open the database read-only and switch off file/network access."""
    con = duckdb.connect(str(db_path), read_only=True)
    con.execute("SET enable_external_access=false")
    con.execute("SET lock_configuration=true")
    return con


def execute_readonly(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    params: tuple[Any, ...] = (),
    row_cap: int = 1000,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> tuple[list[str], list[tuple], bool, float]:
    """Single-SELECT guard, then run with a timer that interrupts slow queries."""
    assert_single_select(con, sql)
    timer = threading.Timer(timeout_s, con.interrupt)
    started = time.perf_counter()
    timer.start()
    try:
        cur = con.execute(sql, list(params))
        columns = [d[0] for d in cur.description]
        rows = cur.fetchmany(row_cap + 1)
    except duckdb.InterruptException as exc:
        raise QueryTimeout(f"query exceeded {timeout_s}s and was interrupted") from exc
    finally:
        timer.cancel()
    elapsed_ms = (time.perf_counter() - started) * 1000
    return columns, rows[:row_cap], len(rows) > row_cap, elapsed_ms


def run_compiled(
    query: CompiledQuery, db_path: Path | str, timeout_s: float = DEFAULT_TIMEOUT_S
) -> RunResult:
    con = connect_readonly(db_path)
    try:
        cols, rows, truncated, ms = execute_readonly(
            con, query.sql, query.params, query.row_cap, timeout_s
        )
    finally:
        con.close()
    return RunResult(query.metric_id, query.sql, query.params, tuple(cols), rows, truncated, ms, query.notes)


def run(
    catalog: Catalog,
    request: MetricRequest | dict,
    db_path: Path | str,
    row_cap: int = 1000,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> RunResult:
    """Validate (if given raw JSON), compile, and run. Returns rows + SQL + metric id."""
    if isinstance(request, dict):
        request = validate_request(catalog, request)
    return run_compiled(compile_request(catalog, request, row_cap), db_path, timeout_s)


def check_catalog(catalog: Catalog, db_path: Path | str) -> list[str]:
    """EXPLAIN every metric (plain, and with each dimension) against the database.

    Returns a list of problems; empty means every definition compiles.
    Useful right after hand-editing metrics.yaml.
    """
    problems: list[str] = []
    con = connect_readonly(db_path)
    try:
        for m in catalog.metrics.values():
            if m.is_unsupported:
                continue
            variants = [()] + [(d,) for d in m.dimensions]
            for dims in variants:
                q = compile_request(catalog, MetricRequest(m.id, dims))
                try:
                    assert_single_select(con, q.sql)
                    con.execute("EXPLAIN " + q.sql, list(q.params))
                except Exception as exc:  # noqa: BLE001 - report every failure
                    problems.append(f"{m.id} dims={list(dims)}: {exc}")
    finally:
        con.close()
    return problems
