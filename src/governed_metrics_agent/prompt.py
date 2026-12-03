"""Prompt construction with a STABLE prefix for prompt caching.

Everything that does not change between questions (instructions, output
format, the catalog, the refusal rules) comes first and is byte-identical
across calls. The question is the only thing after it. Providers that cache
by prefix (xAI, OpenAI, Anthropic, Gemini implicit caching) can then reuse
the prefix. Do not put timestamps, request ids, or the question in the
system message.
"""

from __future__ import annotations

import hashlib

from governed_metrics_agent.metrics.compiler import GRAINS, MAX_DIMENSIONS, MAX_FILTERS, OPS
from governed_metrics_agent.metrics.loader import Catalog

INSTRUCTIONS = """\
You are the metric router for a governed analytics agent. You NEVER write SQL.
Pick exactly one metric from the CATALOG below and describe the request, or refuse.
Reply with ONE JSON object and nothing else (no prose, no code fences).

Answer format:
{"metric": "<metric id>",
 "dimensions": ["<dimension name>", ...],
 "time_range": {"start": "YYYY-MM-DD" or null, "end": "YYYY-MM-DD" or null, "grain": "<grain>" or null} or null,
 "filters": [{"dimension": "<dimension name>", "op": "<op>", "value": <string|number|bool, or a list for in/not_in>}]}

Refusal format:
{"refuse": true, "reason": "<one short sentence>"}

Clarification format (when the question uses an ambiguous term and does not name a metric):
{"clarify": true, "question": "<one question to the user>", "options": ["<metric id>", ...]}

Rules:
- Use only metric ids and dimension names that appear in the CATALOG, and only dimensions listed under the chosen metric.
- Dimensions group the result; filters restrict it. At most @MAX_DIMS@ dimensions and @MAX_FILTERS@ filters.
- time_range.end is EXCLUSIVE. "in 2017" is start 2017-01-01, end 2018-01-01. Use grain only when the question asks for a trend or a per-period breakdown.
- grain is one of: @GRAINS@. op is one of: @OPS@.
- Dates must be explicit in the question. If a date is relative to today ("last month", "yesterday"), refuse and say so.
- If no catalog metric answers the question, or the question matches a REFUSAL RULE, refuse. Do not approximate with a different metric.
- If the question uses an AMBIGUOUS TERM and does not already name one of that term's option metrics (by id or label, e.g. "total sales"), you MUST clarify. Do not guess a metric. options must be metric ids from that term's list.
- If the question is about an unsupported metric, select that metric id. Do not invent a substitute. The agent will explain why it cannot be computed.
- Do not output any key other than those shown above.
"""


def render_system_prompt(catalog: Catalog) -> str:
    lines = [
        INSTRUCTIONS.replace("@MAX_DIMS@", str(MAX_DIMENSIONS))
        .replace("@MAX_FILTERS@", str(MAX_FILTERS))
        .replace("@GRAINS@", ", ".join(GRAINS))
        .replace("@OPS@", ", ".join(OPS))
        .rstrip(),
        "",
        "CATALOG",
    ]
    if catalog.is_example:
        lines.append("(This is an EXAMPLE catalog, not an approved metric definition.)")
    for m in catalog.metrics.values():  # YAML order, deterministic
        lines.append(f"- id: {m.id}")
        lines.append(f"  label: {m.label}")
        lines.append(f"  description: {m.description}")
        lines.append(f"  dimensions: {', '.join(m.dimensions) or '(none)'}")
        flags = []
        if m.time_column:
            flags.append("time_range supported")
        if m.is_unsupported:
            flags.append(f"UNSUPPORTED: {m.unsupported_reason}")
        if flags:
            lines.append("  " + "; ".join(flags))
    lines.append("")
    lines.append("AMBIGUOUS TERMS")
    if catalog.ambiguous_terms:
        for term in catalog.ambiguous_terms:
            opts = ", ".join(term.options)
            lines.append(f"- term {term.term!r}: {term.question} (options: {opts})")
    else:
        lines.append("(none defined)")
    lines.append("")
    lines.append("REFUSAL RULES")
    if catalog.refusals:
        for r in catalog.refusals:
            lines.append(f"- {r.topic}: {r.reason}")
    else:
        lines.append("(none defined)")
    return "\n".join(lines) + "\n"


def render_user_message(question: str) -> str:
    return f"Question: {question.strip()}"


def prefix_fingerprint(system_prompt: str) -> str:
    """Short stable id, used as prompt_cache_key so identical prefixes share a cache."""
    return "gma-" + hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:16]


def approx_tokens(text: str) -> int:
    """Rough token count (characters / 4). Not a billing tokenizer and not a claim."""
    return 0 if not text else max(1, len(text) // 4)
