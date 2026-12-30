"""Configurable keyword and metadata based event filtering."""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any

from src.models import parse_datetime


def _contains(text: str, keyword: str) -> bool:
    keyword = keyword.lower().strip()
    if not keyword:
        return False
    if re.search(r"[a-z0-9]", keyword):
        pattern = r"(?<![a-z0-9])" + re.escape(keyword) + r"(?![a-z0-9])"
        return re.search(pattern, text) is not None
    return keyword in text


def keyword_matches(text: str, keywords: list[str]) -> list[str]:
    # Some platforms concatenate camel-case words or omit spaces around
    # punctuation, for example "EntranceTest". Split camel boundaries before
    # lowercase matching. A compact alphanumeric fallback also handles text
    # that reached this function after already being lowercased.
    expanded = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    lowered = expanded.lower()
    matches = []
    for keyword in keywords:
        lowered_keyword = keyword.lower()
        if _contains(lowered, lowered_keyword):
            matches.append(keyword)
            continue
        if " " in lowered_keyword:
            optional_space = r"\s*".join(re.escape(part) for part in lowered_keyword.split())
            if re.search(rf"(?<![A-Za-z0-9]){optional_space}(?![A-Za-z0-9])", lowered):
                matches.append(keyword)
    return matches


def flatten_keywords(filter_config: dict[str, Any]) -> list[str]:
    result: list[str] = []
    for values in filter_config.get("tech_keywords", {}).values():
        result.extend(values)
    return sorted(set(result), key=str.lower)


