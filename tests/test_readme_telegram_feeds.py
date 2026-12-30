from datetime import datetime, timezone

from src.lifecycle import EventChange
from src.generators.readme import END_MARKER, START_MARKER, generate_events_section, replace_generated_section
from src.models import event_template
from src.notifications.telegram import DeliveryResult, NotificationManager, TelegramClient, format_event_notification
from src.sources.feeds import FeedSource, parse_ical
from tests.conftest import FakeHttp


def make_event(**overrides):
    base = dict(
        id="evt_readme",
        title="<Python> & AI Hyderabad",
        start_at="2027-01-10T04:30:00Z",
        end_at="2027-01-10T06:30:00Z",
        timezone="Asia/Kolkata",
        venue="T-Hub",
        format="in-person",
        organizer="HydPy <community>",
        category="AI/ML",
        registration_url="https://example.com/register?a=1&b=2",
        source_url="https://example.com/event",
        source="manual",
        source_event_id="x",
        price_status="free",
    )
    base.update(overrides)
    return event_template(**base)


def test_readme_section_is_deterministic_and_uses_markers():
    event = make_event()
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    state = {"last_successful_sync_at": "2027-01-01T00:00:00Z"}
    first = generate_events_section([event], [], state, now)
    second = generate_events_section([event], [], state, now)
    assert first == second
    assert START_MARKER in first and END_MARKER in first
    assert "| Date | Event | Category | Venue | Price | Source | Register |" in first
    assert "**Free**" in first
    assert "Machine-readable data" in first
    readme = "# Header\n\n" + first + "\n\n## Communities\n\nManual section\n"
    updated = replace_generated_section(readme, first.replace("59", "1"))
    assert "## Communities" in updated
    assert "Manual section" in updated
    assert updated.count(START_MARKER) == 1


def test_telegram_format_escapes_html():
    event = make_event()
    text = format_event_notification(event, "new")
    assert "&lt;Python&gt;" in text
    assert "&amp;" in text
    assert "<Python>" not in text
    assert "Register</a>" in text


class StaticClient(TelegramClient):
    def __init__(self):
        super().__init__(token="token", chat_id="chat", dry_run=False)
        self.messages = []

    def send_message(self, text, url=None):
        self.messages.append((text, url))
        from src.notifications.telegram import DeliveryResult
        return DeliveryResult(True, message_id=len(self.messages))


def test_notification_deduplication_persists(tmp_path):
    event = make_event()
    state = {"notifications": {"sent": {}, "digests": {}}}
    client = StaticClient()
    manager = NotificationManager(state, tmp_path / "state.json", client, {"send_images": False})
    first = manager.deliver_event(event, "new", "evt_readme:new")
    second = manager.deliver_event(event, "new", "evt_readme:new")
    assert first is not None
    assert second is None
    assert len(client.messages) == 1
    assert "evt_readme:new" in state["notifications"]["sent"]
    assert (tmp_path / "state.json").exists()


def test_ical_feed_parser_and_adapter():
    body = """BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:one\nSUMMARY:Hyderabad Python Event\nDTSTART:20270110T043000Z\nDTEND:20270110T063000Z\nLOCATION:T-Hub\\, Hyderabad\nURL:https://example.com/event\nDESCRIPTION:Python programming in Hyderabad\nEND:VEVENT\nEND:VCALENDAR"""
    rows = parse_ical(body)
    assert rows[0]["SUMMARY"] == "Hyderabad Python Event"
    http = FakeHttp({"GET https://example.com/events.ics": body})
    source = FeedSource({"feeds": [{"name": "Example", "url": "https://example.com/events.ics", "type": "ical"}]}, http)
    events = source.fetch()
    assert len(events) == 1
    assert events[0]["title"] == "Hyderabad Python Event"
    assert events[0]["start_at"] == "2027-01-10T04:30:00+00:00"


