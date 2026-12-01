# governed-metrics-agent

A personal learning and interview-demo project: a **governed analytics agent** that should answer business questions only through defined metrics (and refuse or flag anything outside them), with token / cost / latency logging.

**Status (2026-12-01): scaffold only. Nothing has been evaluated yet.** There is no metrics layer, no real eval set, no GMV ruling, and no live model run in this repository. The tests cover the loader, a fake LLM provider, cost math, and the eval harness against three clearly labeled **EXAMPLE** placeholder questions.

## What is in this repo

- `scripts/load_data.py` — load the Olist CSVs into a local DuckDB file
- `src/governed_metrics_agent/llm/` — a small provider interface, plus an xAI implementation and a `FakeProvider` for tests
- `src/governed_metrics_agent/costs/` — price table + call logger + cost-per-correct helper
- `evals/` — harness skeleton and three EXAMPLE questions only
- `metrics/` — empty on purpose; format notes only (definitions are a learning slice)
- `docs/` — decision log and one-page PRD skeletons

The raw Olist CSVs and the DuckDB file are **not** in git. See `data/README.md` and `data/ATTRIBUTION.md`.

## License (code vs data)

- **Code** in this repository is MIT (see `LICENSE`).
- **Olist data** is [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/): non-commercial use, attribution required, share-alike. Do not use the data commercially.

## Setup

This project was started with the existing venv at `/workspace/forge/venv` (Python 3.13, DuckDB 2.0.1). From the repo root:

```bash
# if you are on the same box
source /workspace/forge/venv/bin/activate
pip install -r requirements-dev.txt

# or your own venv
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
```

Load the data (CSVs default to `/workspace/forge/data` on the project box, or set `--csv-dir`):

```bash
python scripts/load_data.py --csv-dir /workspace/forge/data --output data/olist.duckdb
```

Run the tests:

```bash
pytest -q
```

You can also run the example harness against a **toy** (non-LLM) agent. That only proves the scoreboard prints; it is not an evaluation of a real agent:

```bash
python -m evals.harness --cases evals/examples.jsonl
```

## xAI / Grok (live calls)

Live model calls need an API key from a **separate xAI API account**, not a Grok consumer login or an X password.

1. Create an account at [console.x.ai](https://console.x.ai)
2. Load credits
3. Create a key on the [API Keys](https://console.x.ai) page
4. Export it in your shell (do not commit it):

```bash
export XAI_API_KEY="..."
# or copy .env.example to .env and keep .env gitignored
```

Recommended pairing, checked 2026-12-01 against [docs.x.ai](https://docs.x.ai/developers/models):

- Router / refusals: `grok-4.3` with `reasoning_effort="none"`
- SQL writer: `grok-4.7`

Base URL: `https://api.x.ai/v1`. The scaffold uses the official OpenAI-compatible client and the Responses API. See `config/prices.yaml` for the price table and date checked.

## What is deliberately not here

The metrics YAML (GMV, AOV, conversion, and the adjudicated GMV dispute), refusal rules, first GMV queries, and the real 10–30 question eval set are left for hands-on work — they are the part worth learning by writing, not by reading a finished file.
