"""Data-validation layer: checks, reconciliation, flags in answers, drill-down.

FakeProvider / synthetic DuckDB only. Real-data counts run against the Olist
database when it exists (skipped otherwise). No live API calls, no keys.
"""

from __future__ import annotations

import copy
import datetime as dt
from pathlib import Path

import duckdb
import pytest
import yaml

from governed_metrics_agent.agent import Agent
from governed_metrics_agent.ask import main as ask_main
from governed_metrics_agent.costs.logger import CostLogger
from governed_metrics_agent.costs.prices import PriceBook
from governed_metrics_agent.llm.factory import bind_role
from governed_metrics_agent.metrics import (
    CatalogError,
    MetricRequest,
    TimeRange,
    load_catalog,
    parse_catalog,
    validate_request,
)
from governed_metrics_agent.metrics.checks import (
    check_checks,
    format_flags,
    list_flagged_orders,
    run_checks,
    wrap_check_sql,
)
from governed_metrics_agent.metrics.guard import assert_single_select
from governed_metrics_agent.metrics.loader import REAL_CATALOG
from governed_metrics_agent.metrics.runner import connect_readonly
from governed_metrics_agent.prompt import render_system_prompt

CHECK_IDS = [
    "delivered_without_payment",
    "canceled_or_unavailable_with_payment",
    "delivered_without_delivery_date",
    "canceled_with_delivery_date",
    "payment_does_not_match_order_cost",
]


@pytest.fixture(scope="module")
def catalog():
    return load_catalog(REAL_CATALOG)


def raw_catalog() -> dict:
    return copy.deepcopy(yaml.safe_load(REAL_CATALOG.read_text()))


def _build_db(path: Path, orders: list[tuple]) -> Path:
    """orders rows: (id, status, purchase_ts, delivered_ts|None, [payment values], [(price, freight)])"""
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE customers (customer_id VARCHAR, customer_state VARCHAR)")
    con.execute(
        "CREATE TABLE orders (order_id VARCHAR, customer_id VARCHAR, order_status VARCHAR, "
        "order_purchase_timestamp TIMESTAMP, order_delivered_customer_date TIMESTAMP, "
        "order_delivered_carrier_date TIMESTAMP)"
    )
    con.execute("CREATE TABLE order_payments (order_id VARCHAR, payment_sequential INTEGER, payment_value DOUBLE)")
    con.execute("CREATE TABLE order_items (order_id VARCHAR, order_item_id INTEGER, price DOUBLE, freight_value DOUBLE)")
    for oid, status, ts, delivered, pays, items in orders:
        con.execute("INSERT INTO customers VALUES (?, 'SP')", [f"c_{oid}"])
        con.execute("INSERT INTO orders VALUES (?, ?, ?, ?, ?, NULL)", [oid, f"c_{oid}", status, ts, delivered])
        for i, v in enumerate(pays, 1):
            con.execute("INSERT INTO order_payments VALUES (?, ?, ?)", [oid, i, v])
        for i, (price, freight) in enumerate(items, 1):
            con.execute("INSERT INTO order_items VALUES (?, ?, ?, ?)", [oid, i, price, freight])
    con.close()
    return path


CLEAN = [
    ("ok1", "delivered", "2018-04-10 10:00:00", "2018-04-20 10:00:00", [12.0], [(10.0, 2.0)]),
    ("ok2", "shipped", "2018-05-10 10:00:00", None, [], [(5.0, 1.0)]),
]
VIOLATIONS = [
    ("d1", "delivered", "2017-01-10 10:00:00", "2017-01-20 10:00:00", [], [(10.0, 2.0)]),  # a
    ("c1", "canceled", "2017-02-10 10:00:00", None, [10.0], [(10.0, 0.0)]),  # b
    ("u1", "unavailable", "2018-01-10 10:00:00", None, [10.0], [(10.0, 0.0)]),  # b
    ("nd1", "delivered", "2017-03-10 10:00:00", None, [12.0], [(10.0, 2.0)]),  # c
    ("cd1", "canceled", "2018-02-10 10:00:00", "2018-02-20 10:00:00", [], [(10.0, 0.0)]),  # d
    ("pm1", "delivered", "2018-03-10 10:00:00", "2018-03-20 10:00:00", [100.0], [(10.0, 2.0)]),  # e
]


