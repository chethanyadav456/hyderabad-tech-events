"""Telegram Bot API client and persistent notification deduplication."""

from __future__ import annotations

import html
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from src.lifecycle import EventChange
from src.models import parse_datetime
from src.storage import atomic_write_json
from src.utils.time import display_event_datetime_range, display_event_time, to_ist

LOGGER = logging.getLogger(__name__)


@dataclass
class DeliveryResult:
    ok: bool
    dry_run: bool = False
    message_id: int | None = None
    error: str | None = None


class TelegramClient:
    def __init__(
        self,
        token: str | None = None,
        chat_id: str | None = None,
        dry_run: bool = False,
        timeout: float = 20.0,
        max_retries: int = 3,
        min_interval: float = 1.0,
    ) -> None:
        self.token = token or os.getenv("TELEGRAM_BOT_TOKEN")
        self.chat_id = chat_id or os.getenv("TELEGRAM_CHAT_ID")
        self.configured = bool(self.token and self.chat_id)
        self.dry_run = dry_run or not self.configured
        self.timeout = timeout
        self.max_retries = max_retries
        self.min_interval = min_interval
        self._last_call_at = 0.0
        self.session = requests.Session()

    def sanitize_error(self, value: Any) -> str:
        text = str(value or "unknown error")
        if self.token:
            text = text.replace(self.token, "[redacted-bot-token]")
        return text

    def api_url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self.token}/{method}"

    def call(self, method: str, payload: dict[str, Any]) -> DeliveryResult:
        if self.dry_run:
            LOGGER.info("telegram dry-run %s chat_id_configured=%s text=%s", method, bool(self.chat_id), str(payload.get("text") or payload.get("caption") or "")[:180])
            return DeliveryResult(True, dry_run=True)
        last_error = None
        for attempt in range(self.max_retries + 1):
            try:
                delay = self.min_interval - (time.monotonic() - self._last_call_at)
                if delay > 0:
                    time.sleep(delay)
                self._last_call_at = time.monotonic()
                response = self.session.post(self.api_url(method), json=payload, timeout=self.timeout)
                if response.status_code == 429:
                    retry_after = 2 ** attempt + 1
                    try:
                        retry_after = int((response.json().get("parameters") or {}).get("retry_after") or retry_after)
                    except ValueError:
                        pass
                    if attempt < self.max_retries:
                        time.sleep(retry_after)
                        continue
                if response.status_code >= 500 and attempt < self.max_retries:
                    time.sleep((2 ** attempt) + 0.4)
                    continue
                data = response.json() if response.text else {}
                if response.ok and data.get("ok"):
                    result = data.get("result") or {}
                    return DeliveryResult(True, message_id=result.get("message_id"))
                last_error = self.sanitize_error(data.get("description") or f"HTTP {response.status_code}")
                break
            except (requests.Timeout, requests.ConnectionError, ValueError) as exc:
                last_error = self.sanitize_error(f"{type(exc).__name__}: {exc}")
                if attempt < self.max_retries:
                    time.sleep((2 ** attempt) + 0.4)
        return DeliveryResult(False, error=last_error)

    @staticmethod
    def keyboard(url: str | None) -> dict[str, Any] | None:
        if not url:
            return None
        return {"inline_keyboard": [[{"text": "Register", "url": url}]]}

    def send_message(self, text: str, url: str | None = None) -> DeliveryResult:
        payload: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
        }
        keyboard = self.keyboard(url)
        if keyboard:
            payload["reply_markup"] = keyboard
        return self.call("sendMessage", payload)

    def send_photo(self, photo: str, caption: str, url: str | None = None) -> DeliveryResult:
        payload: dict[str, Any] = {
            "chat_id": self.chat_id,
            "photo": photo,
            "caption": caption[:1024],
            "parse_mode": "HTML",
        }
        keyboard = self.keyboard(url)
        if keyboard:
            payload["reply_markup"] = keyboard
        result = self.call("sendPhoto", payload)
        if not result.ok and not result.dry_run:
            return self.send_message(caption, url)
        return result


def esc(value: Any) -> str:
    return html.escape(str(value or "-"), quote=False)


def price_text(event: dict[str, Any]) -> str:
    status = event.get("price_status")
    if status == "free":
        return "Free"
    if status == "paid":
        if event.get("price") is not None:
            currency = event.get("currency") or ""
            amount = float(event["price"])
            amount_text = f"{amount:.0f}" if amount.is_integer() else f"{amount:.2f}"
            return f"Paid {currency} {amount_text}".strip()
        return "Paid"
    return "Unknown"


