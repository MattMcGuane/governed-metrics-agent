"""Clarify and unsupported-metric behavior. FakeProvider only; no live API calls."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from governed_metrics_agent.agent import Agent
from governed_metrics_agent.ask import main as ask_main
from governed_metrics_agent.costs.logger import CostLogger
from governed_metrics_agent.costs.prices import PriceBook
from governed_metrics_agent.llm.factory import bind_role
from governed_metrics_agent.metrics import (
    CatalogError,
    RequestError,
    compile_request,
    load_catalog,
    match_ambiguous_term,
    parse_catalog,
    validate_request,
)
from governed_metrics_agent.metrics.loader import EXAMPLE_CATALOG, REPO_ROOT
from governed_metrics_agent.metrics.runner import check_catalog

PROPOSED_TERMS = REPO_ROOT / "tests" / "fixtures" / "ambiguous_terms.fragment.yaml"
PROPOSED_RETURNED = REPO_ROOT / "tests" / "fixtures" / "returned_sales.fragment.yaml"


def _runnable(mid: str, label: str) -> dict:
    return {
        "label": label,
        "description": f"TEST ONLY definition of {label}.",
        "owner": "tests",
        "expression": "COUNT(DISTINCT o.order_id)",
        "from": "orders o",
        "filters": [],
        "time_column": "o.order_purchase_timestamp",
        "dimensions": {"month": "strftime(CAST(o.order_purchase_timestamp AS TIMESTAMP), '%Y-%m')"},
    }


def sales_catalog_raw() -> dict:
    """Four runnable sales metrics (test stubs, not Matthew's ruling) plus the proposed extras."""
    raw = {
        "version": 1,
        "metrics": {
            "total_sales": _runnable("total_sales", "Total sales"),
            "final_sales": _runnable("final_sales", "Final sales"),
            "cancelled_sales": _runnable("cancelled_sales", "Cancelled sales"),
            "open_sales": _runnable("open_sales", "Open sales"),
        },
    }
    raw["ambiguous_terms"] = yaml.safe_load(PROPOSED_TERMS.read_text())["ambiguous_terms"]
    raw["metrics"]["returned_sales"] = yaml.safe_load(PROPOSED_RETURNED.read_text())["metrics"]["returned_sales"]
    return raw


@pytest.fixture
def sales_catalog():
    return parse_catalog(sales_catalog_raw(), source="test-sales.yaml")


@pytest.fixture
def models_yaml(tmp_path):
    p = tmp_path / "models.yaml"
    p.write_text("roles:\n  router:\n    provider: fake\n    model: grok-4.3\n")
    return p


def make_agent(catalog, models_yaml, db, reply, tmp_path):
    fn = reply if callable(reply) else (lambda messages: reply)
    router = bind_role("router", models_yaml, reply_fn=fn)
    logger = CostLogger(tmp_path / "calls.jsonl", book=PriceBook.load())
    return Agent(catalog, db, router=router, logger=logger), router, logger


# ---- loader -----------------------------------------------------------------

def test_example_catalog_still_loads_without_new_keys() -> None:
    cat = load_catalog(EXAMPLE_CATALOG)
    assert cat.ambiguous_terms == ()
    assert cat.metrics["order_count"].status == "active"
    assert not cat.metrics["order_count"].is_unsupported


def test_loader_accepts_ambiguous_terms_and_unsupported(sales_catalog) -> None:
    assert [t.term for t in sales_catalog.ambiguous_terms] == ["sales", "revenue"]
    assert sales_catalog.ambiguous_terms[0].options == (
        "total_sales",
        "final_sales",
        "cancelled_sales",
        "open_sales",
    )
    m = sales_catalog.metrics["returned_sales"]
    assert m.is_unsupported
    assert m.expression == ""
    assert m.unsupported_reason == "Olist has no returns, refunds, or return status data"


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda d: d["ambiguous_terms"][0].update(extra=1), "unknown key"),
        (lambda d: d["ambiguous_terms"][0].pop("options"), "missing required"),
        (lambda d: d["ambiguous_terms"][0].update(options=["total_sales"]), "at least two"),
        (lambda d: d["ambiguous_terms"][0].update(options=["total_sales", "nope"]), "unknown metric"),
        (lambda d: d["ambiguous_terms"].append(d["ambiguous_terms"][0] | {"term": "sales"}), "duplicate term"),
        (lambda d: d["metrics"]["returned_sales"].pop("unsupported_reason"), "missing required"),
        (lambda d: (d["metrics"]["returned_sales"].pop("status"), d["metrics"]["returned_sales"].pop("unsupported_reason")), "missing required"),
        (lambda d: d["metrics"]["total_sales"].update(status="deprecated"), "must be one of"),
        (lambda d: d["metrics"]["total_sales"].update(unsupported_reason="x"), "unknown key"),
    ],
)
def test_loader_rejects_bad_clarify_and_unsupported_shapes(mutate, needle) -> None:
    raw = sales_catalog_raw()
    mutate(raw)
    with pytest.raises(CatalogError) as exc:
        parse_catalog(raw, source="t.yaml")
    assert needle in str(exc.value)


