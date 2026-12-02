"""Local and hosted answer storage, with shared budgets for the public demo."""

import json
import threading
import time
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from config import DEFAULT_RETENTION_DAYS


class DemoLimitReached(Exception):
    pass


class FileStore:
    """Local development storage with the same run/feedback API as PostgresStore."""

    def __init__(self, runs_dir, feedback_file, retention_days=DEFAULT_RETENTION_DAYS):
        self.runs_dir = Path(runs_dir)
        self.feedback_file = Path(feedback_file)
        self.failures_dir = self.runs_dir.parent / "failed-requests"
        self.retention_days = retention_days
        self.feedback_lock = threading.Lock()

    def cleanup(self):
        cutoff = time.time() - self.retention_days * 86400
        expired_runs = set()
        for directory in (self.runs_dir, self.failures_dir):
            for path in directory.glob("*.json"):
                try:
                    if path.stat().st_mtime < cutoff:
                        path.unlink()
                        if directory == self.runs_dir:
                            expired_runs.add(path.stem)
                except FileNotFoundError:
                    pass
        if expired_runs:
            with self.feedback_lock:
                if self.feedback_file.exists():
                    entries = self.feedback_file.read_text().splitlines()
                    self.feedback_file.write_text(
                        "".join(
                            line + "\n"
                            for line in entries
                            if json.loads(line)["run_id"] not in expired_runs
                        )
                    )

    def save_run(self, data):
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        (self.runs_dir / f"{data['id']}.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False)
        )
        self.cleanup()

    def save_failure(self, data):
        self.failures_dir.mkdir(parents=True, exist_ok=True)
        (self.failures_dir / f"{data['id']}.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False)
        )
        self.cleanup()

    def get_run(self, run_id):
        try:
            path = self.runs_dir / f"{run_id}.json"
            if path.stat().st_mtime < time.time() - self.retention_days * 86400:
                return None
            return json.loads(path.read_text())
        except FileNotFoundError:
            return None

    def save_feedback(self, entry):
        self.feedback_file.parent.mkdir(parents=True, exist_ok=True)
        with self.feedback_lock, self.feedback_file.open("a") as output:
            output.write(json.dumps(entry, ensure_ascii=False) + "\n")


class PostgresStore:
    def __init__(
        self,
        url,
        daily_limit=200,
        visitor_daily_limit=20,
        minute_limit=3,
        retention_days=DEFAULT_RETENTION_DAYS,
    ):
        self.url = url
        self.daily_limit = daily_limit
        self.visitor_daily_limit = visitor_daily_limit
        self.minute_limit = minute_limit
        self.retention_days = retention_days

    def cleanup(self, conn):
        for table in ("runs", "failed_requests"):
            conn.execute(
                f"DELETE FROM demo_app.{table} WHERE created_at < now() - %s * interval '1 day'",
                (self.retention_days,),
            )

    def connect(self):
        if not self.url:
            raise ValueError("The hosted demo storage has not been configured yet.")
        return psycopg.connect(
            self.url,
            connect_timeout=10,
            prepare_threshold=None,
            options="-c statement_timeout=10000 -c timezone=UTC",
        )

    def reserve_question(self, visitor):
        # All counters are reserved atomically. A rejection rolls back every
        # counter, and the same database coordinates all Vercel instances.
        with self.connect() as conn:
            minute, day = conn.execute(
                "SELECT to_char(now(), 'YYYY-MM-DD-HH24-MI'), to_char(now(), 'YYYY-MM-DD')"
            ).fetchone()
            budgets = [
                (f"minute:{minute}", self.minute_limit),
                (f"day:{day}", self.daily_limit),
                (f"visitor:{day}:{visitor}", self.visitor_daily_limit),
            ]
            for key, limit in budgets:
                row = conn.execute(
                    """
                    INSERT INTO demo_app.request_budgets (bucket, used) VALUES (%s, 1)
                    ON CONFLICT (bucket) DO UPDATE SET used = demo_app.request_budgets.used + 1
                    WHERE demo_app.request_budgets.used < %s RETURNING used
                """,
                    (key, limit),
                ).fetchone()
                if row is None:
                    if key.startswith("minute:"):
                        raise DemoLimitReached(
                            "The demo is busy. Please wait a minute and try again."
                        )
                    raise DemoLimitReached(
                        "The demo's daily question limit has been reached. Please try again tomorrow."
                    )
            conn.execute(
                "DELETE FROM demo_app.request_budgets WHERE created_at < now() - interval '2 days'"
            )

    def save_run(self, data):
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO demo_app.runs (id, data) VALUES (%s, %s)",
                (data["id"], Jsonb(data)),
            )
            self.cleanup(conn)

    def save_failure(self, data):
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO demo_app.failed_requests (id, data) VALUES (%s, %s)",
                (data["id"], Jsonb(data)),
            )
            self.cleanup(conn)

    def get_run(self, run_id):
        with self.connect() as conn:
            row = conn.execute(
                "SELECT data FROM demo_app.runs WHERE id = %s AND created_at >= now() - %s * interval '1 day'",
                (run_id, self.retention_days),
            ).fetchone()
            return row[0] if row else None

    def save_feedback(self, entry):
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO demo_app.feedback (run_id, rating, note) VALUES (%s, %s, %s)",
                (entry["run_id"], entry["rating"], entry["note"]),
            )


BOOTSTRAP_SQL = """
CREATE SCHEMA IF NOT EXISTS demo_app;
CREATE TABLE IF NOT EXISTS demo_app.runs (
    id text PRIMARY KEY,
    data jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS demo_runs_created ON demo_app.runs(created_at);
CREATE TABLE IF NOT EXISTS demo_app.failed_requests (
    id text PRIMARY KEY,
    data jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS demo_failures_created ON demo_app.failed_requests(created_at);
CREATE TABLE IF NOT EXISTS demo_app.feedback (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id text NOT NULL REFERENCES demo_app.runs(id) ON DELETE CASCADE,
    rating text NOT NULL CHECK (rating IN ('helpful', 'incorrect')),
    note text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS demo_app.request_budgets (
    bucket text PRIMARY KEY,
    used integer NOT NULL CHECK (used > 0),
    created_at timestamptz NOT NULL DEFAULT now()
);
"""
