"""Shared source normalization helpers."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from src.models import event_template, iso_now
from src.utils.text import canonicalize_url, extract_markdown_or_html_urls, platform_for_url, sanitize_text, strip_html
from src.utils.urls import UnsafeURLError, validate_public_http_url


def clean_text(value: Any, max_length: int | None = None) -> str | None:
    return sanitize_text(value, max_length=max_length)


def clean_html(value: Any, max_length: int | None = None) -> str | None:
    return sanitize_text(strip_html(value), max_length=max_length)


def clean_title(value: Any) -> str | None:
    """Remove platform-generated date and heading noise from event titles."""
    text = clean_text(value)
    if not text:
        return None
    # Eventbrite sometimes concatenates a Markdown-style repeated heading after
    # a hash character. The prefix is the real schema.org event name.
    if "#" in text:
        prefix, suffix = text.split("#", 1)
        prefix_words = [word for word in re.sub(r"[^a-z0-9 ]", " ", prefix.lower()).split() if len(word) > 2]
        suffix_lower = suffix.lower()
        repeats_heading = len(suffix.strip()) >= 8 and len(prefix_words) >= 2 and prefix_words[0] in suffix_lower and prefix_words[1] in suffix_lower
        if len(prefix.strip()) >= 20 and repeats_heading:
            text = prefix.strip()
    # Luma occasionally concatenates city, date, and time segments into the
    # event name. Keep the leading editorial title only when both date-like
    # and time-like trailing segments are present.
    if "|" in text:
        parts = [part.strip() for part in text.split("|") if part.strip()]
        if len(parts) >= 3:
            tail = " | ".join(parts[1:]).lower()
            has_month = any(month in tail for month in ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"))
            has_clock = bool(re.search(r"\b\d{1,2}:\d{2}\s*(?:am|pm)\b", tail, re.I))
            if len(parts[0]) >= 3 and has_month and has_clock:
                text = parts[0]
    return clean_text(text)



def safe_public_url(value: Any) -> str | None:
    canonical = canonicalize_url(str(value or ""))
    if not canonical:
        return None
    try:
        return validate_public_http_url(canonical, resolve=False)
    except (UnsafeURLError, ValueError):
        return None


def dedupe_comma_parts(value: Any) -> str | None:
    text = clean_text(value)
    if not text:
        return None
    parts = []
    seen = set()
    for part in text.split(","):
        cleaned = clean_text(part)
        if not cleaned:
            continue
        key = re.sub(r"[^a-z0-9]+", "", cleaned.lower())
        if key and key not in seen:
            seen.add(key)
            parts.append(cleaned)
    return ", ".join(parts) if parts else None


def concise_venue_from_address(value: Any) -> str | None:
    text = dedupe_comma_parts(value)
    if not text:
        return None
    first = clean_text(text.split(",", 1)[0])
    return first or text


def localize_naive_datetime(value: Any, timezone_name: str | None) -> Any:
    """Interpret source-local naive datetimes before canonical UTC storage."""
    if not isinstance(value, str) or not value.strip():
        return value
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        return value
    if parsed.tzinfo is not None:
        return value
    try:
        zone = ZoneInfo(timezone_name or "Asia/Kolkata")
    except Exception:
        zone = ZoneInfo("Asia/Kolkata")
    return parsed.replace(tzinfo=zone).isoformat()


def normalize_date_only_end(start_at: Any, end_at: Any) -> Any:
    """Use the end of a date-only end day as the internal all-day boundary."""
    if not (isinstance(start_at, str) and isinstance(end_at, str)):
        return end_at
    if not (re.fullmatch(r"\d{4}-\d{2}-\d{2}", start_at.strip()) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", end_at.strip())):
        return end_at
    try:
        end_date = datetime.fromisoformat(end_at.strip()).date()
    except ValueError:
        return end_at
    return datetime.combine(end_date, datetime.max.time().replace(microsecond=0)).isoformat()


def build_event(
    *,
    source: str,
    source_event_id: str,
    title: str,
    start_at: str,
    end_at: str | None,
    timezone: str | None,
    source_url: str,
    registration_url: str | None = None,
    description: str | None = None,
    venue: str | None = None,
    address: str | None = None,
    event_format: str = "in-person",
    organizer: str | None = None,
    tags: list[str] | None = None,
    price: float | int | None = None,
    currency: str | None = None,
    price_status: str = "unknown",
    registration_status: str = "unknown",
    image_url: str | None = None,
    alternative_sources: list[dict[str, Any]] | None = None,
    status: str = "upcoming",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    canonical_source = safe_public_url(source_url) or canonicalize_url(source_url) or source_url
    canonical_registration = safe_public_url(registration_url) or canonical_source
    now = iso_now()
    cleaned_venue = clean_text(dedupe_comma_parts(venue), max_length=300)
    cleaned_organizer = clean_text(organizer, max_length=250)
    if cleaned_venue and cleaned_organizer and cleaned_venue.lower().startswith(cleaned_organizer.lower()) and len(cleaned_venue) > len(cleaned_organizer) + 12:
        cleaned_venue = cleaned_organizer
    event = event_template(
        title=clean_text(clean_title(title), max_length=300) or "Untitled event",
        description=clean_text(description, max_length=2000),
        start_at=localize_naive_datetime(start_at, timezone),
        end_at=localize_naive_datetime(normalize_date_only_end(start_at, end_at), timezone),
        timezone=timezone or "Asia/Kolkata",
        venue=cleaned_venue,
        address=clean_text(dedupe_comma_parts(address), max_length=500),
        format=event_format,
        organizer=cleaned_organizer,
        tags=sorted(set(tags or []), key=str.lower),
        registration_url=canonical_registration,
        source_url=canonical_source,
        source=source,
        source_event_id=str(source_event_id),
        price=price,
        currency=currency,
        price_status=price_status,
        registration_status=registration_status,
        image_url=safe_public_url(image_url),
        status=status,
        first_discovered_at=now,
        updated_at=now,
        last_verified_at=now,
    )
    hints: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for item in alternative_sources or []:
        if not isinstance(item, dict):
            continue
        url = safe_public_url(item.get("url"))
        platform = str(item.get("source") or platform_for_url(url) or "")
        if url and platform and platform != source and url not in seen_urls:
            seen_urls.add(url)
            hints.append({"source": platform, "url": url, "source_event_id": str(item.get("source_event_id") or ""), "kind": str(item.get("kind") or "reference")})
    for url in extract_markdown_or_html_urls(description):
        platform = platform_for_url(url)
        if platform and platform != source and url not in seen_urls:
            seen_urls.add(url)
            hints.append({"source": platform, "url": url, "source_event_id": "", "kind": "reference"})
    event["alternative_sources"] = hints
    if extra:
        for key, value in extra.items():
            if value is not None:
                event[key] = value
    if "time_precision" not in event and isinstance(start_at, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", start_at.strip()):
        event["time_precision"] = "date"
    return event
