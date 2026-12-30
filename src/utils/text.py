"""Text normalization, sanitization, extraction, and fuzzy matching."""

from __future__ import annotations

import html
import re
import unicodedata
from difflib import SequenceMatcher
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from src.models import normalize_ws

TRACKING_PARAMS_PREFIXES = ("utm_",)
# These platforms are known to serve the same event pages on their apex and
# www hosts. Do not generalize that assumption to arbitrary domains: some
# institutions have a valid certificate or canonical site only on www.
WWW_EQUIVALENT_HOSTS = {
    "luma.com",
    "meetup.com",
    "eventbrite.com",
    "unstop.com",
    "devfolio.co",
    "hackerearth.com",
    "microsoft.com",
    "t-hub.co",
    "hysea.in",
    "tiehyderabad.org",
    "awsughyd.com",
    "gdg.community.dev",
}


TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
    "tk",
    "member_id",
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
}


class TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"br", "p", "li", "div", "section", "article", "tr", "h1", "h2", "h3", "h4"}:
            self.parts.append(" ")

    def text(self) -> str:
        return " ".join(self.parts)


def strip_html(value: str | None) -> str | None:
    if not value:
        return None
    parser = TextExtractor()
    try:
        parser.feed(value)
        text = parser.text()
    except Exception:
        text = re.sub(r"<[^>]+>", " ", value)
    return normalize_ws(html.unescape(text))


def sanitize_text(value: str | None, max_length: int | None = None) -> str | None:
    text = normalize_ws(value)
    if text is None:
        return None
    text = unicodedata.normalize("NFC", text)
    if max_length and len(text) > max_length:
        text = text[: max_length - 1].rstrip() + "…"
    return text


def normalize_title(value: str | None) -> str:
    text = unicodedata.normalize("NFKD", value or "").lower()
    text = re.sub(r"\b(20\d{2}|january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\b", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def similarity(left: str | None, right: str | None) -> float:
    a = normalize_title(left)
    b = normalize_title(right)
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def canonicalize_url(url: str | None) -> str | None:
    if not url:
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return None
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if host == "lu.ma":
        host = "luma.com"
    if host.startswith("www.") and host[4:] in WWW_EQUIVALENT_HOSTS:
        host = host[4:]
    default_port = 443 if parts.scheme == "https" else 80
    if port is not None and port != default_port:
        host = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    query = []
    for key, value in parse_qsl(parts.query, keep_blank_values=False):
        lowered = key.lower()
        if lowered in TRACKING_PARAMS or any(lowered.startswith(prefix) for prefix in TRACKING_PARAMS_PREFIXES):
            continue
        query.append((key, value))
    # Percent-encode whitespace, controls, and parentheses. Besides producing
    # a cleaner canonical URL, this prevents an untrusted path from breaking
    # out of generated Markdown link destinations.
    query.sort()
    path = quote(parts.path or "", safe="/%:@!$&'*,;=-._~%")
    path = re.sub(r"/+$", "", path)
    return urlunsplit(("https", host, path, urlencode(query), ""))


def extract_urls(text: str | None) -> list[str]:
    if not text:
        return []
    raw = re.findall(r"https?://[^\s<>'\")]+", text)
    urls = []
    for item in raw:
        cleaned = item.rstrip(".,;:!?)]}")
        canonical = canonicalize_url(cleaned)
        if canonical and canonical not in urls:
            urls.append(canonical)
    return urls


def platform_for_url(url: str | None) -> str | None:
    if not url:
        return None
    try:
        host = urlsplit(url).netloc.lower()
    except ValueError:
        return None
    host = host[4:] if host.startswith("www.") else host
    if host in {"luma.com", "lu.ma"} or host.endswith(".luma.com"):
        return "luma"
    if host == "meetup.com" or host.endswith(".meetup.com"):
        return "meetup"
    if host == "eventbrite.com" or host.endswith(".eventbrite.com") or host.startswith("eventbrite."):
        return "eventbrite"
    if host == "unstop.com" or host.endswith(".unstop.com"):
        return "unstop"
    if host == "devfolio.co" or host.endswith(".devfolio.co"):
        return "devfolio"
    if host == "hackerearth.com" or host.endswith(".hackerearth.com"):
        return "hackerearth"
    return None


def extract_markdown_or_html_urls(text: str | None) -> list[str]:
    if not text:
        return []
    urls = extract_urls(text)
    for match in re.findall(r"\[[^\]]*\]\((https?://[^)\s]+)\)", text):
        canonical = canonicalize_url(match)
        if canonical and canonical not in urls:
            urls.append(canonical)
    for match in re.findall(r"href=[\"'](https?://[^\"']+)[\"']", text):
        canonical = canonicalize_url(html.unescape(match))
        if canonical and canonical not in urls:
            urls.append(canonical)
    return urls


def prose_mirror_text(document: Any) -> str | None:
    parts: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "text" and isinstance(node.get("text"), str):
                parts.append(node["text"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(document)
    return normalize_ws(" ".join(parts))


def prose_mirror_urls(document: Any) -> list[str]:
    """Extract visible and hyperlink URLs from ProseMirror JSON."""
    urls: list[str] = []

    def add(value: str | None) -> None:
        canonical = canonicalize_url(value)
        if canonical and canonical not in urls:
            urls.append(canonical)

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "text" and isinstance(node.get("text"), str):
                for url in extract_urls(node["text"]):
                    add(url)
            marks = node.get("marks")
            if isinstance(marks, list):
                for mark in marks:
                    if isinstance(mark, dict):
                        attrs = mark.get("attrs")
                        if isinstance(attrs, dict):
                            add(attrs.get("href"))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(document)
    return urls
