"""OpenTelemetry setup: OTLP trace export when an endpoint is configured.

The MCP SDK already wraps every inbound request in a span via its built-in
OpenTelemetryMiddleware (opentelemetry-api is a hard SDK dependency). This
module only installs a TracerProvider with an OTLP exporter; without an
endpoint — or without the [otel] extra installed — all spans stay no-ops.
Outbound feed and article fetches additionally get httpx client spans, with
the URL cut down to scheme, host, port and path.
"""

from __future__ import annotations

import logging
from typing import Any

from rss_mcp import __version__
from rss_mcp.config import Settings

logger = logging.getLogger("rss_mcp")

_provider = None
_httpx_instrumentor = None


async def _redact_request_url(span: Any, request: Any) -> None:
    """Keep everything but scheme, host, port and path out of the trace.

    The instrumentation records the whole URL — query and fragment included —
    and private feed URLs carry tokens in the query. Runs after the span is
    created, so it overwrites what was recorded, in either semantic-convention
    spelling (http.url today; url.full plus url.query under the HTTP opt-in).
    A None attribute value is stored rather than removed, so the query and
    fragment attributes are deleted outright.
    """
    safe = str(request.url.copy_with(username=None, password=None, query=None, fragment=None))
    attributes = getattr(span, "attributes", None)
    for name in ("http.url", "url.full"):
        if attributes is not None and name in attributes:
            span.set_attribute(name, safe)
    for name in ("url.query", "url.fragment"):
        if attributes is not None and name in attributes:
            del attributes[name]


def _instrument_httpx() -> bool:
    """Client spans for every outbound httpx request; False when the package is absent."""
    global _httpx_instrumentor
    if _httpx_instrumentor is not None:
        return True
    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    except ImportError:
        logger.warning(
            "RSS_MCP_OTEL_OTLP_ENDPOINT is set but opentelemetry-instrumentation-httpx is missing; "
            "outbound HTTP spans stay off (pip install rss-mcp-server[otel])"
        )
        return False
    instrumentor = HTTPXClientInstrumentor()
    # Only the async hook is consulted on the AsyncClient path.
    instrumentor.instrument(async_request_hook=_redact_request_url)
    _httpx_instrumentor = instrumentor
    return True


def setup_telemetry(settings: Settings) -> bool:
    """Install the OTLP TracerProvider; returns True when trace export is active."""
    global _provider
    endpoint = settings.otel_otlp_endpoint
    if not endpoint:
        return False
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        logger.warning(
            "RSS_MCP_OTEL_OTLP_ENDPOINT is set but the otel extra is not installed; "
            "spans stay no-ops (pip install rss-mcp-server[otel])"
        )
        return False
    resource = Resource.create(
        {"service.name": "rss-mcp", "service.version": __version__}
    )
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    trace.set_tracer_provider(provider)
    _provider = provider
    _instrument_httpx()
    logger.info("OpenTelemetry trace export enabled -> %s", endpoint)
    return True


def shutdown_telemetry() -> None:
    """Flush queued spans; without this the batch's tail is lost on exit."""
    global _provider, _httpx_instrumentor
    if _httpx_instrumentor is not None:
        _httpx_instrumentor.uninstrument()
        _httpx_instrumentor = None
    if _provider is not None:
        _provider.shutdown()
        _provider = None
