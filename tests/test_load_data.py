from pathlib import Path

import duckdb
import pytest

from load_data import TABLES, build_database


def _write_mini_olist(csv_dir: Path) -> None:
    """Tiny stand-ins with the official filenames — not the real dataset."""
    (csv_dir / "olist_customers_dataset.csv").write_text(
        "customer_id,customer_unique_id,customer_zip_code_prefix,customer_city,customer_state\n"
        "c1,u1,12345,sao paulo,SP\n"
    )
    (csv_dir / "olist_geolocation_dataset.csv").write_text(
        "geolocation_zip_code_prefix,geolocation_lat,geolocation_lng,geolocation_city,geolocation_state\n"
        "12345,-23.5,-46.6,sao paulo,SP\n"
    )
    (csv_dir / "olist_order_items_dataset.csv").write_text(
        "order_id,order_item_id,product_id,seller_id,shipping_limit_date,price,freight_value\n"
        "o1,1,p1,s1,2018-01-01,10.0,2.0\n"
        "o1,2,p2,s1,2018-01-01,5.0,1.0\n"
    )
    (csv_dir / "olist_order_payments_dataset.csv").write_text(
        "order_id,payment_sequential,payment_type,payment_installments,payment_value\n"
        "o1,1,credit_card,1,18.0\n"
    )
    (csv_dir / "olist_order_reviews_dataset.csv").write_text(
        "review_id,order_id,review_score,review_comment_title,review_comment_message,review_creation_date,review_answer_timestamp\n"
        "r1,o1,5,,,,\n"
    )
    (csv_dir / "olist_orders_dataset.csv").write_text(
        "order_id,customer_id,order_status,order_purchase_timestamp,order_approved_at,order_delivered_carrier_date,order_delivered_customer_date,order_estimated_delivery_date\n"
        "o1,c1,delivered,2018-01-01,2018-01-01,2018-01-02,2018-01-05,2018-01-10\n"
    )
    (csv_dir / "olist_products_dataset.csv").write_text(
        "product_id,product_category_name,product_name_lenght,product_description_lenght,product_photos_qty,product_weight_g,product_length_cm,product_height_cm,product_width_cm\n"
        "p1,cool_stuff,1,1,1,100,1,1,1\n"
        "p2,cool_stuff,1,1,1,100,1,1,1\n"
    )
    (csv_dir / "olist_sellers_dataset.csv").write_text(
        "seller_id,seller_zip_code_prefix,seller_city,seller_state\n"
        "s1,12345,sao paulo,SP\n"
    )
    (csv_dir / "product_category_name_translation.csv").write_text(
        "product_category_name,product_category_name_english\n"
        "cool_stuff,cool_stuff\n"
    )


def test_build_database_loads_all_tables(tmp_path: Path) -> None:
    csv_dir = tmp_path / "csv"
    csv_dir.mkdir()
    _write_mini_olist(csv_dir)
    output = tmp_path / "mini.duckdb"

    counts = build_database(csv_dir, output)

    assert set(counts) == set(TABLES.values())
    assert counts["orders"] == 1
    assert counts["order_items"] == 2
    assert counts["customers"] == 1
    assert output.is_file()

    con = duckdb.connect(str(output), read_only=True)
    try:
        total = con.execute("SELECT SUM(price) FROM order_items").fetchone()[0]
        status = con.execute("SELECT order_status FROM orders").fetchone()[0]
    finally:
        con.close()
    assert total == 15.0
    assert status == "delivered"


def test_build_database_refuses_to_overwrite(tmp_path: Path) -> None:
    csv_dir = tmp_path / "csv"
    csv_dir.mkdir()
    _write_mini_olist(csv_dir)
    output = tmp_path / "mini.duckdb"
    build_database(csv_dir, output)
    with pytest.raises(FileExistsError):
        build_database(csv_dir, output)
    # --replace path
    counts = build_database(csv_dir, output, replace=True)
    assert counts["orders"] == 1


def test_build_database_missing_dir(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        build_database(tmp_path / "nope", tmp_path / "out.duckdb")


def test_build_from_parquet_and_ensure_database(tmp_path: Path) -> None:
    from governed_metrics_agent.data import build_from_parquet, ensure_database

    src = tmp_path / "pq"
    src.mkdir()
    con = duckdb.connect()
    con.execute("CREATE TABLE customers AS SELECT 'c1' AS customer_id")
    con.execute("CREATE TABLE orders AS SELECT 'o1' AS order_id")
    con.execute("CREATE TABLE order_items AS SELECT 'o1' AS order_id")
    con.execute("CREATE TABLE order_payments AS SELECT 'o1' AS order_id")
    con.execute("CREATE TABLE products AS SELECT 'p1' AS product_id")
    con.execute("CREATE TABLE product_category_translation AS SELECT 'x' AS product_category_name")
    for t in (
        "customers",
        "orders",
        "order_items",
        "order_payments",
        "products",
        "product_category_translation",
    ):
        con.execute(f"COPY {t} TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(src / f"{t}.parquet")])
    con.close()

    out = tmp_path / "from_pq.duckdb"
    counts = build_from_parquet(src, out)
    assert counts["customers"] == 1 and counts["orders"] == 1 and out.is_file()
    with pytest.raises(FileExistsError):
        build_from_parquet(src, out)
    assert build_from_parquet(src, out, replace=True)["orders"] == 1

    auto = tmp_path / "auto.duckdb"
    assert not auto.is_file()
    got = ensure_database(auto, parquet_dir=src)
    assert got == auto and auto.is_file()
    # second call does not require replace and does not rebuild
    mtime = auto.stat().st_mtime
    assert ensure_database(auto, parquet_dir=src) == auto
    assert auto.stat().st_mtime == mtime


def test_committed_parquet_row_counts(olist_db: Path) -> None:
    from governed_metrics_agent.data import EXPECTED_COUNTS, PARQUET_TABLES

    con = duckdb.connect(str(olist_db), read_only=True)
    try:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        assert set(PARQUET_TABLES) <= tables
        got = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in PARQUET_TABLES}
    finally:
        con.close()
    assert got == EXPECTED_COUNTS
    assert got == {
        "customers": 99_441,
        "orders": 99_441,
        "order_items": 112_650,
        "order_payments": 103_886,
        "products": 32_951,
        "product_category_translation": 71,
    }
