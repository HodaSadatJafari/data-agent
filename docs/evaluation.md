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
Both approaches share the preflight clarification policy in `planning.py`.
Incomplete airport rankings and analytics requests without named measures are
clarified without a model request; these plans have `planning_source: policy`
and no model response or token usage. Other questions use the model as before.
Reports fingerprint the policy separately so resume cannot mix policy versions.
The lexical policy covers specific incomplete request types; it is not a general
proof that every ambiguous question will be detected.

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

The shortened example shows the format; omitted case IDs are scored as `no_response`.
Then run:

```bash
.venv/bin/python evaluate.py --predictions my-approach.json --output reports/my-approach.json
.venv/bin/python evaluate.py --compare reports/baseline-v2.json reports/my-approach.json
```

To compare models, change `--model` while keeping the suite and approach fixed.
Use fresh output filenames for repeated runs; model outputs can vary.
Reports are local artifacts excluded from Git.

## Route regressions

`evals/route-cases.json` adds three cases from production testing: route-level
lead time/revenue/boardings, top ten routes by revenue per boarding with a minimum
boarding count, and reconciliation of route totals against the source tables.
Reference SQL is independent of the application-provided `route_metrics` relation.
The original eight-case suite is preserved for historical comparisons.

```bash
.venv/bin/python evaluate.py --suite evals/route-cases.json --reference-only --output reports/route-reference.json
.venv/bin/python evaluate.py --suite evals/route-cases.json --approach baseline --output reports/route-baseline.json
```

The PostgreSQL fixtures in `tests/test_analytics.py` exercise repeated historical
route versions, multiple tickets per booking, equal amounts on different bookings,
connecting segments, repeat boardings on one ticket, missing boarding records,
and routes without bookings. Enable them with `AIRLINE_TEST_CLOUD=1` against the
isolated local `airline_public_check` database. All fixture objects are temporary.

## Questions from production testing

`evals/user-cases.json` contains all 15 distinct retained question texts from the
December 5 snapshot, after excluding two explicit deployment verification requests.
The cases cover 58 attempts: 42 responses with executed SQL, two clarification
responses, and 14 failed requests. Exact repeated question text is deduplicated;
attempt counts and failure stages remain in each case's `history`. These are
historical application outcomes, not correctness labels or distinct user counts.
Billing, provider and request-budget errors do not imply that the question itself
should fail. Requests that were never persisted cannot be reconstructed.

Eleven cases expect answers with independently written reference SQL. Four expect
clarification: an unspecified departing entity, an unspecified test-data count,
an unspecified booking analytics request, and an airline-company count unsupported
by the schema. Expecting clarification for broad analytics is a deliberate product
policy, not an inference that the historical generated summaries were correct.

Original user text stays in `question`. Answer cases append a disclosed
`output_contract` specifying columns, row limits, ordering and any interpretation
needed for objective scoring. Thus these are controlled regression cases derived
from user questions, not verbatim end-to-end traffic replays. Reports retain both
`question` and the actual `candidate_question`. Gold SQL, history, expected results,
and clarification keyword groups are never sent to the candidate.

```bash
# Check the SQL references and clarification configuration without model calls:
.venv/bin/python evaluate.py --suite evals/user-cases.json --reference-only --output reports/user-reference.json

# Run all 15 cases through the configured provider:
.venv/bin/python evaluate.py --suite evals/user-cases.json --output reports/user-baseline.json

# Retry provider generation errors while preserving scored outcomes:
.venv/bin/python evaluate.py --suite evals/user-cases.json --resume --output reports/user-baseline.json
```

Use a database with the airline demo schema and sufficient query capacity. The
smaller public sample is preferable for route checks under the query timeout;
full-dataset analytical references can exceed that timeout. Reference-only runs
validate SQL/configuration, not model quality or the quality of a clarification.

Clarification passes only with empty SQL, a nonempty explanation, and at least one
matching phrase from every `explanation_concepts` group. Alternatives include
English and Persian phrases and are compared case-insensitively. These are simple
lexical checks, not proof that an explanation is semantically correct. A generated
answer to a clarification case is `unexpected_answer` and is not executed.
Clarifying an answer case is `unexpected_clarification`; an empty response with no
explanation is `no_response`. Provider exceptions remain `generation_error`, and
invalid or failing SQL remains `query_error`. Summaries separate answer and
clarification pass counts, missing responses and infrastructure errors.

Offline predictions may map IDs to SQL strings or structured plans, allowing
clarifications and missing answers to be tested without model calls:

```json
{
  "flight_count_short": "SELECT count(*) FROM bookings.flights",
  "unsupported_airline_count": {
    "sql": "",
    "explanation": "The schema does not contain airline company data."
  },
  "ambiguous_test_data_count": {"sql": "", "explanation": ""}
}
```

The last example deliberately produces a failing `no_response` result. Omitted
cases also fail as missing responses. `--resume` retains scored empty responses
and clarifications; use a fresh output path to sample model behavior again.
