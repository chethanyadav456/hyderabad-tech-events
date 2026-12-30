from __future__ import annotations

import pytest

from src.config import load_config
from src.http import HttpClient
from src.sources.hackathons import HackerEarthSource
from src.sources.iiit import IIITHyderabadSource
from src.sources.luma import LumaSource
from src.sources.meetup import MeetupSource
from src.sources.structured import MicrosoftReactorSource
from src.models import parse_datetime

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def live_http():
    return HttpClient(timeout=20, max_retries=1, min_interval=0.3, use_cache=False)


def test_live_luma_discovery(live_http):
    config = load_config()["sources"]["luma"]
    config = dict(config, max_pages=1, fetch_details=False, queries=[{"slug": "tech"}])
    events = LumaSource(config, live_http).fetch()
    assert events
    assert all(event["source"] == "luma" for event in events)
    assert any("hyderabad" in (event.get("address") or event.get("venue") or "").lower() or event.get("latitude") for event in events)


def test_live_luma_calendar_discovery(live_http):
    config = load_config()["sources"]["luma"]
    source = LumaSource(config, live_http)
    calendar_id = source.resolve_calendar_id("olake")
    assert calendar_id and calendar_id.startswith("cal-")
    entries = source.discover_calendar_entries(calendar_id)
    assert isinstance(entries, list)
    if entries:
        assert entries[0].get("event", {}).get("api_id")


def test_live_meetup_discovery(live_http):
    config = load_config()["sources"]["meetup"]
    config = dict(config, topics=["technology"], seed_groups=[], max_event_details=2, fetch_event_details=True, max_group_pages=2)
    events = MeetupSource(config, live_http).fetch()
    assert events
    assert all(event["source"] == "meetup" for event in events)
    assert any("hyderabad" in " ".join(str(event.get(key) or "") for key in ("venue", "address", "title", "organizer")).lower() for event in events)


@pytest.mark.live
def test_live_microsoft_reactor_api_shape(live_http):
    config = load_config()
    section = config.get("sources", {}).get("microsoft_reactor", {})
    source = MicrosoftReactorSource(section, live_http)
    events = source.fetch()
    assert isinstance(events, list)
    if events:
        assert events[0]["source"] == "microsoft_reactor"
        assert parse_datetime(events[0]["start_at"])
        assert events[0]["registration_url"].startswith("https://")


@pytest.mark.live
def test_live_hackerearth_public_feeds(live_http):
    config = load_config()["sources"]["hackerearth"]
    source = HackerEarthSource(config, live_http)
    rows = source.chrome_extension_events()
    compete_rows = source.compete_events()
    assert isinstance(rows, list)
    assert isinstance(compete_rows, list)
    if compete_rows:
        assert compete_rows[0].get("title")
        assert compete_rows[0].get("start")


@pytest.mark.live
def test_live_iiit_events_category_shape(live_http):
    config = load_config()["sources"]["iiit_hyderabad"]
    source = IIITHyderabadSource(config, live_http)
    cards = source.listing_cards()
    assert isinstance(cards, list)
    if cards:
        assert cards[0]["title"]
        assert cards[0]["url"].startswith("https://www.iiit.ac.in/")
