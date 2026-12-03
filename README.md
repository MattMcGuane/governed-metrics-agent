# governed-metrics-agent

A personal learning and interview-demo project: a **governed analytics agent** that should answer business questions only through defined metrics (and refuse or flag anything outside them), with token / cost / latency logging.

**Status (2026-12-02): a working prototype, tested with fakes only.** A question goes to a router model that returns a *structured metric request* (never SQL); a deterministic compiler builds DuckDB SQL from the metrics catalog; the query runs read-only; deterministic data checks add flags to the answer. Matthew's sales ruling (`total`, `final`, `cancelled`, `open` sales; `returned_sales` defined but unsupported) and the five data checks are in `metrics/metrics.yaml`. **Nothing has been run against a live LLM** (no API key has been set on the build box); the real eval set is not written yet.

## Architecture, front to back

**Where the definitions live:** `metrics/metrics.yaml`. It is the only place business rules are stored: the metrics (what is counted and how), the `ambiguous_terms` (words like "sales" that need a clarifying question), the `refusals` (optional), and the `checks` (data-quality rules). Code never contains a metric definition. Model choice lives in `config/models.yaml`; prices in `config/prices.yaml`.

**What happens to a question** (`python -m governed_metrics_agent.ask "..."`):

1. `ask.py` loads the catalog (`metrics/metrics.yaml`, else the example) via `metrics/loader.py`, which rejects unknown keys and unsafe SQL fragments.
2. `agent.py` runs deterministic pre-checks, with no LLM call: refusal patterns, then ambiguous terms (bare "sales" gets a clarifying question; "total sales last month" does not).
3. `prompt.py` builds the prompt: instructions, catalog, and rules first (identical every time, so it can be cached), the question last.
4. The `router` role from `config/models.yaml` (via `llm/`) returns JSON: a metric request, a refusal, or a clarification. `costs/` logs tokens, latency, and dollars.
5. `metrics/compiler.py` validates the JSON against the catalog (unknown metric, dimension, or key is rejected) and compiles parameterised SQL from the YAML definition. The model never writes SQL.
6. `metrics/runner.py` runs it: read-only connection, single SELECT only, row cap, timeout. An unsupported metric is answered with its reason and runs nothing.
7. `metrics/checks.py` runs after the model call, in code: each catalog check, limited to the question's time range and filters, plus the reconciliation invariant (final + cancelled + open must equal total). The answer prints first. After it, a `Data flags for this period:` section lists CRITICAL_FINANCIAL flags first (each labelled `CRITICAL_FINANCIAL`), then `WARNING` lines. Checks with nothing to report print nothing. `ask --flags list` lists check IDs; `ask --flags <check_id>` lists the affected order ids.

**Files:** `data/olist/` (committed parquet; CC BY-NC-SA 4.0), `metrics/` (the YAML), `src/governed_metrics_agent/{agent,prompt,ask}.py` (flow), `.../metrics/` (loader, guard, compiler, runner, checks), `.../llm/` (providers), `.../costs/` (prices and logging), `evals/` (harness), `tests/` (all mocked or synthetic; real-data counts run only if the Olist DuckDB exists), `docs/decision-log.md` (why).

## What is in this repo

- `scripts/load_data.py` — load the Olist CSVs into a local DuckDB file
- `src/governed_metrics_agent/llm/` — a small provider interface, implementations for xAI (default), OpenAI, Anthropic, and Gemini, plus a `FakeProvider` for tests. Swap vendors in `config/models.yaml`.
- `src/governed_metrics_agent/costs/` — price table + call logger + cost-per-correct helper
- `metrics/metrics.example.yaml` — the catalog schema with one EXAMPLE metric and EXAMPLE refusal rules; the CLI prefers `metrics/metrics.yaml` when present.
- `src/governed_metrics_agent/metrics/` — strict catalog loader, SQL guard, deterministic compiler, read-only runner, data checks
- `src/governed_metrics_agent/agent.py`, `prompt.py`, `ask.py` — the agent (router role from `config/models.yaml`), a cache-friendly prompt, and the CLI
- `evals/` — harness skeleton and three EXAMPLE questions only
- `metrics/metrics.yaml` — Matthew's catalog: metrics, ambiguous terms, data checks (`metrics.example.yaml` stays as the labelled schema example)
- `docs/` — decision log and one-page PRD skeletons

