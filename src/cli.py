"""Command line interface for local operation and GitHub Actions."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.config import load_config
from src.generators.readme import update_readme
from src.generators.summary import markdown_summary
from src.notifications.telegram import NotificationManager, TelegramClient
from src.pipeline import run_pipeline
from src.storage import load_events, load_state, validate_events
from src.models import EVENT_FORMATS, PRICE_STATUSES, REGISTRATION_STATUSES, parse_datetime


def load_dotenv(path: str | Path = ".env") -> None:
    """Load simple KEY=value pairs without overriding real environment variables."""
    target = Path(path)
    if not target.exists():
        return
    for line in target.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, value = text.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


class JsonLogFormatter(logging.Formatter):
    """Minimal dependency-free JSON formatter for machine-ingested logs."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def configure_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    if os.getenv("LOG_FORMAT", "").lower() == "json":
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        logging.basicConfig(level=level, handlers=[handler], force=True)
    else:
        logging.basicConfig(
            level=level,
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%SZ",
            force=True,
        )
        logging.Formatter.converter = __import__("time").gmtime


def env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def notification_manager(config: dict[str, Any], state_path: str | Path, state: dict[str, Any] | None = None) -> NotificationManager:
    notification_state = state if state is not None else load_state(state_path)
    notification_config = dict(config.get("notifications") or {})
    dry_run = bool(notification_config.get("dry_run", False)) or env_flag("TELEGRAM_DRY_RUN")
    client = TelegramClient(
        dry_run=dry_run,
        timeout=float(config.get("http", {}).get("timeout_seconds", 20)),
    )
    return NotificationManager(notification_state, state_path, client, notification_config)


def write_step_summary(markdown: str) -> None:
    target = os.getenv("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(markdown + "\n")


def command_aggregate(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    result = run_pipeline(config, data_dir=args.data_dir, state_path=Path(args.data_dir) / "state.json")
    changed = update_readme(
        args.readme,
        result["events"],
        result["archive"],
        result["state"],
    )
    notification_counts = None
    if args.notify and config.get("notifications", {}).get("enabled", True):
        try:
            manager = notification_manager(config, Path(args.data_dir) / "state.json", result.get("state") or {})
            notification_counts = manager.notify_changes(result.get("changes") or [])
        except Exception as exc:
            error_text = str(exc)
            token = os.getenv("TELEGRAM_BOT_TOKEN")
            if token:
                error_text = error_text.replace(token, "[redacted-bot-token]")
            logging.getLogger(__name__).error("notification phase failed: %s", error_text)
            notification_counts = {"sent": 0, "skipped": 0, "failed": 1, "dry_run": 0, "error": error_text}
    summary = markdown_summary(result)
    summary += f"\nREADME updated: **{str(changed).lower()}**\n"
    if notification_counts is not None:
        summary += "\n### Notifications\n\n```json\n" + json.dumps(notification_counts, indent=2, sort_keys=True) + "\n```\n"
    write_step_summary(summary)
    print(summary)
    # Invalid source records are quarantined and reported in the summary. They
    # should not fail the entire aggregation when every other source succeeded.
    return 0


def command_generate(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    del config
    events = load_events(Path(args.data_dir) / "events.json")
    archive = load_events(Path(args.data_dir) / "archive.json")
    state = load_state(Path(args.data_dir) / "state.json")
    changed = update_readme(args.readme, events, archive, state)
    print(f"README updated: {changed}")
    return 0


def command_reminders(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if not config.get("notifications", {}).get("enabled", True):
        print("notifications disabled")
        return 0
    manager = notification_manager(config, Path(args.data_dir) / "state.json")
    events = load_events(Path(args.data_dir) / "events.json")
    counts = manager.send_reminders(events)
    print(json.dumps(counts, sort_keys=True))
    return 1 if counts.get("failed") else 0


def command_digest(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if not config.get("notifications", {}).get("enabled", True):
        print("notifications disabled")
        return 0
    manager = notification_manager(config, Path(args.data_dir) / "state.json")
    events = load_events(Path(args.data_dir) / "events.json")
    result = manager.send_weekly_digest(events)
    if result is None:
        print("digest already sent for this week")
    else:
        print(json.dumps({"ok": result.ok, "dry_run": result.dry_run, "error": result.error}, sort_keys=True))
    return 0 if result is None or result.ok else 1


def validate_manual_file(path: Path) -> list[str]:
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"{path}: invalid JSON: {exc}"]
    if not isinstance(rows, list):
        return [f"{path}: top-level value must be a JSON array"]
    errors: list[str] = []
    for index, row in enumerate(rows):
        label = f"{path}: entry {index}"
        if not isinstance(row, dict):
            errors.append(f"{label}: must be an object")
            continue
        title = row.get("title") or row.get("name")
        start = row.get("start_at") or row.get("datetime")
        url = row.get("registration_url") or row.get("link") or row.get("source_url")
        if not title:
            errors.append(f"{label}: missing title")
        if not parse_datetime(start):
            errors.append(f"{label}: missing or invalid start_at")
        if not url or not str(url).startswith(("https://", "http://")):
            errors.append(f"{label}: missing or invalid registration/event URL")
        event_format = row.get("format") or row.get("type")
        if event_format and event_format not in EVENT_FORMATS:
            errors.append(f"{label}: invalid format")
        if row.get("price_status") and row.get("price_status") not in PRICE_STATUSES:
            errors.append(f"{label}: invalid price_status")
        if row.get("registration_status") and row.get("registration_status") not in REGISTRATION_STATUSES:
            errors.append(f"{label}: invalid registration_status")
    return errors


def duplicate_identity_errors(events: list[dict[str, Any]], label: str) -> list[str]:
    seen: dict[tuple[str, str], int] = {}
    errors: list[str] = []
    for index, event in enumerate(events):
        key = (str(event.get("source")), str(event.get("source_event_id")))
        if key in seen:
            errors.append(f"{label}: duplicate source identity {key} at entries {seen[key]} and {index}")
        else:
            seen[key] = index
    return errors


def command_validate(args: argparse.Namespace) -> int:
    load_config(args.config)
    errors = []
    for filename in ("events.json", "archive.json"):
        events = load_events(Path(args.data_dir) / filename)
        _valid, file_errors = validate_events(events)
        errors.extend(f"{filename}: {error}" for error in file_errors)
        errors.extend(duplicate_identity_errors(events, filename))
    errors.extend(validate_manual_file(Path(args.data_dir) / "manual-events.json"))
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    print("event data is valid")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hyderabad-tech-events")
    parser.add_argument("--config", default=os.getenv("EVENTS_CONFIG", "config/sources.yml"))
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--readme", default="README.md")
    parser.add_argument("--verbose", action="store_true")
    subparsers = parser.add_subparsers(dest="command", required=True)
    aggregate = subparsers.add_parser("aggregate", help="discover, normalize, deduplicate, store, and render events")
    aggregate.add_argument("--notify", action="store_true", help="send Telegram notifications for detected changes")
    aggregate.set_defaults(func=command_aggregate)
    generate = subparsers.add_parser("generate-readme", help="regenerate README from stored data")
    generate.set_defaults(func=command_generate)
    reminders = subparsers.add_parser("reminders", help="send due Telegram event reminders")
    reminders.set_defaults(func=command_reminders)
    digest = subparsers.add_parser("digest", help="send the weekly Telegram digest")
    digest.set_defaults(func=command_digest)
    validate = subparsers.add_parser("validate", help="validate machine-readable event data")
    validate.set_defaults(func=command_validate)
    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging(args.verbose)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
