# Troubleshooting

## No events are produced

Check the aggregate summary first. A zero count can mean different things:

- The source genuinely has no upcoming events.
- All results are expired or outside Hyderabad.
- The platform changed its markup or API response.
- Network access was blocked or rate-limited.
- Filtering is too strict.

Run with verbose logging:

```bash
python -m src.cli --verbose aggregate
```

Then test parsing with a fixture or a single adapter in a Python shell. Do not treat parser errors as valid empty output.

## A source fails but other events disappear

This should not happen. The reconciliation logic intentionally does not cancel or delete events solely because a source is missing. If it does happen, inspect whether the events failed current filtering rules. Stored events are re-evaluated when keyword or location rules change, so newly invalid noise can be removed independently of source failures.

## Telegram messages are dry-run only

Check:

1. `TELEGRAM_BOT_TOKEN` is present.
2. `TELEGRAM_CHAT_ID` is present and correct.
3. `TELEGRAM_DRY_RUN` is not set to `true`.
4. The bot is a member or channel administrator.
5. The bot has permission to post in the channel or group.

Missing credentials intentionally force dry-run behavior.

## Telegram API returns `chat not found`

The chat identifier is wrong or the bot cannot access the chat. For public channels, try `@channelname`. For private channels or groups, use the numeric id. Confirm the bot was added before sending.

## Duplicate Telegram messages appear

Check whether `data/state.json` was committed after notification delivery. Notification dedupe depends on persisted state. If workflow commits are failing, inspect the aggregate workflow commit step and repository permissions.

## Events show incorrect times

First inspect `data/events.json`. Storage should be UTC ending in `Z`. Then compare README output, which should be IST.

If the stored value is wrong, the source adapter is parsing the source timezone incorrectly. If stored UTC is correct but README or Telegram is wrong, inspect `src/utils/time.py`.

Add a regression test for the exact source input.

## Unstop dates look like registration windows

This is a known platform modeling problem. The adapter prefers explicit event dates and round dates. If a hackathon still displays registration dates, inspect its detail JSON for `datesToshow`, `rounds`, and detail text. Extend `explicit_event_dates()` only for strongly labelled event or finale dates. Do not guess.

## A wrong event passed Hyderabad filtering

Inspect these fields in the normalized record:

- `venue`
- `address`
- `venue_city`
- `latitude` and `longitude`
- `format`
- `organizer`
- `title`

Some platforms incorrectly geocode venues. Structured venue city evidence is more reliable than fallback coordinates. Add a precise exclusion only when the event is genuinely irrelevant, not merely because one source has bad metadata.

## Eventbrite returns HTTP 405 in GitHub Actions

Eventbrite can vary responses by edge location or runner network. The adapter first tries the configured technology listings, then public Hyderabad upcoming-events and things-to-do pages. If detail pages are unavailable, it uses only the facts embedded in the public listing row and leaves unknown price or organizer fields empty. Persistent stored data is not deleted merely because Eventbrite fails.

## A valid Hyderabad event is missing

Check the filter rejection counts in the aggregate summary. Common causes are:

- No technology or startup keyword in title, description, or source tags
- Online event lacks a Hyderabad community connection
- Venue text does not identify Hyderabad and coordinates are absent
- Source does not expose the event publicly
- Detail fetching limit was reached
- Event date is expired or incorrectly parsed

Adjust keyword or location configuration conservatively. Avoid adding broad substrings that create false positives. Exclusion keywords are matched against the title, description, organizer, and venue so repeated advertising sources can be suppressed without relying only on event copy.

## README did not change

The generator is deterministic. If event content did not meaningfully change, no README update is expected. Volatile synchronization timestamps are ignored by the workflow's meaningful-change check.

Use this to force local regeneration:

```bash
python -m src.cli generate-readme
```

## Validation fails

Run:

```bash
python -m src.cli validate
```

Validation errors identify invalid stored records. Incoming invalid records are normally rejected before storage. If invalid data already exists, fix the parser or manually correct the record, then rerun aggregation.

## Tests fail after a dependency update

Run the deterministic suite first:

```bash
pytest -m "not live" -vv
```

Live tests are optional and can fail because of real website changes. Fixture failures indicate implementation regressions. Live-only failures often indicate changed public markup, rate limiting, or unavailable current events.

## Workflow does not commit

Check:

- Workflow permissions include `contents: write`.
- The job did not skip the commit because changes were not meaningful.
- The concurrency group did not leave an older run still active.
- `git status` in the job summary shows generated modifications.
- Branch protection allows the GitHub Actions bot identity to push.

## Rate limiting or HTTP 429 responses

Increase `http.min_interval_seconds`, reduce source page/detail limits, or set `pipeline.source_concurrency` to `1`. The HTTP client retries transient failures with exponential backoff and jitter, but it does not bypass platform rate limits.
