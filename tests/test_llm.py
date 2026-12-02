import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx2
from openai import OpenAI

from config import llm_model
from llm import create_client
from web import create_app


class ProviderTests(unittest.TestCase):
    def test_provider_selects_its_own_key_model_and_endpoint(self):
        for provider, model, endpoint in (
            ("groq", "openai/gpt-oss-120b", "https://api.groq.com/openai/v1"),
            ("openai", "gpt-6-luna", "https://api.openai.com/v1"),
        ):
            with (
                self.subTest(provider=provider),
                patch.dict(
                    os.environ,
                    {
                        "LLM_PROVIDER": provider,
                        "GROQ_API_KEY": "groq-test",
                        "OPENAI_API_KEY": "openai-test",
                    },
                    clear=True,
                ),
                patch("llm.OpenAI") as factory,
            ):
                create_client()
                self.assertEqual(llm_model(), model)
                self.assertEqual(
                    factory.call_args.kwargs["api_key"], provider + "-test"
                )
                self.assertEqual(factory.call_args.kwargs["base_url"], endpoint)

    def test_groq_never_falls_back_to_openai_credentials(self):
        with patch.dict(
            os.environ,
            {"LLM_PROVIDER": "groq", "OPENAI_API_KEY": "openai-test"},
            clear=True,
        ):
            with self.assertRaisesRegex(ValueError, "GROQ_API_KEY"):
                create_client()

    def test_groq_wire_format_and_optional_summary_through_web_app(self):
        requests = []

        def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            self.assertEqual(
                str(request.url), "https://api.groq.com/openai/v1/responses"
            )
            self.assertEqual(request.headers["authorization"], "Bearer groq-test")
            self.assertNotIn("store", body)
            self.assertNotIn("include", body)
            self.assertEqual(body["reasoning"], {"effort": "low"})
            structured = (
                body.get("text", {}).get("format", {}).get("type") == "json_schema"
            )
            if structured:
                schema = body["text"]["format"]["schema"]
                self.assertFalse(schema["additionalProperties"])
                content = json.dumps({"sql": "SELECT 1", "explanation": "One."})
            else:
                content = "The result is one."
            return httpx2.Response(
                200,
                json={
                    "id": "resp_test",
                    "object": "response",
                    "created_at": 0,
                    "status": "completed",
                    "model": "openai/gpt-oss-120b",
                    "output": [
                        {
                            "id": "msg_test",
                            "type": "message",
                            "role": "assistant",
                            "status": "completed",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": content,
                                    "annotations": [],
                                }
                            ],
                        }
                    ],
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "total_tokens": 15,
                    },
                },
            )

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(
                os.environ,
                {
                    "LLM_PROVIDER": "groq",
                    "GROQ_API_KEY": "groq-test",
                    "GROQ_MODEL": "openai/gpt-oss-120b",
                },
            ),
            OpenAI(
                api_key="groq-test",
                base_url="https://api.groq.com/openai/v1",
                http_client=httpx2.Client(transport=httpx2.MockTransport(respond)),
            ) as client,
            patch("web.create_client", return_value=client),
            patch("web.connect", return_value=MagicMock()),
            patch(
                "web.inspect_database",
                return_value={"objects": {}, "reference_time": "test"},
            ),
            patch(
                "web.execute_query",
                return_value=(
                    "SELECT 1",
                    {"columns": ["n"], "rows": [[1]], "truncated": False},
                ),
            ),
        ):
            app = create_app(
                {
                    "TESTING": True,
                    "RUNS_DIR": Path(directory) / "runs",
                    "FEEDBACK_FILE": Path(directory) / "feedback.jsonl",
                },
                status_service=lambda: {"database": "connected"},
            )
            browser = app.test_client()
            status = browser.get("/api/status").json
            self.assertEqual(status["provider"], "groq")
            self.assertEqual(status["model"], "openai/gpt-oss-120b")
            self.assertTrue(status["api_configured"])
            page = browser.get("/").text
            self.assertIn("sent to Groq", page)
            self.assertNotIn('id="summarize" type="checkbox" checked', page)
            for summarize, expected_calls in ((False, 1), (True, 2)):
                with self.subTest(summarize=summarize):
                    requests.clear()
                    payload = {"question": "One?"}
                    if summarize:
                        payload["summarize"] = True
                    response = browser.post("/api/ask", json=payload)
                    self.assertEqual(response.status_code, 200, response.json)
                    self.assertEqual(len(requests), expected_calls)
                    self.assertEqual(response.json["provider"], "groq")
                    self.assertEqual(response.json["result"]["rows"], [[1]])
                    self.assertEqual(
                        response.json["usage"]["input_tokens"], 10 * expected_calls
                    )
                    self.assertEqual(response.json["summarize"], summarize)
                    self.assertIsNone(response.json["warning"])
                    if summarize:
                        self.assertEqual(response.json["answer"], "The result is one.")


if __name__ == "__main__":
    unittest.main()