@pytest.fixture
def dirty_db(tmp_path):
    return _build_db(tmp_path / "dirty.duckdb", CLEAN + VIOLATIONS)


@pytest.fixture
def clean_db(tmp_path):
    return _build_db(tmp_path / "clean.duckdb", CLEAN)


def counts(report) -> dict[str, int]:
    return {f.check_id: f.count for f in report.flags}


# ---- the real catalog --------------------------------------------------------

def test_real_catalog_has_the_five_checks_with_agreed_severities(catalog) -> None:
    assert [c.id for c in catalog.checks] == CHECK_IDS
    sev = {c.id: c.severity for c in catalog.checks}
    assert sev["delivered_without_payment"] == "critical"
    assert sev["canceled_or_unavailable_with_payment"] == "critical"
    assert {k for k, v in sev.items() if v == "warning"} == {
        "delivered_without_delivery_date",
        "canceled_with_delivery_date",
        "payment_does_not_match_order_cost",
    }
    assert all(c.applies_to is None for c in catalog.checks)
    refund = next(c for c in catalog.checks if c.id == "canceled_or_unavailable_with_payment")
    assert "check if we have reimbursed the customer in other data sets" in refund.description
    assert "kept" not in refund.description  # never claims money was kept


def test_existing_definitions_were_not_changed(catalog) -> None:
    assert list(catalog.metrics) == ["total_sales", "final_sales", "cancelled_sales", "open_sales", "returned_sales"]
    assert catalog.metrics["final_sales"].filters == (
        "o.order_status = 'delivered'",
        "EXISTS (SELECT 1 FROM order_payments p WHERE p.order_id = o.order_id)",
    )
    assert [t.term for t in catalog.ambiguous_terms] == ["sales", "revenue"]


# ---- loader validation -------------------------------------------------------

@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda d: d["checks"][0].update(severity="fatal"), "severity"),
        (lambda d: d["checks"][0].update(applies_to=["nope"]), "unknown metric"),
        (lambda d: d["checks"][0].update(applies_to=[]), "applies_to"),
        (lambda d: d["checks"][0].update(applies_to="some"), "applies_to"),
        (lambda d: d["checks"][0].update(extra=1), "unknown key"),
        (lambda d: d["checks"][0].pop("orders_sql"), "missing required"),
        (lambda d: d["checks"][0].update(orders_sql="DELETE FROM orders"), "DELETE"),
        (lambda d: d["checks"][0].update(orders_sql="UPDATE orders SET order_status = 'x'"), "UPDATE"),
        (lambda d: d["checks"][0].update(orders_sql="SELECT order_id FROM orders; SELECT 1"), "';'"),
        (lambda d: d["checks"][0].update(orders_sql="orders"), "must be a SELECT"),
        (lambda d: d["checks"][1].update(id=d["checks"][0]["id"]), "duplicate"),
        (lambda d: d["checks"][0].update(id="Bad Id"), "must match"),
        (lambda d: d.update(checks="x"), "must be a list"),
    ],
)
def test_loader_rejects_bad_checks(mutate, needle) -> None:
    raw = raw_catalog()
    mutate(raw)
    with pytest.raises(CatalogError) as exc:
        parse_catalog(raw, source="t.yaml")
    assert needle in str(exc.value) and "t.yaml" in str(exc.value)


def test_checks_are_optional() -> None:
    raw = raw_catalog()
    del raw["checks"]
    assert parse_catalog(raw).checks == ()


def test_compiled_check_sql_is_single_select_and_read_only(catalog, dirty_db) -> None:
    con = connect_readonly(dirty_db)
    try:
        for check in catalog.checks:
            sql, _ = wrap_check_sql(catalog, check, MetricRequest("total_sales"), count=True)
            assert_single_select(con, sql)
    finally:
        con.close()


# ---- synthetic DB: one test per check ---------------------------------------

