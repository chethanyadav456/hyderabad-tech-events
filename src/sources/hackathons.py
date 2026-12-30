"""Hackathon and competition platform adapters."""

from __future__ import annotations

from datetime import datetime, timezone
import html
import re
from typing import Any
from zoneinfo import ZoneInfo

from src.models import parse_datetime
from src.sources.base import BaseSource
from src.sources.normalize import build_event, clean_html, clean_text, concise_venue_from_address, dedupe_comma_parts

UNSTOP_BASE = "https://unstop.com"
DEVFOLIO_API = "https://api.devfolio.co/api/search/hackathons"
HACKEREARTH_BASE = "https://www.hackerearth.com"

IST = ZoneInfo("Asia/Kolkata")
MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}


def explicit_event_dates(text: str | None) -> tuple[str | None, str | None]:
    """Extract strongly labelled event dates from Unstop detail text.

    Unstop's top-level start_date often means registration opening rather than
    the event start. This parser only accepts explicit Date labels or nearby
    finale/event phrasing, and otherwise returns no value.
    """
    if not text:
        return None, None
    plain = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)))
    plain = plain.replace("\u2014", "-").replace("\u2013", "-")
    month_names = "|".join(MONTHS)
    labelled = re.search(
        rf"(?:event\s+)?date\s*:?\s*(\d{{1,2}})(?:\s*[-]\s*(\d{{1,2}}))?\s+({month_names})\s+(20\d{{2}})",
        plain,
        re.I,
    )
    if labelled:
        day1 = int(labelled.group(1))
        day2 = int(labelled.group(2) or day1)
        month = MONTHS[labelled.group(3).lower()]
        year = int(labelled.group(4))
        start = datetime(year, month, min(day1, day2), 0, 0, tzinfo=IST)
        end = datetime(year, month, max(day1, day2), 23, 59, tzinfo=IST) if day2 != day1 else None
        return start.isoformat(), end.isoformat() if end else None
    contextual = re.search(
        rf"(?:finale|hackathon|offline\s+round|event)[^.]{{0,160}}?\bon\s+(\d{{1,2}})\s+({month_names})\s+(20\d{{2}})",
        plain,
        re.I,
    )
    if contextual:
        day = int(contextual.group(1))
        month = MONTHS[contextual.group(2).lower()]
        year = int(contextual.group(3))
        return datetime(year, month, day, 0, 0, tzinfo=IST).isoformat(), None
    in_person = re.search(
        rf"(?:in\s+person\s+at|head\s+to|offline\s+at)[^.]{{0,120}}?\bon\s+(\d{{1,2}})\s+({month_names})\s+(20\d{{2}})",
        plain,
        re.I,
    )
    if in_person:
        day = int(in_person.group(1))
        month = MONTHS[in_person.group(2).lower()]
        year = int(in_person.group(3))
        return datetime(year, month, day, 0, 0, tzinfo=IST).isoformat(), None
    return None, None


