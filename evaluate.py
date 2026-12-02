"""Compare text-to-SQL approaches using reference query results, without an LLM judge."""

import argparse
import hashlib
import json
import os
import sys
import time
from collections import deque
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import psycopg
import sqlglot
from openai import OpenAI, OpenAIError

from airline import (
    DEFAULT_MODEL,
    ROOT,
    SQL_INSTRUCTIONS,
    connect,
    execute_query,
    generate_plan,
    inspect_database,
)
from config import load_local_environment

ROW_LIMIT = 1000
ERRORS = (ValueError, psycopg.Error, OpenAIError, sqlglot.errors.SqlglotError)


def digest(value):
    text = json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def same_value(left, right):
    numeric = (int, float, Decimal)
    if (
        isinstance(left, numeric)
        and isinstance(right, numeric)
        and not isinstance(left, bool)
        and not isinstance(right, bool)
    ):
        a, b = Decimal(str(left)), Decimal(str(right))
        return a.is_finite() and b.is_finite() and abs(a - b) <= Decimal("0.000001")
    return type(left) is type(right) and left == right


def same_row(left, right):
    return len(left) == len(right) and all(
        same_value(a, b) for a, b in zip(left, right)
    )


def compare_results(expected, actual, ordered=False):
    """Ignore aliases, retain column positions, row multiplicity, NULLs, and requested order."""
    if expected["truncated"] or actual["truncated"]:
        return False, "truncated_result"
    if len(expected["columns"]) != len(actual["columns"]):
        return False, "column_count_mismatch"
    a, b = expected["rows"], actual["rows"]
    if len(a) != len(b):
        return False, "row_count_mismatch"
    if ordered:
        return (
            (True, "match")
            if all(same_row(x, y) for x, y in zip(a, b))
            else (False, "value_or_order_mismatch")
        )
    # Maximum bipartite matching preserves duplicates and handles overlapping
    # numeric tolerances correctly (greedy matching can falsely reject a match).
    edges = [[j for j, y in enumerate(b) if same_row(x, y)] for x in a]
    right_match, left_match = {}, {}
    for i in range(len(a)):
        queue, seen_left, parents = deque([i]), {i}, {}
        free_right = None
        while queue and free_right is None:
            left = queue.popleft()
            for right in edges[left]:
                if right in parents:
                    continue
                parents[right] = left
                if right not in right_match:
                    free_right = right
                    break
                next_left = right_match[right]
                if next_left not in seen_left:
                    seen_left.add(next_left)
                    queue.append(next_left)
        if free_right is None:
            return False, "value_mismatch"
        while free_right is not None:
            left = parents[free_right]
            previous = left_match.get(left)
            right_match[free_right], left_match[left] = left, free_right
            free_right = previous
    return True, "match"


def compare_reports(first, second):
    for field in ("suite_sha256", "database", "reference_sha256", "grading"):
        if first[field] != second[field]:
            raise ValueError(f"Reports are not comparable: different {field}.")
    if first["approach"] == "reference" or second["approach"] == "reference":
        raise ValueError("Compare two candidate runs, not a reference-only report.")
    before = {item["id"]: item for item in first["results"]}
    after = {item["id"]: item for item in second["results"]}
    if set(before) != set(after):
        raise ValueError("Reports have different test cases.")
    fixed = [
        key for key in before if not before[key]["passed"] and after[key]["passed"]
    ]
    regressed = [
        key for key in before if before[key]["passed"] and not after[key]["passed"]
    ]
    print(
        f"Before: {first['summary']['passed']}/{len(before)} | After: {second['summary']['passed']}/{len(after)}"
    )
    print("Fixed:", ", ".join(fixed) or "none")
    print("Regressed:", ", ".join(regressed) or "none")
    for key in before:
        print(f"  {key}: {before[key]['status']} -> {after[key]['status']}")
    return {"fixed": fixed, "regressed": regressed}