def test_proposed_files_are_valid_merge_fragments(sales_catalog) -> None:
    # The proposed files already merged into sales_catalog_raw(); this asserts
    # they exist as standalone fragments with the expected keys.
    terms = yaml.safe_load(PROPOSED_TERMS.read_text())
    assert list(terms) == ["ambiguous_terms"]
    returned = yaml.safe_load(PROPOSED_RETURNED.read_text())
    assert list(returned["metrics"]) == ["returned_sales"]
    assert returned["metrics"]["returned_sales"]["status"] == "unsupported"


# ---- deterministic pre-check ------------------------------------------------

@pytest.mark.parametrize(
    "question",
    [
        "How many sales?",
        "what were sales last month",
        "Sales by state",
        "What's our revenue?",
        "revenue in 2017",
        "compare sales and marketing",
    ],
)
def test_bare_sales_or_revenue_matches_without_llm(sales_catalog, question) -> None:
    term = match_ambiguous_term(sales_catalog, question)
    assert term is not None
    assert term.term in {"sales", "revenue"}
    assert "Total sales (all orders placed)" in term.question
    assert "final sales (delivered and paid)" in term.question
    assert set(term.options) == {"total_sales", "final_sales", "cancelled_sales", "open_sales"}


@pytest.mark.parametrize(
    "question",
    [
        "total sales last month",
        "Total sales in 2017",
        "how many final sales were there",
        "Cancelled sales by state",
        "open sales",
        "count of total_sales",
        "How many returned sales were there?",
        "How many orders?",  # no sales/revenue word
    ],
)
def test_named_metric_or_unrelated_question_does_not_match(sales_catalog, question) -> None:
    assert match_ambiguous_term(sales_catalog, question) is None


def test_agent_clarifies_bare_sales_without_an_llm_call(
    sales_catalog, models_yaml, tiny_db, tmp_path
) -> None:
    agent, router, logger = make_agent(sales_catalog, models_yaml, tiny_db, "{}", tmp_path)
    res = agent.ask("How many sales did we have?")
    assert res.status == "clarify" and not res.refused and not res.llm_called
    assert router.provider.calls == [] and logger.records == []
    assert res.sql is None and res.rows == []
    assert res.options == ("total_sales", "final_sales", "cancelled_sales", "open_sales")
    assert "Clarification needed:" in res.answer
    assert "Total sales (all orders placed)" in res.answer
    assert "final_sales — Final sales" in res.answer
    assert "cancelled_sales" in res.answer and "open_sales" in res.answer


def test_total_sales_last_month_does_not_trigger_clarification(
    sales_catalog, models_yaml, tiny_db, tmp_path
) -> None:
    agent, router, logger = make_agent(
        sales_catalog, models_yaml, tiny_db, '{"metric": "total_sales"}', tmp_path
    )
    res = agent.ask("total sales last month")
    assert res.status != "clarify"
    assert len(router.provider.calls) == 1  # went to the model (relative date may then fail closed)
    assert logger.records  # a call was logged


def test_model_can_return_a_schema_valid_clarification(
    sales_catalog, models_yaml, tiny_db, tmp_path
) -> None:
    reply = (
        '{"clarify": true, "question": "Total or final sales?",'
        ' "options": ["total_sales", "final_sales", "cancelled_sales", "open_sales"]}'
    )
    # Use a question that does not hit the pre-check, so the model path is exercised.
    agent, _, logger = make_agent(sales_catalog, models_yaml, tiny_db, reply, tmp_path)
    res = agent.ask("How did the funnel look?")
    assert res.status == "clarify" and res.llm_called and not res.refused
    assert res.clarify_question == "Total or final sales?"
    assert "total_sales" in res.options and len(logger.records) == 1


