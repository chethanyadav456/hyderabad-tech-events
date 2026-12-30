"""Luma public discovery integration.

Luma does not document this endpoint as a stable public API. The adapter uses
only the same unauthenticated read-only JSON and event pages that the public
site serves to signed-out visitors. It does not log in or access attendee data.
"""

from __future__ import annotations

import html
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from src.models import parse_datetime
from src.sources.base import BaseSource
from src.sources.normalize import build_event, clean_text
from src.utils.text import platform_for_url, prose_mirror_text, prose_mirror_urls

API_BASE = "https://api.lu.ma"
SITE_BASE = "https://luma.com"


def contains_term(text: str, term: str) -> bool:
    term = term.lower().strip()
    if not term:
        return False
    if re.search(r"[a-z0-9]", term):
        return re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text) is not None
    return term in text


def find_key(value: Any, wanted: str) -> Any:
    if isinstance(value, dict):
        if wanted in value:
            return value[wanted]
        for child in value.values():
            found = find_key(child, wanted)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = find_key(child, wanted)
            if found is not None:
                return found
    return None


def extract_next_json(document: str) -> dict[str, Any] | None:
    match = re.search(r'<script id="__NEXT_DATA__" type="application/json"[^>]*>(.*?)</script>', document, re.S)
    if not match:
        return None
    try:
        return json.loads(html.unescape(match.group(1)))
    except json.JSONDecodeError:
        return None