def run_evaluation(conn, schema, suite, approach, candidate, previous=None):
    """candidate sees only the question, never reference SQL or expected results."""
    references = {}
    # Validate all reference queries before making any paid model requests.
    for case in suite["cases"]:
        _, expected = execute_query(
            conn, case["reference_sql"], schema["objects"], ROW_LIMIT
        )
        if expected["truncated"]:
            raise ValueError(f"Reference {case['id']} exceeded {ROW_LIMIT} rows.")
        if "known_rows" in case:
            known = {**expected, "rows": case["known_rows"]}
            if not compare_results(known, expected, case["ordered"])[0]:
                raise ValueError(
                    f"Known result for {case['id']} does not match this database."
                )
        references[case["id"]] = expected

    canonical_references = {
        case["id"]: {
            **references[case["id"]],
            "rows": references[case["id"]]["rows"]
            if case["ordered"]
            else sorted(
                references[case["id"]]["rows"],
                key=lambda row: json.dumps(row, default=str),
            ),
        }
        for case in suite["cases"]
    }
    database = {
        "version": schema["version"],
        "reference_time": schema["reference_time"],
        "schema_sha256": digest(schema),
    }
    completed = {}
    if previous:
        for field, value in (
            ("suite_sha256", digest(suite)),
            ("database", database),
            ("reference_sha256", digest(canonical_references)),
            ("approach", approach),
        ):
            if previous[field] != value:
                raise ValueError(f"Cannot resume: different {field}.")
        completed = {
            item["id"]: item
            for item in previous["results"]
            if item["sql"] is not None or item["status"] == "reference_ok"
        }

    results = []
    for case in suite["cases"]:
        if case["id"] in completed:
            results.append(completed[case["id"]])
            print(
                f"{case['id']}: {completed[case['id']]['status']} (reused)", flush=True
            )
            continue
        started = time.monotonic()
        item = {
            "id": case["id"],
            "question": case["question"],
            "tags": case["tags"],
            "reference_sql": case["reference_sql"],
            "expected": references[case["id"]],
            "sql": None,
            "passed": False,
        }
        if candidate is None:
            item.update(status="reference_ok", passed=True)
        else:
            stage = "generation"
            try:
                proposal = candidate(case["id"], case["question"])
                item.update(proposal)
                stage = "query"
                if not item["sql"] or not item["sql"].strip():
                    item["status"] = "no_query"
                else:
                    normalized, actual = execute_query(
                        conn, item["sql"], schema["objects"], ROW_LIMIT
                    )
                    item.update(executed_sql=normalized, actual=actual)
                    item["passed"], item["status"] = compare_results(
                        item["expected"], actual, case["ordered"]
                    )
            except ERRORS as exc:
                item.update(
                    status=f"{stage}_error", error=f"{type(exc).__name__}: {exc}"
                )
        item["elapsed_seconds"] = round(time.monotonic() - started, 3)
        print(f"{case['id']}: {item['status']}", flush=True)
        results.append(item)
    passed = sum(item["passed"] for item in results)
    return {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "suite": suite["name"],
        "suite_sha256": digest(suite),
        "database": database,
        "reference_sha256": digest(canonical_references),
        "approach": approach,
        "grading": {
            "numeric_absolute_tolerance": "0.000001",
            "row_limit": ROW_LIMIT,
            "column_aliases_ignored": True,
            "duplicates_preserved": True,
        },
        "summary": {
            "passed": passed,
            "total": len(results),
            "generation_errors": sum(
                item["status"] == "generation_error" for item in results
            ),
            "query_errors": sum(item["status"] == "query_error" for item in results),
            "accuracy": passed / len(results) if results else 0,
        },
        "results": results,
    }


def main():
    load_local_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", type=Path, default=ROOT / "evals/cases.json")
    parser.add_argument(
        "--approach", choices=["baseline", "few-shot"], default="baseline"
    )
    parser.add_argument("--model", default=os.getenv("OPENAI_MODEL", DEFAULT_MODEL))
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Reuse scored cases in --output; retry requests that failed before producing SQL",
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--reference-only",
        action="store_true",
        help="Validate reference SQL without model calls",
    )
    modes.add_argument(
        "--predictions",
        type=Path,
        help="JSON mapping case IDs to SQL from any approach",
    )
    modes.add_argument("--compare", nargs=2, type=Path, metavar=("BEFORE", "AFTER"))
    args = parser.parse_args()
    if args.compare:
        try:
            compare_reports(*(json.loads(path.read_text()) for path in args.compare))
            return 0
        except (ValueError, KeyError, OSError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
    if not args.output:
        parser.error("--output is required to save a reproducible report")
    if args.output.exists() and not args.resume:
        parser.error(
            "Output already exists; choose a new path to preserve earlier runs"
        )
    try:
        previous = json.loads(args.output.read_text()) if args.resume else None
        suite = json.loads(args.suite.read_text())
        ids = [case["id"] for case in suite["cases"]]
        if not ids or len(ids) != len(set(ids)):
            raise ValueError(
                "The suite must have unique case IDs and at least one case."
            )
        examples = (
            json.loads((ROOT / "evals/examples.json").read_text())
            if args.approach == "few-shot"
            else None
        )
        candidate, approach = None, "reference"
        with connect() as conn:
            schema = inspect_database(conn)
            if args.predictions:
                predictions = json.loads(args.predictions.read_text())
                if not isinstance(predictions, dict) or any(
                    not isinstance(sql, str) for sql in predictions.values()
                ):
                    raise ValueError("Predictions must map case IDs to SQL strings.")
                if set(predictions) - set(ids):
                    raise ValueError("Predictions contain unknown case IDs.")
                candidate = lambda case_id, question: {
                    "sql": predictions.get(case_id, "")
                }
                approach = args.predictions.stem
            elif not args.reference_only:
                if not os.getenv("OPENAI_API_KEY"):
                    raise ValueError(
                        "Set OPENAI_API_KEY in .env or use --reference-only / --predictions."
                    )
                client = OpenAI(timeout=60, max_retries=2)

                def candidate(case_id, question):
                    plan, response = generate_plan(
                        client, args.model, question, schema, examples
                    )
                    return {
                        "sql": plan.sql,
                        "explanation": plan.explanation,
                        "usage": response.usage.model_dump()
                        if response.usage
                        else None,
                    }

                approach = args.approach
            model = (
                args.model if not args.reference_only and not args.predictions else None
            )
            generation = {
                "reasoning_effort": "low",
                "max_output_tokens": 2048,
                "instructions_sha256": digest(SQL_INSTRUCTIONS),
                "examples_sha256": digest(examples) if examples else None,
            }
            if previous and (
                previous["model"] != model or previous["generation"] != generation
            ):
                raise ValueError(
                    "Cannot resume after changing the model or prompting settings."
                )
            report = run_evaluation(conn, schema, suite, approach, candidate, previous)
        report["model"] = (
            args.model if not args.reference_only and not args.predictions else None
        )
        report["generation"] = generation
        if previous:
            report["resumed_from_created_at"] = previous["created_at"]
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, indent=2, default=str, ensure_ascii=False) + "\n"
        )
        print(
            f"\n{report['summary']['passed']}/{len(ids)} passed. Report: {args.output}"
        )
        return 0
    except (*ERRORS, OSError, KeyError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
