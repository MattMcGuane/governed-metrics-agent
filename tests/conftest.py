from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def prices_path() -> Path:
    return REPO_ROOT / "config" / "prices.yaml"


import os

import duckdb


@pytest.fixture(scope="session")
def olist_db() -> Path:
    """The real Olist DuckDB if it exists on this machine; otherwise skip."""
    path = Path(os.environ.get("OLIST_DB", "/workspace/forge/data/olist.duckdb"))
    if not path.is_file():
        pytest.skip(f"Olist database not found at {path}; run scripts/load_data.py")
    return path


@pytest.fixture
def tiny_db(tmp_path: Path) -> Path:
    """A tiny synthetic database with the Olist table shapes, safe for CI.

    o1: 2 items in 2 categories (fan-out bait), o2: 1 item, o3: no items.
    """
    path = tmp_path / "tiny.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE customers (customer_id VARCHAR, customer_state VARCHAR)")
    con.execute("INSERT INTO customers VALUES ('c1','SP'),('c2','RJ'),('c3','SP')")
    con.execute(
        "CREATE TABLE orders (order_id VARCHAR, customer_id VARCHAR, order_status VARCHAR, "
        "order_purchase_timestamp TIMESTAMP)"
    )
    con.execute(
        "INSERT INTO orders VALUES "
        "('o1','c1','delivered','2017-01-15 10:00:00'),"
        "('o2','c2','canceled','2017-02-03 12:00:00'),"
        "('o3','c3','delivered','2017-02-20 09:00:00')"
    )
    con.execute("CREATE TABLE products (product_id VARCHAR, product_category_name VARCHAR)")
    con.execute("INSERT INTO products VALUES ('p1','toys'),('p2','books')")
    con.execute(
        "CREATE TABLE order_items (order_id VARCHAR, order_item_id INTEGER, product_id VARCHAR, "
        "price DOUBLE, freight_value DOUBLE)"
    )
    con.execute("INSERT INTO order_items VALUES ('o1',1,'p1',10,1),('o1',2,'p2',20,2),('o2',1,'p1',5,1)")
    con.close()
    return path
