# Metrics layer

`metrics.example.yaml` shows the schema with one uncontroversial EXAMPLE metric. It is **not** a ruling.

Write your own definitions in `metrics/metrics.yaml` (same schema; the CLI uses it automatically when it exists). The GMV definition, the adjudicated dispute about how it is counted, and the refusal rules are hand-written work, not files to copy. Run `python -m governed_metrics_agent.ask --check` after editing to confirm every metric and dimension compiles against the database.

Things the loader enforces: unknown keys are rejected; `expression` must be an aggregate; `from` is tables and joins only; no `;`, comments, or write/DDL keywords in any SQL fragment. Things it cannot check for you: whether your joins fan out (see the warning in the example file), and whether the definition is the right one.

Optional catalog keys the loader now accepts:

- `ambiguous_terms:` a list of `{term, question, options}` (options are metric ids). A question that contains the bare term and does not already name one of those metrics is answered with a clarification, without an LLM call.
- `status: unsupported` plus `unsupported_reason` on a metric, instead of `expression` / `from`. The agent explains that the metric is defined but this dataset has no data for it, and does not run SQL.
- `checks:` a list of data-quality rules `{id, description, severity: critical|warning, applies_to: all|[metric ids], orders_sql, unit}`. `orders_sql` returns the order_id of every order that breaks the rule. The agent runs them in code, limited to the question's period and filters, and shows them after the answer: CRITICAL_FINANCIAL flags first, then WARNING lines, under `Data flags for this period:`. `ask --flags list` lists check IDs; `ask --flags <check_id>` lists the affected orders.

Reconciliation is built in, not YAML: `final_sales + cancelled_sales + open_sales` must equal `total_sales` for the period, and any gap is a critical flag. It is skipped (with a reason, not an error) if the catalog lacks those metric ids.