The raw Olist CSVs and the DuckDB file are **not** in git. See `data/README.md` and `data/ATTRIBUTION.md`.

## License (code vs data)

- **Code** in this repository is MIT (see `LICENSE`).
- **Olist data** is [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/): non-commercial use, attribution required, share-alike. Do not use the data commercially.

## Quickstart

```bash
git clone https://github.com/MattMcGuane/governed-metrics-agent.git
cd governed-metrics-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
# The first ask (or pytest) builds data/olist.duckdb from the committed parquet files.
python -m governed_metrics_agent.ask --request '{"metric":"final_sales"}'
```

The six Olist tables in `data/olist/*.parquet` are in the repo (~17 MB). They are **CC BY-NC-SA 4.0, non-commercial only** — see `data/ATTRIBUTION.md`. The built DuckDB file is gitignored; `scripts/load_data.py` rebuilds it, or it is created automatically on first use. `$OLIST_DB` overrides the path if you already have a database.

On this project box you can also use the existing venv:

```bash
source /workspace/forge/venv/bin/activate
pip install -e ".[dev]"
pytest -q
```

You can also run the example harness against a **toy** (non-LLM) agent. That only proves the scoreboard prints; it is not an evaluation of a real agent:

```bash
python -m evals.harness --cases evals/examples.jsonl
```

## Ask a question

```bash
# no key needed: run a structured request straight through the compiler
python -m governed_metrics_agent.ask --request '{"metric":"final_sales","time_range":{"start":"2018-01-01","end":"2019-01-01"}}'
# list data-check IDs, or list the order ids that break one check
python -m governed_metrics_agent.ask --flags list
python -m governed_metrics_agent.ask --flags delivered_without_payment
# check that every metric and data check compiles against the database
python -m governed_metrics_agent.ask --check
# with a key for the router provider (default XAI_API_KEY), plain English:
python -m governed_metrics_agent.ask "How many final sales were there in 2018?"
```

The answer always comes first. Data flags, if any, follow it:

```
Final sales: 52,783

Data flags for this period:
CRITICAL_FINANCIAL: 479 orders: canceled or unavailable but a payment is on record; check if we have reimbursed the customer in other data sets (the data cannot show whether the customer was charged or the payment was only authorized). [canceled_or_unavailable_with_payment]
WARNING: 6 orders: delivered but the delivery date is missing. [delivered_without_delivery_date]
WARNING: 1 order: canceled but a delivery date is on record. [canceled_with_delivery_date]
WARNING: 119 orders: payment amount does not match order cost (vouchers and installments can cause this). [payment_does_not_match_order_cost]
```

(`52,783` / the 2018 flag counts above are from the real Olist file via `--request`, no LLM. Counts change with the time range; a period with nothing to report prints only the answer.)

The CLI prints the catalog it used (and warns when that is the EXAMPLE), the metric, the exact SQL and parameters, and token / dollar / latency for the model call. Cost lines append to `logs/calls.jsonl` (gitignored). The database defaults to `$OLIST_DB` if set, otherwise `data/olist.duckdb`, which is built from `data/olist/*.parquet` the first time it is missing. A match on a catalog refusal `pattern` is refused before any model call.

**How the design works:** the model only ever chooses `{metric, dimensions[], time_range{start,end,grain}, filters[]}` from the catalog, or `{refuse: true, reason}`, or `{clarify: true, question, options[]}`. Unknown names, extra keys, or malformed JSON are refused (fail closed). SQL comes only from the YAML definitions plus bound parameters, runs on a read-only connection with external access disabled, as a single SELECT, with a row cap and a timeout. See `docs/decision-log.md` for the tradeoffs.

### Catalog schema (`metrics/metrics.yaml`)

