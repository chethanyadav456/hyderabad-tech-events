"""Exit 0 only when persistent notification or source-discovery state changed."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def load_head(path: str) -> dict:
    try:
        result = subprocess.run(["git", "show", f"HEAD:{path}"], check=True, capture_output=True, text=True)
        return json.loads(result.stdout)
    except Exception:
        return {}


def main() -> int:
    path = "data/state.json"
    current = json.loads(Path(path).read_text(encoding="utf-8"))
    previous = load_head(path)
    keys = ("notifications", "discovered_meetup_groups", "discovered_luma_calendars")
    changed = any(current.get(key) != previous.get(key) for key in keys)
    return 0 if changed else 1


if __name__ == "__main__":
    sys.exit(main())
