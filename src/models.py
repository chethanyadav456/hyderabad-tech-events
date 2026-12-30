"""Core event schema and validation helpers."""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

from src.utils.urls import UnsafeURLError, validate_public_http_url

SCHEMA_VERSION = 1
EVENT_FORMATS = {"in-person", "hybrid", "online"}
EVENT_STATUSES = {"upcoming", "active", "completed", "cancelled"}
PRICE_STATUSES = {"free", "paid", "unknown"}
REGISTRATION_STATUSES = {"open", "closed", "sold_out", "waitlist", "unknown"}

EVENT_FIELDS = [
    "id",
    "title",
    "description",
    "start_at",
    "end_at",
    "timezone",
    "venue",
    "address",
    "format",
    "organizer",
    "category",
    "tags",
    "registration_url",
    "source_url",
    "source",
    "source_event_id",
    "alternative_sources",
    "price",
    "currency",
    "price_status",
    "registration_status",
    "image_url",
    "first_discovered_at",
    "updated_at",
    "last_verified_at",
    "status",
    "content_hash",
]

REQUIRED_EVENT_FIELDS = [
    "id",
    "title",
    "start_at",
    "timezone",
    "format",
    "category",
    "tags",
    "registration_url",
    "source_url",
    "source",
    "source_event_id",
    "alternative_sources",
    "price_status",
    "registration_status",
    "first_discovered_at",
    "updated_at",
    "last_verified_at",
    "status",
    "content_hash",
]


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso_now() -> str:
    return utc_now().isoformat().replace("+00:00", "Z")


def parse_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def isoformat(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(microsecond=0).isoformat()


def stable_hash(value: Any, length: int = 16) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:length]


def normalize_ws(text: Any) -> str | None:
    if text is None:
        return None
    if not isinstance(text, str):
        text = str(text)
    text = text.replace("\u2014", "-").replace("\u2013", "-")
    text = "".join(char for char in text if unicodedata.category(char) not in {"Cc", "Cf"})
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def content_hash(event: dict[str, Any]) -> str:
    relevant = {
        "title": event.get("title"),
        "description": event.get("description"),
        "start_at": event.get("start_at"),
        "end_at": event.get("end_at"),
        "timezone": event.get("timezone"),
        "venue": event.get("venue"),
        "address": event.get("address"),
        "format": event.get("format"),
        "organizer": event.get("organizer"),
        "category": event.get("category"),
        "tags": sorted(event.get("tags") or []),
        "registration_url": event.get("registration_url"),
        "price": event.get("price"),
        "currency": event.get("currency"),
        "price_status": event.get("price_status"),
        "registration_status": event.get("registration_status"),
        "image_url": event.get("image_url"),
        "status": event.get("status"),
    }
    return stable_hash(relevant, 24)


def make_event_id(title: str, start_at: str, organizer: str | None = None) -> str:
    key = {
        "title": re.sub(r"[^a-z0-9]+", "", title.lower()),
        "start_at": start_at[:13],
        "organizer": re.sub(r"[^a-z0-9]+", "", (organizer or "").lower()),
    }
    return "evt_" + stable_hash(key, 20)


