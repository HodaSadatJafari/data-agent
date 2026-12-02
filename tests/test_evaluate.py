import contextlib
import io
import unittest
from decimal import Decimal
from unittest.mock import patch

from evaluate import compare_reports, compare_results, run_evaluation


def result(rows, columns=None, truncated=False):
    return {"columns": columns or ["value"], "rows": rows, "truncated": truncated}


class ComparisonTests(unittest.TestCase):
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
