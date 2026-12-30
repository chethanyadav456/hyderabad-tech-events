"""Manually curated events kept as a first-class source."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Any

from src.models import parse_datetime
from src.sources.base import BaseSource
from src.sources.normalize import build_event

IST = ZoneInfo("Asia/Kolkata")


def local_datetime(value: Any) -> Any:
    """Interpret legacy naive manual datetimes as Hyderabad local time."""
    if not isinstance(value, str) or not value.strip():
        return value
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        return value
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=IST).isoformat()
    return value


class ManualSource(BaseSource):
    name = "manual"

    def fetch(self) -> list[dict[str, Any]]:
        path = Path(self.config.get("path", "data/manual-events.json"))
        if not path.exists():
            return []
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            raise RuntimeError(f"manual events file must contain a JSON array: {path}")
        results = []
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            title = str(row.get("title") or row.get("name") or "")
            start_at = row.get("start_at") or row.get("datetime")
            if not title or not parse_datetime(start_at):
                continue
            url = str(row.get("registration_url") or row.get("link") or row.get("source_url") or "")
            results.append(build_event(
                source="manual",
                source_event_id=str(row.get("id") or f"manual-{index}-{title}-{start_at}"),
                title=title,
                start_at=str(local_datetime(start_at)),
                end_at=local_datetime(row.get("end_at") or row.get("end_time")),
                timezone=row.get("timezone") or "Asia/Kolkata",
                source_url=str(row.get("source_url") or url),
                registration_url=url,
                description=row.get("description"),
                venue=row.get("venue") or row.get("location"),
                address=row.get("address") or row.get("location"),
                event_format=row.get("format") or row.get("type") or "in-person",
                organizer=row.get("organizer"),
                tags=list(row.get("tags") or []),
                price=row.get("price"),
                currency=row.get("currency"),
                price_status=row.get("price_status") or ("free" if row.get("free") is True else "unknown"),
                registration_status=row.get("registration_status") or "unknown",
                image_url=row.get("image_url"),
            ))
        return results
