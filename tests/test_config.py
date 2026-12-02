import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from config import load_local_environment


class LocalEnvironmentTests(unittest.TestCase):
    def test_cloud_overrides_are_not_loaded_by_normal_app_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text("OPENAI_MODEL=local-model\n")
            (root / ".env.local").write_text("DATABASE_URL=cloud-admin-connection\n")
            with patch("config.ROOT", root), patch.dict(os.environ, {}, clear=True):
                load_local_environment()
                self.assertEqual(os.environ["OPENAI_MODEL"], "local-model")
                self.assertNotIn("DATABASE_URL", os.environ)

    def test_existing_environment_takes_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text("OPENAI_MODEL=file-model\n")
            with (
                patch("config.ROOT", root),
                patch.dict(os.environ, {"OPENAI_MODEL": "process-model"}, clear=True),
            ):
                load_local_environment()
                self.assertEqual(os.environ["OPENAI_MODEL"], "process-model")
