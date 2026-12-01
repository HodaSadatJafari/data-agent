# Airline text-to-SQL experiments

Uses the smallest current [Postgres Professional airline demo](https://postgrespro.com/community/demodb):
`demo-20250901-3m.sql`, version 2025-09-01, covering three months.
The upstream data is distributed under the MIT license; its license is included in the SQL dump.

Verified local import: 9 base tables and 3 views, 1,292,893 bookings,
2,973,937 tickets, and 21,758 flights; database size approximately 1,374 MB.
The dataset reference time is `2025-12-01 00:00:00 UTC`.

## Browser interface for user testing

Start the app from this directory, using the existing `.env` configuration:

```bash
.venv/bin/python web.py
```

Open **http://127.0.0.1:8000** in your browser. To use another port:

```bash
.venv/bin/python web.py --port 8001
```

The interface offers example questions, a written answer, a paginated results table,
CSV download, expandable SQL details, a table/column browser, and recent questions.
Answer settings let testers choose **Standard** (the schema-only baseline) or
**Guided by examples**, set a 25/50/100-row limit, and turn the written summary off.
Selecting an example fills the question; **Ask data** submits it. Each question is
independent. Recent questions are stored in the browser tab's session storage and
can be reopened without another model call.

Testers can choose **Helpful** or **Something's off**, add an optional note, and send
feedback. Runs are saved in `.local/web-runs/<run-id>.json`; feedback is appended to
`.local/feedback.jsonl` and linked to its run ID. These files are ignored by Git.
Clearing browser history removes the tab's recent list, not the saved run records.
This gives you real user cases to review and add to the evaluation dataset later.

The web app uses the existing read-only account, SQL validation, timeout, and row
limits. API keys stay on the Python server and are never sent to the browser. The
server binds to `127.0.0.1` for local testing; it is not deployed or shared publicly.
Stop it with **Ctrl+C**. Install dependencies with the existing requirements file
if starting in a fresh environment.

## Ask questions with OpenAI

The first implementation is `airline.py`: a schema-only text-to-SQL baseline.
It reads the live tables, columns, descriptions, and keys, asks OpenAI for a
structured SQL plan, validates and executes the SELECT, and explains the returned
rows in a second model call. It displays the SQL, results, input/output token usage,
and elapsed time. Each question is independent.

Default model: [`gpt-6-luna`](https://developers.openai.com/api/docs/models/gpt-6-luna).
On December 1, 2026 its published standard price is $0.10 per million input tokens
and $0.50 per million output tokens. Actual charges depend on usage and processing
options; check the linked model page for current pricing. Override the model with
`OPENAI_MODEL` or `--model` to compare models on the same questions.

Dependencies are already installed in this project's `.venv`. To recreate it:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

From the project directory, create your local configuration:

```bash
cp .env.example .env
```

Edit `.env` and set `OPENAI_API_KEY` to a key from the
[OpenAI API dashboard](https://platform.openai.com/api-keys). Keep the key local;
`.env` is ignored by Git. The database defaults already target port 55432 and the
project's Unix socket. Existing environment variables take precedence over `.env`.

```bash
# These modes do not need an API key or make OpenAI requests:
.venv/bin/python airline.py --check-db
.venv/bin/python airline.py --schema
.venv/bin/python airline.py --sql 'SELECT count(*) FROM bookings.flights'

# One question, with SQL, rows, and a natural-language answer:
.venv/bin/python airline.py 'How many flights are there?'
.venv/bin/python airline.py 'Which five countries have the most airports?'
.venv/bin/python airline.py 'What was the total booking amount by month?'

# Interactive questions:
.venv/bin/python airline.py

# Cheapest mode: skip the answer-summary call and show SQL plus results:
.venv/bin/python airline.py --no-summary 'How many bookings are there?'
```

The app sends schema metadata and your question to OpenAI. With summaries enabled,
it also sends the returned rows; it does not upload the database dump. Queries are
restricted to one SELECT over the bookings schema and an allowlist of analytical
functions. Execution uses a read-only transaction, a 15-second database timeout,
and an outer limit of at most 100 displayed rows. This limit does not change the
input rows of an aggregate. Output indicates when the result was truncated.
Summaries are skipped if their result context exceeds 24,000 characters.

This baseline has no automatic SQL repair, retrieval, conversational memory, or
semantic correctness guarantee. Inspect generated queries and compare their results
against manually checked SQL when evaluating quality. New analytical functions may
need to be explicitly added to `SAFE_FUNCTIONS`.

### Validation

```bash
.venv/bin/python -m unittest discover -s tests -v
AIRLINE_TEST_DB=1 .venv/bin/python -m unittest discover -s tests -v
```

The second command also checks the actual database, known counts, result truncation,
and database-level rejection of writes (using a zero-row operation in a rolled-back
transaction). The automated tests include a mocked model path; live model evaluation
is described below and requires an API key.

## Compare SQL correctness

[`evals/cases.json`](evals/cases.json) contains eight fixed questions with reference SQL:
counts, cancellation filtering, grouping, UTC monthly amounts, temporal joins,
signed departure delays, avoiding duplicate booking totals, and relative-date boundaries.
The questions specify output columns and business assumptions to make scoring objective.

`evaluate.py` compares actual query results, rather than SQL spelling, without an LLM
judge. Column aliases are ignored; column positions matter. Unordered cases compare
rows as multisets, preserving duplicates and NULLs. Ranked or chronological answers
must match the requested order. Numeric values allow an absolute tolerance of 0.000001.
Any result exceeding 1,000 rows fails instead of passing on a matching prefix.

```bash
# Validate all reference queries first; no OpenAI requests:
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

## Local database

Requires PostgreSQL 18 binaries at `/usr/lib/postgresql/18/bin` (already installed on this machine).
Override `PG_BIN` if needed. Put the extracted dump in `data/`.

```bash
bash scripts/db.sh start
bash scripts/db.sh load
bash scripts/db.sh psql -f sql/explore.sql
```

The cluster lives in `.local/postgres` and uses a private Unix socket in `.local/run`,
port identifier `55432`, with no TCP listener. Local socket connections use trust
authentication; the socket directory is restricted to the current OS user. This setup
is for local development. The cluster owner can connect as `postgres` for administration.

The import refuses to run if database `demo` already exists. The original dump's
`DROP DATABASE demo` statement is skipped. If an import fails, inspect `.local/import.log`;
an incomplete database may remain and needs inspection before retrying.

## Connect your program

Use the read-only `airline_reader` account:

```python
# With psycopg installed in your application's environment:
from pathlib import Path
import psycopg

with psycopg.connect(
    host=str(Path('.local/run').resolve()),
    port=55432,
    dbname='demo',
    user='airline_reader',
) as conn:
    rows = conn.execute('SELECT count(*) FROM bookings.flights').fetchall()
    print(rows)
```

Run the example from the project directory. The reader has SELECT access to the
`bookings` schema, defaults to read-only transactions, and has a 15-second statement
timeout. Enforce result-size limits in the future application's query execution tool.

```bash
bash scripts/db.sh psql                         # Interactive SQL
bash scripts/db.sh psql -c 'SELECT bookings.version();'
bash scripts/db.sh status
bash scripts/db.sh stop
```

## Text-to-SQL context

Inspect the actual schema before generating queries: this version has `segments`,
`routes`, and `timetable`, and differs from the older 2017 airline dataset.
Use the English `airports` and `airplanes` views for translated names.
Prefer `timetable` when combining flights with routes: route validity periods
matter, so joining on the route number alone can duplicate rows.
Use `bookings.now()` for the dataset's reference time rather than the machine's
current date when asking relative-date questions.

The downloaded data, PostgreSQL cluster, and logs are excluded from Git.
