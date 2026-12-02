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
| `OPENAI_API_KEY`, `OPENAI_MODEL` | Server-side model access |
| `APP_RATE_LIMIT_SALT` | Random secret for hashing network identifiers |
| `PUBLIC_DEMO_LABEL` | Explains the reduced sample in the interface |
| `DEMO_MINUTE_LIMIT` | Shared question limit per minute; default 3 |
| `DEMO_DAILY_LIMIT` | Shared question limit per UTC day; default 200 |
| `DEMO_VISITOR_DAILY_LIMIT` | Questions per network identifier per UTC day; default 20 |

Once those are configured:

```bash
vercel deploy --prod --yes
```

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
These are request limits, not a monetary spending cap. Expired answers stop being
retrievable after seven days; old runs and their feedback are deleted when a new
run is saved. The app allows only the configured Vercel hostnames (plus optional
`APP_HOST` for a custom domain). The API key remains on the server.

Deployment checks including the separate sample database:

```bash
AIRLINE_TEST_DB=1 AIRLINE_TEST_CLOUD=1 .venv/bin/python -m unittest discover -s tests -v
```
