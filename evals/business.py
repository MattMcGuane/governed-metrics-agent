"""Evaluate the deployed /api/ask contract or regrade a saved run offline."""

import argparse
import json
import math
import time
import urllib.request
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from governed_metrics_agent.costs.prices import PriceBook, estimate_usd
from governed_metrics_agent.costs.scoreboard import cost_per_correct
from governed_metrics_agent.llm.base import Usage

HERE = Path(__file__).resolve().parent
OPTIONS = {"total_sales", "final_sales", "cancelled_sales", "open_sales"}


def read_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def load_cases():
    cases = read_lines(HERE / "business.jsonl")
    if len({c["id"] for c in cases}) != len(cases) or not cases:
        raise ValueError("Missing cases or duplicate IDs")
    return cases


def check_reference(cases):
    """Check frozen answers against source files without the catalog or compiler."""
    with duckdb.connect() as db:
        db.execute((HERE / "reference.sql").read_text())
        counts = db.execute("SELECT count(*), count(DISTINCT order_id) FROM reference_orders").fetchone()
        if counts[0] != counts[1]:
            raise ValueError("Reference must have one row per order")
        for case in cases:
            if case["category"] != "in_scope":
                continue
            rows = db.execute(case["gold_sql"]).fetchall()
            expected = case["gold_result"]
            if rows != ([tuple(row) for row in expected] if isinstance(expected, list) else [(expected,)]):
                raise ValueError(f"{case['id']} reference changed: {rows}")


def scope(req):
    """Ignore defaults and set ordering. Accept equivalent monthly groupings."""
    period = req.get("time_range") or {}
    dims = list(req.get("dimensions", []))
    grain = period.get("grain")
    if grain == "month":
        dims.append("month")
        grain = None
    filters = []
    for f in req.get("filters", []):
        op, value = f["op"], f["value"]
        if op == "=":
            op, value = "in", [value]
        if isinstance(value, list):
            value = sorted(value)
        filters.append((f["dimension"], op, value))
    return req["metric"], dims, period.get("start"), period.get("end"), grain, sorted(filters)


def observe(case, body, elapsed_ms):
    """Keep grading evidence only. Never store rendered HTML or headers."""
    if body.get("question") != case["question"] or body.get("source") != "question":
        raise ValueError("Response does not match the free-text question")
    answer = body["answer"]
    clarification = body.get("clarify") or {}
    return {
        "id": case["id"],
        "question": case["question"],
        "status": body["status"],
        "request": body["request"],
        "metric": (body.get("definition") or {}).get("metric"),
        "query_present": bool(body.get("query")),
        "answer": answer,
        "options": [o["metric"] for o in clarification.get("options", [])],
        "clarification": clarification.get("question"),
        "model": body["model"],
        "elapsed_ms": elapsed_ms,
    }


def grade(case, obs):
    expected = case["expected_behavior"]
    answer = obs["answer"]
    if obs["status"] != expected:
        return f"expected {expected}, got {obs['status']}"
    if expected != "answered":
        if obs["query_present"] or answer["kind"] != "message" or not answer["text"].strip():
            return "expected an explanation without SQL or a number"
        if expected == "clarify" and (
            not obs["clarification"] or Counter(obs["options"]) != Counter(OPTIONS)
        ):
            return "missing clarification or wrong choices"
        if expected == "unsupported" and obs["metric"] != "returned_sales":
            return "wrong unsupported metric"
        return None

    req = case["request"]
    if not obs["query_present"] or obs["metric"] != req["metric"]:
        return "wrong definition or missing query"
    if not obs["request"]:
        return "missing request"
    fields = ["metric", "grouping", "start", "end", "grain", "filters"]
    differences = [
        name
        for name, expected_value, actual_value in zip(fields, scope(req), scope(obs["request"]), strict=True)
        if expected_value != actual_value
    ]
    if differences:
        return "wrong " + ", ".join(differences)
    gold = case["gold_result"]
    if isinstance(gold, list):
        if answer["kind"] != "table" or answer.get("truncated"):
            return "expected a complete table"
        if sorted(answer["rows"]) != sorted(gold):
            return "wrong groups or counts"
    elif answer["kind"] != "number" or answer.get("unit") != "orders" or answer["value"] != gold:
        return "wrong order count or unit"
    return None


