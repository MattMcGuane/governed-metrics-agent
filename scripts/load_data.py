#!/usr/bin/env python3
"""Build the local Olist DuckDB file.

Default: read the committed parquet snapshot in data/olist/ and write
data/olist.duckdb (gitignored). That also happens automatically the first
time the ask CLI or the tests need the database.

The CSV path is still available for a full nine-table load from the official
filenames. The DuckDB file and any CSVs stay off git. See data/README.md
and data/ATTRIBUTION.md (data is CC BY-NC-SA 4.0).

Examples:
  python scripts/load_data.py
  python scripts/load_data.py --replace
  python scripts/load_data.py --csv-dir /workspace/forge/data --output data/olist.duckdb
  python scripts/load_data.py --csv-dir data/raw --output data/olist.duckdb
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Allow `python scripts/load_data.py` without an editable install.
_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC = _REPO_ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from governed_metrics_agent.data import (  # noqa: E402
    CSV_TABLES,
    DEFAULT_DB,
    DEFAULT_PARQUET_DIR,
    PARQUET_TABLES,
    TABLES,  # re-exported for existing tests: `from load_data import TABLES`
    build_database,
    build_from_csv,
    build_from_parquet,
    ensure_database,
)

__all__ = [
    "CSV_TABLES",
    "PARQUET_TABLES",
    "TABLES",
    "build_database",
    "build_from_csv",
    "build_from_parquet",
    "ensure_database",
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--parquet-dir",
        type=Path,
        default=DEFAULT_PARQUET_DIR,
        help=f"Directory of table.parquet files (default: {DEFAULT_PARQUET_DIR})",
    )
    parser.add_argument(
        "--csv-dir",
        type=Path,
        default=None,
        help="Directory containing the official Olist CSV filenames (optional; overrides parquet)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_DB,
        help=f"DuckDB file to write (default: {DEFAULT_DB})",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Overwrite the output file if it already exists.",
    )
    args = parser.parse_args(argv)

    if args.csv_dir is not None:
        counts = build_from_csv(args.csv_dir, args.output, replace=args.replace)
    else:
        counts = build_from_parquet(args.parquet_dir, args.output, replace=args.replace)
    print(f"Wrote {args.output}")
    for table, n in counts.items():
        print(f"  {table}: {n:,} rows")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (FileNotFoundError, FileExistsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