@pytest.mark.parametrize(
    "check_id, expected_ids",
    [
        ("delivered_without_payment", ["d1"]),
        ("canceled_or_unavailable_with_payment", ["c1", "u1"]),
        ("delivered_without_delivery_date", ["nd1"]),
        ("canceled_with_delivery_date", ["cd1"]),
        ("payment_does_not_match_order_cost", ["pm1"]),
    ],
)
def test_each_check_finds_exactly_its_orders(catalog, dirty_db, check_id, expected_ids) -> None:
    _, ids, truncated = list_flagged_orders(catalog, check_id, MetricRequest("total_sales"), dirty_db)
    assert ids == expected_ids and not truncated


def test_payment_mismatch_tolerates_one_brl(catalog, tmp_path) -> None:
    db = _build_db(
        tmp_path / "t.duckdb",
        [
            ("within", "delivered", "2018-01-01 00:00:00", "2018-01-05 00:00:00", [12.9], [(10.0, 2.0)]),  # 0.9 off
            ("over", "delivered", "2018-01-01 00:00:00", "2018-01-05 00:00:00", [13.1], [(10.0, 2.0)]),  # 1.1 off
        ],
    )
    _, ids, _ = list_flagged_orders(catalog, "payment_does_not_match_order_cost", MetricRequest("total_sales"), db)
    assert ids == ["over"]


def test_run_checks_orders_critical_first_and_counts(catalog, dirty_db) -> None:
    report = run_checks(catalog, MetricRequest("total_sales"), dirty_db)
    assert [f.severity for f in report.flags][0] == "critical"
    got = counts(report)
    assert got["delivered_without_payment"] == 1
    assert got["canceled_or_unavailable_with_payment"] == 2
    assert got["delivered_without_delivery_date"] == 1
    assert got["canceled_with_delivery_date"] == 1
    assert got["payment_does_not_match_order_cost"] == 1
    assert got["reconciliation"] == 1


def test_clean_data_raises_no_flags_and_adds_no_noise(catalog, clean_db) -> None:
    report = run_checks(catalog, MetricRequest("total_sales"), clean_db)
    assert report.flags == () and report.reconciliation_skipped is None
    assert format_flags(report) == []


# ---- scoping -----------------------------------------------------------------

def test_flags_are_scoped_to_the_time_range(catalog, dirty_db) -> None:
    y2017 = MetricRequest("total_sales", time_range=TimeRange(start=dt.date(2017, 1, 1), end=dt.date(2018, 1, 1)))
    y2018 = MetricRequest("total_sales", time_range=TimeRange(start=dt.date(2018, 1, 1), end=dt.date(2019, 1, 1)))
    a, b = counts(run_checks(catalog, y2017, dirty_db)), counts(run_checks(catalog, y2018, dirty_db))
    assert a == {
        "delivered_without_payment": 1,
        "canceled_or_unavailable_with_payment": 1,
        "delivered_without_delivery_date": 1,
        "reconciliation": 1,
    }
    assert b == {
        "canceled_or_unavailable_with_payment": 1,
        "canceled_with_delivery_date": 1,
        "payment_does_not_match_order_cost": 1,
    }  # the 2017 critical flag does not leak into 2018 and 2018 has no reconciliation gap


def test_flags_respect_question_filters(catalog, dirty_db) -> None:
    req = validate_request(catalog, {"metric": "total_sales", "filters": [{"dimension": "order_status", "op": "=", "value": "canceled"}]})
    got = counts(run_checks(catalog, req, dirty_db))
    assert got == {"canceled_or_unavailable_with_payment": 1, "canceled_with_delivery_date": 1}


def test_scope_ignores_the_metrics_own_filters_so_final_sales_still_sees_the_unpaid_order(catalog, dirty_db) -> None:
    # final_sales excludes d1 (no payment) by definition; the check must still see it.
    got = counts(run_checks(catalog, MetricRequest("final_sales"), dirty_db))
    assert got["delivered_without_payment"] == 1 and got["reconciliation"] == 1


def test_grouping_dimensions_do_not_change_flags(catalog, dirty_db) -> None:
    a = counts(run_checks(catalog, MetricRequest("total_sales"), dirty_db))
    b = counts(run_checks(catalog, MetricRequest("total_sales", dimensions=("month", "order_status")), dirty_db))
    assert a == b