def latency(values):
    if not values:
        return None
    ordered = sorted(values)
    return {f"p{p}": ordered[math.ceil(len(values) * p / 100) - 1] for p in (50, 95)}


def score(cases, observations):
    by_id = {o["id"]: o for o in observations}
    if len(by_id) != len(observations) or set(by_id) != {c["id"] for c in cases}:
        raise ValueError("Incomplete run, unexpected ID or duplicate result")
    groups = {}
    failures = {}
    calls = []
    skipped = 0
    metric_hits = 0
    for case in cases:
        obs = by_id[case["id"]]
        if case["question"] != obs["question"]:
            raise ValueError(f"Question changed for {case['id']}")
        reason = grade(case, obs)
        if reason:
            failures[case["id"]] = reason
        model = obs["model"]
        if model["called"]:
            calls.append(model)
            path = "model"
        elif obs["status"] in ("clarify", "refused"):
            path = "rules"
        else:
            path = "no_model_metadata"
        if case["category"] == "in_scope":
            if path == "rules":
                skipped += 1
            if (obs["request"] or {}).get("metric") == case["request"]["metric"]:
                metric_hits += 1
        for key in ("overall", case["category"], path):
            counts = groups.setdefault(key, {"correct": 0, "total": 0})
            counts["total"] += 1
            counts["correct"] += int(reason is None)

    book = PriceBook.load()
    correct = groups["overall"]["correct"]
    estimated = sum(m["estimated_usd"] for m in calls)
    uncached = sum(
        estimate_usd(Usage(m["model"], m["input_tokens"], 0, m["output_tokens"], m["latency_ms"]), book)
        for m in calls
    )
    return {
        "scores": groups,
        "failures": failures,
        "models": dict(Counter(m["model"] for m in calls)),
        "in_scope_without_model": skipped,
        "in_scope_correct_metric": metric_hits,
        "elapsed_ms": latency([o["elapsed_ms"] for o in observations]),
        "provider_ms": latency([m["latency_ms"] for m in calls]),
        "tokens": {
            k: sum(m[k] for m in calls) for k in ("input_tokens", "cached_input_tokens", "output_tokens")
        },
        "estimated_usd": estimated if calls else None,
        "estimated_usd_per_correct": cost_per_correct(estimated, correct) if calls else None,
        "uncached_usd_per_correct": cost_per_correct(uncached, correct) if calls else None,
    }


def run(cases, url, output, interval):
    observations = []
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x") as log:
        for case in cases:
            request = urllib.request.Request(
                url.rstrip("/") + "/api/ask",
                data=json.dumps({"question": case["question"]}).encode(),
                headers={"Content-Type": "application/json"},
            )
            started = time.monotonic()
            with urllib.request.urlopen(request, timeout=90) as response:
                body = json.load(response)
            elapsed = time.monotonic() - started
            obs = observe(case, body, round(elapsed * 1000))
            obs.update(endpoint=url, recorded_at=datetime.now(UTC).isoformat())
            print(json.dumps(obs), file=log, flush=True)
            observations.append(obs)
            print(case["id"], obs["status"], grade(case, obs) or "pass", flush=True)
            if obs["status"] in ("limited", "busy"):
                raise SystemExit("Rate limited. Partial run saved, no score.")
            if obs["model"]["called"] and case != cases[-1]:
                time.sleep(max(0, interval - elapsed))
    return observations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--url", help="Base URL of the deployed or local agent")
    source.add_argument("--replay", type=Path, help="Saved JSONL observations (offline)")
    parser.add_argument("--output", type=Path, help="New file for live observations")
    parser.add_argument("--interval", type=float, default=16, help="Seconds between model starts")
    parser.add_argument("--strict", action="store_true", help="Exit 1 for any failed case")
    args = parser.parse_args()
    if args.url and not args.output:
        parser.error("live runs require --output")
    cases = load_cases()
    check_reference(cases)
    observations = (
        read_lines(args.replay) if args.replay else run(cases, args.url, args.output, args.interval)
    )
    report = score(cases, observations)
    print(json.dumps(report, indent=2))
    # A replay should reproduce known misses. Use --strict for a pass/fail gate.
    return int(args.strict and bool(report["failures"]))


if __name__ == "__main__":
    raise SystemExit(main())