def test_rss_and_atom_feeds():
    rss = """<?xml version='1.0'?><rss version='2.0' xmlns:ev='https://example.com/event'><channel><item><title>Hyderabad Cloud Meetup</title><link>https://example.com/cloud</link><description>Cloud computing in Hyderabad</description><ev:startdate>2027-01-10T10:00:00+05:30</ev:startdate><ev:enddate>2027-01-10T12:00:00+05:30</ev:enddate><ev:location>T-Hub Hyderabad</ev:location></item></channel></rss>"""
    http = FakeHttp({"GET https://example.com/rss.xml": rss})
    source = FeedSource({"feeds": [{"name": "RSS", "url": "https://example.com/rss.xml", "type": "rss"}]}, http)
    events = source.fetch()
    assert len(events) == 1
    assert events[0]["start_at"] == "2027-01-10T10:00:00+05:30"

    atom = """<?xml version='1.0'?><feed xmlns='http://www.w3.org/2005/Atom'><entry><title>Hyderabad Python Meetup</title><link href='https://example.com/python'/><summary>Python in Hyderabad</summary><startdate>2027-01-11T10:00:00+05:30</startdate><location>Hyderabad</location></entry></feed>"""
    http = FakeHttp({"GET https://example.com/atom.xml": atom})
    source = FeedSource({"feeds": [{"name": "Atom", "url": "https://example.com/atom.xml", "type": "atom"}]}, http)
    events = source.fetch()
    assert len(events) == 1
    assert events[0]["title"] == "Hyderabad Python Meetup"


def test_rss_publication_date_is_not_invented_as_event_time():
    rss = """<?xml version='1.0'?><rss version='2.0'><channel><item><title>News Post</title><link>https://example.com/post</link><description>Not an event</description><pubDate>Mon, 10 Jan 2027 04:30:00 GMT</pubDate></item></channel></rss>"""
    http = FakeHttp({"GET https://example.com/rss.xml": rss})
    source = FeedSource({"feeds": [{"name": "RSS", "url": "https://example.com/rss.xml", "type": "rss"}]}, http)
    assert source.fetch() == []


def test_weekly_digest_fits_telegram_message_limit():
    from src.notifications.telegram import digest_within_limit

    events = [make_event(id=f"evt_{index}", title="A very long Hyderabad AI community event title " + str(index)) for index in range(30)]
    text, included, omitted = digest_within_limit(events)
    assert len(text) <= 4000
    assert included < len(events)
    assert omitted == len(events) - included
    assert "Plus" in text


def test_telegram_error_sanitizes_bot_token():
    client = TelegramClient(token="123456:secret-token", chat_id="chat", dry_run=True)
    text = client.sanitize_error("failed /bot123456:secret-token/sendMessage")
    assert "secret-token" not in text
    assert "[redacted-bot-token]" in text


def test_prose_mirror_urls_extracts_hyperlink_marks():
    from src.utils.text import prose_mirror_urls

    document = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {
                        "type": "text",
                        "text": "Register on Meetup",
                        "marks": [{"type": "link", "attrs": {"href": "https://www.meetup.com/example/events/123/?utm_source=x"}}],
                    }
                ],
            }
        ],
    }
    assert prose_mirror_urls(document) == ["https://meetup.com/example/events/123"]


def test_reminder_uses_configured_window_after_target(tmp_path):
    from datetime import timedelta

    now = datetime.now(timezone.utc).replace(microsecond=0)
    inside = make_event(id="inside", start_at=(now + timedelta(hours=25)).isoformat().replace("+00:00", "Z"))
    early = make_event(id="early", start_at=(now + timedelta(hours=23)).isoformat().replace("+00:00", "Z"))
    state = {"notifications": {"sent": {}, "digests": {}}}
    manager = NotificationManager(state, tmp_path / "state.json", StaticClient(), {"reminder_hours_before": 24, "reminder_window_hours": 3})
    counts = manager.send_reminders([inside, early], now=now)
    assert counts["sent"] == 1
    assert any(key.startswith("inside:reminder:") for key in state["notifications"]["sent"])


def test_notify_changes_combines_multiple_changes_for_same_event(tmp_path):
    from src.lifecycle import EventChange

    event = make_event(id="same")
    previous = make_event(id="same")
    state = {"notifications": {"sent": {}, "digests": {}}}
    manager = NotificationManager(state, tmp_path / "state.json", StaticClient(), {})
    counts = manager.notify_changes([
        EventChange("venue_changed", event, previous),
        EventChange("rescheduled", event, previous),
    ])
    assert counts["sent"] == 1
    assert list(state["notifications"]["sent"])[0].startswith("same:rescheduled:")


