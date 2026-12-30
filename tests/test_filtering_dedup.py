from datetime import datetime, timezone

from src.dedup import deduplicate_events, is_duplicate
from src.filters.classifier import accept_event, categorize_event, has_hyderabad_location, is_tech_relevant
from src.models import event_template
from src.pipeline import prepare_event


def make_event(**overrides):
    base = dict(
        id="evt_a",
        title="Apache Iceberg Meetup HYD",
        description="Data engineering and open source in Hyderabad",
        start_at="2027-01-16T04:30:00Z",
        end_at="2027-01-16T10:30:00Z",
        timezone="Asia/Kolkata",
        venue="Microsoft India",
        address="Gachibowli, Hyderabad",
        format="in-person",
        organizer="Apache Iceberg Meetups India",
        registration_url="https://luma.com/olake-iceberg-hyd",
        source_url="https://luma.com/olake-iceberg-hyd",
        source="luma",
        source_event_id="luma1",
    )
    base.update(overrides)
    return event_template(**base)


def test_cross_platform_url_and_fuzzy_deduplication(base_config):
    luma = make_event()
    meetup = make_event(
        id="evt_b",
        source="meetup",
        source_event_id="317834656",
        source_url="https://meetup.com/apache-iceberg-meetups-india/events/317834656/",
        registration_url="https://meetup.com/apache-iceberg-meetups-india/events/317834656/",
        alternative_sources=[{"source": "luma", "url": "https://luma.com/olake-iceberg-hyd", "source_event_id": "", "kind": "reference"}],
    )
    assert is_duplicate(luma, meetup)
    merged, removed = deduplicate_events([luma, meetup])
    assert removed == 1
    assert len(merged) == 1
    assert merged[0]["alternative_sources"]
    assert any(item["source"] == "meetup" for item in merged[0]["alternative_sources"])


