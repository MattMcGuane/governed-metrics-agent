"""Governed metrics agent: question -> structured metric request -> deterministic SQL.

Flow
  1. Deterministic refusal patterns from the catalog (no LLM call).
  2. Deterministic ambiguous-term check (no LLM call): bare "sales"/"revenue"
     without a metric label returns a clarification.
  3. The `router` role returns JSON: a metric request, a refusal, or a clarification.
  4. The JSON is validated against the catalog. Anything unknown fails closed.
  5. An unsupported metric is answered with its reason; no SQL is run.
  6. Otherwise the compiler builds SQL; the runner executes it read-only.
  7. AFTER the model call, deterministic data checks and the reconciliation
     invariant run for the same period and are attached as flags. They cost no
     tokens and are not part of the prompt. Refusals, clarifications,
     unsupported answers and errors carry no flags.

The model never sees rows and never writes SQL. Fails closed: unparseable or
invalid model output becomes a refusal with status "invalid", never a guess.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from governed_metrics_agent.costs.logger import CostLogger, CostRecord
from governed_metrics_agent.llm.base import Message
from governed_metrics_agent.metrics.compiler import (
    MetricRequest,
    RequestError,
    compile_request,
    validate_request,
)
from governed_metrics_agent.metrics.checks import (
    DEFAULT_DRILL_LIMIT,
    FlagReport,
    format_flags,
    list_flagged_orders,
    run_checks,
)
from governed_metrics_agent.metrics.guard import UnsafeSQLError
from governed_metrics_agent.metrics.loader import (
    AmbiguousTerm,
    Catalog,
    format_clarification,
    match_ambiguous_term,
)
from governed_metrics_agent.metrics.runner import QueryTimeout, run_compiled
from governed_metrics_agent.prompt import (
    prefix_fingerprint,
    render_system_prompt,
    render_user_message,
)

STATUS_ANSWERED = "answered"
STATUS_REFUSED = "refused"  # a refusal rule or the model said no
STATUS_CLARIFY = "clarify"  # need the user to pick a metric
STATUS_UNSUPPORTED = "unsupported"  # metric is defined but this dataset cannot compute it
STATUS_INVALID = "invalid"  # model output did not validate (fails closed)
STATUS_ERROR = "error"  # query failed or timed out


@dataclass
class AskResult:
    question: str
    status: str
    refused: bool
    answer: str
    reason: str | None = None
    metric: str | None = None
    request: MetricRequest | None = None
    sql: str | None = None
    params: tuple[Any, ...] = ()
    columns: tuple[str, ...] = ()
    rows: list[tuple] = field(default_factory=list)
    truncated: bool = False
    llm_called: bool = False
    cost: CostRecord | None = None
    catalog_is_example: bool = False
    options: tuple[str, ...] = ()
    clarify_question: str | None = None
    flags: FlagReport = field(default_factory=FlagReport)

    @property
    def display(self) -> str:
        """Critical flags first, then the answer, then warnings as short notes.

        Zero-count checks are never listed. `answer` stays the plain answer."""
        top, notes = format_flags(self.flags)
        parts = []
        if top:
            parts.append("\n".join(top))
        parts.append(self.answer)
        if notes:
            parts.append("Notes on data quality for this period:\n" + "\n".join(notes))
        return "\n\n".join(parts)


def parse_model_json(text: str) -> Any:
    """Find the first JSON object in the reply (tolerates code fences / trailing prose)."""
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in model reply")
    obj, _ = json.JSONDecoder().raw_decode(text[start:])
    return obj


def format_answer(catalog: Catalog, metric_id: str, columns: tuple[str, ...], rows: list[tuple], truncated: bool) -> str:
    label = catalog.metrics[metric_id].label
    if not rows:
        return f"{label}: no rows matched."

    def fmt(v: Any) -> str:
        if isinstance(v, float):
            return f"{v:,.2f}"
        if isinstance(v, int) and not isinstance(v, bool):
            return f"{v:,}"
        return str(v)

    if len(columns) == 1:
        return f"{label}: {fmt(rows[0][0])}"
    lines = [f"{label} by {', '.join(c for c in columns if c != 'value')}:"]
    shown = rows[:25]
    for r in shown:
        lines.append("  " + " | ".join(fmt(v) for v in r))
    if len(rows) > len(shown):
        lines.append(f"  ... {len(rows) - len(shown)} more rows not shown")
    if truncated:
        lines.append("  (result hit the row cap)")
    return "\n".join(lines)


class Agent:
    def __init__(
        self,
        catalog: Catalog,
        db_path: Path | str,
        router: Any,
        logger: CostLogger | None = None,
        row_cap: int = 1000,
        timeout_s: float = 30.0,
    ) -> None:
        """`router` is anything with .complete(messages, prompt_cache_key=...) -> Completion,
        normally `bind_role("router")` from the provider shim."""
        self.catalog = catalog
        self.db_path = db_path
        self.router = router
        self.logger = logger
        self.row_cap = row_cap
        self.timeout_s = timeout_s
        self.system_prompt = render_system_prompt(catalog)
        self.cache_key = prefix_fingerprint(self.system_prompt)

    def _refuse(self, question: str, status: str, reason: str, **kw: Any) -> AskResult:
        return AskResult(
            question=question,
            status=status,
            refused=True,
            answer=f"Refused: {reason}" if status == STATUS_REFUSED else f"Could not answer safely: {reason}",
            reason=reason,
            catalog_is_example=self.catalog.is_example,
            **kw,
        )

    def _clarify(
        self,
        question: str,
        term: AmbiguousTerm,
        *,
        llm_called: bool = False,
        cost=None,
    ) -> AskResult:
        return AskResult(
            question=question,
            status=STATUS_CLARIFY,
            refused=False,
            answer=format_clarification(self.catalog, term),
            reason=term.question,
            llm_called=llm_called,
            cost=cost,
            catalog_is_example=self.catalog.is_example,
            options=term.options,
            clarify_question=term.question,
        )

    def _validated_clarify(self, raw: dict) -> AmbiguousTerm:
        extra = set(raw) - {"clarify", "question", "options"}
        if extra:
            raise ValueError(f"malformed clarification from model: unknown key(s) {sorted(extra)}")
        question = raw.get("question")
        options = raw.get("options")
        if not isinstance(question, str) or not question.strip():
            raise ValueError("malformed clarification from model: question must be a non-empty string")
        if not isinstance(options, list) or len(options) < 2 or not all(isinstance(o, str) for o in options):
            raise ValueError("malformed clarification from model: options must be a list of at least two metric ids")
        unknown = [o for o in options if o not in self.catalog.metrics]
        if unknown:
            raise ValueError(f"malformed clarification from model: unknown metric id(s) {unknown}")
        if len(options) != len(set(options)):
            raise ValueError("malformed clarification from model: options contains duplicates")
        return AmbiguousTerm(term="", question=question.strip(), options=tuple(options))

    def _unsupported_result(
        self,
        question: str,
        metric_id: str,
        *,
        llm_called: bool = False,
        cost=None,
        request=None,
    ) -> AskResult | None:
        metric = self.catalog.metrics[metric_id]
        if not metric.is_unsupported:
            return None
        reason = metric.unsupported_reason or "no reason given"
        return AskResult(
            question=question,
            status=STATUS_UNSUPPORTED,
            refused=False,
            answer=f"defined but this dataset has no data for it: {reason}",
            reason=reason,
            metric=metric_id,
            request=request,
            llm_called=llm_called,
            cost=cost,
            catalog_is_example=self.catalog.is_example,
        )

    def ask(self, question: str) -> AskResult:
        question = question.strip()
        if not question:
            return self._refuse(question, STATUS_REFUSED, "empty question")

        for rule in self.catalog.refusals:
            if rule.pattern and rule.pattern.search(question):
                return self._refuse(question, STATUS_REFUSED, rule.reason)

        term = match_ambiguous_term(self.catalog, question)
        if term is not None:
            return self._clarify(question, term, llm_called=False)

        messages = [
            Message(role="system", content=self.system_prompt),
            Message(role="user", content=render_user_message(question)),
        ]
        completion = self.router.complete(messages, prompt_cache_key=self.cache_key)
        record = None
        if self.logger is not None:
            record = self.logger.log(
                completion.usage,
                call_id=uuid.uuid4().hex,
                extra={"question": question, "role": "router", "prefix": self.cache_key},
            )

        try:
            raw = parse_model_json(completion.text)
        except ValueError as exc:
            return self._refuse(question, STATUS_INVALID, f"model reply was not valid JSON ({exc})", llm_called=True, cost=record)

        if isinstance(raw, dict) and raw.get("refuse") is True:
            extra = set(raw) - {"refuse", "reason"}
            reason = raw.get("reason")
            if extra or not isinstance(reason, str) or not reason.strip():
                return self._refuse(question, STATUS_INVALID, "malformed refusal from model", llm_called=True, cost=record)
            return self._refuse(question, STATUS_REFUSED, reason.strip(), llm_called=True, cost=record)

        if isinstance(raw, dict) and raw.get("clarify") is True:
            try:
                term = self._validated_clarify(raw)
            except ValueError as exc:
                return self._refuse(question, STATUS_INVALID, str(exc), llm_called=True, cost=record)
            return self._clarify(question, term, llm_called=True, cost=record)

        try:
            request = validate_request(self.catalog, raw)
        except RequestError as exc:
            return self._refuse(question, STATUS_INVALID, str(exc), llm_called=True, cost=record)

        unsupported = self._unsupported_result(question, request.metric, llm_called=True, cost=record, request=request)
        if unsupported is not None:
            return unsupported

        try:
            query = compile_request(self.catalog, request, self.row_cap)
        except (RequestError, UnsafeSQLError) as exc:
            return self._refuse(question, STATUS_INVALID, str(exc), llm_called=True, cost=record)

        try:
            result = run_compiled(query, self.db_path, self.timeout_s)
        except (QueryTimeout, Exception) as exc:  # noqa: BLE001 - surface any DB failure as a status
            return self._refuse(
                question, STATUS_ERROR, f"query failed: {exc}",
                metric=request.metric, request=request, sql=query.sql, params=query.params,
                llm_called=True, cost=record,
            )

        return AskResult(
            question=question,
            status=STATUS_ANSWERED,
            refused=False,
            answer=format_answer(self.catalog, request.metric, result.columns, result.rows, result.truncated),
            metric=result.metric_id,
            request=request,
            sql=result.sql,
            params=result.params,
            columns=result.columns,
            rows=result.rows,
            truncated=result.truncated,
            llm_called=True,
            cost=record,
            catalog_is_example=self.catalog.is_example,
            flags=run_checks(self.catalog, request, self.db_path, self.timeout_s),
        )

    def answer_request(self, raw: Any) -> AskResult:
        """Skip the LLM: run an already-structured request (used by `ask --request`)."""
        try:
            request = validate_request(self.catalog, raw)
        except RequestError as exc:
            return self._refuse("(structured request)", STATUS_INVALID, str(exc))
        unsupported = self._unsupported_result("(structured request)", request.metric, request=request)
        if unsupported is not None:
            return unsupported
        try:
            query = compile_request(self.catalog, request, self.row_cap)
            result = run_compiled(query, self.db_path, self.timeout_s)
        except (RequestError, UnsafeSQLError) as exc:
            return self._refuse("(structured request)", STATUS_INVALID, str(exc))
        return AskResult(
            question="(structured request)",
            status=STATUS_ANSWERED,
            refused=False,
            answer=format_answer(self.catalog, request.metric, result.columns, result.rows, result.truncated),
            metric=result.metric_id,
            request=request,
            sql=result.sql,
            params=result.params,
            columns=result.columns,
            rows=result.rows,
            truncated=result.truncated,
            catalog_is_example=self.catalog.is_example,
            flags=run_checks(self.catalog, request, self.db_path, self.timeout_s),
        )

    def drilldown(self, check_id: str, scope: Any = None, limit: int = DEFAULT_DRILL_LIMIT) -> AskResult:
        """List the order ids that break one check, within an optional scope.

        `scope` is a structured request ({metric, time_range, filters}); with
        none, the whole dataset is covered using the first supported metric.
        No LLM call. Output is capped at `limit` rows.
        """
        try:
            if scope is None:
                first = next((m.id for m in self.catalog.metrics.values() if not m.is_unsupported), None)
                if first is None:
                    raise RequestError("catalog has no supported metric to scope a check against")
                scope = {"metric": first}
            request = validate_request(self.catalog, scope)
            check, ids, truncated = list_flagged_orders(
                self.catalog, check_id, request, self.db_path, limit, self.timeout_s
            )
        except (RequestError, UnsafeSQLError) as exc:
            return self._refuse("(drill-down)", STATUS_INVALID, str(exc))
        except Exception as exc:  # noqa: BLE001 - a failing check query is reported
            return self._refuse("(drill-down)", STATUS_ERROR, f"check {check_id!r} failed: {exc}")
        lines = [f"[{check.severity}] {check.id}: {check.description}", f"{len(ids):,} order id(s) shown" + (" (more exist; raise --limit)" if truncated else "")]
        lines.extend(f"  {i}" for i in ids)
        return AskResult(
            question="(drill-down)",
            status=STATUS_ANSWERED,
            refused=False,
            answer="\n".join(lines),
            metric=request.metric,
            request=request,
            columns=("order_id",),
            rows=[(i,) for i in ids],
            truncated=truncated,
            catalog_is_example=self.catalog.is_example,
        )
