"""OpenTelemetry: setup gating, no-op safety, span emission."""

from __future__ import annotations

from pathlib import Path

import pytest
from mcp import Client

from rss_mcp.config import Settings


def _settings(**overrides) -> Settings:
    base = dict(db_path=Path("/tmp/otel-test.db"), user_agent="rss-mcp/test")
    base.update(overrides)
    return Settings(**base)


def test_setup_telemetry_disabled_without_endpoint():
    from rss_mcp.telemetry import setup_telemetry

    assert setup_telemetry(_settings()) is False


def test_setup_telemetry_active_with_endpoint_and_extra():
    import subprocess
    import sys
    import textwrap

    # set_tracer_provider is a process-global singleton; run the real setup
    # in a subprocess so it cannot leak an OTLP exporter into this process.
    code = textwrap.dedent(
        """
        from pathlib import Path
        from rss_mcp.config import Settings
        from rss_mcp.telemetry import setup_telemetry
        s = Settings(db_path=Path("/tmp/otel-test.db"), user_agent="t",
                     otel_otlp_endpoint="http://127.0.0.1:43210/v1/traces")
        print(setup_telemetry(s))
        """
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "True"


@pytest.mark.asyncio
async def test_spans_are_noops_without_provider(server_settings, monkeypatch):
    # Default (no endpoint): spans no-op, tools still work.
    from rss_mcp import server
    from rss_mcp.feed_client import FetchResult

    async def fake_fetch(url: str, **kwargs) -> FetchResult:
        return FetchResult(
            status="ok", entries=[], etag=None, last_modified=None,
            feed_title=None, error=None,
        )

    monkeypatch.setattr(server, "fetch_feed", fake_fetch)
    async with Client(server.create_server(server_settings)) as client:
        sub = await client.call_tool("add_subscription", {"url": "https://noop.example/feed"})
        result = await client.call_tool("fetch_feed", {"subscription_id": sub.structured_content["id"]})
    assert result.structured_content["results"][0]["status"] == "ok"


@pytest.mark.asyncio
async def test_feed_fetch_span_emitted_with_attributes(server_settings, monkeypatch, span_exporter):
    from rss_mcp import server
    from rss_mcp.feed_client import FetchResult

    async def fake_fetch(url: str, **kwargs) -> FetchResult:
        return FetchResult(
            status="ok", entries=[], etag=None, last_modified=None,
            feed_title=None, error=None,
        )

    monkeypatch.setattr(server, "fetch_feed", fake_fetch)
    async with Client(server.create_server(server_settings)) as client:
        sub = await client.call_tool("add_subscription", {"url": "https://span.example/feed"})
        result = await client.call_tool("fetch_feed", {"subscription_id": sub.structured_content["id"]})
    assert result.structured_content["results"][0]["status"] == "ok"

    feed_spans = [s for s in span_exporter if s.name == "rss.feed_fetch"]
    assert len(feed_spans) == 1
    attributes = dict(feed_spans[0].attributes)
    assert attributes["rss.feed.host"] == "span.example"
    assert attributes["rss.fetch.status"] == "ok"
    assert attributes["rss.subscription.id"] == sub.structured_content["id"]
    assert attributes["rss.fetch.upserted"] == 0


@pytest.fixture
def span_exporter():
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    spans: list = []

    class CapturingExporter:
        def export(self, span_batch):
            spans.extend(span_batch)
            return 0

        def shutdown(self):
            return None

    # set_tracer_provider is once-per-process: attach a processor to the
    # existing global provider when a previous test already installed one.
    current = trace.get_tracer_provider()
    if isinstance(current, TracerProvider):
        provider = current
    else:
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    processor = SimpleSpanProcessor(CapturingExporter())
    provider.add_span_processor(processor)
    try:
        yield spans
    finally:
        processor.shutdown()


@pytest.mark.asyncio
async def test_feed_fetch_error_span_attributes(server_settings, monkeypatch, span_exporter):
    from rss_mcp import server
    from rss_mcp.feed_client import FetchResult

    async def failing_fetch(url: str, **kwargs) -> FetchResult:
        return FetchResult(
            status="error", entries=[], etag=None, last_modified=None,
            feed_title=None, error="HTTP 502",
        )

    monkeypatch.setattr(server, "fetch_feed", failing_fetch)
    async with Client(server.create_server(server_settings)) as client:
        sub = await client.call_tool("add_subscription", {"url": "https://fail.example/feed"})
        result = await client.call_tool("fetch_feed", {"subscription_id": sub.structured_content["id"]})
    assert result.structured_content["results"][0]["status"] == "error"

    feed_spans = [s for s in span_exporter if s.name == "rss.feed_fetch"]
    assert len(feed_spans) == 1
    attributes = dict(feed_spans[0].attributes)
    assert attributes["rss.fetch.status"] == "error"
    assert attributes["rss.fetch.error"] == "HTTP 502"


@pytest.mark.asyncio
async def test_refresh_all_span_with_round_attributes(server_settings, monkeypatch, span_exporter):
    from rss_mcp import server
    from rss_mcp.feed_client import FetchResult

    async def fake_fetch(url: str, **kwargs) -> FetchResult:
        return FetchResult(
            status="ok", entries=[], etag=None, last_modified=None,
            feed_title=None, error=None,
        )

    monkeypatch.setattr(server, "fetch_feed", fake_fetch)
    async with Client(server.create_server(server_settings)) as client:
        await client.call_tool("add_subscription", {"url": "https://round.example/feed"})
        summary = await client.call_tool("fetch_feed", {})
    assert summary.structured_content["ok"] == 1

    round_spans = [s for s in span_exporter if s.name == "rss.refresh_all"]
    assert len(round_spans) == 1
    attributes = dict(round_spans[0].attributes)
    assert attributes["rss.round.total"] == 1
    assert attributes["rss.round.ok"] == 1
    assert attributes["rss.round.upserted"] == 0


def test_setup_telemetry_missing_extra_degrades_to_false(monkeypatch, caplog):
    import builtins
    import importlib

    from rss_mcp.telemetry import setup_telemetry

    real_import = builtins.__import__

    def blocked_import(name, *args, **kwargs):
        if name.startswith("opentelemetry.exporter") or name.startswith("opentelemetry.sdk"):
            raise ImportError(f"blocked for test: {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked_import)
    importlib.reload(importlib.import_module("rss_mcp.telemetry"))
    settings = _settings(otel_otlp_endpoint="http://127.0.0.1:43210/v1/traces")
    with caplog.at_level("WARNING"):
        assert setup_telemetry(settings) is False
    assert "otel extra is not installed" in caplog.text


def test_setup_telemetry_registers_provider():
    import subprocess
    import sys
    import textwrap

    code = textwrap.dedent(
        """
        from pathlib import Path
        from rss_mcp.config import Settings
        from rss_mcp.telemetry import setup_telemetry, shutdown_telemetry
        s = Settings(db_path=Path("/tmp/otel-test.db"), user_agent="t",
                     otel_otlp_endpoint="http://127.0.0.1:43210/v1/traces")
        ok = setup_telemetry(s)
        from opentelemetry import trace
        print(ok, type(trace.get_tracer_provider()).__name__)
        shutdown_telemetry()
        """
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "True TracerProvider" in out.stdout


@pytest.mark.asyncio
async def test_httpx_spans_redact_url_secrets(span_exporter):
    import asyncio

    import httpx

    pytest.importorskip("opentelemetry.instrumentation.httpx")
    from rss_mcp.telemetry import _instrument_httpx, shutdown_telemetry

    # The instrumentation wraps the real AsyncHTTPTransport method, so a
    # MockTransport would never produce a span; answer on a real socket instead.
    async def handle(reader, writer):
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\nConnection: close\r\n\r\nx")
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        assert _instrument_httpx() is True
        async with httpx.AsyncClient() as client:
            # url_guard keys its DNS check on this exact type; instrumentation
            # must not swap the transport out from under it.
            assert isinstance(client._transport, httpx.AsyncHTTPTransport)
            await client.get(
                f"http://user:pw@127.0.0.1:{port}/p/a?token=SECRET#frag",
                headers={"X-Api-Key": "key-secret"},
            )
    finally:
        server.close()
        shutdown_telemetry()
    client_spans = [s for s in span_exporter if s.kind.name == "CLIENT"]
    assert [s.name for s in client_spans] == ["GET"]
    attributes = dict(client_spans[0].attributes)
    assert attributes["http.url"] == f"http://127.0.0.1:{port}/p/a"
    assert attributes["http.status_code"] == 200
    dumped = repr(attributes)
    for secret in ("SECRET", "pw", "key-secret", "X-Api-Key", "#frag"):
        assert secret not in dumped


@pytest.mark.asyncio
async def test_redact_hook_covers_both_semconv_spellings():
    import httpx

    from rss_mcp.telemetry import _redact_request_url

    class FakeSpan:
        def __init__(self, **attributes):
            self.attributes = dict(attributes)

        def set_attribute(self, key, value):
            self.attributes[key] = value

    request = httpx.Request("GET", "https://user:pw@feeds.example:8443/p/a?token=SECRET#frag")
    old = FakeSpan(
        **{"http.method": "GET", "http.url": "https://user:pw@feeds.example:8443/p/a?token=SECRET#frag"}
    )
    await _redact_request_url(old, request)
    assert old.attributes["http.url"] == "https://feeds.example:8443/p/a"

    # OTEL_SEMCONV_STABILITY_OPT_IN=http records url.full plus url.query.
    new = FakeSpan(
        **{
            "url.full": "https://feeds.example:8443/p/a?token=SECRET#frag",
            "url.query": "token=SECRET",
            "url.scheme": "https",
        }
    )
    await _redact_request_url(new, request)
    assert new.attributes == {"url.full": "https://feeds.example:8443/p/a", "url.scheme": "https"}


def test_instrument_httpx_missing_package_degrades(monkeypatch, caplog):
    import builtins

    from rss_mcp import telemetry

    real_import = builtins.__import__

    def blocked_import(name, *args, **kwargs):
        if name.startswith("opentelemetry.instrumentation"):
            raise ImportError(f"blocked for test: {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked_import)
    monkeypatch.setattr(telemetry, "_httpx_instrumentor", None)
    with caplog.at_level("WARNING"):
        assert telemetry._instrument_httpx() is False
    assert "opentelemetry-instrumentation-httpx is missing" in caplog.text


def test_load_settings_otel_endpoint(monkeypatch):
    from rss_mcp.config import load_settings

    monkeypatch.setenv("RSS_MCP_OTEL_OTLP_ENDPOINT", " http://obs-tempo:43210/v1/traces ")
    assert load_settings().otel_otlp_endpoint == "http://obs-tempo:43210/v1/traces"
    monkeypatch.setenv("RSS_MCP_OTEL_OTLP_ENDPOINT", "   ")
    assert load_settings().otel_otlp_endpoint is None