# ---- reconciliation ----------------------------------------------------------

def test_reconciliation_gap_is_critical_and_explained(catalog, dirty_db) -> None:
    report = run_checks(catalog, MetricRequest("total_sales"), dirty_db)
    recon = next(f for f in report.flags if f.kind == "reconciliation")
    assert recon.severity == "critical" and recon.count == 1
    assert "final + cancelled + open sales = 7" in recon.message and "total sales = 8" in recon.message
    lines = format_flags(report)
    assert any("CRITICAL_FINANCIAL:" in line and "reconciliation gap of 1" in line and "same count as delivered_without_payment" in line for line in lines)


def test_reconciliation_holds_when_there_is_no_gap(catalog, clean_db) -> None:
    assert not [f for f in run_checks(catalog, MetricRequest("total_sales"), clean_db).flags if f.kind == "reconciliation"]


def test_reconciliation_only_runs_for_the_sales_family(dirty_db) -> None:
    raw = raw_catalog()
    raw["metrics"]["other"] = {
        "label": "Other", "description": "x", "owner": "t", "expression": "COUNT(DISTINCT o.order_id)",
        "from": "orders o JOIN customers c ON c.customer_id = o.customer_id",
        "time_column": "o.order_purchase_timestamp", "dimensions": {"order_status": "o.order_status"},
    }
    cat = parse_catalog(raw)
    got = counts(run_checks(cat, MetricRequest("other"), dirty_db))
    assert "reconciliation" not in got and "delivered_without_payment" in got


@pytest.mark.parametrize("drop", ["open_sales", "final_sales", "total_sales", "cancelled_sales"])
def test_reconciliation_skips_gracefully_when_catalog_lacks_ids(dirty_db, drop) -> None:
    raw = raw_catalog()
    del raw["metrics"][drop]
    del raw["ambiguous_terms"]
    cat = parse_catalog(raw)
    asked = "final_sales" if drop != "final_sales" else "total_sales"
    report = run_checks(cat, MetricRequest(asked), dirty_db)
    assert report.reconciliation_skipped and drop in report.reconciliation_skipped
    assert "reconciliation" not in counts(report)
    assert "delivered_without_payment" in counts(report)  # checks still ran


def test_reconciliation_skips_when_a_part_is_unsupported(dirty_db) -> None:
    raw = raw_catalog()
    raw["metrics"]["open_sales"] = {
        "label": "Open sales", "description": "x", "owner": "t", "status": "unsupported", "unsupported_reason": "none",
    }
    report = run_checks(parse_catalog(raw), MetricRequest("total_sales"), dirty_db)
    assert report.reconciliation_skipped and "open_sales" in report.reconciliation_skipped


# ---- a failing check is reported, not swallowed -----------------------------

def test_failing_check_query_is_reported(dirty_db) -> None:
    raw = raw_catalog()
    raw["checks"].append(
        {"id": "broken_check", "severity": "warning", "applies_to": "all",
         "description": "broken", "orders_sql": "SELECT o.order_id FROM no_such_table o"}
    )
    cat = parse_catalog(raw)
    report = run_checks(cat, MetricRequest("total_sales"), dirty_db)
    broken = next(f for f in report.flags if f.check_id == "broken_check")
    assert broken.error and broken.severity == "critical" and "no_such_table" in broken.error
    assert "delivered_without_payment" in counts(report)  # others still ran
    lines = format_flags(report)
    assert any("CRITICAL_FINANCIAL:" in line and "check 'broken_check' could not be evaluated" in line for line in lines)


def test_check_checks_flags_wrong_output_column(dirty_db) -> None:
    raw = raw_catalog()
    raw["checks"][0]["orders_sql"] = "SELECT o.order_status FROM orders o"
    problems = check_checks(parse_catalog(raw), dirty_db)
    assert problems and "order_id" in problems[0]
    assert check_checks(parse_catalog(raw_catalog()), dirty_db) == []


# ---- agent behaviour ---------------------------------------------------------

