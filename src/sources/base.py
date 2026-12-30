"""Base contracts for independently isolated event sources."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from src.http import HttpClient


@dataclass
class SourceHealth:
    source: str
    ok: bool = False
    events_discovered: int = 0
    events_returned: int = 0
    errors: list[str] = field(default_factory=list)
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def duration_seconds(self) -> float:
        end = self.finished_at if self.finished_at is not None else time.time()
        return round(end - self.started_at, 3)

    def finish(self, ok: bool) -> None:
        self.ok = ok
        self.finished_at = time.time()

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "ok": self.ok,
            "events_discovered": self.events_discovered,
            "events_returned": self.events_returned,
            "errors": self.errors,
            "duration_seconds": self.duration_seconds,
            "details": self.details,
        }


@dataclass
class SourceResult:
    source: str
    events: list[dict[str, Any]]
    health: SourceHealth


class BaseSource:
    name = "base"

    def __init__(self, config: dict[str, Any], http: HttpClient) -> None:
        self.config = config
        self.http = http

    def fetch(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def collect(self) -> SourceResult:
        health = SourceHealth(self.name)
        events: list[dict[str, Any]] = []
        try:
            events = self.fetch()
            health.events_discovered = len(events)
            health.events_returned = len(events)
            health.finish(True)
        except Exception as exc:  # Source isolation boundary.
            health.errors.append(f"{type(exc).__name__}: {exc}")
            health.finish(False)
        return SourceResult(self.name, events, health)


def first_value(*values: Any) -> Any:
    for value in values:
        if value not in (None, "", [], {}):
            return value
    return None
