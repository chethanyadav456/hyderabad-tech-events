import os
from datetime import datetime, timezone

from src.http import HttpResponse
from src.lifecycle import reconcile_events
from src.models import event_template
from src.pipeline import filter_and_prepare, prepare_event
from src.sources.base import BaseSource


class FailingSource(BaseSource):
    name = "failing"

    def fetch(self):
        raise RuntimeError("network unavailable")


def test_source_failure_isolated():
    result = FailingSource({}, None).collect()
    assert not result.health.ok
    assert result.events == []
    assert "network unavailable" in result.health.errors[0]


def test_missing_source_does_not_cancel_existing_event():
    existing = event_template(
        id="evt_keep",
        title="Python Hyderabad",
        start_at="2027-01-10T04:30:00Z",
        end_at="2027-01-10T06:30:00Z",
        timezone="Asia/Kolkata",
        venue="T-Hub",
        format="in-person",
        registration_url="https://example.com/e",
        source_url="https://example.com/e",
        source="manual",
        source_event_id="1",
    )
    merged, changes, counts = reconcile_events([existing], [], datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert len(merged) == 1
    assert merged[0]["status"] != "cancelled"
    assert counts["new"] == 0


def test_filter_and_prepare_quarantines_bad_records(base_config):
    bad = {"title": "broken", "start_at": "not a date", "format": "in-person"}
    accepted, rejected = filter_and_prepare([bad], base_config, datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert accepted == []
    assert rejected


def test_invalid_stored_record_is_quarantined_not_silent():
    from src.pipeline import split_valid_quarantine

    valid = event_template(
        id="evt_valid",
        title="Python Hyderabad",
        start_at="2027-01-10T04:30:00Z",
        timezone="Asia/Kolkata",
        format="in-person",
        registration_url="https://example.com/e",
        source_url="https://example.com/e",
        source="manual",
        source_event_id="1",
    )
    invalid = dict(valid)
    invalid["id"] = "evt_invalid"
    invalid["end_at"] = "2027-01-09T04:30:00Z"
    invalid["content_hash"] = "wrong"
    errors = []
    valid_rows, quarantined = split_valid_quarantine([valid, invalid], errors, "events.json")
    assert len(valid_rows) == 1
    assert len(quarantined) == 1
    assert errors


def test_explicit_online_text_corrects_bad_platform_location_metadata():
    from src.pipeline import correct_explicit_online_format

    event = {
        "title": "Founders Networking (Online)",
        "description": "Format: Online - Zoom. Meet other founders.",
        "format": "in-person",
        "venue": "Hyderabad",
        "address": "Hyderabad",
    }
    corrected = correct_explicit_online_format(event)
    assert corrected["format"] == "online"
    assert corrected["venue"] is None
    assert corrected["source_listed_venue"] == "Hyderabad"

    hybrid = dict(event, description="Online stream plus in-person seating", title="Founders Meetup")
    assert correct_explicit_online_format(hybrid)["format"] == "in-person"


def test_http_client_honors_host_specific_rate_limit(monkeypatch):
    from src.http import HttpClient

    client = HttpClient(min_interval=0.1, per_host_intervals={"Example.COM": 2.0}, use_cache=False)
    sleeps = []
    monkeypatch.setattr("time.sleep", sleeps.append)
    now = {"value": 100.0}
    monkeypatch.setattr("time.monotonic", lambda: now["value"])
    client._pace("https://example.com/one")
    first = client.last_request_by_host["example.com"]
    now["value"] = first + 1.5
    client._pace("https://example.com/two")
    assert sleeps == [0.5]


def test_http_cache_is_bounded_by_age_and_count(tmp_path):
    import time

    cache = tmp_path / "cache"
    cache.mkdir()
    old_body = cache / "old.body"
    old_meta = cache / "old.meta.json"
    old_body.write_text("old")
    old_meta.write_text("{}")
    old = time.time() - 4 * 86400
    os.utime(old_body, (old, old))
    for index in range(5):
        (cache / f"new{index}.body").write_text("new")
        (cache / f"new{index}.meta.json").write_text("{}")

    from src.http import HttpClient

    HttpClient(cache_dir=cache, cache_max_entries=3, cache_max_age_hours=72)
    assert not old_body.exists()
    assert len(list(cache.glob("*.body"))) == 3


def test_http_cache_skips_oversized_responses(tmp_path):
    from src.http import HttpClient

    client = HttpClient(cache_dir=tmp_path / "cache", cache_max_response_bytes=10)
    key = client._cache_key("GET", "https://example.com", None)
    client._write_cache(key, HttpResponse("https://example.com", 200, {}, "x" * 20))
    assert not list((tmp_path / "cache").glob("*.body"))


def test_invalid_existing_json_fails_closed(tmp_path):
    from src.storage import load_events

    path = tmp_path / "events.json"
    path.write_text("{invalid", encoding="utf-8")
    try:
        load_events(path)
    except RuntimeError as exc:
        assert "invalid JSON" in str(exc)
    else:
        raise AssertionError("corrupt existing data must not be treated as empty")


def test_http_retry_after_header_extends_backoff(monkeypatch):
    from src.http import HttpClient

    client = HttpClient(use_cache=False)
    response = type("Response", (), {"headers": {"Retry-After": "5"}})()
    monkeypatch.setattr("time.time", lambda: 1000.0)
    assert client.retry_after_seconds(response) == 5.0
    response.headers["Retry-After"] = "0"
    assert client.retry_after_seconds(response) == 0.0


def test_config_validation_rejects_wrong_types(tmp_path):
    from src.config import ConfigError, load_config

    path = tmp_path / "bad.yml"
    path.write_text("location:\n  latitude: nope\n", encoding="utf-8")
    try:
        load_config(path)
    except ConfigError as exc:
        assert "latitude" in str(exc)
    else:
        raise AssertionError("invalid config type must fail fast")


def test_prepare_event_separates_source_tags_from_derived_tags(base_config):
    event = {
        "title": "Python Hyderabad Meetup",
        "description": "Python programming",
        "tags": ["community"],
    }
    prepared = prepare_event(event, base_config)
    assert prepared["source_tags"] == ["community"]
    assert "python" in prepared["tags"]

    base_config["categories"]["Software Engineering"] = []
    base_config["filtering"]["tech_keywords"]["software"] = ["developer"]
    reprepared = prepare_event(prepared, base_config)
    assert reprepared["source_tags"] == ["community"]
    assert "python" not in reprepared["tags"]


def test_meaningful_diff_normalizers_ignore_volatile_values():
    from scripts.meaningful_diff import event_data_without_verification, normalize_readme, persistent_state

    assert normalize_readme(b"Last updated: 2027-01-01 00:00:00 UTC\n") == normalize_readme(b"Last updated: 2028-01-01 00:00:00 UTC\n")
    left = persistent_state(b'{"notifications":{"sent":{"a":{}}},"metrics":{"total_runs":1},"discovered_meetup_groups":[]}')
    right = persistent_state(b'{"notifications":{"sent":{"a":{}}},"metrics":{"total_runs":2},"discovered_meetup_groups":[]}')
    assert left == right
    old_events = event_data_without_verification(b'[{"id":"e1","last_verified_at":"2027-01-01T00:00:00Z"}]')
    new_events = event_data_without_verification(b'[{"id":"e1","last_verified_at":"2027-01-02T00:00:00Z"}]')
    assert old_events == new_events


def test_prepare_event_normalizes_derived_tags_without_changing_source_tag_case(base_config):
    from src.pipeline import prepare_event

    prepared = prepare_event({
        **event_template(),
        "description": "A python developer event",
        "tags": ["Open Source", "open source"],
    }, base_config)
    assert "Open Source" in prepared["source_tags"]
    assert len(prepared["source_tags"]) == 1
    assert "open source" in prepared["tags"]
    assert "Open Source" not in prepared["tags"]


def test_http_cache_falls_back_after_client_error(tmp_path):
    from src.http import HttpClient

    client = HttpClient(cache_dir=tmp_path, min_interval=0, max_retries=0, use_cache=True)
    key = client._cache_key("GET", "https://example.com/events", None, None)
    body, meta = client._cache_paths(key)
    body.write_text("cached body", encoding="utf-8")
    meta.write_text('{"url":"https://example.com/events","status_code":200,"headers":{}}', encoding="utf-8")

    class FakeResponse:
        status_code = 404
        headers = {}
        text = "missing"
        url = "https://example.com/events"

    original = client.session
    original.request = lambda *args, **kwargs: FakeResponse()
    response = client.get("https://example.com/events")
    assert response.text == "cached body"
    assert response.from_cache


def test_non_list_event_json_fails_closed(tmp_path):
    from src.storage import load_events

    path = tmp_path / "events.json"
    path.write_text('{"unexpected": true}', encoding="utf-8")
    try:
        load_events(path)
    except RuntimeError as exc:
        assert "expected a JSON array" in str(exc)
    else:
        raise AssertionError("non-list event data should fail closed")


def test_explicit_online_mode_corrects_misleading_platform_location(base_config):
    prepared = prepare_event({
        **event_template(title="Gen AI Testing Training", description="Join us in online mode for generative AI testing."),
        "format": "in-person",
        "venue": "Training Institute",
        "address": "Hyderabad",
    }, base_config)
    assert prepared["format"] == "online"
    assert prepared["venue"] is None
    assert prepared["source_listed_venue"] == "Training Institute"


def test_manual_source_can_be_disabled_explicitly(base_config):
    from src.pipeline import enabled_source_names

    base_config["sources"] = {"manual": {"enabled": False}, "luma": {"enabled": False}}
    assert "manual" not in enabled_source_names(base_config)
    base_config["sources"]["manual"]["enabled"] = True
    assert "manual" in enabled_source_names(base_config)