def test_ical_parser_preserves_tzid():
    rows = parse_ical("BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:x\nDTSTART;TZID=Asia/Kolkata:20270110T183000\nDTEND;TZID=Asia/Kolkata:20270110T203000\nSUMMARY:Test\nEND:VEVENT\nEND:VCALENDAR\n")
    assert rows[0]["DTSTART_TZID"] == "Asia/Kolkata"
    source = FeedSource({}, FakeHttp({}))
    event = source.normalize_ical(rows[0], "feed")
    assert event["timezone"] == "Asia/Kolkata"
    assert event["start_at"].startswith("2027-01-10T18:30:00+05:30")


def test_readme_today_includes_multiday_active_event():
    from datetime import datetime, timezone
    from src.generators.readme import generate_events_section

    event = {
        "id": "evt", "title": "Multi day AI hackathon", "start_at": "2027-01-09T04:30:00Z", "end_at": "2027-01-11T12:30:00Z",
        "timezone": "Asia/Kolkata", "venue": "T-Hub", "format": "in-person", "category": "Hackathon", "tags": [],
        "registration_url": "https://example.com/e", "source_url": "https://example.com/e", "source": "manual", "source_event_id": "1",
        "alternative_sources": [], "price_status": "free", "registration_status": "open", "status": "active",
    }
    text = generate_events_section([event], [], {}, datetime(2027, 1, 10, 6, tzinfo=timezone.utc))
    today_section = text.split("### Today's Events", 1)[1].split("### This Week", 1)[0]
    assert "Multi day AI hackathon" in today_section


def test_readme_does_not_link_non_http_urls():
    from src.generators.readme import event_link

    assert event_link("javascript:alert(1)", "Register") == "Register"


def test_notification_manager_records_into_supplied_state(tmp_path):
    from src.lifecycle import EventChange
    from src.notifications.telegram import NotificationManager

    class FakeClient:
        def send_message(self, text, url=None):
            return DeliveryResult(True, message_id=10)

    event = {"id": "evt1", "title": "AI Hyderabad", "start_at": "2027-01-01T04:30:00Z", "end_at": None, "venue": "T-Hub", "format": "in-person", "category": "AI/ML", "price_status": "free", "organizer": "Org", "source": "manual", "registration_url": "https://example.com", "content_hash": "abc"}
    state = {"notifications": {"sent": {}, "digests": {}}}
    manager = NotificationManager(state, tmp_path / "state.json", FakeClient(), {})
    counts = manager.notify_changes([EventChange("new", event, None)])
    assert counts["sent"] == 1
    assert "evt1:new" in state["notifications"]["sent"]


def test_telegram_dry_run_environment_override(monkeypatch, tmp_path):
    from src.cli import notification_manager

    monkeypatch.setenv("TELEGRAM_DRY_RUN", "true")
    manager = notification_manager({"notifications": {"dry_run": False}, "http": {}}, tmp_path / "state.json", {"notifications": {"sent": {}, "digests": {}}})
    assert manager.client.dry_run


def test_date_only_events_display_time_tba_not_midnight():
    from src.utils.time import display_event_datetime_range, display_event_time

    event = {"start_at": "2027-01-21T18:30:00Z", "end_at": "2027-01-23T18:29:00Z", "time_precision": "date"}
    assert display_event_datetime_range(event) == "22 Jan 2027 - 23 Jan 2027, time TBA"
    assert display_event_time(event) == "TBA"


def test_ical_date_only_events_use_inclusive_precision_and_local_floating_time():
    body = "\r\n".join([
        "BEGIN:VCALENDAR",
        "BEGIN:VEVENT",
        "UID:date-only",
        "SUMMARY:Date Only Community Day",
        "DTSTART;VALUE=DATE:20270110",
        "DTEND;VALUE=DATE:20270112",
        "URL:https://example.com/date-only",
        "END:VEVENT",
        "END:VCALENDAR",
    ])
    source = FeedSource({}, FakeHttp({}))
    row = parse_ical(body)[0]
    event = source.normalize_ical(row, "Example")
    assert event["time_precision"] == "date"
    assert event["start_at"] == "2027-01-10T00:00:00+05:30"
    assert event["end_at"] == "2027-01-11T23:59:59+05:30"


def test_telegram_reminder_does_not_fabricate_date_only_time():
    event = make_event(time_precision="date")
    message = format_event_notification(event, "reminder")
    assert "Exact start time is not published yet" in message
    assert "Starts at <b>12:00 AM" not in message


