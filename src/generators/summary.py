"""GitHub Actions and console execution summaries."""

from __future__ import annotations

from typing import Any
import html

SOURCE_ORDER = ("luma", "meetup", "eventbrite", "unstop", "devfolio", "hackerearth")


def inline_code(value: Any) -> str:
    text = html.escape(str(value), quote=False).replace("`", "\\`").replace("\n", " ").replace("\r", " ")
    return f"`{text}`"


def markdown_summary(result: dict[str, Any]) -> str:
    metrics = result.get("metrics", {})
    lines = [
        "## Hyderabad Tech Events Sync Summary",
        "",
        f"- Timestamp: `{result.get('timestamp')}`",
        f"- Events before: **{metrics.get('events_before', 0)}**",
        f"- Events after: **{metrics.get('events_after', 0)}**",
        f"- New events: **{metrics.get('new_events', 0)}**",
        f"- Updated events: **{metrics.get('updated_events', 0)}**",
        f"- Duplicates removed: **{metrics.get('duplicates_removed', 0)}**",
        f"- Events archived: **{metrics.get('events_archived', 0)}**",
        f"- Successful sources: **{metrics.get('successful_sources', 0)}**",
        f"- Failed sources: **{metrics.get('failed_sources', 0)}**",
        f"- Failed requests: **{metrics.get('failed_requests', 0)}**",
        "",
        "### Source health",
        "",
        "| Source | Status | Events | Duration | Errors |",
        "|--------|--------|--------|----------|--------|",
    ]
    results = list(result.get("source_results") or [])
    results.sort(key=lambda item: (SOURCE_ORDER.index(item.source) if item.source in SOURCE_ORDER else 99, item.source))
    for source in results:
        errors = "<br>".join(html.escape(error, quote=False).replace("|", "\\|") for error in source.health.errors[:2]) if source.health.errors else "-"
        lines.append(f"| {source.source} | {'ok' if source.health.ok else 'failed'} | {len(source.events)} | {source.health.duration_seconds}s | {errors} |")
    rejected = metrics.get("rejected_events") or {}
    if rejected:
        lines.extend(["", "### Filter rejections", ""])
        for reason, count in sorted(rejected.items(), key=lambda item: (-item[1], item[0]))[:10]:
            lines.append(f"- {reason}: {count}")
    validation_errors = metrics.get("validation_errors") or []
    if validation_errors:
        lines.extend(["", "### Validation errors", ""])
        lines.extend(f"- {inline_code(error)}" for error in validation_errors[:10])
    changes = result.get("changes") or []
    if changes:
        lines.extend(["", "### Detected changes", ""])
        counts = {}
        for change in changes:
            counts[change.kind] = counts.get(change.kind, 0) + 1
        for kind, count in sorted(counts.items()):
            lines.append(f"- {kind}: {count}")
    return "\n".join(lines) + "\n"