class UnstopSource(BaseSource):
    name = "unstop"

    def search(self) -> list[dict[str, Any]]:
        records: dict[str, dict[str, Any]] = {}
        for opportunity in self.config.get("opportunity_types") or ["hackathons"]:
            for page in range(1, int(self.config.get("max_pages", 3)) + 1):
                params = {
                    "opportunity": opportunity,
                    "oppstatus": "open",
                    "per_page": int(self.config.get("per_page", 25)),
                    "page": page,
                    "search": self.config.get("search_term", "hyderabad"),
                }
                response = self.http.get(
                    f"{UNSTOP_BASE}/api/public/opportunity/search-result",
                    params=params,
                    headers={"Accept": "application/json", "Referer": f"{UNSTOP_BASE}/hackathons"},
                )
                if response.status_code != 200:
                    raise RuntimeError(f"Unstop search returned HTTP {response.status_code}")
                payload = response.json().get("data") or {}
                rows = payload.get("data") or []
                for row in rows:
                    if row.get("id"):
                        records[str(row["id"])] = row
                if not rows or payload.get("last_page") == page or len(rows) < int(self.config.get("per_page", 25)):
                    break
        return list(records.values())

    @staticmethod
    def row_maybe_hyderabad(row: dict[str, Any]) -> bool:
        parts = [
            row.get("title"),
            row.get("details"),
            row.get("region"),
            (row.get("organisation") or {}).get("name") if isinstance(row.get("organisation"), dict) else None,
            row.get("location"),
        ]
        for location in row.get("locations") or []:
            if isinstance(location, dict):
                parts.extend([location.get("name"), location.get("city")])
            else:
                parts.append(location)
        text = " ".join(str(part) for part in parts if part).lower()
        return any(term in text for term in ("hyderabad", "secunderabad", "hitec city", "gachibowli", "madhapur", "t-hub", "iiit hyderabad", "iit hyderabad"))

    def detail(self, opportunity_id: str) -> dict[str, Any]:
        response = self.http.get(
            f"{UNSTOP_BASE}/api/public/competition/{opportunity_id}",
            headers={"Accept": "application/json", "Referer": f"{UNSTOP_BASE}/hackathons"},
        )
        if response.status_code != 200:
            return {}
        return (response.json().get("data") or {}).get("competition") or {}

    @staticmethod
    def _round_entries(rounds: list[dict[str, Any]]) -> list[dict[str, Any]]:
        values: list[dict[str, Any]] = []
        for index, round_item in enumerate(rounds):
            details = round_item.get("details") or []
            if not isinstance(details, list):
                continue
            for detail in details:
                if not isinstance(detail, dict):
                    continue
                start = parse_datetime(detail.get("start_date"))
                end = parse_datetime(detail.get("end_date"))
                if start:
                    values.append({
                        "start": start,
                        "end": end,
                        "index": index,
                        "round": round_item,
                        "detail": detail,
                        "text": clean_html(detail.get("display_text")) or clean_text(detail.get("title")),
                        "entity_type": str(round_item.get("entity_type") or ""),
                    })
        return values

    @classmethod
    def _round_dates(cls, rounds: list[dict[str, Any]]) -> list[tuple[datetime, datetime | None, int]]:
        return [(entry["start"], entry["end"], entry["index"]) for entry in cls._round_entries(rounds)]

    @staticmethod
    def _offline_round_score(entry: dict[str, Any]) -> int:
        text = " ".join(str(value or "") for value in (
            entry.get("text"),
            (entry.get("detail") or {}).get("title"),
            entry.get("entity_type"),
        )).lower()
        score = 0
        for needle, weight in (
            ("offlineround", 5),
            ("offline", 4),
            ("on-ground", 4),
            ("in person", 4),
            ("finale", 3),
            ("hackathon", 2),
            ("hyderabad", 2),
            ("campus", 1),
        ):
            if needle in text:
                score += weight
        return score

    def choose_event_round(self, competition: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any] | None:
        entries = self._round_entries(competition.get("rounds") or [])
        explicit_start, _explicit_end = explicit_event_dates(competition.get("details") or fallback.get("details"))
        explicit_dt = parse_datetime(explicit_start)
        if explicit_dt:
            same_day = [entry for entry in entries if entry["start"].astimezone(IST).date() == explicit_dt.astimezone(IST).date()]
            if same_day:
                return sorted(same_day, key=lambda entry: (self._offline_round_score(entry), entry["start"]), reverse=True)[0]
            return None
        now = datetime.now(timezone.utc)
        future = [entry for entry in entries if entry["start"] >= now or (entry["end"] and entry["end"] >= now)]
        if future:
            return sorted(future, key=lambda entry: (entry["start"], entry["index"]))[0]
        if entries:
            return sorted(entries, key=lambda entry: (entry["start"], entry["index"]))[-1]
        return None

    def choose_dates(self, competition: dict[str, Any], fallback: dict[str, Any]) -> tuple[str | None, str | None]:
        explicit_start, explicit_end = explicit_event_dates(competition.get("details") or fallback.get("details"))
        selected_round = self.choose_event_round(competition, fallback)
        if selected_round:
            start = selected_round["start"]
            end = selected_round["end"]
            return start.isoformat(), end.isoformat() if end else None
        if explicit_start:
            return explicit_start, explicit_end
        important: list[tuple[datetime, datetime | None, int]] = []
        for item in competition.get("datesToshow") or []:
            if not isinstance(item, dict):
                continue
            start = parse_datetime(item.get("important_date"))
            if start:
                important.append((start, None, 999))
        candidates = important
        now = datetime.now(timezone.utc)
        future = [item for item in candidates if item[0] >= now or (item[1] and item[1] >= now)]
        if future:
            start, end, _index = sorted(future, key=lambda item: (item[0], item[2]))[0]
            return start.isoformat(), end.isoformat() if end else None
        if candidates:
            start, end, _index = sorted(candidates, key=lambda item: (item[0], item[2]))[-1]
            return start.isoformat(), end.isoformat() if end else None
        start = competition.get("start_date") or fallback.get("start_date")
        end = competition.get("end_date") or fallback.get("end_date")
        return start, end

    @staticmethod
    def venue_from_round_text(text: str | None) -> str | None:
        if not text:
            return None
        plain = re.sub(r"\s+", " ", text)
        patterns = (
            r"\bat\s+((?:IIT|IIIT|NIT|BITS|IISc|T-Hub|Microsoft|Amazon|Google|University|College|Campus)[^,.;]{1,90})",
            r"\b(?:venue|location)\s*:?\s*([^,.;]{2,90})",
        )
        for pattern in patterns:
            match = re.search(pattern, plain, re.I)
            if match:
                return clean_text(match.group(1))
        return None

    def normalize(self, row: dict[str, Any], competition: dict[str, Any]) -> dict[str, Any] | None:
        opportunity_id = str(row.get("id") or competition.get("id") or "")
        if not opportunity_id:
            return None
        merged = dict(row)
        for key, value in competition.items():
            if value not in (None, "", [], {}):
                merged[key] = value
        start_at, end_at = self.choose_dates(competition or row, row)
        if not parse_datetime(start_at):
            return None
        path = str(merged.get("seo_url") or merged.get("public_url") or "")
        url = path if path.startswith("http") else f"{UNSTOP_BASE}/{path.lstrip('/')}"
        address_info = merged.get("address_with_country_logo") or {}
        organisation = merged.get("organisation") or {}
        region = str(merged.get("region") or "").lower()
        if region == "online":
            event_format = "online"
        elif region == "hybrid":
            event_format = "hybrid"
        else:
            event_format = "in-person"
        city = clean_text(address_info.get("city"))
        raw_address = dedupe_comma_parts(address_info.get("address"))
        venue = concise_venue_from_address(raw_address) or clean_text(organisation.get("name"))
        selected_round = self.choose_event_round(competition or row, row)
        start_dt = parse_datetime(start_at)
        end_dt = parse_datetime(end_at)
        # Unstop commonly uses 23:59 as an end-of-day sentinel rather than a
        # real session end time. Do not display that administrative boundary as
        # a precise end for a same-day round; the event date remains available
        # through the start date and lifecycle fallback.
        end_at_availability = None
        if selected_round and start_dt and end_dt and start_dt.astimezone(IST).date() == end_dt.astimezone(IST).date() and (end_dt.astimezone(IST).hour, end_dt.astimezone(IST).minute) == (23, 59):
            end_at = None
            end_at_availability = "not_published"
        round_detail = (selected_round or {}).get("detail") or {}
        round_text = " ".join(str(value or "") for value in (
            round_detail.get("title"),
            (selected_round or {}).get("text"),
        ))
        round_venue = self.venue_from_round_text(round_text)
        offline_round = bool(selected_round and self._offline_round_score(selected_round) >= 5)
        if round_venue:
            venue = round_venue
            if not city and "hyderabad" in round_venue.lower():
                city = "Hyderabad"
        if offline_round and region == "online":
            # Competitions can pair an online qualifier with an on-ground final.
            # The selected round is the event being surfaced, so expose that
            # mixed reality instead of the platform's qualifier-centric region.
            event_format = "hybrid"
        elif offline_round and region not in {"online", "hybrid"}:
            event_format = "in-person"
        address_parts = [raw_address or venue, city, clean_text(address_info.get("state"))]
        country = address_info.get("country") or {}
        if isinstance(country, dict) and country.get("name"):
            address_parts.append(str(country["name"]))
        address = dedupe_comma_parts(", ".join(part for part in dict.fromkeys(address_parts) if part))
        paid_flag = merged.get("paid")
        price_status = "paid" if paid_flag in {1, True, "1", "true"} else ("free" if paid_flag in {0, False, "0", "false"} else "unknown")
        regn_open = merged.get("regn_open")
        registration_status = "open" if regn_open in {1, True, "1"} else ("closed" if regn_open in {0, False, "0"} else "unknown")
        skills = []
        for skill in merged.get("required_skills") or merged.get("skills") or []:
            if isinstance(skill, dict) and skill.get("name"):
                skills.append(str(skill["name"]))
            elif isinstance(skill, str):
                skills.append(skill)
        for item in merged.get("filters") or []:
            if isinstance(item, dict) and item.get("name"):
                skills.append(str(item["name"]))
        time_precision = None
        explicit_start, _explicit_end = explicit_event_dates(competition.get("details") or row.get("details"))
        if selected_round:
            raw_round_start = (selected_round.get("detail") or {}).get("start_date")
            if isinstance(raw_round_start, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_round_start.strip()):
                time_precision = "date"
        elif explicit_start:
            time_precision = "date"
        description = clean_html(merged.get("details")) or clean_text(merged.get("short_description"))
        if merged.get("overall_prizes"):
            prize_text = clean_text(merged.get("overall_prizes"))
            description = (description + " " if description else "") + f"Prizes: {prize_text}"
        banner = merged.get("banner") or {}
        image_url = banner.get("image_url") if isinstance(banner, dict) else None
        return build_event(
            source="unstop",
            source_event_id=opportunity_id,
            title=str(merged.get("title") or ""),
            start_at=str(start_at),
            end_at=end_at,
            timezone="Asia/Kolkata",
            source_url=url,
            registration_url=url,
            description=description,
            venue=venue,
            address=address,
            event_format=event_format,
            organizer=clean_text(organisation.get("name")),
            tags=skills,
            price_status=price_status,
            registration_status=registration_status,
            image_url=image_url or merged.get("logoUrl2") or merged.get("logoUrl"),
            extra={
                "latitude": address_info.get("lat") if isinstance(address_info, dict) else None,
                "longitude": address_info.get("lng") if isinstance(address_info, dict) else None,
                "venue_city": city,
                "venue_state": clean_text(address_info.get("state")) if isinstance(address_info, dict) else None,
                "venue_country": clean_text((address_info.get("country") or {}).get("name")) if isinstance(address_info.get("country"), dict) else None,
                "opportunity_type": merged.get("type"),
                "opportunity_subtype": merged.get("subtype"),
                "selected_round_title": clean_text(round_detail.get("title")),
                "time_precision": time_precision,
                "end_at_availability": end_at_availability,
            },
        )

    def fetch(self) -> list[dict[str, Any]]:
        rows = self.search()
        results = []
        for row in rows:
            if not self.row_maybe_hyderabad(row):
                continue
            detail = self.detail(str(row.get("id"))) if self.config.get("fetch_details", True) else {}
            event = self.normalize(row, detail)
            if event:
                results.append(event)
        return results


