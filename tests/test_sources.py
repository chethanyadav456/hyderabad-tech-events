from __future__ import annotations

import json

from src.sources.hackathons import DevfolioSource, HackerEarthSource, UnstopSource
from src.sources.luma import LumaSource
from src.sources.meetup import ApolloState, MeetupSource
from src.sources.structured import AWSUserGroupSource, CIEIIITSource, EventbriteSource, GDGHyderabadSource, HYSEASource, MicrosoftReactorSource, THubSource, TiEHyderabadSource
from tests.conftest import FakeHttp, next_html, plain_next_html


def test_luma_adapter_normalizes_public_discovery():
    entry = {
        "api_id": "evt-luma-1",
        "start_at": "2027-01-16T04:30:00.000Z",
        "registration_availability": "open",
        "ticket_info": {"is_free": True, "price": None},
        "event": {
            "api_id": "evt-luma-1",
            "name": "Apache Iceberg Meetup HYD",
            "start_at": "2027-01-16T04:30:00.000Z",
            "end_at": "2027-01-16T10:30:00.000Z",
            "timezone": "Asia/Kolkata",
            "url": "olake-iceberg-hyd",
            "location_type": "offline",
            "geo_address_info": {
                "city": "Hyderabad",
                "address": "Microsoft India",
                "full_address": "ISB Rd, Gachibowli, Hyderabad",
            },
        },
        "calendar": {"name": "OLake Community Events"},
    }
    detail = {
        "event": entry["event"],
        "calendar": {"name": "OLake Community Events"},
        "ticket_types": [{"type": "free", "name": "Standard", "cents": 0}],
        "description_mirror": {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Data engineering with Apache Iceberg in Hyderabad."}]}]},
    }
    page = plain_next_html({"initialData": {"kind": "event", "data": detail}})
    http = FakeHttp({
        "GET* https://api.lu.ma/discover/get-paginated-events": {"entries": [entry], "has_more": False},
        "GET* https://api.lu.ma/event/get": detail,
        "GET https://luma.com/olake-iceberg-hyd": page,
    })
    source = LumaSource({"queries": [{"slug": None}], "max_pages": 1, "fetch_details": True}, http)
    events = source.fetch()
    assert len(events) == 1
    event = events[0]
    assert event["title"] == "Apache Iceberg Meetup HYD"
    assert event["source_url"] == "https://luma.com/olake-iceberg-hyd"
    assert event["price_status"] == "free"
    assert "Data engineering" in event["description"]
    assert event["organizer"] == "OLake Community Events"


def test_meetup_adapter_reads_apollo_state_and_detail():
    group_ref = {"__ref": "Group:10"}
    search_state = {
        "Group:10": {"__typename": "Group", "id": "10", "name": "Apache Iceberg Meetups India", "urlname": "apache-iceberg-meetups-india", "city": "Hyderabad", "country": "in", "timezone": "Asia/Kolkata"},
        "Event:317834656": {
            "__typename": "Event",
            "id": "317834656",
            "title": "Apache Iceberg Meetup HYD",
            "dateTime": "2027-01-16T10:00:00+05:30",
            "eventType": "PHYSICAL",
            "eventUrl": "https://www.meetup.com/apache-iceberg-meetups-india/events/317834656/",
            "description": "Apache Iceberg data engineering in Hyderabad. Register at https://luma.com/olake-iceberg-hyd",
            "group": group_ref,
            "venue": {"__typename": "Venue", "name": "Microsoft India", "address": "Gachibowli, Hyderabad", "city": "Hyderabad"},
            "rsvpState": "JOIN_OPEN",
            "feeSettings": None,
        },
    }
    detail_state = dict(search_state)
    detail_state["Venue:20"] = {"__typename": "Venue", "id": "20", "name": "Microsoft India", "address": "ISB Road, Gachibowli, Hyderabad", "city": "Hyderabad", "lat": 17.43, "lon": 78.34}
    detail_state["Event:317834656"] = dict(search_state["Event:317834656"], endTime="2027-01-16T16:00:00+05:30", status="ACTIVE", venue={"__ref": "Venue:20"})
    event_url = "https://www.meetup.com/apache-iceberg-meetups-india/events/317834656/"
    http = FakeHttp({
        "GET https://www.meetup.com/find/in--hyderabad/technology/": next_html(search_state),
        "GET https://www.meetup.com/apache-iceberg-meetups-india/events/?type=upcoming": next_html(search_state),
        "GET https://www.meetup.com/apache-iceberg-meetups-india/": next_html(search_state),
        "GET " + event_url: next_html(detail_state),
    })
    source = MeetupSource({"topics": ["technology"], "seed_groups": [], "fetch_event_details": True, "max_event_details": 1, "max_group_pages": 2}, http)
    events = source.fetch()
    assert len(events) == 1
    event = events[0]
    assert event["end_at"] == "2027-01-16T16:00:00+05:30"
    assert event["organizer"] == "Apache Iceberg Meetups India"
    assert event["registration_status"] == "open"
    assert event["price_status"] == "free"
    assert any(alt["source"] == "luma" for alt in event["alternative_sources"])


def eventbrite_listing(url: str) -> str:
    data = {"@type": "ItemList", "itemListElement": [{"item": {"@type": "Event", "name": "Python Hyderabad", "url": url}}]}
    return '<script type="application/ld+json">' + json.dumps(data) + "</script>"


def eventbrite_detail(url: str) -> str:
    data = {
        "@type": "SocialEvent",
        "name": "Python Hyderabad",
        "description": "Python programming event",
        "url": url,
        "startDate": "2027-01-20T10:00:00+05:30",
        "endDate": "2027-01-20T12:00:00+05:30",
        "eventAttendanceMode": "https://schema.org/OfflineEventAttendanceMode",
        "location": {"@type": "Place", "name": "T-Hub", "address": {"streetAddress": "HITEC City", "addressLocality": "Hyderabad", "addressCountry": "IN"}},
        "organizer": {"@type": "Organization", "name": "Python Community"},
        "offers": [{"lowPrice": "0", "highPrice": "0", "priceCurrency": "INR", "availability": "InStock"}],
    }
    return '<script type="application/ld+json">' + json.dumps(data) + "</script>"


def test_eventbrite_adapter_jsonld():
    url = "https://www.eventbrite.com/e/python-hyderabad-tickets-123456"
    http = FakeHttp({
        "GET https://www.eventbrite.com/d/india--hyderabad/tech-events/": eventbrite_listing(url),
        "GET https://eventbrite.com/e/python-hyderabad-tickets-123456": eventbrite_detail(url),
    })
    source = EventbriteSource({"pages": ["https://www.eventbrite.com/d/india--hyderabad/tech-events/"], "max_pages": 1}, http)
    events = source.fetch()
    assert len(events) == 1
    assert events[0]["source_event_id"] == "123456"
    assert events[0]["price_status"] == "free"
    assert events[0]["registration_status"] == "open"


def test_unstop_adapter_prefilters_and_extracts_explicit_date():
    row = {
        "id": 1899191,
        "title": "Hack Your Path 8.0",
        "public_url": "hackathons/hack-your-path-1899191",
        "region": "offline",
        "details": "Event Details: Date: 22-23 January 2027 Venue: HITAM Hyderabad",
        "organisation": {"name": "HITAM Hyderabad"},
        "paid": 0,
        "regn_open": 1,
    }
    detail = dict(row, start_date="2026-12-28T00:00:00+05:30", end_date="2027-01-15T12:00:00+05:30", rounds=[], datesToshow=[], address_with_country_logo={"address": "HITAM", "city": "Hyderabad", "state": "Telangana"})
    http = FakeHttp({
        "GET* https://unstop.com/api/public/opportunity/search-result": {"data": {"data": [row], "current_page": 1, "last_page": 1}},
        "GET* https://unstop.com/api/public/competition/1899191": {"data": {"competition": detail}},
    })
    source = UnstopSource({"opportunity_types": ["hackathons"], "max_pages": 1, "per_page": 25, "fetch_details": True}, http)
    events = source.fetch()
    assert len(events) == 1
    assert events[0]["start_at"].startswith("2027-01-22")
    assert events[0]["end_at"].startswith("2027-01-23")
    assert events[0]["price_status"] == "free"


def test_devfolio_and_hackerearth_adapters():
    devfolio_row = {
        "uuid": "abc", "name": "Hyderabad AI Hackathon", "slug": "hyd-ai", "starts_at": "2027-02-01T03:30:00+00:00", "ends_at": "2027-02-02T03:30:00+00:00",
        "is_online": False, "city": "Hyderabad", "state": "Telangana", "country": "India", "timezone": "Asia/Kolkata", "desc": "AI hackathon in Hyderabad", "themes": [{"name": "AI"}], "hackathon_setting": {"subdomain": "hyd-ai"},
    }
    http = FakeHttp({"POST https://api.devfolio.co/api/search/hackathons": {"hits": {"hits": [{"_source": devfolio_row}]}}})
    events = DevfolioSource({"filters": ["application_open"], "page_size": 30, "max_pages": 1}, http).fetch()
    assert len(events) == 1
    assert events[0]["source_url"] == "https://hyd-ai.devfolio.co"
    assert events[0]["category"] == "General Tech"

    he_row = {"title": "Hyderabad AI Challenge", "url": "https://www.hackerearth.com/challenges/hackathon/hyd-ai/", "start_tz": "2027-01-01 10:00:00+05:30", "end_tz": "2027-01-02 10:00:00+05:30", "status": "UPCOMING", "description": "AI hackathon Hyderabad"}
    http = FakeHttp({"GET https://www.hackerearth.com/chrome-extension/events/": {"response": [he_row]}})
    events = HackerEarthSource({"use_featured_feed": True}, http).fetch()
    assert len(events) == 1
    assert events[0]["format"] == "online"


def test_gdg_thub_hysea_and_cie_parsers():
    gdg_page = plain_next_html({
        "chapterData": {"name": "GDG Hyderabad", "city": "Hyderabad", "chapter_location": "Hyderabad, Telangana (IN)"},
        "prerenderData": {"upcomingEvents": {"results": [{"title": "Gemini AI Sprint", "start_date": "2027-01-10T03:30:00Z", "url": "https://gdg.community.dev/events/details/gemini/", "description": "AI sprint in Hyderabad"}]}},
    })
    http = FakeHttp({"GET https://gdg.community.dev/gdg-hyderabad/": gdg_page})
    assert len(GDGHyderabadSource({"chapter_url": "https://gdg.community.dev/gdg-hyderabad/"}, http).fetch()) == 1

    thub_html = '''<div class="upcoming-event-card"><p class="upcoming-card-title">AI Pitch Night</p><p class="upcoming-card-desc">Jan 10, 2027, 6:30 - 8:30 PM</p><p class="upcoming-card-desc-2">Junior Stage</p><a href="#">View More</a></div>'''
    http = FakeHttp({"GET https://www.t-hub.co/events-calendar": thub_html})
    events = THubSource({"url": "https://www.t-hub.co/events-calendar"}, http).fetch()
    assert len(events) == 1
    assert events[0]["start_at"].startswith("2027-01-10T18:30")

    hysea_html = '''<div class="popup-body"><div class="popup-title"><h2>TechForward AI Seminar</h2></div><div class="popup-meta"><span class="meta-item">3:00 PM - 5:30 PM</span><span class="meta-item">Charles Schwab</span></div><div class="popup-description">AI research in Hyderabad</div><div class="popup-dates"><div class="date-box"><div class="date-box__label">Start</div><div class="date-box__value">Jan 10, 2027 · 3:00 PM</div></div><div class="date-box"><div class="date-box__label">End</div><div class="date-box__value">Jan 10, 2027 · 5:30 PM</div></div></div><a href="https://hysea.in/event/techforward/">Event</a></div>'''
    http = FakeHttp({"GET https://hysea.in/events/": hysea_html})
    events = HYSEASource({"urls": ["https://hysea.in/events/"]}, http).fetch()
    assert len(events) == 1
    assert events[0]["end_at"].startswith("2027-01-10T17:30")

    list_html = '<a href="https://cie.iiit.ac.in/event/ai-founders/">AI Founders</a>'
    detail_html = '<html><title>AI Founders - CIE IIITH</title><body>Event AI Founders Date 10/01/2027 Time 2:00-5:00 PM Location IIIT-H Campus, Gachibowli Register <a href="https://example.com/register">Register</a></body></html>'
    http = FakeHttp({
        "GET https://cie.iiit.ac.in/events/": list_html,
        "GET https://cie.iiit.ac.in/event/ai-founders/": detail_html,
    })
    events = CIEIIITSource({"url": "https://cie.iiit.ac.in/events/", "max_detail_pages": 1}, http).fetch()
    assert len(events) == 1
    assert events[0]["registration_url"] == "https://example.com/register"


def jsonld_event_page(name: str, url: str) -> str:
    data = {
        "@type": "Event",
        "name": name,
        "url": url,
        "startDate": "2027-01-10T10:00:00+05:30",
        "endDate": "2027-01-10T12:00:00+05:30",
        "description": "Cloud and startup community event in Hyderabad",
        "location": {"@type": "Place", "name": "T-Hub", "address": "HITEC City, Hyderabad"},
    }
    return '<script type="application/ld+json">' + json.dumps(data) + "</script>"


def test_tie_and_aws_schema_event_fixtures():
    tie_url = "https://tiehyderabad.org/events"
    http = FakeHttp({"GET " + tie_url: jsonld_event_page("TiE Startup Session", tie_url)})
    events = TiEHyderabadSource({"url": tie_url}, http).fetch()
    assert len(events) == 1
    assert events[0]["organizer"] == "TiE Hyderabad"

    aws_url = "https://awsughyd.com/event-directory/"
    http = FakeHttp({"GET " + aws_url: jsonld_event_page("AWS Community Day Hyderabad", aws_url)})
    events = AWSUserGroupSource({"url": aws_url}, http).fetch()
    assert len(events) == 1
    assert events[0]["organizer"] == "AWS User Group Hyderabad"


def test_manual_source_reads_curated_file(tmp_path):
    import json as json_module
    from src.sources.manual import ManualSource

    path = tmp_path / "manual.json"
    path.write_text(json_module.dumps([{
        "id": "manual-one",
        "title": "Manual Python Hyderabad",
        "start_at": "2027-01-10T18:30:00+05:30",
        "end_at": "2027-01-10T20:30:00+05:30",
        "venue": "T-Hub",
        "format": "in-person",
        "registration_url": "https://example.com/manual",
        "tags": ["python"],
    }]), encoding="utf-8")
    events = ManualSource({"path": str(path)}, FakeHttp({})).fetch()
    assert len(events) == 1
    assert events[0]["source_event_id"] == "manual-one"
    assert events[0]["registration_url"] == "https://example.com/manual"


def test_microsoft_reactor_fixture_and_series_parent_skip():
    item = {
        "title": "Microsoft Build //localhost:hyderabad",
        "description": "Azure AI hands-on event",
        "startDateTimeUtc": "2027-06-13T04:30:00Z",
        "endDateTimeUtc": "2027-06-13T11:30:00Z",
        "eventTopic": "AI Applications",
        "formats": ["In person"],
        "speakers": [{"name": "Amit Chandak"}],
        "location": "Hyderabad",
        "locationDisplayAddress": "Microsoft Hyderabad Campus, Gachibowli, Hyderabad",
        "locationDisplayCity": "Hyderabad",
        "id": "27235",
        "internalId": "abc",
        "primaryRegistrationUrl": "https://developer.microsoft.com/reactor/events/27235",
        "isRegistrable": True,
        "isSeries": False,
        "tags": ["Azure", "AI"],
    }
    payload = {"currentPage": 1, "totalPages": 1, "items": [item, dict(item, id="series", isSeries=True, eventOfTheSerie=[item])]}
    url = "https://developer.microsoft.com/reactor/api/events"
    http = FakeHttp({"GET* " + url: payload})
    events = MicrosoftReactorSource({"api_url": url}, http).fetch()
    assert len(events) == 1
    assert events[0]["source"] == "microsoft_reactor"
    assert events[0]["venue"] == "Hyderabad"
    assert events[0]["organizer"] == "Microsoft Reactor"
    assert events[0]["registration_status"] == "open"
    assert "Azure" in events[0]["tags"]


def test_microsoft_reactor_paginates_until_total_pages():
    url = "https://developer.microsoft.com/reactor/api/events"
    calls = {"count": 0}

    def payload():
        calls["count"] += 1
        return {
            "currentPage": calls["count"],
            "totalPages": 2,
            "items": [{
                "title": f"Reactor Hyderabad {calls['count']}",
                "startDateTimeUtc": "2027-06-13T04:30:00Z",
                "endDateTimeUtc": "2027-06-13T11:30:00Z",
                "formats": ["In person"],
                "location": "Hyderabad",
                "id": str(calls["count"]),
                "primaryRegistrationUrl": f"https://developer.microsoft.com/reactor/events/{calls['count']}",
            }],
        }

    http = FakeHttp({"GET* " + url: payload})
    events = MicrosoftReactorSource({"api_url": url}, http).fetch()
    assert calls["count"] == 2
    assert len(events) == 2


def test_unstop_offline_final_round_overrides_qualifier_window_and_region():
    row = {
        "id": 1883353,
        "title": "SOZO",
        "public_url": "hackathons/crp-sozo-1883353",
        "region": "online",
        "organisation": {"name": "Honda Digital Innovation India Private Ltd"},
        "paid": 0,
        "regn_open": 1,
    }
    detail = dict(row)
    detail.update({
        "details": "Teams start with an online qualifier. The top teams head to IIT Hyderabad on 9 January 2027.",
        "start_date": "2026-12-24T16:30:00+05:30",
        "end_date": "2027-01-05T10:00:00+05:30",
        "rounds": [
            {"entity_type": "AssessmentRound", "details": [{"title": "Round 1: Online Qualifier", "start_date": "2026-12-24T18:00:00+05:30", "end_date": "2027-01-05T10:00:00+05:30"}]},
            {"entity_type": "App\\Model\\OfflineRound", "details": [{"title": "Round 2: 8-hour Mobile App Hackathon", "display_text": "Shortlisted teams participate in an on-ground hackathon at IIT Hyderabad.", "start_date": "2027-01-09T08:00:00+05:30", "end_date": "2027-01-09T23:59:00+05:30"}]},
        ],
        "datesToshow": [],
    })
    event = UnstopSource({}, FakeHttp({})).normalize(row, detail)
    assert event["start_at"].startswith("2027-01-09T08:00")
    assert event["end_at"] is None
    assert event["format"] == "hybrid"
    assert event["venue"] == "IIT Hyderabad"
    assert event["venue_city"] == "Hyderabad"


def test_luma_discovers_public_calendar_events_automatically():
    first_event = {
        "api_id": "evt-first",
        "name": "First Hyderabad Data Meetup",
        "start_at": "2027-01-16T04:30:00.000Z",
        "end_at": "2027-01-16T06:30:00.000Z",
        "timezone": "Asia/Kolkata",
        "url": "first-hyd",
        "location_type": "offline",
        "geo_address_info": {"city": "Hyderabad", "address": "T-Hub"},
    }
    second_event = dict(first_event, api_id="evt-second", name="Second Hyderabad Data Meetup", url="second-hyd", start_at="2027-01-20T04:30:00.000Z")
    first_entry = {"api_id": "calev-first", "event": first_event, "ticket_info": {"is_free": True}}
    second_entry = {"api_id": "calev-second", "event": second_event, "ticket_info": {"is_free": True}}
    calendar = {"api_id": "cal-community", "name": "Hyderabad Data Community", "is_personal": False, "access_level": "public"}
    calls = {"details": 0}

    def detail_payload():
        calls["details"] += 1
        event = first_event if calls["details"] == 1 else second_event
        return {"event": event, "calendar": calendar, "ticket_types": []}

    outside_event = dict(second_event, api_id="evt-outside", name="Mumbai Data Meetup", url="outside-mumbai")
    outside_event["geo_address_info"] = {"city": "Mumbai", "city_state": "Mumbai, India"}
    outside_event["coordinate"] = {"latitude": 19.1, "longitude": 72.8}
    outside_entry = {"api_id": "calev-outside", "event": outside_event, "ticket_info": {"is_free": True}}
    http = FakeHttp({
        "GET* https://api.lu.ma/discover/get-paginated-events": {"entries": [first_entry], "has_more": False},
        "GET* https://api.lu.ma/event/get": detail_payload,
        "GET* https://api.lu.ma/calendar/get-items": {"entries": [second_entry, outside_entry], "has_more": False},
        "GET https://luma.com/first-hyd": plain_next_html({}),
        "GET https://luma.com/second-hyd": plain_next_html({}),
    })
    source = LumaSource({"queries": [{"slug": None}], "max_pages": 1, "fetch_details": True}, http)
    events = source.fetch()
    assert len(events) == 2
    assert {event["source_event_id"] for event in events} == {"evt-first", "evt-second"}
    assert source._runtime_details["discovered_calendar_ids"] == ["cal-community"]
    assert source._runtime_details["calendar_prefiltered"] == 1


def test_luma_calendar_prefilter_uses_location_word_boundaries():
    entry = {
        "event": {
            "api_id": "evt-lisbon",
            "name": "Super Intelligence Creators Circle Lisbon (Online)",
            "coordinate": {"latitude": 38.7, "longitude": -9.1},
            "geo_address_info": {"city": "Lisbon"},
        }
    }
    source = LumaSource({"location_names": ["hyderabad", "isb"]}, FakeHttp({}))
    assert not source.calendar_entry_maybe_relevant(entry)


def test_microsoft_reactor_expands_series_children_without_fabrication():
    parent = {
        "id": "100",
        "title": "AI series",
        "isSeries": True,
        "eventOfTheSerie": [
            {"id": "101", "title": "AI series session one", "startDateTimeUtc": "2027-01-10T10:00:00Z", "endDateTimeUtc": "2027-01-10T11:00:00Z"}
        ],
        "formats": ["In person"],
        "locationDisplayCity": "Hyderabad",
        "primaryRegistrationUrl": "https://developer.microsoft.com/reactor/events/100",
    }
    child = MicrosoftReactorSource({}, FakeHttp({})).expand_series_item(parent)[0]
    assert child["id"] == "101"
    assert child["locationDisplayCity"] == "Hyderabad"
    event = MicrosoftReactorSource({}, FakeHttp({})).normalize(child)
    assert event["source_event_id"] == "101"
    assert event["start_at"] == "2027-01-10T10:00:00Z"

    parent_without_children = dict(parent, eventOfTheSerie=[], startDateFirstUpcomingEvent="2027-01-17T10:00:00Z")
    occurrence = MicrosoftReactorSource({}, FakeHttp({})).expand_series_item(parent_without_children)[0]
    assert occurrence["id"] == "100-2027-01-17"
    assert occurrence["startDateTimeUtc"] == "2027-01-17T10:00:00Z"


def test_unstop_concise_venue_and_deduplicated_address():
    row = {
        "id": "u1",
        "title": "Hack Your Path",
        "seo_url": "hackathons/example",
        "start_date": "2027-01-22T00:00:00+05:30",
        "paid": 0,
        "regn_open": 1,
        "region": "offline",
        "organisation": {"name": "HITM"},
        "address_with_country_logo": {
            "address": "Hyderabad Institute of Technology and Management, HYDERABAD INSTITUTE OF TECHNOLOGY AND MANAGEMENT, Basuragadi Village, Hyderabad, Telangana",
            "city": "Medchal",
            "state": "Telangana",
            "country": {"name": "India"},
        },
    }
    source = UnstopSource({}, FakeHttp({}))
    event = source.normalize(row, dict(row))
    assert event["venue"] == "Hyderabad Institute of Technology and Management"
    assert "HYDERABAD INSTITUTE" not in event["address"]
    assert event["address"].count("Telangana") == 1


def test_meetup_group_discovery_uses_word_boundaries_for_tech_terms():
    source = MeetupSource({}, FakeHttp({}))
    groups = {
        "1": {"id": "1", "urlname": "dating-data", "name": "Dating and Relationships", "description": "Social dating group", "city": "Hyderabad"},
        "2": {"id": "2", "urlname": "data-engineering", "name": "Data Engineering Hyderabad", "description": "Data and cloud engineering", "city": "Hyderabad"},
    }
    events = {
        "a": {"id": "a", "title": "Social night", "group": {"__ref": "Group:1"}, "eventUrl": "https://www.meetup.com/dating-data/events/a/"},
        "b": {"id": "b", "title": "Data engineering meetup", "group": {"__ref": "Group:2"}, "eventUrl": "https://www.meetup.com/data-engineering/events/b/"},
    }
    slugs = source.discover_group_slugs(groups, events)
    assert "data-engineering" in slugs
    assert "dating-data" not in slugs


def test_meetup_detail_budget_prioritizes_relevant_events():
    source = MeetupSource({
        "location_names": ["hyderabad"],
        "priority_keywords": ["python", "ai"],
        "exclusion_keywords": ["free medical camp"],
    }, FakeHttp({}))
    relevant = {"title": "Hyderabad Python AI Meetup", "description": "python ai developers"}
    noise = {"title": "Free medical camp", "description": "health camp"}
    assert source.detail_priority(relevant) > source.detail_priority(noise)


def test_meetup_topics_connection_resolves_apollo_nodes():
    apollo = ApolloState({"Topic:1": {"__typename": "Topic", "id": "1", "name": "Hackathons"}})
    record = {
        "id": "1",
        "title": "Hyderabad Hackathon",
        "dateTime": "2027-01-01T10:00:00+05:30",
        "eventUrl": "https://www.meetup.com/x/events/1/",
        "topics": {"edges": [{"node": {"__ref": "Topic:1"}}]},
    }
    event = MeetupSource({}, FakeHttp({})).normalize_record(record, apollo)
    assert "Hackathons" in event["tags"]


def test_hackerearth_compete_feed_uses_utc_and_deduplicates():
    row = {
        "title": "Hyderabad AI Hackathon",
        "slug": "hyd-ai-he",
        "type": "Hackathon",
        "start": "2027-01-01T04:30:00",
        "start_str": "Jan 01, 2027 04:30 AM UTC (UTC)",
        "end": "2027-01-02T04:30:00",
        "end_str": "Jan 02, 2027 04:30 AM UTC (UTC)",
        "url": "/challenges/hackathon/hyd-ai-he/",
    }
    http = FakeHttp({
        "GET https://www.hackerearth.com/chrome-extension/events/": {"response": [row]},
        "GET* https://www.hackerearth.com/api/community/challenges/compete/": {"data": [row]},
    })
    events = HackerEarthSource({"use_featured_feed": True, "use_compete_feed": True}, http).fetch()
    assert len(events) == 1
    assert events[0]["start_at"].endswith("+00:00")
    assert events[0]["timezone"] == "UTC"


def test_eventbrite_mixed_free_and_paid_offers_do_not_show_zero_price():
    url = "https://www.eventbrite.com/e/mixed-tickets-123456"
    data = {
        "@type": "SocialEvent",
        "name": "Mixed Tickets Hyderabad",
        "description": "Python programming event",
        "url": url,
        "startDate": "2027-01-20T10:00:00+05:30",
        "location": {"@type": "Place", "name": "T-Hub", "address": {"addressLocality": "Hyderabad"}},
        "offers": [
            {"lowPrice": "0", "highPrice": "0", "priceCurrency": "USD", "availability": "InStock"},
            {"lowPrice": "25", "highPrice": "100", "priceCurrency": "USD", "availability": "InStock"},
        ],
    }
    source = EventbriteSource({}, FakeHttp({}))
    event = source.normalize(data, url)
    assert event["price_status"] == "paid"
    assert event["price"] == 25.0
    assert event["currency"] == "USD"


def test_luma_mixed_free_and_paid_ticket_types_use_minimum_positive_price():
    entry = {
        "api_id": "evt-mixed",
        "start_at": "2027-01-16T04:30:00.000Z",
        "event": {
            "api_id": "evt-mixed",
            "name": "Mixed Luma Event",
            "start_at": "2027-01-16T04:30:00.000Z",
            "timezone": "Asia/Kolkata",
            "url": "mixed-luma",
            "location_type": "offline",
            "geo_address_info": {"city": "Hyderabad", "address": "T-Hub"},
        },
    }
    detail = {
        "event": entry["event"],
        "ticket_types": [
            {"type": "free", "cents": 0, "currency": "usd", "name": "Community"},
            {"type": "paid", "cents": 2500, "currency": "usd", "name": "General"},
        ],
    }
    event = LumaSource({}, FakeHttp({})).normalize_entry(entry, detail)
    assert event["price_status"] == "paid"
    assert event["price"] == 25.0
    assert event["currency"] == "USD"


def test_eventbrite_zero_to_priced_aggregate_offer_has_unknown_scalar_price():
    source = EventbriteSource({}, FakeHttp({}))
    event = source.normalize({
        "@type": "Event",
        "name": "Ranged Tickets Hyderabad",
        "startDate": "2027-01-20T10:00:00+05:30",
        "location": {"@type": "Place", "address": {"addressLocality": "Hyderabad"}},
        "offers": {"@type": "AggregateOffer", "lowPrice": "0.0", "highPrice": "50.0", "priceCurrency": "USD"},
    }, "https://www.eventbrite.com/e/ranged-tickets-123")
    assert event["price_status"] == "paid"
    assert event["price"] is None
    assert event["currency"] == "USD"


def test_iiit_adapter_extracts_explicit_event_date_time_and_venue():
    from src.sources.iiit import IIITHyderabadSource

    url = "https://www.iiit.ac.in/research-talk-example"
    listing = f'''<article class="post"><h2 class="entry-title"><a href="{url}">Research Talk Example</a></h2><p>IIIT Hyderabad is organising a research talk on 15 December 2027, 12 noon at D101, Himalaya D-Block. The topic is AI security.</p></article>'''
    detail = '''<html><h1>Research Talk Example</h1><div class="elementor-widget-theme-post-content">IIIT Hyderabad is organising a research talk on 15 December 2027, 12 noon at D101, Himalaya D-Block. The topic is AI security. <a href="https://example.com/register">Register here</a></div><script type="application/ld+json">{"@type":"BlogPosting","datePublished":"2027-12-01T10:00:00+05:30","image":{"url":"https://www.iiit.ac.in/image.jpg"}}</script></html>'''
    http = FakeHttp({
        "GET https://www.iiit.ac.in/category/events/": listing,
        "GET https://www.iiit.ac.in/research-talk-example": detail,
    })
    events = IIITHyderabadSource({"url": "https://www.iiit.ac.in/category/events/", "max_detail_pages": 1}, http).fetch()
    assert len(events) == 1
    event = events[0]
    assert event["start_at"].startswith("2027-12-15T12:00:00+05:30")
    assert event["venue"] == "D101"
    assert event["organizer"] == "IIIT Hyderabad"
    assert event["registration_url"] == "https://example.com/register"


def test_iiit_multiday_explicit_range_is_date_precision():
    from src.sources.iiit import parse_iiit_datetime

    start, end, precision, _venue = parse_iiit_datetime("The workshop runs from 7-11 December 2027 at IIIT Hyderabad.")
    assert start == "2027-12-07"
    assert end == "2027-12-11"
    assert precision == "date"


def eventbrite_react_listing(row: dict) -> str:
    payload = {"mutations": [], "queries": [{"state": {"data": {"data": {"events": {"results": [row]}}}}}]}
    return "<script>window.__REACT_QUERY_STATE__ = " + json.dumps(payload) + "\n</script>"


def test_eventbrite_embedded_search_rows_support_fallback_when_detail_unavailable():
    url = "https://www.eventbrite.com/e/embedded-python-hyderabad-tickets-987654"
    row = {
        "id": "987654",
        "eventbrite_event_id": "987654",
        "name": "Embedded Python Hyderabad",
        "summary": "Python programming event in Hyderabad",
        "start_date": "2027-02-10",
        "end_date": "2027-02-10",
        "start_time": "18:30",
        "end_time": "20:00",
        "timezone": "Asia/Kolkata",
        "url": url,
        "is_online_event": False,
        "tags": [{"display_name": "Technology"}],
        "primary_venue": {
            "name": "T-Hub",
            "address": {
                "address_1": "HITEC City",
                "city": "Hyderabad",
                "region": "TS",
                "country": "IN",
                "latitude": "17.44",
                "longitude": "78.38",
            },
        },
    }
    canonical = "https://eventbrite.com/e/embedded-python-hyderabad-tickets-987654"
    http = FakeHttp({
        "GET https://www.eventbrite.com/d/india--hyderabad/tech-events/": (405, "method not allowed"),
        "GET https://www.eventbrite.com/d/india--hyderabad/upcoming/": eventbrite_react_listing(row),
        "GET " + canonical: (405, "method not allowed"),
    })
    source = EventbriteSource({
        "pages": ["https://www.eventbrite.com/d/india--hyderabad/tech-events/"],
        "fallback_pages": ["https://www.eventbrite.com/d/india--hyderabad/upcoming/"],
        "max_pages": 1,
    }, http)
    events = source.fetch()
    assert len(events) == 1
    event = events[0]
    assert event["title"] == "Embedded Python Hyderabad"
    assert event["source_event_id"] == "987654"
    assert event["start_at"] == "2027-02-10T18:30:00+05:30"
    assert event["end_at"] == "2027-02-10T20:00:00+05:30"
    assert event["venue"] == "T-Hub"
    assert event["organizer"] is None
    assert event["price_status"] == "unknown"
    result = source.collect()
    assert result.health.details["fallback_used"] is True
    assert result.health.details["listing_fallback_events"] == 1
