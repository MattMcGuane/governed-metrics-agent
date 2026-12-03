import duckdb
import pytest

from governed_metrics_agent.metrics import (
    QueryTimeout,
    RequestError,
    UnsafeSQLError,
    check_catalog,
    compile_request,
    connect_readonly,
    execute_readonly,
    load_catalog,
    run,
    validate_request,
)
from governed_metrics_agent.metrics.loader import EXAMPLE_CATALOG


@pytest.fixture(scope="module")
def catalog():
    return load_catalog(EXAMPLE_CATALOG)


def test_compiles_parameterised_sql_without_interpolating_values(catalog) -> None:
    req = validate_request(
        catalog,
        {
            "metric": "order_count",
            "dimensions": ["order_status"],
            "time_range": {"start": "2017-01-01", "end": "2017-03-01", "grain": "month"},
            "filters": [{"dimension": "customer_state", "op": "in", "value": ["SP", "RJ"]}],
        },
    )
    q = compile_request(catalog, req)
    assert q.params == ("2017-01-01", "2017-03-01", "SP", "RJ")
    for needle in ("2017", "'SP'", "'RJ'"):
        assert needle not in q.sql
    assert q.sql.count("?") == 4
    assert q.columns == ("period", "order_status", "value")
    assert q.sql.endswith("LIMIT 1001")  # cap + 1 sentinel row


@pytest.mark.parametrize(
    "raw, needle",
    [
        ({"metric": "gmv"}, "unknown metric"),
        ({"metric": "order_count", "dimensions": ["seller_id"]}, "unknown dimension"),
        ({"metric": "order_count", "sql": "SELECT 1"}, "unknown request key"),
        ({"metric": "order_count", "filters": [{"dimension": "x", "op": "=", "value": 1}]}, "unknown dimension"),
        ({"metric": "order_count", "filters": [{"dimension": "order_status", "op": "LIKE", "value": "%"}]}, "op"),
        ({"metric": "order_count", "filters": [{"dimension": "order_status", "op": "=", "value": {"a": 1}}]}, "short string"),
        ({"metric": "order_count", "filters": [{"dimension": "order_status", "op": "in", "value": []}]}, "list of 1"),
        ({"metric": "order_count", "time_range": {"start": "2017-13-01"}}, "valid YYYY-MM-DD"),
        ({"metric": "order_count", "time_range": {"start": "2018-01-01", "end": "2017-01-01"}}, "before"),
        ({"metric": "order_count", "time_range": {"grain": "hour"}}, "grain"),
        ({"metric": "order_count", "dimensions": ["month", "month"]}, "duplicates"),
        ({"metric": "order_count", "dimensions": ["month", "order_status", "customer_state", "product_category"]}, "at most"),
        (["order_count"], "JSON object"),
        ({"metric": None}, "unknown metric"),
    ],
)
def test_unknown_names_and_bad_shapes_are_rejected(catalog, raw, needle) -> None:
    with pytest.raises(RequestError) as exc:
        validate_request(catalog, raw)
    assert needle in str(exc.value)


def test_hand_built_request_with_unknown_dimension_cannot_compile(catalog) -> None:
    from governed_metrics_agent.metrics import MetricRequest

    with pytest.raises(RequestError):
        compile_request(catalog, MetricRequest("order_count", ("nope",)))


def test_injection_in_filter_value_is_bound_not_executed(catalog, tiny_db) -> None:
    evil = "x'; DROP TABLE orders; --"
    res = run(catalog, {"metric": "order_count", "filters": [{"dimension": "order_status", "op": "=", "value": evil}]}, tiny_db)
    assert res.rows == [(0,)]
    assert evil not in res.sql and evil in res.params


def test_tiny_db_counts_distinct_orders_despite_joins(catalog, tiny_db) -> None:
    total = run(catalog, {"metric": "order_count"}, tiny_db)
    assert total.rows == [(3,)] and total.metric_id == "order_count"
    assert total.columns == ("value",) and not total.truncated
    # o1 has two items in two categories: it appears in both, so groups sum to more than the total.
    rows = run(catalog, {"metric": "order_count", "dimensions": ["product_category"]}, tiny_db).rows
    by_cat = {k: v for k, v in rows}
    assert by_cat == {"toys": 2, "books": 1, "unknown": 1}
    assert sum(by_cat.values()) == 4 > 3  # documented overlap, not a bug in COUNT(DISTINCT)