def format_event_notification(event: dict[str, Any], kind: str = "new") -> str:
    headlines = {
        "new": "🚀 <b>New Tech Event in Hyderabad</b>",
        "reminder": "⏰ <b>Event Reminder</b>",
        "cancelled": "❌ <b>Event Cancelled</b>",
        "rescheduled": "📅 <b>Event Rescheduled</b>",
        "updated": "🔁 <b>Event Updated</b>",
        "venue_changed": "📍 <b>Event Venue Changed</b>",
        "sold_out": "🎟 <b>Event Sold Out</b>",
        "registration_closed": "🔒 <b>Registration Closed</b>",
    }
    title = headlines.get(kind, headlines["updated"])
    time_label = display_event_time(event)
    if time_label != "TBA":
        time_label += " IST"
    lines = [
        title,
        "",
        f"📌 <b>Event:</b> {esc(event.get('title'))}",
        f"📅 <b>Date:</b> {esc(display_event_datetime_range(event))}",
        f"⏰ <b>Time:</b> {esc(time_label)}",
        f"📍 <b>Venue:</b> {esc(event.get('venue') or ('Online' if event.get('format') == 'online' else 'TBA'))}",
        f"🏷 <b>Category:</b> {esc(event.get('category'))}",
        f"💰 <b>Price:</b> {esc(price_text(event))}",
        f"👥 <b>Organizer:</b> {esc(event.get('organizer'))}",
        f"🌐 <b>Source:</b> {esc(event.get('source'))}",
    ]
    if kind == "reminder":
        start = to_ist(event.get("start_at"))
        if start:
            lines.append("")
            if event.get("time_precision") == "date":
                lines.append("Exact start time is not published yet.")
            else:
                lines.append(f"Starts at <b>{esc(start.strftime('%I:%M %p').lstrip('0'))} IST</b>.")
    lines.extend(["", f"🔗 <a href=\"{html.escape(str(event.get('registration_url') or ''), quote=True)}\">Register</a>"])
    return "\n".join(lines)


def compact_text(value: Any, limit: int = 120) -> str:
    text = str(value or "-")
    return text if len(text) <= limit else text[: max(0, limit - 3)].rstrip() + "..."


def format_digest(events: list[dict[str, Any]], now: datetime | None = None) -> str:
    lines = ["🗓 <b>Weekly Hyderabad Tech Events Digest</b>", ""]
    if not events:
        lines.append("No upcoming Hyderabad tech events were found for the next seven days.")
        return "\n".join(lines)
    for index, event in enumerate(events, 1):
        lines.append(f"{index}. <b>{esc(compact_text(event.get('title')))}</b>")
        lines.append(f"   📅 {esc(display_event_datetime_range(event))}")
        lines.append(f"   📍 {esc(event.get('venue') or ('Online' if event.get('format') == 'online' else 'TBA'))} | 🏷 {esc(event.get('category'))} | 💰 {esc(price_text(event))}")
        lines.append(f"   🔗 <a href=\"{html.escape(str(event.get('registration_url') or ''), quote=True)}\">Register</a>")
        lines.append("")
    return "\n".join(lines).strip()


def digest_within_limit(events: list[dict[str, Any]], now: datetime | None = None, max_chars: int = 4000) -> tuple[str, int, int]:
    """Build a digest that fits Telegram's message limit without splitting links."""
    included: list[dict[str, Any]] = []
    for event in events:
        candidate = included + [event]
        omitted = len(events) - len(candidate)
        text = format_digest(candidate, now)
        if omitted:
            text += f"\n\nPlus {omitted} more upcoming events. See the repository for the full list."
        if len(text) > max_chars:
            break
        included = candidate
    omitted = len(events) - len(included)
    text = format_digest(included, now)
    if omitted:
        text += f"\n\nPlus {omitted} more upcoming events. See the repository for the full list."
    return text, len(included), omitted


def change_key(change: EventChange) -> str:
    event = change.event
    if change.kind == "new":
        return f"{event.get('id')}:new"
    previous_hash = (change.previous or {}).get("content_hash") or "none"
    # Include both sides of the transition. If an event later reverts to an
    # older value, that is a new operational change and must not be suppressed
    # merely because the destination hash was once notified in the past.
    return f"{event.get('id')}:{change.kind}:{previous_hash}:{event.get('content_hash')}"


