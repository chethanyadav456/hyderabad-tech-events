"""Structured-data and static HTML adapters for local institutions."""

from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import datetime
from typing import Any
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from src.models import parse_datetime
from src.sources.base import BaseSource
from src.sources.normalize import build_event, clean_html, clean_text
from src.utils.text import canonicalize_url

IST = ZoneInfo("Asia/Kolkata")


def jsonld_objects(document: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(document, "html.parser")
    objects: list[dict[str, Any]] = []

    def add(value: Any) -> None:
        if isinstance(value, dict):
            objects.append(value)
            for key in ("@graph", "itemListElement"):
                child = value.get(key)
                if isinstance(child, list):
                    for item in child:
                        add(item)
                        if isinstance(item, dict) and isinstance(item.get("item"), dict):
                            add(item["item"])
        elif isinstance(value, list):
            for item in value:
                add(item)

    for script in soup.select('script[type="application/ld+json"]'):
        text = script.string or script.get_text()
        if not text.strip():
            continue
        try:
            add(json.loads(html.unescape(text.strip())))
        except json.JSONDecodeError:
            continue
    return objects


def schema_events(document: str) -> list[dict[str, Any]]:
    events = []
    for obj in jsonld_objects(document):
        obj_type = obj.get("@type")
        types = obj_type if isinstance(obj_type, list) else [obj_type]
        if any(str(item).lower().endswith("event") for item in types if item):
            events.append(obj)
    return events


def embedded_window_json(document: str, name: str) -> dict[str, Any] | None:
    """Parse a JSON object assigned to a window variable in a script block."""
    marker = f"window.{name}"
    index = document.find(marker)
    if index < 0:
        return None
    start = document.find("=", index + len(marker)) + 1
    if start <= 0:
        return None
    while start < len(document) and document[start].isspace():
        start += 1
    try:
        value, _end = json.JSONDecoder().raw_decode(document, start)
    except (json.JSONDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def eventbrite_search_rows(document: str) -> list[dict[str, Any]]:
    """Extract public destination-search rows embedded in Eventbrite HTML."""
    payload = embedded_window_json(document, "__REACT_QUERY_STATE__")
    if not payload:
        return []
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for query in payload.get("queries") or []:
        if not isinstance(query, dict):
            continue
        data = ((query.get("state") or {}).get("data") or {})
        if isinstance(data.get("data"), dict):
            data = data["data"]
        events = data.get("events") if isinstance(data, dict) else None
        if not isinstance(events, dict):
            continue
        for row in events.get("results") or []:
            if not isinstance(row, dict):
                continue
            key = str(row.get("eventbrite_event_id") or row.get("id") or row.get("url") or "")
            if key and key not in seen:
                seen.add(key)
                rows.append(row)
    return rows


def eventbrite_datetime(date_value: Any, time_value: Any, timezone_name: Any, *, end_of_day: bool = False) -> str | None:
    if not isinstance(date_value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_value.strip()):
        return None
    try:
        zone = ZoneInfo(str(timezone_name or "Asia/Kolkata"))
    except Exception:
        zone = IST
    try:
        date_part = datetime.fromisoformat(date_value.strip()).date()
    except ValueError:
        return None
    hour = 23 if end_of_day else 0
    minute = 59 if end_of_day else 0
    second = 59 if end_of_day else 0
    if not end_of_day and isinstance(time_value, str):
        match = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", time_value.strip())
        if match:
            hour = int(match.group(1))
            minute = int(match.group(2))
            second = int(match.group(3) or 0)
    if hour > 23 or minute > 59 or second > 59:
        return None
    return datetime.combine(date_part, datetime.min.time(), zone).replace(hour=hour, minute=minute, second=second).isoformat()


def parse_ist_datetime(date_text: str, time_text: str | None = None) -> tuple[str | None, str | None, str | None]:
    date_text = re.sub(r"\s+", " ", date_text.replace("\u202f", " ").replace("\u00a0", " ")).strip()
    time_text = re.sub(r"\s+", " ", (time_text or "").replace("\u202f", " ").replace("\u00a0", " ")).strip()
    # Webflow cards commonly combine date and time in one string, for example
    # "Dec 11, 2025, 6:30 - 8:30 PM". Keep the date portion for date parsing.
    combined = re.match(r"((?:\d{1,2}\s+)?[A-Za-z]+\s+\d{1,2},\s+\d{4}),(\s+.+)$", date_text)
    if combined:
        date_text, time_text = combined.group(1), combined.group(2)
    date_value = None
    for fmt in ("%d/%m/%Y", "%d %B %Y", "%B %d, %Y", "%b %d, %Y", "%d %b %Y"):
        try:
            date_value = datetime.strptime(date_text, fmt).date()
            break
        except ValueError:
            pass
    if date_value is None:
        return None, None, None
    if not time_text:
        return datetime.combine(date_value, datetime.min.time(), IST).isoformat(), None, "date"
    match = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(AM|PM|am|pm)?\s*[-\u2013\u2014to]+\s*(\d{1,2})(?::(\d{2}))?\s*(AM|PM|am|pm)?", time_text)
    if match:
        start_hour = int(match.group(1))
        start_min = int(match.group(2) or 0)
        start_meridiem = (match.group(3) or match.group(6) or "").lower()
        end_hour = int(match.group(4))
        end_min = int(match.group(5) or 0)
        end_meridiem = (match.group(6) or match.group(3) or "").lower()
        def adjust(hour: int, meridiem: str) -> int:
            if meridiem == "pm" and hour != 12:
                return hour + 12
            if meridiem == "am" and hour == 12:
                return 0
            return hour
        start = datetime.combine(date_value, datetime.min.time(), IST).replace(hour=adjust(start_hour, start_meridiem), minute=start_min)
        end = datetime.combine(date_value, datetime.min.time(), IST).replace(hour=adjust(end_hour, end_meridiem), minute=end_min)
        return start.isoformat(), end.isoformat(), "datetime"
    single = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(AM|PM|am|pm)", time_text)
    if single:
        hour = int(single.group(1))
        minute = int(single.group(2) or 0)
        meridiem = single.group(3).lower()
        if meridiem == "pm" and hour != 12:
            hour += 12
        if meridiem == "am" and hour == 12:
            hour = 0
        start = datetime.combine(date_value, datetime.min.time(), IST).replace(hour=hour, minute=minute)
        return start.isoformat(), None, "datetime"
    return datetime.combine(date_value, datetime.min.time(), IST).isoformat(), None, "date"


def stable_id_from_url(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


class EventbriteSource(BaseSource):
    name = "eventbrite"

    @staticmethod
    def rows_from_listing(document: str) -> list[tuple[str, dict[str, Any] | None]]:
        rows: list[tuple[str, dict[str, Any] | None]] = []
        seen: set[str] = set()
        for row in eventbrite_search_rows(document):
            event_url = canonicalize_url(row.get("url"))
            if event_url and event_url not in seen:
                seen.add(event_url)
                rows.append((event_url, row))
        for event in schema_events(document):
            event_url = canonicalize_url(event.get("url"))
            if event_url and event_url not in seen:
                seen.add(event_url)
                rows.append((event_url, None))
        return rows

    def collect_listing_pages(self, page_urls: list[str]) -> tuple[list[tuple[str, dict[str, Any] | None]], list[str], bool]:
        rows_by_url: dict[str, dict[str, Any] | None] = {}
        errors: list[str] = []
        had_success = False
        for page_url in page_urls:
            for page in range(1, int(self.config.get("max_pages", 1)) + 1):
                url = page_url if page == 1 else f"{page_url}?page={page}"
                try:
                    response = self.http.get(url, headers={"Accept": "text/html"})
                except Exception as exc:
                    errors.append(f"{url}: {type(exc).__name__}: {exc}")
                    break
                if response.status_code != 200:
                    errors.append(f"{url}: HTTP {response.status_code}")
                    break
                had_success = True
                for event_url, row in self.rows_from_listing(response.text):
                    rows_by_url.setdefault(event_url, row)
        return list(rows_by_url.items()), errors, had_success

    def listing_rows(self) -> list[tuple[str, dict[str, Any] | None]]:
        primary_pages = [str(url) for url in self.config.get("pages") or []]
        rows, errors, had_success = self.collect_listing_pages(primary_pages)
        fallback_used = False
        if not rows:
            for fallback_page in [str(url) for url in self.config.get("fallback_pages") or []]:
                fallback_rows, fallback_errors, fallback_success = self.collect_listing_pages([fallback_page])
                errors.extend(fallback_errors)
                had_success = had_success or fallback_success
                if fallback_rows:
                    rows = fallback_rows
                    fallback_used = True
                    break
        self._runtime_details = {
            "listing_errors": errors,
            "fallback_used": fallback_used,
            "detail_fetch_failures": [],
        }
        if not rows and errors and not had_success:
            raise RuntimeError("Eventbrite listings unavailable: " + "; ".join(errors[:3]))
        return rows

    def event_urls(self) -> list[str]:
        return [url for url, _row in self.listing_rows()]

    @staticmethod
    def eventbrite_id(url: str) -> str:
        match = re.search(r"tickets-(\d+)", url)
        if match:
            return match.group(1)
        return stable_id_from_url(url)

    def detail(self, url: str) -> dict[str, Any] | None:
        response = self.http.get(url, headers={"Accept": "text/html"})
        if response.status_code != 200:
            return None
        events = schema_events(response.text)
        return events[0] if events else None

    def normalize_listing_row(self, row: dict[str, Any], url: str) -> dict[str, Any] | None:
        timezone_name = str(row.get("timezone") or "Asia/Kolkata")
        date_precision = bool(row.get("hide_start_date")) or not row.get("start_time")
        start = eventbrite_datetime(row.get("start_date"), None if date_precision else row.get("start_time"), timezone_name)
        if not start:
            return None
        end = None
        if not row.get("hide_end_date") and row.get("end_time"):
            end = eventbrite_datetime(row.get("end_date") or row.get("start_date"), row.get("end_time"), timezone_name)
        elif date_precision and row.get("end_date") and row.get("end_date") != row.get("start_date"):
            end = eventbrite_datetime(row.get("end_date"), None, timezone_name, end_of_day=True)
        venue = row.get("primary_venue") if isinstance(row.get("primary_venue"), dict) else {}
        venue_address = venue.get("address") if isinstance(venue.get("address"), dict) else {}
        localized_address = clean_text(venue_address.get("localized_address_display"))
        if localized_address and localized_address.upper().startswith("TBA"):
            localized_address = None
        address = localized_address or ", ".join(part for part in (
            clean_text(venue_address.get("address_1")),
            clean_text(venue_address.get("city")),
            clean_text(venue_address.get("region")),
            clean_text(venue_address.get("country")),
        ) if part)
        tags = []
        for tag in row.get("tags") or []:
            if isinstance(tag, dict) and tag.get("display_name"):
                tags.append(str(tag["display_name"]))
        image = row.get("image") if isinstance(row.get("image"), dict) else {}
        original = image.get("original") if isinstance(image.get("original"), dict) else {}
        urgency = row.get("urgency_signals") if isinstance(row.get("urgency_signals"), dict) else {}
        urgency_text = json.dumps(urgency).lower()
        registration_status = "sold_out" if "sold out" in urgency_text else "unknown"
        return build_event(
            source="eventbrite",
            source_event_id=str(row.get("eventbrite_event_id") or row.get("id") or self.eventbrite_id(url)),
            title=str(row.get("name") or ""),
            start_at=start,
            end_at=end,
            timezone=timezone_name,
            source_url=url,
            registration_url=url,
            description=clean_text(row.get("full_description") or row.get("summary")),
            venue=clean_text(venue.get("name")),
            address=address or None,
            event_format="online" if row.get("is_online_event") else "in-person",
            organizer=None,
            tags=tags,
            price_status="unknown",
            registration_status=registration_status,
            image_url=original.get("url") or image.get("url"),
            status="cancelled" if row.get("is_cancelled") else "upcoming",
            extra={
                "time_precision": "date" if date_precision else None,
                "latitude": venue_address.get("latitude"),
                "longitude": venue_address.get("longitude"),
                "venue_city": clean_text(venue_address.get("city")),
                "venue_state": clean_text(venue_address.get("region")),
                "venue_country": clean_text(venue_address.get("country")),
            },
        )

    def normalize(self, data: dict[str, Any], url: str) -> dict[str, Any] | None:
        if not parse_datetime(data.get("startDate")):
            return None
        location = data.get("location") or {}
        if not isinstance(location, dict):
            location = {}
        address_obj = location.get("address") or {}
        if not isinstance(address_obj, dict):
            address_obj = {}
        geo = location.get("geo") or {}
        attendance = str(data.get("eventAttendanceMode") or "").lower()
        if "onlineeventattendancemode" in attendance:
            event_format = "online"
        elif "mixedeventattendancemode" in attendance:
            event_format = "hybrid"
        else:
            event_format = "in-person"
        organizer_obj = data.get("organizer") or {}
        if isinstance(organizer_obj, list):
            organizer_obj = organizer_obj[0] if organizer_obj else {}
        organizer = clean_text(organizer_obj.get("name")) if isinstance(organizer_obj, dict) else clean_text(organizer_obj)
        offers = data.get("offers") or []
        if isinstance(offers, dict):
            offers = [offers]
        low_values: list[float] = []
        high_values: list[float] = []
        currency = None
        availability_text = ""
        for offer in offers:
            if not isinstance(offer, dict):
                continue
            for field, target in (("lowPrice", low_values), ("highPrice", high_values), ("price", low_values)):
                try:
                    if offer.get(field) not in (None, ""):
                        target.append(float(offer[field]))
                except (TypeError, ValueError):
                    pass
            currency = currency or offer.get("priceCurrency")
            availability_text += " " + str(offer.get("availability") or "")
        positive_low_prices = [value for value in low_values if value > 0]
        if positive_low_prices:
            price_status = "paid"
            price = min(positive_low_prices)
        elif any(value > 0 for value in high_values):
            # AggregateOffer highPrice is a ceiling, not the cheapest paid
            # ticket. A 0-to-N range means free and paid inventory may coexist,
            # so the honest scalar price is unknown rather than zero or N.
            price_status = "paid"
            price = None
        elif low_values or high_values:
            price_status = "free"
            price = None
        else:
            price_status = "unknown"
            price = None
        if "soldout" in availability_text.lower().replace(" ", ""):
            registration_status = "sold_out"
        elif "instock" in availability_text.lower().replace(" ", "") or offers:
            registration_status = "open"
        else:
            registration_status = "unknown"
        status = "cancelled" if "eventcancelled" in str(data.get("eventStatus") or "").lower() else "upcoming"
        address_parts = [
            clean_text(address_obj.get("streetAddress")),
            clean_text(address_obj.get("addressLocality")),
            clean_text(address_obj.get("addressRegion")),
            clean_text(address_obj.get("addressCountry")),
        ]
        end_at = data.get("endDate")
        start_dt = parse_datetime(data.get("startDate"))
        end_dt = parse_datetime(end_at)
        # Eventbrite sometimes emits a date-only endDate for a timed start.
        # In that form the date is a calendar date, not midnight, so retaining
        # it as a datetime would falsely place the end before the start.
        if start_dt and end_dt and end_dt < start_dt and isinstance(end_at, str) and "T" not in end_at:
            end_at = None
        return build_event(
            source="eventbrite",
            source_event_id=self.eventbrite_id(url),
            title=str(data.get("name") or ""),
            start_at=str(data.get("startDate")),
            end_at=end_at,
            timezone="Asia/Kolkata",
            source_url=url,
            registration_url=url,
            description=clean_text(data.get("description")),
            venue=clean_text(location.get("name")),
            address=", ".join(part for part in dict.fromkeys(address_parts) if part),
            event_format=event_format,
            organizer=organizer,
            tags=[],
            price=price,
            currency=str(currency).upper() if currency else None,
            price_status=price_status,
            registration_status=registration_status,
            image_url=data.get("image") if isinstance(data.get("image"), str) else None,
            status=status,
            extra={
                "latitude": geo.get("latitude"),
                "longitude": geo.get("longitude"),
                "venue_city": clean_text(address_obj.get("addressLocality")),
                "venue_state": clean_text(address_obj.get("addressRegion")),
                "venue_country": clean_text(address_obj.get("addressCountry")),
            },
        )

    def fetch(self) -> list[dict[str, Any]]:
        results = []
        rows = self.listing_rows()
        detail_failures: list[str] = []
        fallback_normalized = 0
        for url, listing_row in rows:
            try:
                detail = self.detail(url)
            except Exception:
                detail = None
            if detail:
                event = self.normalize(detail, url)
            elif listing_row:
                detail_failures.append(url)
                fallback_normalized += 1
                event = self.normalize_listing_row(listing_row, url)
            else:
                detail_failures.append(url)
                event = None
            if event:
                results.append(event)
        if hasattr(self, "_runtime_details"):
            self._runtime_details["detail_fetch_failures"] = detail_failures
            self._runtime_details["listing_fallback_events"] = fallback_normalized
        return results

    def collect(self):
        result = super().collect()
        if hasattr(self, "_runtime_details"):
            result.health.details.update(self._runtime_details)
            nonfatal = self._runtime_details.get("listing_errors") or []
            if result.events and nonfatal:
                result.health.errors.extend(nonfatal[:4])
        return result


class GDGHyderabadSource(BaseSource):
    name = "gdg_hyderabad"

    def fetch(self) -> list[dict[str, Any]]:
        url = self.config.get("chapter_url", "https://gdg.community.dev/gdg-hyderabad/")
        response = self.http.get(url, headers={"Accept": "text/html"})
        if response.status_code != 200:
            raise RuntimeError(f"GDG chapter page returned HTTP {response.status_code}")
        match = re.search(r'<script id="__NEXT_DATA__" type="application/json"[^>]*>(.*?)</script>', response.text, re.S)
        if not match:
            raise RuntimeError("GDG chapter page did not contain embedded Next.js data")
        payload = json.loads(html.unescape(match.group(1)))
        page_props = payload.get("props", {}).get("pageProps", {})
        chapter = page_props.get("chapterData") or {}
        upcoming = (page_props.get("prerenderData") or {}).get("upcomingEvents") or {}
        rows = upcoming.get("results") or []
        results = []
        for row in rows:
            if not parse_datetime(row.get("start_date")):
                continue
            event_url = canonicalize_url(row.get("url")) or url
            text = " ".join(str(row.get(key) or "") for key in ("title", "description", "description_short", "event_type_title")).lower()
            if "hybrid" in text:
                event_format = "hybrid"
            elif "online" in text or "virtual" in text:
                event_format = "online"
            else:
                event_format = "in-person"
            slug = event_url.rstrip("/").rsplit("/", 1)[-1]
            results.append(build_event(
                source="gdg_hyderabad",
                source_event_id=slug or stable_id_from_url(event_url),
                title=str(row.get("title") or ""),
                start_at=str(row.get("start_date")),
                end_at=row.get("end_date"),
                timezone="Asia/Kolkata",
                source_url=event_url,
                registration_url=event_url,
                description=clean_html(row.get("description")) or clean_text(row.get("description_short")),
                venue=clean_text(chapter.get("city")),
                address=clean_text(chapter.get("chapter_location")),
                event_format=event_format,
                organizer=clean_text(chapter.get("name")) or "GDG Hyderabad",
                tags=[str(row.get("event_type_title"))] if row.get("event_type_title") else [],
                price_status="unknown",
                registration_status="open",
                image_url=row.get("cropped_banner_url") or row.get("cropped_picture_url"),
            ))
        return results


class THubSource(BaseSource):
    name = "thub"

    def fetch(self) -> list[dict[str, Any]]:
        url = self.config.get("url", "https://www.t-hub.co/events-calendar")
        response = self.http.get(url, headers={"Accept": "text/html"})
        if response.status_code != 200:
            raise RuntimeError(f"T-Hub events page returned HTTP {response.status_code}")
        soup = BeautifulSoup(response.text, "html.parser")
        seen: set[str] = set()
        results = []
        for card in soup.select(".upcoming-event-card"):
            title_node = card.select_one(".upcoming-card-title")
            desc_nodes = card.select(".upcoming-card-desc, .upcoming-card-desc-2")
            if not title_node or len(desc_nodes) < 2:
                continue
            title = clean_text(title_node.get_text(" ", strip=True))
            date_text = clean_text(desc_nodes[0].get_text(" ", strip=True)) or ""
            venue = clean_text(desc_nodes[1].get_text(" ", strip=True))
            start_at, end_at, time_precision = parse_ist_datetime(date_text, date_text)
            if not title or not parse_datetime(start_at):
                continue
            key = f"{title}|{start_at}"
            if key in seen:
                continue
            seen.add(key)
            link = card.select_one("a[href]")
            href = link.get("href") if link else None
            event_url = urljoin(url, href) if href and href != "#" else url
            results.append(build_event(
                source="thub",
                source_event_id=stable_id_from_url(key),
                title=title,
                start_at=start_at,
                end_at=end_at,
                timezone="Asia/Kolkata",
                source_url=event_url,
                registration_url=event_url,
                venue=venue,
                address=f"{venue}, T-Hub, Hyderabad" if venue else "T-Hub, Hyderabad",
                event_format="in-person",
                organizer="T-Hub",
                tags=[],
                price_status="unknown",
                registration_status="unknown",
                image_url=(card.select_one("img") or {}).get("src") if card.select_one("img") else None,
                extra={"time_precision": time_precision},
            ))
        return results


class HYSEASource(BaseSource):
    name = "hysea"

    def fetch(self) -> list[dict[str, Any]]:
        results: dict[str, dict[str, Any]] = {}
        for url in self.config.get("urls") or []:
            response = self.http.get(url, headers={"Accept": "text/html"})
            if response.status_code != 200:
                raise RuntimeError(f"HYSEA page {url} returned HTTP {response.status_code}")
            soup = BeautifulSoup(response.text, "html.parser")
            for popup in soup.select(".popup-body"):
                title_node = popup.select_one(".popup-title h2, .popup-title")
                if not title_node:
                    continue
                title = clean_text(title_node.get_text(" ", strip=True))
                date_values = [clean_text(x.get_text(" ", strip=True)) for x in popup.select(".popup-dates .date-box__value")]
                start_at = parse_datetime(date_values[0]) if date_values else None
                end_at = parse_datetime(date_values[1]) if len(date_values) > 1 else None
                if not start_at and date_values:
                    try:
                        start_at = datetime.strptime(date_values[0], "%b %d, %Y · %I:%M %p").replace(tzinfo=IST)
                    except ValueError:
                        start_at = None
                if not end_at and len(date_values) > 1:
                    try:
                        end_at = datetime.strptime(date_values[1], "%b %d, %Y · %I:%M %p").replace(tzinfo=IST)
                    except ValueError:
                        end_at = None
                meta = [clean_text(x.get_text(" ", strip=True)) for x in popup.select(".popup-meta .meta-item")]
                venue = meta[1] if len(meta) > 1 else None
                description_node = popup.select_one(".popup-description")
                description = clean_text(description_node.get_text(" ", strip=True)) if description_node else None
                link = None
                for anchor in popup.select("a[href]"):
                    href = anchor.get("href")
                    if href and "/event/" in href:
                        link = href
                        break
                source_url = canonicalize_url(link) or url
                if title and start_at:
                    results[f"{title}|{start_at.isoformat()}"] = build_event(
                        source="hysea",
                        source_event_id=stable_id_from_url(source_url),
                        title=title,
                        start_at=start_at.isoformat(),
                        end_at=end_at.isoformat() if end_at else None,
                        timezone="Asia/Kolkata",
                        source_url=source_url,
                        registration_url=source_url,
                        description=description,
                        venue=venue,
                        address=f"{venue}, Hyderabad" if venue and "hyderabad" not in venue.lower() else venue,
                        event_format="in-person",
                        organizer="HYSEA",
                        tags=[],
                        price_status="unknown",
                        registration_status="unknown",
                        image_url=(description_node.select_one("img") or {}).get("src") if description_node and description_node.select_one("img") else None,
                    )
        return list(results.values())


class CIEIIITSource(BaseSource):
    name = "cie_iiit"

    def fetch(self) -> list[dict[str, Any]]:
        list_url = self.config.get("url", "https://cie.iiit.ac.in/events/")
        response = self.http.get(list_url, headers={"Accept": "text/html"})
        if response.status_code != 200:
            raise RuntimeError(f"CIE IIIT events page returned HTTP {response.status_code}")
        soup = BeautifulSoup(response.text, "html.parser")
        links: list[str] = []
        for anchor in soup.select('a[href*="/event/"]'):
            href = urljoin(list_url, anchor.get("href"))
            if href not in links:
                links.append(href)
        results = []
        for detail_url in links[: int(self.config.get("max_detail_pages", 12))]:
            detail_response = self.http.get(detail_url, headers={"Accept": "text/html"})
            if detail_response.status_code != 200:
                continue
            detail = BeautifulSoup(detail_response.text, "html.parser")
            title = clean_text((detail.select_one("h1") or detail.title).get_text(" ", strip=True) if (detail.select_one("h1") or detail.title) else "")
            if title and title.endswith(" - CIE IIITH"):
                title = title[: -len(" - CIE IIITH")]
            text = detail.get_text(" ", strip=True)
            date_match = re.search(r"Date\s+(\d{2}/\d{2}/\d{4})", text)
            time_match = re.search(r"Time\s+([^L]+?)\s+Location\s+", text)
            location_match = re.search(r"Location\s+(.+?)\s+Register(?:\s|$)", text)
            if not date_match:
                continue
            start_at, end_at, time_precision = parse_ist_datetime(date_match.group(1), time_match.group(1).strip() if time_match else None)
            if not parse_datetime(start_at):
                continue
            location = clean_text(location_match.group(1)) if location_match else None
            register_link = None
            for anchor in detail.select("a[href]"):
                label = anchor.get_text(" ", strip=True).lower()
                if "register" in label or "registration" in label:
                    register_link = urljoin(detail_url, anchor.get("href"))
                    break
            results.append(build_event(
                source="cie_iiit",
                source_event_id=stable_id_from_url(detail_url),
                title=title or "CIE IIIT event",
                start_at=start_at,
                end_at=end_at,
                timezone="Asia/Kolkata",
                source_url=detail_url,
                registration_url=register_link or detail_url,
                description=None,
                venue=location,
                address=location,
                event_format="in-person",
                organizer="CIE IIIT Hyderabad",
                tags=["startup"],
                price_status="unknown",
                registration_status="open" if register_link else "unknown",
                extra={"time_precision": time_precision},
            ))
        return results


class MicrosoftReactorSource(BaseSource):
    """Microsoft Reactor public events API.

    The API backs the public React catalog and is not disallowed by robots.txt.
    It supports explicit page numbers. Series parents are expanded only from
    platform-provided child sessions or first-upcoming date fields.
    """

    name = "microsoft_reactor"

    @staticmethod
    def expand_series_item(item: dict[str, Any]) -> list[dict[str, Any]]:
        """Expand platform-provided series children without inventing sessions."""
        if not item.get("isSeries"):
            return [item]
        children = [child for child in item.get("eventOfTheSerie") or [] if isinstance(child, dict)]
        expanded: list[dict[str, Any]] = []
        for child in children:
            merged = dict(item)
            merged.pop("eventOfTheSerie", None)
            merged.update({key: value for key, value in child.items() if value not in (None, "", [], {})})
            merged["isSeries"] = False
            expanded.append(merged)
        if expanded:
            return expanded
        first_start = item.get("startDateFirstUpcomingEvent")
        if not parse_datetime(first_start):
            return []
        occurrence = dict(item)
        occurrence.pop("eventOfTheSerie", None)
        occurrence["isSeries"] = False
        occurrence["startDateTimeUtc"] = first_start
        first_end = item.get("endDateFirstUpcomingEvent")
        if parse_datetime(first_end):
            occurrence["endDateTimeUtc"] = first_end
        base_id = str(item.get("id") or item.get("internalId") or "series")
        occurrence["id"] = f"{base_id}-{str(first_start)[:10]}"
        return [occurrence]

    def normalize(self, item: dict[str, Any]) -> dict[str, Any] | None:
        start_at = item.get("startDateTimeUtc")
        start_dt = parse_datetime(start_at)
        if not start_dt or start_dt.year < 2000:
            return None
        end_at = item.get("endDateTimeUtc")
        end_dt = parse_datetime(end_at)
        if end_dt and end_dt.year < 2000:
            end_at = None
        formats = [str(value).lower() for value in item.get("formats") or []]
        if item.get("isHybrid") or ("in person" in formats and any("livestream" in value or "on demand" in value for value in formats)):
            event_format = "hybrid"
        elif any("livestream" in value or "on demand" in value for value in formats):
            event_format = "online"
        else:
            event_format = "in-person"
        event_id = str(item.get("id") or item.get("internalId") or "")
        if not event_id:
            return None
        url = canonicalize_url(item.get("primaryRegistrationUrl")) or f"https://developer.microsoft.com/reactor/events/{event_id}"
        location = clean_text(item.get("location"))
        display_address = clean_text(item.get("locationDisplayAddress"))
        display_city = clean_text(item.get("locationDisplayCity"))
        tags = [str(value) for value in item.get("tags") or [] if value]
        if item.get("eventTopic"):
            tags.append(str(item["eventTopic"]))
        speakers = item.get("speakers") or []
        speaker_names = [clean_text(speaker.get("name")) for speaker in speakers if isinstance(speaker, dict)]
        speaker_names = [name for name in speaker_names if name]
        description = clean_html(item.get("description"))
        if speaker_names:
            description = (description + " " if description else "") + "Speakers: " + ", ".join(speaker_names[:4])
        image = item.get("featuredEventImage")
        if isinstance(image, dict):
            image = image.get("url") or image.get("imageUrl")
        status = "cancelled" if "cancel" in str(item.get("requestStatus") or "").lower() else "upcoming"
        if item.get("isRegistrable") is True:
            registration_status = "open"
        elif item.get("isRegistrable") is False:
            registration_status = "closed"
        else:
            registration_status = "unknown"
        return build_event(
            source="microsoft_reactor",
            source_event_id=event_id,
            title=str(item.get("title") or ""),
            start_at=str(start_at),
            end_at=end_at,
            timezone=str(item.get("timeZone") or item.get("originalTimeZone") or "UTC"),
            source_url=url,
            registration_url=url,
            description=description,
            venue=location or display_city,
            address=display_address,
            event_format=event_format,
            organizer="Microsoft Reactor",
            tags=sorted(set(tags), key=str.lower),
            price_status="unknown",
            registration_status=registration_status,
            image_url=image if isinstance(image, str) else None,
            status=status,
            extra={
                "venue_city": display_city or location,
                "venue_country": None,
                "event_topic": item.get("eventTopic"),
                "content_level": item.get("contentLevel"),
                "microsoft_internal_id": item.get("internalId"),
            },
        )

    def fetch(self) -> list[dict[str, Any]]:
        api_url = self.config.get("api_url", "https://developer.microsoft.com/reactor/api/events")
        max_pages = int(self.config.get("max_pages", 12))
        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        page = 1
        total_pages = 1
        while page <= total_pages and page <= max_pages:
            params = {"page": str(page)}
            formats = self.config.get("formats")
            if formats:
                params["formats"] = formats
            response = self.http.get(
                api_url,
                params=params,
                headers={"Accept": "application/json"},
            )
            if response.status_code != 200:
                raise RuntimeError(f"Microsoft Reactor API returned HTTP {response.status_code}")
            try:
                payload = json.loads(response.text)
            except json.JSONDecodeError as exc:
                raise RuntimeError("Microsoft Reactor API returned invalid JSON") from exc
            try:
                total_pages = int(payload.get("totalPages") or 0)
            except (TypeError, ValueError):
                total_pages = 0
            for item in payload.get("items") or []:
                if not isinstance(item, dict):
                    continue
                for occurrence in self.expand_series_item(item):
                    event = self.normalize(occurrence)
                    if event and event["source_event_id"] not in seen:
                        seen.add(event["source_event_id"])
                        results.append(event)
            page += 1
        return results


class TiEHyderabadSource(BaseSource):
    name = "tie_hyderabad"

    def fetch(self) -> list[dict[str, Any]]:
        url = self.config.get("url", "https://tiehyderabad.org/events")
        response = self.http.get(url, headers={"Accept": "text/html"})
        if response.status_code != 200:
            raise RuntimeError(f"TiE Hyderabad events page returned HTTP {response.status_code}")
        soup = BeautifulSoup(response.text, "html.parser")
        text = soup.get_text(" ", strip=True)
        if "No events found" in text:
            return []
        # The current production page renders an empty inventory server-side.
        # If TiE begins rendering cards server-side, extract JSON-LD events first.
        results = []
        for data in schema_events(response.text):
            if not parse_datetime(data.get("startDate")):
                continue
            event_url = canonicalize_url(data.get("url")) or url
            location = data.get("location") if isinstance(data.get("location"), dict) else {}
            results.append(build_event(
                source="tie_hyderabad",
                source_event_id=stable_id_from_url(event_url),
                title=str(data.get("name") or ""),
                start_at=str(data.get("startDate")),
                end_at=data.get("endDate"),
                timezone="Asia/Kolkata",
                source_url=event_url,
                registration_url=event_url,
                description=clean_text(data.get("description")),
                venue=clean_text(location.get("name")),
                address=clean_text(location.get("address")) if isinstance(location.get("address"), str) else None,
                event_format="in-person",
                organizer="TiE Hyderabad",
                tags=["startup", "entrepreneurship"],
                price_status="unknown",
                registration_status="unknown",
                image_url=data.get("image") if isinstance(data.get("image"), str) else None,
            ))
        return results


class AWSUserGroupSource(BaseSource):
    name = "aws_user_group"

    def fetch(self) -> list[dict[str, Any]]:
        url = self.config.get("url", "https://awsughyd.com/event-directory/")
        response = self.http.get(url, headers={"Accept": "text/html"})
        if response.status_code != 200:
            raise RuntimeError(f"AWS User Group events page returned HTTP {response.status_code}")
        # EventON usually injects event content through JavaScript and the site
        # currently renders no upcoming server-side events. Parse schema events
        # when present, while relying on the Meetup adapter for current events.
        results = []
        for data in schema_events(response.text):
            if not parse_datetime(data.get("startDate")):
                continue
            event_url = canonicalize_url(data.get("url")) or url
            location = data.get("location") if isinstance(data.get("location"), dict) else {}
            results.append(build_event(
                source="aws_user_group",
                source_event_id=stable_id_from_url(event_url),
                title=str(data.get("name") or ""),
                start_at=str(data.get("startDate")),
                end_at=data.get("endDate"),
                timezone="Asia/Kolkata",
                source_url=event_url,
                registration_url=event_url,
                description=clean_text(data.get("description")),
                venue=clean_text(location.get("name")),
                address=clean_text(location.get("address")) if isinstance(location.get("address"), str) else None,
                event_format="in-person",
                organizer="AWS User Group Hyderabad",
                tags=["aws", "cloud"],
                price_status="unknown",
                registration_status="unknown",
                image_url=data.get("image") if isinstance(data.get("image"), str) else None,
            ))
        return results