class DevfolioSource(BaseSource):
    name = "devfolio"

    def search(self) -> list[dict[str, Any]]:
        records: dict[str, dict[str, Any]] = {}
        size = int(self.config.get("page_size", 30))
        for filter_name in self.config.get("filters") or ["application_open"]:
            for page in range(int(self.config.get("max_pages", 2))):
                body = {"type": filter_name, "from": page * size, "size": size}
                response = self.http.post(
                    DEVFOLIO_API,
                    json_body=body,
                    headers={
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                        "Origin": "https://devfolio.co",
                        "Referer": "https://devfolio.co/hackathons",
                    },
                )
                if response.status_code != 200:
                    raise RuntimeError(f"Devfolio search {filter_name} returned HTTP {response.status_code}: {response.text[:120]}")
                hits = (response.json().get("hits") or {}).get("hits") or []
                for hit in hits:
                    source = hit.get("_source") or {}
                    if source.get("uuid"):
                        records[str(source["uuid"])] = source
                if len(hits) < size:
                    break
        return list(records.values())

    def normalize(self, row: dict[str, Any]) -> dict[str, Any] | None:
        uuid = str(row.get("uuid") or "")
        if not uuid or not parse_datetime(row.get("starts_at")):
            return None
        setting = row.get("hackathon_setting") or {}
        subdomain = setting.get("subdomain") or row.get("slug")
        url = f"https://{subdomain}.devfolio.co" if subdomain else f"https://devfolio.co/hackathons/{row.get('slug')}"
        location = row.get("location")
        if isinstance(location, dict):
            venue = clean_text(location.get("name") or location.get("address"))
            address = clean_text(location.get("address") or location.get("short_address"))
        else:
            venue = clean_text(location)
            address = clean_text(", ".join(str(part) for part in [row.get("city"), row.get("state"), row.get("country")] if part))
        event_format = "online" if row.get("is_online") else "in-person"
        if row.get("is_online") and venue:
            event_format = "hybrid"
        themes = []
        for theme in row.get("themes") or []:
            if isinstance(theme, dict) and theme.get("name"):
                themes.append(str(theme["name"]))
            elif isinstance(theme, str):
                themes.append(theme)
        organizer = None
        hosted_by = row.get("hosted_by")
        if isinstance(hosted_by, dict):
            organizer = clean_text(hosted_by.get("name") or hosted_by.get("username"))
        elif isinstance(hosted_by, str):
            organizer = clean_text(hosted_by)
        return build_event(
            source="devfolio",
            source_event_id=uuid,
            title=str(row.get("name") or ""),
            start_at=str(row.get("starts_at")),
            end_at=row.get("ends_at"),
            timezone=row.get("timezone") or "Asia/Kolkata",
            source_url=url,
            registration_url=url,
            description=clean_text(row.get("desc")),
            venue=venue,
            address=address,
            event_format=event_format,
            organizer=organizer,
            tags=themes + [str(x) for x in row.get("hashtags") or [] if x],
            price_status="unknown",
            registration_status="open",
            image_url=row.get("cover_img") or setting.get("logo"),
            extra={"devfolio_slug": row.get("slug")},
        )

    def fetch(self) -> list[dict[str, Any]]:
        results = []
        for row in self.search():
            event = self.normalize(row)
            if event:
                results.append(event)
        return results


