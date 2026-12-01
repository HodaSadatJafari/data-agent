"""Local browser interface for the airline data explorer. Run: python web.py"""

import argparse
import csv
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import threading
import time
import uuid

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request, Response
from openai import AuthenticationError, OpenAI, OpenAIError, RateLimitError
import psycopg
import sqlglot

from airline import DEFAULT_MODEL, ROOT, connect, execute_query, generate_plan, inspect_database, summarize_result


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def friendly_error(exc):
    if isinstance(exc, RateLimitError):
        return "The model is receiving too many requests. Wait a minute, then try again.", 429
    if isinstance(exc, AuthenticationError):
        return "The API key was not accepted. Ask the app owner to check the OpenAI configuration.", 503
    if isinstance(exc, psycopg.errors.QueryCanceled):
        return "That query took too long. Try narrowing the date range or asking a simpler question.", 422
    if isinstance(exc, psycopg.OperationalError):
        return "The airline database is unavailable. Ask the app owner to check PostgreSQL on port 55432.", 503
    if isinstance(exc, psycopg.Error):
        return "The generated query could not run. Try rephrasing your question.", 422
    if isinstance(exc, OpenAIError):
        return "The model could not finish this request. Please try again shortly.", 502
    if isinstance(exc, sqlglot.errors.SqlglotError):
        return "The model returned SQL that could not be understood. Try rephrasing your question.", 422
    return str(exc), 422


def answer_question(question, approach, max_rows, summarize):
    if not os.getenv("OPENAI_API_KEY"):
        raise ValueError("An OpenAI API key has not been configured. Ask the app owner to add it to .env.")
    model = os.getenv("OPENAI_MODEL", DEFAULT_MODEL)
    examples = json.loads((ROOT / "evals/examples.json").read_text()) if approach == "few-shot" else None
    started = time.monotonic()
    client = OpenAI(timeout=60, max_retries=0)
    usage = {"input_tokens": 0, "output_tokens": 0}

    def add_usage(response):
        if response.usage:
            usage["input_tokens"] += response.usage.input_tokens
            usage["output_tokens"] += response.usage.output_tokens

    with connect() as conn:
        schema = inspect_database(conn)
        plan, response = generate_plan(client, model, question, schema, examples)
        add_usage(response)
        data = {"question": question, "approach": approach, "model": model,
                "explanation": plan.explanation, "sql": None, "result": None,
                "answer": plan.explanation, "warning": None, "usage": usage,
                "reference_time": schema["reference_time"], "status": "clarification"}
        if plan.sql.strip():
            query, result = execute_query(conn, plan.sql, schema["objects"], max_rows)
            data.update(sql=query, result=result, status="answered")
            if summarize and len(json.dumps(result, default=str)) <= 24000:
                try:
                    summary = summarize_result(client, model, question, query, result, plan.explanation)
                    add_usage(summary)
                    if summary.status != "completed" or not summary.output_text:
                        raise ValueError("The answer summary was incomplete. You can still inspect the data below.")
                    data["answer"] = summary.output_text
                except (OpenAIError, ValueError) as exc:
                    data["warning"] = friendly_error(exc)[0]
                    data["answer"] = "The query completed. Review the results below; an answer summary is unavailable."
            elif summarize:
                data["answer"] = "The query completed. Review the results below."
                data["warning"] = "The result is too large to summarize. Try requesting fewer columns or a smaller result."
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
    return {"database": "connected", "bookings": bookings, "flights": flights,
            "version": schema["version"], "reference_time": schema["reference_time"],
            "objects": schema["objects"]}


