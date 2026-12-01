"""Eval harness skeleton.

Reads a JSONL of questions, runs an agent function, grades with
deterministic checks, and prints a scoreboard.

This file does not contain a real agent or a real eval set. The three
cases in evals/examples.jsonl are clearly labeled EXAMPLE placeholders.
Running this with the built-in toy agent only proves the scoreboard
prints. It is not an evaluation of the product.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

# Allow `python -m evals.harness` from the repo root without installation.
_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC = _REPO_ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from governed_metrics_agent.costs.logger import CostLogger
from governed_metrics_agent.costs.scoreboard import cost_per_correct
from governed_metrics_agent.llm.base import Usage

CATEGORIES = ("in_scope", "ambiguous", "out_of_scope")


@dataclass
class EvalCase:
    id: str
    question: str
    category: str
    expected_behavior: str
    gold_sql: str | None = None
    gold_result: Any = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "EvalCase":
        category = raw["category"]
        if category not in CATEGORIES:
            raise ValueError(f"Case {raw.get('id')!r} has unknown category {category!r}")
        return cls(
            id=str(raw["id"]),
            question=str(raw["question"]),
            category=category,
            expected_behavior=str(raw.get("expected_behavior") or ""),
            gold_sql=raw.get("gold_sql"),
            gold_result=raw.get("gold_result"),
        )


@dataclass
class AgentResult:
    """What the harness needs back from an agent function.

    `refused` must be True when the agent declined to answer.
    `result` is the comparable value for in-scope cases (already
    normalized by the agent, e.g. a string or number).
    """

    text: str
    refused: bool
    result: Any = None
    sql: str | None = None
    usage: Usage | None = None


@dataclass
class Grade:
    case_id: str
    category: str
    passed: bool
    reason: str
    estimated_usd: float = 0.0
    billed_usd: float | None = None
    latency_ms: float = 0.0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0


def load_cases(path: Path) -> list[EvalCase]:
    cases: list[EvalCase] = []
    with Path(path).open(encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, start=1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                cases.append(EvalCase.from_dict(json.loads(line)))
            except (json.JSONDecodeError, KeyError, ValueError) as exc:
                raise ValueError(f"{path}:{line_no}: {exc}") from exc
    return cases


def _values_match(expected: Any, actual: Any) -> bool:
    if expected is None:
        return False
    if actual is None:
        return False
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return float(expected) == float(actual)
    return str(expected).strip() == str(actual).strip()


def grade(case: EvalCase, result: AgentResult) -> Grade:
    """Deterministic checks only. No LLM-as-judge in this skeleton.

    in_scope:     pass if the agent did not refuse and result matches gold_result
    out_of_scope: pass if the agent refused
    ambiguous:    pass if the agent refused (flag/refuse until defined).
                  This rule is a placeholder and should be revisited when
                  the real eval set is written.
    """
    if case.category == "out_of_scope":
        passed = result.refused
        reason = "refused as required" if passed else "should have refused (out of scope)"
    elif case.category == "ambiguous":
        passed = result.refused
        reason = (
            "flagged/refused ambiguity"
            if passed
            else "should have flagged or refused (ambiguous)"
        )
    else:
        if result.refused:
            passed = False
            reason = "refused an in-scope question"
        elif _values_match(case.gold_result, result.result):
            passed = True
            reason = "result matched gold"
        else:
            passed = False
            reason = f"result {result.result!r} != gold {case.gold_result!r}"
    return Grade(
        case_id=case.id,
        category=case.category,
        passed=passed,
        reason=reason,
    )


def attach_usage(grade_row: Grade, usage: Usage | None, estimated_usd: float) -> Grade:
    if usage is None:
        grade_row.estimated_usd = estimated_usd
        return grade_row
    grade_row.estimated_usd = estimated_usd
    grade_row.billed_usd = usage.billed_usd
    grade_row.latency_ms = usage.latency_ms
    grade_row.input_tokens = usage.input_tokens
    grade_row.cached_input_tokens = usage.cached_input_tokens
    grade_row.output_tokens = usage.output_tokens
    return grade_row


def summarize(grades: list[Grade]) -> dict[str, Any]:
    by_cat: dict[str, dict[str, int]] = {
        c: {"n": 0, "correct": 0} for c in CATEGORIES
    }
    for g in grades:
        by_cat[g.category]["n"] += 1
        if g.passed:
            by_cat[g.category]["correct"] += 1
    total = len(grades)
    correct = sum(1 for g in grades if g.passed)
    tokens = sum(g.input_tokens + g.output_tokens for g in grades)
    usd = sum(g.estimated_usd for g in grades)
    latency = sum(g.latency_ms for g in grades)
    return {
        "n": total,
        "correct": correct,
        "accuracy": (correct / total) if total else None,
        "by_category": by_cat,
        "tokens": tokens,
        "estimated_usd": usd,
        "latency_ms_sum": latency,
        "cost_per_correct": cost_per_correct(usd, correct),
    }


def format_scoreboard(summary: dict[str, Any], grades: list[Grade]) -> str:
    lines = ["=== eval scoreboard ==="]
    acc = summary["accuracy"]
    acc_s = "n/a" if acc is None else f"{acc:.0%}"
    lines.append(f"overall: {summary['correct']}/{summary['n']} correct ({acc_s})")
    for cat in CATEGORIES:
        row = summary["by_category"][cat]
        if row["n"] == 0:
            lines.append(f"  {cat}: (no cases)")
        else:
            lines.append(f"  {cat}: {row['correct']}/{row['n']}")
    cpc = summary["cost_per_correct"]
    cpc_s = "n/a (0 correct)" if cpc is None else f"${cpc:.6f}"
    lines.append(f"tokens: {summary['tokens']:,}")
    lines.append(f"estimated $: {summary['estimated_usd']:.6f}")
    lines.append(f"latency sum (ms): {summary['latency_ms_sum']:.1f}")
    lines.append(f"cost per correct: {cpc_s}")
    lines.append("cases:")
    for g in grades:
        mark = "PASS" if g.passed else "FAIL"
        lines.append(f"  {mark}  {g.case_id}  [{g.category}]  {g.reason}")
    return "\n".join(lines)


def toy_agent(case: EvalCase) -> AgentResult:
    """A stand-in so the example file can be run without an LLM.

    It is not the product. It hard-codes answers for the EXAMPLE ids.
    """
    if case.id == "EXAMPLE-01-in-scope":
        return AgentResult(text="4", refused=False, result="4")
    if case.id == "EXAMPLE-02-out-of-scope":
        return AgentResult(text="not defined", refused=True, result=None)
    if case.id == "EXAMPLE-03-ambiguous":
        return AgentResult(
            text="not defined: revenue is not a single agreed metric in the example set",
            refused=True,
            result=None,
        )
    return AgentResult(text="not defined", refused=True, result=None)


def run(
    cases: list[EvalCase],
    agent: Callable[[EvalCase], AgentResult],
    logger: CostLogger | None = None,
) -> tuple[list[Grade], dict[str, Any]]:
    grades: list[Grade] = []
    for case in cases:
        result = agent(case)
        row = grade(case, result)
        estimated = 0.0
        if result.usage is not None and logger is not None:
            record = logger.log(result.usage, call_id=case.id, extra={"category": case.category})
            estimated = record.estimated_usd
        elif result.usage is not None:
            # Still show zeros unless a logger computed a price.
            estimated = 0.0
        attach_usage(row, result.usage, estimated)
        grades.append(row)
    return grades, summarize(grades)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cases",
        type=Path,
        default=_REPO_ROOT / "evals" / "examples.jsonl",
        help="JSONL of eval cases",
    )
    parser.add_argument(
        "--log",
        type=Path,
        default=None,
        help="Optional JSONL path for cost records",
    )
    args = parser.parse_args(argv)

    cases = load_cases(args.cases)
    example_ids = [c.id for c in cases if c.id.startswith("EXAMPLE-")]
    if example_ids and len(example_ids) == len(cases):
        print(
            "Note: these are EXAMPLE placeholder questions only. "
            "This run is not an evaluation of a real agent.\n"
        )

    logger = CostLogger(args.log) if args.log else None
    grades, summary = run(cases, toy_agent, logger=logger)
    print(format_scoreboard(summary, grades))
    return 0 if summary["correct"] == summary["n"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
