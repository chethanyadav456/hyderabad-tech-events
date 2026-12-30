"""Deterministic README event section generation."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.models import parse_datetime
from src.storage import atomic_write_text
from src.utils.text import canonicalize_url
from src.utils.time import IST, UTC, display_event_datetime_range, to_ist

START_MARKER = "<!-- GENERATED:EVENTS:START -->"
END_MARKER = "<!-- GENERATED:EVENTS:END -->"

SOURCE_LABELS = {
    "luma": "Luma",
    "meetup": "Meetup",
    "eventbrite": "Eventbrite",
    "unstop": "Unstop",
    "devfolio": "Devfolio",
    "hackerearth": "HackerEarth",
    "gdg_hyderabad": "GDG Hyderabad",
    "aws_user_group": "AWS UG Hyderabad",
    "thub": "T-Hub",
    "hysea": "HYSEA",
    "tie_hyderabad": "TiE Hyderabad",
    "cie_iiit": "CIE IIIT",
    "iiit_hyderabad": "IIIT Hyderabad",
    "feeds": "Feed",
    "microsoft_reactor": "Microsoft Reactor",
    "manual": "Manual",
}


def md_escape(value: Any) -> str:
    text = str(value or "")
    text = text.replace("|", "\\|").replace("\n", " ").strip()
    # Event titles and venues are untrusted external content. Escape characters
    # that could alter the generated Markdown link or inject raw HTML.
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = text.replace("[", "\\[").replace("]", "\\]")
    return text or "-"


def event_link(url: str | None, label: str) -> str:
    canonical = canonicalize_url(url)
    if not canonical:
        return label
    return f"[{label}]({canonical})"


def price_label(event: dict[str, Any]) -> str:
    status = event.get("price_status")
    if status == "free":
        return "**Free**"
    if status == "paid":
        price = event.get("price")
        currency = event.get("currency") or ""
        if price is not None:
            amount = f"{float(price):.0f}" if float(price).is_integer() else f"{float(price):.2f}"
            return md_escape(f"Paid {currency} {amount}".strip())
        return "Paid"
    return "Unknown"


def source_label(event: dict[str, Any]) -> str:
    source = SOURCE_LABELS.get(str(event.get("source")), str(event.get("source") or "Unknown").replace("_", " ").title())
    alternative_platforms = {
        str(item.get("source"))
        for item in event.get("alternative_sources") or []
        if isinstance(item, dict) and str(item.get("source") or "") != str(event.get("source") or "")
    }
    count = len(alternative_platforms)
    return f"{source} +{count}" if count else source


def table(rows: list[list[str]]) -> str:
    lines = [
        "| Date | Event | Category | Venue | Price | Source | Register |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def display_venue(event: dict[str, Any]) -> str:
    venue = str(event.get("venue") or "").strip()
    if event.get("format") == "online" and (not venue or venue.lower() in {"online", "online event", "virtual", "virtual event"}):
        return "Online"
    return venue or ("Online" if event.get("format") == "online" else "TBA")


def event_row(event: dict[str, Any]) -> list[str]:
    title = md_escape(event.get("title"))
    event_title = event_link(event.get("source_url"), title)
    register = event_link(event.get("registration_url"), "Register")
    venue = display_venue(event)
    return [
        md_escape(display_event_datetime_range(event)),
        event_title,
        md_escape(event.get("category") or "General Tech"),
        md_escape(venue),
        price_label(event),
        md_escape(source_label(event)),
        register,
    ]


def display_end_bound(event: dict[str, Any], start: datetime) -> datetime | None:
    """Internal visibility bound for an event whose precise end is unknown."""
    end = parse_datetime(event.get("end_at"))
    if end:
        return end
    if event.get("time_precision") in {"date", "unknown"}:
        start_local = start.astimezone(IST)
        return start_local.replace(hour=23, minute=59, second=59, microsecond=0).astimezone(UTC)
    return start + timedelta(hours=12)


def future_events(events: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    rows = []
    for event in events:
        start = parse_datetime(event.get("start_at"))
        end = display_end_bound(event, start) if start else None
        if event.get("status") in {"upcoming", "active"} and start and end and end >= now:
            rows.append(event)
    return sorted(rows, key=lambda item: (parse_datetime(item.get("start_at")) or now, str(item.get("title") or "").lower(), str(item.get("id") or "")))


def section_events(title: str, events: list[dict[str, Any]], empty_text: str, limit: int | None = None) -> str:
    rows = events[:limit] if limit else events
    if not rows:
        return f"### {title}\n\n{empty_text}\n"
    suffix = f"\n\n*Showing {len(rows)} of {len(events)} events.*" if limit and len(events) > len(rows) else ""
    return f"### {title}\n\n" + table([event_row(event) for event in rows]) + suffix + "\n"


def source_attribution(events: list[dict[str, Any]]) -> str:
    counts: dict[str, int] = {}
    for event in events:
        platforms = {str(event.get("source") or "unknown")}
        for alternative in event.get("alternative_sources") or []:
            if isinstance(alternative, dict) and alternative.get("kind") == "alternate" and alternative.get("source"):
                platforms.add(str(alternative["source"]))
        for platform in platforms:
            counts[platform] = counts.get(platform, 0) + 1
    if not counts:
        return "*No source data available yet.*"
    parts = []
    for source, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        label = SOURCE_LABELS.get(source, source.replace("_", " ").title())
        parts.append(f"**{label}** ({count})")
    return "Events are aggregated from " + ", ".join(parts) + "."


def generate_events_section(
    events: list[dict[str, Any]],
    archive: list[dict[str, Any]],
    state: dict[str, Any],
    now: datetime | None = None,
) -> str:
    current = now or datetime.now(timezone.utc)
    upcoming = future_events(events, current)
    ist_now = to_ist(current)
    def occurs_today(event: dict[str, Any]) -> bool:
        start_local = to_ist(event.get("start_at"))
        end_local = to_ist(event.get("end_at")) or start_local
        return bool(start_local and end_local and start_local.date() <= ist_now.date() <= end_local.date())

    today = [event for event in upcoming if occurs_today(event)]
    week_end = current + timedelta(days=7)
    week = [event for event in upcoming if parse_datetime(event.get("start_at")) and parse_datetime(event.get("start_at")) <= week_end]
    hackathons = [event for event in upcoming if event.get("category") == "Hackathon"]
    completed = sorted(
        [event for event in archive if event.get("status") in {"completed", "cancelled"}],
        key=lambda item: str(item.get("start_at") or ""),
        reverse=True,
    )
    timestamp = state.get("last_successful_sync_at") or state.get("last_content_change_at") or current.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    lines = [
        START_MARKER,
        "",
        "## Upcoming Tech Events",
        "",
        f"Last successful synchronization: `{timestamp}`",
        "",
        f"Tracking **{len(upcoming)}** upcoming events, including **{len(hackathons)}** hackathons. Times are shown in IST.",
        "",
        section_events("Today's Events", today, "*No events scheduled for today.*"),
        section_events("This Week", week, "*No events scheduled in the next seven days.*"),
        section_events("Upcoming Hackathons", hackathons, "*No upcoming Hyderabad-linked hackathons found yet.*"),
        section_events("All Upcoming Events", upcoming, "*No upcoming events at the moment. Check back soon or [contribute an event](CONTRIBUTING.md)!*", limit=60),
        "## Event Sources",
        "",
        source_attribution(upcoming),
        "",
        "Machine-readable data: [events.json](data/events.json), [events.csv](data/events.csv), [events.ics](data/events.ics), [archive.json](data/archive.json), [sources.json](data/sources.json).",
        "",
        "## Recently Completed Events",
        "",
    ]
    if completed:
        lines.append(table([event_row(event) for event in completed[:10]]))
        lines.append("")
        lines.append(f"*Showing 10 most recent completed events. Total archived events: {len(completed)}*")
    else:
        lines.append("*No archived events yet.*")
    lines.extend(["", END_MARKER])
    return "\n".join(lines).replace("\n\n\n", "\n\n")


def replace_generated_section(readme: str, generated: str) -> str:
    pattern = re.escape(START_MARKER) + r".*?" + re.escape(END_MARKER)
    if re.search(pattern, readme, re.S):
        return re.sub(pattern, generated, readme, flags=re.S)
    # Legacy repository layout: replace the old upcoming and past event region
    # while preserving communities and every later manually maintained section.
    legacy = re.search(r"## Upcoming Events.*?(?=## Hyderabad Tech/Startup Communities)", readme, re.S)
    if legacy:
        return readme[: legacy.start()] + generated + "\n\n" + readme[legacy.end() :]
    return readme.rstrip() + "\n\n" + generated + "\n"


def update_readme(
    readme_path: str | Path,
    events: list[dict[str, Any]],
    archive: list[dict[str, Any]],
    state: dict[str, Any],
    now: datetime | None = None,
) -> bool:
    path = Path(readme_path)
    current = path.read_text(encoding="utf-8")
    generated = generate_events_section(events, archive, state, now)
    updated = replace_generated_section(current, generated)
    timestamp = state.get("last_successful_sync_at") or state.get("last_content_change_at")
    if timestamp:
        parsed = parse_datetime(timestamp)
        if parsed:
            stamp = parsed.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            updated = re.sub(r"^Last updated: .*$", f"Last updated: {stamp}", updated, flags=re.M)
    if updated != current:
        atomic_write_text(path, updated)
        return True
    return False
