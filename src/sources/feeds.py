"""RSS, Atom, and iCalendar feed support."""

from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from src.models import parse_datetime
from src.sources.base import BaseSource
from src.sources.normalize import build_event, clean_html, clean_text


def stable(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def unfold_ical(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw.startswith((" ", "\t")) and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return lines


def parse_ical_datetime(value: str, tzid: str | None = None, default_tzid: str = "Asia/Kolkata") -> str | None:
    value = value.strip()
    if not value:
        return None
    try:
        if value.endswith("Z"):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).isoformat()
        try:
            default_zone = ZoneInfo(default_tzid)
        except Exception:
            default_zone = timezone.utc
        zone = timezone.utc if tzid is None and value.endswith("Z") else default_zone
        if tzid:
            try:
                zone = ZoneInfo(tzid)
            except Exception:
                zone = default_zone
        if "T" in value:
            parsed = datetime.strptime(value, "%Y%m%dT%H%M%S")
            return parsed.replace(tzinfo=zone).isoformat()
        parsed = datetime.strptime(value, "%Y%m%d")
        return parsed.replace(tzinfo=zone).isoformat()
    except ValueError:
        return None


def parse_ical(text: str) -> list[dict[str, str]]:
    events: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for line in unfold_ical(text):
        if line == "BEGIN:VEVENT":
            current = {}
            continue
        if line == "END:VEVENT" and current is not None:
            events.append(current)
            current = None
            continue
        if current is None or ":" not in line:
            continue
        left, value = line.split(":", 1)
        key_parts = left.split(";")
        key = key_parts[0].upper()
        current[key] = value.replace("\\n", " ").replace("\\,", ",").replace("\\;", ";")
        for parameter in key_parts[1:]:
            if "=" in parameter:
                param_key, param_value = parameter.split("=", 1)
                if param_key.upper() == "TZID":
                    current[f"{key}_TZID"] = param_value
    return events


def child_text(element: ET.Element, names: list[str]) -> str | None:
    for child in element.iter():
        local = child.tag.rsplit("}", 1)[-1].lower()
        if local in names and child.text and child.text.strip():
            return child.text.strip()
    return None


def parse_xml_feed(text: str) -> list[dict[str, str | None]]:
    root = ET.fromstring(text)
    rows: list[dict[str, str | None]] = []
    items = root.findall(".//item")
    entries = root.findall(".//{http://www.w3.org/2005/Atom}entry") or root.findall(".//entry")
    for item in items:
        link = child_text(item, ["link"])
        rows.append({
            "title": child_text(item, ["title"]),
            "link": link,
            "description": child_text(item, ["description", "summary", "content"]),
            "start": child_text(item, ["startdate", "start_date", "event_start", "eventstartdate"]),
            "end": child_text(item, ["enddate", "end_date", "event_end", "eventenddate"]),
            "location": child_text(item, ["location", "venue", "where"]),
            "published": child_text(item, ["pubdate", "published", "updated", "date"]),
        })
    for entry in entries:
        link = None
        for child in entry:
            if child.tag.rsplit("}", 1)[-1].lower() == "link":
                link = child.attrib.get("href") or (child.text.strip() if child.text else None)
                if link:
                    break
        rows.append({
            "title": child_text(entry, ["title"]),
            "link": link,
            "description": child_text(entry, ["summary", "content"]),
            "start": child_text(entry, ["startdate", "start_date", "event_start", "eventstartdate"]),
            "end": child_text(entry, ["enddate", "end_date", "event_end", "eventenddate"]),
            "location": child_text(entry, ["location", "venue", "where"]),
            "published": child_text(entry, ["published", "updated", "date"]),
        })
    return rows


def parse_feed_date(value: str | None, default_tzid: str = "Asia/Kolkata") -> str | None:
    if not value:
        return None
    text = value.strip()
    try:
        iso_value = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
        if iso_value.tzinfo is None:
            try:
                iso_value = iso_value.replace(tzinfo=ZoneInfo(default_tzid))
            except Exception:
                iso_value = iso_value.replace(tzinfo=timezone.utc)
        return iso_value.isoformat()
    except ValueError:
        pass
    parsed = parse_datetime(value)
    if parsed:
        return parsed.isoformat()
    try:
        return parsedate_to_datetime(value).isoformat()
    except (TypeError, ValueError):
        return None


class FeedSource(BaseSource):
    name = "feeds"

    def configured_feeds(self) -> list[dict[str, str]]:
        feeds = []
        for item in self.config.get("feeds") or []:
            if isinstance(item, str):
                feeds.append({"name": item, "url": item, "type": "auto"})
            elif isinstance(item, dict) and item.get("url"):
                feeds.append({"name": str(item.get("name") or item["url"]), "url": str(item["url"]), "type": str(item.get("type") or "auto")})
        return feeds

    def normalize_ical(self, row: dict[str, str], feed_name: str) -> dict[str, Any] | None:
        default_tzid = str(self.config.get("timezone") or "Asia/Kolkata")
        raw_start = row.get("DTSTART", "")
        raw_end = row.get("DTEND", "")
        start = parse_ical_datetime(raw_start, row.get("DTSTART_TZID"), default_tzid)
        end = parse_ical_datetime(raw_end, row.get("DTEND_TZID") or row.get("DTSTART_TZID"), default_tzid)
        if not start:
            return None
        time_precision = None
        # RFC 5545 date-only DTEND values are exclusive. Convert them to the
        # inclusive internal representation used by the rest of the pipeline.
        if "T" not in raw_start:
            time_precision = "date"
            start_dt = parse_datetime(start)
            end_dt = parse_datetime(end)
            if start_dt and end_dt:
                inclusive_end = end_dt - timedelta(days=1)
                if inclusive_end >= start_dt:
                    end = inclusive_end.replace(hour=23, minute=59, second=59, microsecond=0).isoformat()
                else:
                    end = None
        url = row.get("URL") or row.get("UID") or feed_name
        if not str(url).startswith("http"):
            url = feed_name
        location = clean_text(row.get("LOCATION"))
        return build_event(
            source="feeds",
            source_event_id=stable(row.get("UID") or f"{url}|{start}"),
            title=row.get("SUMMARY") or "Feed event",
            start_at=start,
            end_at=end,
            timezone=row.get("DTSTART_TZID") or default_tzid,
            source_url=url,
            registration_url=url,
            description=clean_text(row.get("DESCRIPTION")),
            venue=location,
            address=location,
            event_format="online" if location and "online" in location.lower() else "in-person",
            organizer=feed_name,
            tags=["feed"],
            price_status="unknown",
            registration_status="unknown",
            extra={"time_precision": time_precision},
        )

    def normalize_xml(self, row: dict[str, str | None], feed_name: str) -> dict[str, Any] | None:
        default_tzid = str(self.config.get("timezone") or "Asia/Kolkata")
        start = parse_feed_date(row.get("start"), default_tzid)
        # RSS and Atom items often expose only a publication date. That is not
        # an event start time, so such rows are skipped rather than inventing data.
        if not start:
            return None
        end = parse_feed_date(row.get("end"), default_tzid)
        url = row.get("link") or feed_name
        location = clean_text(row.get("location"))
        return build_event(
            source="feeds",
            source_event_id=stable(f"{url}|{start}"),
            title=row.get("title") or "Feed event",
            start_at=start,
            end_at=end,
            timezone=default_tzid,
            source_url=url,
            registration_url=url,
            description=clean_html(row.get("description")),
            venue=location,
            address=location,
            event_format="online" if location and "online" in location.lower() else "in-person",
            organizer=feed_name,
            tags=["feed"],
            price_status="unknown",
            registration_status="unknown",
        )

    def fetch(self) -> list[dict[str, Any]]:
        results = []
        for feed in self.configured_feeds():
            response = self.http.get(feed["url"], headers={"Accept": "text/calendar,application/rss+xml,application/atom+xml,application/xml,text/xml,*/*"})
            if response.status_code != 200:
                raise RuntimeError(f"feed {feed['url']} returned HTTP {response.status_code}")
            content_type = response.headers.get("content-type", response.headers.get("Content-Type", "")).lower()
            body = response.text
            if feed["type"] == "ical" or "text/calendar" in content_type or "BEGIN:VCALENDAR" in body[:500]:
                for row in parse_ical(body):
                    event = self.normalize_ical(row, feed["name"])
                    if event:
                        results.append(event)
            else:
                try:
                    rows = parse_xml_feed(body)
                except ET.ParseError as exc:
                    raise RuntimeError(f"feed {feed['url']} is not valid XML or iCalendar") from exc
                for row in rows:
                    event = self.normalize_xml(row, feed["name"])
                    if event:
                        results.append(event)
        return results
