"""Locate or build the local Olist DuckDB file.

The committed snapshot is `data/olist/*.parquet` (six tables). The DuckDB
file at `data/olist.duckdb` is gitignored and is built automatically on
first use, or by `python scripts/load_data.py`.
"""

from __future__ import annotations

import os
from pathlib import Path

import duckdb

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PARQUET_DIR = REPO_ROOT / "data" / "olist"
DEFAULT_DB = REPO_ROOT / "data" / "olist.duckdb"

# Official Olist CSV filenames -> table names (used with --csv-dir).
CSV_TABLES: dict[str, str] = {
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

# The six tables committed as parquet in data/olist/.
PARQUET_TABLES: tuple[str, ...] = (
    "customers",
    "orders",
    "order_items",
    "order_payments",
    "products",
    "product_category_translation",
)

EXPECTED_COUNTS: dict[str, int] = {
    "customers": 99_441,
    "orders": 99_441,
    "order_items": 112_650,
    "order_payments": 103_886,
    "products": 32_951,
    "product_category_translation": 71,
}


def _prepare_output(output: Path, replace: bool) -> None:
    output = output.resolve()
    if output.exists() and not replace:
        raise FileExistsError(f"{output} already exists. Pass --replace to rebuild it.")
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    wal = Path(str(output) + ".wal")
    if wal.exists():
        wal.unlink()


def build_from_parquet(parquet_dir: Path, output: Path, replace: bool = False) -> dict[str, int]:
    """Create a DuckDB file from data/olist/*.parquet."""
    parquet_dir = Path(parquet_dir).resolve()
    output = Path(output)
    if not parquet_dir.is_dir():
        raise FileNotFoundError(f"Parquet directory does not exist: {parquet_dir}")
    missing = [name for name in PARQUET_TABLES if not (parquet_dir / f"{name}.parquet").is_file()]
    if missing:
        raise FileNotFoundError(
            f"Missing parquet file(s) in {parquet_dir}: {', '.join(n + '.parquet' for n in missing)}."
        )
    _prepare_output(output, replace)
    counts: dict[str, int] = {}
    con = duckdb.connect(str(output.resolve()))
    try:
        for table in PARQUET_TABLES:
            path = parquet_dir / f"{table}.parquet"
            con.execute(f"CREATE TABLE {table} AS SELECT * FROM read_parquet(?)", [str(path)])
            counts[table] = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        con.close()
    return counts


def build_from_csv(csv_dir: Path, output: Path, replace: bool = False) -> dict[str, int]:
    """Create a DuckDB file from the official Olist CSV filenames."""
    csv_dir = Path(csv_dir).resolve()
    output = Path(output)
    if not csv_dir.is_dir():
        raise FileNotFoundError(f"CSV directory does not exist: {csv_dir}")
    missing = [name for name in CSV_TABLES if not (csv_dir / name).is_file()]
    if missing:
        raise FileNotFoundError(
            f"Missing CSV file(s) in {csv_dir}: {', '.join(missing)}. See data/README.md."
        )
    _prepare_output(output, replace)
    counts: dict[str, int] = {}
    con = duckdb.connect(str(output.resolve()))
    try:
        for filename, table in CSV_TABLES.items():
            path = csv_dir / filename
            con.execute(
                f"CREATE TABLE {table} AS SELECT * FROM read_csv_auto(?, header=true)",
                [str(path)],
            )
            counts[table] = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        con.close()
    return counts


# Older name used by tests/scripts: CSV builder.
TABLES = CSV_TABLES
build_database = build_from_csv


def ensure_database(
    path: Path | str | None = None,
    parquet_dir: Path | str | None = None,
) -> Path:
    """Return the DuckDB path, building it from parquet if the file is missing.

    Honors $OLIST_DB when `path` is omitted: if that file exists, it is used
    as-is and not rebuilt. A missing $OLIST_DB path is an error (we will not
    silently write somewhere else).
    """
    if path is not None:
        db = Path(path)
    elif os.environ.get("OLIST_DB"):
        db = Path(os.environ["OLIST_DB"])
        if not db.is_file():
            raise FileNotFoundError(
                f"OLIST_DB is set to {db} but that file does not exist."
            )
        return db
    else:
        db = DEFAULT_DB

    if db.is_file():
        return db

    src = Path(parquet_dir) if parquet_dir is not None else DEFAULT_PARQUET_DIR
    tmp = db.with_name(db.name + ".building")
    try:
        build_from_parquet(src, tmp, replace=True)
        tmp.replace(db)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    return db
