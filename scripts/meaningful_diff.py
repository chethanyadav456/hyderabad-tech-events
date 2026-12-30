"""Decide whether generated working-tree changes are meaningful.

Volatile operational timestamps and run counters are ignored. Event content,
README content, persistent discovery state, and notification delivery history
are meaningful because they affect public data, future discovery, or duplicate
Telegram prevention.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path


def git_show(path: str) -> bytes | None:
    result = subprocess.run(["git", "show", f"HEAD:{path}"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if result.returncode != 0:
        return None
    return result.stdout


def worktree(path: str) -> bytes | None:
    target = Path(path)
    return target.read_bytes() if target.exists() else None


def normalize_readme(data: bytes | None) -> str:
    if data is None:
        return ""
    text = data.decode("utf-8")
    text = re.sub(r"^Last successful synchronization: `[^`]+`$", "Last successful synchronization: `<volatile>`", text, flags=re.M)
    return re.sub(r"^Last updated: .*$", "Last updated: <volatile>", text, flags=re.M)


def json_value(data: bytes | None):
    if data is None:
        return None
    return json.loads(data.decode("utf-8"))


def event_data_without_verification(data: bytes | None):
    value = json_value(data)
    if not isinstance(value, list):
        return value
    normalized = []
    for event in value:
        if isinstance(event, dict):
            row = dict(event)
            row.pop("last_verified_at", None)
            normalized.append(row)
        else:
            normalized.append(event)
    return normalized


def persistent_state(data: bytes | None):
    value = json_value(data)
    if not isinstance(value, dict):
        return None
    return {
        "notifications": value.get("notifications") or {},
        "discovered_meetup_groups": value.get("discovered_meetup_groups") or [],
        "discovered_luma_calendars": value.get("discovered_luma_calendars") or [],
    }


def meaningful() -> bool:
    for path in ("data/events.json", "data/archive.json", "data/events.csv", "data/events.ics", "data/quarantine.json"):
        current = worktree(path)
        committed = git_show(path)
        if path in {"data/events.json", "data/archive.json"}:
            changed = event_data_without_verification(current) != event_data_without_verification(committed)
        else:
            changed = current != committed
        if changed:
            print(f"meaningful change: {path}")
            return True
    if normalize_readme(worktree("README.md")) != normalize_readme(git_show("README.md")):
        print("meaningful change: README.md")
        return True
    if persistent_state(worktree("data/state.json")) != persistent_state(git_show("data/state.json")):
        print("meaningful change: persistent state")
        return True
    return False


if __name__ == "__main__":
    sys.exit(0 if meaningful() else 1)
