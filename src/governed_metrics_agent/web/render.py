"""Turn a result dict (see App.result_to_dict) into an HTML fragment.

Page order is fixed: the answer, then the metric definition, then the SQL
(collapsed), then the data flags last. Every value is escaped.
"""

from __future__ import annotations

import json
from html import escape
from typing import Any

# state -> (badge text, css class). Plain wording.
STATES = {
    "answered": ("Answer", "answered"),
    "refused": ("Not available", "refused"),
    "clarify": ("Which one do you mean?", "clarify"),
    "unsupported": ("Not in this dataset", "unsupported"),
    "invalid": ("Couldn't answer", "failed"),
    "error": ("Couldn't answer", "failed"),
    "needs_key": ("Needs a model key", "needs-key"),
    "disabled": ("Live model is disabled", "disabled"),
    "limited": ("Free model limit reached", "limited"),
    "busy": ("Model is busy", "busy"),
}


def e(value: Any) -> str:
    return escape("" if value is None else str(value), quote=True)


def fmt_number(v: Any) -> str:
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        return f"{v:,.2f}"
    return "" if v is None else str(v)


def orders(n: int) -> str:
    return f"{n:,} order" if n == 1 else f"{n:,} orders"


def _model_line(model: dict[str, Any]) -> str:
    if not model.get("called"):
        return f'<span class="model-line">No model call ({e(model.get("why"))})</span>'
    parts = [
        e(model["model"]),
        f'{model["input_tokens"]:,} tokens in',
        f'{model["cached_input_tokens"]:,} cached',
        f'{model["output_tokens"]:,} out',
        f'est. ${model["estimated_usd"]:.6f}',
        f'{model["latency_ms"]:,} ms',
    ]
    return f'<span class="model-line">Model call: {" · ".join(parts)}</span>'


def _answer(body: dict[str, Any]) -> str:
    a = body["answer"]
    state = STATES.get(body["status"], STATES["error"])
    badge = f'<span class="badge badge-{state[1]}">{e(state[0])}</span>'
    kind = a["kind"]
    if kind == "number":
        inner = (
            f'<div class="headline"><span class="num">{e(fmt_number(a["value"]))}</span>'
            f'<span class="unit">{e(a["unit"])}</span></div>'
            f'<div class="metric-name">{e(a["label"])}</div>'
        )
    elif kind == "table":
        vals = [r[-1] for r in a["rows"] if isinstance(r[-1], (int, float))]
        top = max(vals) if vals else 0
        head = "".join(f"<th>{e(c)}</th>" for c in a["columns"])
        rows = []
        for r in a["rows"]:
            cells = "".join(
                f'<td class="num">{e(fmt_number(v))}</td>' if isinstance(v, (int, float)) else f"<td>{e(v)}</td>"
                for v in r
            )
            bar = ""
            if top and isinstance(r[-1], (int, float)):
                bar = f'<td class="barcell"><span class="bar" style="width:{max(1, round(100 * r[-1] / top))}%"></span></td>'
            rows.append(f"<tr>{cells}{bar}</tr>")
        cap = ""
        if a.get("truncated"):
            cap = '<p class="note">The result hit the row cap, so some rows are not shown.</p>'
        inner = (
            f'<div class="metric-name">{e(a["label"])} <span class="unit">(order counts)</span></div>'
            f'<table class="result-table"><thead><tr>{head}<th></th></tr></thead><tbody>{"".join(rows)}</tbody></table>{cap}'
        )
    else:
        text = a["text"]
        if body["status"] == "refused" and text.startswith("Not available: "):
            text = text[len("Not available: "):]  # the badge already says it
            text = text[:1].upper() + text[1:]
        inner = f'<p class="message">{e(text)}</p>'
    clar = ""
    if body.get("clarify"):
        buttons = "".join(
            f'<button type="button" class="option" data-metric="{e(o["metric"])}">'
            f'<strong>{e(o["label"])}</strong><span>{e(o["description"])}</span></button>'
            for o in body["clarify"]["options"]
        )
        clar = f'<div class="options">{buttons}</div>'
    return f'<div id="answer" class="block answer">{badge}{inner}{clar}</div>'


def _definition(body: dict[str, Any]) -> str:
    d = body.get("definition")
    if not d:
        return ""
    filters = "".join(f"<li><code>{e(f)}</code></li>" for f in d["filters"]) or "<li>none</li>"
    reason = f'<p class="note">{e(d["unsupported_reason"])}</p>' if d.get("unsupported_reason") else ""
    return (
        '<div id="definition" class="block definition"><h3>Definition used</h3>'
        f'<p><strong>{e(d["label"])}</strong>: {e(d["description"])}</p>{reason}'
        f'<dl><dt>Counts</dt><dd><code>{e(d["counts"])}</code></dd>'
        f'<dt>Only orders where</dt><dd><ul>{filters}</ul></dd>'
        f'<dt>Owner</dt><dd>{e(d["owner"])}</dd></dl></div>'
    )


def _query(body: dict[str, Any]) -> str:
    q = body.get("query")
    if not q:
        return ""
    params = json.dumps(q["params"])
    return (
        '<details id="sql" class="block sql"><summary>SQL and parameters</summary>'
        f'<pre>{e(q["sql"])}</pre><p class="params">Parameters: <code>{e(params)}</code></p></details>'
    )


def _flags(body: dict[str, Any]) -> str:
    flags = body.get("flags") or []
    note = body.get("flags_note")
    if not flags and not note:
        return ""
    request = e(json.dumps(body.get("request")))
    items = []
    for f in flags:
        sev = e(f["severity"])
        chip = f'<span class="chip sev-{sev}">{e(f["label"])}</span>'
        cid = f'<code class="check-id">{e(f["check_id"])}</code>'
        count = f'<strong class="count">{e(orders(f["count"]))}</strong>' if f["count"] is not None else ""
        text = f'<span class="flag-text">{e(f["message"])}</span>'
        if f["drilldown"]:
            items.append(
                f'<details class="flag sev-{sev}" data-check="{e(f["check_id"])}" data-count="{e(f["count"])}">'
                f'<summary>{chip}{cid}{count}{text}</summary><div class="drill"></div></details>'
            )
        else:
            items.append(f'<div class="flag sev-{sev}"><div class="flag-row">{chip}{cid}{count}{text}</div></div>')
    skipped = f'<p class="note">{e(note)}</p>' if note else ""
    return (
        f'<div id="flags" class="block flags" data-request="{request}"><h3>Data flags for this period</h3>'
        f'{"".join(items)}{skipped}</div>'
    )


def render_result(body: dict[str, Any]) -> str:
    state = STATES.get(body["status"], STATES["error"])[1]
    who = "Structured request" if body.get("source") == "request" else "You asked"
    asked = body.get("question") or ""
    if body.get("source") == "request" and asked.startswith("("):
        asked = "metric picker"
    head = (
        f'<div class="result-head"><span class="asked">{who}: <q>{e(asked)}</q></span>'
        f'{_model_line(body["model"])}</div>'
    )
    example = '<p class="note">Example catalog in use, not Matthew\'s ruled definitions.</p>' if body.get("catalog_is_example") else ""
    return (
        f'<section class="result state-{state}" data-status="{e(body["status"])}">'
        f'{head}{_answer(body)}{_definition(body)}{_query(body)}{_flags(body)}{example}</section>'
    )
