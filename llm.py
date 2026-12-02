"""Provider configuration for the OpenAI-compatible Responses API."""

import os

from openai import OpenAI

from config import llm_key_name, llm_provider


def create_client(max_retries=0):
    key_name = llm_key_name()
    key = os.getenv(key_name)
    if not key:
        raise ValueError(f"Set {key_name} in the server environment or .env.")
    endpoint = (
        "https://api.groq.com/openai/v1"
        if llm_provider() == "groq"
        else "https://api.openai.com/v1"
    )
    return OpenAI(api_key=key, base_url=endpoint, timeout=60, max_retries=max_retries)


def response_options(client, model):
    if (
        str(getattr(client, "base_url", "")).rstrip("/")
        == "https://api.groq.com/openai/v1"
    ):
        # Groq supports structured Responses but rejects OpenAI's store field.
        # GPT-OSS supports low effort; other models use their native defaults.
        return (
            {"reasoning": {"effort": "low"}}
            if model.startswith("openai/gpt-oss-")
            else {}
        )
    options = {"store": False}
    if model.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4")):
        options["reasoning"] = {"effort": "low"}
    return options
