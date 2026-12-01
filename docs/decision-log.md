# Decision log

Record what we chose **not** to build, and why. Status: scaffold only (2026-12-01).

| Date | Decision | Why | Revisit when |
| --- | --- | --- | --- |
| 2026-12-01 | Public GitHub repo, but do not commit Olist CSVs or the DuckDB file | Olist is CC BY-NC-SA 4.0 (non-commercial, attribution, share-alike). A download/load script plus `data/ATTRIBUTION.md` is enough. | If we ever need a private mirror for a closed demo |
| 2026-12-01 | Use xAI (Grok) as the LLM provider, not Anthropic | Matthew's choice for personal projects. Keys come from a separate xAI Console API account (`XAI_API_KEY`). | If a key never appears and we need a fallback provider behind the same interface |
| 2026-12-01 | OpenAI-compatible client + Responses API, not `xai-sdk` as the default | Official docs support both. The OpenAI-compatible client is easier to read and swap. `xai-sdk` remains optional for Batch / gRPC later. | If we need Batch or a feature the OpenAI client does not surface |
| 2026-12-01 | Router `grok-4.3` (reasoning `none`) / writer `grok-4.7` | Those are the cheapest public model and the current flagship. There is no public "mini" or `grok-4-fast` anymore (retired 2026-05-15). Grok 4.7 Fast is not on the public API. | After the first real eval scoreboard (cost per correct) |
| 2026-12-01 | Hand-rolled JSONL eval harness, not Promptfoo / Inspect / Braintrust | A 10–12 hour slice should measure accuracy and cost itself. Frameworks can wait. | If comparing many prompts or providers becomes the work |
| 2026-12-01 | Do not write metrics YAML, the GMV dispute ruling, first GMV queries, refusal rules, or the real eval set in this scaffold | Those are the tutoring / learning slices. Shipping them pre-written would make the demo less honest. | Tonight's session |
| 2026-12-01 | No MCP server in Phase 1 | Native tool use against local YAML + DuckDB is thinner and explainable. MCP 2026-07-28 is a talking point, not a dependency. | After the single-agent path works |
| 2026-12-01 | Do not describe this stack as Snowflake experience | The engine is DuckDB 2.0.1. | Never, unless we actually use Snowflake |

Add a row whenever we skip a tempting feature.
