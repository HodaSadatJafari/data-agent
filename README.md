# Airline Atlas

Ask questions about airline data, inspect generated PostgreSQL queries, and compare
text-to-SQL approaches against reference results.

**[Try the public demo](https://data-agent-mocha.vercel.app)**

The public Neon sample contains 20,000 bookings and all 21,758 flights. The full
local database has 1,292,893 bookings and 2,973,937 tickets. These are separate
datasets; booking and ticket totals differ. The source is the MIT-licensed
[Postgres Professional airline demo](https://postgrespro.com/community/demodb),
version `PostgresPro 2025-09-01 (91 days)`.

## Local setup

Requires Python 3.12 and PostgreSQL 18. The database helper defaults to binaries in
`/usr/lib/postgresql/18/bin`; set `PG_BIN` to use another installation.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
```

Create a [Groq API key](https://console.groq.com/keys) and add it to `.env`:

```dotenv
LLM_PROVIDER=groq
GROQ_API_KEY=your-key-here
GROQ_MODEL=openai/gpt-oss-120b
```

To use OpenAI instead, set `LLM_PROVIDER=openai`, `OPENAI_API_KEY`, and
`OPENAI_MODEL` (default `gpt-6-luna`). Existing configurations without
`LLM_PROVIDER` continue to use OpenAI. Each provider uses only its own API key;
there is no automatic fallback to a paid provider. Existing process environment
variables take precedence over `.env`.

Put the extracted `demo-20250901-3m.sql` in `data/`, then initialize the database:

```bash
bash scripts/db.sh start
bash scripts/db.sh load
.venv/bin/python airline.py --check-db
```

`load` refuses to overwrite an existing `demo` database. The server uses a private
Unix socket at `.local/run`, port identifier `55432`, with TCP disabled. The local
socket uses trust authentication inside a directory restricted to your OS user.
The app connects as the read-only `airline_reader` role.

## Environment files

| File | Purpose |
| --- | --- |
| `.env.example` | Committed template containing no credentials |
| `.env` | Local app settings: API key and local PostgreSQL connection |
| `.env.local` | Optional Neon/Vercel credentials, loaded only when explicitly provisioning |
| Vercel project environment | Production configuration and secrets |

You do **not** need `.env.development.local` as well as `.env.local`. The duplicate
development file was archived under ignored `.local/env-backups/`. A separate
`.env.deployment.local` is also unnecessary.

Normal app commands load only `.env`, so adding cloud provisioning credentials to
`.env.local` does not silently switch local development to Neon. Provisioning reads
that file explicitly with `--from-env-file .env.local`. Keep real environment files
out of Git; Vercel uploads exclude them too.

## Use the app

```bash
# Browser interface: http://127.0.0.1:8000
.venv/bin/python web.py

# Command-line questions
.venv/bin/python airline.py 'How many flights are there?'
.venv/bin/python airline.py --summary 'How many bookings are there?'

# Inspect or query the database without calling a model
.venv/bin/python airline.py --schema
.venv/bin/python airline.py --sql 'SELECT count(*) FROM bookings.flights'
```

The browser supports example questions, results, CSV downloads, expandable SQL,
dataset browsing, recent questions, and feedback. Each question is independent.
The standard approach uses schema and question; the example-guided approach adds
two demonstration queries.

Written answer summaries are **off by default** in the browser, API, and CLI.
Enable **Include a written answer** under answer settings, send `"summarize": true`
to `/api/ask`, or pass `--summary` on the CLI to make the extra model call. SQL,
results, and CSV downloads work with summaries off; only the question and schema
are sent to the model. `--no-summary` remains supported.

Change `GROQ_MODEL` or `OPENAI_MODEL` for the selected provider locally or in
Vercel's production environment (then redeploy). GPT-OSS and OpenAI reasoning
models use low effort; `gpt-4o-mini` omits the unsupported reasoning setting.
API credits and token/request limits apply independently of the app's own limits.
Each summarized answer uses two model calls; a result-only answer uses one.

Schema metadata and your question are sent to the configured provider. Written answers also send
the returned rows. Queries are validated SELECT statements over `bookings`, with
read-only transactions, a 15-second query timeout, and at most 100 displayed rows.
Inspect important answers: successful execution does not guarantee correct SQL.

Local runs and feedback live in `.local/web-runs/` and `.local/feedback.jsonl`.
The hosted version stores them in PostgreSQL and applies shared request limits.
Set `DATA_RETENTION_DAYS=7` in `.env` to configure retention. Failed requests are
saved separately in `.local/failed-requests/` locally and in
`demo_app.failed_requests` on Vercel. Existing deployments need the storage
migration described in the deployment instructions.

## Evaluate and develop

See [evaluation instructions](docs/evaluation.md) for the eight reference cases,
three route regressions, 15 user-question cases (including failures and
clarifications), model/approach comparisons, offline predictions, and resumable reports.
Incomplete airport rankings and analytics requests without named metrics trigger
a preflight clarification before SQL generation. Explicit metrics and counted
entities continue through the model. Clarifications save zero model token usage.
See [deployment instructions](docs/deployment.md) for Neon provisioning and Vercel.

```bash
.venv/bin/python -m unittest discover -s tests -v

# Also exercise the full local database and the isolated public-sample test DB
AIRLINE_TEST_DB=1 AIRLINE_TEST_CLOUD=1 .venv/bin/python -m unittest discover -s tests -v
```

`pyproject.toml` and `uv.lock` define the Python environment, including Ruff in the
development group. With a current `uv`, use `uv sync --frozen` to install it.
`requirements.txt` provides the equivalent runtime dependencies for pip users.

```bash
uv run ruff format .
uv run ruff check --select I,F401 .
```

## Database notes

- Use `timetable` to join flights with routes; route validity periods matter.
- For route financial/boarding analytics, use the application-provided
  `bookings.route_metrics` relation. It sums segment prices once per ticket/flight,
  counts boardings once per ticket/flight, and averages booking lead time in days
  per booked segment. Revenue includes unboarded segments. It includes scheduled
  routes without bookings (zero revenue/boardings, NULL lead time), with one row
  per route number and origin/destination codes.
- `route_metrics` is expanded into a tested subquery by the SQL executor; it is
  not a physical database view and requires no migration. Returned SQL shows the
  expanded definition. Its definition fingerprint is included in schema metadata
  so evaluations cannot silently compare different metric implementations.
- Validation rejects raw `routes` joins to flight data, sums of booking totals across
  ticket/segment joins, and `SUM(DISTINCT total_amount)`. Use `timetable`, segment
  prices, or a separate booking aggregation instead. These targeted checks do
  not establish correctness of arbitrary generated SQL.
- Use the English `airports` and `airplanes` views for translated names.
- Relative-date questions use `bookings.now()`, whose reference time is
  `2025-12-01 00:00:00 UTC`.
- Manage the local server with `bash scripts/db.sh status`, `psql`, or `stop`.

Source layout: `airline.py` contains SQL generation and execution, `web.py` the
Flask interface, `storage.py` persistence, `config.py` shared settings, `llm.py`
provider configuration, `analytics.py` the trusted route relation and aggregation
checks, and `evaluate.py`
the comparison runner. Provisioning and export helpers live in
`scripts/`. Database dumps, credentials, caches, and reports are ignored by Git.