class HackerEarthSource(BaseSource):
    name = "hackerearth"

    def chrome_extension_events(self) -> list[dict[str, Any]]:
        response = self.http.get(
            f"{HACKEREARTH_BASE}/chrome-extension/events/",
            headers={"Accept": "application/json", "Referer": f"{HACKEREARTH_BASE}/challenges/hackathon/"},
        )
        if response.status_code != 200:
            raise RuntimeError(f"HackerEarth extension feed returned HTTP {response.status_code}")
        return response.json().get("response") or []

    def compete_events(self) -> list[dict[str, Any]]:
        response = self.http.get(
            f"{HACKEREARTH_BASE}/api/community/challenges/compete/",
            params={"limit": "100", "status": "UPCOMING"},
            headers={"Accept": "application/json", "Referer": f"{HACKEREARTH_BASE}/challenges/hackathon/"},
        )
        if response.status_code != 200:
            raise RuntimeError(f"HackerEarth compete feed returned HTTP {response.status_code}")
        payload = response.json()
        return payload.get("data") or []

    @staticmethod
    def source_datetime(row: dict[str, Any], field: str, label_field: str) -> Any:
        value = row.get(field)
        # Compete feed datetimes are naive UTC values, while the companion
        # display string explicitly says UTC. Do not reinterpret them as IST.
        if isinstance(value, str) and "utc" in str(row.get(label_field) or "").lower() and "T" in value and not (value.endswith("Z") or "+" in value or value.count("-") > 2):
            return value + "+00:00"
        return value

    def normalize(self, row: dict[str, Any]) -> dict[str, Any] | None:
        start = self.source_datetime(row, "start_tz", "start_tz_str") or self.source_datetime(row, "start", "start_str")
        if not parse_datetime(start):
            return None
        url = str(row.get("url") or "")
        if url and url.startswith("/"):
            url = HACKEREARTH_BASE + url
        title = str(row.get("title") or "")
        challenge_type = str(row.get("challenge_type") or row.get("type") or "")
        location = clean_text(row.get("location"))
        physical = bool(location and location.lower() not in {"online", "virtual"})
        return build_event(
            source="hackerearth",
            source_event_id=str(row.get("slug") or url.rstrip("/").rsplit("/", 1)[-1] or title),
            title=title,
            start_at=str(start),
            end_at=self.source_datetime(row, "end_tz", "end_tz_str") or self.source_datetime(row, "end", "end_str"),
            timezone="UTC" if "utc" in str(row.get("start_str") or "").lower() else "Asia/Kolkata",
            source_url=url,
            registration_url=url,
            description=clean_html(row.get("description")),
            venue=location if physical else (location or "Online"),
            address=location if physical else (location or "Online"),
            event_format="in-person" if physical else "online",
            organizer="HackerEarth",
            tags=[challenge_type] if challenge_type else [],
            price_status="unknown",
            registration_status="open" if str(row.get("status") or "").upper() in {"ONGOING", "UPCOMING"} else "unknown",
        )

    def fetch(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        errors: list[str] = []
        if self.config.get("use_featured_feed", True):
            try:
                rows.extend(self.chrome_extension_events())
            except Exception as exc:
                errors.append(f"featured feed: {exc}")
        if self.config.get("use_compete_feed", True):
            try:
                rows.extend(self.compete_events())
            except Exception as exc:
                errors.append(f"compete feed: {exc}")
        if not rows and errors:
            raise RuntimeError("; ".join(errors))
        results = []
        seen: set[str] = set()
        for row in rows:
            event = self.normalize(row)
            if event and event["source_event_id"] not in seen:
                seen.add(event["source_event_id"])
                results.append(event)
        self._runtime_details = {"feed_errors": errors}
        return results

    def collect(self):
        result = super().collect()
        if hasattr(self, "_runtime_details"):
            result.health.details.update(self._runtime_details)
            if result.events and self._runtime_details.get("feed_errors"):
                result.health.errors.extend(self._runtime_details["feed_errors"])
        return result
