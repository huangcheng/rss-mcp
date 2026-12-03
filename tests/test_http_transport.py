from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
import uvicorn
from mcp import Client

from rss_mcp.config import Settings

from test_server_tools import TOOL_NAMES


class _RunRecorder:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def run(self, **kwargs) -> None:
        self.calls.append(kwargs)


def test_main_defaults_to_stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    from rss_mcp import server

    recorder = _RunRecorder()
    monkeypatch.setattr(server, "create_server", lambda settings: recorder)
    server.main([])
    assert recorder.calls == [{}]


def _patch_http_main(monkeypatch: pytest.MonkeyPatch) -> dict:
    from rss_mcp import server

    recorded: dict = {}
    sentinel_app = object()
    monkeypatch.setattr(server, "create_server", lambda settings: "server-instance")

    def fake_build(server_arg, settings_arg, *, path, host):
        recorded["build"] = {"server": server_arg, "path": path, "host": host}
        return sentinel_app

    def fake_run(app, **kwargs):
        recorded["run"] = {"app": app, **kwargs}

    monkeypatch.setattr(server, "build_http_app", fake_build)
    monkeypatch.setattr(uvicorn, "run", fake_run)
    recorded["sentinel"] = sentinel_app
    return recorded


def test_main_streamable_http_passes_host_port_path(monkeypatch: pytest.MonkeyPatch) -> None:
    from rss_mcp import server

    monkeypatch.setenv("RSS_MCP_AUTH_TOKEN", "sekrit")
    recorded = _patch_http_main(monkeypatch)
    server.main(
        [
            "--transport",
            "streamable-http",
            "--host",
            "0.0.0.0",
            "--port",
            "9123",
            "--path",
            "/rss",
        ]
    )
    assert recorded["build"] == {"server": "server-instance", "path": "/rss", "host": "0.0.0.0"}
    assert recorded["run"] == {"app": recorded["sentinel"], "host": "0.0.0.0", "port": 9123}


def test_main_refuses_an_open_public_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    """No token on a non-loopback bind is a deployment mistake; the fix is a
    token, a loopback bind, or an explicit acknowledgement for a proxy front."""
    from rss_mcp import server

    recorded = _patch_http_main(monkeypatch)
    for name in ("RSS_MCP_AUTH_TOKEN", "RSS_MCP_AUTH_TOKENS", "RSS_MCP_ALLOW_UNAUTH"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit, match="RSS_MCP_ALLOW_UNAUTH"):
        server.main(["--transport", "streamable-http", "--host", "0.0.0.0"])
    assert "build" not in recorded

    monkeypatch.setenv("RSS_MCP_ALLOW_UNAUTH", "1")
    server.main(["--transport", "streamable-http", "--host", "0.0.0.0"])
    assert recorded["build"]["host"] == "0.0.0.0"


def test_main_serves_loopback_without_a_token(monkeypatch: pytest.MonkeyPatch) -> None:
    from rss_mcp import server

    recorded = _patch_http_main(monkeypatch)
    for name in ("RSS_MCP_AUTH_TOKEN", "RSS_MCP_AUTH_TOKENS", "RSS_MCP_ALLOW_UNAUTH"):
        monkeypatch.delenv(name, raising=False)
    server.main(["--transport", "streamable-http", "--host", "127.0.0.1"])
    assert recorded["build"]["host"] == "127.0.0.1"
    assert recorded["run"] == {"app": recorded["sentinel"], "host": "127.0.0.1", "port": 8000}


def test_main_streamable_http_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    from rss_mcp import server

    recorded = _patch_http_main(monkeypatch)
    server.main(["--transport", "streamable-http"])
    assert recorded["build"] == {"server": "server-instance", "path": "/mcp", "host": "127.0.0.1"}
    assert recorded["run"] == {"app": recorded["sentinel"], "host": "127.0.0.1", "port": 8000}


