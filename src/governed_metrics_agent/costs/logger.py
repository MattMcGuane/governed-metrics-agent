"""Append one JSONL record (and optionally a DuckDB row) per model call."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from governed_metrics_agent.costs.prices import PriceBook, estimate_usd
from governed_metrics_agent.llm.base import Usage


@dataclass(frozen=True)
class CostRecord:
    ts: str
    call_id: str
    model: str
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    latency_ms: float
    estimated_usd: float
    billed_usd: float | None
    prices_date_checked: str
    extra: dict[str, Any]


class CostLogger:
    def __init__(
        self,
        jsonl_path: Path,
        book: PriceBook | None = None,
        duckdb_path: Path | None = None,
    ) -> None:
        self.jsonl_path = Path(jsonl_path)
        self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        self.book = book or PriceBook.load()
        self.duckdb_path = Path(duckdb_path) if duckdb_path else None
        self.records: list[CostRecord] = []
        if self.duckdb_path:
            self._init_duckdb()

    def _init_duckdb(self) -> None:
        self.duckdb_path.parent.mkdir(parents=True, exist_ok=True)
        con = duckdb.connect(str(self.duckdb_path))
        try:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS llm_calls (
                    ts VARCHAR,
                    call_id VARCHAR,
                    model VARCHAR,
                    input_tokens BIGINT,
                    cached_input_tokens BIGINT,
                    output_tokens BIGINT,
                    reasoning_tokens BIGINT,
                    latency_ms DOUBLE,
                    estimated_usd DOUBLE,
                    billed_usd DOUBLE,
                    prices_date_checked VARCHAR,
                    extra VARCHAR
                )
                """
            )
        finally:
            con.close()

    def log(self, usage: Usage, call_id: str, extra: dict[str, Any] | None = None) -> CostRecord:
        record = CostRecord(
            ts=datetime.now(timezone.utc).isoformat(),
            call_id=call_id,
            model=usage.model,
            input_tokens=usage.input_tokens,
            cached_input_tokens=usage.cached_input_tokens,
            output_tokens=usage.output_tokens,
            reasoning_tokens=usage.reasoning_tokens,
            latency_ms=usage.latency_ms,
            estimated_usd=estimate_usd(usage, self.book),
            billed_usd=usage.billed_usd,
            prices_date_checked=self.book.date_checked,
            extra=extra or {},
        )
        self.records.append(record)
        line = {k: v for k, v in asdict(record).items()}
        with self.jsonl_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
        if self.duckdb_path:
            self._append_duckdb(record)
        return record

    def _append_duckdb(self, record: CostRecord) -> None:
        con = duckdb.connect(str(self.duckdb_path))
        try:
            con.execute(
                """
                INSERT INTO llm_calls VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    record.ts,
                    record.call_id,
                    record.model,
                    record.input_tokens,
                    record.cached_input_tokens,
                    record.output_tokens,
                    record.reasoning_tokens,
                    record.latency_ms,
                    record.estimated_usd,
                    record.billed_usd,
                    record.prices_date_checked,
                    json.dumps(record.extra),
                ],
            )
        finally:
            con.close()

    def total_estimated_usd(self) -> float:
        return sum(r.estimated_usd for r in self.records)

    def total_tokens(self) -> int:
        return sum(r.input_tokens + r.output_tokens for r in self.records)
