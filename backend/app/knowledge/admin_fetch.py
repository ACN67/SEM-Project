"""Bounded, direct HTTP downloads. Resolve once per hop and pin the socket."""

import ipaddress
import socket
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from time import monotonic
from urllib.parse import quote, urljoin, urlsplit

from .storage import MAX_SIZE, ingest_error


def unsafe():
    return ingest_error("UNSAFE_URL", "仅允许访问公网 HTTP/HTTPS 地址。")


def parse_url(url):
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").encode("idna").decode().lower().rstrip(".")
        if (
            parts.scheme not in ("http", "https")
            or not host
            or parts.username is not None
            or "%" in host
            or "\\" in url
            or any(ord(ch) < 32 for ch in url)
            or host == "localhost"
            or host.endswith(".localhost")
            or parts.port == 0
        ):
            raise unsafe()
        return parts, host
    except (ValueError, UnicodeError) as exc:
        raise unsafe() from exc


def validate_ip(ip):
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if (
        not ip.is_global
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_private
        or getattr(ip, "is_site_local", False)
    ):
        raise unsafe()


def resolve(host, port):
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses:
        raise OSError("No addresses")
    for _, _, _, _, addr in addresses:
        ip = ipaddress.ip_address(addr[0])
        validate_ip(ip)
    return addresses[0]


def _request(parts, host, port, address, deadline):
    def remaining():
        seconds = deadline - monotonic()
        if seconds <= 0:
            raise TimeoutError
        return seconds

    def pinned(*args, **kwargs):
        family, kind, proto, _, addr = address
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(remaining())
            sock.connect(addr)
            return sock
        except Exception:
            sock.close()
            raise

    cls = HTTPSConnection if parts.scheme == "https" else HTTPConnection
    # Preserve the original Host header, TLS SNI and certificate verification.
    connection = cls(host, port, timeout=remaining())
    connection._create_connection = pinned
    target = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    if parts.query:
        target += "?" + quote(parts.query, safe="/?:@!$&'()*+,;=%")
    try:
        connection.request("GET", target, headers={"User-Agent": "SME-KB/1.0"})
        sock = connection.sock
        with connection.getresponse() as response:
            if response.status in (301, 302, 303, 307, 308) and response.getheader(
                "Location"
            ):
                return "", b"", response.getheader("Location")
            if not 200 <= response.status < 300:
                raise OSError("HTTP error")
            if response.length and response.length > MAX_SIZE:
                raise too_large()
            body = bytearray()
            while True:
                sock.settimeout(remaining())
                chunk = response.read1(min(65536, MAX_SIZE + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
                if len(body) > MAX_SIZE:
                    raise too_large()
            if response.length:
                raise OSError("Truncated response")
            return response.getheader("Content-Type", ""), bytes(body), None
    finally:
        connection.close()


def too_large():
    return ingest_error("FILE_TOO_LARGE", "文件超过 50 MiB。")


def fetch(url, http_fetcher=None, check_host=None):
    """Injected transport performs one hop, returning (mime, bytes[, location])."""
    deadline = monotonic() + 20
    try:
        for _ in range(6):
            parts, host = parse_url(url)
            port = parts.port or (443 if parts.scheme == "https" else 80)
            try:
                literal = ipaddress.ip_address(host)
            except ValueError:
                pass
            else:
                validate_ip(literal)
            if check_host:
                check_host(host)
            address = resolve(host, port)
            if http_fetcher:
                mime, body, *redirect = http_fetcher(url)
                location = redirect[0] if redirect else None
            else:
                mime, body, location = _request(parts, host, port, address, deadline)
            if len(body) > MAX_SIZE:
                raise too_large()
            if location:
                url = urljoin(url, location)
                continue
            return mime.lower(), body, url
        raise OSError("Too many redirects")
    except (OSError, HTTPException, UnicodeError) as exc:
        raise ingest_error(
            "FETCH_FAILED", "远程资料抓取失败，请检查地址或稍后重试。", retryable=True
        ) from exc