class NotificationManager:
    def __init__(self, state: dict[str, Any], state_path: str | Path, client: TelegramClient, config: dict[str, Any]) -> None:
        self.state = state
        self.state_path = Path(state_path)
        self.client = client
        self.config = config
        self.sent = state.setdefault("notifications", {}).setdefault("sent", {})
        self.digests = state.setdefault("notifications", {}).setdefault("digests", {})

    def persist(self) -> None:
        atomic_write_json(self.state_path, self.state)

    def already_sent(self, key: str) -> bool:
        return key in self.sent

    def record(self, key: str, result: DeliveryResult, event: dict[str, Any] | None = None) -> None:
        if result.dry_run:
            return
        self.sent[key] = {
            "sent_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "message_id": result.message_id,
            "event_id": event.get("id") if event else None,
        }
        self.persist()

    def deliver_event(self, event: dict[str, Any], kind: str, key: str | None = None) -> DeliveryResult | None:
        notification_key = key or f"{event.get('id')}:{kind}:{event.get('content_hash')}"
        if self.already_sent(notification_key):
            return None
        text = format_event_notification(event, kind)
        if self.config.get("send_images") and event.get("image_url"):
            result = self.client.send_photo(str(event["image_url"]), text, event.get("registration_url"))
        else:
            result = self.client.send_message(text, event.get("registration_url"))
        if result.ok:
            self.record(notification_key, result, event)
        return result

    def notify_changes(self, changes: list[EventChange]) -> dict[str, int]:
        counts = {"sent": 0, "skipped": 0, "failed": 0, "dry_run": 0}
        priority = {"cancelled": 0, "rescheduled": 1, "venue_changed": 2, "sold_out": 3, "registration_closed": 4, "new": 5, "updated": 6}
        ordered = sorted(changes, key=lambda change: priority.get(change.kind, 9))
        # A simultaneous reschedule and venue move is one operational update.
        # Send the highest-priority message instead of multiple adjacent messages
        # for the same event.
        selected: dict[str, EventChange] = {}
        for change in ordered:
            event_key = str(change.event.get("id") or change.event.get("title") or id(change))
            selected.setdefault(event_key, change)
        ordered = sorted(selected.values(), key=lambda change: priority.get(change.kind, 9))
        max_new = int(self.config.get("max_new_event_notifications", 5))
        new_sent = 0
        for change in ordered:
            key = change_key(change)
            if change.kind == "new" and not self.config.get("notify_new_events", True):
                counts["skipped"] += 1
                continue
            if change.kind != "new" and not self.config.get("notify_event_updates", True):
                counts["skipped"] += 1
                continue
            if change.kind == "new" and new_sent >= max_new:
                counts["skipped"] += 1
                continue
            if self.already_sent(key):
                counts["skipped"] += 1
                continue
            result = self.deliver_event(change.event, change.kind, key)
            if result is None:
                counts["skipped"] += 1
            elif result.dry_run:
                counts["dry_run"] += 1
                if change.kind == "new":
                    new_sent += 1
            elif result.ok:
                counts["sent"] += 1
                if change.kind == "new":
                    new_sent += 1
            else:
                counts["failed"] += 1
        return counts

    def send_reminders(self, events: list[dict[str, Any]], now: datetime | None = None) -> dict[str, int]:
        counts = {"sent": 0, "skipped": 0, "failed": 0, "dry_run": 0}
        if not self.config.get("notify_reminders", True):
            return counts
        current = now or datetime.now(timezone.utc)
        hours = float(self.config.get("reminder_hours_before", 24))
        window = float(self.config.get("reminder_window_hours", 3))
        lower = current + timedelta(hours=hours)
        upper = current + timedelta(hours=hours + window)
        for event in events:
            if event.get("status") not in {"upcoming", "active"}:
                continue
            start = parse_datetime(event.get("start_at"))
            if not start or not (lower <= start <= upper):
                continue
            key = f"{event.get('id')}:reminder:{start.replace(microsecond=0).isoformat()}"
            if self.already_sent(key):
                counts["skipped"] += 1
                continue
            result = self.deliver_event(event, "reminder", key)
            if result is None:
                counts["skipped"] += 1
            elif result.dry_run:
                counts["dry_run"] += 1
            elif result.ok:
                counts["sent"] += 1
            else:
                counts["failed"] += 1
        return counts

    def send_weekly_digest(self, events: list[dict[str, Any]], now: datetime | None = None) -> DeliveryResult | None:
        if not self.config.get("notify_weekly_digest", True):
            return None
        current = now or datetime.now(timezone.utc)
        year, week, _weekday = current.isocalendar()
        key = f"{year}-W{week:02d}"
        if key in self.digests:
            return None
        end = current + timedelta(days=7)
        upcoming = []
        for event in events:
            start = parse_datetime(event.get("start_at"))
            if start and current <= start <= end and event.get("status") in {"upcoming", "active"}:
                upcoming.append(event)
        upcoming = sorted(upcoming, key=lambda item: str(item.get("start_at") or ""))[: int(self.config.get("weekly_digest_limit", 20))]
        text, included_count, omitted_count = digest_within_limit(upcoming, current)
        # Digest entries already carry individual registration links. Do not
        # add a single misleading bottom-level Register button for the channel.
        result = self.client.send_message(text)
        if result.ok and not result.dry_run:
            self.digests[key] = {
                "sent_at": current.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                "message_id": result.message_id,
                "event_count": included_count,
                "omitted_event_count": omitted_count,
            }
            self.persist()
        return result
