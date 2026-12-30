"""Timezone and date utilities."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Any

from src.models import parse_datetime

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc


def to_ist(value: datetime | str | None) -> datetime | None:
    parsed = parse_datetime(value)
    if parsed is None:
        return None
    return parsed.astimezone(IST)


def to_utc(value: datetime | str | None) -> datetime | None:
    parsed = parse_datetime(value)
    if parsed is None:
        return None
    return parsed.astimezone(UTC)


def display_date(value: datetime | str | None) -> str:
    parsed = to_ist(value)
    if parsed is None:
        return "TBA"
    return parsed.strftime("%d %b %Y")


def display_time(value: datetime | str | None) -> str:
    parsed = to_ist(value)
    if parsed is None:
        return "TBA"
    return parsed.strftime("%I:%M %p").lstrip("0")


def display_datetime_range(start: datetime | str | None, end: datetime | str | None = None) -> str:
    start_ist = to_ist(start)
    if start_ist is None:
        return "TBA"
    end_ist = to_ist(end)
    date_part = start_ist.strftime("%d %b %Y")
    start_time = start_ist.strftime("%I:%M %p").lstrip("0")
    if end_ist is None:
        return f"{date_part}, {start_time} IST"
    end_time = end_ist.strftime("%I:%M %p").lstrip("0")
    if start_ist.date() == end_ist.date():
        return f"{date_part}, {start_time} - {end_time} IST"
    end_part = end_ist.strftime("%d %b %Y")
    return f"{date_part}, {start_time} IST - {end_part}, {end_time} IST"


def display_event_datetime_range(event: dict[str, Any]) -> str:
    """Display a range without presenting date-only sentinel times as exact."""
    if event.get("time_precision") not in {"date", "unknown"}:
        return display_datetime_range(event.get("start_at"), event.get("end_at"))
    start = to_ist(event.get("start_at"))
    end = to_ist(event.get("end_at"))
    if start is None:
        return "TBA"
    start_date = start.strftime("%d %b %Y")
    if end is None or end.date() == start.date():
        return f"{start_date}, time TBA"
    return f"{start_date} - {end.strftime('%d %b %Y')}, time TBA"


def display_event_time(event: dict[str, Any]) -> str:
    if event.get("time_precision") in {"date", "unknown"}:
        return "TBA"
    return display_time(event.get("start_at"))


def is_today(value: datetime | str | None, now: datetime | None = None) -> bool:
    parsed = to_ist(value)
    if parsed is None:
        return False
    current = (now or datetime.now(UTC)).astimezone(IST)
    return parsed.date() == current.date()


def within_days(value: datetime | str | None, days: int, now: datetime | None = None) -> bool:
    parsed = to_utc(value)
    if parsed is None:
        return False
    current = now or datetime.now(UTC)
    return current <= parsed <= current + timedelta(days=days)
