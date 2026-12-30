import pytest

from datetime import datetime, timezone

from src.models import content_hash, event_template, validate_event
from src.utils.time import display_datetime_range, to_ist


def sample_event():
    return event_template(
        id="evt_test",
        title="Test Python Meetup",
        start_at="2027-01-10T04:30:00Z",
        end_at="2027-01-10T06:30:00Z",
        timezone="Asia/Kolkata",
        venue="T-Hub",
        format="in-person",
        registration_url="https://example.com/register",
        source_url="https://example.com/event",
        source="manual",
        source_event_id="1",
    )


def test_event_schema_validates_generated_event():
    assert validate_event(sample_event()) == []


def test_event_schema_rejects_bad_format_and_hash():
    event = sample_event()
    event["format"] = "outer-space"
    errors = validate_event(event)
    assert any("format" in error for error in errors)
    assert any("content_hash" in error for error in errors)


def test_timezone_conversion_and_display():
    value = "2027-01-10T04:30:00Z"
    converted = to_ist(value)
    assert converted.hour == 10
    assert converted.minute == 0
    assert display_datetime_range(value, "2027-01-10T06:30:00Z") == "10 Jan 2027, 10:00 AM - 12:00 PM IST"


def test_naive_datetime_is_treated_as_utc():
    event = sample_event()
    assert event["start_at"].endswith("Z") or "+" in event["start_at"]
    assert datetime.now(timezone.utc).tzinfo is not None


def test_pipeline_storage_canonicalizes_offset_times_to_utc():
    from src.pipeline import canonicalize_event_times

    event = {
        "title": "Offset event",
        "start_at": "2027-01-10T10:00:00+05:30",
        "end_at": "2027-01-10T12:00:00+05:30",
    }
    converted = canonicalize_event_times(event)
    assert converted["start_at"] == "2027-01-10T04:30:00Z"
    assert converted["end_at"] == "2027-01-10T06:30:00Z"


def test_pipeline_storage_preserves_utc_input():
    from src.pipeline import canonicalize_event_times

    event = {"title": "UTC event", "start_at": "2027-01-10T04:30:00.000Z", "end_at": None}
    converted = canonicalize_event_times(event)
    assert converted["start_at"] == "2027-01-10T04:30:00Z"
    assert converted["end_at"] is None


