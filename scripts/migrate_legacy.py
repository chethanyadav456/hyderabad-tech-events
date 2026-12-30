"""Migrate the repository's original simple events.json format.

The migration treats naive legacy datetimes as Asia/Kolkata, preserves every row
in archive.json, and does not invent descriptions, prices, or organizers.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import load_config
from src.filters.classifier import categorize_event
from src.models import iso_now, make_event_id, content_hash
from src.utils.text import canonicalize_url

IST = ZoneInfo("Asia/Kolkata")


def infer_source(url: str) -> str:
    host = url.lower()
    if "luma.com" in host or "lu.ma" in host:
        return "luma"
    if "meetup.com" in host:
        return "meetup"
    if "eventbrite" in host:
        return "eventbrite"
    return "manual"


def parse_legacy_datetime(value: str) -> str:
    return datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=IST).isoformat()


def migrate_row(row: dict, index: int, migration_time: str, config: dict) -> dict:
    url = canonicalize_url(row.get("link")) or row.get("link")
    source = infer_source(url or "")
    start = parse_legacy_datetime(row["datetime"])
    end = parse_legacy_datetime(row["end_time"]) if row.get("end_time") else None
    title = str(row.get("name") or "").replace("\u2014", "-")
    location = str(row.get("location") or "").replace("\u2014", "-")
    event = {
        "id": make_event_id(title, start, None),
        "title": title,
        "description": None,
        "start_at": start,
        "end_at": end,
        "timezone": "Asia/Kolkata",
        "venue": location or None,
        "address": location or None,
        "format": row.get("type") if row.get("type") in {"in-person", "online", "hybrid"} else "in-person",
        "organizer": None,
        "category": "General Tech",
        "tags": ["legacy"],
        "registration_url": url,
        "source_url": url,
        "source": source,
        "source_event_id": f"legacy-{index}",
        "alternative_sources": [],
        "price": None,
        "currency": None,
        "price_status": "unknown",
        "registration_status": "unknown",
        "image_url": None,
        "first_discovered_at": migration_time,
        "updated_at": migration_time,
        "last_verified_at": migration_time,
        "status": "completed",
        "content_hash": "",
    }
    category, tags = categorize_event(event, config)
    event["category"] = category
    event["tags"] = sorted(set(event["tags"]) | set(tags), key=str.lower)
    for field in ("start_at", "end_at"):
        from src.models import parse_datetime
        parsed = parse_datetime(event.get(field))
        if parsed:
            from datetime import timezone
            event[field] = parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    event["content_hash"] = content_hash(event)
    return event


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("input", nargs="?", default="data/events.json")
    parser.add_argument("--events-out", default="data/events.json")
    parser.add_argument("--archive-out", default="data/archive.json")
    args = parser.parse_args()
    rows = json.loads(Path(args.input).read_text(encoding="utf-8"))
    config = load_config()
    migration_time = iso_now()
    migrated = []
    for index, row in enumerate(rows):
        if isinstance(row, dict) and "name" in row and "datetime" in row:
            migrated.append(migrate_row(row, index, migration_time, config))
    if not migrated:
        raise SystemExit(f"no legacy rows found in {args.input}; refusing to overwrite normalized event data")
    Path(args.events_out).write_text("[]\n", encoding="utf-8")
    Path(args.archive_out).write_text(json.dumps(migrated, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"migrated {len(migrated)} legacy events to {args.archive_out}")


if __name__ == "__main__":
    main()
