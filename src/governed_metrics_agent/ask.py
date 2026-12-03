"""CLI: python -m governed_metrics_agent.ask "question"

Uses metrics/metrics.yaml if it exists, otherwise metrics/metrics.example.yaml
(clearly labelled as an example). The model comes from the `router` role in
config/models.yaml; the API key comes from that provider's env var and is
never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from governed_metrics_agent.agent import Agent
from governed_metrics_agent.costs.logger import CostLogger
from governed_metrics_agent.llm.errors import MissingAPIKeyError
from governed_metrics_agent.llm.factory import bind_role
from governed_metrics_agent.metrics.loader import REPO_ROOT, CatalogError, default_catalog_path, load_catalog
from governed_metrics_agent.metrics.checks import check_checks
from governed_metrics_agent.metrics.runner import check_catalog

FALLBACK_DB = Path("/workspace/forge/data/olist.duckdb")


class LazyRouter:
    """Builds the `router` role on first use, so deterministic refusals and
    --request never need an API key."""

    def __init__(self, config: Path | None) -> None:
        self._config = config
        self._bound = None

    def complete(self, *args, **kwargs):
        if self._bound is None:
            self._bound = bind_role("router", self._config)
        return self._bound.complete(*args, **kwargs)


def _default_db() -> Path:
    env = os.environ.get("OLIST_DB")
    if env:
        return Path(env)
    local = REPO_ROOT / "data" / "olist.duckdb"
    return local if local.is_file() else FALLBACK_DB


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m governed_metrics_agent.ask", description=__doc__)
    ap.add_argument("question", nargs="?", help="business question in plain English")
    ap.add_argument("--metrics", type=Path, help="catalog YAML (default: metrics/metrics.yaml, else the example)")
    ap.add_argument("--db", type=Path, help="DuckDB file (default: $OLIST_DB, data/olist.duckdb, or /workspace/forge/data/olist.duckdb)")
    ap.add_argument("--models-config", type=Path, help="role config (default: config/models.yaml or $MODELS_CONFIG)")
    ap.add_argument("--log", type=Path, default=REPO_ROOT / "logs" / "calls.jsonl", help="JSONL cost log")
    ap.add_argument("--request", help="run a structured request JSON directly (no LLM call)")
    ap.add_argument("--check", action="store_true", help="compile and EXPLAIN every metric against the database, then exit")
    ap.add_argument("--flags", metavar="CHECK_ID", help="drill down: list order ids that break a data check ('list' shows the checks). Scope it with --request '{\"metric\":...,\"time_range\":...}'")
    ap.add_argument("--limit", type=int, default=50, help="row cap for --flags (default 50, max 1000)")
    ap.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = ap.parse_args(argv)

    try:
        catalog = load_catalog(args.metrics or default_catalog_path())
    except CatalogError as exc:
        print(f"catalog error: {exc}", file=sys.stderr)
        return 2
    db = args.db or _default_db()
    print(f"[catalog: {catalog.source}{' (EXAMPLE, not a ruled definition)' if catalog.is_example else ''}]", file=sys.stderr)

    if args.check:
        problems = check_catalog(catalog, db) + check_checks(catalog, db)
        for p in problems:
            print(f"PROBLEM {p}", file=sys.stderr)
        print("catalog OK" if not problems else f"{len(problems)} problem(s)")
        return 1 if problems else 0

    if args.flags:
        if args.flags == "list":
            for c in catalog.checks:
                scope = "all metrics" if c.applies_to is None else ", ".join(c.applies_to)
                print(f"{c.id} [{c.severity}] ({scope}): {c.description}")
            if not catalog.checks:
                print("(no checks defined in this catalog)")
            return 0
        try:
            scope_raw = json.loads(args.request) if args.request else None
        except json.JSONDecodeError as exc:
            print(f"--request is not valid JSON: {exc}", file=sys.stderr)
            return 2
        agent = Agent(catalog, db, router=None)
        result = agent.drilldown(args.flags, scope_raw, args.limit)
    elif args.request:
        agent = Agent(catalog, db, router=None)
        try:
            result = agent.answer_request(json.loads(args.request))
        except json.JSONDecodeError as exc:
            print(f"--request is not valid JSON: {exc}", file=sys.stderr)
            return 2
    else:
        if not args.question:
            ap.error("a question is required (or use --request / --check)")
        agent = Agent(catalog, db, router=LazyRouter(args.models_config), logger=CostLogger(args.log))
        try:
            result = agent.ask(args.question)
        except MissingAPIKeyError as exc:
            print(f"missing API key: {exc}", file=sys.stderr)
            return 2

    if args.json:
        out = {k: v for k, v in result.__dict__.items() if k not in ("cost", "request", "flags")}
        out["flags"] = [f.__dict__ for f in result.flags.flags]
        out["reconciliation_skipped"] = result.flags.reconciliation_skipped
        out["request"] = result.request.__dict__ if result.request else None
        out["cost"] = result.cost.__dict__ if result.cost else None
        print(json.dumps(out, default=str, indent=2))
    else:
        print(result.display)
        if result.metric:
            print(f"\nmetric: {result.metric}")
        if result.sql:
            print(f"sql: {result.sql}")
            if result.params:
                print(f"params: {list(result.params)}")
        if result.cost:
            c = result.cost
            print(f"model: {c.model}  tokens in/cached/out: {c.input_tokens}/{c.cached_input_tokens}/{c.output_tokens}  est ${c.estimated_usd:.6f}  {c.latency_ms:.0f} ms")
        elif result.status == "refused" and not result.llm_called:
            print("(no LLM call: matched a deterministic refusal rule)")
        elif result.status == "clarify" and not result.llm_called:
            print("(no LLM call: matched a deterministic ambiguous term)")
    if result.status == "clarify":
        return 4
    if result.status == "unsupported":
        return 0
    return 0 if not result.refused else 3


if __name__ == "__main__":
    raise SystemExit(main())
