"""Aggregation pipeline orchestration with source-level failure isolation."""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.dedup import deduplicate_events
from src.filters.classifier import accept_event, categorize_event
from src.http import HttpClient
from src.lifecycle import reconcile_events, sort_events, split_active_archive
from src.models import content_hash, iso_now, parse_datetime, validate_event
from src.sources.base import SourceResult
from src.sources.feeds import FeedSource
from src.sources.hackathons import DevfolioSource, HackerEarthSource, UnstopSource
from src.sources.iiit import IIITHyderabadSource
from src.sources.luma import LumaSource
from src.sources.manual import ManualSource
from src.sources.meetup import MeetupSource
from src.sources.structured import AWSUserGroupSource, CIEIIITSource, EventbriteSource, GDGHyderabadSource, HYSEASource, MicrosoftReactorSource, THubSource, TiEHyderabadSource
from src.storage import atomic_write_json, load_events, load_state, write_events_csv, write_events_ics

LOGGER = logging.getLogger(__name__)

SOURCE_CLASSES = {
    "manual": ManualSource,
    "luma": LumaSource,
    "meetup": MeetupSource,
    "eventbrite": EventbriteSource,
    "unstop": UnstopSource,
    "devfolio": DevfolioSource,
    "hackerearth": HackerEarthSource,
    "gdg_hyderabad": GDGHyderabadSource,
    "aws_user_group": AWSUserGroupSource,
    "thub": THubSource,
    "hysea": HYSEASource,
    "tie_hyderabad": TiEHyderabadSource,
    "cie_iiit": CIEIIITSource,
    "iiit_hyderabad": IIITHyderabadSource,
    "microsoft_reactor": MicrosoftReactorSource,
    "feeds": FeedSource,
}

# Accept the former rss_feeds section name as a compatibility alias.
SOURCE_CLASSES["rss_feeds"] = FeedSource


def canonicalize_event_times(event: dict[str, Any]) -> dict[str, Any]:
    result = dict(event)
    for field in ("start_at", "end_at"):
        parsed = parse_datetime(result.get(field))
        if parsed:
            result[field] = parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    result["content_hash"] = content_hash(result)
    return result


def correct_explicit_online_format(event: dict[str, Any]) -> dict[str, Any]:
    """Correct platform location metadata when the event text explicitly says online."""
    result = dict(event)
    if result.get("format") != "in-person":
        return result
    title = str(result.get("title") or "")
    description = str(result.get("description") or "")
    text = title + "\n" + description
    strong_online = any((
        re.search(r"\bonline\s*(?:event)?\s*\)", title, re.I),
        re.search(r"\bthis is an online event\b", text, re.I),
        re.search(r"\b(?:in|via)\s+online\s+mode\b", text, re.I),
        re.search(r"\bformat\s*[:\-]\s*online\b", text, re.I),
        re.search(r"\bevent format\s*[:\-]\s*online\b", text, re.I),
    ))
    if not strong_online:
        return result
    # Hybrid or explicitly on-ground events can mention online participation
    # without being online-only. Do not override those contradictory cases.
    if re.search(r"\b(hybrid|on-ground|in[- ]person)\b", text, re.I):
        return result
    result["format"] = "online"
    venue = str(result.get("venue") or "")
    if venue and "online" not in venue.lower() and "virtual" not in venue.lower():
        result.setdefault("source_listed_venue", venue)
        result["venue"] = None
    address = str(result.get("address") or "")
    if address:
        result.setdefault("source_listed_address", address)
        result["address"] = None
    return result


