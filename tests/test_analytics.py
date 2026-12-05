import os
import unittest
from decimal import Decimal
from unittest.mock import MagicMock

import psycopg
import sqlglot
from sqlglot import exp

from airline import ROOT, execute_query, validate_sql
from analytics import AnalyticsError
from web import friendly_error

OBJECTS = {
    name: {}
    for name in (
        "route_metrics",
        "routes",
        "flights",
        "timetable",
        "segments",
        "tickets",
        "bookings",
        "boarding_passes",
        "airports",
    )
}


class AnalyticsValidationTests(unittest.TestCase):
    def test_unsafe_query_is_stopped_before_execution_with_clear_browser_error(self):
        conn = MagicMock()
        with self.assertRaises(AnalyticsError) as caught:
            execute_query(
                conn,
                "SELECT sum(b.total_amount) FROM bookings.bookings b JOIN bookings.tickets t USING(book_ref)",
                OBJECTS,
            )
        conn.transaction.assert_not_called()
        message, status = friendly_error(caught.exception)
        self.assertEqual(status, 422)
        self.assertIn("double-count", message)
        self.assertNotIn("route_metrics", message)

    def test_rejects_observed_revenue_and_temporal_join_errors(self):
        queries = [
            "SELECT sum(b.total_amount) FROM bookings.bookings b JOIN bookings.tickets t USING(book_ref)",
            "SELECT sum(DISTINCT b.total_amount) FROM bookings.bookings b",
            "SELECT sum(s.price) FROM bookings.segments s JOIN bookings.timetable tt USING(flight_id) JOIN bookings.routes r USING(route_no)",
            "WITH r AS (SELECT * FROM bookings.routes) SELECT * FROM r JOIN bookings.flights f USING(route_no)",
            "WITH x AS (SELECT b.total_amount FROM bookings.bookings b JOIN bookings.tickets t USING(book_ref)) SELECT sum(total_amount) FROM x",
        ]
        for query in queries:
            with self.subTest(query=query), self.assertRaises(ValueError):
                validate_sql(query, OBJECTS)

    def test_preserves_booking_and_route_definition_queries(self):
        for query in (
            "SELECT sum(total_amount) FROM bookings.bookings WHERE book_ref IN (SELECT book_ref FROM bookings.tickets GROUP BY book_ref HAVING count(*) > 1)",
            "SELECT route_no, count(*) FROM bookings.routes GROUP BY route_no",
            "SELECT r.route_no, a.airport_name FROM bookings.routes r JOIN bookings.airports a ON a.airport_code=r.departure_airport",
            "SELECT sum(s.price) FROM bookings.segments s JOIN bookings.timetable tt USING(flight_id)",
        ):
            with self.subTest(query=query):
                self.assertTrue(validate_sql(query, OBJECTS))

    def test_cte_shadowing_does_not_replace_user_relation(self):
        query = "WITH route_metrics AS (SELECT 1 AS n) SELECT n FROM route_metrics"
        self.assertEqual(
            validate_sql(query, OBJECTS),
            sqlglot.transpile(query, read="postgres", write="postgres")[0],
        )


