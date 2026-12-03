# Metrics layer

`metrics.example.yaml` shows the schema with one uncontroversial EXAMPLE metric. It is **not** a ruling.

Write your own definitions in `metrics/metrics.yaml` (same schema; the CLI uses it automatically when it exists). The GMV definition, the adjudicated dispute about how it is counted, and the refusal rules are hand-written work, not files to copy. Run `python -m governed_metrics_agent.ask --check` after editing to confirm every metric and dimension compiles against the database.

Things the loader enforces: unknown keys are rejected; `expression` must be an aggregate; `from` is tables and joins only; no `;`, comments, or write/DDL keywords in any SQL fragment. Things it cannot check for you: whether your joins fan out (see the warning in the example file), and whether the definition is the right one.

Optional catalog keys the loader now accepts:

- `ambiguous_terms:` a list of `{term, question, options}` (options are metric ids). A question that contains the bare term and does not already name one of those metrics is answered with a clarification, without an LLM call.
- `status: unsupported` plus `unsupported_reason` on a metric, instead of `expression` / `from`. The agent explains that the metric is defined but this dataset has no data for it, and does not run SQL.

Proposed merge fragments (not loaded automatically):

- `ambiguous_terms.proposed.yaml` — copy the `ambiguous_terms:` list to the top level of `metrics.yaml`.
- `returned_sales.proposed.yaml` — copy the `returned_sales:` mapping under `metrics:`.

Do not change existing metric definitions or filters when merging.

