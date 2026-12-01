from pathlib import Path

import duckdb
import pytest

from governed_metrics_agent.costs.logger import CostLogger
from governed_metrics_agent.costs.prices import PriceBook, estimate_usd
from governed_metrics_agent.costs.scoreboard import cost_per_correct
from governed_metrics_agent.llm.base import Usage


def _usage(**kwargs) -> Usage:
    defaults = dict(
        model="grok-4.3",
        input_tokens=1000,
        cached_input_tokens=0,
        output_tokens=500,
        latency_ms=10.0,
    )
    defaults.update(kwargs)
    return Usage(**defaults)


def test_price_book_loads_checked_xai_table(prices_path: Path) -> None:
    book = PriceBook.load(prices_path)
    assert book.date_checked == "2026-12-01"
    assert "docs.x.ai" in book.source
    assert book.models["grok-4.3"].input_per_mtok == 1.25
    assert book.models["grok-4.3"].cached_input_per_mtok == 0.20
    assert book.models["grok-4.3"].output_per_mtok == 2.50
    assert book.models["grok-4.7"].input_per_mtok == 2.00
    assert book.models["grok-4.7"].output_per_mtok == 6.00


def test_estimate_usd_uncached_and_cached(prices_path: Path) -> None:
    book = PriceBook.load(prices_path)
    # Stay under the 200k long-context threshold so short-context rates apply.
    # 100_000 uncached in + 100_000 out on grok-4.3
    # = 0.1 * $1.25 + 0.1 * $2.50 = $0.375
    full = _usage(input_tokens=100_000, cached_input_tokens=0, output_tokens=100_000)
    assert estimate_usd(full, book) == pytest.approx(0.375)

    # half the input cached: 50k * 1.25 + 50k * 0.20 + 100k * 2.50
    mixed = _usage(input_tokens=100_000, cached_input_tokens=50_000, output_tokens=100_000)
    assert estimate_usd(mixed, book) == pytest.approx(0.0625 + 0.01 + 0.25)


def test_estimate_usd_uses_long_context_rates(prices_path: Path) -> None:
    book = PriceBook.load(prices_path)
    # 200k threshold on grok-4.7: long rates $4 / $1 / $12
    usage = _usage(
        model="grok-4.7",
        input_tokens=200_000,
        cached_input_tokens=100_000,
        output_tokens=1_000,
    )
    expected = (100_000 * 4.00 + 100_000 * 1.00 + 1_000 * 12.00) / 1_000_000
    assert estimate_usd(usage, book) == pytest.approx(expected)


def test_cost_logger_writes_jsonl_and_duckdb(tmp_path: Path, prices_path: Path) -> None:
    book = PriceBook.load(prices_path)
    jsonl = tmp_path / "calls.jsonl"
    db = tmp_path / "costs.duckdb"
    logger = CostLogger(jsonl, book=book, duckdb_path=db)
    usage = _usage(input_tokens=1000, cached_input_tokens=200, output_tokens=100, latency_ms=42)
    rec = logger.log(usage, call_id="c1", extra={"case": "EXAMPLE-01-in-scope"})
    assert rec.prices_date_checked == "2026-12-01"
    assert rec.estimated_usd > 0
    assert rec.billed_usd is None
    assert jsonl.is_file()
    lines = jsonl.read_text().strip().splitlines()
    assert len(lines) == 1
    assert "EXAMPLE-01-in-scope" in lines[0]

    con = duckdb.connect(str(db), read_only=True)
    try:
        row = con.execute("SELECT call_id, model, latency_ms FROM llm_calls").fetchone()
    finally:
        con.close()
    assert row == ("c1", "grok-4.3", 42)


def test_cost_per_correct() -> None:
    assert cost_per_correct(1.00, 4) == pytest.approx(0.25)
    assert cost_per_correct(1.00, 0) is None

def test_price_book_loads_all_providers(prices_path: Path) -> None:
    book = PriceBook.load(prices_path)
    assert book.date_checked == "2026-12-01"
    assert "docs.x.ai" in book.source
    assert "developers.openai.com" in book.source
    assert "platform.claude.com" in book.source
    assert "ai.google.dev" in book.source
    assert book.models["gpt-6-luna"].input_per_mtok == 0.10
    assert book.models["gpt-6-luna"].cached_input_per_mtok == 0.01
    assert book.models["gpt-6-luna"].output_per_mtok == 0.50
    assert book.models["gpt-6-luna"].long_context_threshold == 272001
    assert book.models["gpt-6-luna"].provider == "openai"
    assert book.models["claude-haiku-5-5"].input_per_mtok == 0.10
    assert book.models["claude-haiku-5-5"].long_context_threshold == 100001
    assert book.models["gemini-3.1-flash-lite"].input_per_mtok == 0.25
    assert book.models["gemini-3.1-flash-lite"].long_context_threshold is None
    assert book.models["gpt-5-nano"].deprecated is True
    assert book.models["grok-4.3"].deprecated is False


def test_estimate_usd_openai_long_context_threshold(prices_path: Path) -> None:
    book = PriceBook.load(prices_path)
    short = _usage(model="gpt-6-luna", input_tokens=272000, cached_input_tokens=0, output_tokens=1000)
    # 272k is not "more than 272K"
    assert estimate_usd(short, book) == pytest.approx((272000 * 0.10 + 1000 * 0.50) / 1_000_000)
    long = _usage(model="gpt-6-luna", input_tokens=272001, cached_input_tokens=0, output_tokens=1000)
    assert estimate_usd(long, book) == pytest.approx((272001 * 0.20 + 1000 * 0.75) / 1_000_000)


def test_estimate_usd_haiku_long_context_threshold(prices_path: Path) -> None:
    book = PriceBook.load(prices_path)
    short = _usage(model="claude-haiku-5-5", input_tokens=100000, cached_input_tokens=0, output_tokens=500)
    assert estimate_usd(short, book) == pytest.approx((100000 * 0.10 + 500 * 0.50) / 1_000_000)
    long = _usage(model="claude-haiku-5-5", input_tokens=100001, cached_input_tokens=50000, output_tokens=500)
    expected = (50001 * 0.50 + 50000 * 0.05 + 500 * 2.50) / 1_000_000
    assert estimate_usd(long, book) == pytest.approx(expected)
