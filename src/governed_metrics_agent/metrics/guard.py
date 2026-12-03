"""SQL safety checks.

Defence in depth, not a sandbox on its own:
  1. catalog fragments (expression, from, filters, dimensions) are checked
     for stacked statements, comments, and write/DDL/file keywords;
  2. the final compiled SQL must parse as exactly one SELECT (DuckDB's own
     parser decides, not a regex);
  3. the runner opens the database read-only and disables external access.
"""

from __future__ import annotations

import re
from typing import Any

import duckdb

FORBIDDEN_WORDS = (
    "insert update delete drop alter create attach detach copy pragma install "
    "load export import call set reset truncate grant revoke use checkpoint "
    "vacuum glob"
).split()
_FORBIDDEN_RE = re.compile(r"\b(" + "|".join(FORBIDDEN_WORDS) + r")\b", re.IGNORECASE)
_FILE_FUNC_RE = re.compile(r"\b(read_\w+|write_\w+|parquet_\w+|http\w*|s3\w*)\s*\(", re.IGNORECASE)
_STRING_RE = re.compile(r"'(?:[^']|'')*'")


class UnsafeSQLError(ValueError):
    """SQL did not pass the read-only / single-SELECT guard."""


def strip_string_literals(sql: str) -> str:
    return _STRING_RE.sub("''", sql)


def assert_fragment_safe(fragment: str, where: str) -> None:
    """Reject catalog fragments that could smuggle a second statement or a write."""
    bare = strip_string_literals(fragment)
    if ";" in bare:
        raise UnsafeSQLError(f"{where}: ';' is not allowed (one statement only)")
    if "--" in bare or "/*" in bare or "*/" in bare:
        raise UnsafeSQLError(f"{where}: SQL comments are not allowed")
    m = _FORBIDDEN_RE.search(bare)
    if m:
        raise UnsafeSQLError(f"{where}: keyword {m.group(1).upper()!r} is not allowed")
    m = _FILE_FUNC_RE.search(bare)
    if m:
        raise UnsafeSQLError(f"{where}: function {m.group(1)!r} is not allowed")


def assert_single_select(con: Any, sql: str) -> None:
    """Require that `sql` parses as exactly one SELECT statement."""
    try:
        statements = con.extract_statements(sql)
    except duckdb.Error as exc:
        raise UnsafeSQLError(f"SQL did not parse: {exc}") from exc
    if len(statements) != 1:
        raise UnsafeSQLError(f"expected exactly one statement, got {len(statements)}")
    if statements[0].type != duckdb.StatementType.SELECT:
        raise UnsafeSQLError(f"only SELECT is allowed, got {statements[0].type.name}")
    assert_fragment_safe(sql, "compiled SQL")
