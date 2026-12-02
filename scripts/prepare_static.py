"""Copy the existing static assets to Vercel's CDN directory during builds."""

import shutil
from pathlib import Path

root = Path(__file__).resolve().parents[1]
shutil.copytree(root / "static", root / "public/static", dirs_exist_ok=True)
