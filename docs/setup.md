# Local Setup and Configuration

## Requirements

- Python 3.11 or newer
- Git
- Network access for live source validation

No database, paid API, browser automation service, or cloud infrastructure is required.

## Install

```bash
git clone https://github.com/chethanyadav456/hyderabad-tech-events.git
cd hyderabad-tech-events
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Run locally

Validate stored data:

```bash
python -m src.cli validate
```

Regenerate only the README:

```bash
python -m src.cli generate-readme
# compatibility wrapper:
python scripts/generate_readme.py
```

Run the full aggregation pipeline without Telegram notifications:

```bash
python -m src.cli aggregate
```

Run aggregation and Telegram notification processing:

```bash
python -m src.cli aggregate --notify
```

Send due reminders:

```bash
python -m src.cli reminders
```

Send the weekly digest:

```bash
python -m src.cli digest
```

Run tests:

```bash
pytest -m "not live"
```

Run optional live integration smoke tests:

```bash
pytest -m live tests/test_live_integration.py
```

Live tests make real network requests and can fail when a platform changes markup, rate-limits the client, or has no current matching events.

## Environment variables

Copy `.env.example` to `.env` for local development. The CLI loads simple `KEY=value` pairs from `.env` without overriding variables already present in the process environment.

| Variable | Purpose | Required |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | Bot token from BotFather | Only for real Telegram delivery |
| `TELEGRAM_CHAT_ID` | Channel, group, or chat identifier | Only for real Telegram delivery |
| `TELEGRAM_DRY_RUN` | `true` logs messages without sending | No, default comes from config |
| `TELEGRAM_MAX_NEW_EVENTS` | Maximum new-event messages per aggregate run | No |
| `LOG_FORMAT` | Set to `json` for structured JSON logs | No |

Never commit real tokens or chat identifiers. `.env` is ignored by Git.

The `notifications` section of `config/sources.yml` controls optional message types with `notify_new_events`, `notify_event_updates`, `notify_reminders`, and `notify_weekly_digest`. It also controls image messages, reminder timing, digest size, and the maximum number of individual new-event messages in one run.

## Telegram setup

1. Open Telegram and message `@BotFather`.
2. Create a bot with `/newbot` and copy the bot token.
3. Add the bot to the target channel or group.
4. Make the bot an administrator if the target is a channel.
5. Obtain the chat identifier.

For a public channel, the chat identifier can often be the channel username, such as `@eventshyderabad`. For a private channel or group, use the numeric chat id. A safe way to confirm it is to send a test message through the bot and inspect the API response or use a trusted Telegram bot debugging workflow.

Set these GitHub Actions secrets:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`

Do not print these values in logs. The token is used only in Telegram API requests. The implementation never includes it in generated files, summaries, logs, or sanitized error text.

## Dry-run mode

Dry-run mode formats and logs messages without calling the Telegram Bot API or suppressing future real delivery:

```bash
TELEGRAM_DRY_RUN=true python -m src.cli aggregate --notify
TELEGRAM_DRY_RUN=true python -m src.cli reminders
TELEGRAM_DRY_RUN=true python -m src.cli digest
```

If credentials are absent, the client automatically treats delivery as dry-run even when configuration says real delivery is enabled.

## Configuration

The primary configuration is `config/sources.yml`.

Important sections:

- `location`: Hyderabad center, radius, and recognized place names
- `filtering`: technology keywords, exclusions, and online-event policy
- `categories`: category keyword ordering
- `sources`: per-source enablement and collection limits
- `notifications`: reminder timing, digest size, image use, and notification caps
- `http`: timeout, retry, host rate limits, cache size, cache age, and maximum cached response size
- `pipeline`: archive delay, source concurrency, detail concurrency, and description limit

Disable a source without deleting its configuration:

```yaml
sources:
  eventbrite:
    enabled: false
```

Adjust collection volume carefully. Higher page and detail limits increase completeness but also increase runtime and platform load. `detail_concurrency` overlaps independent detail requests while `host_min_intervals` still enforces per-platform pacing.

`reminder_hours_before: 24` and `reminder_window_hours: 3` mean events starting 24 to 27 hours after the current run are eligible for a reminder. Because aggregation runs every three hours, these windows tile without gaps and persistent state prevents repeats.

## HTTP cache

By default GET responses are cached in `.cache/http`. The cache directory is local and ignored by Git. Cached responses support conditional requests when the remote server sends `ETag` or `Last-Modified` headers.

Delete `.cache/http` if a platform response appears stale or corrupted. Do not delete `data/state.json` unless you intentionally want to reset notification and discovery history.

## Timezone behavior

Stored events use canonical UTC. README and Telegram display Asia/Kolkata times. CSV includes both canonical UTC and Asia/Kolkata timestamp columns. iCalendar uses standards-compliant UTC timestamps that calendar clients localize. HTML-only Hyderabad sources are interpreted as IST. Luma UTC input and Meetup or Eventbrite offset input are converted before storage.

## Meaningful commit behavior

The scheduled workflow compares event content, README content, generated data files, and notification history. It ignores volatile synchronization timestamps, event verification timestamps, and operational counters. This prevents empty commits every three hours.
