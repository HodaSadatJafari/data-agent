"""Local browser interface for the airline data explorer. Run: python web.py"""

import argparse
import csv
import hashlib
import hmac
import io
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone

import psycopg
import sqlglot
from flask import (
    Flask,
    Response,
    g,
    has_request_context,
    jsonify,
    render_template,
    request,
)
from openai import (
    AuthenticationError,
    BadRequestError,
    OpenAIError,
    RateLimitError,
)
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from airline import (
    ROOT,
    connect,
    execute_query,
    generate_plan,
    inspect_database,
    summarize_result,
)
from analytics import AnalyticsError
from config import (
    llm_key_name,
    llm_label,
    llm_model,
    llm_provider,
    load_local_environment,
    retention_days,
)
from llm import create_client
from storage import DemoLimitReached, FileStore, PostgresStore


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def request_stage(stage, **details):
    if has_request_context():
        g.failure_context.update(stage=stage, **details)


def api_error_details(exc):
    """Capture provider identifiers without saving raw errors or credentials."""
    if not isinstance(exc, OpenAIError):
        return {}
    details = {}
    for source, target in (
        ("code", "api_error_code"),
        ("param", "api_error_param"),
        ("request_id", "api_request_id"),
        ("status_code", "api_status"),
    ):
        value = getattr(exc, source, None)
        if isinstance(value, (str, int)):
            details[target] = value[:200] if isinstance(value, str) else value
    return details


def friendly_error(exc):
    provider = llm_label()
    if isinstance(exc, AnalyticsError):
        return (
            "The generated query could double-count amounts or passengers, so it was not run. "
            "Please try rephrasing your question.",
            422,
        )
    if isinstance(exc, RateLimitError):
        if exc.code in (
            "credit_balance_exhausted",
            "insufficient_quota",
            "billing_hard_limit_reached",
            "organization_spend_limit_exceeded",
            "organization_usage_limit_exceeded",
        ):
            return (
                f"The {provider} API has no available credits or has reached its usage limit. "
                "Ask the app owner to check API billing and limits; waiting alone will not fix this.",
                503,
            )
        return (
            f"The {provider} API request or token rate limit has been reached. "
            "Try again later or ask the app owner to check API limits.",
            429,
        )
    if isinstance(exc, BadRequestError) and exc.code == "unsupported_parameter":
        return (
            "The selected model does not support one of the request settings. "
            "Ask the app owner to check the model configuration.",
            502,
        )
    if isinstance(exc, AuthenticationError):
        return (
            f"The API key was not accepted. Ask the app owner to check the {provider} configuration.",
            503,
        )
    if isinstance(exc, psycopg.errors.QueryCanceled):
        return (
            "That query took too long. Try narrowing the date range or asking a simpler question.",
            422,
        )
    if isinstance(exc, psycopg.OperationalError):
        return (
            "The airline database is unavailable. Please try again shortly or contact the app owner.",
            503,
        )
    if isinstance(exc, psycopg.Error):
        return "The generated query could not run. Try rephrasing your question.", 422
    if isinstance(exc, OpenAIError):
        return (
            f"The {provider} model could not finish this request. Please try again shortly.",
            502,
        )
    if isinstance(exc, sqlglot.errors.SqlglotError):
        return (
            "The model returned SQL that could not be understood. Try rephrasing your question.",
            422,
        )
    return str(exc), 422


def answer_question(question, approach, max_rows, summarize):
    model = llm_model()
    examples = (
        json.loads((ROOT / "evals/examples.json").read_text())
        if approach == "few-shot"
        else None
    )
    started = time.monotonic()
    client = create_client()
    usage = {"input_tokens": 0, "output_tokens": 0}

    def add_usage(response):
        if response is not None and response.usage:
            usage["input_tokens"] += response.usage.input_tokens
            usage["output_tokens"] += response.usage.output_tokens

    request_stage("database")
    with connect() as conn:
        schema = inspect_database(conn)
        request_stage("generate_sql")
        plan, response = generate_plan(client, model, question, schema, examples)
        add_usage(response)
        data = {
            "question": question,
            "approach": approach,
            "model": model,
            "provider": llm_provider(),
            "summarize": summarize,
            "explanation": plan.explanation,
            "sql": None,
            "result": None,
            "answer": plan.explanation,
            "warning": None,
            "usage": usage,
            "planning_source": "policy" if response is None else "model",
            "reference_time": schema["reference_time"],
            "status": "clarification",
        }
        if plan.sql.strip():
            request_stage("execute_sql", sql=plan.sql)
            query, result = execute_query(conn, plan.sql, schema["objects"], max_rows)
            data.update(sql=query, result=result, status="answered")
            if summarize and len(json.dumps(result, default=str)) <= 24000:
                try:
                    request_stage("summarize", sql=query)
                    summary = summarize_result(
                        client, model, question, query, result, plan.explanation
                    )
                    add_usage(summary)
                    if summary.status != "completed" or not summary.output_text:
                        raise ValueError(
                            "The answer summary was incomplete. You can still inspect the data below."
                        )
                    data["answer"] = summary.output_text
                except (OpenAIError, ValueError) as exc:
                    data["warning"] = friendly_error(exc)[0]
                    if has_request_context():
                        g.summary_failure = {
                            **g.failure_context,
                            "error_type": type(exc).__name__,
                            "error": data["warning"],
                            **api_error_details(exc),
                        }
                    data["answer"] = (
                        "The query completed. Review the results below; an answer summary is unavailable."
                    )
            elif summarize:
                data["answer"] = "The query completed. Review the results below."
                data["warning"] = (
                    "The result is too large to summarize. Try requesting fewer columns or a smaller result."
                )
            else:
                data["answer"] = "The query completed. Explore the results below."
        data["elapsed_seconds"] = round(time.monotonic() - started, 2)
        return data


