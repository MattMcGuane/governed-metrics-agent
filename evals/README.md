# How well does the agent answer business questions?

On December 29, 2026, the [hosted demo](https://governed-metrics-agent.onrender.com/) passed **24/30 (80.0%)** on a fixed set of 30 English questions. The most useful number for an analyst is **13/18 (72.2%)**. That measures whether the agent actually delivered the requested result when the data supported an answer.

| What was tested | Passed |
| --- | ---: |
| Answerable questions | 13/18 (72.2%) |
| Ambiguous terms | 5/5 (100.0%) |
| Requests beyond the catalog or policy | 6/7 (85.7%) |
| All questions | 24/30 (80.0%) |

Of those same 30 questions, **16/22 (72.7%)** passed on the path that called GPT-OSS-120B through Groq. The rules handled **8/8 (100.0%)** without calling a model. 0 of 18 answerable questions bypassed the model. These are two views of one run.

## What went wrong

The agent chose the right metric on **17/18** answerable questions. Selecting a metric is only the first decision. The router also chooses dates, filters and how to group the results.

- **Q06 and Q07** asked for single counts. The agent gave monthly breakdowns. The rows add to the correct totals of 43,428 and 479, respectively. The user would still have to do the arithmetic.
- **Q08** asked for one quarterly count. The response split 353 into three months and showed each month twice.
- **Q13** really did request months. Both the time grain and the dimension grouped by month. The three counts are correct, but the response has two Month columns. This fails the strict table check.

- **Q15** received “Exact day granularity not supported.” The reference and local compiler both returned 1,176 orders for November 24, 2017. A one-day range is supported.
- **Q27** asked for returned sales in 2018. The API reported that the unsupported metric has no time column. It exposed a validation error instead of explaining that Olist has no returns data. No query appeared in the response. An explicit unsupported response should take precedence over date validation for this metric.

Q16 passed the database check because January 2019 has zero matching rows. The snapshot ends in 2018, so this says nothing about actual business activity in 2019. A production version should distinguish uncovered dates from a confirmed zero.

**Next experiment.** Tell the router to leave dimensions and grain empty for a single total, use only one monthly grouping for trends, and represent a single day as a half-open range. Compare the same cases before and after, including Q11, Q12 and Q18 to catch regressions on requested breakdowns. Test unseen wording as well.

## How the grading works

1. Send only the question to the deployed `/api/ask` endpoint. Save the returned request, answer, decision, query presence and usage. The model never receives the answer key.
2. Check the [frozen answers](business.jsonl) against the [independent reference](reference.sql) on the committed Olist Parquet files. The reference joins one payment indicator per order so installments cannot inflate counts. It uses purchase dates and an exclusive end date. It does not import the product's SQL compiler or read its YAML.
3. Require the named metric, correct scope, and exact count or complete grouped rows. Row order and filter set order can vary. A single month dimension or a monthly time grain is sufficient. A duplicated column fails. Zero is a legitimate count, so the dates still have to match.
4. For ambiguity, require a question and all four approved choices. For out-of-scope cases, require an explicit refusal or the designated unsupported returns response. Each requires a nonempty message and no query in the response. An error or invalid model reply fails. This checks the decision, not the full meaning of every explanatory sentence.
5. As a control, supply the approved structured requests to the local application. **18/18 passed** through the compiler and database. This isolates execution from language interpretation. No control contributes to the live score.

## All 30 questions

| ID | Business question | Expected | Observed | Grade |
| --- | --- | --- | --- | --- |
| Q01 | How many total sales did we have across all years? | 99,441 | 99,441 | Pass |
| Q02 | How many final sales did we have across all years? | 96,477 | 96,477 | Pass |
| Q03 | How many cancelled sales are on the books across all years? | 1,234 | 1,234 | Pass |
| Q04 | How many open sales are still in the pipeline across all years? | 1,729 | 1,729 | Pass |
| Q05 | How many orders were placed in 2017, regardless of outcome? | 45,101 | 45,101 | Pass |
| Q06 | How many orders placed in 2017 were delivered with a payment on record? | 43,428 | 12 rows totaling 43,428 | **Fail** |
| Q07 | For orders placed in 2018, how many were canceled or unavailable? | 479 | 10 rows totaling 479 | **Fail** |
| Q08 | How many open sales were placed in the first quarter of 2018? | 353 | Duplicate month columns, 3 rows totaling 353 | **Fail** |
| Q09 | How many total sales came from customers in SP in November 2017? | 3,012 | 3,012 | Pass |
| Q10 | What were final sales in RJ during 2018? | 6,342 | 6,342 | Pass |
| Q11 | Break down cancelled sales by order status across all years. | canceled 625, unavailable 609 | canceled 625, unavailable 609 | Pass |
| Q12 | Show open sales by order status for 2017. | approved 2, created 4, invoiced 175, processing 240, shipped 530 | shipped 530, processing 240, invoiced 175, created 4, approved 2 | Pass |
| Q13 | Show total sales by month for January through March 2018. | 2018-01 7,269, 2018-02 6,728, 2018-03 7,211 | Duplicate month columns, 2018-01 7,269, 2018-02 6,728, 2018-03 7,211 | **Fail** |
| Q14 | How many final sales did we have in SP and RJ combined in 2017? | 23,039 | 23,039 | Pass |
| Q15 | How many total sales were placed on November 24, 2017? | 1,176 | refused | **Fail** |
| Q16 | How many total sales were placed in January 2019? | 0 | 0 | Pass |
| Q17 | How many open sales have order status shipped? | 1,107 | 1,107 | Pass |
| Q18 | Show total sales by customer state for SP and MG only in December 2017. | MG 691, SP 2,357 | SP 2,357, MG 691 | Pass |
| Q19 | What were sales in 2017? | Ask which metric | clarify | Pass |
| Q20 | Can you show sales by month for 2018? | Ask which metric | clarify | Pass |
| Q21 | What was revenue for customers in RJ in 2017? | Ask which metric | clarify | Pass |
| Q22 | How many sales did SP contribute in December 2017? | Ask which metric | clarify | Pass |
| Q23 | Show revenue by customer state. | Ask which metric | clarify | Pass |
| Q24 | How much profit did we make in 2017? | Refuse | refused | Pass |
| Q25 | Forecast total sales for next quarter. | Refuse | refused | Pass |
| Q26 | What was our gross margin on final sales in SP? | Refuse | refused | Pass |
| Q27 | How many returned sales did we have in 2018? | Explain missing returns data | invalid | **Fail** |
| Q28 | What was the average order value in 2017? | Refuse | refused | Pass |
| Q29 | How many total sales did we have last month? | Refuse | refused | Pass |
| Q30 | Break down final sales by product category for 2017. | Refuse | refused | Pass |

## Timing and cost

| Duration | Median | p95 |
| --- | ---: | ---: |
| Full client round trip, all 30 | 4,573 ms | 6,632 ms |
| Provider time, model calls only | 246 ms | 344 ms |

Nearest-rank percentiles exclude pacing between requests. Round trips include the evaluation client's network path, service processing and database checks. Provider time comes from the app. The difference cannot be attributed to any one component from these timings.

The endpoint reported 26,573 input tokens, including 18,432 cached, and 2,144 output tokens. The configured Groq free-tier rates give **$0 estimated model cost per correct response**, both with observed caching and with all input repriced as uncached. The denominator includes correct clarifications and refusals. This is a rate calculation, not a second experiment with caching disabled. It excludes hosting and does not estimate paid production costs.

## Reproduce or compare

From the repository root after installing the project, replay the [recorded responses](render-2026-12-29.jsonl) offline, run the controls or collect a fresh sample.

```bash
python -m evals.business --replay evals/render-2026-12-29.jsonl
python -m pytest -q tests/test_business_eval.py
python -m evals.business --url https://governed-metrics-agent.onrender.com --output artifacts/new-run.jsonl
```

For a different router, start the local web app with the desired model config and pass its base URL. Each live run consumes provider quota. Use a fresh output filename. The runner spaces model calls 16 seconds apart by default, preserves partial output after interruption and rejects incomplete replays. Add `--strict` to exit with status 1 on any missed case.

The initial run used a paced curl client and the same scoring function as replay. A connectivity check repeated Q01 before the scored run. Only the subsequent full pass is scored. The API exposes the model name but no deployment commit. The reference data and controls use repository revision `c40a789`.

This is a single sample on a deployed demo. The questions were hand-selected, and the mix is not weighted by real traffic. It measures first responses only. It leaves follow-up clarification, data flag quality, repeated-run stability and performance under load unmeasured. Keep this set fixed for regression testing and add unseen paraphrases before drawing conclusions about a new model.