@pytest.fixture
def models_yaml(tmp_path):
    p = tmp_path / "models.yaml"
    p.write_text("roles:\n  router:\n    provider: fake\n    model: grok-4.3\n")
    return p


def make_agent(catalog, models_yaml, db, reply, tmp_path):
    router = bind_role("router", models_yaml, reply_fn=lambda m: reply)
    return Agent(catalog, db, router=router, logger=CostLogger(tmp_path / "c.jsonl", book=PriceBook.load())), router


def test_answer_comes_first_then_critical_then_warnings(catalog, dirty_db, models_yaml, tmp_path) -> None:
    agent, _ = make_agent(catalog, models_yaml, dirty_db, '{"metric": "total_sales"}', tmp_path)
    res = agent.ask("how many total sales")
    lines = res.display.splitlines()
    assert res.answer == "Total sales: 8"
    assert lines[0] == res.answer
    heading = lines.index("Data flags for this period:")
    assert heading > 0
    flag_lines = lines[heading + 1 :]
    critical = [n for n in flag_lines if n.startswith("CRITICAL_FINANCIAL:")]
    warnings = [n for n in flag_lines if n.startswith("WARNING:")]
    assert flag_lines == critical + warnings
    assert any("1 order: delivered but no payment on record" in n for n in critical)
    assert any("reconciliation gap of 1" in n for n in critical)
    assert any("2 orders: canceled or unavailable but a payment is on record; check if we have reimbursed the customer in other data sets" in n for n in critical)
    assert len(warnings) == 3
    assert all(n.startswith("WARNING:") for n in warnings)
    assert not any(n.startswith("CRITICAL_FINANCIAL:") or n.startswith("Data flag:") for n in lines[:heading])


def test_clean_answer_has_no_flag_noise(catalog, clean_db, models_yaml, tmp_path) -> None:
    agent, _ = make_agent(catalog, models_yaml, clean_db, '{"metric": "total_sales"}', tmp_path)
    res = agent.ask("how many total sales")
    assert res.display == res.answer == "Total sales: 2"


def test_refusals_clarifications_unsupported_and_invalid_carry_no_flags(catalog, dirty_db, models_yaml, tmp_path) -> None:
    for question, reply in [
        ("how many sales?", "{}"),  # deterministic clarification, no LLM call
        ("What is the weather?", '{"refuse": true, "reason": "out of scope"}'),
        ("how did the funnel go", '{"clarify": true, "question": "Which?", "options": ["total_sales", "final_sales"]}'),
        ("how many returned sales", '{"metric": "returned_sales"}'),
        ("how many orders", '{"metric": "nope"}'),
    ]:
        agent, _ = make_agent(catalog, models_yaml, dirty_db, reply, tmp_path)
        res = agent.ask(question)
        assert res.status != "answered", question
        assert res.flags.flags == () and res.display == res.answer, question


def test_flags_are_added_after_the_model_call_and_prefix_is_unchanged(catalog, dirty_db, models_yaml, tmp_path) -> None:
    agent, router = make_agent(catalog, models_yaml, dirty_db, '{"metric": "total_sales"}', tmp_path)
    agent.ask("how many total sales")
    agent.ask("how many total sales in 2018")
    first, second = router.provider.calls
    assert first[0].content == second[0].content == agent.system_prompt  # byte-identical prefix
    assert "delivered_without_payment" not in first[0].content  # flags never enter the prompt
    assert len(router.provider.calls) == 2  # exactly one model call per question
    raw = raw_catalog()
    del raw["checks"]
    assert render_system_prompt(parse_catalog(raw)) == render_system_prompt(catalog)


def test_drilldown_lists_ids_with_a_row_cap(catalog, dirty_db) -> None:
    agent = Agent(catalog, dirty_db, router=None)
    res = agent.drilldown("canceled_or_unavailable_with_payment", limit=1)
    assert res.status == "answered" and res.rows == [("c1",)] and res.truncated
    assert "more exist" in res.answer
    res = agent.drilldown("canceled_or_unavailable_with_payment", {"metric": "total_sales", "time_range": {"start": "2018-01-01", "end": "2019-01-01"}})
    assert res.rows == [("u1",)] and not res.truncated
    res = agent.drilldown("not_a_check")
    assert res.status == "invalid" and "unknown check" in res.reason


