# Vercel deployment

Run commands from the repository root.


Vercel loads `app.py` as the Flask entrypoint. `vercel.json` configures a 180-second
function limit and copies the static assets into `public/static` during the build.
`.vercelignore` excludes local credentials, database files, virtual environments,
and test reports. The full database is not bundled into the deployment.

The public deployment uses a smaller, separate PostgreSQL database. The prepared
sample has 20,000 bookings, 46,011 tickets, 60,770 segments, 38,523 boarding passes,
all 21,758 flights, and the complete lookup tables. A local restore uses about 37 MB
with all eight foreign keys validated, fitting a free hosted PostgreSQL plan.
This changes booking and ticket totals; the interface labels it as a testing sample.
The full local `demo` database is unchanged.

```bash
# Optional: recreate a sample with a fresh output filename.
.venv/bin/python scripts/export_public_sample.py --output .local/new-public-sample.sql

# Authenticate and link the Vercel project.
vercel login
vercel link --yes --project data-agent
```

Create a new, empty hosted PostgreSQL project with TLS. The deployment helper
`scripts/configure_cloud.py` reads a JSON object containing its `admin_url` from
stdin. It imports `.local/public-demo-verified.sql`, creates separate reader and
app-storage roles, and sends production environment variables to Vercel via stdin.
It does not print passwords, write secrets to files, or drop existing tables. The
admin credential is used only for provisioning and is not placed in the web app.
Use the direct/non-pooled hosted connection for this helper and deployment.

Production environment variables:

| Variable | Purpose |
| --- | --- |
| `AIRLINE_DATABASE_URL` | TLS connection for the airline reader role; overrides Neon's integration-managed `DATABASE_URL` |
| `APP_DATABASE_URL` | Separate writer restricted to `demo_app` run/feedback/budget tables |
| `LLM_PROVIDER` | `groq` or `openai`; absent values preserve existing OpenAI deployments |
| `GROQ_API_KEY`, `GROQ_MODEL` | Groq server-side access; default model `openai/gpt-oss-120b` |
| `OPENAI_API_KEY`, `OPENAI_MODEL` | Used only when the provider is OpenAI |
| `APP_RATE_LIMIT_SALT` | Random secret for hashing network identifiers |
| `PUBLIC_DEMO_LABEL` | Explains the reduced sample in the interface |
| `DEMO_MINUTE_LIMIT` | Shared question limit per minute; default 3 |
| `DEMO_DAILY_LIMIT` | Shared question limit per UTC day; default 200 |
| `DEMO_VISITOR_DAILY_LIMIT` | Questions per network identifier per UTC day; default 20 |

Once those are configured:

```bash
vercel deploy --prod --yes
```

To switch an existing deployment to Groq, set `GROQ_API_KEY` as a sensitive
production variable, `LLM_PROVIDER=groq`, and `GROQ_MODEL=openai/gpt-oss-120b`,
then redeploy. Local `.env` files are excluded from Vercel uploads, so a local key
does not configure production automatically. No database migration is needed for
the provider switch. Do not rerun initial database provisioning for this change.
Summaries are off by default; users can enable them in answer settings. No
additional environment variable is required for the per-question summary toggle.

If Vercel marks the integration's connection variables as sensitive, they cannot be
downloaded with `vercel env pull` or `vercel env run`. Copy the direct, non-pooled
connection string from Neon **Connect** into your ignored `.env.local`
as `DATABASE_URL_UNPOOLED`. Then provision without printing the credential:

```bash
.venv/bin/python scripts/configure_cloud.py --from-env-file .env.local
```

The helper preserves the integration-managed `DATABASE_URL` and creates the separate
`AIRLINE_DATABASE_URL` used by generated queries. Never commit the development file.

On Vercel, runs, CSV downloads, feedback, and request budgets use PostgreSQL rather
than instance-local files or locks. The source-IP headers are trusted only on Vercel.
Budget reservations are atomic across instances and occur before model calls.
These are request limits, not a monetary spending cap. Set `DATA_RETENTION_DAYS=7`
in `.env` for local use and in Vercel's environment settings for hosted use.
The default is 7; the value must be a positive integer. The page displays this value.
Expired answers stop being retrievable after that period. Old runs, their feedback,
and failed requests are deleted when a run or failed request is saved; cleanup is
opportunistic, so idle deployments do not delete records on a schedule.

Failed API responses (including validation and rate-limit rejections) are stored
separately in `demo_app.failed_requests`. Failed summaries are also recorded, linked
to the successful run, while their query results remain available. Each record has
the question/settings, HTTP status, processing stage, model, generated SQL when
available, and a user-facing error message. Headers, credentials, and raw exception
messages are not captured.
For model API failures, provider error codes, parameter names, HTTP status, and request
IDs are recorded separately to distinguish billing, throttling, and model settings.
If storage itself is unavailable, the original response is preserved and a failure
ID is written to server logs; the database record cannot be guaranteed during
that outage. Locally, failures use `.local/failed-requests/`.

For an existing Neon deployment, apply the additive storage migration before
deploying this version (do not rerun initial provisioning):

```bash
.venv/bin/python scripts/migrate_storage.py --from-env-file .env.local
```

Set `DATA_RETENTION_DAYS` in Vercel and redeploy for changes to take effect.
The app allows only the configured Vercel hostnames (plus optional
`APP_HOST` for a custom domain). The API key remains on the server.

Deployment checks including the separate sample database:

```bash
AIRLINE_TEST_DB=1 AIRLINE_TEST_CLOUD=1 .venv/bin/python -m unittest discover -s tests -v
```
