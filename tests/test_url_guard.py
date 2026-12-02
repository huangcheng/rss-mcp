"""URL guard unit tests: the address a host literal names, in any spelling."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from rss_mcp.url_guard import ensure_safe_target, validate_http_url

ALTERNATE_LOOPBACK = [
    "http://2130706433/",  # decimal
    "http://0x7f000001/",  # hex
    "http://0177.0.0.1/",  # octal-looking dotted (parsed by parts as 177.0.0.1)
    "http://127.1/",  # shortened dotted
    "http://[::ffff:127.0.0.1]/",  # IPv4-mapped
]


@pytest.mark.parametrize("url", ALTERNATE_LOOPBACK)
def test_strict_mode_sees_through_alternate_ip_spellings(url):
    with pytest.raises(ValueError):
        validate_http_url(url, allow_private=False)


def test_private_mode_still_allows_loopback_spellings_but_not_metadata():
    # Loopback/RFC1918 stay allowed by design on the feed doors...
    for url in ("http://2130706433/", "http://127.1/", "http://10.0.0.1/"):
        assert validate_http_url(url).startswith("http://")
    # ...while every instance-metadata address is refused regardless of mode.
    for url in (
        "http://169.254.169.254/latest",
        "http://100.100.100.200/latest",
        "http://[fd00:ec2::254]/latest",
        "http://2852039166/latest",  # 169.254.169.254 in decimal
    ):
        with pytest.raises(ValueError):
            validate_http_url(url, allow_private=True)
        with pytest.raises(ValueError):
            validate_http_url(url, allow_private=False)


@pytest.mark.asyncio
async def test_resolver_failure_is_refused_not_waved_through(monkeypatch):
    """A name that stops resolving must not skip the private-address check."""

    async def failing_getaddrinfo(self, *args, **kwargs):
        raise OSError("resolver down")

    monkeypatch.setattr(
        asyncio.base_events.BaseEventLoop, "getaddrinfo", failing_getaddrinfo
    )
    client = httpx.AsyncClient(transport=httpx.AsyncHTTPTransport())
    with pytest.raises(ValueError, match="could not resolve host"):
        await ensure_safe_target(client, "https://feeds.example.com/rss", allow_private=False)


@pytest.mark.asyncio
async def test_mock_transports_skip_dns_so_offline_tests_stay_offline():
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200)))
    assert await ensure_safe_target(client, "https://feeds.example.com/rss", allow_private=False)
