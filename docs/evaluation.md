# Compare SQL correctness

Run commands from the repository root.


[`evals/cases.json`](../evals/cases.json) contains eight fixed questions with reference SQL:
counts, cancellation filtering, grouping, UTC monthly amounts, temporal joins,
signed departure delays, avoiding duplicate booking totals, and relative-date boundaries.
The questions specify output columns and business assumptions to make scoring objective.

`evaluate.py` compares actual query results, rather than SQL spelling, without an LLM
judge. Column aliases are ignored; column positions matter. Unordered cases compare
rows as multisets, preserving duplicates and NULLs. Ranked or chronological answers
must match the requested order. Numeric values allow an absolute tolerance of 0.000001.
Any result exceeding 1,000 rows fails instead of passing on a matching prefix.

```bash
# Validate all reference queries first; no model requests:
.venv/bin/python evaluate.py --reference-only --output reports/reference-check.json

# Compare prompting approaches: eight model calls per run, with no answer-summary calls.
.venv/bin/python evaluate.py --approach baseline --output reports/baseline-v2.json
.venv/bin/python evaluate.py --approach few-shot --output reports/few-shot-v2.json
.venv/bin/python evaluate.py --compare reports/baseline-v2.json reports/few-shot-v2.json

# If requests failed before producing SQL, reuse scored cases and retry those requests:
.venv/bin/python evaluate.py --approach baseline --resume --output reports/baseline-v2.json
```

Both built-in approaches use the same schema, model, instructions, reasoning effort,
and scoring. `baseline` uses schema and question; `few-shot` additionally uses the two
separate training examples in `evals/examples.json`. Reference SQL and expected rows
are never passed to the generator. Token usage and candidate generation/execution
time are recorded per case. Transient API failures get up to two SDK retries, then
are reported separately as generation errors; they are not evidence of incorrect SQL.

The runner uses `LLM_PROVIDER` and its matching key/model variables from `.env`,
just like the app. For Groq, use `LLM_PROVIDER=groq`, `GROQ_API_KEY`, and
`GROQ_MODEL=openai/gpt-oss-120b`. `--model` overrides the selected provider's model.
Reports record the provider so resumed runs cannot silently switch providers.
Evaluation does not request answer summaries.

Reports save the question, reference and generated SQL, expected and actual rows,
case outcomes, model settings, and schema/suite/reference fingerprints. Comparison
refuses reports with different test cases, reference results, database metadata,
or grading settings. Existing report files are preserved unless `--resume` is used.
Keep the sample database unchanged while running experiments. This is a small
execution benchmark on one database snapshot, not proof of SQL equivalence on all data.

To score a different agent or retrieval approach, save a JSON object mapping **all
eight case IDs** to its generated SQL, for example:

```json
{
  "flight_count": "SELECT count(flight_id) AS n FROM bookings.flights",
  "cancelled_flight_count": "SELECT count(*) FROM bookings.flights WHERE status = 'Cancelled'"
}
```

The shortened example shows the format; omitted case IDs are scored as `no_query`.
Then run:

```bash
.venv/bin/python evaluate.py --predictions my-approach.json --output reports/my-approach.json
.venv/bin/python evaluate.py --compare reports/baseline-v2.json reports/my-approach.json
```

To compare models, change `--model` while keeping the suite and approach fixed.
Use fresh output filenames for repeated runs; model outputs can vary.
Reports are local artifacts excluded from Git.
