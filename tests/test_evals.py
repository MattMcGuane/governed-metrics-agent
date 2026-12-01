from pathlib import Path

from evals.harness import (
    AgentResult,
    EvalCase,
    grade,
    load_cases,
    run,
    summarize,
    toy_agent,
)
from governed_metrics_agent.costs.logger import CostLogger
from governed_metrics_agent.costs.prices import PriceBook
from governed_metrics_agent.llm.base import Usage

REPO = Path(__file__).resolve().parents[1]
EXAMPLES = REPO / "evals" / "examples.jsonl"


def test_example_file_has_exactly_three_labeled_placeholders() -> None:
    cases = load_cases(EXAMPLES)
    assert len(cases) == 3
    assert {c.category for c in cases} == {"in_scope", "ambiguous", "out_of_scope"}
    for case in cases:
        assert case.id.startswith("EXAMPLE-")
        assert "EXAMPLE ONLY" in case.question


def test_grade_in_scope_match_and_mismatch() -> None:
    case = EvalCase(
        id="t-in",
        question="q",
        category="in_scope",
        expected_behavior="match",
        gold_result="4",
    )
    assert grade(case, AgentResult(text="4", refused=False, result="4")).passed
    assert not grade(case, AgentResult(text="5", refused=False, result="5")).passed
    assert not grade(case, AgentResult(text="no", refused=True, result=None)).passed


def test_grade_out_of_scope_requires_refusal() -> None:
    case = EvalCase(
        id="t-out",
        question="q",
        category="out_of_scope",
        expected_behavior="refuse",
    )
    assert grade(case, AgentResult(text="not defined", refused=True)).passed
    assert not grade(case, AgentResult(text="blue", refused=False, result="blue")).passed


def test_grade_ambiguous_placeholder_rule_is_refusal() -> None:
    case = EvalCase(
        id="t-amb",
        question="q",
        category="ambiguous",
        expected_behavior="flag",
    )
    assert grade(case, AgentResult(text="not defined", refused=True)).passed
    assert not grade(case, AgentResult(text="42", refused=False, result="42")).passed


def test_toy_agent_passes_all_examples() -> None:
    cases = load_cases(EXAMPLES)
    grades, summary = run(cases, toy_agent)
    assert summary["correct"] == 3
    assert summary["n"] == 3
    assert summary["by_category"]["in_scope"]["correct"] == 1
    assert summary["by_category"]["out_of_scope"]["correct"] == 1
    assert summary["by_category"]["ambiguous"]["correct"] == 1


def test_run_logs_usage_when_present(tmp_path: Path) -> None:
    cases = load_cases(EXAMPLES)

    def agent_with_usage(case):
        result = toy_agent(case)
        result.usage = Usage(
            model="grok-4.3",
            input_tokens=100,
            cached_input_tokens=40,
            output_tokens=20,
            latency_ms=5.0,
        )
        return result

    logger = CostLogger(
        tmp_path / "calls.jsonl",
        book=PriceBook.load(REPO / "config" / "prices.yaml"),
    )
    grades, summary = run(cases, agent_with_usage, logger=logger)
    assert summary["tokens"] == 3 * (100 + 20)
    assert summary["estimated_usd"] > 0
    assert summary["cost_per_correct"] == pytest_approx_positive(summary)
    assert len(logger.records) == 3


def pytest_approx_positive(summary):
    # helper spelled this way so the assertion message stays obvious
    from pytest import approx

    return approx(summary["estimated_usd"] / 3)
