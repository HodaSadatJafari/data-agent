"""Shared defaults and deliberately separate local/cloud configuration.

Normal app commands load only .env. Provisioning may explicitly load .env.local;
loading that file automatically would replace the local database with Neon.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
DEFAULT_MODEL = "gpt-6-luna"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
DEFAULT_RETENTION_DAYS = 7


def llm_provider():
    provider = os.getenv("LLM_PROVIDER", "openai").strip().lower()
    if provider not in ("openai", "groq"):
        raise ValueError("LLM_PROVIDER must be openai or groq.")
    return provider


def llm_model():
    if llm_provider() == "groq":
        return os.getenv("GROQ_MODEL") or DEFAULT_GROQ_MODEL
    return os.getenv("OPENAI_MODEL") or DEFAULT_MODEL


def llm_key_name():
    return "GROQ_API_KEY" if llm_provider() == "groq" else "OPENAI_API_KEY"


def llm_label():
    return "Groq" if llm_provider() == "groq" else "OpenAI"


def retention_days():
    """Read the shared run, feedback, and failure retention setting."""
    try:
        days = int(os.getenv("DATA_RETENTION_DAYS", str(DEFAULT_RETENTION_DAYS)))
        if days > 0:
            return days
    except ValueError:
        pass
    raise ValueError("DATA_RETENTION_DAYS must be a positive integer.")


def load_local_environment():
    """Load local app settings while respecting existing environment variables."""
    load_dotenv(ROOT / ".env")
