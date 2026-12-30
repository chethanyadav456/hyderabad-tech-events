"""Cross-platform event deduplication and merge logic."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from src.models import content_hash, make_event_id, parse_datetime
from src.utils.text import canonicalize_url, normalize_title, similarity

SOURCE_RANKS = {
    "luma": 90,
    "meetup": 88,
    "eventbrite": 84,
    "microsoft_reactor": 82,
    "gdg_hyderabad": 78,
    "manual": 76,
    "unstop": 72,
    "devfolio": 70,
    "hysea": 68,
    "cie_iiit": 66,
    "iiit_hyderabad": 65,
    "thub": 64,
    "tie_hyderabad": 62,
    "aws_user_group": 60,
    "hackerearth": 55,
    "feeds": 50,
}


def event_quality(event: dict[str, Any]) -> int:
    score = SOURCE_RANKS.get(str(event.get("source")), 40)
    for field in ("description", "end_at", "venue", "address", "organizer", "image_url"):
        if event.get(field):
            score += 3
    if event.get("price_status") != "unknown":
        score += 2
    if event.get("registration_status") != "unknown":
        score += 2
    return score


def same_source_identity(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return (
        left.get("source") == right.get("source")
        and str(left.get("source_event_id") or "") != ""
        and str(left.get("source_event_id")) == str(right.get("source_event_id"))
    )


def identity_urls(event: dict[str, Any]) -> set[str]:
    """URLs that identify this event rather than merely referencing another page."""
    urls: set[str] = set()
    canonical = canonicalize_url(event.get("source_url"))
    if canonical:
        urls.add(canonical)
    for alt in event.get("alternative_sources") or []:
        if isinstance(alt, dict) and alt.get("kind") == "alternate":
            alt_url = canonicalize_url(alt.get("url"))
            if alt_url:
                urls.add(alt_url)
    return urls


def reference_urls(event: dict[str, Any]) -> set[str]:
    urls: set[str] = set()
    for alt in event.get("alternative_sources") or []:
        if isinstance(alt, dict) and alt.get("kind") == "reference":
            canonical = canonicalize_url(alt.get("url"))
            if canonical:
                urls.add(canonical)
    return urls


def url_match(left: dict[str, Any], right: dict[str, Any]) -> bool:
    left_identity = identity_urls(left)
    right_identity = identity_urls(right)
    if left_identity & right_identity:
        return True
    # A reference is strong evidence only when it is the other record's own
    # event URL. This avoids merging unrelated events that merely link the same
    # calendar, group home page, or recurring community URL.
    if reference_urls(left) & right_identity:
        return True
    if reference_urls(right) & left_identity:
        return True
    return False


def close_in_time(left: dict[str, Any], right: dict[str, Any], hours: float = 3.0) -> bool:
    a = parse_datetime(left.get("start_at"))
    b = parse_datetime(right.get("start_at"))
    if not a or not b:
        return False
    return abs(a - b) <= timedelta(hours=hours)


def fuzzy_match(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if not close_in_time(left, right):
        return False
    title_score = similarity(left.get("title"), right.get("title"))
    left_title = normalize_title(left.get("title"))
    right_title = normalize_title(right.get("title"))
    containment = bool(left_title and right_title and (left_title in right_title or right_title in left_title) and min(len(left_title), len(right_title)) >= 12)
    organizer_score = similarity(left.get("organizer"), right.get("organizer")) if left.get("organizer") and right.get("organizer") else 0.0
    venue_score = similarity(left.get("venue"), right.get("venue")) if left.get("venue") and right.get("venue") else 0.0
    address_score = similarity(left.get("address"), right.get("address")) if left.get("address") and right.get("address") else 0.0
    location_score = max(venue_score, address_score)
    left_tokens = [token for token in left_title.split() if not token.isdigit()]
    right_tokens = [token for token in right_title.split() if not token.isdigit()]
    shared_prefix = 0
    for a, b in zip(left_tokens, right_tokens):
        if a != b:
            break
        shared_prefix += 1
    if shared_prefix >= 3 and close_in_time(left, right, hours=1.0) and (organizer_score >= 0.45 or location_score >= 0.35):
        return True
    if title_score < 0.86 and not containment:
        return False
    if organizer_score >= 0.55 or location_score >= 0.45:
        return True
    # Strong title equality plus same date is enough for cross-posted events
    # where one platform exposes only a city and the other exposes a venue.
    return title_score >= 0.94


def is_duplicate(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if same_source_identity(left, right):
        return True
    if url_match(left, right):
        return True
    return fuzzy_match(left, right)


def unique_alternatives(events: list[dict[str, Any]], primary: dict[str, Any]) -> list[dict[str, str]]:
    alternatives: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    primary_url = canonicalize_url(primary.get("source_url"))
    for event in events:
        candidates = []
        for alt in event.get("alternative_sources") or []:
            if isinstance(alt, dict) and alt.get("url"):
                candidates.append(alt)
        if canonicalize_url(event.get("source_url")) != primary_url:
            candidates.append({
                "source": str(event.get("source") or "unknown"),
                "url": str(event.get("source_url") or ""),
                "source_event_id": str(event.get("source_event_id") or ""),
                "kind": "alternate",
            })
        for alt in candidates:
            url = canonicalize_url(alt.get("url")) or str(alt.get("url") or "")
            source = str(alt.get("source") or "unknown")
            if not url or url == primary_url:
                continue
            key = (source, url)
            if key not in seen:
                seen.add(key)
                alternatives.append({
                    "source": source,
                    "url": url,
                    "source_event_id": str(alt.get("source_event_id") or ""),
                    "kind": str(alt.get("kind") or "alternate"),
                })
    return sorted(alternatives, key=lambda item: (item["source"], item["url"]))


def choose_text(existing: Any, incoming: Any, prefer_longer: bool = True) -> Any:
    if existing in (None, ""):
        return incoming
    if incoming in (None, ""):
        return existing
    if prefer_longer and isinstance(existing, str) and isinstance(incoming, str) and len(incoming) > len(existing) * 1.2:
        return incoming
    return existing


def merge_event_cluster(events: list[dict[str, Any]]) -> dict[str, Any]:
    ordered = sorted(events, key=event_quality, reverse=True)
    primary = dict(ordered[0])
    for other in ordered[1:]:
        for field in ("description", "end_at", "timezone", "venue", "address", "organizer", "image_url", "price", "currency"):
            primary[field] = choose_text(primary.get(field), other.get(field))
        if primary.get("price_status") == "unknown" and other.get("price_status") != "unknown":
            primary["price_status"] = other.get("price_status")
        if primary.get("registration_status") == "unknown" and other.get("registration_status") != "unknown":
            primary["registration_status"] = other.get("registration_status")
        if primary.get("format") == "online" and other.get("format") in {"in-person", "hybrid"}:
            primary["format"] = other.get("format")
        if other.get("status") == "cancelled":
            primary["status"] = "cancelled"
        primary["tags"] = sorted(set(primary.get("tags") or []) | set(other.get("tags") or []), key=str.lower)
        primary["source_tags"] = sorted(set(primary.get("source_tags") or []) | set(other.get("source_tags") or []), key=str.lower)
        for key in ("latitude", "longitude", "rsvp_count", "guest_count", "venue_city", "venue_state", "venue_country"):
            if primary.get(key) in (None, "") and other.get(key) not in (None, ""):
                primary[key] = other[key]
        for key, value in other.items():
            if key not in primary or primary.get(key) in (None, "", []):
                primary[key] = value
    primary["alternative_sources"] = unique_alternatives(ordered, primary)
    primary["content_hash"] = content_hash(primary)
    return primary


def deduplicate_events(events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    clusters: list[list[dict[str, Any]]] = []
    for event in events:
        matched: list[int] = []
        for index, cluster in enumerate(clusters):
            if any(is_duplicate(event, member) for member in cluster):
                matched.append(index)
        if not matched:
            clusters.append([event])
            continue
        first = matched[0]
        clusters[first].append(event)
        for index in reversed(matched[1:]):
            clusters[first].extend(clusters[index])
            del clusters[index]
    merged = [merge_event_cluster(cluster) for cluster in clusters]
    return merged, len(events) - len(merged)


def find_existing_match(incoming: dict[str, Any], existing_events: list[dict[str, Any]]) -> int | None:
    # Exact platform identity and canonical URLs are stronger than fuzzy match.
    for index, existing in enumerate(existing_events):
        if same_source_identity(incoming, existing):
            return index
    for index, existing in enumerate(existing_events):
        if url_match(incoming, existing):
            return index
    best_index = None
    best_score = 0.0
    for index, existing in enumerate(existing_events):
        if fuzzy_match(incoming, existing):
            score = similarity(incoming.get("title"), existing.get("title"))
            if score > best_score:
                best_index = index
                best_score = score
    return best_index


def merge_update(existing: dict[str, Any], incoming: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    merged = merge_event_cluster([existing, incoming])
    if same_source_identity(existing, incoming):
        # A fresh record from the same platform is authoritative for mutable
        # scheduling and lifecycle fields. Richer descriptive fields are still
        # retained by merge_event_cluster when the fresh record is sparse.
        for field in ("title", "start_at", "timezone", "format", "status"):
            if incoming.get(field) not in (None, ""):
                merged[field] = incoming[field]
        # End time is scheduling data, but a sparse listing record often simply
        # lacks it. Retain the richer existing end unless the fresh record has
        # one or the source explicitly reports that no precise end is published.
        if incoming.get("end_at") not in (None, ""):
            merged["end_at"] = incoming.get("end_at")
            merged.pop("end_at_availability", None)
        elif incoming.get("end_at_availability") == "not_published":
            merged["end_at"] = None
            merged["end_at_availability"] = "not_published"
        for field in ("venue", "address", "organizer", "description", "image_url", "venue_city", "venue_state", "venue_country", "latitude", "longitude"):
            if incoming.get(field) not in (None, ""):
                merged[field] = incoming[field]
        for field in ("registration_status", "price_status"):
            if incoming.get(field) not in (None, "") and incoming.get(field) != "unknown":
                merged[field] = incoming[field]
        if incoming.get("price_status") not in (None, "", "unknown"):
            # A paid event can become free, and an aggregate zero-to-paid range
            # can make the honest scalar price unknown. In both cases the fresh
            # platform record must be able to clear a stale numeric price.
            merged["price"] = incoming.get("price")
            merged["currency"] = incoming.get("currency")
        if isinstance(incoming.get("source_tags"), list):
            # Platform-supplied topics are factual source metadata. Do not let
            # tags derived by older pipeline versions persist as if the source
            # itself had supplied them.
            merged["source_tags"] = list(incoming.get("source_tags") or [])
    if existing.get("status") == "cancelled" and incoming.get("status") == "upcoming":
        # Most source payloads use "upcoming" as a default rather than an
        # explicit uncancellation signal. Do not let a sparse refresh erase a
        # previously observed cancellation.
        merged["status"] = "cancelled"
    if incoming.get("format") == "online" and incoming.get("source_listed_venue"):
        # The fresh platform record explicitly says the event is online-only.
        # Do not retain a stale physical venue from an earlier platform metadata
        # version merely because the older stored record was more complete.
        merged["venue"] = incoming.get("venue")
        merged["address"] = incoming.get("address")
    if merged.get("status") == "cancelled" and existing.get("status") != "cancelled":
        cancellation_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        merged["cancelled_at"] = cancellation_time
    elif merged.get("status") == "cancelled" and existing.get("cancelled_at"):
        merged["cancelled_at"] = existing.get("cancelled_at")
    elif merged.get("status") != "cancelled":
        merged.pop("cancelled_at", None)
    start_dt = parse_datetime(merged.get("start_at"))
    end_dt = parse_datetime(merged.get("end_at"))
    if start_dt and end_dt and end_dt < start_dt:
        # A sparse refresh must not retain an old end time that belongs to the
        # previous schedule. Unknown is safer than an impossible interval.
        merged["end_at"] = incoming.get("end_at") if incoming.get("end_at") and parse_datetime(incoming.get("end_at")) >= start_dt else None
    merged["id"] = existing.get("id") or incoming.get("id") or make_event_id(merged["title"], merged["start_at"], merged.get("organizer"))
    merged["first_discovered_at"] = existing.get("first_discovered_at") or incoming.get("first_discovered_at")
    merged["content_hash"] = content_hash(merged)
    content_changed = existing.get("content_hash") != merged.get("content_hash")
    # Verification is operational metadata: if the platform returned the same
    # content again, the event was verified again. It is intentionally excluded
    # from content hashing and from the workflow's meaningful-change check so
    # truthful verification timestamps do not cause noisy public commits.
    merged["last_verified_at"] = incoming.get("last_verified_at") or existing.get("last_verified_at")
    merged["updated_at"] = (incoming.get("updated_at") if content_changed else existing.get("updated_at")) or incoming.get("updated_at")
    merged["content_hash"] = content_hash(merged)
    return merged