def test_main_rejects_unknown_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    from rss_mcp import server

    def fail(settings) -> _RunRecorder:
        pytest.fail("create_server must not run for an invalid transport")

    monkeypatch.setattr(server, "create_server", fail)
    with pytest.raises(SystemExit) as exc:
        server.main(["--transport", "sse"])
    assert exc.value.code == 2


@asynccontextmanager
async def _http_endpoint(settings: Settings) -> AsyncIterator[str]:
    from rss_mcp.server import create_server

    app = create_server(settings).streamable_http_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
    uvicorn_server = uvicorn.Server(config)
    thread = threading.Thread(target=uvicorn_server.run, daemon=True)
    thread.start()
    try:
        async with asyncio.timeout(10):
            while not uvicorn_server.started:
                await asyncio.sleep(0.01)
        port = uvicorn_server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        uvicorn_server.should_exit = True
        thread.join(timeout=10)


@pytest.mark.asyncio
async def test_streamable_http_serves_tools_end_to_end(server_settings: Settings) -> None:
    async with _http_endpoint(server_settings) as url:
        async with Client(url) as client:
            listed = await client.list_tools()
            added = await client.call_tool(
                "add_subscription",
                {"url": "https://example.com/http.xml", "title": "HTTP"},
            )
            subs = await client.call_tool("list_subscriptions", {})

    assert [tool.name for tool in listed.tools] == TOOL_NAMES
    assert added.is_error is False
    assert added.structured_content["url"] == "https://example.com/http.xml"
    assert subs.is_error is False
    assert subs.structured_content["subscriptions"][0]["title"] == "HTTP"
    assert server_settings.db_path.is_file()


_MODERN_META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
    "io.modelcontextprotocol/clientInfo": {"name": "pytest", "version": "0"},
}


def _modern_headers(method: str, name: str | None = None) -> dict[str, str]:
    headers = {
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": method,
        "Accept": "application/json, text/event-stream",
    }
    if name is not None:
        headers["Mcp-Name"] = name
    return headers


@pytest.mark.asyncio
async def test_modern_era_serves_tools_per_request_without_session(
    server_settings: Settings,
) -> None:
    # 2026-07-28: one self-contained POST per request, _meta envelope, no
    # initialize handshake and no Mcp-Session-Id.
    async with _http_endpoint(server_settings) as url:
        async with httpx.AsyncClient() as http:
            listed = await http.post(
                url,
                headers=_modern_headers("tools/list"),
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/list",
                    "params": {"_meta": _MODERN_META},
                },
            )
            called = await http.post(
                url,
                headers=_modern_headers("tools/call", "add_subscription"),
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "add_subscription",
                        "arguments": {"url": "https://example.com/modern.xml"},
                        "_meta": _MODERN_META,
                    },
                },
            )

    assert listed.status_code == 200
    assert listed.headers["content-type"].startswith("application/json")
    assert "mcp-session-id" not in listed.headers
    assert [tool["name"] for tool in listed.json()["result"]["tools"]] == TOOL_NAMES
    assert called.status_code == 200
    assert (
        called.json()["result"]["structuredContent"]["url"]
        == "https://example.com/modern.xml"
    )
    assert server_settings.db_path.is_file()


