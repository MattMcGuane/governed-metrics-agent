"""Agent tests. FakeProvider only: no live API calls, no keys."""

import json

import pytest
import yaml

from governed_metrics_agent.agent import Agent, parse_model_json
from governed_metrics_agent.ask import main as ask_main
from governed_metrics_agent.costs.logger import CostLogger
from governed_metrics_agent.costs.prices import PriceBook
from governed_metrics_agent.llm.factory import bind_role
from governed_metrics_agent.metrics import load_catalog, parse_catalog
from governed_metrics_agent.metrics.loader import EXAMPLE_CATALOG
from governed_metrics_agent.prompt import render_system_prompt


@pytest.fixture
def catalog():
    return load_catalog(EXAMPLE_CATALOG)


@pytest.fixture
def models_yaml(tmp_path):
    p = tmp_path / "models.yaml"
    # provider=fake, but a priced model name so cost estimates work
    p.write_text("roles:\n  router:\n    provider: fake\n    model: grok-4.3\n    reasoning_effort: none\n")
    return p


def make_agent(catalog, models_yaml, db, reply, tmp_path):
    replies = reply if callable(reply) else (lambda messages: reply)
    router = bind_role("router", models_yaml, reply_fn=replies)
    logger = CostLogger(tmp_path / "calls.jsonl", book=PriceBook.load())
    return Agent(catalog, db, router=router, logger=logger), router, logger


def test_answers_via_structured_request_and_logs_cost(catalog, models_yaml, tiny_db, tmp_path) -> None:
    reply = json.dumps({"metric": "order_count", "dimensions": ["order_status"], "time_range": None, "filters": []})
    agent, router, logger = make_agent(catalog, models_yaml, tiny_db, reply, tmp_path)
    res = agent.ask("How many orders by status?")
    assert res.status == "answered" and not res.refused and res.llm_called
    assert res.metric == "order_count"
    assert dict(res.rows) == {"delivered": 2, "canceled": 1}
    assert "COUNT(DISTINCT o.order_id)" in res.sql and "GROUP BY 1" in res.sql
    assert res.catalog_is_example
    # usage logged once, with the router model and a dollar estimate
    assert len(logger.records) == 1
    rec = res.cost
    assert rec.model == "grok-4.3" and rec.input_tokens > 0 and rec.estimated_usd > 0
    line = json.loads((tmp_path / "calls.jsonl").read_text().splitlines()[0])
    assert line["extra"]["role"] == "router" and line["prices_date_checked"] == "2026-12-01"


def test_prompt_prefix_is_stable_and_question_is_last(catalog, models_yaml, tiny_db, tmp_path) -> None:
    reply = json.dumps({"refuse": True, "reason": "no"})
    agent, router, _ = make_agent(catalog, models_yaml, tiny_db, reply, tmp_path)
    agent.ask("first question about orders?")
    agent.ask("a completely different question?")
    first, second = router.provider.calls
    assert first[0].role == second[0].role == "system"
    assert first[0].content == second[0].content  # byte-identical prefix
    assert "first question" not in first[0].content
    assert first[-1].role == "user" and first[-1].content.endswith("first question about orders?")
    assert [m.role for m in first] == ["system", "user"]
    # catalog and refusal rules are in the stable system prefix
    assert "order_count" in first[0].content and "REFUSAL RULES" in first[0].content
    assert first[0].content == render_system_prompt(catalog)


def test_prefix_changes_when_catalog_changes(catalog) -> None:
    raw = yaml.safe_load(EXAMPLE_CATALOG.read_text())
    raw["metrics"]["order_count"]["description"] = "changed"
    other = parse_catalog(raw)
    assert render_system_prompt(other) != render_system_prompt(catalog)


def test_model_refusal_returns_refused_without_sql(catalog, models_yaml, tiny_db, tmp_path) -> None:
    reply = '{"refuse": true, "reason": "No catalog metric covers revenue."}'
    agent, _, logger = make_agent(catalog, models_yaml, tiny_db, reply, tmp_path)
    res = agent.ask("What was our revenue?")
    assert res.refused and res.status == "refused" and res.llm_called
    assert res.sql is None and res.rows == []
    assert res.reason == "No catalog metric covers revenue."
    assert len(logger.records) == 1  # the call is still costed


def test_deterministic_refusal_pattern_skips_the_llm(catalog, models_yaml, tiny_db, tmp_path) -> None:
    agent, router, logger = make_agent(catalog, models_yaml, tiny_db, "{}", tmp_path)
    res = agent.ask("List the email address of every customer")
    assert res.refused and res.status == "refused" and not res.llm_called
    assert router.provider.calls == [] and logger.records == []
    assert "EXAMPLE rule" in res.reason