class LumaSource(BaseSource):
    name = "luma"

    @property
    def headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "Origin": SITE_BASE,
            "Referer": SITE_BASE + "/",
        }

    def discover_entries(self) -> list[dict[str, Any]]:
        entries_by_id: dict[str, dict[str, Any]] = {}
        queries = self.config.get("queries") or [{"slug": None}]
        for query_config in queries:
            cursor = None
            for _page in range(int(self.config.get("max_pages", 6))):
                params: dict[str, Any] = {
                    "latitude": self.config.get("latitude", 17.3850),
                    "longitude": self.config.get("longitude", 78.4867),
                    "pagination_limit": int(self.config.get("pagination_limit", 50)),
                }
                slug = query_config.get("slug") if isinstance(query_config, dict) else None
                if slug:
                    params["slug"] = slug
                if cursor:
                    params["pagination_cursor"] = cursor
                response = self.http.get(f"{API_BASE}/discover/get-paginated-events", params=params, headers=self.headers)
                if response.status_code != 200:
                    raise RuntimeError(f"Luma discovery returned HTTP {response.status_code}")
                payload = response.json()
                entries = payload.get("entries") or []
                for entry in entries:
                    event = entry.get("event") or {}
                    api_id = event.get("api_id") or entry.get("api_id")
                    if api_id:
                        entries_by_id[str(api_id)] = entry
                cursor = payload.get("next_cursor")
                if not payload.get("has_more") or not cursor:
                    break
        return list(entries_by_id.values())

    def detail_from_api(self, event_api_id: str) -> dict[str, Any]:
        response = self.http.get(f"{API_BASE}/event/get", params={"event_api_id": event_api_id}, headers=self.headers)
        if response.status_code != 200:
            return {}
        return response.json()

    def detail_from_page(self, slug: str) -> dict[str, Any]:
        response = self.http.get(f"{SITE_BASE}/{slug}", headers={"Accept": "text/html"})
        if response.status_code != 200:
            return {}
        payload = extract_next_json(response.text)
        if not payload:
            return {}
        initial = find_key(payload, "initialData")
        if isinstance(initial, dict) and initial.get("kind") == "event" and isinstance(initial.get("data"), dict):
            return initial["data"]
        data = find_key(payload, "data")
        return data if isinstance(data, dict) else {}

    def fetch_details(self, entry: dict[str, Any]) -> dict[str, Any]:
        event = entry.get("event") or {}
        api_id = str(event.get("api_id") or entry.get("api_id") or "")
        slug = str(event.get("url") or "")
        detail: dict[str, Any] = {}
        if api_id:
            detail = self.detail_from_api(api_id)
        if slug and self.config.get("fetch_event_pages", False):
            page_detail = self.detail_from_page(slug)
            if page_detail:
                # The page can embed fields omitted by the JSON endpoint.
                # Merge page data over API data only
                # for keys that are absent or richer.
                for key, value in page_detail.items():
                    if key not in detail or detail.get(key) in (None, {}, []):
                        detail[key] = value
                page_event = page_detail.get("event") or {}
                api_event = detail.get("event") or {}
                if page_event and api_event:
                    merged_event = dict(api_event)
                    for key, value in page_event.items():
                        if key not in merged_event or merged_event.get(key) in (None, {}, []):
                            merged_event[key] = value
                    detail["event"] = merged_event
        return detail

    def normalize_entry(self, entry: dict[str, Any], detail: dict[str, Any] | None = None) -> dict[str, Any]:
        detail = detail or {}
        event = dict(entry.get("event") or {})
        detail_event = detail.get("event") or {}
        merged_event = dict(event)
        for key, value in detail_event.items():
            if key not in merged_event or merged_event.get(key) in (None, {}, []):
                merged_event[key] = value
        event = merged_event
        api_id = str(event.get("api_id") or entry.get("api_id"))
        slug = str(event.get("url") or "")
        source_url = f"{SITE_BASE}/{slug}" if slug else f"{SITE_BASE}/event/{api_id}"
        geo = event.get("geo_address_info") or {}
        coordinate = event.get("coordinate") or geo.get("place_coordinate") or {}
        location_type = str(event.get("location_type") or "").lower()
        if location_type in {"online", "virtual"} or (event.get("virtual_info") and not geo):
            event_format = "online"
        elif location_type in {"hybrid"}:
            event_format = "hybrid"
        else:
            event_format = "in-person"
        calendar = detail.get("calendar") or entry.get("calendar") or {}
        hosts = detail.get("hosts") or entry.get("hosts") or []
        host_names = [clean_text(host.get("name")) for host in hosts if isinstance(host, dict) and host.get("name")]
        calendar_name = clean_text(calendar.get("name"))
        if calendar_name and calendar_name.lower() != "personal":
            organizer = calendar_name
        elif host_names:
            organizer = ", ".join(host_names[:2])
        else:
            organizer = calendar_name
        description_mirror = find_key(detail, "description_mirror")
        description = prose_mirror_text(description_mirror) if description_mirror else None
        alternative_sources = []
        if description_mirror:
            for url in prose_mirror_urls(description_mirror):
                platform = platform_for_url(url)
                if platform and platform != "luma":
                    alternative_sources.append({"source": platform, "url": url, "source_event_id": "", "kind": "reference"})
        if not description:
            description = clean_text(geo.get("description"))
        ticket_info = dict(entry.get("ticket_info") or {})
        ticket_types = detail.get("ticket_types") or []
        prices = []
        currencies = []
        ticket_type_names = []
        for ticket in ticket_types:
            if not isinstance(ticket, dict):
                continue
            if ticket.get("cents") is not None:
                try:
                    prices.append(float(ticket["cents"]) / 100.0)
                except (TypeError, ValueError):
                    pass
            if ticket.get("currency"):
                currencies.append(str(ticket["currency"]).upper())
            if ticket.get("name"):
                ticket_type_names.append(str(ticket["name"]))
        if ticket_info.get("price") is not None:
            try:
                prices.append(float(ticket_info["price"]))
            except (TypeError, ValueError):
                pass
        is_free = bool(ticket_info.get("is_free")) or any(t.get("type") == "free" for t in ticket_types if isinstance(t, dict))
        positive_prices = [value for value in prices if value > 0]
        if positive_prices:
            price_status = "paid"
            price = min(positive_prices)
        elif is_free:
            price_status = "free"
            price = None
        else:
            price_status = "unknown"
            price = None
        currency = currencies[0] if currencies else None
        availability = str(entry.get("registration_availability") or detail.get("registration_availability") or "").lower()
        if ticket_info.get("is_sold_out") or availability in {"sold_out", "soldout"}:
            registration_status = "sold_out"
        elif entry.get("waitlist_active") or ticket_info.get("waitlist_active"):
            registration_status = "waitlist"
        elif availability == "open" or ticket_info:
            registration_status = "open"
        elif availability in {"closed", "ended"}:
            registration_status = "closed"
        else:
            registration_status = "unknown"
        categories = detail.get("categories") or []
        tags = [str(cat.get("name")) for cat in categories if isinstance(cat, dict) and cat.get("name")]
        tags.extend(ticket_type_names[:2])
        status = "cancelled" if str(event.get("status") or "").lower() == "cancelled" else "upcoming"
        latitude = coordinate.get("latitude")
        longitude = coordinate.get("longitude")
        venue = clean_text(geo.get("address") or geo.get("short_address") or geo.get("sublocality") or geo.get("city"))
        address = clean_text(geo.get("full_address") or geo.get("short_address") or geo.get("city_state"))
        return build_event(
            source="luma",
            source_event_id=api_id,
            title=str(event.get("name") or ""),
            start_at=str(event.get("start_at") or entry.get("start_at") or ""),
            end_at=event.get("end_at"),
            timezone=event.get("timezone") or "Asia/Kolkata",
            source_url=source_url,
            registration_url=source_url,
            description=description,
            venue=venue,
            address=address,
            event_format=event_format,
            organizer=organizer,
            tags=tags,
            price=price,
            currency=currency,
            price_status=price_status,
            registration_status=registration_status,
            image_url=event.get("cover_url") or event.get("social_image_url"),
            alternative_sources=alternative_sources,
            status=status,
            extra={"latitude": latitude, "longitude": longitude, "guest_count": entry.get("guest_count"), "luma_slug": slug},
        )

    def fetch_details_many(self, items: list[tuple[str, dict[str, Any]]]) -> tuple[dict[str, dict[str, Any]], list[str]]:
        """Fetch event details concurrently while preserving deterministic input order."""
        details: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        workers = max(1, int(self.config.get("detail_concurrency", 4)))

        def one(item: tuple[str, dict[str, Any]]) -> tuple[str, dict[str, Any], str | None]:
            event_id, entry = item
            try:
                return event_id, self.fetch_details(entry), None
            except Exception as exc:
                return event_id, {}, f"{event_id}: {exc}"

        if workers == 1 or len(items) <= 1:
            outcomes = [one(item) for item in items]
        else:
            indexed: dict[int, tuple[str, dict[str, Any], str | None]] = {}
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = {executor.submit(one, item): index for index, item in enumerate(items)}
                for future in as_completed(futures):
                    indexed[futures[future]] = future.result()
            outcomes = [indexed[index] for index in sorted(indexed)]
        for event_id, detail, error in outcomes:
            if detail:
                details[event_id] = detail
            if error:
                errors.append(error)
        return details, errors

    def resolve_calendar_id(self, value: str) -> str | None:
        text = str(value or "").strip().strip("/")
        if not text:
            return None
        if text.startswith("cal-"):
            return text
        response = self.http.get(f"{API_BASE}/url", params={"url": text}, headers=self.headers)
        if response.status_code != 200:
            return None
        payload = response.json()
        calendar = (payload.get("data") or {}).get("calendar") or {}
        return str(calendar.get("api_id") or "") or None

    def discover_calendar_entries(self, calendar_api_id: str) -> list[dict[str, Any]]:
        entries_by_event: dict[str, dict[str, Any]] = {}
        cursor = None
        for _page in range(int(self.config.get("max_calendar_pages", 2))):
            params: dict[str, Any] = {
                "calendar_api_id": calendar_api_id,
                "period": "future",
                "pagination_limit": int(self.config.get("pagination_limit", 50)),
            }
            if cursor:
                params["pagination_cursor"] = cursor
            response = self.http.get(f"{API_BASE}/calendar/get-items", params=params, headers=self.headers)
            if response.status_code != 200:
                raise RuntimeError(f"Luma calendar returned HTTP {response.status_code}")
            payload = response.json()
            for entry in payload.get("entries") or []:
                event = entry.get("event") or {}
                event_id = event.get("api_id") or entry.get("event_api_id")
                if event_id:
                    entries_by_event[str(event_id)] = entry
            cursor = payload.get("next_cursor")
            if not payload.get("has_more") or not cursor:
                break
        return list(entries_by_event.values())

    def calendar_entry_maybe_relevant(self, entry: dict[str, Any]) -> bool:
        """Cheaply reject clearly non-Hyderabad calendar entries before detail fetches."""
        event = entry.get("event") or {}
        geo = event.get("geo_address_info") if isinstance(event.get("geo_address_info"), dict) else {}
        names = [str(name).lower() for name in self.config.get("location_names") or ["hyderabad", "secunderabad", "hitec city", "madhapur", "gachibowli", "financial district", "kondapur", "cyberabad"]]
        text_parts = [
            str(event.get("name") or ""),
            str(geo.get("city") or ""),
            str(geo.get("city_state") or ""),
            str(geo.get("region") or ""),
            str(geo.get("sublocality") or ""),
            str(geo.get("address") or ""),
            str(geo.get("full_address") or ""),
        ]
        location_text = " ".join(text_parts).lower()
        if any(contains_term(location_text, name) for name in names):
            return True
        coordinate = event.get("coordinate") if isinstance(event.get("coordinate"), dict) else {}
        lat = coordinate.get("latitude")
        lon = coordinate.get("longitude")
        if lat is not None and lon is not None:
            try:
                lat_f = float(lat)
                lon_f = float(lon)
                # A generous bounding box around the Hyderabad metropolitan
                # region. This is only a cost-saving prefilter; final policy
                # filtering remains in the central classifier.
                if not (16.45 <= lat_f <= 18.35 and 77.35 <= lon_f <= 79.55):
                    return False
            except (TypeError, ValueError):
                pass
        city = str(geo.get("city") or geo.get("city_state") or "").strip().lower()
        if city and city not in {"in", "india", "telangana", "ts"}:
            return False
        return True

    @staticmethod
    def calendar_ids_from_detail(detail: dict[str, Any]) -> set[str]:
        ids: set[str] = set()
        candidates = []
        calendar = detail.get("calendar")
        if isinstance(calendar, dict):
            candidates.append(calendar)
        for item in detail.get("collaborating_calendars") or []:
            if isinstance(item, dict):
                candidates.append(item.get("calendar") if isinstance(item.get("calendar"), dict) else item)
        for calendar in candidates:
            api_id = str(calendar.get("api_id") or "")
            if not api_id:
                continue
            if calendar.get("is_personal") or str(calendar.get("name") or "").lower() == "personal":
                continue
            if str(calendar.get("access_level") or "public").lower() != "public":
                continue
            ids.add(api_id)
        return ids

    @staticmethod
    def entry_event_id(entry: dict[str, Any]) -> str:
        event = entry.get("event") or {}
        return str(event.get("api_id") or entry.get("api_id") or "")

    def fetch(self) -> list[dict[str, Any]]:
        entries_by_id = {self.entry_event_id(entry): entry for entry in self.discover_entries() if self.entry_event_id(entry)}
        detail_map: dict[str, dict[str, Any]] = {}
        calendar_ids: set[str] = set()
        calendar_errors: list[str] = []
        fetch_details = bool(self.config.get("fetch_details", True))
        max_detail_events = int(self.config.get("max_detail_events", 80))
        detail_errors: list[str] = []
        detail_attempts = 0
        if fetch_details:
            initial_items = sorted(
                entries_by_id.items(),
                key=lambda item: str((item[1].get("event") or {}).get("start_at") or item[1].get("start_at") or "9999"),
            )
            initial_limited = initial_items[:max_detail_events]
            detail_attempts = len(initial_limited)
            detail_map, detail_errors = self.fetch_details_many(initial_limited)
            for detail in detail_map.values():
                calendar_ids.update(self.calendar_ids_from_detail(detail))
        for configured in self.config.get("calendars") or []:
            try:
                resolved = self.resolve_calendar_id(str(configured))
                if resolved:
                    calendar_ids.add(resolved)
            except Exception as exc:
                calendar_errors.append(f"calendar {configured}: {exc}")
        for cached in self.config.get("runtime_discovered_calendars") or []:
            if str(cached).startswith("cal-"):
                calendar_ids.add(str(cached))
        max_calendars = int(self.config.get("max_calendars", 12))
        calendar_prefiltered = 0
        for calendar_id in sorted(calendar_ids)[:max_calendars]:
            try:
                for entry in self.discover_calendar_entries(calendar_id):
                    event_id = self.entry_event_id(entry)
                    if not event_id:
                        continue
                    if event_id not in entries_by_id and not self.calendar_entry_maybe_relevant(entry):
                        calendar_prefiltered += 1
                        continue
                    entries_by_id.setdefault(event_id, entry)
            except Exception as exc:
                calendar_errors.append(f"calendar {calendar_id}: {exc}")
        remaining_items = [
            (event_id, entry)
            for event_id, entry in entries_by_id.items()
            if fetch_details and event_id not in detail_map
        ][: max(0, max_detail_events - detail_attempts)]
        if remaining_items:
            extra_details, extra_errors = self.fetch_details_many(remaining_items)
            detail_map.update(extra_details)
            detail_errors.extend(extra_errors)
            detail_attempts += len(remaining_items)
        results = []
        detail_fetches = len(detail_map)
        for event_id, entry in entries_by_id.items():
            detail = detail_map.get(event_id, {})
            event = self.normalize_entry(entry, detail)
            if parse_datetime(event.get("start_at")):
                results.append(event)
        self._runtime_details = {
            "discovered_calendar_ids": sorted(calendar_ids),
            "calendar_errors": calendar_errors,
            "detail_errors": detail_errors,
            "detail_attempts": detail_attempts,
            "calendar_prefiltered": calendar_prefiltered,
            "calendar_count": len(calendar_ids),
            "detail_fetches": detail_fetches,
        }
        return results

    def collect(self):
        result = super().collect()
        if hasattr(self, "_runtime_details"):
            result.health.details.update(self._runtime_details)
        return result