def test_filter_accepts_hyderabad_tech_and_rejects_noise(base_config):
    event = make_event()
    category, tags = categorize_event(event, base_config)
    assert category in {"Data Science", "General Tech", "Open Source"}
    ok, reasons = accept_event(event, base_config, datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert ok, reasons
    noise = make_event(title="Morning Yoga and Marathon", description="Wellness yoga marathon", category="General Tech")
    ok, reasons = accept_event(noise, base_config, datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert not ok
    assert any("excluded" in reason for reason in reasons)


def test_online_requires_hyderabad_connection(base_config):
    event = make_event(format="online", venue="Online", address="Online", title="Python workshop", description="Python programming")
    ok, _ = accept_event(event, base_config, datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert not ok
    event["description"] = "Python programming with the Hyderabad community"
    ok, _ = accept_event(event, base_config, datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert ok


def test_central_fallback_coordinates_do_not_override_non_hyderabad_venue(base_config):
    event = make_event(
        venue="Ran Vijay Smarak Mahavidyalayaindi",
        address="Sector 12/D",
        latitude=17.4,
        longitude=78.48,
        venue_city="Bokaro",
    )
    assert not has_hyderabad_location(event, base_config)
    event_without_city = dict(event)
    event_without_city.pop("venue_city", None)
    assert not has_hyderabad_location(event_without_city, base_config)


def test_crossposted_prefix_duplicate_merges():
    left = make_event(
        title="AI Marketing Circle - 4th Edition",
        organizer="Digital Marketing Events",
        venue="CloudMellow",
        source="meetup",
        source_event_id="1",
        source_url="https://meetup.com/one/events/1",
        registration_url="https://meetup.com/one/events/1",
    )
    right = make_event(
        title="AI Marketing Circle | Peer Learning Meetup",
        organizer="eCommerce Startups and Marketers Gigs",
        venue="CloudMellow",
        source="meetup",
        source_event_id="2",
        source_url="https://meetup.com/two/events/2",
        registration_url="https://meetup.com/two/events/2",
    )
    rows, removed = deduplicate_events([left, right])
    assert removed == 1
    assert len(rows) == 1
    assert rows[0]["alternative_sources"]


def test_loose_source_tags_do_not_determine_category(base_config):
    event = make_event(
        title="Find a Cofounder, Help or Join a Tech Startup",
        description="Startup founder networking online",
        tags=["hackathon", "ux"],
    )
    category, tags = categorize_event(event, base_config)
    assert category != "Hackathon"
    assert "hackathon" in tags


def test_hackathon_type_takes_precedence_over_topic_keywords(base_config):
    event = make_event(
        title="Hyderabad AI Hackathon",
        description="AI machine learning LLM hackathon",
        tags=[],
    )
    category, _tags = categorize_event(event, base_config)
    assert category == "Hackathon"


def test_camel_case_noise_is_excluded(base_config):
    base_config["filtering"]["exclude_keywords"].append("entrance test")
    event = make_event(
        title="NUS Master of Technology(MTech):Preview, EntranceTest & Interview:HYDERABAD",
        description="Degree admissions interview",
    )
    ok, reasons = accept_event(event, base_config, datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert not ok
    assert any("entrance test" in reason for reason in reasons)


def test_lisbon_does_not_match_isb_location_keyword(base_config):
    from src.filters.classifier import accept_event, has_hyderabad_connection

    event = {
        "title": "Super Intelligence Creators Circle Lisbon (Online)",
        "description": "AI creators from Lisbon join this online sync-up.",
        "format": "online",
        "start_at": "2027-01-07T17:00:00Z",
        "end_at": "2027-01-07T17:30:00Z",
        "latitude": 38.7064,
        "longitude": -9.1778,
    }
    assert not has_hyderabad_connection(event, base_config)
    accepted, reasons = accept_event(event, base_config)
    assert not accepted
    assert "online event without Hyderabad community connection" in reasons


def test_telangana_alone_does_not_prove_physical_hyderabad_location(base_config):
    event = {
        "title": "IT and software discussions",
        "description": "software engineering community discussion",
        "organizer": "Telugu Technology Group Telangana Andhra Pradesh",
        "venue": None,
        "address": None,
        "format": "in-person",
    }
    assert not has_hyderabad_location(event, base_config)

    warangal = dict(event, venue="Warangal Innovation Centre", address="Warangal, Telangana")
    assert not has_hyderabad_location(warangal, base_config)


def test_structured_tags_support_metadata_relevance(base_config):
    event = make_event(
        title="Community Kickoff",
        description="Join us for the first session.",
        tags=["Machine Learning"],
    )
    relevant, matches, reasons = is_tech_relevant(event, base_config)
    assert relevant
    assert "machine learning" in matches


def test_shared_community_reference_does_not_merge_unrelated_events():
    first = make_event(
        id="one",
        title="Python Workshop January",
        source_url="https://luma.com/event-one",
        registration_url="https://luma.com/event-one",
        alternative_sources=[{"source": "luma", "url": "https://luma.com/community-calendar", "source_event_id": "", "kind": "reference"}],
    )
    second = make_event(
        id="two",
        title="Cloud Security Panel",
        start_at="2027-02-16T05:30:00Z",
        source_url="https://luma.com/event-two",
        registration_url="https://luma.com/event-two",
        source_event_id="luma2",
        alternative_sources=[{"source": "luma", "url": "https://luma.com/community-calendar", "source_event_id": "", "kind": "reference"}],
    )
    assert not is_duplicate(first, second)


def test_reference_to_other_primary_event_url_still_merges():
    reference = make_event(
        id="ref",
        source="meetup",
        source_event_id="m1",
        source_url="https://meetup.com/group/events/1",
        registration_url="https://meetup.com/group/events/1",
        alternative_sources=[{"source": "luma", "url": "https://luma.com/event-one", "source_event_id": "", "kind": "reference"}],
    )
    primary = make_event(
        id="primary",
        source_url="https://luma.com/event-one",
        registration_url="https://luma.com/event-one",
    )
    assert is_duplicate(reference, primary)


def test_leadership_development_tag_is_not_software_relevance(base_config):
    event = event_template(
        title="Hyderabad Orators Meetup",
        start_at="2027-01-03T10:30:00+05:30",
        end_at="2027-01-03T13:30:00+05:30",
        description="Public speaking, communication skills, and leadership development for professionals.",
        venue="Madhapur",
        address="Madhapur, Hyderabad",
        format="in-person",
        registration_url="https://example.com/orators",
        source_url="https://example.com/orators",
        tags=["Communication Skills", "Leadership Development", "Public Speaking"],
    )
    prepared = prepare_event(event, base_config)
    accepted, reasons = accept_event(prepared, base_config)
    assert not accepted
    assert "no technology or startup keyword match" in reasons


def test_general_technology_expo_is_relevant_without_generic_development(base_config):
    event = event_template(
        title="Leaf Tech Expo",
        start_at="2027-04-02T10:00:00+05:30",
        end_at="2027-04-02T18:00:00+05:30",
        description="A meeting point between international technologies and local markets.",
        venue="HITEX Exhibition Center",
        address="HITEC City, Hyderabad",
        format="in-person",
        registration_url="https://example.com/expo",
        source_url="https://example.com/expo",
    )
    prepared = prepare_event(event, base_config)
    accepted, _reasons = accept_event(prepared, base_config)
    assert accepted


def test_industry_trade_expos_are_not_general_tech_events(base_config):
    base_config = dict(base_config)
    base_config["filtering"] = dict(base_config["filtering"])
    base_config["filtering"]["exclude_keywords"] = list(base_config["filtering"].get("exclude_keywords") or []) + ["construction exhibition", "water industry"]
    for title, description in [
        ("CONSTRO Construction Exhibition", "latest construction trends and tech"),
        ("EAW Global Aqua Expo", "connecting the water industry with global technology"),
    ]:
        event = event_template(
            title=title,
            start_at="2027-04-02T10:00:00+05:30",
            end_at="2027-04-02T18:00:00+05:30",
            description=description,
            venue="HITEX",
            address="HITEC City, Hyderabad",
            format="in-person",
            registration_url="https://example.com/expo",
            source_url="https://example.com/expo",
        )
        prepared = prepare_event(event, base_config)
        accepted, reasons = accept_event(prepared, base_config)
        assert not accepted
        assert any(reason.startswith("excluded keyword") for reason in reasons)


def test_platform_topics_can_drive_category_when_description_is_sparse(base_config):
    event = event_template(
        title="Community Meetup",
        start_at="2027-01-01T10:00:00+05:30",
        end_at="2027-01-01T12:00:00+05:30",
        venue="T-Hub",
        registration_url="https://example.com/event",
        source_url="https://example.com/event",
    )
    event["source_tags"] = ["Machine Learning"]
    category, tags = categorize_event(event, base_config)
    assert category == "AI/ML"
    assert "machine learning" in tags


def test_commercial_training_advertiser_metadata_is_excluded(base_config):
    base_config["filtering"]["exclude_keywords"].append("quality thought")
    event = make_event(
        title="Free Data Science Demo | Unlock Your Future in AI",
        description="Explore Python, machine learning, and deep learning. Register now.",
        organizer="Quality Thought",
        venue="Quality Thought",
    )
    prepared = prepare_event(event, base_config)
    accepted, reasons = accept_event(prepared, base_config)
    assert not accepted
    assert any(reason.startswith("excluded keyword") for reason in reasons)
