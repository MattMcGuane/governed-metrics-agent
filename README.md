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

**The web view** (`python -m governed_metrics_agent.web`, same pipeline, steps 1 to 7): `web/server.py` is a standard-library HTTP server bound to 127.0.0.1. `web/app.py` hands each question to the same `Agent` (free text, or a structured request from a quick pick, the metric picker, or a clarification option) and turns the result into JSON. `web/render.py` turns that into the page fragment in a fixed order: the answer, the metric definition used, the SQL and parameters (collapsed), then the data flags last. `web/static/` is the page, its stylesheet, and a small script. It adds no SQL path: the flag drill-down calls the same `Agent.drilldown` as `ask --flags` (order ids capped at 1,000; the page lists 20 and offers "Show all" and "Copy all"). Refusals, clarifications, and unsupported metrics each get their own style and carry no flags.

**Files:** `data/olist/` (committed parquet; CC BY-NC-SA 4.0), `metrics/` (the YAML), `src/governed_metrics_agent/{agent,prompt,ask}.py` (flow), `.../web/` (local web page), `.../metrics/` (loader, guard, compiler, runner, checks), `.../llm/` (providers), `.../costs/` (prices and logging), `evals/` (harness), `tests/` (all mocked or synthetic; real-data counts run only if the Olist DuckDB exists), `docs/decision-log.md` (why).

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

See [`docs/erd.md`](docs/erd.md) for the data model (ERD).

## Quickstart

```bash
git clone https://github.com/MattMcGuane/governed-metrics-agent.git
cd governed-metrics-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
# The first ask (or pytest) builds data/olist.duckdb from the committed parquet files.
python -m governed_metrics_agent.ask --request '{"metric":"final_sales"}'
# or the one-page web view (no key needed for the quick picks):
python -m governed_metrics_agent.web        # then open http://127.0.0.1:8765/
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

## Web view

```bash
python -m governed_metrics_agent.web              # http://127.0.0.1:8765/
python -m governed_metrics_agent.web --port 9000  # another port
```

![The web view answering "Final sales by month in 2017", with the data flags last](docs/web-demo.png)

One page, standard library only (no new dependency). It listens on 127.0.0.1 and nothing else: there is no host option, and requests with a foreign Host header are refused. It is read-only and uses the same agent, compiler, and read-only DuckDB connection as the command line. There is no freehand SQL.

- **Ask** in a box, use a quick pick, or use the metric picker (metric, group by month / order status / customer state, year). Order counts, not currency.
- **Each answer** shows the number or table first, then the metric definition used, then the SQL and parameters (collapsed), then the data flags last. `CRITICAL_FINANCIAL` is red and `WARNING` is amber; each flag shows its check id and count. Click a flag to see the affected order ids (the first 20, "Show all", and "Copy all", capped at 1,000).
- **Refusals** ("what is our profit", "what is the outlook for orders"), **clarifications** ("sales": click an option to ask again with that metric), and **unsupported** metrics ("Returned sales") each have their own look and run without a model.
- **Model line.** With no key set the header reads `Model: none / offline (deterministic path)`; with a key it shows the model from `config/models.yaml`. Each answer says whether a model was called and, if so, the tokens and estimated cost (from the same cost log, `logs/calls.jsonl`). A free-text question that needs the model says `needs XAI_API_KEY` (or the key your provider uses) when none is set, instead of failing. The quick picks "sales", "what is our profit", and "what is the outlook for orders" are free text that never reaches the model; "Final sales by month in 2017" and "Returned sales" send a structured request, so all five work offline.

Local default is still 127.0.0.1, no sign-in, no chat history (see `docs/decision-log.md`). An opt-in public mode (`GMA_PUBLIC=1`) can be hosted on Render's free plan. Free-text questions there use Groq's free open model when `GROQ_API_KEY` is set; otherwise they get an offline message. Quick picks and the metric picker never need a model.


## Deploy on Render (free)

A public read-only demo can run on [Render](https://render.com)'s free Docker web service (no credit card; the instance sleeps after **15 idle minutes** and wakes in about a minute; 512 MB RAM; ephemeral disk). This repository includes a `Dockerfile` and a `render.yaml` blueprint. **Do not create or deploy from this box** — deploy from your own Render account.

**Env vars Render needs**

| Variable | Required | What it does |
| --- | --- | --- |
| `GMA_PUBLIC` | yes (set to `1` in `render.yaml`) | Binds `0.0.0.0`, reads `$PORT`, uses the Host allowlist |
| `GROQ_API_KEY` | yes, for free-text questions | Set in the Render dashboard. Never commit it. If unset, free-text that needs the model says the live model is disabled; quick picks still work |
| `MODELS_CONFIG` | set in `render.yaml` to `/app/config/models.public.yaml` | Groq, `openai/gpt-oss-120b` (fallback role: `openai/gpt-oss-20b`). Change this file to swap in a paid model |
| `PORT` | provided by Render | Listen port |
| `RENDER_EXTERNAL_HOSTNAME` | provided by Render | Allowed Host header if `GMA_ALLOWED_HOSTS` is unset |
| `GMA_ALLOWED_HOSTS` | optional | Comma-separated hostnames (use this for a custom domain) |
| `GMA_DAILY_CAP` | optional, default 800 | Global daily cap on *model* calls (in memory; resets on restart) |

The image builds `data/olist.duckdb` at build time from the committed parquet files, so the first request after a wake does not have to load CSVs. The DuckDB connection is read-only. Model calls are also capped per IP (10/minute, 40/day, in memory). Deterministic paths (refusals, clarifications, structured picks) do not count against those caps. A leftover `XAI_API_KEY` is not used unless you change the public models config to xAI.

**Steps**

1. In the [Render dashboard](https://dashboard.render.com), choose **New → Blueprint** and connect the GitHub repo `MattMcGuane/governed-metrics-agent`. Render reads `render.yaml`. Approve the service on the **Free** plan, and paste `GROQ_API_KEY` when asked (create a key at [console.groq.com/keys](https://console.groq.com/keys)).
2. Or: **New → Web Service**, connect the same repo, Docker runtime, **Free** plan, health check path `/healthz`, and set `GMA_PUBLIC=1` plus `GROQ_API_KEY`. Leave the start command as the image `CMD`.
3. After the first deploy, open the `onrender.com` URL. The banner reads: *Public demo: read-only; free open model (gpt-oss-120b via Groq) for free-text questions; rate limited.* The Olist data is **CC BY-NC-SA 4.0, non-commercial use only** (see `data/ATTRIBUTION.md`).

Groq's free plan (limits checked 2026-12-02; verify on the console limits page) is 30 RPM, 1K RPD, 8K TPM, 200K TPD. The stable router prompt is about **1,200 tokens** (characters/4), so the 8K tokens-per-minute cap is tighter than the 30 requests-per-minute cap — roughly five or six free-text questions per minute, fewer if the model reasons at length. If the service is busy it says "model is busy, try again in a minute" and does not retry in a loop.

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
