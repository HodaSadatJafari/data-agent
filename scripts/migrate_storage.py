"""Upgrade existing app storage without importing data or replacing credentials.

Usage: python scripts/migrate_storage.py --from-env-file .env.local
The file must contain DATABASE_URL_UNPOOLED for an administrator connection.
"""

import argparse
import sys
from pathlib import Path

import psycopg
from dotenv import dotenv_values
from psycopg.conninfo import conninfo_to_dict, make_conninfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from storage import BOOTSTRAP_SQL


def migrate(conn):
    conn.execute(BOOTSTRAP_SQL)
    conn.execute(
        "GRANT SELECT, INSERT, DELETE ON demo_app.failed_requests TO airline_atlas_writer"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-env-file", type=Path, required=True)
    args = parser.parse_args()
    values = dotenv_values(args.from_env_file)
    url = values.get("DATABASE_URL_UNPOOLED")
    if not url:
        raise SystemExit("DATABASE_URL_UNPOOLED is missing from the selected env file.")
    params = conninfo_to_dict(url)
    params.setdefault("port", "5432")
    try:
        with psycopg.connect(make_conninfo(**params), connect_timeout=15) as conn:
            migrate(conn)
    except psycopg.Error:
        # Connection errors may contain credentials; don't echo them to the terminal.
        raise SystemExit(
            "Storage migration failed; the transaction was rolled back."
        ) from None
    print("Storage schema upgraded; existing data and credentials preserved.")
