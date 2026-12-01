# Metrics layer (not written yet)

This folder is intentionally empty of definitions. The YAML metrics (GMV, AOV, conversion, and the adjudicated dispute on how GMV is counted) are a learning slice to write by hand, not a file to copy.

When you add a file, a workable shape is one YAML document per metric, or one file with a `metrics:` list. Each metric should eventually include at least:

- `name` — stable id the agent is allowed to use (for example `gmv`)
- `display_name` — what a person would say
- `description` — one or two sentences, in business language
- `grain` — what one row of the metric means (order, order-item, customer-day, …)
- `sql` or `expression` — the definition the agent must compile from, not invent
- `filters` — what is in or out of the measure (order status, returns, …)
- `dimensions` — fields you may group or filter by
- `owner` and `adjudicated` — who decided a dispute, when, and why (especially for GMV)

Until a metric is in this folder, the agent should not guess it. Refusal rules also belong with this work, not in the scaffold.
