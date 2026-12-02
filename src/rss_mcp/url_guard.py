from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import SplitResult, urlsplit, urlunsplit

import httpx

_METADATA_HOSTS = frozenset({"metadata.google.internal", "metadata.goog"})
# Instance metadata services that do not live in the link-local range.
_METADATA_ADDRESSES = frozenset(
    {
        ipaddress.IPv4Address("169.254.169.254"),
        ipaddress.IPv4Address("100.100.100.200"),
        ipaddress.IPv6Address("fd00:ec2::254"),
    }
)
_PRIVATE_SUFFIXES = (".localhost", ".local", ".internal")
_MAX_REDIRECTS = 10


def _normalized_host(hostname: str) -> str:
    return hostname.rstrip(".").lower()


def _ipv4_from_parts(parts: list[str]) -> ipaddress.IPv4Address | None:
    """inet_aton-style dotted forms (`127.1`, `0177.0.0.1`) that name an address
    the way the OS resolver would read them: a leading zero means octal."""
    numbers = [int(part, 8) if len(part) > 1 and part.startswith("0") else int(part) for part in parts]
    if len(numbers) == 2:
        numbers = [numbers[0], numbers[1] >> 16, numbers[1] >> 8 & 0xFF, numbers[1] & 0xFF]
    elif len(numbers) == 3:
        numbers = [numbers[0], numbers[1], numbers[2] >> 8, numbers[2] & 0xFF]
    try:
        return ipaddress.IPv4Address(".".join(str(n) for n in numbers))
    except ValueError:
        return None


def _parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address a host literal names, in any spelling the OS resolver would
    accept (dotted, decimal, hex, or shortened dotted)."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is None:
        parts = host.split(".")
        if len(parts) == 1:
            try:
                ip = ipaddress.IPv4Address(int(host, 16 if host.lower().startswith("0x") else 10))
            except ValueError:
                ip = None
        elif 2 <= len(parts) <= 4 and all(part.isdigit() for part in parts):
            ip = _ipv4_from_parts(parts)
    if ip is None:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _check_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_private: bool) -> None:
    if ip in _METADATA_ADDRESSES or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        raise ValueError(f"blocked address: {ip}")
    if not allow_private and (ip.is_loopback or ip.is_private or ip.is_reserved or not ip.is_global):
        raise ValueError(f"blocked private address: {ip}")


def _check_hostname(host: str, *, allow_private: bool) -> None:
    if "%" in host:
        raise ValueError("invalid host zone identifier")
    if host in _METADATA_HOSTS:
        raise ValueError(f"blocked metadata host: {host}")
    ip = _parse_ip(host)
    if ip is not None:
        _check_ip(ip, allow_private=allow_private)
        return
    if not allow_private and (host == "localhost" or host.endswith(_PRIVATE_SUFFIXES)):
        raise ValueError(f"blocked local host: {host}")


def validate_http_url(url: str, *, allow_private: bool = True) -> str:
    """Validate and normalize an HTTP(S) URL.

    Always rejects empty strings, control characters, non-HTTP(S) schemes,
    malformed ports, and link-local / cloud metadata targets. When
    ``allow_private`` is False, also rejects loopback, RFC1918/ULA, and local
    hostnames.
    """
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("url must not be empty")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError("url must not contain control characters")
    parts = urlsplit(cleaned)
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError("url must use http or https")
    if not parts.hostname:
        raise ValueError("url must include a host")
    try:
        _ = parts.port
    except ValueError as exc:
        raise ValueError("url has invalid port") from exc
    _check_hostname(_normalized_host(parts.hostname), allow_private=allow_private)
    return _canonical(parts)


def _canonical(parts: SplitResult) -> str:
    """Fold spellings that name the same resource so subscriptions dedupe.

    Scheme and host are case-insensitive and a fragment is never sent to the
    server; paths and queries stay exactly as given because they are not.
    """
    userinfo, at, hostport = parts.netloc.rpartition("@")
    netloc = userinfo + at + hostport.lower()
    return urlunsplit((parts.scheme.lower(), netloc, parts.path, parts.query, ""))


def is_public_url(url: str) -> bool:
    """True unless the URL explicitly names localhost or a private IP literal."""
    parts = urlsplit(url)
    if not parts.hostname:
        return False
    host = _normalized_host(parts.hostname)
    if host == "localhost" or host.endswith(_PRIVATE_SUFFIXES) or host in _METADATA_HOSTS:
        return False
    ip = _parse_ip(host)
    if ip is not None:
        return not (
            ip.is_loopback
            or ip.is_private
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
            or not ip.is_global
        )
    return True


def origin_key(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = _normalized_host(parts.hostname or "")
    port = parts.port or (443 if scheme == "https" else 80)
    return scheme, host, port


async def ensure_safe_target(
    client: httpx.AsyncClient,
    url: str,
    *,
    allow_private: bool,
) -> str:
    """Validate URL syntax and (for real network transports) resolved IPs."""
    cleaned = validate_http_url(url, allow_private=allow_private)
    # Only query real DNS when using httpx's network transport so offline
    # MockTransport unit tests do not depend on DNS resolution.
    if not isinstance(getattr(client, "_transport", None), httpx.AsyncHTTPTransport):
        return cleaned
    host = _normalized_host(urlsplit(cleaned).hostname or "")
    if _parse_ip(host) is not None:
        return cleaned
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as exc:
        # Failing open here would let an attacker-controlled name that stops
        # resolving mid-attack skip the private-address check entirely.
        raise ValueError(f"could not resolve host: {host}") from exc
    for info in infos:
        addr = info[4][0].split("%", 1)[0]
        ip = _parse_ip(addr)
        if ip is not None:
            _check_ip(ip, allow_private=allow_private)
    return cleaned


MAX_REDIRECTS = _MAX_REDIRECTS
