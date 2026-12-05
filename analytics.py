"""Application-owned analytical relations and checks for known aggregation errors."""

from hashlib import sha256

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope


class AnalyticsError(ValueError):
    """A generated query matches a known double-counting pattern."""


# timetable resolves route validity. Every subsequent join preserves the
# (ticket_no, flight_id) segment key, including the optional boarding record.
ROUTE_METRICS_SQL = """
SELECT tt.route_no, tt.departure_airport, tt.arrival_airport,
       origin.airport_name AS origin_name,
       destination.airport_name AS destination_name,
       ROUND(AVG(EXTRACT(EPOCH FROM
           (tt.scheduled_departure - b.book_date)) / 86400), 2)
           AS average_lead_days,
       COALESCE(SUM(s.price), 0) AS total_revenue,
       COUNT(bp.ticket_no) AS boarded_passengers,
       COUNT(s.ticket_no) AS booked_segments
FROM bookings.timetable AS tt
LEFT JOIN bookings.segments AS s ON s.flight_id = tt.flight_id
LEFT JOIN bookings.tickets AS t ON t.ticket_no = s.ticket_no
LEFT JOIN bookings.bookings AS b ON b.book_ref = t.book_ref
LEFT JOIN bookings.boarding_passes AS bp
    ON bp.ticket_no = s.ticket_no AND bp.flight_id = s.flight_id
JOIN bookings.airports AS origin ON origin.airport_code = tt.departure_airport
JOIN bookings.airports AS destination ON destination.airport_code = tt.arrival_airport
GROUP BY tt.route_no, tt.departure_airport, tt.arrival_airport,
         origin.airport_name, destination.airport_name
"""

ROUTE_METRICS = {
    "kind": "application view",
    "definition_sha256": sha256(ROUTE_METRICS_SQL.encode()).hexdigest(),
    "description": (
        "Use this relation for route revenue, booking lead time and boarded passengers. "
        "One row per (route_no, departure_airport, arrival_airport) present in timetable, "
        "including routes without booked segments. Revenue includes all booked segments, "
        "whether boarded or not. No currency is inferred."
    ),
    "columns": [
        {"name": name, "type": dtype, "description": description}
        for name, dtype, description in (
            ("route_no", "text", "Route number"),
            ("departure_airport", "text", "Origin airport code"),
            ("arrival_airport", "text", "Destination airport code"),
            ("origin_name", "text", "English origin airport name"),
            ("destination_name", "text", "English destination airport name"),
            (
                "average_lead_days",
                "numeric",
                "Mean departure minus booking time in days per booked segment; NULL without bookings",
            ),
            (
                "total_revenue",
                "numeric",
                "Sum of segment prices, each ticket/flight once; zero without bookings",
            ),
            (
                "boarded_passengers",
                "bigint",
                "Boarded ticket/flight count, not distinct people across flights",
            ),
            ("booked_segments", "bigint", "Booked ticket/flight count"),
        )
    ],
}


def _base_tables(scope, seen=None):
    seen = set() if seen is None else seen
    if id(scope) in seen:
        return set()
    seen.add(id(scope))
    tables = set()
    for _, source in scope.selected_sources.values():
        if isinstance(source, Scope):
            tables.update(_base_tables(source, seen))
        else:
            tables.add(source.name)
    return tables


def validate_analytics(tree):
    """Reject observed unsafe patterns, not a general semantic SQL proof."""
    for scope in traverse_scope(tree):
        tables = _base_tables(scope)
        if (
            scope.expression.args.get("joins")
            and "routes" in tables
            and tables.intersection(
                {"flights", "timetable", "segments", "boarding_passes", "route_metrics"}
            )
        ):
            raise AnalyticsError(
                "Use timetable for flight/route joins; routes has historical validity periods."
            )
        for aggregate in scope.find_all(exp.Sum):
            columns = list(aggregate.find_all(exp.Column))
            if not any(column.name == "total_amount" for column in columns):
                continue
            if isinstance(aggregate.this, exp.Distinct):
                raise AnalyticsError(
                    "SUM(DISTINCT total_amount) merges different bookings with equal amounts."
                )
            if "bookings" in tables and tables.intersection(
                {"tickets", "segments", "boarding_passes"}
            ):
                raise AnalyticsError(
                    "Do not sum booking totals after ticket/segment joins. "
                    "Use route_metrics.total_revenue for route revenue, or aggregate bookings separately."
                )


def expand_analytics(tree):
    """Compile the virtual relation to SQL without creating database objects."""
    for scope in traverse_scope(tree):
        for _, source in scope.selected_sources.values():
            if isinstance(source, exp.Table) and source.name == "route_metrics":
                for column in scope.columns:
                    if column.db == "bookings" and column.table == source.name:
                        column.set("db", None)
                definition = sqlglot.parse_one(ROUTE_METRICS_SQL, read="postgres")
                source.replace(
                    exp.Subquery(
                        this=definition,
                        alias=source.args.get("alias")
                        or exp.TableAlias(this=exp.to_identifier(source.name)),
                    )
                )
    return tree
