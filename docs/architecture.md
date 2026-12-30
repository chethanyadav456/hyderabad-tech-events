# Architecture

## Overview

The repository is a file-backed event aggregation pipeline. GitHub Actions runs the pipeline every three hours, writes machine-readable event data, regenerates the README, persists notification state, and commits only meaningful changes.

The main flow is:

1. Discover events from independent source adapters.
2. Normalize each source into one event schema.
3. Canonicalize all event times to UTC for storage.
4. Filter expired, irrelevant, non-Hyderabad, spam, and low-quality records.
5. Deduplicate events within the current crawl and against stored events.
6. Merge new, changed, rescheduled, cancelled, and recurring records.
7. Split active records from completed archived records.
8. Write JSON, CSV, and iCalendar outputs atomically.
9. Regenerate the generated section of `README.md`.
10. Send Telegram notifications, reminders, or digests when configured.
11. Update source health, metrics, and persistent state.

A failure in one source is isolated in that adapter. Other sources still complete, and existing valid data is not replaced with an empty result.

## Repository layout

```text
├── config/sources.yml              # Source, filter, notification, and pipeline settings
├── data/                           # Generated and manually curated data
├── docs/                           # Architecture and operations documentation
├── scripts/                        # Migration, compatibility, and CI helper scripts
├── src/
│   ├── cli.py                      # Command line entry point
│   ├── pipeline.py                 # Aggregation orchestration
│   ├── models.py                   # Unified schema and validation
│   ├── dedup.py                    # Cross-platform deduplication and merging
│   ├── lifecycle.py                # Event update and lifecycle detection
│   ├── storage.py                  # Atomic file output
│   ├── http.py                     # Timeouts, retries, caching, SSRF validation
│   ├── filters/classifier.py       # Keyword, location, spam, and format filtering
│   ├── generators/readme.py        # README generated section
│   ├── generators/summary.py       # GitHub Actions job summaries
│   ├── notifications/telegram.py   # Telegram client and notification state
│   ├── sources/                    # Independent source adapters
│   └── utils/                      # Time, text, and URL helpers
└── tests/                          # Fixture tests and optional live tests
```

## Source adapter contract

Every source adapter inherits `BaseSource` and implements `fetch()`. `fetch()` returns normalized event dictionaries. `BaseSource.collect()` catches adapter exceptions and returns a `SourceResult` containing:

- Source name
- Normalized events
- Success or failure health
- Error messages
- Runtime discovery details

Adapters are configured independently under `sources:` in `config/sources.yml`. Adding or disabling one source does not require changes to the core pipeline.

## Unified event schema

Stored events contain these core fields:

| Field | Meaning |
| --- | --- |
| `id` | Stable internal event identifier |
| `title` | Cleaned event title |
| `description` | Sanitized plain-text description |
| `start_at` | Canonical UTC ISO 8601 start time |
| `end_at` | Canonical UTC ISO 8601 end time when known |
| `timezone` | Source-declared or assumed event timezone |
| `venue` | Venue name when known |
| `address` | Full or partial street address when known |
| `format` | `in-person`, `hybrid`, or `online` |
| `organizer` | Organizer, group, institution, or community |
| `category` | Best matching configured category |
| `tags` | Source topics and matched keyword tags |
| `registration_url` | Canonical registration or event URL |
| `source_url` | Canonical original source URL |
| `source` | Primary source platform |
| `source_event_id` | Platform-specific event identifier |
| `alternative_sources` | Other platform URLs or references for the same event |
| `price` | Numeric price when reliably exposed |
| `currency` | ISO currency code when reliably exposed |
| `price_status` | `free`, `paid`, or `unknown` |
| `registration_status` | `open`, `closed`, `sold_out`, `waitlist`, or `unknown` |
| `image_url` | Event image when exposed |
| `first_discovered_at` | First time this pipeline saw the event |
| `updated_at` | Last time meaningful event content changed |
| `last_verified_at` | Last time the source returned this event to the pipeline |
| `status` | `upcoming`, `active`, `completed`, or `cancelled` |
| `content_hash` | Hash of meaningful public event content |

