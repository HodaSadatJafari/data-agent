import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import psycopg

from airline import QueryPlan
from web import answer_question, create_app, friendly_error


def example_answer(*args):
    return {
        "question": args[0],
        "approach": args[1],
        "model": "test-model",
        "explanation": "Count all flights.",
        "answer": "There are 21,758 flights.",
        "sql": "SELECT count(*) FROM bookings.flights",
        "warning": None,
        "result": {
            "columns": ["flight_count"],
            "rows": [[Decimal("21758")]],
            "truncated": False,
        },
        "usage": {"input_tokens": 30, "output_tokens": 10},
        "elapsed_seconds": 1,
        "reference_time": "2025-12-01 00:00:00+00:00",
        "status": "answered",
    }


class WebTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.service = Mock(side_effect=example_answer)
        self.app = create_app(
            {
                "TESTING": True,
                "RUNS_DIR": self.directory / "runs",
                "FEEDBACK_FILE": self.directory / "feedback.jsonl",
            },
            answer_service=self.service,
            status_service=lambda: {"database": "connected"},
        )
        self.client = self.app.test_client()

    def test_page_and_static_assets_load(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Good questions. Clear answers.", response.data)
        for asset in ("app.css", "app.js", "favicon.svg"):
            with self.client.get(f"/static/{asset}") as asset_response:
                self.assertEqual(asset_response.status_code, 200)
        self.assertIn(
            "frame-ancestors 'none'", response.headers["Content-Security-Policy"]
        )

    def test_answer_is_saved_and_can_be_downloaded(self):
        response = self.client.post(
            "/api/ask",
            json={
                "question": "How many flights?",
                "approach": "few-shot",
                "max_rows": 25,
            },
        )
        self.assertEqual(response.status_code, 200)
        data = response.json
        self.service.assert_called_once_with("How many flights?", "few-shot", 25, True)
        self.assertEqual(data["result"]["rows"], [["21758"]])
        self.assertTrue((self.directory / "runs" / f"{data['id']}.json").is_file())
        csv = self.client.get(f"/api/runs/{data['id']}/csv")
        self.assertEqual(csv.status_code, 200)
        self.assertEqual(csv.text, "flight_count\r\n21758\r\n")

    def test_feedback_is_linked_to_the_saved_answer(self):
        run = self.client.post("/api/ask", json={"question": "How many flights?"}).json
        response = self.client.post(
            "/api/feedback",
            json={
                "run_id": run["id"],
                "rating": "incorrect",
                "note": "I expected only arrived flights.",
            },
        )
        self.assertEqual(response.json, {"saved": True})
        entry = json.loads((self.directory / "feedback.jsonl").read_text())
        self.assertEqual(entry["run_id"], run["id"])
        self.assertEqual(entry["rating"], "incorrect")

    def test_invalid_inputs_never_call_the_model(self):
        for payload in (
            {"question": " "},
            {"question": "x" * 2001},
            {"question": "valid", "max_rows": True},
            {"question": "valid", "max_rows": 101},
            {"question": "valid", "approach": "unknown"},
            {"question": "valid", "summarize": "false"},
            [],
        ):
            with self.subTest(payload=payload):
                self.assertEqual(
                    self.client.post("/api/ask", json=payload).status_code, 400
                )
        self.service.assert_not_called()

    def test_cross_origin_and_large_requests_are_rejected(self):
        self.assertEqual(
            self.client.post(
                "/api/ask",
                json={"question": "valid"},
                headers={"Origin": "https://other.example"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post("/api/ask", data="question=valid").status_code, 415
        )
        self.assertEqual(
            self.client.post("/api/ask", json={"question": "x" * 20000}).status_code,
            413,
        )
        self.service.assert_not_called()

    def test_connection_errors_do_not_expose_internal_credentials(self):
        self.service.side_effect = psycopg.OperationalError("password=do-not-show")
        response = self.client.post("/api/ask", json={"question": "How many?"})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("do-not-show", response.text)
        self.assertIn("unavailable", response.json["error"])

    def test_query_timeout_has_a_useful_message(self):
        message, code = friendly_error(psycopg.errors.QueryCanceled("timeout"))
        self.assertEqual(code, 422)
        self.assertIn("narrowing", message)

    def test_unknown_run_is_not_found(self):
        self.assertEqual(self.client.get("/api/runs/not-a-uuid/csv").status_code, 404)
        self.assertEqual(
            self.client.post(
                "/api/feedback", json={"run_id": "../other", "rating": "helpful"}
            ).status_code,
            404,
        )

    def test_spreadsheet_formulas_are_escaped_in_csv(self):
        data = example_answer("Example", "baseline")
        data["result"] = {"columns": ["text"], "rows": [["=1+1"]], "truncated": False}
        self.service.side_effect = lambda *_: data
        run = self.client.post("/api/ask", json={"question": "Example"}).json
        csv = self.client.get(f"/api/runs/{run['id']}/csv")
        self.assertIn("'=1+1", csv.text)

    def test_summary_failure_preserves_successful_query_results(self):
        response = Mock(usage=None)
        with (
            patch.dict("os.environ", {"OPENAI_API_KEY": "test-only"}),
            patch("web.OpenAI"),
            patch("web.connect", return_value=MagicMock()),
            patch(
                "web.inspect_database",
                return_value={"objects": {}, "reference_time": "test"},
            ),
            patch(
                "web.generate_plan",
                return_value=(QueryPlan(sql="SELECT 1", explanation="One."), response),
            ),
            patch(
                "web.execute_query",
                return_value=(
                    "SELECT 1",
                    {"columns": ["n"], "rows": [(1,)], "truncated": False},
                ),
            ),
            patch(
                "web.summarize_result",
                side_effect=ValueError("Summary was incomplete."),
            ),
        ):
            data = answer_question("Example", "baseline", 50, True)
        self.assertEqual(data["status"], "answered")
        self.assertEqual(data["result"]["rows"], [(1,)])
        self.assertEqual(data["warning"], "Summary was incomplete.")


if __name__ == "__main__":
    unittest.main()
