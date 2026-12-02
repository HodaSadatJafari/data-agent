"""Import the public sample, create restricted roles, and set Vercel secrets.

Pass a JSON object with admin_url on stdin; secrets are never printed or written
to files. The target database must be a new, empty project dedicated to this demo.
"""

import argparse
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import (
    ROOT,
    llm_key_name,
    llm_model,
    llm_provider,
    load_local_environment,
    retention_days,
)
from storage import BOOTSTRAP_SQL


def create_roles(conn, admin_url):
    reader, writer = "airline_atlas_reader", "airline_atlas_writer"
    params = conninfo_to_dict(admin_url)
    credentials = {}
    for role, schema in ((reader, "bookings"), (writer, "demo_app")):
        if conn.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)
        ).fetchone():
            raise ValueError(
                f"Role {role} already exists. Refusing to replace existing credentials."
            )
        password = secrets.token_urlsafe(32)
        conn.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION"
            ).format(sql.Identifier(role), sql.Literal(password))
        )
        conn.execute(
            sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                sql.Identifier(schema), sql.Identifier(role)
            )
        )
        privilege = (
            sql.SQL("SELECT")
            if role == reader
            else sql.SQL("SELECT, INSERT, UPDATE, DELETE")
        )
        conn.execute(
            sql.SQL("GRANT {} ON ALL TABLES IN SCHEMA {} TO {}").format(
                privilege, sql.Identifier(schema), sql.Identifier(role)
            )
        )
        if role == writer:
            conn.execute(
                sql.SQL(
                    "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA demo_app TO {}"
                ).format(sql.Identifier(role))
            )
        conn.execute(
            sql.SQL("ALTER ROLE {} SET timezone = 'UTC'").format(sql.Identifier(role))
        )
        conn.execute(
            sql.SQL("ALTER ROLE {} SET statement_timeout = '15s'").format(
                sql.Identifier(role)
            )
        )
        credentials[role] = make_conninfo(
            **{**params, "user": role, "password": password}
        )
    conn.execute(
        sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(
            sql.Identifier(reader)
        )
    )
    conn.execute(
        sql.SQL("ALTER ROLE {} SET search_path = bookings, public").format(
            sql.Identifier(reader)
        )
    )
    # Managed providers can forbid custom role parameters. Default the view's
    # translation helper to English without requiring a custom connection GUC.
    conn.execute(
        "CREATE OR REPLACE FUNCTION bookings.lang() RETURNS text LANGUAGE SQL STABLE RETURN coalesce(current_setting('bookings.lang', true), 'en')"
    )
    conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    return {
        "DATABASE_URL": credentials[reader],
        "APP_DATABASE_URL": credentials[writer],
    }


def configure(admin_url, sample):
    params = conninfo_to_dict(admin_url)
    # A hosted URL without a port must not inherit PGPORT=55432 from local .env.
    params.setdefault("port", "5432")
    admin_url = make_conninfo(**params)
    if params.get("host", "").startswith("/") or params.get("host") in (
        "localhost",
        "127.0.0.1",
    ):
        raise ValueError(
            "This provisioning command requires a hosted database, not the local source."
        )
    if params.get("sslmode") not in ("require", "verify-ca", "verify-full"):
        raise ValueError("The hosted admin connection must require TLS.")
    if not os.getenv(llm_key_name()):
        raise ValueError(f"{llm_key_name()} is missing from .env.")
    if not (ROOT / ".vercel/project.json").exists():
        raise ValueError("Run vercel link before configuring production secrets.")
    with psycopg.connect(admin_url, autocommit=True) as conn:
        already_imported = bool(
            conn.execute("SELECT to_regnamespace('bookings')").fetchone()[0]
        )
        if already_imported:
            counts = conn.execute(
                "SELECT (SELECT count(*) FROM bookings.bookings), (SELECT count(*) FROM bookings.flights)"
            ).fetchone()
            if counts != (20000, 21758):
                raise ValueError(
                    "The database contains a different dataset; refusing to overwrite it."
                )
    env = {
        **os.environ,
        "PGHOST": params["host"],
        "PGPORT": params.get("port", "5432"),
        "PGDATABASE": params["dbname"],
        "PGUSER": params["user"],
        "PGPASSWORD": params.get("password", ""),
        "PGSSLMODE": params["sslmode"],
    }
    if not already_imported:
        result = subprocess.run(
            [
                "psql",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "--single-transaction",
                "-f",
                str(sample),
            ],
            env=env,
            capture_output=True,
            text=True,
        )
        if result.returncode:
            # Connection errors can contain credentials. Do not print raw subprocess output.
            raise RuntimeError(
                "The hosted sample import failed. The transaction was rolled back."
            )
    with psycopg.connect(admin_url) as conn:
        conn.execute(BOOTSTRAP_SQL)
        values = create_roles(conn, admin_url)
        # Keep Neon's integration-managed DATABASE_URL unchanged.
        values["AIRLINE_DATABASE_URL"] = values.pop("DATABASE_URL")
        values.update(
            LLM_PROVIDER=llm_provider(),
            APP_RATE_LIMIT_SALT=secrets.token_urlsafe(32),
            PUBLIC_DEMO_LABEL="Public testing sample: 20,000 bookings and their related tickets. Booking amounts and ticket counts describe this smaller sample; airport and flight tables are complete.",
            DEMO_DAILY_LIMIT="200",
            DEMO_VISITOR_DAILY_LIMIT="20",
            DEMO_MINUTE_LIMIT="3",
            DATA_RETENTION_DAYS=str(retention_days()),
        )
        values[llm_key_name()] = os.environ[llm_key_name()]
        values["GROQ_MODEL" if llm_provider() == "groq" else "OPENAI_MODEL"] = (
            llm_model()
        )
        for name, value in values.items():
            secret_names = {
                "APP_DATABASE_URL",
                "AIRLINE_DATABASE_URL",
                "OPENAI_API_KEY",
                "GROQ_API_KEY",
                "APP_RATE_LIMIT_SALT",
            }
            visibility = "--sensitive" if name in secret_names else "--no-sensitive"
            result = subprocess.run(
                [
                    "vercel",
                    "env",
                    "add",
                    name,
                    "production",
                    visibility,
                    "--yes",
                    "--force",
                ],
                input=value,
                capture_output=True,
                text=True,
                cwd=ROOT,
            )
            if result.returncode:
                raise RuntimeError(
                    f"Could not set the Vercel environment variable {name}. New database roles were rolled back."
                )
            print(f"Configured {name}", flush=True)
    print("Hosted sample and production environment are configured.")


if __name__ == "__main__":
    load_local_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-vercel-env", action="store_true")
    parser.add_argument("--from-env-file", type=Path)
    args = parser.parse_args()
    if args.from_env_file:
        load_dotenv(args.from_env_file, override=True)
    if args.from_vercel_env or args.from_env_file:
        admin_url = os.getenv("DATABASE_URL_UNPOOLED") or os.getenv(
            "POSTGRES_URL_NON_POOLING"
        )
        if not admin_url:
            raise ValueError("The Neon integration's unpooled connection is missing.")
    else:
        admin_url = json.loads(sys.stdin.readline())["admin_url"]
    configure(admin_url, ROOT / ".local/public-demo-verified.sql")