@unittest.skipUnless(
    os.getenv("AIRLINE_TEST_CLOUD") == "1", "Enable isolated PostgreSQL fixture tests"
)
class RouteMetricsDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.conn = psycopg.connect(
            host=str(ROOT / ".local/run"),
            port=55432,
            dbname="airline_public_check",
            user="postgres",
        )
        self.addCleanup(self.conn.close)
        # All fixture objects are temporary; closing the connection removes them.
        self.conn.execute("""
            CREATE TEMP TABLE routes (route_no text, validity tstzrange, departure_airport text, arrival_airport text);
            CREATE TEMP TABLE flights (flight_id int PRIMARY KEY, route_no text, scheduled_departure timestamptz);
            CREATE TEMP TABLE airports (airport_code text PRIMARY KEY, airport_name text);
            CREATE TEMP TABLE bookings (book_ref text PRIMARY KEY, book_date timestamptz, total_amount numeric);
            CREATE TEMP TABLE tickets (ticket_no text PRIMARY KEY, book_ref text);
            CREATE TEMP TABLE segments (ticket_no text, flight_id int, price numeric, PRIMARY KEY(ticket_no, flight_id));
            CREATE TEMP TABLE boarding_passes (ticket_no text, flight_id int, PRIMARY KEY(ticket_no, flight_id));
            INSERT INTO airports VALUES ('A','Alpha'), ('B','Beta'), ('C','Gamma');
            INSERT INTO routes VALUES
                ('R1','[2025-01-01,2025-02-01)','A','B'),
                ('R1','[2025-02-01,2025-03-01)','A','B'),
                ('R2','[2025-01-01,2025-03-01)','B','C'),
                ('R3','[2025-01-01,2025-03-01)','C','A');
            INSERT INTO flights VALUES
                (1,'R1','2025-01-10'), (2,'R1','2025-02-10'),
                (3,'R1','2025-02-11'), (4,'R2','2025-01-11'), (5,'R3','2025-01-12');
            CREATE TEMP VIEW timetable AS
                SELECT f.*, r.departure_airport, r.arrival_airport
                FROM pg_temp.flights f JOIN pg_temp.routes r
                    ON r.route_no=f.route_no AND f.scheduled_departure <@ r.validity;
            INSERT INTO bookings VALUES
                ('b1','2025-01-01',600), ('b2','2025-01-01',600), ('b3','2025-01-01',600);
            INSERT INTO tickets VALUES ('a','b1'), ('b','b1'), ('c','b2'), ('d','b3');
            INSERT INTO segments VALUES
                ('a',1,100), ('b',1,100), ('a',3,200),
                ('c',2,600), ('d',2,600), ('a',4,200);
            INSERT INTO boarding_passes VALUES ('a',1), ('b',1), ('a',3), ('c',2), ('a',4);
        """)

    def run_query(self, query):
        expanded = validate_sql(query, OBJECTS)
        # Exercise the SQL returned by validation, including repeat validation
        # used by CLI callers, against independent small PostgreSQL fixtures.
        expanded = validate_sql(expanded, OBJECTS)
        tree = sqlglot.parse_one(expanded, read="postgres")
        for table in tree.find_all(exp.Table):
            if table.db == "bookings":
                table.set("db", exp.to_identifier("pg_temp"))
        return self.conn.execute(tree.sql(dialect="postgres")).fetchall()

    def test_revenue_boarding_and_lead_time_preserve_segment_grain(self):
        rows = self.run_query("""
            SELECT route_no, average_lead_days, total_revenue,
                   boarded_passengers, booked_segments
            FROM bookings.route_metrics ORDER BY route_no
        """)
        self.assertEqual(
            rows,
            [
                ("R1", Decimal("27.80"), Decimal("1600"), 4, 5),
                ("R2", Decimal("10.00"), Decimal("200"), 1, 1),
                ("R3", None, Decimal("0"), 0, 0),
            ],
        )

    def test_ranking_minimum_boardings_and_airport_names(self):
        rows = self.run_query("""
            WITH eligible AS (
                SELECT * FROM bookings.route_metrics WHERE boarded_passengers >= 2
            )
            SELECT origin_name, destination_name,
                   total_revenue / NULLIF(boarded_passengers, 0)
            FROM eligible ORDER BY total_revenue / NULLIF(boarded_passengers, 0) DESC
        """)
        self.assertEqual(rows, [("Alpha", "Beta", Decimal("400"))])

    def test_qualified_columns_aliases_and_repeated_references(self):
        rows = self.run_query("""
            SELECT bookings.route_metrics.total_revenue,
                   second.total_revenue
            FROM bookings.route_metrics
            JOIN bookings.route_metrics AS second USING(route_no, departure_airport, arrival_airport)
            WHERE route_metrics.route_no = 'R1'
        """)
        self.assertEqual(rows, [(Decimal("1600"), Decimal("1600"))])


if __name__ == "__main__":
    unittest.main()
