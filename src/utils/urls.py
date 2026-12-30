"""URL validation helpers focused on safe outbound fetching."""

from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlsplit


class UnsafeURLError(ValueError):
    pass


def validate_public_http_url(url: str, resolve: bool = True) -> str:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise UnsafeURLError("only HTTP and HTTPS URLs are allowed")
    if not parts.hostname:
        raise UnsafeURLError("URL has no host")
    if parts.username is not None or parts.password is not None:
        raise UnsafeURLError("URLs with embedded credentials are not allowed")
    host = parts.hostname.lower().rstrip(".")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        raise UnsafeURLError("local hostnames are not allowed")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is None and re.fullmatch(r"[0-9a-fA-FxX.]+", host):
        # inet_aton accepts legacy decimal, octal, hexadecimal, and shortened
        # IPv4 notation that ipaddress.ip_address intentionally rejects.
        try:
            ip = ipaddress.ip_address(socket.inet_aton(host))
        except OSError:
            pass
    if ip is not None and not ip.is_global:
        raise UnsafeURLError("non-public IP addresses are not allowed")
    if resolve:
        try:
            infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise UnsafeURLError(f"host does not resolve: {host}") from exc
        for info in infos:
            address = info[4][0]
            try:
                ip = ipaddress.ip_address(address)
            except ValueError:
                continue
            if not ip.is_global:
                raise UnsafeURLError("host resolves to a non-public IP address")
    return url
