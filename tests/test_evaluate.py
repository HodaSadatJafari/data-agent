import contextlib
import io
import unittest
from decimal import Decimal
from unittest.mock import patch

from evaluate import compare_reports, compare_results, run_evaluation


def result(rows, columns=None, truncated=False):
    return {"columns": columns or ["value"], "rows": rows, "truncated": truncated}


class ComparisonTests(unittest.TestCase):
    def clarification_suite(self):
        return {
            "name": "clarification-test",
            "cases": [
                {
                    "id": "airlines",
                    "question": "How many airlines?",
                    "tags": ["unsupported-entity"],
                    "expected_response": "clarification",
                    "explanation_concepts": [
                        ["airline", "شرکت هواپیمایی"],
                        ["not", "نیست"],
                    ],
                }
            ],
        }

    def test_clarifications_empty_responses_and_invented_answers_are_distinct(self):
        cases = [
            (
                {"sql": "", "explanation": "Airline data is not available."},
                "clarification_match",
                True,
            ),
            (
                {
                    "sql": "",
                    "explanation": "اطلاعات شرکت هواپیمایی در این داده‌ها نیست.",
                },
                "clarification_match",
                True,
            ),
            (
                {"sql": "", "explanation": "Please try again."},
                "clarification_mismatch",
                False,
            ),
            ({"sql": "", "explanation": "  "}, "no_response", False),
            (None, "no_response", False),
            (
                {"sql": "SELECT 1", "explanation": "One airline."},
                "unexpected_answer",
                False,
            ),
        ]
        for proposal, status, passed in cases:
            with (
                self.subTest(status=status, proposal=proposal),
                patch("evaluate.execute_query") as execute,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                report = run_evaluation(
                    None,
                    {"objects": {}, "version": "test", "reference_time": "test"},
                    self.clarification_suite(),
                    "test",
                    lambda *_: proposal,
                )
            execute.assert_not_called()
            self.assertEqual(report["results"][0]["status"], status)
            self.assertEqual(report["results"][0]["passed"], passed)
            self.assertEqual(report["summary"]["clarification_passed"], int(passed))
            self.assertEqual(
                report["summary"]["no_responses"], int(status == "no_response")
            )

    def test_answer_case_does_not_accept_clarification_or_candidate_grading_flags(self):
        suite = {
            "name": "test",
            "cases": [
                {
                    "id": "count",
                    "question": "How many?",
                    "tags": [],
                    "reference_sql": "SELECT 2",
                    "ordered": False,
                }
            ],
        }
        for proposal, status in [
            (
                {
                    "sql": "",
                    "explanation": "Which table?",
                    "passed": True,
                    "expected_response": "clarification",
                },
                "unexpected_clarification",
            ),
            ({"sql": ""}, "no_response"),
        ]:
            with (
                self.subTest(status=status),
                patch(
                    "evaluate.execute_query", return_value=("SELECT 2", result([(2,)]))
                ) as execute,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                report = run_evaluation(
                    None,
                    {"objects": {}, "version": "test", "reference_time": "test"},
                    suite,
                    "test",
                    lambda *_: proposal,
                )
            self.assertEqual(execute.call_count, 1)
            self.assertFalse(report["results"][0]["passed"])
            self.assertEqual(report["results"][0]["status"], status)

    def test_resume_retains_scored_clarification_and_empty_response(self):
        schema = {"objects": {}, "version": "test", "reference_time": "test"}
        for proposal in (
            {"sql": "", "explanation": "Airline data is not present."},
            None,
        ):
            with (
                self.subTest(proposal=proposal),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                previous = run_evaluation(
                    None,
                    schema,
                    self.clarification_suite(),
                    "test",
                    lambda *_: proposal,
                )
                resumed = run_evaluation(
                    None,
                    schema,
                    self.clarification_suite(),
                    "test",
                    lambda *_: self.fail("scored outcome was retried"),
                    previous,
                )
            self.assertEqual(resumed["results"], previous["results"])

    def test_output_contract_is_visible_but_gold_and_history_are_not(self):
        suite = {
            "name": "test",
            "cases": [
                {
                    "id": "count",
                    "question": "How many?",
                    "output_contract": "Return one numeric column.",
                    "history": {"outcomes": {"failed": 1}},
                    "tags": [],
                    "reference_sql": "SELECT 2",
                    "ordered": False,
                }
            ],
        }
        seen = []

        def candidate(case_id, question):
            seen.append((case_id, question))
            return {"sql": "SELECT 2"}

        with (
            patch("evaluate.execute_query", return_value=("SELECT 2", result([(2,)]))),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            report = run_evaluation(
                None,
                {"objects": {}, "version": "test", "reference_time": "test"},
                suite,
                "test",
                candidate,
            )
        self.assertEqual(
            seen,
            [
                (
                    "count",
                    "How many?\n\nEvaluation output requirements: Return one numeric column.",
                )
            ],
        )
        self.assertEqual(report["results"][0]["question"], "How many?")
        self.assertTrue(report["results"][0]["passed"])

    def test_aliases_and_unordered_rows_do_not_matter(self):
        self.assertTrue(
            compare_results(result([(1,), (2,)]), result([(2,), (1,)], ["renamed"]))[0]
        )
        self.assertFalse(
            compare_results(result([(1,), (2,)]), result([(2,), (1,)]), ordered=True)[0]
        )

    def test_duplicates_nulls_types_and_column_shape_matter(self):
        for expected, actual in [
            (result([(1,), (1,)]), result([(1,), (2,)])),
            (result([(None,)]), result([(0,)])),
            (result([(1,)]), result([("1",)])),
            (result([(1,)]), result([(True,)])),
            (result([]), result([], ["a", "b"])),
            (result([(1, 2)], ["a", "b"]), result([(2, 1)], ["b", "a"])),
        ]:
            with self.subTest(expected=expected, actual=actual):
                self.assertFalse(compare_results(expected, actual)[0])

    def test_numeric_tolerance_and_non_greedy_matching(self):
        self.assertTrue(
            compare_results(result([(Decimal("10.00"),)]), result([(10,)]))[0]
        )
        self.assertFalse(
            compare_results(result([(Decimal("10.00"),)]), result([(10.01,)]))[0]
        )
        self.assertTrue(
            compare_results(
                result([(Decimal("0"),), (Decimal("0.0000015"),)]),
                result([(Decimal("0.00000075"),), (Decimal("-0.00000075"),)]),
            )[0]
        )

    def test_matching_prefix_never_passes_truncated_result(self):
        self.assertEqual(
            compare_results(result([(1,)]), result([(1,)], truncated=True)),
            (False, "truncated_result"),
        )

    def test_only_question_and_id_are_exposed_to_candidate(self):
        suite = {
            "name": "test",
            "cases": [
                {
                    "id": "count",
                    "question": "How many?",
                    "tags": [],
                    "reference_sql": "SELECT 2",
                    "ordered": False,
                },
            ],
        }
        seen = []

        def candidate(case_id, question):
            seen.append((case_id, question))
            return {"sql": "SELECT 1"}

        with (
            patch(
                "evaluate.execute_query",
                side_effect=[
                    ("SELECT 2", result([(2,)])),
                    ("SELECT 1", result([(1,)])),
                ],
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            report = run_evaluation(
                None,
                {"objects": {}, "version": "test", "reference_time": "test"},
                suite,
                "test",
                candidate,
            )
        self.assertEqual(seen, [("count", "How many?")])
        self.assertEqual(report["summary"]["passed"], 0)
        self.assertEqual(report["results"][0]["status"], "value_mismatch")

    def test_incompatible_reports_cannot_be_compared(self):
        with self.assertRaisesRegex(ValueError, "not comparable"):
            compare_reports({"suite_sha256": "a"}, {"suite_sha256": "b"})

    def test_resume_reuses_scored_cases_and_retries_generation_errors(self):
        suite = {
            "name": "test",
            "cases": [
                {
                    "id": "count",
                    "question": "How many?",
                    "tags": [],
                    "reference_sql": "SELECT 2",
                    "ordered": False,
                },
            ],
        }
        schema = {"objects": {}, "version": "test", "reference_time": "test"}

        def unavailable(case_id, question):
            raise ValueError("temporary generation failure")

        with (
            patch(
                "evaluate.execute_query", return_value=("SELECT 2", result([(2,)]))
            ) as execute,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            failed = run_evaluation(None, schema, suite, "test", unavailable)
            self.assertEqual(failed["summary"]["generation_errors"], 1)
            repaired = run_evaluation(
                None, schema, suite, "test", lambda *_: {"sql": "SELECT 2"}, failed
            )
            self.assertEqual(repaired["summary"]["passed"], 1)
            before = execute.call_count
            reused = run_evaluation(None, schema, suite, "test", unavailable, repaired)
            # Only the reference query was rechecked; no candidate query or API call.
            self.assertEqual(execute.call_count - before, 1)
            self.assertEqual(reused["summary"]["passed"], 1)

    def test_reference_overflow_stops_before_candidate_generation(self):
        suite = {
            "name": "test",
            "cases": [
                {
                    "id": "count",
                    "question": "How many?",
                    "tags": [],
                    "reference_sql": "SELECT 2",
                    "ordered": False,
                },
            ],
        }
        with (
            patch(
                "evaluate.execute_query",
                return_value=("SELECT 2", result([(2,)], truncated=True)),
            ),
            self.assertRaisesRegex(ValueError, "exceeded"),
        ):
            run_evaluation(
                None,
                {"objects": {}},
                suite,
                "test",
                lambda *_: self.fail("candidate was called"),
            )


if __name__ == "__main__":
    unittest.main()