def create_app(config=None, answer_service=None, status_service=None):
    load_dotenv(ROOT / ".env")
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=16 * 1024, RUNS_DIR=ROOT / ".local/web-runs",
                      FEEDBACK_FILE=ROOT / ".local/feedback.jsonl",
                      TRUSTED_HOSTS=["localhost", "127.0.0.1", "[::1]"])
    if config:
        app.config.update(config)
    serve_answer = answer_service or answer_question
    serve_status = status_service or database_status
    request_lock = threading.Lock()
    feedback_lock = threading.Lock()

    @app.before_request
    def check_origin():
        if request.method == "POST":
            if request.headers.get("Origin") not in (None, request.host_url.rstrip("/")):
                return jsonify(error="This request must come from the app's own page."), 403
            if not request.is_json:
                return jsonify(error="Send an application/json request."), 415

    @app.after_request
    def headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'"
        return response

    def saved_run(run_id):
        try:
            run_id = uuid.UUID(run_id).hex
            return json.loads((Path(app.config["RUNS_DIR"]) / f"{run_id}.json").read_text())
        except (ValueError, FileNotFoundError):
            return None

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/status")
    def status():
        try:
            return jsonify(**serve_status(), model=os.getenv("OPENAI_MODEL", DEFAULT_MODEL),
                           api_configured=bool(os.getenv("OPENAI_API_KEY")))
        except (psycopg.Error, ValueError) as exc:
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
        summarize = body.get("summarize", True)
        if not isinstance(question, str) or not 1 <= len(question.strip()) <= 2000:
            return jsonify(error="Enter a question between 1 and 2,000 characters."), 400
        if approach not in ("baseline", "few-shot") or type(max_rows) is not int or not 1 <= max_rows <= 100 or type(summarize) is not bool:
            return jsonify(error="Choose valid answer settings."), 400
        if not request_lock.acquire(blocking=False):
            return jsonify(error="Another question is being answered. Please try again when it finishes."), 429
        try:
            data = serve_answer(question.strip(), approach, max_rows, summarize)
            data.update(id=uuid.uuid4().hex, created_at=utc_now())
            # Preserve decimals as text and timestamps as ISO strings in JSON.
            data = json.loads(json.dumps(data, default=str))
            path = Path(app.config["RUNS_DIR"])
            path.mkdir(parents=True, exist_ok=True)
            (path / f"{data['id']}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False))
            return jsonify(data)
        except (OpenAIError, psycopg.Error, ValueError, sqlglot.errors.SqlglotError) as exc:
            message, code = friendly_error(exc)
            return jsonify(error=message), code
        finally:
            request_lock.release()

    @app.post("/api/feedback")
    def feedback():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="Feedback is required."), 400
        run_id, rating, note = body.get("run_id"), body.get("rating"), body.get("note", "")
        if not isinstance(run_id, str) or rating not in ("helpful", "incorrect") or not isinstance(note, str) or len(note) > 2000:
            return jsonify(error="Choose a rating and keep feedback under 2,000 characters."), 400
        run = saved_run(run_id)
        if run is None:
            return jsonify(error="This answer was not found. Ask the question again."), 404
        entry = {"run_id": run["id"], "rating": rating, "note": note.strip(), "created_at": utc_now()}
        path = Path(app.config["FEEDBACK_FILE"])
        path.parent.mkdir(parents=True, exist_ok=True)
        with feedback_lock, path.open("a") as output:
            output.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return jsonify(saved=True)

    @app.get("/api/runs/<run_id>/csv")
    def download_csv(run_id):
        run = saved_run(run_id)
        if run is None or run.get("result") is None:
            return jsonify(error="No results were found for this answer."), 404
        output = io.StringIO(newline="")
        writer = csv.writer(output)

        def cell(value):
            if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
                return "'" + value
            return value

        writer.writerow([cell(value) for value in run["result"]["columns"]])
        writer.writerows([[cell(value) for value in row] for row in run["result"]["rows"]])
        return Response(output.getvalue(), mimetype="text/csv", headers={
            "Content-Disposition": f'attachment; filename="airline-{run["id"][:8]}.csv"'
        })

    @app.errorhandler(413)
    def too_large(_):
        return jsonify(error="The request is too large. Please shorten your question."), 413

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    create_app().run(host="127.0.0.1", port=args.port, debug=False, threaded=True)
