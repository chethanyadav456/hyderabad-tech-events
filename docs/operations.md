# Operations

## GitHub Actions workflows

### `aggregate.yml`

Runs every three hours at minute 17 UTC. It performs discovery, filtering, deduplication, validation, archival, README generation, new-change notifications, and reminder processing.

Manual execution supports:

- `notify`: enable or disable new-change notification processing
- `dry_run`: format Telegram messages without sending them

The workflow uses a concurrency group so overlapping aggregation runs cannot create conflicting commits.

### `weekly-digest.yml`

Runs Monday at 03:30 UTC, which is Monday 09:00 IST. It sends the weekly digest and commits notification state when the digest is delivered.

### `test.yml`

Runs fixture tests and schema validation on pushes and pull requests.

### `validate.yml`

Runs data validation when event data or configuration changes.

### `markdown-lint.yml`

Checks Markdown quality when Markdown files change.

## Required GitHub secrets

Set these repository secrets before expecting real Telegram delivery:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`

No other secrets are required.

## Operational cost estimate

The design uses only GitHub Actions and platform public web resources.

Expected cost with GitHub's standard free allowance for a public repository: approximately zero currency cost.

The main resource use is:

- One aggregation run every three hours, recently about 60 to 90 seconds in live validation and typically a few minutes depending on network latency, platform response times, and detail limits
- One short weekly digest run
- Test and validation runs on pushes and pull requests

Private repositories consume GitHub Actions minutes. At roughly 60 to 90 seconds of pipeline work plus setup overhead, 240 scheduled aggregation runs per month commonly use several hundred Linux runner minutes, still below GitHub's standard private-repository free allowance at the time of writing. Weekly digests add only a few minutes. Reduce cost further by lowering detail/page limits, reducing schedule frequency, or disabling low-value sources.

## Security controls

- Telegram credentials are read only from environment variables or Actions secrets.
- Secrets are never written to generated data or logs.
- Third-party GitHub Actions are pinned to commit SHAs.
- Workflow permissions are limited to the minimum needed.
- External event text is sanitized and rendered as plain text or escaped HTML.
- Outbound URLs are validated as HTTP or HTTPS. Literal private addresses, local hostnames, and hosts resolving to private addresses are rejected.
- Generated files are atomically replaced.
- No database server or cloud service is required.

## Observability

Every aggregation writes a GitHub Actions job summary containing:

- Before and after event counts
- New, updated, duplicate, and archived counts
- Source health table
- Rejection reason counts
- Failed request count
- Notification delivery count

`data/sources.json` contains machine-readable health and metrics. `data/state.json` tracks last success per source, discovered Meetup groups, discovered Luma calendars, and notification state.

HTTP responses are cached in `.cache/http` with conditional request headers when platforms provide validators. The cache is bounded by count, age, and response size. GitHub Actions restores it through a rolling daily cache key, which balances fresh responses with resilience and avoids an immutable forever-stale cache entry.

## Backup and recovery

The repository itself is the backup for generated event data and notification state. If state is lost:

1. Event content will be rediscovered on the next successful aggregation.
2. Notification dedupe history may be lost.
3. Use dry-run mode for the first recovery run if duplicate messages are a concern.

During normal operation notification keys are written locally after each successful send and committed in a checkpoint after the notification phase. If the runner is interrupted in the middle of that phase, messages already sent before the checkpoint can be retried once. This bounded risk is intentional and avoids a git push for every individual Telegram message.

Do not delete `data/archive.json` unless intentionally resetting historical event archival.

Invalid JSON in existing data files fails closed. The pipeline stops rather than treating a corrupt file as empty and overwriting history. Restore the file from git or repair it manually, then rerun validation.

## Safe manual operations

Validate local changes before pushing:

```bash
python -m src.cli validate
pytest -m "not live"
```

Test workflow behavior manually with dry-run Telegram enabled. Then run once with real credentials only after confirming message formatting.

## Change management

When editing filtering rules, expect previously accepted stored noise to be removed on the next run. This is intentional. Review the summary counts and generated diff before committing large relevance changes.

When editing adapters, add or update fixture tests first. Live validation should be a final verification step, not the only test.
