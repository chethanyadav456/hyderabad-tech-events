"""Event lifecycle reconciliation, change detection, and archival."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from src.dedup import deduplicate_events, find_existing_match, merge_update
from src.models import content_hash, make_event_id, parse_datetime


@dataclass
class EventChange:
    kind: str
    event: dict[str, Any]
    previous: dict[str, Any] | None = None
    details: dict[str, Any] = None


def lifecycle_end(event: dict[str, Any]) -> datetime | None:
    end = parse_datetime(event.get("end_at"))
    if end:
        return end
    start = parse_datetime(event.get("start_at"))
    if start:
        return start + timedelta(hours=12)
    return None


def temporal_status(event: dict[str, Any], now: datetime) -> str:
    if event.get("status") == "cancelled":
        return "cancelled"
    start = parse_datetime(event.get("start_at"))
    end = lifecycle_end(event)
    if start and end and start <= now <= end:
        return "active"
    if end and end < now:
        return "completed"
    return "upcoming"


def refresh_status(event: dict[str, Any], now: datetime) -> dict[str, Any]:
    updated = dict(event)
    updated["status"] = temporal_status(updated, now)
    updated["content_hash"] = content_hash(updated)
    return updated


def detect_update_changes(previous: dict[str, Any], current: dict[str, Any]) -> list[EventChange]:
    changes: list[EventChange] = []
    if previous.get("status") != "cancelled" and current.get("status") == "cancelled":
        changes.append(EventChange("cancelled", current, previous))
    if previous.get("start_at") != current.get("start_at"):
        changes.append(EventChange("rescheduled", current, previous, {
            "previous_start_at": previous.get("start_at"),
            "previous_end_at": previous.get("end_at"),
        }))
    elif previous.get("end_at") != current.get("end_at"):
        if previous.get("end_at") and current.get("end_at"):
            changes.append(EventChange("rescheduled", current, previous, {
                "previous_start_at": previous.get("start_at"),
                "previous_end_at": previous.get("end_at"),
            }))
        else:
            # Adding or removing knowledge of an end time is not evidence that
            # the event itself was rescheduled. Treat it as a detail update.
            changes.append(EventChange("updated", current, previous, {
                "previous_end_at": previous.get("end_at"),
            }))
    if (previous.get("venue"), previous.get("address")) != (current.get("venue"), current.get("address")):
        changes.append(EventChange("venue_changed", current, previous, {
            "previous_venue": previous.get("venue"),
            "previous_address": previous.get("address"),
        }))
    if previous.get("registration_status") != current.get("registration_status"):
        if current.get("registration_status") == "sold_out":
            changes.append(EventChange("sold_out", current, previous))
        elif current.get("registration_status") == "closed":
            changes.append(EventChange("registration_closed", current, previous))
    if not changes and previous.get("content_hash") != current.get("content_hash"):
        changes.append(EventChange("updated", current, previous))
    return changes


def reconcile_events(
    existing_events: list[dict[str, Any]],
    incoming_events: list[dict[str, Any]],
    now: datetime | None = None,
    prepare_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[EventChange], dict[str, int]]:
    current_time = now or datetime.now(timezone.utc)
    consolidated, existing_duplicates = deduplicate_events(existing_events)
    current_events = [refresh_status(event, current_time) for event in consolidated]
    changes: list[EventChange] = []
    new_count = 0
    updated_count = 0
    for incoming in incoming_events:
        incoming = refresh_status(dict(incoming), current_time)
        if prepare_fn is not None:
            incoming = prepare_fn(incoming)
        if incoming.get("status") == "cancelled" and not incoming.get("cancelled_at"):
            incoming["cancelled_at"] = current_time.replace(microsecond=0).isoformat()
        match_index = find_existing_match(incoming, current_events)
        if match_index is None:
            if not incoming.get("id"):
                incoming["id"] = make_event_id(incoming["title"], incoming["start_at"], incoming.get("organizer"))
            incoming["content_hash"] = content_hash(incoming)
            current_events.append(incoming)
            changes.append(EventChange("new", incoming, None))
            new_count += 1
            continue
        previous = current_events[match_index]
        merged = merge_update(previous, incoming, current_time)
        merged = refresh_status(merged, current_time)
        if prepare_fn is not None:
            merged = prepare_fn(merged)
        if previous.get("status") != "cancelled" and merged.get("status") == "cancelled" and not merged.get("cancelled_at"):
            merged["cancelled_at"] = current_time.replace(microsecond=0).isoformat()
        changes.extend(detect_update_changes(previous, merged))
        if previous.get("content_hash") != merged.get("content_hash"):
            updated_count += 1
        current_events[match_index] = merged
    return current_events, changes, {"new": new_count, "updated": updated_count, "existing_duplicates": existing_duplicates}


def split_active_archive(
    events: list[dict[str, Any]],
    archive: list[dict[str, Any]],
    now: datetime | None = None,
    archive_after_hours: int = 24,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    current_time = now or datetime.now(timezone.utc)
    cutoff = current_time - timedelta(hours=archive_after_hours)
    active: list[dict[str, Any]] = []
    archived = list(archive)
    archived_ids = {str(item.get("id")) for item in archived}
    newly_archived = 0
    for event in events:
        refreshed = refresh_status(event, current_time)
        end = lifecycle_end(refreshed)
        should_archive = refreshed.get("status") == "completed" and end and end < cutoff
        if refreshed.get("status") == "cancelled":
            cancelled_at = parse_datetime(refreshed.get("cancelled_at"))
            should_archive = bool(cancelled_at and cancelled_at < cutoff) or bool(end and end < cutoff)
        if should_archive:
            if str(refreshed.get("id")) not in archived_ids:
                archived.append(refreshed)
                archived_ids.add(str(refreshed.get("id")))
                newly_archived += 1
            continue
        active.append(refreshed)
    return active, archived, newly_archived


def sort_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(events, key=lambda item: (str(item.get("start_at") or "9999"), str(item.get("title") or "").lower(), str(item.get("id") or "")))
