import json
import os
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import httpx2
import psycopg
from openai import RateLimitError

from airline import QueryPlan
from storage import FileStore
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
        environment = patch.dict(os.environ, {"LLM_PROVIDER": "openai"})
        environment.start()
        self.addCleanup(environment.stop)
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

    def test_public_page_uses_configured_retention(self):
        with patch.dict(
            os.environ,
            {
                "VERCEL": "1",
                "VERCEL_URL": "demo.vercel.app",
                "DATA_RETENTION_DAYS": "30",
            },
        ):
            app = create_app({"TESTING": True}, store=Mock())
            response = app.test_client().get("/", base_url="https://demo.vercel.app")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"30 days", response.data)

    def test_local_retention_removes_expired_runs_feedback_and_failures(self):
        store = FileStore(
            self.directory / "runs", self.directory / "feedback.jsonl", retention_days=2
        )
        store.save_run({"id": "old"})
        store.save_feedback({"run_id": "old", "rating": "helpful", "note": "old"})
        store.save_failure({"id": "old-failure"})
        expired = time.time() - 3 * 86400
        for path in (
            self.directory / "runs/old.json",
            self.directory / "failed-requests/old-failure.json",
        ):
            os.utime(path, (expired, expired))
        self.assertIsNone(store.get_run("old"))
        store.save_run({"id": "recent"})
        self.assertFalse((self.directory / "runs/old.json").exists())
        self.assertFalse((self.directory / "failed-requests/old-failure.json").exists())
        self.assertEqual((self.directory / "feedback.jsonl").read_text(), "")
        self.assertIsNotNone(store.get_run("recent"))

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
        self.service.assert_called_once_with("How many flights?", "few-shot", 25, False)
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
        files = list((self.directory / "failed-requests").glob("*.json"))
        self.assertEqual(len(files), 1)
        failure = json.loads(files[0].read_text())
        self.assertEqual(failure["input"]["question"], "How many?")
        self.assertEqual(failure["http_status"], 503)
        self.assertEqual(failure["error_type"], "OperationalError")
        self.assertNotIn("do-not-show", files[0].read_text())
        self.assertFalse((self.directory / "runs").exists())

    def test_validation_and_oversized_requests_are_logged(self):
        for payload, code in (
            ({"question": ""}, 400),
            ({"question": "x" * 20000}, 413),
        ):
            self.assertEqual(
                self.client.post("/api/ask", json=payload).status_code, code
            )
        failures = [
            json.loads(path.read_text())
            for path in (self.directory / "failed-requests").glob("*.json")
        ]
        self.assertEqual({entry["http_status"] for entry in failures}, {400, 413})
        self.assertEqual(
            next(entry for entry in failures if entry["http_status"] == 413)["input"],
            {},
        )

    def test_failure_storage_outage_preserves_original_response(self):
        with patch(
            "web.FileStore.save_failure",
            side_effect=psycopg.OperationalError("offline"),
        ):
            with self.assertLogs("web", level="ERROR"):
                response = self.client.post("/api/ask", json={"question": ""})
        self.assertEqual(response.status_code, 400)

    def test_unexpected_failure_is_saved_without_exception_details(self):
        self.app.config["PROPAGATE_EXCEPTIONS"] = False
        self.service.side_effect = RuntimeError("private-internal-detail")
        with self.assertLogs("web", level="ERROR"):
            response = self.client.post("/api/ask", json={"question": "How many?"})
        self.assertEqual(response.status_code, 500)
        failure = next((self.directory / "failed-requests").glob("*.json")).read_text()
        self.assertIn("RuntimeError", failure)
        self.assertNotIn("private-internal-detail", failure)

    def test_query_timeout_has_a_useful_message(self):
        message, code = friendly_error(psycopg.errors.QueryCanceled("timeout"))
        self.assertEqual(code, 422)
        self.assertIn("narrowing", message)

    def test_billing_and_rate_limits_have_distinct_messages_and_saved_codes(self):
        for code, status in (
            ("credit_balance_exhausted", 503),
            ("rate_limit_exceeded", 429),
        ):
            with self.subTest(code=code):
                self.service.side_effect = RateLimitError(
                    "private provider details",
                    response=httpx2.Response(
                        429,
                        request=httpx2.Request(
                            "POST", "https://api.openai.com/v1/responses"
                        ),
                        headers={"x-request-id": "test-request"},
                    ),
                    body={"code": code, "message": "private provider details"},
                )
                response = self.client.post("/api/ask", json={"question": code})
                self.assertEqual(response.status_code, status)
                self.assertIn(
                    "credits" if status == 503 else "token rate limit",
                    response.json["error"],
                )
        failures = [
            json.loads(path.read_text())
            for path in (self.directory / "failed-requests").glob("*.json")
        ]
        self.assertEqual(
            {failure["api_error_code"] for failure in failures},
            {"credit_balance_exhausted", "rate_limit_exceeded"},
        )
        self.assertTrue(
            all(failure["api_request_id"] == "test-request" for failure in failures)
        )
        self.assertNotIn("private provider details", json.dumps(failures))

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
            patch("web.create_client"),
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
            self.service.side_effect = answer_question
            response = self.client.post(
                "/api/ask", json={"question": "Example", "summarize": True}
            )
        self.assertEqual(data["status"], "answered")
        self.assertEqual(data["result"]["rows"], [(1,)])
        self.assertEqual(data["warning"], "Summary was incomplete.")

        self.assertEqual(response.status_code, 200)
        failure = json.loads(
            next((self.directory / "failed-requests").glob("*.json")).read_text()
        )
        self.assertEqual(failure["run_id"], response.json["id"])
        self.assertEqual(failure["stage"], "summarize")
        self.assertEqual(failure["sql"], "SELECT 1")

    def test_preflight_clarification_is_saved_without_sql_or_token_usage(self):
        self.service.side_effect = answer_question
        with (
            patch("web.create_client") as client,
            patch("web.connect", return_value=MagicMock()),
            patch(
                "web.inspect_database",
                return_value={"objects": {}, "reference_time": "test"},
            ),
            patch("web.execute_query") as execute,
            patch("web.summarize_result") as summarize,
        ):
            response = self.client.post(
                "/api/ask",
                json={
                    "question": "which airports have most departing ?",
                    "summarize": True,
                },
            )
        self.assertEqual(response.status_code, 200)
        data = response.json
        self.assertEqual(data["status"], "clarification")
        self.assertEqual(data["planning_source"], "policy")
        self.assertEqual(data["usage"], {"input_tokens": 0, "output_tokens": 0})
        self.assertIsNone(data["sql"])
        self.assertIsNone(data["result"])
        self.assertIn("flights", data["answer"])
        self.assertTrue((self.directory / "runs" / f"{data['id']}.json").exists())
        client.return_value.responses.parse.assert_not_called()
        execute.assert_not_called()
        summarize.assert_not_called()


if __name__ == "__main__":
    unittest.main()
