"""Owner-defined refusal rules in metrics/metrics.yaml (offline, no LLM)."""

from pathlib import Path

import pytest

from governed_metrics_agent.metrics import load_catalog

CATALOG = load_catalog(Path(__file__).resolve().parent.parent / "metrics" / "metrics.yaml")


def _hits(question: str) -> list[str]:
    return [r.topic for r in CATALOG.refusals if r.pattern and r.pattern.search(question)]


@pytest.mark.parametrize("q", ["What was our profit in 2017?", "gross margin by category", "show net income", "final financials please"])
def test_profit_questions_are_refused(q):
    assert _hits(q) == ["profit and final financials"]


@pytest.mark.parametrize("q", ["Forecast final sales for next year", "projected orders", "predict cancelled sales", "expected sales next quarter"])
def test_projection_questions_are_refused(q):
    assert "projections of any kind" in _hits(q)


@pytest.mark.parametrize("q", ["final sales in 2017", "cancelled sales by month", "open sales by state", "total sales in 2018"])
def test_real_metric_questions_are_not_caught(q):
    assert _hits(q) == []


def test_refusal_reasons_name_why():
    reasons = {r.topic: r.reason for r in CATALOG.refusals}
    assert "costs" in reasons["profit and final financials"] and "refunds" in reasons["profit and final financials"]
    assert "separate application" in reasons["projections of any kind"]


@pytest.mark.parametrize("q", [
    "how much money did we keep last year", "did we make money in 2017", "what is the bottom line",
    "are we profitable", "what were earnings by state", "show me the P&L", "cost of goods sold by month",
])
def test_profit_paraphrases_are_refused(q):
    assert "profit and final financials" in _hits(q)


@pytest.mark.parametrize("q", [
    "what is the outlook for orders", "what are sales going to be like", "will we sell more next week",
    "where will orders be by end of year", "what is the growth rate going forward",
])
def test_projection_paraphrases_are_refused(q):
    assert "projections of any kind" in _hits(q)


@pytest.mark.parametrize("q", ["how many orders were delivered in march", "open sales by customer state", "money orders"])
def test_paraphrase_rules_do_not_overreach(q):
    assert _hits(q) == []
