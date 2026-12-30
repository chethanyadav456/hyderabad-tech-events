"""Meetup public page integration.

Meetup retired the old unauthenticated REST API. This adapter reads clean,
public, server-rendered category, group, and event pages that are published in
Meetup's own sitemap. It intentionally does not call the robots-disallowed
GraphQL endpoint. As a result, category discovery is limited to the first page
of each clean category URL; that limitation is documented in docs/sources.md.
"""

from __future__ import annotations

import html
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from src.filters.classifier import keyword_matches
from src.models import parse_datetime
from src.sources.base import BaseSource
from src.sources.normalize import build_event, clean_html, clean_text
from src.utils.text import canonicalize_url

SITE_BASE = "https://www.meetup.com"


def extract_next_json(document: str) -> dict[str, Any] | None:
    match = re.search(r'<script id="__NEXT_DATA__" type="application/json"[^>]*>(.*?)</script>', document, re.S)
    if not match:
        return None
    try:
        return json.loads(html.unescape(match.group(1)))
    except json.JSONDecodeError:
        return None


class ApolloState:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state or {}

    def resolve(self, value: Any, depth: int = 0) -> Any:
        if depth > 8:
            return value
        if isinstance(value, dict):
            ref = value.get("__ref")
            if isinstance(ref, str) and ref in self.state:
                return self.resolve(self.state[ref], depth + 1)
            return {key: self.resolve(child, depth + 1) for key, child in value.items() if key != "__typename"}
        if isinstance(value, list):
            return [self.resolve(item, depth + 1) for item in value]
        return value

    def records(self, typename: str) -> list[dict[str, Any]]:
        return [value for value in self.state.values() if isinstance(value, dict) and value.get("__typename") == typename]

    def event_records(self) -> dict[str, dict[str, Any]]:
        records: dict[str, dict[str, Any]] = {}
        for key, value in self.state.items():
            if isinstance(value, dict) and value.get("__typename") == "Event" and value.get("id") and value.get("title"):
                records[str(value["id"])] = value
        return records

    def group_records(self) -> dict[str, dict[str, Any]]:
        records: dict[str, dict[str, Any]] = {}
        for value in self.state.values():
            if isinstance(value, dict) and value.get("__typename") == "Group" and value.get("id"):
                records[str(value["id"])] = value
        return records


def slug_from_event_url(url: str) -> str:
    try:
        parts = [part for part in urlsplit(url).path.split("/") if part]
    except ValueError:
        return ""
    return parts[0] if parts else ""


def nested_find(value: Any, keys: set[str]) -> Any:
    if isinstance(value, dict):
        for key, child in value.items():
            if key in keys and child not in (None, "", [], {}):
                return child
            found = nested_find(child, keys)
            if found not in (None, "", [], {}):
                return found
    elif isinstance(value, list):
        for child in value:
            found = nested_find(child, keys)
            if found not in (None, "", [], {}):
                return found
    return None


