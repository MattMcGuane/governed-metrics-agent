#!/usr/bin/env python3
"""Load the Olist CSVs into a local DuckDB file.

The CSVs and the resulting .duckdb file stay off git. See data/README.md
and data/ATTRIBUTION.md (CC BY-NC-SA 4.0).

Examples:
  python scripts/load_data.py --csv-dir /workspace/forge/data --output data/olist.duckdb
  python scripts/load_data.py --csv-dir data/raw --output data/olist.duckdb
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import duckdb

# Map official Olist filenames to shorter table names in the database.
TABLES: dict[str, str] = {
    "olist_customers_dataset.csv": "customers",
    "olist_geolocation_dataset.csv": "geolocation",
    "olist_order_items_dataset.csv": "order_items",
    "olist_order_payments_dataset.csv": "order_payments",
    "olist_order_reviews_dataset.csv": "order_reviews",
    "olist_orders_dataset.csv": "orders",
    "olist_products_dataset.csv": "products",
    "olist_sellers_dataset.csv": "sellers",
    "product_category_name_translation.csv": "product_category_translation",
}

DEFAULT_CSV_DIR = Path("/workspace/forge/data")


def build_database(csv_dir: Path, output: Path, replace: bool = False) -> dict[str, int]:
    """Create (or replace) a DuckDB file and load every known Olist CSV.

    Returns a dict of table name -> row count.
    """
    csv_dir = csv_dir.resolve()
    output = output.resolve()
    if not csv_dir.is_dir():
        raise FileNotFoundError(f"CSV directory does not exist: {csv_dir}")

    missing = [name for name in TABLES if not (csv_dir / name).is_file()]
    if missing:
        listed = ", ".join(missing)
        raise FileNotFoundError(
            f"Missing CSV file(s) in {csv_dir}: {listed}. "
            "See data/README.md for how to download them."
        )

    if output.exists() and not replace:
        raise FileExistsError(
            f"{output} already exists. Pass --replace to rebuild it."
        )

    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    wal = Path(str(output) + ".wal")
    if wal.exists():
        wal.unlink()

    counts: dict[str, int] = {}
    con = duckdb.connect(str(output))
    try:
        for filename, table in TABLES.items():
            path = csv_dir / filename
            # read_csv_auto infers types; header=true keeps the published column names.
            con.execute(
                f"CREATE TABLE {table} AS SELECT * FROM read_csv_auto(?, header=true)",
                [str(path)],
            )
            counts[table] = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        con.close()
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--csv-dir",
        type=Path,
        default=DEFAULT_CSV_DIR,
        help=f"Directory containing the official Olist CSV filenames (default: {DEFAULT_CSV_DIR})",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("data/olist.duckdb"),
        help="DuckDB file to write (default: data/olist.duckdb)",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Overwrite the output file if it already exists.",
    )
    args = parser.parse_args(argv)

    counts = build_database(args.csv_dir, args.output, replace=args.replace)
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
