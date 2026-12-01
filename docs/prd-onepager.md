# PRD (one-pager) — skeleton

**Status:** outline only. Fill this in during the learning sessions. Nothing here is a claim about a working product.

## Problem

Business users ask analytics questions in plain language. Ungoverned text-to-SQL can return a *plausible, wrong* number (for example, two different GMVs). We want answers that come only from agreed metric definitions, and an honest "not defined" when the question is outside them.

## Who it is for

Personal learning and a live demo for a Capital One Shopping (agentic analytics) conversation. Not a production service. Not a commercial use of the Olist dataset.

## What "good" looks like (draft — to be finished)

- In-scope questions: the agent selects a defined metric, generates SQL from that definition (not from vibes), and the result matches the gold answer.
- Out-of-scope questions: the agent refuses or flags; it does not invent a metric.
- Ambiguous questions: the agent surfaces the ambiguity (including the GMV dispute, once it is written) instead of quietly picking a side.
- Efficiency: every model call is logged (tokens, estimated $, billed $ if the API returns it, latency). The scoreboard reports **cost per correct answer**, not accuracy alone.
- Trust: a person can open the metric file, the SQL, and the eval case and explain the number in one sitting.

## Success metrics (to fill in)

- Accuracy by category (in_scope / ambiguous / out_of_scope) on a 25–30 question set — *not written yet*
- Cost per correct answer, with and without prompt caching
- Latency (p50 / p95) for a typical question
- Share of in-scope questions that never called a model (deterministic-first path)

## Out of scope for the 10–12 hour slice

- A production warehouse or Snowflake
- A hosted UI
- Server-side web/X search tools
- MCP
- Claiming ML engineering experience

## Open questions

- Exact GMV definition (canceled / unavailable / payments vs item price) — to be adjudicated
- How hard we fail an "ambiguous" eval case
- Whether a multi-agent pipeline beats a single agent on cost per correct