```yaml
version: 1
metrics:
  <metric_id>:                # [a-z][a-z0-9_]*
    label: str
    description: str
    owner: str
    expression: str           # SQL aggregate over the aliases in `from` (omit when unsupported)
    from: str                 # tables + joins (aliases: orders o, order_items oi, order_payments p, customers c, products pr)
    filters: [str]            # predicates always applied (optional)
    time_column: str|null     # used by time_range (optional)
    dimensions: {name: sql}   # allowed group-by / filter names (optional)
    status: active|unsupported  # optional, default active
    unsupported_reason: str   # required when status is unsupported
refusals:                     # optional
  - topic: str
    reason: str
    pattern: str              # optional regex; a match refuses without an LLM call
ambiguous_terms:              # optional; a bare term with no metric label asks a clarification, no LLM call
  - term: str                 # e.g. sales; add a second entry for a synonym such as revenue
    question: str
    options: [metric id]      # at least two ids from this catalog
checks:                       # optional; data-quality rules run in code after the answer
  - id: str                   # [a-z][a-z0-9_]*, unique
    description: str          # plain language, shown to the user; "this should never happen"
    severity: critical|warning   # listed after the answer; CRITICAL first, then WARNING
    applies_to: all | [metric id]
    orders_sql: str           # a SELECT returning order_id for every violating order (alias orders as o)
    unit: str                 # optional note, default "orders"
```

The model may also return `{clarify: true, question, options[]}` or select an unsupported metric. An unsupported metric is answered as `defined but this dataset has no data for it: <reason>` and never runs SQL. CLI exit codes: 0 answered or unsupported, 4 clarification, 3 refused/invalid, 2 catalog or missing key.

Matthew's ruling lives in `metrics/metrics.yaml`, including the `ambiguous_terms` list and the unsupported `returned_sales` metric. The schema fragments the tests use are in `tests/fixtures/`.

Unknown keys are errors. Checks are scoped to the question's time range and filters (the metric's own baked-in filters are not applied, so a check can see orders the metric excluded) and are never given to the model. Mind join fan-out: aggregate at the order grain (`COUNT(DISTINCT o.order_id)`) or pre-aggregate inside `from`; the compiler does not rewrite joins.

## xAI / Grok (live calls)

Live model calls need an API key from a **separate xAI API account**, not a Grok consumer login or an X password. This box has not run a live call; tests use mocked clients only.

1. Create an account at [console.x.ai](https://console.x.ai)
2. Load credits
3. Create a key on the [API Keys](https://console.x.ai) page
4. Export it in your shell (do not commit it):

```bash
export XAI_API_KEY="..."
# or copy .env.example to .env and keep .env gitignored
```

Recommended default pairing, checked 2026-12-01 against [docs.x.ai](https://docs.x.ai/developers/models):

- Router / refusals: `grok-4.3` with `reasoning_effort="none"`
- SQL writer: `grok-4.7`

Base URL: `https://api.x.ai/v1`. The default provider uses the official OpenAI-compatible client and the Responses API. See `config/prices.yaml` for the price table and date checked.

## Swap providers

Providers are interchangeable by config alone. The call site uses a role name (`router`, `sql_writer`); it does not import a vendor class. Edit `config/models.yaml` (or point `MODELS_CONFIG` at another file):

```yaml
roles:
  router:
    provider: openai          # xai | openai | anthropic | gemini | fake
    model: gpt-6-luna
  sql_writer:
    provider: anthropic
    model: claude-sonnet-5-5
```

Then, in code:

```python
from governed_metrics_agent.llm import bind_role

router = bind_role("router")          # reads config/models.yaml
result = router.complete(messages)    # model and reasoning_effort come from the role
```

Env vars (read from the environment only; never commit a real key):

| Provider | Env var |
| --- | --- |
| xAI (default) | `XAI_API_KEY` |
| OpenAI | `OPENAI_API_KEY` |
| Anthropic | `ANTHROPIC_API_KEY` |
| Gemini | `GEMINI_API_KEY` (`GOOGLE_API_KEY` is also accepted) |
| Fake | none (tests / offline) |

Install optional SDKs only for the vendors you use:

```bash
pip install 'governed-metrics-agent[anthropic]'   # official anthropic SDK
pip install 'governed-metrics-agent[gemini]'      # official google-genai SDK
pip install 'governed-metrics-agent[all]'
```

The OpenAI Python SDK is already a core dependency because the default xAI provider uses the OpenAI-compatible client. Caching semantics are not identical across vendors (see `docs/decision-log.md`). Prices and the cheapest-model comparison were checked 2026-12-01; see `config/prices.yaml`.

## What is deliberately not here

The real metrics YAML (GMV, AOV, conversion, and the adjudicated GMV dispute), the real refusal rules, and the real 10–30 question eval set are left for hands-on work — they are the part worth learning by writing, not by reading a finished file.
