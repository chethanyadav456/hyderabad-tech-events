from datetime import datetime, timezone

from src.lifecycle import reconcile_events, split_active_archive
from src.models import event_template
from src.storage import validate_events, write_events_csv, write_events_ics


def make_event(**overrides):
    base = dict(
        id="evt_life",
        title="Python Hyderabad Meetup",
        start_at="2027-01-10T04:30:00Z",
        end_at="2027-01-10T06:30:00Z",
        timezone="Asia/Kolkata",
        venue="T-Hub",
        format="in-person",
        registration_url="https://example.com/e",
        source_url="https://example.com/e",
        source="manual",
        source_event_id="x",
    )
    base.update(overrides)
    return event_template(**base)


def test_lifecycle_detects_new_rescheduled_and_cancelled():
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    existing = make_event()
    incoming = make_event(start_at="2027-01-11T04:30:00Z", end_at="2027-01-11T06:30:00Z")
    merged, changes, counts = reconcile_events([existing], [incoming], now)
    assert len(merged) == 1
    assert counts["updated"] == 1
    assert any(change.kind == "rescheduled" for change in changes)
    cancelled = dict(merged[0])
    cancelled["status"] = "cancelled"
    merged2, changes2, _ = reconcile_events(merged, [cancelled], now)
    assert any(change.kind == "cancelled" for change in changes2)


def test_archive_only_after_grace(tmp_path):
    now = datetime(2027, 1, 12, tzinfo=timezone.utc)
    event = make_event(start_at="2027-01-10T04:30:00Z", end_at="2027-01-10T06:30:00Z")
    active, archive, count = split_active_archive([event], [], now, archive_after_hours=24)
    assert count == 1
    assert not active
    assert len(archive) == 1
    valid, errors = validate_events(archive)
    assert errors == []
    write_events_csv(tmp_path / "events.csv", valid)
    write_events_ics(tmp_path / "events.ics", valid)
    assert "Python Hyderabad Meetup" in (tmp_path / "events.csv").read_text()
    assert "BEGIN:VCALENDAR" in (tmp_path / "events.ics").read_text()


def test_cancelled_event_archives_after_grace_period():
    cancelled = make_event()
    cancelled["status"] = "cancelled"
    cancelled["cancelled_at"] = "2027-01-01T00:00:00Z"
    active, archived, count = split_active_archive([], [], datetime(2027, 1, 3, tzinfo=timezone.utc), 24)
    assert count == 0
    active, archived, count = split_active_archive([cancelled], [], datetime(2027, 1, 3, tzinfo=timezone.utc), 24)
    assert active == []
    assert len(archived) == 1
    assert count == 1


def test_sparse_reschedule_drops_impossible_old_end():
    existing = make_event(start_at="2027-01-10T04:30:00Z", end_at="2027-01-10T06:30:00Z")
    incoming = make_event(start_at="2027-01-11T04:30:00Z", end_at=None)
    merged, _changes, _counts = reconcile_events([existing], [incoming], datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert merged[0]["start_at"] == "2027-01-11T04:30:00Z"
    assert merged[0]["end_at"] is None


def test_ics_omits_unknown_end_instead_of_fabricating_one(tmp_path):
    from src.storage import write_events_ics

    event = event_template(
        id="evt_no_end",
        title="No End Python Meetup",
        start_at="2027-01-10T04:30:00Z",
        timezone="Asia/Kolkata",
        format="in-person",
        registration_url="https://example.com/e",
        source_url="https://example.com/e",
        source="manual",
        source_event_id="x",
    )
    path = tmp_path / "events.ics"
    write_events_ics(path, [event])
    text = path.read_text(encoding="utf-8")
    assert "DTSTART:20270110T043000Z" in text
    assert "DTEND" not in text


def test_ics_uses_all_day_representation_for_date_precision(tmp_path):
    event = event_template(
        title="Date only hackathon",
        start_at="2027-01-21T18:30:00Z",
        end_at="2027-01-23T18:29:00Z",
        registration_url="https://example.com/event",
        source_url="https://example.com/event",
        source="manual",
        source_event_id="dateonly",
    )
    event["time_precision"] = "date"
    write_events_ics(tmp_path / "events.ics", [event])
    text = (tmp_path / "events.ics").read_text()
    assert "DTSTART;VALUE=DATE:20270122" in text
    assert "DTEND;VALUE=DATE:20270124" in text


def test_csv_export_neutralizes_spreadsheet_formulas(tmp_path):
    event = event_template(
        id="evt_csv_injection",
        title='=HYPERLINK("https://bad.example")',
        start_at="2027-01-01T10:00:00+05:30",
        registration_url="https://example.com/event",
        source_url="https://example.com/event",
        source="manual",
        source_event_id="csv-injection",
    )
    path = tmp_path / "events.csv"
    write_events_csv(path, [event])
    assert "'=HYPERLINK" in path.read_text(encoding="utf-8")


def test_csv_export_neutralizes_whitespace_prefixed_formulas(tmp_path):
    event = event_template(
        id="evt_csv_injection_space",
        title="  =SUM(1,2)",
        start_at="2027-01-01T10:00:00+05:30",
        registration_url="https://example.com/event",
        source_url="https://example.com/event",
        source="manual",
        source_event_id="csv-injection-space",
    )
    path = tmp_path / "events.csv"
    write_events_csv(path, [event])
    assert "'  =SUM" in path.read_text(encoding="utf-8")