def test_drilldown_limit_is_capped(catalog, dirty_db) -> None:
    _, ids, _ = list_flagged_orders(catalog, "canceled_or_unavailable_with_payment", MetricRequest("total_sales"), dirty_db, limit=10**9)
    assert len(ids) == 2  # clamped to 1000 internally, not an unbounded query


def test_failing_check_in_drilldown_is_an_error_not_a_crash(dirty_db) -> None:
    raw = raw_catalog()
    raw["checks"].append({"id": "broken_check", "severity": "warning", "applies_to": "all", "description": "b", "orders_sql": "SELECT order_id FROM missing_tbl"})
    res = Agent(parse_catalog(raw), dirty_db, router=None).drilldown("broken_check")
    assert res.status == "error" and "missing_tbl" in res.reason


# ---- CLI ---------------------------------------------------------------------

def test_cli_request_path_prints_flags_and_flags_drilldown(dirty_db, capsys, monkeypatch) -> None:
    for k in ("XAI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    base = ["--metrics", str(REAL_CATALOG), "--db", str(dirty_db)]
    assert ask_main(base + ["--request", '{"metric":"total_sales"}']) == 0
    out = capsys.readouterr().out
    assert out.startswith("Total sales:")
    assert "Data flags for this period:" in out
    assert "CRITICAL_FINANCIAL: 1 order: delivered but no payment" in out
    assert out.index("Total sales:") < out.index("Data flags for this period:")
    assert ask_main(base + ["--flags", "list"]) == 0
    assert "delivered_without_payment [critical]" in capsys.readouterr().out
    assert ask_main(base + ["--flags", "delivered_without_payment", "--limit", "5"]) == 0
    out = capsys.readouterr().out
    assert "d1" in out and "[critical] delivered_without_payment" in out
    assert ask_main(base + ["--flags", "nope"]) == 3
    assert ask_main(base + ["--check"]) == 0


# ---- real data (skipped when the Olist DB is absent) ---------------------------

def test_real_data_counts(catalog, olist_db) -> None:
    def n(check_id: str, **req) -> int:
        _, ids, _ = list_flagged_orders(catalog, check_id, validate_request(catalog, {"metric": "total_sales", **req}), olist_db, limit=1000)
        return len(ids)

    assert n("delivered_without_payment") == 1
    assert n("canceled_or_unavailable_with_payment", filters=[{"dimension": "order_status", "op": "=", "value": "canceled"}]) == 625
    assert n("canceled_or_unavailable_with_payment", filters=[{"dimension": "order_status", "op": "=", "value": "unavailable"}]) == 609
    assert n("delivered_without_delivery_date") == 8
    assert n("canceled_with_delivery_date") == 6
    assert n("payment_does_not_match_order_cost") == 246


def test_real_data_flags_and_reconciliation_gap(catalog, olist_db) -> None:
    report = run_checks(catalog, MetricRequest("total_sales"), olist_db)
    got = counts(report)
    assert got["delivered_without_payment"] == 1
    assert got["canceled_or_unavailable_with_payment"] == 1234
    assert got["delivered_without_delivery_date"] == 8
    assert got["canceled_with_delivery_date"] == 6
    assert got["payment_does_not_match_order_cost"] == 246
    assert got["reconciliation"] == 1  # = the delivered-without-payment order
    # the unpaid order was bought in 2016, so 2018 has no reconciliation gap,
    # but canceled/unavailable-with-payment is now critical and fires on 479 orders.
    r2018 = run_checks(catalog, validate_request(catalog, {"metric": "total_sales", "time_range": {"start": "2018-01-01", "end": "2019-01-01"}}), olist_db)
    got2018 = counts(r2018)
    assert "reconciliation" not in got2018
    assert "delivered_without_payment" not in got2018
    assert {f.check_id: f.severity for f in r2018.critical} == {"canceled_or_unavailable_with_payment": "critical"}
    assert got2018["canceled_or_unavailable_with_payment"] == 479
    assert got2018["payment_does_not_match_order_cost"] == 119