def test_time_range_is_half_open_and_grain_buckets(catalog, tiny_db) -> None:
    res = run(
        catalog,
        {"metric": "order_count", "time_range": {"start": "2017-01-01", "end": "2017-02-20", "grain": "month"}},
        tiny_db,
    )
    assert [(str(p), v) for p, v in res.rows] == [("2017-01-01", 1), ("2017-02-01", 1)]  # end is exclusive at 00:00, so o3 (02-20 09:00) is out


def test_row_cap_truncates(catalog, tiny_db) -> None:
    res = run(catalog, {"metric": "order_count", "dimensions": ["order_status"]}, tiny_db, row_cap=1)
    assert len(res.rows) == 1 and res.truncated


def test_select_only_guard_blocks_writes_and_stacked_statements(tiny_db) -> None:
    con = connect_readonly(tiny_db)
    try:
        for bad in (
            "DROP TABLE orders",
            "INSERT INTO orders VALUES ('x','c1','a',now())",
            "SELECT 1; SELECT 2",
            "CREATE TABLE t AS SELECT 1",
            "COPY orders TO '/tmp/x.csv'",
            "SELECT * FROM read_csv('/etc/passwd')",
            "PRAGMA database_list",
        ):
            with pytest.raises(UnsafeSQLError):
                execute_readonly(con, bad)
    finally:
        con.close()


def test_connection_is_read_only_even_if_guard_were_bypassed(tiny_db) -> None:
    con = connect_readonly(tiny_db)
    try:
        with pytest.raises(duckdb.Error):
            con.execute("DELETE FROM orders")
        with pytest.raises(duckdb.Error):
            con.execute("SELECT * FROM read_csv('/etc/passwd')").fetchall()
        with pytest.raises(duckdb.Error):
            con.execute("SET enable_external_access=true")  # configuration is locked
    finally:
        con.close()
    con2 = duckdb.connect(str(tiny_db), read_only=True)
    assert con2.execute("SELECT count(*) FROM orders").fetchone() == (3,)
    con2.close()


def test_timeout_interrupts_slow_query(tiny_db) -> None:
    con = connect_readonly(tiny_db)
    try:
        with pytest.raises(QueryTimeout):
            execute_readonly(
                con,
                "SELECT count(*) FROM range(1000000000) a, range(1000000000) b",
                timeout_s=0.3,
            )
    finally:
        con.close()


def test_check_catalog_passes_on_example(catalog, tiny_db) -> None:
    assert check_catalog(catalog, tiny_db) == []


# ---- against the real Olist database ---------------------------------------

def test_example_metric_matches_direct_duckdb_query(catalog, olist_db) -> None:
    direct = duckdb.connect(str(olist_db), read_only=True)
    try:
        total = direct.execute("SELECT count(DISTINCT order_id) FROM orders").fetchone()[0]
        by_status = dict(direct.execute("SELECT order_status, count(*) FROM orders GROUP BY 1").fetchall())
        by_month = dict(
            direct.execute(
                "SELECT strftime(order_purchase_timestamp, '%Y-%m'), count(*) FROM orders GROUP BY 1"
            ).fetchall()
        )
        h1_2017 = direct.execute(
            "SELECT count(*) FROM orders WHERE order_purchase_timestamp >= '2017-01-01' "
            "AND order_purchase_timestamp < '2017-07-01'"
        ).fetchone()[0]
        sp_delivered = direct.execute(
            "SELECT count(*) FROM orders o JOIN customers c USING (customer_id) "
            "WHERE c.customer_state = 'SP' AND o.order_status = 'delivered'"
        ).fetchone()[0]
    finally:
        direct.close()

    assert run(catalog, {"metric": "order_count"}, olist_db).rows == [(total,)]
    assert total == 99_441  # matches the verified load

    got = dict(run(catalog, {"metric": "order_count", "dimensions": ["order_status"]}, olist_db).rows)
    assert got == by_status
    got = dict(run(catalog, {"metric": "order_count", "dimensions": ["month"]}, olist_db).rows)
    assert got == by_month
    res = run(catalog, {"metric": "order_count", "time_range": {"start": "2017-01-01", "end": "2017-07-01"}}, olist_db)
    assert res.rows == [(h1_2017,)]
    res = run(
        catalog,
        {
            "metric": "order_count",
            "filters": [
                {"dimension": "customer_state", "op": "=", "value": "SP"},
                {"dimension": "order_status", "op": "=", "value": "delivered"},
            ],
        },
        olist_db,
    )
    assert res.rows == [(sp_delivered,)]


def test_example_catalog_checks_clean_against_real_db(catalog, olist_db) -> None:
    assert check_catalog(catalog, olist_db) == []