@pytest.mark.parametrize(
    "reply, needle",
    [
        ('{"clarify": true}', "question must be a non-empty string"),
        ('{"clarify": true, "question": "Which?", "options": ["total_sales"]}', "at least two"),
        ('{"clarify": true, "question": "Which?", "options": ["total_sales", "gmv"]}', "unknown metric"),
        ('{"clarify": true, "question": "Which?", "options": ["total_sales", "final_sales"], "extra": 1}', "unknown key"),
    ],
)
def test_malformed_model_clarification_fails_closed(
    sales_catalog, models_yaml, tiny_db, tmp_path, reply, needle
) -> None:
    agent, _, _ = make_agent(sales_catalog, models_yaml, tiny_db, reply, tmp_path)
    res = agent.ask("How did the funnel look?")
    assert res.status == "invalid" and res.refused and res.sql is None
    assert needle in res.reason


# ---- unsupported ------------------------------------------------------------

def test_unsupported_metric_answers_without_sql(
    sales_catalog, models_yaml, tiny_db, tmp_path
) -> None:
    agent, _, logger = make_agent(
        sales_catalog, models_yaml, tiny_db, '{"metric": "returned_sales"}', tmp_path
    )
    res = agent.ask("How many returned sales were there?")
    assert res.status == "unsupported" and not res.refused and res.llm_called
    assert res.metric == "returned_sales"
    assert res.sql is None and res.rows == []
    assert res.answer == (
        "defined but this dataset has no data for it: "
        "Olist has no returns, refunds, or return status data"
    )
    assert len(logger.records) == 1


def test_unsupported_via_structured_request_needs_no_model(sales_catalog, tiny_db) -> None:
    agent = Agent(sales_catalog, tiny_db, router=None)
    res = agent.answer_request({"metric": "returned_sales"})
    assert res.status == "unsupported" and res.sql is None
    assert "Olist has no returns, refunds, or return status data" in res.answer


def test_compile_rejects_unsupported_metric(sales_catalog) -> None:
    req = validate_request(sales_catalog, {"metric": "returned_sales"})
    with pytest.raises(RequestError, match="no data for it"):
        compile_request(sales_catalog, req)


def test_check_catalog_skips_unsupported(sales_catalog, tiny_db) -> None:
    assert check_catalog(sales_catalog, tiny_db) == []


# ---- CLI --------------------------------------------------------------------

def test_cli_clarifies_bare_sales_without_a_key(
    sales_catalog, tiny_db, tmp_path, capsys, monkeypatch
) -> None:
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    cat = tmp_path / "cat.yaml"
    cat.write_text(yaml.safe_dump(sales_catalog_raw(), sort_keys=False))
    code = ask_main(["--metrics", str(cat), "--db", str(tiny_db), "how many sales?"])
    out = capsys.readouterr()
    assert code == 4
    assert "Clarification needed:" in out.out
    assert "no LLM call: matched a deterministic ambiguous term" in out.out


def test_cli_total_sales_last_month_is_not_a_deterministic_clarify(
    tiny_db, tmp_path, capsys, monkeypatch
) -> None:
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    cat = tmp_path / "cat.yaml"
    cat.write_text(yaml.safe_dump(sales_catalog_raw(), sort_keys=False))
    code = ask_main(["--metrics", str(cat), "--db", str(tiny_db), "total sales last month"])
    err = capsys.readouterr().err
    # No key, and the pre-check must NOT have swallowed the question.
    assert code == 2 and "XAI_API_KEY" in err


def test_cli_unsupported_request_needs_no_key(tiny_db, tmp_path, capsys, monkeypatch) -> None:
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    cat = tmp_path / "cat.yaml"
    cat.write_text(yaml.safe_dump(sales_catalog_raw(), sort_keys=False))
    code = ask_main(["--metrics", str(cat), "--db", str(tiny_db), "--request", '{"metric":"returned_sales"}'])
    out = capsys.readouterr().out
    assert code == 0
    assert out.startswith("defined but this dataset has no data for it:")
