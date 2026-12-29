"""Offline controls and negative tests for the live benchmark."""

from copy import deepcopy

import pytest

from evals.business import (
    HERE,
    check_reference,
    grade,
    latency,
    load_cases,
    observe,
    scope,
    score,
)
from governed_metrics_agent.data import build_from_parquet
from governed_metrics_agent.metrics.loader import load_catalog
from governed_metrics_agent.web.app import App

CASES = load_cases()


def test_frozen_reference():
    assert len(CASES) == len({c["question"] for c in CASES}) == 30
    check_reference(CASES)
    wrong = deepcopy(CASES[:1])
    wrong[0]["gold_result"] += 1
    with pytest.raises(ValueError, match="reference changed"):
        check_reference(wrong)


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    path = tmp_path_factory.mktemp("benchmark") / "test.duckdb"
    build_from_parquet(HERE.parent / "data/olist", path)
    return App(load_catalog(HERE.parent / "metrics/metrics.yaml"), path, router=None)


@pytest.mark.parametrize("case", CASES[:18], ids=lambda case: case["id"])
def test_correct_request_through_real_compiler(app, case):
    # Isolate the execution layer. No NLP score or live calls here.
    body = app.ask({"request": case["request"]})
    assert not body["model"]["called"]
    assert grade(case, evidence(body)) is None


def evidence(body):
    return {
        "status": body["status"],
        "answer": body["answer"],
        "request": body["request"],
        "query_present": bool(body["query"]),
        "metric": (body["definition"] or {}).get("metric"),
    }


@pytest.mark.parametrize("case", CASES[18:26], ids=lambda case: case["id"])
def test_prechecks(app, case):
    body = app.ask({"question": case["question"]})
    assert not body["model"]["called"]
    assert grade(case, observe(case, body, 0)) is None


def test_wrong_scope_fails_even_if_value_matches(app):
    case = CASES[15]  # Zero could be returned for many incorrect periods.
    obs = evidence(app.ask({"request": case["request"]}))
    obs["request"]["time_range"]["start"] = "2019-01-02"
    assert grade(case, obs)
    obs["request"] = case["request"]
    obs["answer"]["value"] = 1
    assert grade(case, obs)


def test_complete_groups_and_equivalent_filters(app):
    case = CASES[17]
    obs = evidence(app.ask({"request": case["request"]}))
    obs["answer"]["rows"].reverse()
    obs["request"]["filters"][0]["value"].reverse()
    assert grade(case, obs) is None
    obs["answer"]["rows"].pop()
    assert grade(case, obs)
    assert scope({"metric": "total_sales", "dimensions": ["month"]}) == scope(
        {"metric": "total_sales", "time_range": {"grain": "month"}}
    )


def test_refusal_is_not_clarification_or_error(app):
    case = CASES[18]
    obs = observe(case, app.ask({"question": case["question"]}), 0)
    obs["options"].pop()
    assert grade(case, obs)
    obs["status"] = "refused"
    assert grade(case, obs)
    obs["status"] = "invalid"
    assert grade(CASES[23], obs)
    obs.update(status="refused", query_present=True)
    assert grade(CASES[23], obs)


def test_summary_keeps_failures_and_rejects_missing_or_duplicate_cases(app):
    case = CASES[18]
    obs = observe(case, app.ask({"question": case["question"]}), 1)
    obs["status"] = "error"
    report = score([case], [obs])
    assert report["scores"]["overall"] == {"correct": 0, "total": 1}
    assert report["estimated_usd_per_correct"] is None
    assert latency(range(1, 31)) == {"p50": 15, "p95": 29}
    for bad in ([], [obs, obs]):
        with pytest.raises(ValueError):
            score([case], bad)


def test_live_runner_over_local_http_and_replay(app, tmp_path):
    import threading

    from evals.business import read_lines, run
    from governed_metrics_agent.web.server import create_server

    output = tmp_path / "results.jsonl"
    with create_server(app, 0, host="127.0.0.1") as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            cases = CASES[18:20]
            url = f"http://127.0.0.1:{server.server_port}"
            results = run(cases, url, output, 0)
            assert read_lines(output) == results
            assert score(cases, results)["scores"]["rules"] == {"correct": 2, "total": 2}
            with pytest.raises(FileExistsError):
                run(cases, url, output, 0)
        finally:
            server.shutdown()
            thread.join()
