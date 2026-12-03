"""Request handling for the local web view (no HTTP in here, so it is easy to test).

Everything goes through the existing Agent: the same refusal rules, the same
compiler, the same read-only runner. There is no new SQL path and no freehand
SQL. The only extra work is shaping an AskResult into JSON and HTML.
"""

from __future__ import annotations

import contextvars
import datetime as dt
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from governed_metrics_agent.agent import (
    STATUS_ANSWERED,
    Agent,
    AskResult,
)
from governed_metrics_agent.costs.logger import CostLogger
from governed_metrics_agent.llm.errors import MissingAPIKeyError, ModelBusyError
from governed_metrics_agent.llm.factory import load_models_config
from governed_metrics_agent.metrics.checks import (
    MAX_DRILL_LIMIT,
    SEVERITY_LABELS,
    reconciliation_note,
)
from governed_metrics_agent.metrics.compiler import MetricRequest
from governed_metrics_agent.metrics.loader import REPO_ROOT, Catalog
from governed_metrics_agent.prompt import approx_tokens
from governed_metrics_agent.web import render
from governed_metrics_agent.web.caps import CapExceeded, DemoCaps, LIMIT_MESSAGE

MAX_QUESTION_CHARS = 500
STATUS_NEEDS_KEY = "needs_key"
STATUS_DISABLED = "disabled"  # public demo: no Groq key, or the operator turned the model off
STATUS_LIMITED = "limited"
STATUS_BUSY = "busy"
YEARS = (2016, 2017, 2018)  # Olist order coverage; the picker offers these
REPO_URL = "https://github.com/MattMcGuane/governed-metrics-agent"
PUBLIC_MODELS_PATH = REPO_ROOT / "config" / "models.public.yaml"
PUBLIC_BANNER = (
    "Public demo: read-only; free open model (gpt-oss-120b via Groq) for free-text questions; rate limited"
)
DISABLED_MESSAGE = (
    "live model is disabled on this public demo. "
    "Use a quick pick or the metric picker, which run without a model."
)
BUSY_MESSAGE = "model is busy, try again in a minute"

