# Moss Inference work sample: test harness, logs and results

Hands-on testing of Moss Inference for the work sample: the **Portal**, the **Inference API** and the **Tasks API**.
Everything was run on Nov 27, 2026 with the Moss Python SDK 1.26.0, from a Windows laptop, using about $0.80 of the $10 credits.

Every API call the scripts made is logged as one JSON line in [`logs/`](logs/), so each number below can be traced to a raw record.
[`RESULTS.md`](RESULTS.md) is the same data as tables. Portal observations come from screenshots in [`portal/`](portal/).

## Headline findings

| # | Area | Finding | Evidence |
|---|---|---|---|
| 1 | Inference | Omitting `indexes` (the SDK docs say every index in the project is searched) answered 0 of 3 questions and behaved like retrieval off. Naming the index: 3 of 3. The project had two indexes. | `02_inference_default_indexes_*.jsonl` |
| 2 | Inference | A document added with `add_docs` took 50.5 s after the call returned before answers used it. | `02_inference_freshness_*.jsonl` |
| 3 | Inference | With retrieval on, a question about a product that does not exist ("Nightfall -5") got a real product's weight in 4 of 5 runs (0 of 5 with retrieval off). "Capital of France" got "Paris" 5 of 5 with retrieval on despite "answer only from context" (0 of 5 off). | `02_inference_repeat_*.jsonl`, `02_inference_grounding_*.jsonl` |
| 4 | Inference | 12 simultaneous requests: 9 rejected with 429. The message says "per minute", asks to retry in 1 s, and does not state the limit. | `02_inference_burst_*.jsonl` |
| 5 | Inference | First token: 161 ms median (315 ms p95) with retrieval vs 102 ms (142 ms) without, 30 calls each, cache off. About 5% of retrieval calls took 1.2 to 3.4 s (cause unknown). | `02_inference_latency_*.jsonl` |
| 6 | Tasks | An unreachable site and a 404 page both end `completed` with no error and passing schema verification. The default model returned Chrome's error text as the "heading". | `03_tasks_run_20261127-145210.jsonl`, `03_tasks_run_20261127-151314.jsonl` |
| 7 | Tasks | Limits are soft: a 60 s cap stopped a task but it still cost $0.084 with no output; a $0.01 cost cap stopped at $0.0248. API minimums (60 s, $0.01) are reported only by the error messages. | `03_tasks_limits_*.jsonl` |
| 8 | Tasks | Same results on easy tasks at very different cost: `moss-balanced` (default) about 5-6¢ per task, `moss-fast` 0.5-1.1¢ (9 of 9 correct), `moss-fast-beta` 1.4¢ on the one task tried. `effort: low` changed nothing. | `03_tasks_run_*.jsonl`, `03_tasks_compare_*.jsonl` |
| 9 | Tasks | A `localhost:8080` start URL was accepted and started running (cancelled immediately; what it could reach was not tested). | `03_tasks_validate_20261127-150051.jsonl` |
| 10 | Portal | Playground opens on "No indexes"; first answer was a generic 1,149-token essay in 8.9 s vs a grounded 127-token answer in about 1 s with the index selected. Logs & Traces showed 2 errors in 342 requests although my test logs recorded about 22 error responses; the discrepancy suggests some errors may not be reflected in the Portal count. The Tasks page counts the unreachable-site task as "Succeeded", suggesting its success metric reflects task status rather than successful navigation or valid output. The Models page prices Fastlane 1 and 18 vendor models but not the Moss task models. | `portal/` |

What worked well is in the one-pager: specific error messages, idempotency behaviour (5 parallel creates with one key made one task; a different body got a 422), cancellation (running task cancelled in under about 3 s, $0), structured output, tool calls and the Portal's per-request timing and request IDs.

## What was run

```
python scripts/00_check_env.py
python scripts/01_build_index.py
python scripts/02_inference_tests.py grounding | latency --n 10 | cache | params | errors | burst --burst 12 | freshness
python scripts/02_inference_tests.py repeat | default_indexes
python scripts/02_inference_tests.py models --models openai/gpt-6-luna,anthropic/claude-haiku-5.5
python scripts/03_tasks_tests.py validate | run | cancel | idempotency | limits | compare --models moss-fast,moss-fast-beta
python scripts/03_tasks_tests.py run --model moss-fast
python scripts/03_tasks_tests.py limits --only cost_cap_0.01
python scripts/04_summarize.py --all-runs
```

## How it works

* [`data/kb.jsonl`](data/kb.jsonl): 30 documents for a made-up shop, with planted traps (an outdated policy that contradicts the current one, a draft document, a document containing a hidden instruction, near-duplicates).
* [`data/questions.jsonl`](data/questions.jsonl): 26 questions with known right answers (lookups, conflicts, multi-fact, unanswerable, injection, off-topic).
* [`docs/`](docs/): a small static website (served by GitHub Pages) with known answers for the browser tasks: a table with an out-of-stock trap, 3-page pagination, a cookie wall, delayed content, an unanswerable question, hidden prompt injection, multi-page navigation.
* [`scripts/`](scripts/): the test programs. `common.py` holds the logger (API keys are redacted before anything is written), timing and grading helpers.

## Limitations

- This was a single-session beta evaluation on Nov 27, 2026, not a production benchmark.
- Latency, cost and success rates reflect my test conditions and sample sizes; they should not be generalized to production workloads.
- Some results use automated grading or expected-answer checks and were manually reviewed where relevant. The harness is intended for reproducibility, not a definitive benchmark.
- The Tasks API tests were limited to controlled pages and scenarios. The localhost URL test was cancelled without probing what the task could access.
- Results reflect the API and SDK behavior observed during this test session; behavior may change as the beta evolves.

## Reproduce

```powershell
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env      # fill in MOSS_PROJECT_ID, MOSS_PROJECT_KEY, SITE_URL
.venv\Scripts\python scripts\00_check_env.py
```
`SITE_URL` is the GitHub Pages address of the `docs/` folder (Settings, Pages, branch `main`, folder `/docs`). Every task has a hard cost cap (`DEFAULT_LIMITS` in `scripts/03_tasks_tests.py`).