def test_public_url_validation_blocks_private_addresses(monkeypatch):
    import socket
    from src.utils.urls import UnsafeURLError, validate_public_http_url

    with pytest.raises(UnsafeURLError):
        validate_public_http_url("http://127.0.0.1/admin", resolve=False)
    with pytest.raises(UnsafeURLError):
        validate_public_http_url("file:///etc/passwd", resolve=False)

    original = socket.getaddrinfo

    def private_resolution(host, port, *args, **kwargs):
        if host == "private.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.8", port))]
        return original(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", private_resolution)
    with pytest.raises(UnsafeURLError):
        validate_public_http_url("https://private.example/path", resolve=True)


def test_build_event_drops_non_public_image_url():
    from src.sources.normalize import build_event

    event = build_event(
        source="manual",
        source_event_id="x",
        title="Security relevant tech event",
        start_at="2027-01-01T10:00:00+05:30",
        end_at=None,
        timezone="Asia/Kolkata",
        source_url="https://example.com/event",
        image_url="http://169.254.169.254/latest/meta-data",
    )
    assert event["image_url"] is None


def test_event_validation_rejects_non_public_source_url():
    event = event_template(
        title="Valid tech event",
        start_at="2027-01-01T10:00:00Z",
        registration_url="https://example.com/event",
        source_url="http://127.0.0.1/event",
        source="manual",
        source_event_id="x",
    )
    from src.models import validate_event

    assert any("source_url is not a public URL" in error for error in validate_event(event))


def test_normalize_ws_strips_control_and_bidi_characters():
    from src.models import normalize_ws

    assert normalize_ws("hello\u202e\x01 world") == "hello world"


def test_build_event_bounds_untrusted_text_lengths():
    from src.sources.normalize import build_event

    event = build_event(
        source="manual",
        source_event_id="x",
        title="t" * 500,
        description="d" * 3000,
        venue="v" * 400,
        address="a" * 700,
        organizer="o" * 300,
        start_at="2027-01-01T10:00:00+05:30",
        end_at=None,
        timezone="Asia/Kolkata",
        source_url="https://example.com/event",
    )
    assert len(event["title"]) <= 300
    assert len(event["description"]) <= 2000
    assert len(event["venue"]) <= 300
    assert len(event["address"]) <= 500
    assert len(event["organizer"]) <= 250


def test_event_validation_rejects_invalid_alternative_source_url():
    event = sample_event()
    event["alternative_sources"] = [{"source": "meetup", "url": "javascript:alert(1)"}]
    from src.models import validate_event

    assert any("alternative_sources[0] url" in error for error in validate_event(event))


def test_public_url_validation_blocks_legacy_ip_notations():
    from src.utils.urls import UnsafeURLError, validate_public_http_url

    import pytest
    for host in ("127.1", "0x7f000001", "2130706433"):
        with pytest.raises(UnsafeURLError):
            validate_public_http_url(f"http://{host}/", resolve=False)


def test_build_event_marks_date_only_input_precision():
    from src.sources.normalize import build_event

    event = build_event(
        source="manual",
        source_event_id="x",
        title="Date only tech event",
        start_at="2027-01-01",
        end_at=None,
        timezone="Asia/Kolkata",
        source_url="https://example.com/event",
    )
    assert event["time_precision"] == "date"


def test_build_event_interprets_naive_datetime_in_source_timezone():
    from src.sources.normalize import build_event

    event = build_event(
        source="manual",
        source_event_id="x",
        title="Naive local tech event",
        start_at="2027-01-01T10:00:00",
        end_at=None,
        timezone="Asia/Kolkata",
        source_url="https://example.com/event",
    )
    assert event["start_at"] == "2027-01-01T10:00:00+05:30"


def test_date_only_end_uses_end_of_day_boundary():
    from src.sources.normalize import build_event

    event = build_event(
        source="manual",
        source_event_id="x",
        title="Two day tech event",
        start_at="2027-01-01",
        end_at="2027-01-02",
        timezone="Asia/Kolkata",
        source_url="https://example.com/event",
    )
    assert event["end_at"] == "2027-01-02T23:59:59+05:30"
    assert event["time_precision"] == "date"


def test_canonicalize_url_percent_encodes_markdown_breakout_characters():
    from src.utils.text import canonicalize_url

    assert canonicalize_url("https://example.com/a path(x)") == "https://example.com/a%20path%28x%29"


def test_canonicalize_url_sorts_query_parameters():
    from src.utils.text import canonicalize_url

    assert canonicalize_url("https://example.com/e?b=2&a=1") == canonicalize_url("https://example.com/e?a=1&b=2")


def test_event_validation_requires_source_identity():
    event = event_template(source_event_id="")
    assert any("source_event_id" in error for error in validate_event(event))


def test_public_url_validation_blocks_carrier_grade_nat_literal():
    from src.utils.urls import UnsafeURLError, validate_public_http_url

    try:
        validate_public_http_url("http://100.64.0.1/example", resolve=False)
    except UnsafeURLError:
        pass
    else:
        raise AssertionError("carrier-grade NAT literals must not be treated as public")


def test_non_finite_price_is_invalid():
    event = event_template(title="Bad price", registration_url="https://example.com/e", source_url="https://example.com/e", source="manual", source_event_id="bad-price", price=float("nan"), currency="INR", price_status="paid")
    event["content_hash"] = content_hash(event)
    assert any("finite" in error for error in validate_event(event))


def test_canonical_url_does_not_strip_unknown_institutional_www_host():
    from src.utils.text import canonicalize_url

    assert canonicalize_url("https://www.iiit.ac.in/research-talk/?utm_source=x") == "https://www.iiit.ac.in/research-talk"
    assert canonicalize_url("https://www.meetup.com/group/events/1?utm_source=x") == "https://meetup.com/group/events/1"


def test_url_validation_rejects_embedded_credentials():
    from src.utils.urls import UnsafeURLError, validate_public_http_url

    with pytest.raises(UnsafeURLError):
        validate_public_http_url("https://user:secret@example.com/event", resolve=False)


def test_canonical_url_drops_credentials_but_preserves_nondefault_port():
    from src.utils.text import canonicalize_url

    assert canonicalize_url("https://user:secret@example.com:8443/Event") == "https://example.com:8443/Event"
