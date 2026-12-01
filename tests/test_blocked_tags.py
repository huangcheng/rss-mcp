"""RSS_MCP_BLOCKED_TAGS: feeds an operator blocks are never fetched or shown.

The soft exclusion (`exclude_tags`) can be lifted by a caller. A blocked tag
cannot be: no argument, tag, subscription id, entry id, or edit reaches the
feed. Blocked and absent look the same to a caller.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

import pytest
from mcp import Client
from test_guard import (  # noqa: F401  (fixtures are shared with test_guard)
    _call,
    _canned_fetch,
    _err,
    _feeds,
    _hosts,
    make_settings,
)

from rss_mcp import server as server_module
from rss_mcp.config import load_settings

BLOCK = ("sensitive",)


async def _seed_then_block(make_settings):
    """Fetch both feeds while nothing is blocked, then serve them with the block on."""
    async with Client(server_module.create_server(make_settings())) as seed:
        ids = await _feeds(seed)
    return ids, make_settings(blocked_tags=BLOCK)


def _entry_id_for(settings, subscription_id: int) -> int:
    from rss_mcp.db import connect_db, init_db

    conn = connect_db(settings)
    init_db(conn)
    try:
        rows = conn.execute(
            "SELECT id FROM entries WHERE subscription_id = ? ORDER BY id", (subscription_id,)
        ).fetchall()
        first = rows[0]
        return int(first["id"] if hasattr(first, "keys") else first[0])
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_blocked_feeds_are_never_fetched_by_any_path(make_settings, monkeypatch):
    fetched: list[str] = []
    real = server_module.fetch_feed

    async def counting(url: str, **kwargs):
        fetched.append(urlsplit(url).hostname)
        return await real(url, **kwargs)

    monkeypatch.setattr(server_module, "fetch_feed", counting)
    ids, settings = await _seed_then_block(make_settings)
    fetched.clear()
    async with Client(server_module.create_server(settings)) as client:
        await client.call_tool("fetch_feed", {})  # bulk refresh, as the scheduler does
        assert "news.example" not in fetched
        assert "safe.example" in fetched

        by_id = await _call(client, "fetch_feed", {"subscription_id": ids["news.example"]})
        assert by_id.is_error and "not found" in _err(by_id)
        assert "news.example" not in fetched


@pytest.mark.asyncio
async def test_blocked_feeds_cannot_be_read_or_opted_into(make_settings):
    ids, settings = await _seed_then_block(make_settings)
    async with Client(server_module.create_server(settings)) as client:
        everything = (await client.call_tool("list_entries", {"exclude_tags": []})).structured_content
        assert "news.example" not in _hosts(everything["entries"])
        assert "safe.example" in _hosts(everything["entries"])

        named = (
            await client.call_tool("list_entries", {"subscription_id": ids["news.example"]})
        ).structured_content
        assert named["entries"] == []
        for args in ({"tag": "sensitive"}, {"tag": "sensitive", "exclude_tags": []}):
            result = (await client.call_tool("list_entries", args)).structured_content
            assert result["entries"] == [], args

        searched = (
            await client.call_tool(
                "search_entries", {"query": "story", "tag": "sensitive", "exclude_tags": []}
            )
        ).structured_content
        assert searched["entries"] == []
        by_feed = (
            await client.call_tool("search_entries", {"query": "story", "subscription_id": ids["news.example"]})
        ).structured_content
        assert by_feed["entries"] == []

        entry_id = _entry_id_for(settings, ids["news.example"])
        read = await _call(client, "read_entry", {"entry_id": entry_id, "mark_read": True})
        assert read.is_error and "not found" in _err(read)
        assert (await client.call_tool("mark_entry", {"entry_ids": [entry_id]})).structured_content == {
            "updated": 0
        }
        assert (await client.call_tool("star_entry", {"entry_ids": [entry_id]})).structured_content == {
            "updated": 0
        }


@pytest.mark.asyncio
async def test_blocked_feeds_are_invisible_to_management_and_digests(make_settings):
    ids, settings = await _seed_then_block(make_settings)
    async with Client(server_module.create_server(settings)) as client:
        subs = (await client.call_tool("list_subscriptions", {})).structured_content["subscriptions"]
        assert [s["id"] for s in subs] == [ids["safe.example"]]
        filtered = (
            await client.call_tool("list_subscriptions", {"tag": "sensitive"})
        ).structured_content["subscriptions"]
        assert filtered == []

        # Cannot be edited (untagging would unblock it) or removed.
        edit = await _call(
            client, "update_subscription", {"subscription_id": ids["news.example"], "tags": []}
        )
        assert edit.is_error and "not found" in _err(edit)
        removed = (
            await client.call_tool("remove_subscription", {"subscription_id": ids["news.example"]})
        ).structured_content
        assert removed == {"ok": False}

        digest = (
            await client.call_tool("get_digest", {"per_feed": 10, "exclude_tags": []})
        ).structured_content
        assert _hosts(digest["entries"]) == {"safe.example"}
        assert digest["withheld"]["excluded_feeds"] == 0

        unread = json.loads((await client.read_resource("rss://entries/unread")).contents[0].text)
        assert _hosts(unread["entries"]) == {"safe.example"}
        feeds = json.loads((await client.read_resource("rss://subscriptions")).contents[0].text)
        assert [s["id"] for s in feeds["subscriptions"]] == [ids["safe.example"]]

        status = (await client.call_tool("server_status")).structured_content
        assert status["failing_feeds"] == []


def test_blocked_tags_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("RSS_MCP_BLOCKED_TAGS", " sensitive, ,sensitive ,adult")
    assert load_settings().blocked_tags == ("sensitive", "adult")
    monkeypatch.delenv("RSS_MCP_BLOCKED_TAGS")
    assert load_settings().blocked_tags == ()