class MeetupSource(BaseSource):
    name = "meetup"

    def get_apollo(self, url: str) -> tuple[ApolloState | None, str]:
        response = self.http.get(url, headers={"Accept": "text/html"})
        if response.status_code != 200:
            raise RuntimeError(f"Meetup page {url} returned HTTP {response.status_code}")
        payload = extract_next_json(response.text)
        if not payload:
            return None, response.url
        state = payload.get("props", {}).get("pageProps", {}).get("__APOLLO_STATE__", {})
        if not hasattr(self, "_combined_state"):
            self._combined_state = {}
        self._combined_state.update(state)
        return ApolloState(state), response.url

    def topic_urls(self) -> list[str]:
        topics = self.config.get("topics") or ["technology"]
        return [f"{SITE_BASE}/find/in--hyderabad/{topic}/" for topic in topics]

    def discover_from_topics(self) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[str]]:
        events: dict[str, dict[str, Any]] = {}
        groups: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        for url in self.topic_urls():
            try:
                apollo, _final_url = self.get_apollo(url)
                if apollo is None:
                    errors.append(f"no Apollo state on {url}")
                    continue
                events.update(apollo.event_records())
                groups.update(apollo.group_records())
            except Exception as exc:
                errors.append(f"{url}: {exc}")
        return events, groups, errors

    def discover_group_slugs(self, groups: dict[str, dict[str, Any]], events: dict[str, dict[str, Any]]) -> list[str]:
        slugs: list[str] = []
        for slug in self.config.get("seed_groups") or []:
            if slug not in slugs:
                slugs.append(str(slug))
        configured = set(slugs)
        for slug in self.config.get("runtime_discovered_groups") or []:
            if slug not in slugs:
                slugs.append(str(slug))
        for event in events.values():
            group_ref = event.get("group") or {}
            group = groups.get(str(group_ref.get("__ref", "")).split(":", 1)[-1]) if isinstance(group_ref, dict) else None
            if not group:
                continue
            group_city = str(group.get("city") or "").lower()
            venue = event.get("venue") if isinstance(event.get("venue"), dict) else {}
            venue_text = " ".join(str(venue.get(key) or "") for key in ("city", "address", "name")).lower()
            title = str(event.get("title") or "").lower()
            combined_text = " ".join([
                str(group.get("name") or ""),
                str(group.get("description") or ""),
                str(event.get("title") or ""),
                str(event.get("description") or ""),
            ]).lower()
            tech_terms = (
                "tech", "developer", "software", "programming", "coding", "python", "java",
                "ai", "machine learning", "data", "cloud", "aws", "azure", "devops", "kubernetes",
                "cybersecurity", "security", "blockchain", "web3", "hackathon", "open source",
                "startup", "founder", "product", "ux", "engineering",
            )
            location_match = "hyderabad" in group_city or "hyderabad" in venue_text or "hyderabad" in title or " hyd" in title
            if location_match and keyword_matches(combined_text, list(tech_terms)):
                slug = str(group.get("urlname") or slug_from_event_url(str(event.get("eventUrl") or "")))
                if slug and slug not in slugs and slug not in configured:
                    slugs.append(slug)
        return slugs[: int(self.config.get("max_group_pages", 35))]

    def discover_from_groups(self, slugs: list[str]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[str], list[str]]:
        events: dict[str, dict[str, Any]] = {}
        groups: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        valid_slugs: list[str] = []
        for slug in slugs:
            # The public upcoming-events index exposes many more active events
            # than the group landing page's small embedded preview. Pagination
            # cursors are client-side GraphQL parameters, which robots.txt
            # disallows, so this adapter intentionally uses only the static page.
            url = f"{SITE_BASE}/{slug}/events/?type=upcoming"
            fallback_url = f"{SITE_BASE}/{slug}/"
            try:
                try:
                    apollo, final_url = self.get_apollo(url)
                except Exception:
                    apollo, final_url = None, fallback_url
                if apollo is None or not apollo.group_records():
                    apollo, final_url = self.get_apollo(fallback_url)
                if apollo is None:
                    errors.append(f"no Apollo state on {url}")
                    continue
                group_events = apollo.event_records()
                group_records = apollo.group_records()
                if not group_records:
                    errors.append(f"group unavailable or empty: {slug}")
                    continue
                events.update(group_events)
                groups.update(group_records)
                final_slug = slug_from_event_url(final_url) or slug
                valid_slugs.append(final_slug)
            except Exception as exc:
                errors.append(f"{url}: {exc}")
        return events, groups, errors, sorted(set(valid_slugs))

    def merge_detail(self, base: dict[str, Any], detail: dict[str, Any]) -> dict[str, Any]:
        merged = dict(base)
        for key, value in detail.items():
            if value not in (None, "", [], {}) or key not in merged:
                merged[key] = value
        return merged

    def fetch_event_details(self, event_id: str, event_url: str) -> tuple[dict[str, Any] | None, ApolloState | None]:
        try:
            apollo, _final = self.get_apollo(event_url)
            if apollo is None:
                return None, None
            record = apollo.event_records().get(str(event_id))
            return record, apollo
        except Exception:
            return None, None

    def normalize_record(self, record: dict[str, Any], apollo: ApolloState) -> dict[str, Any] | None:
        event_id = str(record.get("id") or "")
        if not event_id:
            return None
        group = apollo.resolve(record.get("group")) if isinstance(record.get("group"), dict) else {}
        venue = apollo.resolve(record.get("venue")) if isinstance(record.get("venue"), dict) else {}
        photo = apollo.resolve(record.get("featuredEventPhoto") or record.get("displayPhoto")) if isinstance(record.get("featuredEventPhoto") or record.get("displayPhoto"), dict) else {}
        event_url = canonicalize_url(str(record.get("eventUrl") or "")) or f"{SITE_BASE}/events/{event_id}/"
        raw_status = str(record.get("status") or "ACTIVE").upper()
        status = "cancelled" if raw_status in {"CANCELLED", "CANCELED"} else "upcoming"
        event_type = str(record.get("eventType") or "").upper()
        venue_name = clean_text(venue.get("name"))
        venue_city = clean_text(venue.get("city"))
        venue_address = clean_text(venue.get("address"))
        if event_type == "ONLINE" or (venue_name and venue_name.lower() == "online event"):
            event_format = "online"
        elif event_type == "HYBRID":
            event_format = "hybrid"
        else:
            event_format = "in-person"
        description = clean_html(record.get("description"))
        fee = record.get("feeSettings") or {}
        if not isinstance(fee, dict):
            fee = {}
        amount = next((fee.get(field) for field in ("amount", "price", "fee") if fee.get(field) not in (None, "")), None)
        currency = fee.get("currency") or fee.get("currencyCode")
        try:
            price = float(amount) if amount not in (None, "") else None
        except (TypeError, ValueError):
            price = None
        price_status = "paid" if price is not None and price > 0 else ("free" if price == 0 or not record.get("feeSettings") or fee.get("type") == "FREE" else "unknown")
        rsvp_state = str(record.get("rsvpState") or "").upper()
        if "CLOSED" in rsvp_state:
            registration_status = "closed"
        elif "WAITLIST" in rsvp_state:
            registration_status = "waitlist"
        elif "JOIN_OPEN" in rsvp_state or "OPEN" in rsvp_state:
            registration_status = "open"
        else:
            registration_status = "unknown"
        rsvps = record.get("rsvps")
        if isinstance(rsvps, dict):
            total = rsvps.get("totalCount") or rsvps.get("count")
        else:
            total = record.get("goingCount")
        if registration_status == "unknown" and record.get("maxTickets") and total is not None:
            try:
                if int(total) >= int(record.get("maxTickets")):
                    registration_status = "sold_out"
            except (TypeError, ValueError):
                pass
        topics = record.get("topics") or []
        topic_items: list[Any] = []
        if isinstance(topics, list):
            topic_items = topics
        elif isinstance(topics, dict):
            # Detail pages represent topics as a GraphQL connection whose
            # edges contain Apollo references rather than a plain list.
            for edge in topics.get("edges") or []:
                if isinstance(edge, dict) and edge.get("node") is not None:
                    topic_items.append(edge["node"])
        tags: list[str] = []
        for topic in topic_items:
            resolved = apollo.resolve(topic) if isinstance(topic, dict) else topic
            if isinstance(resolved, dict) and resolved.get("name"):
                tags.append(str(resolved["name"]))
            elif isinstance(resolved, str):
                tags.append(resolved)
        organizer = clean_text(group.get("name")) or clean_text(record.get("groupName"))
        timezone = clean_text(group.get("timezone")) or "Asia/Kolkata"
        event = build_event(
            source="meetup",
            source_event_id=event_id,
            title=str(record.get("title") or ""),
            start_at=str(record.get("dateTime") or ""),
            end_at=record.get("endTime"),
            timezone=timezone,
            source_url=event_url,
            registration_url=event_url,
            description=description,
            venue=venue_name,
            address=venue_address or ", ".join(part for part in [venue_city, clean_text(venue.get("state")), clean_text(venue.get("country"))] if part),
            event_format=event_format,
            organizer=organizer,
            tags=tags,
            price=price,
            currency=str(currency).upper() if currency else None,
            price_status=price_status,
            registration_status=registration_status,
            image_url=(photo.get("highResUrl") or photo.get("baseUrl")) if isinstance(photo, dict) else None,
            status=status,
            extra={
                "venue_city": clean_text(venue.get("city")) if isinstance(venue, dict) else None,
                "venue_state": clean_text(venue.get("state")) if isinstance(venue, dict) else None,
                "venue_country": clean_text(venue.get("country")) if isinstance(venue, dict) else None,
                "latitude": venue.get("lat") if isinstance(venue, dict) else None,
                "longitude": venue.get("lon") if isinstance(venue, dict) else None,
                "meetup_group_urlname": group.get("urlname") if isinstance(group, dict) else slug_from_event_url(event_url),
                "rsvp_count": total,
            },
        )
        if not parse_datetime(event.get("start_at")):
            return None
        return event

    def detail_priority(self, record: dict[str, Any]) -> int:
        """Rank limited detail-page work toward plausible Hyderabad tech events."""
        venue = record.get("venue") if isinstance(record.get("venue"), dict) else {}
        text = " ".join(str(value or "") for value in (
            record.get("title"),
            record.get("description"),
            record.get("groupName"),
            venue.get("name"),
            venue.get("city"),
            venue.get("address"),
        )).lower()
        score = 0
        location_names = [str(name).lower() for name in self.config.get("location_names") or ["hyderabad"]]
        if any(name in text for name in location_names):
            score += 6
        tech_matches = keyword_matches(text, [str(item) for item in self.config.get("priority_keywords") or []])
        score += min(len(tech_matches) * 2, 12)
        exclusions = keyword_matches(text, [str(item) for item in self.config.get("exclusion_keywords") or []])
        score -= len(exclusions) * 12
        return score

    @staticmethod
    def detail_worth_fetching(record: dict[str, Any]) -> bool:
        """Avoid spending the detail budget on records already known to be expired."""
        start = parse_datetime(record.get("dateTime"))
        end = parse_datetime(record.get("endTime"))
        now = datetime.now(timezone.utc)
        if end and end < now:
            return False
        if start and not end and start.timestamp() + 12 * 3600 < now.timestamp():
            return False
        return True

    def fetch(self) -> list[dict[str, Any]]:
        topic_events, topic_groups, topic_errors = self.discover_from_topics()
        slugs = self.discover_group_slugs(topic_groups, topic_events)
        group_events, group_groups, group_errors, valid_slugs = self.discover_from_groups(slugs)
        self._runtime_details = {
            "topic_errors": topic_errors,
            "group_errors": group_errors,
            "valid_group_slugs": valid_slugs,
            "candidate_group_slugs": slugs,
        }
        if not (topic_events or group_events) and (topic_errors or group_errors):
            raise RuntimeError("Meetup discovery produced no records; " + "; ".join((topic_errors + group_errors)[:3]))
        records: dict[str, dict[str, Any]] = {}
        # Re-fetching category and group pages just to retain state is wasteful.
        # For normalization, the detail pages provide the authoritative Apollo
        # state. Records without details still resolve inline venue objects.
        for source_records in (topic_events, group_events):
            for event_id, record in source_records.items():
                if event_id not in records:
                    records[event_id] = record
        normalized: list[dict[str, Any]] = []
        max_details = int(self.config.get("max_event_details", 40))
        detail_errors: list[str] = []
        ordered_records = sorted(
            records.items(),
            key=lambda item: (parse_datetime(item[1].get("dateTime")) or datetime.max.replace(tzinfo=timezone.utc), str(item[0])),
        )
        detail_priority = {event_id: self.detail_priority(record) for event_id, record in ordered_records}
        detail_candidates = [
            (event_id, record)
            for event_id, record in ordered_records
            if self.config.get("fetch_event_details", True) and record.get("eventUrl") and self.detail_worth_fetching(record)
        ]
        detail_candidates.sort(key=lambda item: (-detail_priority.get(item[0], 0), parse_datetime(item[1].get("dateTime")) or datetime.max.replace(tzinfo=timezone.utc), str(item[0])))
        detail_items = detail_candidates[:max_details]
        detail_count = len(detail_items)
        detail_results: dict[str, tuple[dict[str, Any] | None, ApolloState | None]] = {}
        workers = max(1, int(self.config.get("detail_concurrency", 4)))
        if detail_items:
            def fetch_one(item: tuple[str, dict[str, Any]]) -> tuple[str, dict[str, Any] | None, ApolloState | None]:
                event_id, record = item
                detail_record, detail_apollo = self.fetch_event_details(event_id, str(record["eventUrl"]))
                return event_id, detail_record, detail_apollo

            if workers == 1 or len(detail_items) == 1:
                outcomes = [fetch_one(item) for item in detail_items]
            else:
                indexed: dict[int, tuple[str, dict[str, Any] | None, ApolloState | None]] = {}
                with ThreadPoolExecutor(max_workers=workers) as executor:
                    futures = {executor.submit(fetch_one, item): index for index, item in enumerate(detail_items)}
                    for future in as_completed(futures):
                        indexed[futures[future]] = future.result()
                outcomes = [indexed[index] for index in sorted(indexed)]
            for event_id, detail_record, detail_apollo in outcomes:
                detail_results[event_id] = (detail_record, detail_apollo)
                if detail_record is None:
                    detail_errors.append(event_id)
        for event_id, record in ordered_records:
            detail_record, detail_apollo = detail_results.get(event_id, (None, None))
            merged = self.merge_detail(record, detail_record or {})
            # Build a small fallback state from the detail page when available.
            # If no detail page was fetched, inline search records still contain
            # enough data for discovery and filtering.
            apollo = detail_apollo or ApolloState(getattr(self, "_combined_state", {}))
            event = self.normalize_record(merged, apollo)
            if event:
                normalized.append(event)
        self._runtime_details["detail_fetch_failures"] = detail_errors
        self._runtime_details["detail_fetches"] = detail_count
        self._runtime_details["detail_candidates"] = len(detail_candidates)
        return normalized

    def collect(self):
        result = super().collect()
        if hasattr(self, "_runtime_details"):
            result.health.details.update(self._runtime_details)
            nonfatal = (self._runtime_details.get("topic_errors") or []) + (self._runtime_details.get("group_errors") or [])
            if result.events and nonfatal:
                result.health.errors.extend(nonfatal[:8])
        return result