Some adapters add non-core metadata such as coordinates, RSVP counts, venue city, Meetup group slugs, or `source_tags`. Source tags preserve platform-supplied topics separately from pipeline-derived tags so classification rules can improve over time without treating old derived tags as new source evidence. These fields help filtering and diagnostics but are not required by the schema.

Missing facts are left null or unknown. The pipeline does not invent venues, prices, end times, organizer names, or registration status. When a source exposes only a date, the schema still needs a sortable timestamp, so the record carries `time_precision: date` and displays time TBA instead of presenting the encoded boundary as an exact time.

Some platforms publish an administrative end-of-day registration boundary rather than a real session end. Adapters may record the internal hint `end_at_availability: "not_published"` so later refreshes do not resurrect that sentinel. Ordinary sparse listing records may still retain a richer end time previously fetched from a detail page.

## Time handling

Source times may arrive in UTC, with numeric offsets, or as local Hyderabad wall-clock times. The pipeline stores canonical aware UTC datetimes. README and Telegram rendering converts those values to Asia/Kolkata.

Sources that expose only local HTML times are parsed as Asia/Kolkata. Sources that expose explicit offsets retain that meaning during conversion. The original timezone name is kept in the `timezone` field when the source provides it.

## Filtering

Filtering is deterministic and configuration-driven. It uses:

- Word-boundary keyword matching
- Technology and startup keyword groups
- Exclusion keywords for non-tech, spam, and repeated commercial-training advertising content in event text, organizer, or venue metadata
- Hyderabad metropolitan names and nearby coordinates
- Venue city evidence when structured data exposes it
- Separate rules for online and physical events

Organizer names are not enough to make a clearly unrelated event relevant. For physical events, explicit venue evidence is trusted over a Hyderabad-sounding organizer. Online events must still have a Hyderabad community connection.

## Deduplication

Deduplication uses several independent signals:

1. Same source platform and platform event ID
2. Canonicalized event URLs
3. Alternative source URLs extracted from descriptions
4. Normalized title similarity
5. Start-time proximity
6. Organizer similarity
7. Venue or address similarity
8. Shared title prefixes for cross-posted copies

The highest-quality record becomes the primary event. Other source URLs are retained in `alternative_sources`. Richer descriptions, pricing, venue, image, and registration metadata are merged when available.

## Lifecycle detection

The reconciliation phase compares stored records with the current crawl:

- A new platform identity or fuzzy match is added as `new`.
- A changed title, description, venue, price, registration, or other public field is `updated`.
- A changed start or end time is `rescheduled`.
- A source-reported cancellation is `cancelled`.
- Ended events are archived after the configured archive delay.

Missing records are not automatically cancelled. A temporary source outage or discovery gap does not delete or cancel valid stored events. When a source explicitly reports a cancellation, the transition records `cancelled_at` so cancelled future events can eventually leave the active dataset after the normal archive delay.

## Storage and atomicity

Generated files are written through temporary files and atomic replacement:

- `data/events.json`
- `data/archive.json`
- `data/events.csv`
- `data/events.ics`
- `data/state.json`
- `data/sources.json`
- `data/quarantine.json`

The pipeline writes valid existing files only after normalization and validation. Invalid incoming records are rejected and reported instead of corrupting stored output.

## Notification state

`data/state.json` stores notification history separately from event content. New-event keys use the stable event ID so ordinary content edits do not produce repeated first-discovery messages. Change-notification keys include both the previous and current content hashes so a later reverted transition is not suppressed. Reminder keys include the event date, and digest keys include the ISO week. This state is committed with meaningful event updates so interrupted workflow retries do not normally duplicate messages.

Telegram delivery is disabled safely when credentials are missing. In that case messages are logged as dry-run output.

## GitHub Actions outputs

The aggregation workflow writes a job summary with:

- Events before and after
- New, updated, duplicate, and archived counts
- Per-source health
- Rejection reasons
- Failed request counts
- Notification delivery counts

The workflow commits only meaningful changes. Volatile sync timestamps, event verification timestamps, source run counters, and cache metadata do not by themselves create commits.
