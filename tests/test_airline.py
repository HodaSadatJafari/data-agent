import contextlib
import io
import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import psycopg

from airline import (
    QueryPlan,
    ask,
    connect,
    execute_query,
    generate_plan,
    inspect_database,
    summarize_result,
    validate_sql,
)

OBJECTS = {
    name: {} for name in ("bookings", "tickets", "flights", "airports", "timetable")
}


class SQLValidationTests(unittest.TestCase):
    def test_model_options_support_gpt4o_without_changing_luna_effort(self):
        for model in ("gpt-4o-mini", "gpt-4o-mini-2024-07-18", "gpt-6-luna"):
            with self.subTest(model=model):
                client = Mock()
                client.responses.parse.return_value.output_parsed = QueryPlan(
                    sql="SELECT 1", explanation="One."
                )
                generate_plan(client, model, "One?", {"objects": {}})
                summarize_result(
                    client,
                    model,
                    "One?",
                    "SELECT 1",
                    {"columns": ["n"], "rows": [[1]]},
                    "One.",
                )
                for call in (
                    client.responses.parse.call_args,
                    client.responses.create.call_args,
                ):
                    self.assertEqual(call.kwargs["model"], model)
                    if model.startswith("gpt-4o"):
                        self.assertNotIn("reasoning", call.kwargs)
                    else:
                        self.assertEqual(call.kwargs["reasoning"], {"effort": "low"})

    def test_analytical_queries(self):
        queries = [
            "SELECT count(*) FROM bookings.flights;",
            "SELECT country, count(*) FROM bookings.airports GROUP BY country ORDER BY 2 DESC LIMIT 5",
            "SELECT date_trunc('month', book_date), sum(total_amount) FROM bookings.bookings GROUP BY 1",
            "SELECT extract(epoch FROM actual_departure - scheduled_departure) / 60 FROM bookings.timetable",
            "SELECT bookings.now()",
            "WITH x AS (SELECT count(*) AS n FROM bookings.flights) SELECT n FROM x",
            "SELECT 1 UNION ALL SELECT 2",
            "SELECT CASE WHEN total_amount > 0 THEN round(total_amount, 2) ELSE 0 END FROM bookings.bookings",
            "SELECT row_number() OVER (ORDER BY book_date) FROM bookings.bookings",
            "SELECT count(*) FROM bookings.flights WHERE actual_departure IS NOT NULL AND (status = 'Arrived' OR status = 'Departed')",
        ]
        for query in queries:
            with self.subTest(query=query):
                self.assertTrue(validate_sql(query, OBJECTS))

    def test_rejects_writes_multiple_statements_and_side_effects(self):
        queries = [
            "DELETE FROM bookings.flights",
            "SELECT 1; DROP TABLE bookings.flights",
            "WITH x AS (DELETE FROM bookings.flights RETURNING *) SELECT * FROM x",
            "SELECT * INTO new_flights FROM bookings.flights",
            "SELECT * FROM bookings.flights FOR UPDATE",
            "SELECT pg_sleep(60)",
            "SELECT set_config('statement_timeout', '0', false)",
            "SELECT pg_notify('channel', 'message')",
            "SELECT pg_catalog.pg_read_file('/etc/passwd')",
            "SELECT * FROM pg_catalog.pg_roles",
            "SELECT * FROM invented_table",
            "SELECT public.now()",
            "COPY bookings.flights TO '/tmp/flights'",
        ]
        for query in queries:
            with self.subTest(query=query), self.assertRaises(ValueError):
                validate_sql(query, OBJECTS)

    def test_agent_passes_schema_and_explains_only_actual_rows(self):
        conn = MagicMock()
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.description = [SimpleNamespace(name="count")]
        cursor.fetchall.return_value = [(21758,)]
        usage = SimpleNamespace(input_tokens=500, output_tokens=50)
        client = Mock()
        client.responses.parse.return_value = SimpleNamespace(
            output_parsed=QueryPlan(
                sql="SELECT count(*) FROM bookings.flights",
                explanation="Count all flights.",
            ),
            usage=usage,
        )
        client.responses.create.return_value = SimpleNamespace(
            status="completed",
            output_text="There are 21,758 flights.",
            usage=usage,
        )
        schema = {"objects": OBJECTS, "version": "test"}
        with (
            contextlib.redirect_stdout(io.StringIO()) as output,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            ask(client, "gpt-6-luna", "How many flights?", schema, conn, 100, True)
        self.assertIn("21,758", output.getvalue())
        self.assertIn(
            '"rows": [[21758]]', client.responses.create.call_args.kwargs["input"]
        )
        self.assertFalse(client.responses.parse.call_args.kwargs["store"])
        self.assertIn(
            '"version": "test"', client.responses.parse.call_args.kwargs["input"]
        )


@unittest.skipUnless(
    os.getenv("AIRLINE_TEST_DB") == "1",
    "Set AIRLINE_TEST_DB=1 for local database checks",
)
class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.conn = connect()
        self.addCleanup(self.conn.close)
        self.schema = inspect_database(self.conn)

    def test_schema_and_known_count(self):
        self.assertEqual(len(self.schema["objects"]), 13)
        self.assertEqual(
            self.schema["objects"]["route_metrics"]["kind"], "application view"
        )
        _, result = execute_query(
            self.conn, "SELECT count(*) FROM bookings.flights", self.schema["objects"]
        )
        self.assertEqual(result["rows"], [(21758,)])
        self.assertFalse(result["truncated"])

    def test_row_cap_does_not_change_aggregate(self):
        _, result = execute_query(
            self.conn,
            "SELECT count(*) FROM bookings.bookings",
            self.schema["objects"],
            1,
        )
        self.assertEqual(result["rows"], [(1292893,)])
        _, result = execute_query(
            self.conn,
            "SELECT airport_code FROM bookings.airports ORDER BY airport_code",
            self.schema["objects"],
            2,
        )
        self.assertEqual(len(result["rows"]), 2)
        self.assertTrue(result["truncated"])

    def test_database_denies_writes_even_when_read_only_default_is_disabled(self):
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            with self.conn.transaction():
                self.conn.execute("SET TRANSACTION READ WRITE")
                # This cannot affect rows even if a future misconfiguration grants DELETE.
                self.conn.execute("DELETE FROM bookings.flights WHERE false")


if __name__ == "__main__":
    unittest.main()
