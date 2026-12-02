import os
import unittest
import uuid
from unittest.mock import Mock, patch

import psycopg

from airline import ROOT, connect
from scripts.configure_cloud import create_roles
from scripts.migrate_storage import migrate
from storage import BOOTSTRAP_SQL, DemoLimitReached, PostgresStore
from tests.test_web import example_answer
from web import create_app


class HostedAppTests(unittest.TestCase):
    def test_database_url_takes_precedence_over_local_socket(self):
        with (
            patch.dict(
                os.environ,
                {
                    "DATABASE_URL": "postgresql://reader:password@example.test/demo?sslmode=require"
                },
            ),
            patch("airline.psycopg.connect") as connection,
        ):
            connect()
        self.assertIn("example.test", connection.call_args.args[0])
        self.assertEqual(connection.call_args.kwargs["port"], "5432")
        self.assertIn(
            "default_transaction_read_only=on", connection.call_args.kwargs["options"]
        )

    def test_restricted_reader_overrides_integration_managed_admin_url(self):
        with (
            patch.dict(
                os.environ,
                {
                    "AIRLINE_DATABASE_URL": "postgresql://reader@example.test/demo",
                    "DATABASE_URL": "postgresql://owner@example.test/demo",
                },
            ),
            patch("airline.psycopg.connect") as connection,
        ):
            connect()
        self.assertIn("reader@", connection.call_args.args[0])

    def test_hosted_answer_persists_without_writing_local_files(self):
        store = Mock()
        with patch.dict(
            os.environ,
            {
                "VERCEL": "1",
                "VERCEL_URL": "demo.vercel.app",
                "APP_RATE_LIMIT_SALT": "test-salt",
            },
        ):
            app = create_app(
                {"TESTING": True}, answer_service=example_answer, store=store
            )
            response = app.test_client().post(
                "/api/ask",
                base_url="https://demo.vercel.app",
                json={"question": "How many?"},
                headers={
                    "Origin": "https://demo.vercel.app",
                    "x-vercel-forwarded-for": "192.0.2.1",
                },
            )
        self.assertEqual(response.status_code, 200)
        store.reserve_question.assert_called_once()
        self.assertNotEqual(store.reserve_question.call_args.args[0], "192.0.2.1")
        store.save_run.assert_called_once()
        self.assertEqual(store.save_run.call_args.args[0]["question"], "How many?")

    def test_shared_rate_limit_prevents_model_call(self):
        store = Mock()
        store.reserve_question.side_effect = DemoLimitReached("Please wait.")
        service = Mock(side_effect=example_answer)
        with patch.dict(os.environ, {"APP_RATE_LIMIT_SALT": "test"}):
            app = create_app({"TESTING": True}, answer_service=service, store=store)
            response = app.test_client().post(
                "/api/ask", json={"question": "How many?"}
            )
        self.assertEqual(response.status_code, 429)
        service.assert_not_called()
        store.save_run.assert_not_called()
        store.save_failure.assert_called_once()
        self.assertEqual(store.save_failure.call_args.args[0]["http_status"], 429)

    def test_hosted_feedback_and_csv_use_shared_store(self):
        store = Mock()
        run = {**example_answer("How many?", "baseline"), "id": uuid.uuid4().hex}
        store.get_run.return_value = run
        app = create_app({"TESTING": True}, store=store)
        client = app.test_client()
        self.assertEqual(client.get(f"/api/runs/{run['id']}/csv").status_code, 200)
        response = client.post(
            "/api/feedback", json={"run_id": run["id"], "rating": "helpful"}
        )
        self.assertEqual(response.status_code, 200)
        store.save_feedback.assert_called_once()


