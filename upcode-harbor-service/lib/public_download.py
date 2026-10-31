"""HTTP downloads with pinned public addresses and per-redirect validation."""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import time
from urllib.parse import urlsplit, urljoin


def public_destination(url: str):
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Only public HTTP(S) URLs without credentials are supported")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    addresses = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
    if not addresses:
        raise ValueError("Download host has no addresses")
    pinned = []
    for _, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0].split("%", 1)[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast or ip.is_unspecified:
            raise ValueError("Downloads from non-public addresses are not allowed")
        if address[0] not in pinned:
            pinned.append(address[0])
    return parsed, port, pinned


def download_public_url(url: str, output, *, max_bytes: int = 32 * 1024**3, timeout: float = 30, max_seconds: float = 3600) -> None:
    deadline = time.monotonic() + max_seconds
    for _ in range(6):
        parsed, port, addresses = public_destination(url)
        connection = http.client.HTTPConnection(parsed.hostname, port, timeout=timeout)
        raw = None
        try:
            # Connect to the validated literal address. No second DNS lookup,
            # proxy environment, or automatic redirect can change the peer.
            raw = socket.create_connection((addresses[0], port), timeout=timeout)
            connection.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=parsed.hostname) if parsed.scheme == "https" else raw
            target = parsed.path or "/"
            if parsed.query:
                target += "?" + parsed.query
            connection.request("GET", target, headers={"User-Agent": "Upcode Harbor/1.0", "Accept-Encoding": "identity"})
            response = connection.getresponse()
            if response.status in {301, 302, 303, 307, 308}:
                location = response.getheader("Location")
                if not location:
                    raise ValueError("Download redirect has no destination")
                redirected = urljoin(url, location)
                if parsed.scheme == "https" and urlsplit(redirected).scheme != "https":
                    raise ValueError("Download redirects must not downgrade HTTPS")
                url = redirected
                continue
            if response.status != 200:
                raise ValueError(f"Download failed (HTTP {response.status})")
            length = response.getheader("Content-Length")
            if length and (int(length) < 0 or int(length) > max_bytes):
                raise ValueError("Download exceeds its size limit")
            total = 0
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > max_bytes or time.monotonic() > deadline:
                    raise ValueError("Download exceeds its size or duration limit")
                output.write(chunk)
            return
        finally:
            connection.close()
            if raw:
                raw.close()
    raise ValueError("Too many download redirects")
