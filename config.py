"""Shared defaults and deliberately separate local/cloud configuration.

Normal app commands load only .env. Provisioning may explicitly load .env.local;
loading that file automatically would replace the local database with Neon.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
DEFAULT_MODEL = "gpt-6-luna"
DEFAULT_RETENTION_DAYS = 7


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