def validate_event(event: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    for field in REQUIRED_EVENT_FIELDS:
        if field not in event:
            errors.append(f"missing required field {field}")
    if errors:
        return errors
    if not isinstance(event["id"], str) or not event["id"]:
        errors.append("id must be a non-empty string")
    if not isinstance(event["title"], str) or not event["title"].strip():
        errors.append("title must be a non-empty string")
    if not isinstance(event.get("timezone"), str) or not event.get("timezone"):
        errors.append("timezone must be a non-empty string")
    if parse_datetime(event.get("start_at")) is None:
        errors.append("start_at must be an ISO datetime")
    elif isinstance(event.get("start_at"), str) and not re.search(r"(?:Z|[+-]\d{2}:\d{2})$", event["start_at"]):
        errors.append("start_at must include a timezone offset")
    if event.get("end_at") is not None and parse_datetime(event.get("end_at")) is None:
        errors.append("end_at must be an ISO datetime or null")
    start = parse_datetime(event.get("start_at"))
    end = parse_datetime(event.get("end_at"))
    if start and end and end < start:
        errors.append("end_at must not be before start_at")
    if not isinstance(event.get("source"), str) or not event.get("source"):
        errors.append("source must be a non-empty string")
    if not isinstance(event.get("source_event_id"), str) or not event.get("source_event_id"):
        errors.append("source_event_id must be a non-empty string")
    if event.get("format") not in EVENT_FORMATS:
        errors.append("format is invalid")
    if event.get("status") not in EVENT_STATUSES:
        errors.append("status is invalid")
    if event.get("price_status") not in PRICE_STATUSES:
        errors.append("price_status is invalid")
    if event.get("registration_status") not in REGISTRATION_STATUSES:
        errors.append("registration_status is invalid")
    if event.get("time_precision") is not None and event.get("time_precision") not in {"date", "datetime", "unknown"}:
        errors.append("time_precision must be date, datetime, or unknown")
    if not isinstance(event.get("tags"), list):
        errors.append("tags must be a list")
    elif any(not isinstance(tag, str) for tag in event.get("tags") or []):
        errors.append("tags must contain only strings")
    if event.get("price") is not None and (not isinstance(event.get("price"), (int, float)) or isinstance(event.get("price"), bool) or not math.isfinite(float(event.get("price")))):
        errors.append("price must be finite numeric or null")
    if event.get("currency") is not None and not re.match(r"^[A-Z]{3}$", str(event.get("currency"))):
        errors.append("currency must be a three-letter uppercase code")
    if event.get("price") is not None and not event.get("currency"):
        errors.append("currency is required when price is known")
    for field in ("first_discovered_at", "updated_at", "last_verified_at"):
        if parse_datetime(event.get(field)) is None:
            errors.append(f"{field} must be an ISO datetime")
    if not isinstance(event.get("alternative_sources"), list):
        errors.append("alternative_sources must be a list")
    else:
        for index, alternative in enumerate(event.get("alternative_sources") or []):
            if not isinstance(alternative, dict):
                errors.append(f"alternative_sources[{index}] must be an object")
                continue
            if not alternative.get("source"):
                errors.append(f"alternative_sources[{index}] missing source")
            url = alternative.get("url")
            if url is not None:
                try:
                    validate_public_http_url(str(url), resolve=False)
                except (UnsafeURLError, ValueError) as exc:
                    errors.append(f"alternative_sources[{index}] url is not a public URL: {exc}")
    for url_field in ("registration_url", "source_url", "image_url"):
        value = event.get(url_field)
        if value is not None and not re.match(r"^https?://", str(value)):
            errors.append(f"{url_field} must be an HTTP or HTTPS URL")
        elif value is not None:
            try:
                validate_public_http_url(str(value), resolve=False)
            except (UnsafeURLError, ValueError) as exc:
                errors.append(f"{url_field} is not a public URL: {exc}")
    if event.get("content_hash") != content_hash(event):
        errors.append("content_hash does not match event content")
    return errors


def event_template(**overrides: Any) -> dict[str, Any]:
    now = iso_now()
    event: dict[str, Any] = {
        "id": "",
        "title": "",
        "description": None,
        "start_at": now,
        "end_at": None,
        "timezone": "Asia/Kolkata",
        "venue": None,
        "address": None,
        "format": "in-person",
        "organizer": None,
        "category": "General Tech",
        "tags": [],
        "registration_url": "",
        "source_url": "",
        "source": "unknown",
        "source_event_id": "",
        "alternative_sources": [],
        "price": None,
        "currency": None,
        "price_status": "unknown",
        "registration_status": "unknown",
        "image_url": None,
        "first_discovered_at": now,
        "updated_at": now,
        "last_verified_at": now,
        "status": "upcoming",
        "content_hash": "",
    }
    event.update(overrides)
    if not event["id"]:
        event["id"] = make_event_id(event["title"], event["start_at"], event.get("organizer"))
    event["content_hash"] = content_hash(event)
    return event
