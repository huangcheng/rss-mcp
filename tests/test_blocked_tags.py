"""RSS_MCP_BLOCKED_TAGS: feeds an operator blocks are never fetched or shown.

No argument, tag, subscription id, entry id, or edit reaches a blocked feed.
Blocked and absent look the same to a caller.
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
        everything = (await client.call_tool("list_entries", {})).structured_content
        assert "news.example" not in _hosts(everything["entries"])
        assert "safe.example" in _hosts(everything["entries"])

        named = (
            await client.call_tool("list_entries", {"subscription_id": ids["news.example"]})
        ).structured_content
        assert named["entries"] == []
        by_tag = (await client.call_tool("list_entries", {"tag": "sensitive"})).structured_content
        assert by_tag["entries"] == []

        searched = (
            await client.call_tool("search_entries", {"query": "story", "tag": "sensitive"})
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

        digest = (await client.call_tool("get_digest", {"per_feed": 10})).structured_content
        assert _hosts(digest["entries"]) == {"safe.example"}
        assert "excluded_feeds" not in digest["withheld"]

        unread = json.loads((await client.read_resource("rss://entries/unread")).contents[0].text)
        assert _hosts(unread["entries"]) == {"safe.example"}
        feeds = json.loads((await client.read_resource("rss://subscriptions")).contents[0].text)
        assert [s["id"] for s in feeds["subscriptions"]] == [ids["safe.example"]]

        status = (await client.call_tool("server_status")).structured_content
        assert status["failing_feeds"] == []


@pytest.mark.asyncio
async def test_catch_up_sweeps_leave_blocked_feeds_unread(make_settings):
    ids, settings = await _seed_then_block(make_settings)
    async with Client(server_module.create_server(settings)) as client:
        swept = (await client.call_tool("mark_entry", {"all": True})).structured_content
        assert swept["updated"] == 3
        unread = {
            s["id"]: s["unread_count"]
            for s in (await client.call_tool("list_subscriptions")).structured_content["subscriptions"]
        }
        assert unread == {ids["safe.example"]: 0}

    # Lift the block on the same database: the blocked feed was never swept.
    async with Client(server_module.create_server(make_settings())) as client:
        unblocked = {
            s["id"]: s["unread_count"]
            for s in (await client.call_tool("list_subscriptions")).structured_content["subscriptions"]
        }
        assert unblocked[ids["news.example"]] == 3


def test_blocked_tags_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("RSS_MCP_BLOCKED_TAGS", " sensitive, ,sensitive ,adult")
    assert load_settings().blocked_tags == ("sensitive", "adult")
    monkeypatch.delenv("RSS_MCP_BLOCKED_TAGS")
    assert load_settings().blocked_tags == ()


@pytest.mark.asyncio
async def test_blocked_feeds_stay_out_of_exports_and_duplicate_echoes(make_settings):
    ids, settings = await _seed_then_block(make_settings)
    async with Client(server_module.create_server(settings)) as client:
        exported = (await client.call_tool("export_opml")).structured_content["opml"]
        assert "safe.example" in exported
        assert "news.example" not in exported and "sensitive" not in exported

        # Re-adding a blocked feed's URL answers like an unknown feed: none of
        # its stored record (tags, headers, last error) comes back.
        echoed = await _call(client, "add_subscription", {"url": "https://news.example/feed.xml"})
        assert echoed.is_error and "not found" in _err(echoed)
        assert "sensitive" not in _err(echoed)

        status = (await client.call_tool("server_status")).structured_content
        assert {key: status["database"][key] for key in (
            "subscriptions", "entries", "unread", "starred", "filtered", "held", "duplicates_hidden"
        )} == {
            "subscriptions": 1,
            "entries": 3,
            "unread": 3,
            "starred": 0,
            "filtered": 0,
            "held": 0,
            "duplicates_hidden": 0,
        }


@pytest.mark.asyncio
async def test_blocked_entries_cannot_be_held_or_released(make_settings):
    ids, settings = await _seed_then_block(make_settings)
    entry_id = _entry_id_for(settings, ids["news.example"])
    async with Client(server_module.create_server(settings)) as client:
        held = (await client.call_tool("hold_entry", {"entry_ids": [entry_id]})).structured_content
        assert held == {"held": 0, "matched": 0}
        released = (
            await client.call_tool("release_entry", {"entry_ids": [entry_id]})
        ).structured_content
        assert released == {"released": 0}
        # The batch door answers like the id door: nothing delivered, nothing held.
        missing = await _call(client, "hold_entry", {"batch": "2026-11-20T00:00:00Z"})
        assert missing.is_error and "no entries were delivered" in _err(missing)


@pytest.mark.asyncio
async def test_batch_holds_skip_entries_later_blocked(make_settings):
    async with Client(server_module.create_server(make_settings())) as seed:
        await _feeds(seed)
        batch = (await seed.call_tool("get_digest", {"per_feed": 10})).structured_content["batch"]
    async with Client(server_module.create_server(make_settings(blocked_tags=BLOCK))) as client:
        held = (await client.call_tool("hold_entry", {"batch": batch})).structured_content
        assert held == {"held": 3, "matched": 3}
        reviewed = (await client.call_tool("list_entries", {"held_only": True})).structured_content
        assert _hosts(reviewed["entries"]) == {"safe.example"}
    # Lifting the block shows the blocked feed's entries were never held.
    async with Client(server_module.create_server(make_settings())) as client:
        reviewed = (await client.call_tool("list_entries", {"held_only": True})).structured_content
        assert _hosts(reviewed["entries"]) == {"safe.example"}


@pytest.mark.asyncio
async def test_object_shaped_tags_withhold_on_every_engine(make_settings):
    """A backup written before import validation may hold a JSON object in the
    tags column; both the Python view and each engine's SQL must read its keys
    as tags and keep withholding, instead of failing the query."""
    from rss_mcp.db import connect_db, init_db

    # Seed while nothing is blocked (add_subscription refuses blocked feeds),
    # then corrupt the tags column behind the store's back like an old backup.
    ids, settings = await _seed_then_block(make_settings)
    conn = connect_db(settings)
    init_db(conn)
    conn.execute(
        "UPDATE subscriptions SET tags = ? WHERE id = ?", ('{"sensitive": 1}', ids["news.example"])
    )
    conn.commit()
    conn.close()
    async with Client(server_module.create_server(settings)) as client:
        listed = (await client.call_tool("list_entries")).structured_content["entries"]
        assert _hosts(listed) == {"safe.example"}
        found = (
            await client.call_tool("search_entries", {"query": "Story"})
        ).structured_content["entries"]
        assert _hosts(found) == {"safe.example"}
        visible = (await client.call_tool("list_subscriptions")).structured_content["subscriptions"]
        assert ids["news.example"] not in {sub["id"] for sub in visible}
