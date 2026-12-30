"""Atomic JSON, CSV, and iCalendar storage."""

from __future__ import annotations

import csv
import io
import json
import os
import threading
from datetime import timedelta, timezone
from pathlib import Path
from typing import Any

from src.models import parse_datetime, validate_event
from src.utils.time import to_ist


def atomic_write_text(path: str | Path, content: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temporary.write_text(content, encoding="utf-8")
    os.replace(temporary, target)


def atomic_write_json(path: str | Path, value: Any) -> None:
    atomic_write_text(path, json.dumps(value, indent=2, ensure_ascii=False, sort_keys=False) + "\n")


def read_json(path: str | Path, default: Any) -> Any:
    target = Path(path)
    if not target.exists():
        return default
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid JSON in {target}; repair or restore it before writing new output") from exc


def load_events(path: str | Path) -> list[dict[str, Any]]:
    value = read_json(path, [])
    if isinstance(value, dict) and "events" in value:
        value = value.get("events", [])
    if not isinstance(value, list):
        raise RuntimeError(f"invalid event data shape in {path}; expected a JSON array")
    return value


def validate_events(events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    valid: list[dict[str, Any]] = []
    errors: list[str] = []
    for index, event in enumerate(events):
        event_errors = validate_event(event)
        if event_errors:
            errors.append(f"event {index} ({event.get('title', 'untitled')}): " + "; ".join(event_errors))
        else:
            valid.append(event)
    return valid, errors


def csv_safe(value: Any) -> Any:
    """Reduce spreadsheet formula execution risk for untrusted text exports."""
    if isinstance(value, str):
        significant = value.lstrip()
        if significant and significant[0] in {"=", "+", "-", "@"}:
            return "'" + value
    return value


def csv_rows(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for event in events:
        rows.append({
            "id": event.get("id"),
            "title": event.get("title"),
            "start_at": event.get("start_at"),
            "end_at": event.get("end_at"),
            "start_at_ist": to_ist(event.get("start_at")).isoformat() if to_ist(event.get("start_at")) else None,
            "end_at_ist": to_ist(event.get("end_at")).isoformat() if to_ist(event.get("end_at")) else None,
            "time_precision": event.get("time_precision"),
            "timezone": event.get("timezone"),
            "venue": event.get("venue"),
            "address": event.get("address"),
            "format": event.get("format"),
            "organizer": event.get("organizer"),
            "category": event.get("category"),
            "price": event.get("price"),
            "currency": event.get("currency"),
            "price_status": event.get("price_status"),
            "registration_status": event.get("registration_status"),
            "source": event.get("source"),
            "source_url": event.get("source_url"),
            "registration_url": event.get("registration_url"),
            "status": event.get("status"),
        })
    return rows


def write_events_csv(path: str | Path, events: list[dict[str, Any]]) -> None:
    rows = csv_rows(events)
    fieldnames = list(rows[0].keys()) if rows else [
        "id", "title", "start_at", "end_at", "start_at_ist", "end_at_ist", "time_precision", "timezone", "venue", "address", "format", "organizer",
        "category", "price", "currency", "price_status", "registration_status", "source", "source_url",
        "registration_url", "status",
    ]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows({key: csv_safe(value) for key, value in row.items()} for row in rows)
    atomic_write_text(path, output.getvalue())


def fold_ical_line(line: str, limit: int = 75) -> str:
    """Fold one iCalendar content line without splitting UTF-8 characters."""
    if len(line.encode("utf-8")) <= limit:
        return line
    parts: list[str] = []
    current = ""
    current_len = 0
    effective_limit = limit
    for char in line:
        char_len = len(char.encode("utf-8"))
        if current and current_len + char_len > effective_limit:
            parts.append(current)
            current = char
            current_len = char_len
            effective_limit = limit - 1
        else:
            current += char
            current_len += char_len
    if current:
        parts.append(current)
    return "\r\n ".join(parts)


def ics_escape(value: Any) -> str:
    text = str(value or "")
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def ics_datetime(value: Any) -> str:
    parsed = parse_datetime(value)
    if not parsed:
        return "19700101T000000Z"
    return parsed.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def write_events_ics(path: str | Path, events: list[dict[str, Any]]) -> None:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//hyderabad-tech-events//events//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    for event in events:
        event_lines = [
            "BEGIN:VEVENT",
            f"UID:{ics_escape(event.get('id'))}@hyderabad-tech-events",
            f"DTSTAMP:{ics_datetime(event.get('updated_at') or event.get('first_discovered_at') or event.get('start_at'))}",
        ]
        if event.get("time_precision") == "date":
            start_local = to_ist(event.get("start_at"))
            end_local = to_ist(event.get("end_at")) or start_local
            if start_local:
                event_lines.append(f"DTSTART;VALUE=DATE:{start_local.strftime('%Y%m%d')}")
                event_lines.append(f"DTEND;VALUE=DATE:{(end_local.date() + timedelta(days=1)).strftime('%Y%m%d')}")
        else:
            event_lines.append(f"DTSTART:{ics_datetime(event.get('start_at'))}")
            if event.get("end_at"):
                event_lines.append(f"DTEND:{ics_datetime(event.get('end_at'))}")
        event_lines.extend([
            f"SUMMARY:{ics_escape(event.get('title'))}",
            f"DESCRIPTION:{ics_escape((event.get('description') or '')[:1000] + ' ' + str(event.get('registration_url') or ''))}",
            f"LOCATION:{ics_escape(', '.join(str(part) for part in [event.get('venue'), event.get('address')] if part))}",
            f"URL:{ics_escape(event.get('registration_url'))}",
            "END:VEVENT",
        ])
        lines.extend(event_lines)
    lines.append("END:VCALENDAR")
    folded = [fold_ical_line(line) for line in lines]
    atomic_write_text(path, "\r\n".join(folded) + "\r\n")


def default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "last_successful_sync_at": None,
        "last_content_change_at": None,
        "sources": {},
        "discovered_meetup_groups": [],
        "discovered_luma_calendars": [],
        "notifications": {
            "sent": {},
            "digests": {},
        },
        "metrics": {
            "total_runs": 0,
            "successful_runs": 0,
            "failed_runs": 0,
        },
    }


def load_state(path: str | Path) -> dict[str, Any]:
    state = default_state()
    value = read_json(path, {})
    if value and not isinstance(value, dict):
        raise RuntimeError(f"invalid state shape in {path}; expected a JSON object")
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "notifications" and isinstance(item, dict):
                state["notifications"].update(item)
            elif key == "metrics" and isinstance(item, dict):
                state["metrics"].update(item)
            else:
                state[key] = item
    return state
