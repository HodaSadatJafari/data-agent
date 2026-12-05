import contextlib
import io
import unittest
from unittest.mock import Mock

from airline import QueryPlan, ask, generate_plan
from planning import clarification_for_question


class ClarificationPolicyTests(unittest.TestCase):
    def test_missing_units_and_measures_do_not_call_model(self):
        for question in (
            "which airports have most departing ?",
            "Which airport has the most arriving?",
            "give me the analytics of bookings in the last month",
            "Show daily flight statistics.",
            "آمار رزروها در ماه گذشته را بده",
            "کدام فرودگاه بیشترین ورود را دارد؟",
        ):
            with self.subTest(question=question):
                client = Mock()
                plan, response = generate_plan(client, "test", question, {})
                self.assertEqual(plan.sql, "")
                self.assertTrue(plan.explanation.strip())
                self.assertIsNone(response)
                client.responses.parse.assert_not_called()

    def test_explicit_metrics_and_entities_remain_model_questions(self):
        for question in (
            "which airports have most departing flights?",
            "Which airports have the most departing passengers?",
            "Give me booking analytics: count and total amount per day last month.",
            "Show revenue statistics by route.",
            "What is the average signed departure delay?",
            "به چه مکان هایی بیشترین فرود وجود داره؟",
            "تعداد رزروها و مجموع مبلغ را روزانه نشان بده",
        ):
            with self.subTest(question=question):
                self.assertIsNone(clarification_for_question(question))
                client = Mock()
                client.responses.parse.return_value.output_parsed = QueryPlan(
                    sql="SELECT 1", explanation="Test."
                )
                generate_plan(client, "test", question, {})
                client.responses.parse.assert_called_once()

    def test_cli_clarification_skips_sql_and_summary(self):
        client, conn = Mock(), Mock()
        with (
            contextlib.redirect_stdout(io.StringIO()) as output,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            ask(client, "test", "give me booking analytics", {}, conn, 50, True)
        self.assertIn("Which metrics", output.getvalue())
        client.responses.parse.assert_not_called()
        client.responses.create.assert_not_called()
        conn.transaction.assert_not_called()
