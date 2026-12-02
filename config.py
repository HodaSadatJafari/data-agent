"""Shared defaults and deliberately separate local/cloud configuration.

Normal app commands load only .env. Provisioning may explicitly load .env.local;
loading that file automatically would replace the local database with Neon.
"""

from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
DEFAULT_MODEL = "gpt-6-luna"


def load_local_environment():
    """Load local app settings while respecting existing environment variables."""
    load_dotenv(ROOT / ".env")