@unittest.skipUnless(
    os.getenv("AIRLINE_TEST_CLOUD") == "1",
    "Enable isolated public-sample database tests",
)
class CloudStoreDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url = f"host={ROOT / '.local/run'} port=55432 dbname=airline_public_check user=postgres"
        with psycopg.connect(cls.url) as conn:
            assert conn.info.dbname == "airline_public_check"
            conn.execute(BOOTSTRAP_SQL)

    def setUp(self):
        # This database was created solely to validate the public deployment sample.
        with psycopg.connect(self.url) as conn:
            conn.execute("DELETE FROM demo_app.request_budgets")

    def test_runs_and_feedback_survive_store_instance_changes(self):
        first, second = PostgresStore(self.url), PostgresStore(self.url)
        run = {
            "id": uuid.uuid4().hex,
            "question": "Count flights",
            "result": {"rows": [[21758]]},
        }
        first.save_run(run)
        self.assertEqual(second.get_run(run["id"]), run)
        second.save_feedback(
            {"run_id": run["id"], "rating": "helpful", "note": "correct"}
        )
        with psycopg.connect(self.url) as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT count(*) FROM demo_app.feedback WHERE run_id=%s",
                    (run["id"],),
                ).fetchone()[0],
                1,
            )

    def test_configurable_retention_expires_runs_feedback_and_failures(self):
        store = PostgresStore(self.url, retention_days=2)
        old_id, failure_id, recent_id = (uuid.uuid4().hex for _ in range(3))
        store.save_run({"id": old_id})
        store.save_run({"id": recent_id})
        store.save_feedback({"run_id": old_id, "rating": "helpful", "note": "old"})
        store.save_failure(
            {"id": failure_id, "http_status": 422, "input": {"question": "Count?"}}
        )
        with psycopg.connect(self.url) as conn:
            conn.execute(
                "UPDATE demo_app.runs SET created_at=now()-interval '3 days' WHERE id=%s",
                (old_id,),
            )
            conn.execute(
                "UPDATE demo_app.runs SET created_at=now()-interval '1 day' WHERE id=%s",
                (recent_id,),
            )
            conn.execute(
                "UPDATE demo_app.failed_requests SET created_at=now()-interval '3 days' WHERE id=%s",
                (failure_id,),
            )
        self.assertIsNone(store.get_run(old_id))
        self.assertIsNotNone(PostgresStore(self.url, retention_days=4).get_run(old_id))
        new_failure = {"id": uuid.uuid4().hex, "http_status": 503}
        store.save_failure(new_failure)
        with psycopg.connect(self.url) as conn:
            self.assertIsNone(
                conn.execute(
                    "SELECT id FROM demo_app.runs WHERE id=%s", (old_id,)
                ).fetchone()
            )
            self.assertIsNone(
                conn.execute(
                    "SELECT id FROM demo_app.feedback WHERE run_id=%s", (old_id,)
                ).fetchone()
            )
            self.assertIsNone(
                conn.execute(
                    "SELECT id FROM demo_app.failed_requests WHERE id=%s", (failure_id,)
                ).fetchone()
            )
            self.assertEqual(
                conn.execute(
                    "SELECT data FROM demo_app.failed_requests WHERE id=%s",
                    (new_failure["id"],),
                ).fetchone()[0],
                new_failure,
            )
        self.assertIsNotNone(store.get_run(recent_id))

    def test_shared_minute_budget_and_atomic_rollback(self):
        first, second = (
            PostgresStore(self.url, minute_limit=1),
            PostgresStore(self.url, minute_limit=1),
        )
        first.reserve_question("visitor-one")
        with self.assertRaises(DemoLimitReached):
            second.reserve_question("visitor-two")
        with psycopg.connect(self.url) as conn:
            values = conn.execute(
                "SELECT used FROM demo_app.request_budgets"
            ).fetchall()
        self.assertEqual(values, [(1,), (1,), (1,)])

    def test_visitor_budget_rolls_back_other_counter_updates(self):
        store = PostgresStore(self.url, minute_limit=100, visitor_daily_limit=1)
        store.reserve_question("same-visitor")
        with self.assertRaises(DemoLimitReached):
            store.reserve_question("same-visitor")
        with psycopg.connect(self.url) as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT max(used) FROM demo_app.request_budgets"
                ).fetchone()[0],
                1,
            )

    def test_runtime_roles_separate_airline_reads_from_app_writes(self):
        with psycopg.connect(self.url) as conn:
            credentials = create_roles(conn, self.url)
            conn.execute(
                "REVOKE ALL ON demo_app.failed_requests FROM airline_atlas_writer"
            )
            migrate(conn)
            migrate(conn)  # Existing deployments can safely re-run the migration.
            self.assertEqual(set(credentials), {"DATABASE_URL", "APP_DATABASE_URL"})
            flights_oid = conn.execute(
                "SELECT 'bookings.flights'::regclass::oid"
            ).fetchone()[0]
            runs_oid = conn.execute("SELECT 'demo_app.runs'::regclass::oid").fetchone()[
                0
            ]
            conn.execute("SET LOCAL ROLE airline_atlas_reader")
            self.assertEqual(
                conn.execute("SELECT count(*) FROM bookings.flights").fetchone()[0],
                21758,
            )
            self.assertFalse(
                conn.execute(
                    "SELECT has_table_privilege(current_user, %s::oid, 'INSERT')",
                    (runs_oid,),
                ).fetchone()[0]
            )
            conn.execute("SET LOCAL ROLE airline_atlas_writer")
            conn.execute(
                "INSERT INTO demo_app.failed_requests (id, data) VALUES (%s, '{}'::jsonb)",
                (uuid.uuid4().hex,),
            )
            self.assertFalse(
                conn.execute(
                    "SELECT has_table_privilege(current_user, %s::oid, 'SELECT,INSERT,UPDATE,DELETE')",
                    (flights_oid,),
                ).fetchone()[0]
            )
            self.assertTrue(
                conn.execute(
                    "SELECT has_table_privilege(current_user, %s::oid, 'INSERT')",
                    (runs_oid,),
                ).fetchone()[0]
            )
            conn.rollback()  # Test credentials and roles never persist.