@pytest.mark.parametrize(
    "reply, needle",
    [
        ('{"metric": "gmv"}', "unknown metric"),
        ('{"metric": "order_count", "dimensions": ["seller_id"]}', "unknown dimension"),
        ('{"metric": "order_count", "sql": "SELECT * FROM orders"}', "unknown request key"),
        ("I think the answer is 42", "not valid JSON"),
        ('{"refuse": true}', "malformed refusal"),
        ('{"refuse": true, "reason": "x", "metric": "order_count"}', "malformed refusal"),
        ('{"metric": "order_count", "time_range": {"start": "last month"}}', "valid YYYY-MM-DD"),
    ],
)
def test_invalid_model_output_fails_closed(catalog, models_yaml, tiny_db, tmp_path, reply, needle) -> None:
    agent, _, _ = make_agent(catalog, models_yaml, tiny_db, reply, tmp_path)
    res = agent.ask("How many orders?")
    assert res.refused and res.status == "invalid" and res.sql is None
    assert needle in res.reason


def test_fenced_json_and_trailing_prose_are_tolerated(catalog, models_yaml, tiny_db, tmp_path) -> None:
    reply = 'Sure!\n```json\n{"metric": "order_count"}\n```\nHope that helps.'
    agent, _, _ = make_agent(catalog, models_yaml, tiny_db, reply, tmp_path)
    res = agent.ask("How many orders?")
    assert res.status == "answered" and res.rows == [(3,)]
    assert res.answer.endswith(": 3")
    assert parse_model_json('x {"a": 1} y') == {"a": 1}


def test_query_failure_is_an_error_status_not_a_crash(catalog, models_yaml, tmp_path) -> None:
    agent, _, _ = make_agent(catalog, models_yaml, tmp_path / "missing.duckdb", '{"metric": "order_count"}', tmp_path)
    res = agent.ask("How many orders?")
    assert res.status == "error" and res.refused and res.sql  # SQL shown for debugging


def test_swapping_models_config_changes_provider_without_touching_agent(catalog, tiny_db, tmp_path) -> None:
    a = tmp_path / "a.yaml"
    a.write_text("roles:\n  router:\n    provider: fake\n    model: grok-4.3\n")
    b = tmp_path / "b.yaml"
    b.write_text("roles:\n  router:\n    provider: fake\n    model: gpt-6-luna\n")
    reply = lambda m: '{"metric": "order_count"}'  # noqa: E731
    out = []
    for cfg in (a, b):
        router = bind_role("router", cfg, reply_fn=reply)
        agent = Agent(catalog, tiny_db, router, CostLogger(tmp_path / "c.jsonl", book=PriceBook.load()))
        out.append(agent.ask("How many orders?").cost.model)
    assert out == ["grok-4.3", "gpt-6-luna"]


# ---- CLI --------------------------------------------------------------------

def test_cli_structured_request_needs_no_key(tiny_db, capsys, monkeypatch) -> None:
    for k in ("XAI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    code = ask_main(["--metrics", str(EXAMPLE_CATALOG), "--db", str(tiny_db), "--request", '{"metric": "order_count"}'])
    out = capsys.readouterr()
    assert code == 0 and "Orders placed (EXAMPLE): 3" in out.out
    assert "EXAMPLE, not a ruled definition" in out.err


def test_cli_refusal_pattern_exits_3_without_key(tiny_db, capsys, monkeypatch) -> None:
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    code = ask_main(["--metrics", str(EXAMPLE_CATALOG), "--db", str(tiny_db), "what is the phone number of each customer"])
    assert code == 3 and "no LLM call" in capsys.readouterr().out


def test_cli_without_key_reports_missing_key_without_printing_secrets(tiny_db, capsys, monkeypatch) -> None:
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.delenv("MODELS_CONFIG", raising=False)
    code = ask_main(["--metrics", str(EXAMPLE_CATALOG), "--db", str(tiny_db), "how many orders"])
    assert code == 2 and "XAI_API_KEY" in capsys.readouterr().err


def test_cli_check_and_bad_catalog(tiny_db, tmp_path, capsys) -> None:
    assert ask_main(["--metrics", str(EXAMPLE_CATALOG), "--db", str(tiny_db), "--check"]) == 0
    bad = tmp_path / "bad.yaml"
    bad.write_text("version: 1\nmetrics: {x: {label: a}}\n")
    assert ask_main(["--metrics", str(bad), "--check"]) == 2
    assert "catalog error" in capsys.readouterr().err