def database_status():
    with connect() as conn:
        schema = inspect_database(conn)
        bookings, flights = conn.execute(
            "SELECT (SELECT count(*) FROM bookings.bookings), (SELECT count(*) FROM bookings.flights)"
        ).fetchone()
    return {
        "database": "connected",
        "bookings": bookings,
        "flights": flights,
        "version": schema["version"],
        "reference_time": schema["reference_time"],
        "objects": schema["objects"],
    }


def create_app(config=None, answer_service=None, status_service=None, store=None):
    load_local_environment()
    app = Flask(__name__)
    app.config.update(
        MAX_CONTENT_LENGTH=16 * 1024,
        RUNS_DIR=ROOT / ".local/web-runs",
        FEEDBACK_FILE=ROOT / ".local/feedback.jsonl",
        DATA_RETENTION_DAYS=retention_days(),
        TRUSTED_HOSTS=["localhost", "127.0.0.1", "[::1]"],
    )
    if config:
        app.config.update(config)
    hosted = os.getenv("VERCEL") == "1"
    if hosted:
        domains = [
            os.getenv(key)
            for key in ("VERCEL_URL", "VERCEL_PROJECT_PRODUCTION_URL", "APP_HOST")
        ]
        app.config["TRUSTED_HOSTS"] = [domain for domain in domains if domain]
        app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1)
        store = store or PostgresStore(
            os.getenv("APP_DATABASE_URL"),
            int(os.getenv("DEMO_DAILY_LIMIT", "200")),
            int(os.getenv("DEMO_VISITOR_DAILY_LIMIT", "20")),
            int(os.getenv("DEMO_MINUTE_LIMIT", "3")),
            retention_days=app.config["DATA_RETENTION_DAYS"],
        )
    serve_answer = answer_service or answer_question
    serve_status = status_service or database_status
    request_lock = threading.Lock()
    run_store = store or FileStore(
        app.config["RUNS_DIR"],
        app.config["FEEDBACK_FILE"],
        retention_days=app.config["DATA_RETENTION_DAYS"],
    )

    @app.before_request
    def check_origin():
        g.request_started = time.monotonic()
        g.failure_context = {"stage": "validation"}
        if request.method == "POST":
            if request.headers.get("Origin") not in (
                None,
                request.host_url.rstrip("/"),
            ):
                return jsonify(
                    error="This request must come from the app's own page."
                ), 403
            if not request.is_json:
                return jsonify(error="Send an application/json request."), 415

    @app.after_request
    def headers(response):
        if request.path.startswith("/api/") and (
            response.status_code >= 400 or getattr(g, "summary_failure", None)
        ):
            payload = {}
            try:
                body = request.get_json(silent=True) if request.is_json else None
                if isinstance(body, dict):
                    for key in (
                        "question",
                        "approach",
                        "max_rows",
                        "summarize",
                        "run_id",
                        "rating",
                        "note",
                    ):
                        value = body.get(key)
                        if isinstance(value, (str, int, bool)):
                            payload[key] = (
                                value[:2000] if isinstance(value, str) else value
                            )
            except HTTPException:
                pass  # Oversized bodies must not be read again for logging.
            result = response.get_json(silent=True) or {}
            failure = {
                "id": uuid.uuid4().hex,
                "created_at": utc_now(),
                "method": request.method,
                "path": request.path[:500],
                "http_status": response.status_code,
                "input": payload,
                "model": llm_model(),
                "provider": llm_provider(),
                "elapsed_seconds": round(
                    time.monotonic() - getattr(g, "request_started", time.monotonic()),
                    2,
                ),
                "error": result.get("error", "The request could not be completed."),
                **getattr(g, "failure_context", {}),
            }
            if response.status_code < 400:
                failure.update(g.summary_failure, run_id=result.get("id"))
            try:
                run_store.save_failure(failure)
            except Exception:
                # A storage outage must not replace the original error response.
                app.logger.error("Could not persist failed request %s", failure["id"])
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'"
        )
        return response

    def saved_run(run_id):
        try:
            run_id = uuid.UUID(run_id).hex
            return run_store.get_run(run_id)
        except ValueError:
            return None

    @app.get("/")
    def index():
        return render_template(
            "index.html",
            public_demo=hosted,
            retention_days=app.config["DATA_RETENTION_DAYS"],
            provider_label=llm_label(),
        )

    @app.get("/api/status")
    def status():
        try:
            return jsonify(
                **serve_status(),
                model=llm_model(),
                provider=llm_provider(),
                provider_label=llm_label(),
                api_key_name=llm_key_name(),
                dataset_scope=os.getenv("PUBLIC_DEMO_LABEL", ""),
                api_configured=bool(os.getenv(llm_key_name())),
            )
        except (psycopg.Error, ValueError) as exc:
            request_stage("database_status", error_type=type(exc).__name__)
            message, code = friendly_error(exc)
            return jsonify(database="unavailable", error=message), code

    @app.post("/api/ask")
    def ask():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="A question is required."), 400
        question = body.get("question")
        approach = body.get("approach", "baseline")
        max_rows = body.get("max_rows", 50)
        summarize = body.get("summarize", False)
        if not isinstance(question, str) or not 1 <= len(question.strip()) <= 2000:
            return jsonify(
                error="Enter a question between 1 and 2,000 characters."
            ), 400
        if (
            approach not in ("baseline", "few-shot")
            or type(max_rows) is not int
            or not 1 <= max_rows <= 100
            or type(summarize) is not bool
        ):
            return jsonify(error="Choose valid answer settings."), 400
        if not request_lock.acquire(blocking=False):
            return jsonify(
                error="Another question is being answered. Please try again when it finishes."
            ), 429
        try:
            request_stage("request_budget")
            if store:
                salt = os.getenv("APP_RATE_LIMIT_SALT")
                if not salt:
                    return jsonify(
                        error="The hosted demo request limits have not been configured yet."
                    ), 503
                address = (
                    request.headers.get(
                        "x-vercel-forwarded-for", request.remote_addr or "unknown"
                    )
                    if hosted
                    else request.remote_addr or "local"
                )
                visitor = hmac.new(
                    salt.encode(), address.encode(), hashlib.sha256
                ).hexdigest()
                store.reserve_question(visitor)
            request_stage("answer")
            data = serve_answer(question.strip(), approach, max_rows, summarize)
            data.update(id=uuid.uuid4().hex, created_at=utc_now())
            # Preserve decimals as text and timestamps as ISO strings in JSON.
            data = json.loads(json.dumps(data, default=str))
            request_stage("save_run")
            run_store.save_run(data)
            return jsonify(data)
        except DemoLimitReached as exc:
            g.failure_context["error_type"] = type(exc).__name__
            return jsonify(error=str(exc)), 429
        except (
            OpenAIError,
            psycopg.Error,
            ValueError,
            sqlglot.errors.SqlglotError,
        ) as exc:
            g.failure_context["error_type"] = type(exc).__name__
            g.failure_context.update(api_error_details(exc))
            message, code = friendly_error(exc)
            return jsonify(error=message), code
        finally:
            request_lock.release()

    @app.post("/api/feedback")
    def feedback():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="Feedback is required."), 400
        run_id, rating, note = (
            body.get("run_id"),
            body.get("rating"),
            body.get("note", ""),
        )
        if (
            not isinstance(run_id, str)
            or rating not in ("helpful", "incorrect")
            or not isinstance(note, str)
            or len(note) > 2000
        ):
            return jsonify(
                error="Choose a rating and keep feedback under 2,000 characters."
            ), 400
        run = saved_run(run_id)
        if run is None:
            return jsonify(
                error="This answer was not found. Ask the question again."
            ), 404
        entry = {
            "run_id": run["id"],
            "rating": rating,
            "note": note.strip(),
            "created_at": utc_now(),
        }
        run_store.save_feedback(entry)
        return jsonify(saved=True)

    @app.get("/api/runs/<run_id>/csv")
    def download_csv(run_id):
        run = saved_run(run_id)
        if run is None or run.get("result") is None:
            return jsonify(error="No results were found for this answer."), 404
        output = io.StringIO(newline="")
        writer = csv.writer(output)

        def cell(value):
            if isinstance(value, str) and value.startswith(
                ("=", "+", "-", "@", "\t", "\r")
            ):
                return "'" + value
            return value

        writer.writerow([cell(value) for value in run["result"]["columns"]])
        writer.writerows(
            [[cell(value) for value in row] for row in run["result"]["rows"]]
        )
        return Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="airline-{run["id"][:8]}.csv"'
            },
        )

    @app.errorhandler(413)
    def too_large(_):
        return jsonify(
            error="The request is too large. Please shorten your question."
        ), 413

    @app.errorhandler(500)
    def unexpected_error(error):
        original = getattr(error, "original_exception", None)
        g.failure_context = {
            **getattr(g, "failure_context", {}),
            "error_type": type(original or error).__name__,
        }
        return jsonify(
            error="The request could not be completed. Please try again shortly."
        ), 500

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    create_app().run(host="127.0.0.1", port=args.port, debug=False, threaded=True)
