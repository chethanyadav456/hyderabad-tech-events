"""Resilient HTTP client with rate limiting, retries, caching, and structured errors."""

from __future__ import annotations

import hashlib
import json
import random
import threading
import time
from email.utils import parsedate_to_datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit

import requests

from src.utils.urls import validate_public_http_url


@dataclass
class HttpResponse:
    url: str
    status_code: int
    headers: dict[str, str]
    text: str
    from_cache: bool = False

    def json(self) -> Any:
        return json.loads(self.text)


class HttpClient:
    def __init__(
        self,
        cache_dir: str | Path | None = None,
        timeout: float = 20.0,
        max_retries: int = 3,
        min_interval: float = 0.5,
        per_host_intervals: dict[str, float] | None = None,
        user_agent: str = "hyderabad-tech-events/1.0 (+https://github.com/chethanyadav456/hyderabad-tech-events)",
        use_cache: bool = True,
        cache_max_entries: int = 300,
        cache_max_age_hours: float = 72.0,
        cache_max_response_bytes: int = 512000,
    ) -> None:
        self.timeout = timeout
        self.max_retries = max_retries
        self.min_interval = min_interval
        self.per_host_intervals = {str(host).lower(): float(value) for host, value in (per_host_intervals or {}).items()}
        self.use_cache = use_cache
        self.cache_max_entries = cache_max_entries
        self.cache_max_age_hours = cache_max_age_hours
        self.cache_max_response_bytes = cache_max_response_bytes
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.session_headers = {"User-Agent": user_agent, "Accept": "application/json,text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
        self._thread_local = threading.local()
        self.last_request_by_host: dict[str, float] = {}
        self.failed_requests = 0
        self.successful_requests = 0
        self._lock = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self._host_locks_guard = threading.Lock()
        self._validated_urls: dict[str, float] = {}
        self.url_validation_ttl = 300.0
        if self.cache_dir and self.use_cache:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self._prune_cache()

    @property
    def session(self) -> requests.Session:
        session = getattr(self._thread_local, "session", None)
        if session is None:
            session = requests.Session()
            session.headers.update(self.session_headers)
            self._thread_local.session = session
        return session

    def _prune_cache(self) -> None:
        """Bound local and GitHub Actions cache growth without affecting correctness."""
        if not self.cache_dir:
            return
        now = time.time()
        max_age = self.cache_max_age_hours * 3600
        body_files = []
        for body_path in self.cache_dir.glob("*.body"):
            try:
                stat = body_path.stat()
            except OSError:
                continue
            key = body_path.name[: -len(".body")]
            meta_path = self.cache_dir / f"{key}.meta.json"
            if now - stat.st_mtime > max_age or stat.st_size > self.cache_max_response_bytes:
                for path in (body_path, meta_path):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                continue
            if meta_path.exists():
                body_files.append((stat.st_mtime, body_path, meta_path))
        body_files.sort(reverse=True)
        for _mtime, body_path, meta_path in body_files[self.cache_max_entries :]:
            for path in (body_path, meta_path):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        for tmp_path in self.cache_dir.glob("*.tmp"):
            try:
                if now - tmp_path.stat().st_mtime > 3600:
                    tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _cache_key(self, method: str, url: str, params: dict[str, Any] | None, body: Any = None) -> str:
        serialized = json.dumps({"method": method.upper(), "url": url, "params": params or {}, "body": body}, sort_keys=True, default=str)
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    def _cache_paths(self, key: str) -> tuple[Path, Path]:
        assert self.cache_dir is not None
        return self.cache_dir / f"{key}.body", self.cache_dir / f"{key}.meta.json"

    def _read_cache(self, key: str) -> HttpResponse | None:
        if not self.cache_dir or not self.use_cache:
            return None
        with self._lock:
            body_path, meta_path = self._cache_paths(key)
            if not body_path.exists() or not meta_path.exists():
                return None
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                return HttpResponse(meta["url"], int(meta["status_code"]), meta.get("headers", {}), body_path.read_text(encoding="utf-8"), True)
            except Exception:
                return None

    def _write_cache(self, key: str, response: HttpResponse) -> None:
        if not self.cache_dir or not self.use_cache or response.status_code >= 400:
            return
        if len(response.text.encode("utf-8")) > self.cache_max_response_bytes:
            return
        with self._lock:
            body_path, meta_path = self._cache_paths(key)
            tmp_body = body_path.with_suffix(f".{threading.get_ident()}.tmp")
            tmp_meta = meta_path.with_suffix(f".{threading.get_ident()}.tmp")
            tmp_body.write_text(response.text, encoding="utf-8")
            tmp_meta.write_text(json.dumps({"url": response.url, "status_code": response.status_code, "headers": response.headers}, sort_keys=True), encoding="utf-8")
            tmp_body.replace(body_path)
            tmp_meta.replace(meta_path)

    def _host_lock(self, host: str) -> threading.Lock:
        with self._host_locks_guard:
            lock = self._host_locks.get(host)
            if lock is None:
                lock = threading.Lock()
                self._host_locks[host] = lock
            return lock

    def _pace(self, url: str) -> None:
        host = (urlsplit(url).hostname or url).lower()
        interval = max(self.min_interval, self.per_host_intervals.get(host, 0.0))
        # Serialize pacing only within one host. Different platforms can be
        # fetched concurrently without violating their individual rate limits.
        with self._host_lock(host):
            last = self.last_request_by_host.get(host, 0.0)
            delay = interval - (time.monotonic() - last)
            if delay > 0:
                time.sleep(delay)
            self.last_request_by_host[host] = time.monotonic()

    def validate_outbound_url(self, url: str) -> None:
        parts = urlsplit(url)
        cache_key = f"{parts.scheme}://{parts.hostname}:{parts.port or (443 if parts.scheme == 'https' else 80)}"
        validated_at = self._validated_urls.get(cache_key, 0.0)
        if time.monotonic() - validated_at > self.url_validation_ttl:
            validate_public_http_url(url, resolve=True)
            self._validated_urls[cache_key] = time.monotonic()

    def _record_success(self) -> None:
        with self._lock:
            self.successful_requests += 1

    def _record_failure(self) -> None:
        with self._lock:
            self.failed_requests += 1

    @staticmethod
    def retry_after_seconds(response: requests.Response) -> float | None:
        value = response.headers.get("Retry-After")
        if not value:
            return None
        try:
            return max(0.0, float(value))
        except ValueError:
            pass
        try:
            retry_at = parsedate_to_datetime(value)
            return max(0.0, retry_at.timestamp() - time.time())
        except (TypeError, ValueError):
            return None

    def request(
        self,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        timeout: float | None = None,
        allow_cache: bool = True,
        validate_url: bool = True,
    ) -> HttpResponse:
        if validate_url:
            self.validate_outbound_url(url)
        method = method.upper()
        key = self._cache_key(method, url, params, json_body)
        cached = self._read_cache(key) if allow_cache and method == "GET" else None
        request_headers = dict(headers or {})
        if cached:
            etag = cached.headers.get("ETag") or cached.headers.get("etag")
            modified = cached.headers.get("Last-Modified") or cached.headers.get("last-modified")
            if etag:
                request_headers["If-None-Match"] = etag
            if modified:
                request_headers["If-Modified-Since"] = modified
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                current_url = url
                current_params = params
                current_method = method
                current_json = json_body
                response = None
                for _redirect in range(6):
                    self._pace(current_url)
                    response = self.session.request(
                        current_method,
                        current_url,
                        params=current_params,
                        headers=request_headers,
                        json=current_json,
                        timeout=timeout or self.timeout,
                        allow_redirects=False,
                    )
                    if response.status_code not in {301, 302, 303, 307, 308} or not response.headers.get("Location"):
                        break
                    next_url = urljoin(current_url, response.headers["Location"])
                    if validate_url:
                        self.validate_outbound_url(next_url)
                    current_url = next_url
                    current_params = None
                    if response.status_code == 303:
                        current_method = "GET"
                        current_json = None
                else:
                    raise RuntimeError(f"too many redirects for {url}")
                assert response is not None
                if response.status_code == 304 and cached:
                    self._record_success()
                    return cached
                text = response.text
                result = HttpResponse(response.url, response.status_code, dict(response.headers), text, False)
                if response.status_code < 500 and response.status_code not in {408, 409, 425, 429}:
                    if response.status_code < 400:
                        self._record_success()
                        if method == "GET":
                            self._write_cache(key, result)
                    else:
                        self._record_failure()
                        # A bounded, recently validated cached response is safer
                        # than discarding an entire source because one page or
                        # endpoint is temporarily unavailable.
                        if cached:
                            return cached
                    return result
                last_error = requests.HTTPError(f"HTTP {response.status_code}", response=response)
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_error = exc
            if attempt < self.max_retries:
                sleep_for = min(20.0, (2 ** attempt) * 0.8) + random.uniform(0.0, 0.6)
                if response is not None:
                    retry_after = self.retry_after_seconds(response)
                    if retry_after is not None:
                        sleep_for = min(30.0, max(sleep_for, retry_after))
                time.sleep(sleep_for)
        self._record_failure()
        if cached:
            return cached
        raise RuntimeError(f"request failed for {url}: {last_error}")

    def get(self, url: str, **kwargs: Any) -> HttpResponse:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> HttpResponse:
        return self.request("POST", url, **kwargs)


def encode_params(params: dict[str, Any]) -> str:
    return urlencode(params, doseq=True)
