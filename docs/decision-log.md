# Decision log

Record what we chose **not** to build, and why. Status: scaffold only (2026-12-01).

| Date | Decision | Why | Revisit when |
| --- | --- | --- | --- |
| 2026-12-01 | Public GitHub repo, but do not commit Olist CSVs or the DuckDB file | Olist is CC BY-NC-SA 4.0 (non-commercial, attribution, share-alike). A download/load script plus `data/ATTRIBUTION.md` is enough. | If we ever need a private mirror for a closed demo |
| 2026-12-01 | Use xAI (Grok) as the **default** LLM provider, not Anthropic | Matthew's choice for personal projects. Keys come from a separate xAI Console API account (`XAI_API_KEY`). Other vendors sit behind the same shim. | After the first real eval scoreboard, or if we want a cheaper router than grok-4.3 |
| 2026-12-01 | OpenAI-compatible client + Responses API, not `xai-sdk` as the default | Official docs support both. The OpenAI-compatible client is easier to read and swap. `xai-sdk` remains optional for Batch / gRPC later. | If we need Batch or a feature the OpenAI client does not surface |
| 2026-12-01 | Router `grok-4.3` (reasoning `none`) / writer `grok-4.7` | Those are the cheapest public model and the current flagship. There is no public "mini" or `grok-4-fast` anymore (retired 2026-05-15). Grok 4.7 Fast is not on the public API. | After the first real eval scoreboard (cost per correct) |
| 2026-12-01 | Hand-rolled JSONL eval harness, not Promptfoo / Inspect / Braintrust | A 10–12 hour slice should measure accuracy and cost itself. Frameworks can wait. | If comparing many prompts or providers becomes the work |
| 2026-12-01 | Do not write metrics YAML, the GMV dispute ruling, first GMV queries, refusal rules, or the real eval set in this scaffold | Those are the tutoring / learning slices. Shipping them pre-written would make the demo less honest. | Tonight's session |
| 2026-12-01 | No MCP server in Phase 1 | Native tool use against local YAML + DuckDB is thinner and explainable. MCP 2026-07-28 is a talking point, not a dependency. | After the single-agent path works |
| 2026-12-01 | Do not describe this stack as Snowflake experience | The engine is DuckDB 2.0.1. | Never, unless we actually use Snowflake |
| 2026-12-01 | Provider shim (xAI, OpenAI, Anthropic, Gemini, Fake) behind one interface, selected by `config/models.yaml` | Matthew wants API keys / vendors interchangeable even though the default is xAI. A role (`router`, `sql_writer`) names a provider+model; call sites do not import a vendor class. Official or OpenAI-compatible clients; Anthropic and Gemini SDKs are optional extras. | If a vendor-specific feature (Anthropic cache breakpoints, Gemini explicit caches, xAI Batch/gRPC) becomes load-bearing |
| 2026-12-01 | Accept lowest-common-denominator features on the shared interface | `prompt_cache_key` and `reasoning_effort` are first-class for xAI/OpenAI and accepted-but-ignored on Anthropic/Gemini, whose cache APIs differ (cache_control breakpoints vs implicit/explicit context caches). Usage is normalized to input / cached input / output / reasoning tokens + latency + optional billed $; estimated $ always comes from `prices.yaml`. Cache *writes* are not in the estimator. | If we need accurate first-request cache-write costs or vendor-native cache APIs |
| 2026-12-01 | Treat `gpt-6-luna` and `claude-haiku-5-5` (tied at $0.10 / $0.01 cached / $0.50 per MTok) as the cheapest generally available paid routers among the big three; do not use deprecated `gpt-5-nano` for new work | Re-checked official pricing 2026-12-01. Gemini's cheapest paid GA lite for new work (`gemini-3.1-flash-lite`, $0.25 / $1.50) is more expensive; a free Gemini tier exists with product-improvement data-use caveats. xAI's cheapest public model (`grok-4.3`, $1.25 / $2.50) is ~12.5× the luna/haiku input price. Quality: use a cheap model for routing/refusals and a stronger one (grok-4.7 / sonnet / gpt-6.2-sol / gemini-3.8-flash) for SQL. Default stays xAI until we measure cost-per-correct. | Re-check official prices the day of any demo; gpt-5-nano shuts down 2026-12-11 |

Add a row whenever we skip a tempting feature.

## Why a provider shim exists

The demo default is xAI, but the work is about governed metrics and cost-per-correct, not about a single vendor. A thin shim means:

- Roles (`router`, `sql_writer`) are configured in `config/models.yaml`. Changing vendor or model is a YAML edit (or `MODELS_CONFIG`), not a code change.
- Every provider returns the same `Usage` record, so the cost logger and eval scoreboard stay vendor-agnostic.
- Tests inject mocked clients. Nothing in CI needs a live key.

### Tradeoffs

- **Lowest common denominator.** The shared `complete(...)` signature is text in, text + usage out, with optional `prompt_cache_key` and `reasoning_effort`. Structured-output helpers, Batch APIs, and vendor-native tool schemas are not on the interface yet. We can add them later per provider without breaking the log shape.
- **Caching semantics differ.** xAI and OpenAI honor `prompt_cache_key` on the Responses API. Anthropic uses `cache_control` breakpoints (and bills cache *writes* at a higher rate). Gemini uses implicit and/or explicit context caches, and paid-tier caching is a paid-tier feature. The shim accepts `prompt_cache_key` everywhere so call sites stay identical, and Anthropic/Gemini currently ignore it. Estimates from `prices.yaml` apply cache-*read* rates when `cached_input_tokens` is present; they do not charge cache writes, so a first request may be estimated slightly low.
- **Usage field names differ.** We normalize: OpenAI/xAI `input_tokens` + `input_tokens_details.cached_tokens` (+ optional `cost_in_usd_ticks` on xAI); Anthropic `input_tokens` + `cache_read_input_tokens` (we add the cache-read portion back so `input_tokens` means the full prompt); Gemini `usage_metadata.prompt_token_count` (includes cached) + `cached_content_token_count` + `thoughts_token_count`.
- **Optional extras, not one mega-install.** The OpenAI SDK is a core dependency because it is also the xAI client. `anthropic` and `google-genai` are extras. Factory imports are lazy.
- **No live-API claim.** Keys were unset on the box when this was written. Tests cover the shim with mocks only.