@pytest.mark.asyncio
async def test_a_token_can_be_limited_to_a_tool_allowlist(server_settings: Settings) -> None:
    """RSS_MCP_TOKEN_TOOLS keys an allowlist by the token's fingerprint; a
    call outside it is refused and tools/list only advertises its own tools."""
    import hashlib
    from dataclasses import replace

    worker, full = "worker-token", "full-token"
    fingerprint = hashlib.sha256(worker.encode()).hexdigest()[:12]
    settings = replace(
        server_settings,
        auth_tokens=(full, worker),
        token_tools={fingerprint: ("list_subscriptions", "fetch_feed")},
    )

    def call(tool: str, arguments: dict, token: str) -> dict:
        return {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments, "_meta": _MODERN_META},
        }

    async with _http_endpoint(settings) as url:
        async with httpx.AsyncClient() as http:
            worker_headers = {**_modern_headers("tools/list"), "Authorization": f"Bearer {worker}"}
            listed = await http.post(
                url,
                headers=worker_headers,
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": _MODERN_META}},
            )
            refused = await http.post(
                url,
                headers={
                    **_modern_headers("tools/call", "add_subscription"),
                    "Authorization": f"Bearer {worker}",
                },
                json=call("add_subscription", {"url": "https://example.com/x.xml"}, worker),
            )
            allowed = await http.post(
                url,
                headers={
                    **_modern_headers("tools/call", "list_subscriptions"),
                    "Authorization": f"Bearer {worker}",
                },
                json=call("list_subscriptions", {}, worker),
            )
            full_mode = await http.post(
                url,
                headers={**_modern_headers("tools/list"), "Authorization": f"Bearer {full}"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": _MODERN_META}},
            )

    assert [tool["name"] for tool in listed.json()["result"]["tools"]] == [
        "list_subscriptions",
        "fetch_feed",
    ]
    assert refused.json()["result"]["isError"] is True
    assert "tool not permitted" in refused.json()["result"]["content"][0]["text"]
    assert allowed.json()["result"]["isError"] is False
    assert [tool["name"] for tool in full_mode.json()["result"]["tools"]] == TOOL_NAMES


@pytest.mark.asyncio
async def test_modern_era_rejects_mismatched_headers_and_unsupported_version(
    server_settings: Settings,
) -> None:
    # Spec MUSTs: header/body mismatch -> 400 + -32020 HeaderMismatch;
    # unserved version -> 400 + -32022 listing supported versions.
    async with _http_endpoint(server_settings) as url:
        async with httpx.AsyncClient() as http:
            mismatch = await http.post(
                url,
                headers=_modern_headers("tools/call", "wrong_name"),
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "add_subscription",
                        "arguments": {"url": "https://example.com/mismatch.xml"},
                        "_meta": _MODERN_META,
                    },
                },
            )
            unsupported = await http.post(
                url,
                headers={
                    **_modern_headers("tools/list"),
                    "MCP-Protocol-Version": "1999-01-01",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/list",
                    "params": {
                        "_meta": {
                            **_MODERN_META,
                            "io.modelcontextprotocol/protocolVersion": "1999-01-01",
                        }
                    },
                },
            )

    assert mismatch.status_code == 400
    assert mismatch.json()["error"]["code"] == -32020
    assert unsupported.status_code == 400
    error = unsupported.json()["error"]
    assert error["code"] == -32022
    assert "2026-07-28" in error["data"]["supported"]


@pytest.mark.asyncio
async def test_bearer_token_gates_both_protocol_eras(server_settings: Settings) -> None:
    guarded = Settings(
        db_path=server_settings.db_path,
        user_agent=server_settings.user_agent,
        auth_token="sekrit-token",
    )
    list_body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/list",
        "params": {"_meta": _MODERN_META},
    }
    async with _http_endpoint(guarded) as url:
        async with httpx.AsyncClient() as http:
            anonymous = await http.post(url, headers=_modern_headers("tools/list"), json=list_body)
            wrong = await http.post(
                url,
                headers={**_modern_headers("tools/list"), "Authorization": "Bearer nope"},
                json=list_body,
            )
            allowed = await http.post(
                url,
                headers={**_modern_headers("tools/list"), "Authorization": "Bearer sekrit-token"},
                json=list_body,
            )
            legacy = await http.post(
                url,
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": "Bearer sekrit-token",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest", "version": "0"},
                    },
                },
            )

    assert anonymous.status_code == 401
    assert wrong.status_code == 401
    assert allowed.status_code == 200
    assert [tool["name"] for tool in allowed.json()["result"]["tools"]] == TOOL_NAMES
    assert legacy.status_code == 200
    assert "mcp-session-id" in legacy.headers