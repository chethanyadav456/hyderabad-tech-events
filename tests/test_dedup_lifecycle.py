from src.dedup import merge_update
from src.models import event_template


def test_explicit_online_refresh_removes_stale_physical_venue():
    base = event_template(
        id="evt_online",
        title="Online AI Hyderabad",
        start_at="2027-01-01T04:30:00Z",
        end_at="2027-01-01T06:30:00Z",
        timezone="Asia/Kolkata",
        venue="Physical Library",
        address="Physical Address",
        format="in-person",
        registration_url="https://example.com/e",
        source_url="https://example.com/e",
        source="meetup",
        source_event_id="1",
    )
    incoming = dict(base)
    incoming.update({"format": "online", "venue": None, "address": None, "source_listed_venue": "Physical Library"})
    merged = merge_update(base, incoming)
    assert merged["venue"] is None
    assert merged["address"] is None
    assert merged["source_listed_venue"] == "Physical Library"


def test_cancelled_transition_records_cancellation_time():
    from datetime import datetime, timezone
    from src.lifecycle import reconcile_events

    existing = event_template(
        id="evt_cancel", title="Cancellation test", start_at="2027-01-01T10:00:00+05:30",
        source="manual", source_event_id="cancel", registration_url="https://example.com/e", source_url="https://example.com/e",
    )
    incoming = dict(existing, status="cancelled")
    merged, changes, _stats = reconcile_events([existing], [incoming], now=datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert merged[0]["cancelled_at"] == "2026-12-01T00:00:00Z"
    assert any(change.kind == "cancelled" for change in changes)


def test_same_platform_refresh_can_clear_stale_end_time():
    from src.dedup import merge_update

    existing = event_template(
        id="evt_end", title="End time test", start_at="2027-01-01T10:00:00+05:30",
        end_at="2027-01-01T23:59:00+05:30", source="unstop", source_event_id="u1",
        registration_url="https://example.com/e", source_url="https://example.com/e",
    )
    incoming = dict(existing, end_at=None, end_at_availability="not_published")
    merged = merge_update(existing, incoming)
    assert merged["end_at"] is None


def test_end_time_removal_is_update_not_reschedule():
    from src.lifecycle import detect_update_changes

    previous = event_template(
        id="evt_end_change", title="End change", start_at="2027-01-01T10:00:00+05:30",
        end_at="2027-01-01T12:00:00+05:30", source="manual", source_event_id="end-change",
        registration_url="https://example.com/e", source_url="https://example.com/e",
    )
    current = dict(previous, end_at=None)
    kinds = [change.kind for change in detect_update_changes(previous, current)]
    assert kinds == ["updated"]


def test_sparse_refresh_does_not_erase_cancellation():
    from src.dedup import merge_update

    existing = event_template(
        id="evt_cancel_keep", title="Cancellation persistence", start_at="2027-01-01T10:00:00+05:30",
        status="cancelled", source="meetup", source_event_id="m1",
        registration_url="https://example.com/e", source_url="https://example.com/e",
    )
    incoming = dict(existing, status="upcoming")
    incoming.pop("cancelled_at", None)
    assert merge_update(existing, incoming)["status"] == "cancelled"


def test_same_platform_end_removal_refreshes_verification_timestamp():
    from src.dedup import merge_update

    existing = event_template(
        id="evt_verify_end", title="Verification timing", start_at="2027-01-01T10:00:00+05:30",
        end_at="2027-01-01T12:00:00+05:30", source="unstop", source_event_id="verify-end",
        registration_url="https://example.com/e", source_url="https://example.com/e",
        first_discovered_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z", last_verified_at="2026-01-01T00:00:00Z",
    )
    incoming = dict(existing, end_at=None, end_at_availability="not_published", updated_at="2026-06-01T00:00:00Z", last_verified_at="2026-06-01T00:00:00Z")
    merged = merge_update(existing, incoming)
    assert merged["last_verified_at"] == "2026-06-01T00:00:00Z"
    assert merged["updated_at"] == "2026-06-01T00:00:00Z"


def test_sparse_same_platform_refresh_retains_existing_end_time():
    from src.dedup import merge_update

    existing = event_template(
        id="evt_sparse_end", title="Sparse end retention", start_at="2027-01-01T10:00:00+05:30",
        end_at="2027-01-01T12:00:00+05:30", source="meetup", source_event_id="sparse-end",
        registration_url="https://example.com/e", source_url="https://example.com/e",
    )
    incoming = dict(existing, end_at=None)
    assert merge_update(existing, incoming)["end_at"] == existing["end_at"]


def test_same_platform_refresh_replaces_derived_source_tag_pollution():
    from src.dedup import merge_update

    existing = event_template(
        id="evt_tags", title="Tag cleanup", start_at="2027-01-01T10:00:00+05:30",
        source="meetup", source_event_id="tag-cleanup", registration_url="https://example.com/e",
        source_url="https://example.com/e", tags=["networking"], source_tags=["networking"],
    )
    incoming = dict(existing, tags=[], source_tags=[])
    merged = merge_update(existing, incoming)
    assert merged["source_tags"] == []


def test_same_platform_refresh_can_clear_stale_numeric_price():
    existing = event_template(
        id="evt_price_clear", title="Paid becoming free", start_at="2027-01-01T10:00:00+05:30",
        end_at="2027-01-01T12:00:00+05:30", source="eventbrite", source_event_id="price-clear",
        registration_url="https://example.com/e", source_url="https://example.com/e",
        price=100.0, currency="INR", price_status="paid",
    )
    incoming = dict(existing, price=None, currency="INR", price_status="free", updated_at="2027-01-02T00:00:00Z", last_verified_at="2027-01-02T00:00:00Z")
    merged = merge_update(existing, incoming)
    assert merged["price_status"] == "free"
    assert merged["price"] is None


def test_same_platform_unchanged_refresh_still_updates_verification_timestamp():
    from src.dedup import merge_update

    existing = event_template(
        id="evt_verify_repeat", title="Repeated verification", start_at="2027-01-01T10:00:00+05:30",
        end_at="2027-01-01T12:00:00+05:30", source="meetup", source_event_id="verify-repeat",
        registration_url="https://example.com/e", source_url="https://example.com/e",
        first_discovered_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z", last_verified_at="2026-01-01T00:00:00Z",
    )
    incoming = dict(existing, updated_at="2026-06-01T00:00:00Z", last_verified_at="2026-06-01T00:00:00Z")
    merged = merge_update(existing, incoming)
    assert merged["last_verified_at"] == "2026-06-01T00:00:00Z"
    assert merged["updated_at"] == existing["updated_at"]
