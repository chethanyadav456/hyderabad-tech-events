from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from src.http import HttpResponse


class FakeHttp:
    def __init__(self, routes: dict[str, Any] | None = None) -> None:
        self.routes = routes or {}
        self.failed_requests = 0
        self.successful_requests = 0
        self.requests: list[tuple[str, str, dict[str, Any] | None]] = []

    def _response(self, key: str, url: str) -> HttpResponse:
        if key not in self.routes:
            raise AssertionError(f"unexpected request: {key}")
        value = self.routes[key]
        if callable(value):
            value = value()
        if isinstance(value, HttpResponse):
            return value
        if isinstance(value, tuple):
            status, body = value
        else:
            status, body = 200, value
        if isinstance(body, (dict, list)):
            text = json.dumps(body)
        else:
            text = str(body)
        self.successful_requests += 1
        return HttpResponse(url, status, {}, text)

    def get(self, url: str, params: dict[str, Any] | None = None, **kwargs: Any) -> HttpResponse:
        self.requests.append(("GET", url, params))
        key = "GET " + url
        if key not in self.routes:
            # Most adapters use one stable endpoint with varying query params.
            key = "GET* " + url
        return self._response(key, url)

    def post(self, url: str, json_body: Any = None, **kwargs: Any) -> HttpResponse:
        self.requests.append(("POST", url, json_body if isinstance(json_body, dict) else None))
        return self._response("POST " + url, url)


def next_html(state: dict[str, Any]) -> str:
    payload = {"props": {"pageProps": {"__APOLLO_STATE__": state}}}
    return '<html><script id="__NEXT_DATA__" type="application/json">' + json.dumps(payload) + "</script></html>"


def plain_next_html(page_props: dict[str, Any]) -> str:
    payload = {"props": {"pageProps": page_props}}
    return '<html><script id="__NEXT_DATA__" type="application/json">' + json.dumps(payload) + "</script></html>"


@pytest.fixture
def base_config() -> dict[str, Any]:
    return {
        "timezone": "Asia/Kolkata",
        "location": {
            "city": "Hyderabad",
            "latitude": 17.385,
            "longitude": 78.4867,
            "radius_km": 55,
            "names": ["hyderabad", "secunderabad", "hitec city", "gachibowli", "madhapur", "t-hub", "telangana"],
        },
        "filtering": {
            "include_online_with_hyderabad_connection": True,
            "tech_keywords": {
                "ai_ml": ["ai", "machine learning", "llm"],
                "software": ["python", "software", "software development", "developer", "programming", "tech", "technology", "technologies"],
                "hackathon": ["hackathon"],
                "data": ["data", "iceberg"],
                "open_source": ["open source", "apache"],
            },
            "exclude_keywords": ["yoga", "marathon"],
            "spam_keywords": ["guaranteed income"],
        },
        "categories": {
            "Hackathon": ["hackathon"],
            "AI/ML": ["ai", "machine learning", "llm"],
            "Software Engineering": ["python", "software", "developer", "programming"],
            "Data Science": ["data", "iceberg"],
            "Open Source": ["open source", "apache"],
        },
        "pipeline": {"max_description_chars": 1200, "archive_after_hours": 24},
    }