# Which environment variable(s) hold the key for each provider. Only whether one
# is set is ever checked. The value is never read into a variable, shown or logged.
KEY_ENV = {
    "xai": ("XAI_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "groq": ("GROQ_API_KEY",),
    "fake": (),
}

OFFLINE_LABEL = "Model: none / offline (deterministic path)"


@dataclass(frozen=True)
class ModelStatus:
    live: bool  # a key is set, so free-text questions can reach the model
    label: str
    key_env: str  # the variable to set when there is no key


class PublicDemoDisabled(Exception):
    """Raised instead of calling a model when the server is in public mode."""


class DisabledRouter:
    """A router that cannot call a model, even if an API key is present."""

    def complete(self, *args, **kwargs):  # noqa: ANN002, ANN003
        raise PublicDemoDisabled()


_request_ip: contextvars.ContextVar[str] = contextvars.ContextVar("gma_request_ip", default="")


class CappedRouter:
    """Counts a model call against DemoCaps, then forwards. Deterministic
    paths never call complete(), so they are never counted.

    The client IP is stored in a contextvar so concurrent requests on the
    threaded server cannot overwrite each other.
    """

    def __init__(self, inner: Any, caps: DemoCaps | None) -> None:
        self.inner = inner
        self.caps = caps

    def complete(self, *args, **kwargs):  # noqa: ANN002, ANN003
        if self.caps is not None:
            self.caps.check_and_hit(_request_ip.get())
        return self.inner.complete(*args, **kwargs)


def public_models_path(explicit: Path | None = None) -> Path | None:
    """Role config for public mode: an explicit path, else $MODELS_CONFIG, else models.public.yaml."""
    if explicit is not None:
        return explicit
    env = os.environ.get("MODELS_CONFIG")
    return Path(env) if env else PUBLIC_MODELS_PATH


def model_status(models_config: Path | None = None, *, public: bool = False) -> ModelStatus:
    """Whether the configured router has a key set. The key *value* is never read into a label.

    In public mode the default config is `config/models.public.yaml` (Groq). An
    xAI or OpenAI key in the environment is ignored unless that provider is the
    one named in the public config, so a leftover paid key cannot be spent by
    accident.
    """
    path = public_models_path(models_config) if public else models_config
    fallback_env = "GROQ_API_KEY" if public else "XAI_API_KEY"
    try:
        spec = load_models_config(path).roles["router"]
    except Exception:  # noqa: BLE001 - a broken config must not stop the page loading
        return ModelStatus(False, OFFLINE_LABEL, fallback_env)
    names = KEY_ENV.get(spec.provider, ())
    key_env = names[0] if names else "an API key"
    if names and not any(os.environ.get(n) for n in names):
        return ModelStatus(False, OFFLINE_LABEL, key_env)
    return ModelStatus(True, f"Model: {spec.model} ({spec.provider})", key_env)


def request_to_json(req: MetricRequest | None) -> dict[str, Any] | None:
    """The request in the shape validate_request accepts (used for flag drill-down)."""
    if req is None:
        return None
    out: dict[str, Any] = {"metric": req.metric, "dimensions": list(req.dimensions)}
    if req.time_range is not None:
        tr = req.time_range
        out["time_range"] = {
            "start": tr.start.isoformat() if tr.start else None,
            "end": tr.end.isoformat() if tr.end else None,
            "grain": tr.grain,
        }
    out["filters"] = [{"dimension": f.dimension, "op": f.op, "value": f.value} for f in req.filters]
    return out


def _cell(value: Any, grain: str | None = None) -> Any:
    if isinstance(value, (dt.datetime, dt.date)):
        d = value.date() if isinstance(value, dt.datetime) else value
        return d.strftime("%Y-%m") if grain == "month" else d.isoformat()
    if isinstance(value, bool) or value is None or isinstance(value, (int, float, str)):
        return value
    return str(value)


def _column_label(name: str, metric_label: str) -> str:
    if name == "value":
        return metric_label
    if name == "period":
        return "Month"
    return name.replace("_", " ").capitalize()


class App:
    def __init__(
        self,
        catalog: Catalog,
        db_path: Path | str,
        router: Any,
        *,
        logger: CostLogger | None = None,
        models_config: Path | None = None,
        public: bool = False,
        caps: DemoCaps | None = None,
        client_ip: str = "",
    ) -> None:
        self.catalog = catalog
        self.models_config = public_models_path(models_config) if public else models_config
        self.public = public
        self.caps = caps
        self.client_ip = client_ip  # default; ask(..., client_ip=) overrides per request
        if public and not model_status(self.models_config, public=True).live:
            # No Groq (or configured) key: stay on the deterministic path.
            # A paid key for a *different* provider is not used.
            router = DisabledRouter()
            logger = None
        self.logger = logger
        self.agent = Agent(catalog, db_path, router=CappedRouter(router, caps) if caps else router, logger=logger)
        self.prefix_tokens = approx_tokens(self.agent.system_prompt)

    # ---- status -----------------------------------------------------------

    def status(self) -> dict[str, Any]:
        ms = model_status(self.models_config, public=self.public)
        metrics = []
        for m in self.catalog.metrics.values():
            metrics.append(
                {
                    "id": m.id,
                    "label": m.label,
                    "supported": not m.is_unsupported,
                    "dimensions": sorted(m.dimensions),
                }
            )
        spent = sum(r.estimated_usd for r in self.logger.records) if self.logger else 0.0
        calls = len(self.logger.records) if self.logger else 0
        return {
            "model": {"live": ms.live, "label": ms.label, "key_env": ms.key_env},
            "session": {"model_calls": calls, "estimated_usd": spent},
            "catalog": {"source": Path(self.catalog.source).name, "is_example": self.catalog.is_example},
            "metrics": metrics,
            "years": list(YEARS),
            "public": self.public,
            "banner": PUBLIC_BANNER if self.public else None,
            "repo": REPO_URL if self.public else None,
            "prompt_tokens_approx": self.prefix_tokens,
        }

    # ---- ask --------------------------------------------------------------

    def ask(self, payload: Any, *, client_ip: str = "") -> dict[str, Any]:
        """payload: {"question": str} (free text) or {"request": {...}} (structured).

        Structured requests never touch the model or the caps. Free-text that
        matches a refusal or clarification also never counts.
        """
        if not isinstance(payload, dict) or ("question" in payload) == ("request" in payload):
            return self._finish(self._error("Send either a question or a structured request."), "question")
        if "request" in payload:
            result = self.agent.answer_request(payload["request"])
            return self._finish(result, "request")
        question = payload["question"]
        if not isinstance(question, str):
            return self._finish(self._error("The question must be text."), "question")
        question = question.strip()[:MAX_QUESTION_CHARS]
        token = _request_ip.set(client_ip or self.client_ip)
        try:
            result = self.agent.ask(question)
        except CapExceeded:
            result = AskResult(
                question=question,
                status=STATUS_LIMITED,
                refused=False,
                answer=LIMIT_MESSAGE,
                reason=LIMIT_MESSAGE,
                catalog_is_example=self.catalog.is_example,
            )
        except ModelBusyError:
            result = AskResult(
                question=question,
                status=STATUS_BUSY,
                refused=False,
                answer=BUSY_MESSAGE,
                reason=BUSY_MESSAGE,
                catalog_is_example=self.catalog.is_example,
            )
        except PublicDemoDisabled:
            result = AskResult(
                question=question,
                status=STATUS_DISABLED,
                refused=False,
                answer=DISABLED_MESSAGE,
                reason=DISABLED_MESSAGE,
                catalog_is_example=self.catalog.is_example,
            )
        except MissingAPIKeyError:
            ms = model_status(self.models_config, public=self.public)
            result = AskResult(
                question=question,
                status=STATUS_NEEDS_KEY,
                refused=False,
                answer=(
                    f"This question needs the model, and {ms.key_env} is not set. "
                    f"Set {ms.key_env} and restart, or use a quick pick or the metric picker, "
                    "which run without a model."
                ),
                reason=None,
                catalog_is_example=self.catalog.is_example,
            )
        except Exception as exc:  # noqa: BLE001 - never show provider internals, only the error type
            result = self._error(f"The model call failed ({type(exc).__name__}). Nothing was run.", question)
        finally:
            _request_ip.reset(token)
        return self._finish(result, "question")

    def _error(self, message: str, question: str = "") -> AskResult:
        return AskResult(
            question=question,
            status="error",
            refused=True,
            answer=message,
            reason=message,
            catalog_is_example=self.catalog.is_example,
        )

    def describe_request(self, req: MetricRequest | None) -> str:
        """Plain words for a structured request, e.g. "Final sales by month, 2017"."""
        if req is None:
            return "metric picker"
        text = self.catalog.metrics[req.metric].label
        tr = req.time_range
        dims = [d.replace("_", " ") for d in req.dimensions]
        if tr and tr.grain:
            dims.insert(0, tr.grain)
        if dims:
            text += " by " + " and ".join(dims)
        if tr and tr.start and tr.end:
            if tr.start.month == 1 and tr.start.day == 1 and tr.end == tr.start.replace(year=tr.start.year + 1):
                text += f", {tr.start.year}"
            else:
                text += f", {tr.start.isoformat()} to {tr.end.isoformat()} (end excluded)"
        return text

    def _finish(self, result: AskResult, source: str) -> dict[str, Any]:
        body = self.result_to_dict(result, source)
        if source == "request" and result.request is not None:
            body["question"] = self.describe_request(result.request)
        body["html"] = render.render_result(body)
        return body

    def result_to_dict(self, result: AskResult, source: str) -> dict[str, Any]:
        """Key order is the page order: answer, definition, query, flags, then the rest."""
        metric = self.catalog.metrics.get(result.metric) if result.metric else None
        label = metric.label if metric else ""
        grain = result.request.time_range.grain if result.request and result.request.time_range else None

        answer: dict[str, Any] = {"kind": "message", "text": result.answer}
        if result.status == STATUS_ANSWERED:
            if not result.rows:
                answer = {"kind": "empty", "text": result.answer}
            elif len(result.columns) == 1 and len(result.rows) == 1:
                answer = {
                    "kind": "number",
                    "label": label,
                    "value": _cell(result.rows[0][0]),
                    "unit": "orders",
                    "text": result.answer,
                }
            else:
                answer = {
                    "kind": "table",
                    "label": label,
                    "columns": [_column_label(c, label) for c in result.columns],
                    "rows": [[_cell(v, grain if c == "period" else None) for v, c in zip(r, result.columns)] for r in result.rows],
                    "truncated": result.truncated,
                    "text": result.answer,
                }
        elif result.reason:
            answer["text"] = result.reason

        definition = None
        if metric is not None:
            definition = {
                "metric": metric.id,
                "label": metric.label,
                "description": " ".join(metric.description.split()),
                "owner": metric.owner,
                "counts": metric.expression,
                "filters": list(metric.filters),
                "unsupported_reason": metric.unsupported_reason if metric.is_unsupported else None,
            }

        query = None
        if result.sql:
            query = {"sql": result.sql, "params": [_cell(p) for p in result.params]}

        clarify = None
        if result.options:
            clarify = {
                "question": result.clarify_question or "",
                "options": [
                    {"metric": o, "label": self.catalog.metrics[o].label, "description": " ".join(self.catalog.metrics[o].description.split())}
                    for o in result.options
                    if o in self.catalog.metrics
                ],
            }

        flags = []
        report = result.flags
        for f in (*report.critical, *report.warnings):
            is_recon = f.kind == "reconciliation"
            flags.append(
                {
                    "severity": f.severity,
                    "label": SEVERITY_LABELS.get(f.severity, f.severity.upper()),
                    "check_id": f.check_id,
                    "count": None if (is_recon or f.error) else f.count,
                    "message": f.message + (reconciliation_note(report, f) if is_recon else ""),
                    "error": bool(f.error),
                    "drilldown": f.kind == "check" and not f.error,
                }
            )

        return {
            "status": result.status,
            "question": result.question,
            "source": source,
            "answer": answer,
            "definition": definition,
            "query": query,
            "clarify": clarify,
            "flags": flags,
            "flags_note": report.reconciliation_skipped,
            "request": request_to_json(result.request) if result.status == STATUS_ANSWERED else None,
            "model": self._model_info(result, source),
            "catalog_is_example": result.catalog_is_example,
        }

    @staticmethod
    def _model_info(result: AskResult, source: str) -> dict[str, Any]:
        c = result.cost
        if c is not None:
            return {
                "called": True,
                "model": c.model,
                "input_tokens": c.input_tokens,
                "cached_input_tokens": c.cached_input_tokens,
                "output_tokens": c.output_tokens,
                "estimated_usd": c.estimated_usd,
                "latency_ms": round(c.latency_ms),
            }
        if source == "request":
            why = "structured request"
        elif result.status == STATUS_NEEDS_KEY:
            why = "no key set"
        elif result.status == STATUS_DISABLED:
            why = "live model is disabled on this public demo"
        elif result.status == STATUS_LIMITED:
            why = LIMIT_MESSAGE
        elif result.status == STATUS_BUSY:
            why = BUSY_MESSAGE
        elif result.status == "refused":
            why = "matched a refusal rule"
        elif result.status == "clarify":
            why = "matched an ambiguous term"
        else:
            why = "deterministic path"
        return {"called": False, "why": why}

    # ---- flag drill-down -------------------------------------------------

    def flags(self, payload: Any) -> dict[str, Any]:
        """Order ids behind one data check, scoped to the answered request (cap 1000)."""
        if not isinstance(payload, dict) or not isinstance(payload.get("check"), str):
            return {"status": "invalid", "message": "Send a check id and the request it came from.", "ids": [], "truncated": False}
        result = self.agent.drilldown(payload["check"], payload.get("request"), MAX_DRILL_LIMIT)
        ids = [r[0] for r in result.rows] if result.status == STATUS_ANSWERED else []
        return {
            "status": result.status,
            "check": payload["check"],
            "ids": ids,
            "truncated": result.truncated,
            "limit": MAX_DRILL_LIMIT,
            "message": None if result.status == STATUS_ANSWERED else (result.reason or result.answer),
        }
