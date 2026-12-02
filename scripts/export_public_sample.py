"""Export a complete, smaller relational sample without changing the source DB."""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from psycopg import sql

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from airline import ROOT, connect
from config import load_local_environment


def export_sample(output, booking_limit):
    if output.exists():
        raise ValueError(f"Refusing to overwrite {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    pg_dump = Path(os.getenv("PG_BIN", "/usr/lib/postgresql/18/bin")) / "pg_dump"
    with connect() as conn:
        env = {
            **os.environ,
            "PGHOST": conn.info.host,
            "PGPORT": str(conn.info.port),
            "PGUSER": conn.info.user,
            "PGDATABASE": conn.info.dbname,
        }
        selected = f"SELECT book_ref FROM bookings.bookings ORDER BY book_ref LIMIT {booking_limit}"
        tables = [
            "airplanes_data",
            "airports_data",
            "routes",
            "seats",
            "flights",
            "bookings",
            "tickets",
            "segments",
            "boarding_passes",
        ]
        ticket_selection = (
            f"SELECT ticket_no FROM bookings.tickets WHERE book_ref IN ({selected})"
        )
        with output.open("wb") as target:
            target.write(
                b"-- Small public testing copy of the MIT-licensed PostgresPro airline demo.\n"
            )
            # Retain the original distribution's copyright and MIT license.
            original = ROOT / "data/demo-20250901-3m.sql"
            if original.exists():
                with original.open("rb") as source:
                    for _ in range(8):
                        target.write(source.readline())
            target.write(
                b"CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;\n"
            )
            target.flush()
            subprocess.run(
                [
                    str(pg_dump),
                    "--schema=bookings",
                    "--schema-only",
                    "--section=pre-data",
                    "--no-owner",
                    "--no-acl",
                ],
                env=env,
                stdout=target,
                check=True,
            )
            for table in tables:
                condition = ""
                if table in ("bookings", "tickets"):
                    condition = f" WHERE book_ref IN ({selected})"
                elif table in ("segments", "boarding_passes"):
                    condition = f" WHERE ticket_no IN ({ticket_selection})"
                query = sql.SQL("SELECT * FROM bookings.{}" + condition).format(
                    sql.Identifier(table)
                )
                target.write(
                    sql.SQL("\nCOPY bookings.{} FROM stdin;\n")
                    .format(sql.Identifier(table))
                    .as_string(conn)
                    .encode()
                )
                with conn.cursor() as cur:
                    with cur.copy(sql.SQL("COPY ({}) TO STDOUT").format(query)) as copy:
                        for block in copy:
                            target.write(block)
                    print(f"{table}: {cur.rowcount} rows", flush=True)
                target.write(b"\\.\n")
            target.flush()
            subprocess.run(
                [
                    str(pg_dump),
                    "--schema=bookings",
                    "--schema-only",
                    "--section=post-data",
                    "--no-owner",
                    "--no-acl",
                ],
                env=env,
                stdout=target,
                check=True,
            )
            target.write(b"\nANALYZE;\n")
    print(f"Created {output} ({output.stat().st_size / 1024**2:.1f} MB)")


if __name__ == "__main__":
    load_local_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bookings", type=int, default=20000)
    parser.add_argument("--output", type=Path, default=ROOT / ".local/public-demo.sql")
    args = parser.parse_args()
    if not 1 <= args.bookings <= 100000:
        parser.error("--bookings must be between 1 and 100000")
    export_sample(args.output, args.bookings)
