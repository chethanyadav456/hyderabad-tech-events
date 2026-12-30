"""Compatibility wrapper for regenerating README.md from normalized data."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["generate-readme"]))
