"""IIIT Hyderabad public events category adapter."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from src.models import parse_datetime
from src.sources.base import BaseSource
from src.sources.normalize import build_event, clean_text
from src.sources.structured import jsonld_objects, parse_ist_datetime, stable_id_from_url
from src.utils.text import canonicalize_url

IST = ZoneInfo("Asia/Kolkata")
MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}
MONTH_PATTERN = "|".join(MONTHS)
ORDINAL = r"(?:st|nd|rd|th)?"
RANGE_RE = re.compile(
    rf"\b(\d{{1,2}}){ORDINAL}\s*(?:-|to)\s*(\d{{1,2}}){ORDINAL}\s+({MONTH_PATTERN})\s+(20\d{{2}})\b",
    re.I,
)
SINGLE_RE = re.compile(
    rf"\bon\s+(?:[A-Za-z]+day\s*,\s*)?(\d{{1,2}}){ORDINAL}\s+({MONTH_PATTERN})\s+(20\d{{2}})\b",
    re.I,
)
TIME_RE = re.compile(
    r"(\d{1,2}(?::\d{2})?\s*(?:am|pm|noon)(?:\s*(?:-|to)\s*\d{1,2}(?::\d{2})?\s*(?:am|pm))?)",
    re.I,
)


def normalize_plain_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\u2014", "-").replace("\u2013", "-")).strip()


def date_iso(day: int, month_name: str, year: int) -> str | None:
    month = MONTHS.get(month_name.lower())
    if not month:
        return None
    try:
        return datetime(year, month, day).date().isoformat()
    except ValueError:
        return None


def parse_time_fragment(date_text: str, fragment: str) -> tuple[str | None, str | None, str | None, int]:
    """Parse a conservative explicit time fragment near an IIIT event date."""
    time_match = TIME_RE.search(fragment)
    if not time_match:
        start, _end, precision = parse_ist_datetime(date_text, None)
        return start, None, precision, 0
    time_text = time_match.group(1)
    if "noon" in time_text.lower() and not re.search(r"[-]|\bto\b", time_text, re.I):
        start, _end, _precision = parse_ist_datetime(date_text, "12:00 PM")
        return start, None, "datetime", time_match.end()
    start, end, precision = parse_ist_datetime(date_text, time_text)
    return start, end, precision, time_match.end()


def extract_venue(fragment: str) -> str | None:
    match = re.search(r"\b(?:at|in)\s+([^,.;]{2,90})", fragment, re.I)
    if not match:
        return None
    venue = clean_text(match.group(1))
    if not venue:
        return None
    stop = re.search(r"\b(?:registration|register|abstract|speaker|talk|bio)\b", venue, re.I)
    if stop:
        venue = venue[: stop.start()].strip(" -")
    return clean_text(venue)


def parse_iiit_datetime(text: str) -> tuple[str | None, str | None, str | None, str | None]:
    """Extract only explicit event dates from an IIIT news post.

    WordPress publication dates are not event dates. The parser deliberately
    requires an explicit year because relative phrases such as "next week" can
    be misleading when an old article is rediscovered later.
    """
    plain = normalize_plain_text(text)
    range_match = RANGE_RE.search(plain)
    if range_match:
        start_day = int(range_match.group(1))
        end_day = int(range_match.group(2))
        month_name = range_match.group(3)
        year = int(range_match.group(4))
        start_date = date_iso(start_day, month_name, year)
        end_date = date_iso(end_day, month_name, year)
        if start_date and end_date:
            remainder = plain[range_match.end() : range_match.end() + 140]
            date_text = f"{start_day:02d} {datetime(year, MONTHS[month_name.lower()], 1).strftime('%B')} {year}"
            start, end, precision, consumed = parse_time_fragment(date_text, remainder)
            venue = extract_venue(remainder[consumed:] if consumed else remainder)
            if precision == "date":
                return start_date, end_date, "date", venue
            if end and end_date != start_date:
                end_dt = parse_datetime(end)
                if end_dt:
                    end_date_dt = datetime.fromisoformat(end_date).date()
                    end = datetime.combine(end_date_dt, end_dt.time(), IST).isoformat()
            return start, end, precision, venue
    single_match = SINGLE_RE.search(plain)
    if single_match:
        day = int(single_match.group(1))
        month_name = single_match.group(2)
        year = int(single_match.group(3))
        start_date = date_iso(day, month_name, year)
        if start_date:
            month_number = MONTHS[month_name.lower()]
            date_text = f"{day:02d} {datetime(year, month_number, 1).strftime('%B')} {year}"
            remainder = plain[single_match.end() : single_match.end() + 140]
            start, end, precision, consumed = parse_time_fragment(date_text, remainder)
            venue = extract_venue(remainder[consumed:] if consumed else remainder)
            if precision == "date":
                return start_date, None, "date", venue
            return start, end, precision, venue
    return None, None, None, None


def blog_posting_data(document: str) -> dict[str, Any]:
    for obj in jsonld_objects(document):
        if obj.get("@type") == "BlogPosting":
            return obj
    for obj in jsonld_objects(document):
        graph = obj.get("@graph")
        if isinstance(graph, list):
            for item in graph:
                if isinstance(item, dict) and item.get("@type") == "BlogPosting":
                    return item
    return {}


class IIITHyderabadSource(BaseSource):
    name = "iiit_hyderabad"

    def listing_cards(self) -> list[dict[str, Any]]:
        url = self.config.get("url", "https://www.iiit.ac.in/category/events/")
        response = self.http.get(url, headers={"Accept": "text/html"})
        if response.status_code != 200:
            raise RuntimeError(f"IIIT events category returned HTTP {response.status_code}")
        soup = BeautifulSoup(response.text, "html.parser")
        cards: list[dict[str, Any]] = []
        seen: set[str] = set()
        for article in soup.select("article.post"):
            anchor = article.select_one(".entry-title a[href], h2 a[href], h3 a[href]")
            if not anchor:
                continue
            event_url = canonicalize_url(urljoin(url, anchor.get("href")))
            if not event_url or event_url in seen:
                continue
            seen.add(event_url)
            paragraph = article.select_one("p")
            image = article.select_one("img[src]")
            cards.append({
                "title": clean_text(anchor.get_text(" ", strip=True)),
                "url": event_url,
                "excerpt": clean_text(paragraph.get_text(" ", strip=True)) if paragraph else None,
                "image_url": urljoin(url, image.get("src")) if image else None,
            })
        return cards

    def detail(self, url: str) -> dict[str, Any]:
        response = self.http.get(url, headers={"Accept": "text/html"})
        if response.status_code != 200:
            return {}
        soup = BeautifulSoup(response.text, "html.parser")
        root = soup.select_one(".elementor-widget-theme-post-content") or soup.select_one("article") or soup
        title_node = soup.select_one("h1") or soup.select_one(".entry-title")
        posting = blog_posting_data(response.text)
        image = posting.get("image") if isinstance(posting.get("image"), dict) else {}
        registration_url = None
        for anchor in root.select("a[href]"):
            href = urljoin(url, anchor.get("href"))
            label = anchor.get_text(" ", strip=True).lower()
            target = href.lower()
            if any(term in label for term in ("register", "registration", "apply", "participate")) or "forms." in target:
                registration_url = canonicalize_url(href)
                break
        return {
            "title": clean_text(title_node.get_text(" ", strip=True)) if title_node else None,
            "text": normalize_plain_text(root.get_text(" ", strip=True)),
            "image_url": image.get("url"),
            "registration_url": registration_url,
            "published_at": posting.get("datePublished"),
        }

    def normalize(self, card: dict[str, Any], detail: dict[str, Any]) -> dict[str, Any] | None:
        text = detail.get("text") or card.get("excerpt") or ""
        start_at, end_at, time_precision, venue = parse_iiit_datetime(text)
        if not parse_datetime(start_at):
            return None
        url = str(card.get("url") or "")
        online = bool(re.search(r"\b(online|virtual|zoom|webinar)\b", text, re.I))
        return build_event(
            source="iiit_hyderabad",
            source_event_id=stable_id_from_url(url),
            title=str(detail.get("title") or card.get("title") or ""),
            start_at=str(start_at),
            end_at=end_at,
            timezone="Asia/Kolkata",
            source_url=url,
            registration_url=detail.get("registration_url") or url,
            description=text,
            venue=venue,
            address=None,
            event_format="online" if online else "in-person",
            organizer="IIIT Hyderabad",
            tags=["research", "university"],
            price_status="unknown",
            registration_status="open" if detail.get("registration_url") else "unknown",
            image_url=detail.get("image_url") or card.get("image_url"),
            extra={"time_precision": time_precision, "source_published_at": detail.get("published_at")},
        )

    def fetch(self) -> list[dict[str, Any]]:
        cards = self.listing_cards()
        max_details = int(self.config.get("max_detail_pages", 8))
        results = []
        for card in cards[:max_details]:
            # Detail fetches are useful only when the card already shows a
            # plausible explicit date. Undated news cards are skipped rather
            # than guessed from publication metadata.
            if not (RANGE_RE.search(card.get("excerpt") or "") or SINGLE_RE.search(card.get("excerpt") or "")):
                continue
            detail = self.detail(str(card["url"]))
            event = self.normalize(card, detail)
            if event:
                results.append(event)
        return results