def prepare_event(event: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    result = correct_explicit_online_format(canonicalize_event_times(event))
    max_chars = int(config.get("pipeline", {}).get("max_description_chars", 1200))
    description = result.get("description")
    if isinstance(description, str) and len(description) > max_chars:
        result["description"] = description[: max_chars - 1].rstrip() + "…"
    category, tags = categorize_event(result, config, preserve_source_tags=False)
    result["category"] = category
    non_topic_tags = {"standard", "vip", "vip tickets", "general admission", "early bird", "late bird"}
    if str(result.get("source_event_id") or "").startswith("legacy-"):
        # Rows migrated from the repository's original hand-maintained format
        # had no platform topic metadata. Do not mistake tags derived during
        # the one-time migration for source evidence.
        result["source_tags"] = ["legacy"]
    elif not isinstance(result.get("source_tags"), list):
        result["source_tags"] = [str(tag) for tag in result.get("tags") or [] if tag]
    source_tags = []
    seen_source_tags = set()
    for tag in result.get("source_tags") or []:
        text_tag = " ".join(str(tag).split())
        key = text_tag.lower()
        if not text_tag or key in non_topic_tags or key in seen_source_tags:
            continue
        seen_source_tags.add(key)
        source_tags.append(text_tag)
    result["source_tags"] = sorted(source_tags, key=str.lower)
    normalized_tags = {" ".join(str(tag).split()).lower() for tag in source_tags + list(tags) if str(tag).strip()}
    result["tags"] = sorted(normalized_tags)
    result["content_hash"] = content_hash(result)
    return result


def enabled_source_names(config: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for name in SOURCE_CLASSES:
        section = config.get("sources", {}).get(name, {})
        enabled = section.get("enabled", True) if name == "manual" else section.get("enabled", False)
        if enabled and name not in names:
            names.append(name)
    return names


def collect_sources(config: dict[str, Any], http: HttpClient, state: dict[str, Any]) -> list[SourceResult]:
    results: list[SourceResult] = []
    sources_config = config.get("sources", {})
    instances = []
    for name in enabled_source_names(config):
        cls = SOURCE_CLASSES[name]
        source_config = dict(sources_config.get(name) or {})
        source_config.setdefault("detail_concurrency", int(config.get("pipeline", {}).get("detail_concurrency", 4)))
        source_config.setdefault("location_names", [str(x) for x in config.get("location", {}).get("names", [])])
        priority_keyword_groups = list((config.get("filtering", {}).get("tech_keywords") or {}).values()) + list((config.get("categories") or {}).values())
        source_config.setdefault("priority_keywords", sorted({str(keyword) for values in priority_keyword_groups for keyword in values}, key=str.lower))
        source_config.setdefault("exclusion_keywords", [str(keyword) for keyword in config.get("filtering", {}).get("exclude_keywords") or []])
        if name == "meetup":
            source_config["runtime_discovered_groups"] = state.get("discovered_meetup_groups") or []
        if name == "luma":
            source_config["runtime_discovered_calendars"] = state.get("discovered_luma_calendars") or []
        instances.append((name, cls(source_config, http)))
    max_workers = int(config.get("pipeline", {}).get("source_concurrency", 1))
    if max_workers <= 1:
        return [instance.collect() for _name, instance in instances]
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {executor.submit(instance.collect): name for name, instance in instances}
        for future in as_completed(future_map):
            try:
                results.append(future.result())
            except Exception as exc:
                name = future_map[future]
                LOGGER.exception("source %s failed outside its isolation boundary", name)
                from src.sources.base import SourceHealth
                health = SourceHealth(name)
                health.errors.append(f"{type(exc).__name__}: {exc}")
                health.finish(False)
                results.append(SourceResult(name, [], health))
    order = {name: index for index, (name, _instance) in enumerate(instances)}
    return sorted(results, key=lambda result: order.get(result.source, 999))


def filter_and_prepare(events: list[dict[str, Any]], config: dict[str, Any], now: datetime) -> tuple[list[dict[str, Any]], dict[str, int]]:
    accepted: list[dict[str, Any]] = []
    rejected: dict[str, int] = {}
    for event in events:
        prepared = prepare_event(event, config)
        schema_errors = validate_event(prepared)
        if schema_errors:
            reason = "schema invalid: " + schema_errors[0]
            rejected[reason] = rejected.get(reason, 0) + 1
            continue
        ok, reasons = accept_event(prepared, config, now)
        if ok:
            accepted.append(prepared)
        else:
            for reason in reasons:
                rejected[reason] = rejected.get(reason, 0) + 1
    return accepted, rejected


def update_source_state(state: dict[str, Any], results: list[SourceResult], now_iso: str) -> None:
    source_state = state.setdefault("sources", {})
    for result in results:
        health = result.health
        previous = source_state.get(result.source, {})
        success_count = int(previous.get("success_count", 0)) + (1 if health.ok else 0)
        failure_count = int(previous.get("failure_count", 0)) + (0 if health.ok else 1)
        total = max(success_count + failure_count, 1)
        source_state[result.source] = {
            "last_run_at": now_iso,
            "last_success_at": now_iso if health.ok else previous.get("last_success_at"),
            "last_status": "ok" if health.ok else "failed",
            "events_discovered": health.events_discovered,
            "events_returned": health.events_returned,
            "errors": health.errors[-5:],
            "success_count": success_count,
            "failure_count": failure_count,
            "success_rate": round(success_count / total, 4),
            "details": health.details,
        }
        if result.source == "meetup":
            valid = health.details.get("valid_group_slugs") or []
            discovered = set(state.get("discovered_meetup_groups") or [])
            discovered.update(valid)
            state["discovered_meetup_groups"] = sorted(discovered)
        if result.source == "luma":
            valid_calendars = health.details.get("discovered_calendar_ids") or []
            discovered_calendars = set(state.get("discovered_luma_calendars") or [])
            discovered_calendars.update(valid_calendars)
            state["discovered_luma_calendars"] = sorted(discovered_calendars)


def write_data_outputs(
    data_dir: str | Path,
    events: list[dict[str, Any]],
    archive: list[dict[str, Any]],
    state: dict[str, Any],
    source_results: list[SourceResult],
    metrics: dict[str, Any],
) -> None:
    data_path = Path(data_dir)
    atomic_write_json(data_path / "events.json", events)
    atomic_write_json(data_path / "archive.json", archive)
    write_events_csv(data_path / "events.csv", events)
    write_events_ics(data_path / "events.ics", events)
    sources_payload = {
        "generated_at": iso_now(),
        "metrics": metrics,
        "sources": [result.health.as_dict() for result in source_results],
        "persistent_source_state": state.get("sources", {}),
    }
    atomic_write_json(data_path / "sources.json", sources_payload)
    atomic_write_json(data_path / "state.json", state)


def split_valid_quarantine(events: list[dict[str, Any]], errors: list[str], label: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    valid: list[dict[str, Any]] = []
    quarantined: list[dict[str, Any]] = []
    for event in events:
        event_errors = validate_event(event)
        if event_errors:
            errors.extend(f"{label}: {event.get('title') or event.get('id') or 'unknown'}: {error}" for error in event_errors)
            row = dict(event)
            row["quarantine_reasons"] = event_errors
            quarantined.append(row)
        else:
            valid.append(event)
    return valid, quarantined


def run_pipeline(
    config: dict[str, Any],
    data_dir: str | Path = "data",
    state_path: str | Path = "data/state.json",
    http: HttpClient | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    current_time = now or datetime.now(timezone.utc).replace(microsecond=0)
    now_iso = current_time.isoformat().replace("+00:00", "Z")
    data_path = Path(data_dir)
    state = load_state(state_path)
    existing = load_events(data_path / "events.json")
    archive = [prepare_event(event, config) for event in load_events(data_path / "archive.json")]
    http = http or HttpClient(
        cache_dir=config.get("http", {}).get("cache_dir", ".cache/http"),
        timeout=float(config.get("http", {}).get("timeout_seconds", 25)),
        max_retries=int(config.get("http", {}).get("max_retries", 3)),
        min_interval=float(config.get("http", {}).get("min_interval_seconds", 0.7)),
        per_host_intervals=config.get("http", {}).get("host_min_intervals") or {},
        use_cache=bool(config.get("http", {}).get("use_cache", False)),
        cache_max_entries=int(config.get("http", {}).get("cache_max_entries", 300)),
        cache_max_age_hours=float(config.get("http", {}).get("cache_max_age_hours", 72)),
        cache_max_response_bytes=int(config.get("http", {}).get("cache_max_response_bytes", 512000)),
    )
    state["metrics"]["total_runs"] = int(state.get("metrics", {}).get("total_runs", 0)) + 1
    results = collect_sources(config, http, state)

    # Re-apply the non-temporal parts of the current filtering rules to stored
    # events. This lets configuration improvements remove previously accepted
    # noise, while temporary source failures still never delete valid events.
    retained_existing = []
    stale_filtered_out = 0
    for event in existing:
        # Stored events are reclassified with current rules before merging.
        # This lets category and tag fixes take effect even when the source text
        # itself did not change, while preserving identity and lifecycle fields.
        refreshed_existing = prepare_event(event, config)
        ok, reasons = accept_event(refreshed_existing, config, current_time)
        if ok or reasons == ["expired"]:
            retained_existing.append(refreshed_existing)
        else:
            stale_filtered_out += 1
    raw_events = [event for result in results for event in result.events]
    prepared, rejection_counts = filter_and_prepare(raw_events, config, current_time)
    deduped, duplicates_removed = deduplicate_events(prepared)
    merged, changes, counts = reconcile_events(retained_existing, deduped, current_time, prepare_fn=lambda event: prepare_event(event, config))
    active, archived, archived_count = split_active_archive(
        merged,
        archive,
        current_time,
        int(config.get("pipeline", {}).get("archive_after_hours", 24)),
    )
    active = sort_events(active)
    archived = sorted(archived, key=lambda item: (str(item.get("start_at") or ""), str(item.get("title") or "").lower()), reverse=True)
    validation_errors: list[str] = []
    valid_events, quarantined_active = split_valid_quarantine(active, validation_errors, "events.json")
    valid_archive, quarantined_archive = split_valid_quarantine(archived, validation_errors, "archive.json")
    quarantined = quarantined_active + quarantined_archive
    successful_sources = sum(1 for result in results if result.health.ok)
    failed_sources = len(results) - successful_sources
    if successful_sources:
        state["last_successful_sync_at"] = now_iso
        state["metrics"]["successful_runs"] = int(state.get("metrics", {}).get("successful_runs", 0)) + 1
    else:
        state["metrics"]["failed_runs"] = int(state.get("metrics", {}).get("failed_runs", 0)) + 1
    meaningful_change = bool(changes or archived_count)
    if meaningful_change:
        state["last_content_change_at"] = now_iso
    update_source_state(state, results, now_iso)
    metrics = {
        "generated_at": now_iso,
        "events_before": len(existing),
        "events_after": len(valid_events),
        "archive_count": len(valid_archive),
        "raw_events": len(raw_events),
        "accepted_events": len(prepared),
        "deduplicated_events": len(deduped),
        "duplicates_removed": duplicates_removed + int(counts.get("existing_duplicates", 0)),
        "new_events": counts["new"],
        "updated_events": counts["updated"],
        "events_archived": archived_count,
        "stale_filtered_out": stale_filtered_out,
        "rejected_events": rejection_counts,
        "successful_sources": successful_sources,
        "failed_sources": failed_sources,
        "failed_requests": http.failed_requests,
        "successful_requests": http.successful_requests,
        "validation_errors": validation_errors,
        "quarantined_events": len(quarantined),
    }
    # Existing events are retained even when a source returns nothing, but if
    # every source failed and there is no valid prior data, avoid writing an
    # empty database over a manually recoverable file.
    if valid_events or valid_archive or successful_sources:
        write_data_outputs(data_path, valid_events, valid_archive, state, results, metrics)
        atomic_write_json(data_path / "quarantine.json", quarantined)
    summary = {
        "metrics": metrics,
        "changes": changes,
        "events": valid_events,
        "archive": valid_archive,
        "state": state,
        "source_results": results,
        "data_changed": meaningful_change,
        "timestamp": now_iso,
    }
    return summary