def test_actions_summary_escapes_html_and_multiline_validation_errors():
    from src.generators.summary import markdown_summary

    result = {
        "timestamp": "2027-01-01T00:00:00Z",
        "metrics": {"validation_errors": ["bad `<script>`\nsecond line"]},
        "source_results": [],
        "changes": [],
    }
    text = markdown_summary(result)
    assert "<script>" not in text
    assert "second line" in text
    assert "\nsecond line" not in text


def test_readme_source_badge_counts_only_other_platforms():
    from src.generators.readme import source_label

    event = {"source": "meetup", "alternative_sources": [{"source": "meetup", "url": "https://meetup.com/a"}]}
    assert source_label(event) == "Meetup"
    event["alternative_sources"].append({"source": "luma", "url": "https://luma.com/a"})
    assert source_label(event) == "Meetup +1"


def test_telegram_retries_rate_limited_requests(monkeypatch):
    import src.notifications.telegram as telegram_module

    class FakeResponse:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self.payload = payload
            self.text = __import__("json").dumps(payload)
            self.ok = status_code == 200

        def json(self):
            return self.payload

    responses = iter([
        FakeResponse(429, {"ok": False, "parameters": {"retry_after": 0}, "description": "rate limited"}),
        FakeResponse(200, {"ok": True, "result": {"message_id": 99}}),
    ])
    calls = []

    def fake_post(url, json, timeout):
        calls.append((url, json))
        return next(responses)

    monkeypatch.setattr(telegram_module.time, "sleep", lambda _seconds: None)
    client = TelegramClient(token="token", chat_id="chat", dry_run=False, min_interval=0)
    monkeypatch.setattr(client.session, "post", fake_post)
    result = client.send_message("hello", "https://example.com")
    assert result.ok
    assert result.message_id == 99
    assert len(calls) == 2


def test_readme_keeps_unknown_end_event_visible_while_active():
    from datetime import datetime, timezone
    from src.generators.readme import future_events

    event = event_template(
        title="No exact end", start_at="2027-01-01T10:00:00+05:30", end_at=None,
        time_precision="datetime",
    )
    now = datetime(2027, 1, 1, 6, 0, tzinfo=timezone.utc)  # 11:30 IST
    assert future_events([event], now) == [event]
    date_only = dict(event, time_precision="date", start_at="2026-12-31T18:30:00Z")
    evening = datetime(2027, 1, 1, 14, 0, tzinfo=timezone.utc)  # 19:30 IST
    assert future_events([date_only], evening) == [date_only]


def test_telegram_inline_keyboard_uses_registration_url():
    keyboard = TelegramClient.keyboard("https://example.com/register")
    assert keyboard == {"inline_keyboard": [[{"text": "Register", "url": "https://example.com/register"}]]}


def test_notification_key_distinguishes_reverting_transition():
    from src.lifecycle import EventChange
    from src.notifications.telegram import change_key

    old = dict(event_template(title="Old", start_at="2027-01-01T10:00:00+05:30", registration_url="https://example.com/e", source_url="https://example.com/e"))
    middle = dict(old, venue="Middle venue")
    from src.models import content_hash
    middle["content_hash"] = content_hash(middle)
    forward = EventChange("venue_changed", middle, old)
    revert = EventChange("venue_changed", old, middle)
    assert change_key(forward) != change_key(revert)


def test_notification_preferences_disable_optional_message_types(tmp_path):
    event = event_template(
        title="Preference Test", start_at="2027-01-01T10:00:00+05:30", end_at="2027-01-01T11:00:00+05:30",
        registration_url="https://example.com/e", source_url="https://example.com/e",
    )
    client = TelegramClient(token=None, chat_id=None, dry_run=True)
    manager = NotificationManager({}, tmp_path / "state.json", client, {
        "notify_new_events": False,
        "notify_event_updates": False,
        "notify_reminders": False,
        "notify_weekly_digest": False,
    })
    counts = manager.notify_changes([EventChange("new", event, None)])
    assert counts["skipped"] == 1
    assert manager.send_reminders([event], now=datetime(2026, 12, 31, 4, 30, tzinfo=timezone.utc))["dry_run"] == 0
    assert manager.send_weekly_digest([event], now=datetime(2026, 12, 28, 4, 0, tzinfo=timezone.utc)) is None