def categorize_event(event: dict[str, Any], config: dict[str, Any], preserve_source_tags: bool = True) -> tuple[str, list[str]]:
    text = " ".join(str(event.get(field) or "") for field in ("title", "description")).lower()
    source_tag_text = " ".join(str(tag) for tag in event.get("source_tags") or []).lower()
    category_text = text + " " + source_tag_text
    categories = config.get("categories", {})
    matched_tags: set[str] = set(str(tag) for tag in event.get("tags") or [] if tag) if preserve_source_tags else set()
    best_category = "General Tech"
    best_score = 0
    category_matches: dict[str, list[str]] = {}
    for category, keywords in categories.items():
        matches = keyword_matches(category_text, [str(k) for k in keywords])
        if matches:
            category_matches[str(category)] = matches
            matched_tags.update(matches)
            # Earlier categories act as tie breakers because dict order is stable.
            if len(matches) > best_score:
                best_category = str(category)
                best_score = len(matches)
    # Hackathon is an event type, not merely another topic. An AI or cloud
    # hackathon belongs in the hackathon section even when its topic keywords
    # occur more often.
    if category_matches.get("Hackathon"):
        best_category = "Hackathon"
    if best_category == "General Tech":
        for group, keywords in config.get("filtering", {}).get("tech_keywords", {}).items():
            matches = keyword_matches(text, [str(k) for k in keywords])
            if matches:
                matched_tags.update(matches)
    return best_category, sorted(matched_tags, key=str.lower)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = math.sin(delta_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    return radius * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def has_hyderabad_location(event: dict[str, Any], config: dict[str, Any]) -> bool:
    location = config.get("location", {})
    names = [str(x).lower() for x in location.get("names", [])]
    explicit_location = " ".join(str(event.get(field) or "") for field in ("venue", "address")).lower()
    # Telangana is a state-wide descriptor, not proof that a venue is in the
    # Hyderabad metropolitan area. It can accompany a real Hyderabad address,
    # but it must not be the only matching location evidence.
    precise_location_names = [name for name in names if name != "telangana"]
    if any(_contains(explicit_location, name) for name in precise_location_names):
        return True
    venue_city = str(event.get("venue_city") or "").strip().lower()
    if venue_city and venue_city not in {"in", "india", "telangana", "ts"} and not any(_contains(venue_city, name) for name in names):
        # Some platforms incorrectly geocode a venue to central Hyderabad even
        # when their own structured city field says otherwise. Explicit city
        # evidence is more trustworthy than those fallback coordinates.
        return False
    lat = event.get("latitude")
    lon = event.get("longitude")
    if lat is not None and lon is not None:
        try:
            center_lat = float(location.get("latitude", 17.385))
            center_lon = float(location.get("longitude", 78.4867))
            distance = haversine_km(float(lat), float(lon), center_lat, center_lon)
            if distance <= float(location.get("radius_km", 55)):
                center_distance = haversine_km(float(lat), float(lon), center_lat, center_lon)
                explicit_match = any(_contains(explicit_location, name) for name in precise_location_names)
                if center_distance > 2.0 or explicit_match or not explicit_location.strip():
                    return True
        except (TypeError, ValueError):
            pass
    # If a physical event has no useful venue text, a Hyderabad claim in the
    # title or organizer is better than dropping it. Explicit non-Hyderabad
    # venue text is not overridden by the organizer.
    if len(explicit_location.strip()) < 8 or explicit_location.strip() in {"online", "tba", "to be announced"}:
        fallback = " ".join(str(event.get(field) or "") for field in ("title", "organizer")).lower()
        # Telangana is broader than the Hyderabad metropolitan area. It is
        # useful supporting evidence in a real address, but it is not enough to
        # infer a Hyderabad venue when the platform provides no location.
        precise_names = [name for name in names if name != "telangana"]
        if any(_contains(fallback, name) for name in precise_names):
            return True
    return False


def has_hyderabad_connection(event: dict[str, Any], config: dict[str, Any]) -> bool:
    if has_hyderabad_location(event, config):
        return True
    location = config.get("location", {})
    names = [str(x).lower() for x in location.get("names", []) if x not in {"isb", "telangana"}]
    text = " ".join(str(event.get(field) or "") for field in ("title", "description", "organizer", "venue", "address")).lower()
    return any(_contains(text, name) for name in names)


def is_tech_relevant(event: dict[str, Any], config: dict[str, Any]) -> tuple[bool, list[str], list[str]]:
    filtering = config.get("filtering", {})
    text = " ".join(str(event.get(field) or "") for field in ("title", "description")).lower()
    # Exclusion and spam rules are metadata based as well as keyword based.
    # Repeated commercial training advertisers often put the strongest signal
    # in the organizer or venue rather than in the event description.
    exclusion_text = " ".join(str(event.get(field) or "") for field in ("title", "description", "organizer", "venue")).lower()
    exclusions = keyword_matches(exclusion_text, [str(k) for k in filtering.get("exclude_keywords", [])])
    spam = keyword_matches(exclusion_text, [str(k) for k in filtering.get("spam_keywords", [])])
    if spam:
        return False, [], [f"spam keyword: {spam[0]}"]
    if exclusions:
        return False, [], [f"excluded keyword: {exclusions[0]}"]
    metadata_tags = event.get("source_tags") if isinstance(event.get("source_tags"), list) else event.get("tags")
    metadata_text = text + " " + " ".join(str(tag) for tag in metadata_tags or []).lower()
    matches: list[str] = []
    for keywords in filtering.get("tech_keywords", {}).values():
        matches.extend(keyword_matches(metadata_text, [str(k) for k in keywords]))
    # Hyderabad startup and founder events are intentionally included even when
    # the description does not name a specific technology.
    if not matches and keyword_matches(text, ["startup", "founder", "entrepreneur", "demo day", "pitch"]):
        matches = ["startup"]
    if not matches:
        return False, [], ["no technology or startup keyword match"]
    return True, sorted(set(matches), key=str.lower), []


def is_expired(event: dict[str, Any], now: datetime | None = None) -> bool:
    current = now or datetime.now(timezone.utc)
    end = parse_datetime(event.get("end_at"))
    if end is not None:
        return end < current
    start = parse_datetime(event.get("start_at"))
    if start is None:
        return True
    # For lifecycle decisions only, missing end times are treated as finished
    # twelve hours after the start. The inferred value is never written out.
    return start.timestamp() + 12 * 3600 < current.timestamp()


def accept_event(event: dict[str, Any], config: dict[str, Any], now: datetime | None = None) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if not event.get("title") or not event.get("start_at"):
        reasons.append("missing title or start time")
    if is_expired(event, now):
        reasons.append("expired")
    relevant, _, relevance_reasons = is_tech_relevant(event, config)
    if not relevant:
        reasons.extend(relevance_reasons)
    event_format = event.get("format")
    if event_format in {"in-person", "hybrid"}:
        if not has_hyderabad_location(event, config):
            reasons.append("outside Hyderabad metropolitan area")
    elif event_format == "online":
        allow_online = config.get("filtering", {}).get("include_online_with_hyderabad_connection", True)
        if not allow_online or not has_hyderabad_connection(event, config):
            reasons.append("online event without Hyderabad community connection")
    else:
        reasons.append("unknown event format")
    return not reasons, reasons
