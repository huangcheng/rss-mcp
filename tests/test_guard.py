"""Withholding content a downstream model may reject: tag exclusion and entry holds.

DashScope answers `data_inspection_failed` for a whole request when any part of
the input trips its filter, and the digest then sits in the conversation for
every later turn. These tests pin the two levers: feeds carrying a tag can be
left out of aggregate views (by default, via the server setting), and single
entries can be held back, individually or as the whole digest delivery.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from mcp import Client

from rss_mcp import server as server_module
from rss_mcp.config import Settings, load_settings
from rss_mcp.feed_client import FetchResult
from rss_mcp.models import EntryInput


@pytest.fixture(params=["sqlite", "postgres"])
def make_settings(request, tmp_path: Path):
    if request.param == "sqlite":
        base = {"db_path": tmp_path / "rss.db", "user_agent": "rss-mcp/test"}
    else:
        pg_url = request.getfixturevalue("pg_url")
        import psycopg

        with psycopg.connect(pg_url, autocommit=True) as conn:
            conn.execute("DROP SCHEMA public CASCADE")
            conn.execute("CREATE SCHEMA public")
        base = {"db_path": tmp_path / "unused.db", "user_agent": "rss-mcp/test", "db_url": pg_url}

    def build(**overrides) -> Settings:
        return Settings(**{**base, **overrides})

    return build


@pytest.fixture(autouse=True)
def _canned_fetch(monkeypatch):
    async def fake_fetch(url: str, **_kwargs) -> FetchResult:
        host = urlsplit(url).hostname
        entries = [
            EntryInput(
                guid=f"{host}#{i}",
                url=f"https://{host}/post/{i}",
                title=f"{host} story {i}",
                summary=f"summary of {host} story {i}",
                published_at=f"2026-11-{20 + i:02d}T00:00:00Z",
            )
            for i in range(3)
        ]
        return FetchResult(
            status="ok", entries=entries, etag=None, last_modified=None, feed_title=host, error=None
        )

    monkeypatch.setattr(server_module, "fetch_feed", fake_fetch)


async def _call(client: Client, name: str, args: dict | None = None):
    return await client.call_tool(name, args or {})


def _err(result) -> str:
    return "".join(getattr(part, "text", "") for part in result.content)


async def _feeds(client: Client) -> dict[str, int]:
    """news.example (tag news) and safe.example (tag tech), both fetched."""
    ids = {}
    for host, tag in (("news.example", "sensitive"), ("safe.example", "tech")):
        sub = (
            await client.call_tool(
                "add_subscription", {"url": f"https://{host}/feed.xml", "tags": [tag]}
            )
        ).structured_content
        await client.call_tool("fetch_feed", {"subscription_id": sub["id"]})
        ids[host] = sub["id"]
    return ids


def _hosts(entries: list[dict]) -> set[str]:
    return {urlsplit(e["url"]).hostname for e in entries}


# --- tag exclusion ----------------------------------------------------------


@pytest.mark.asyncio
async def test_exclude_tags_withholds_feeds_from_aggregate_views(make_settings):
    async with Client(server_module.create_server(make_settings())) as client:
        ids = await _feeds(client)

        for name, args in (
            ("list_entries", {"exclude_tags": ["sensitive"]}),
            ("search_entries", {"query": "story", "exclude_tags": ["sensitive"]}),
            ("get_digest", {"exclude_tags": ["sensitive"], "per_feed": 10}),
        ):
            payload = (await client.call_tool(name, args)).structured_content
            assert _hosts(payload["entries"]) == {"safe.example"}, name

        # Naming the feed, or the tag, is an explicit opt-in.
        by_feed = (
            await client.call_tool(
                "list_entries", {"subscription_id": ids["news.example"], "exclude_tags": ["sensitive"]}
            )
        ).structured_content
        assert _hosts(by_feed["entries"]) == {"news.example"}
        by_tag = (
            await client.call_tool("list_entries", {"tag": "sensitive", "exclude_tags": ["sensitive"]})
        ).structured_content
        assert _hosts(by_tag["entries"]) == {"news.example"}
        # An empty list withholds nothing.
        everything = (await client.call_tool("list_entries", {"exclude_tags": []})).structured_content
        assert _hosts(everything["entries"]) == {"news.example", "safe.example"}


@pytest.mark.asyncio
async def test_server_default_exclude_tags_apply_until_a_caller_opts_in(make_settings):
    settings = make_settings(default_exclude_tags=("sensitive",))
    async with Client(server_module.create_server(settings)) as client:
        await _feeds(client)

        default_view = (await client.call_tool("list_entries")).structured_content
        assert _hosts(default_view["entries"]) == {"safe.example"}
        digest = (await client.call_tool("get_digest", {"per_feed": 10})).structured_content
        assert _hosts(digest["entries"]) == {"safe.example"}
        assert digest["withheld"]["excluded_tags"] == ["sensitive"]
        assert digest["withheld"]["excluded_feeds"] == 1
        resource = json.loads((await client.read_resource("rss://entries/unread")).contents[0].text)
        assert _hosts(resource["entries"]) == {"safe.example"}

        opted_in = (await client.call_tool("list_entries", {"exclude_tags": []})).structured_content
        assert "news.example" in _hosts(opted_in["entries"])
        # The feed is still managed normally.
        subs = (await client.call_tool("list_subscriptions")).structured_content["subscriptions"]
        assert len(subs) == 2


def test_default_exclude_tags_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("RSS_MCP_DEFAULT_EXCLUDE_TAGS", " sensitive, adult ,,sensitive")
    assert load_settings().default_exclude_tags == ("sensitive", "adult")
    monkeypatch.delenv("RSS_MCP_DEFAULT_EXCLUDE_TAGS")
    assert load_settings().default_exclude_tags == ()


@pytest.mark.asyncio
async def test_catch_up_sweeps_leave_withheld_feeds_unread(make_settings):
    settings = make_settings(default_exclude_tags=("sensitive",))
    async with Client(server_module.create_server(settings)) as client:
        ids = await _feeds(client)

        swept = (await client.call_tool("mark_entry", {"all": True})).structured_content
        assert swept["updated"] == 3
        unread = {
            s["id"]: s["unread_count"]
            for s in (await client.call_tool("list_subscriptions")).structured_content["subscriptions"]
        }
        assert unread[ids["safe.example"]] == 0
        assert unread[ids["news.example"]] == 3

        everything = (
            await client.call_tool("mark_entry", {"all": True, "exclude_tags": []})
        ).structured_content
        assert everything["updated"] == 3


# --- holds ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_held_entry_disappears_everywhere_but_stays_readable(make_settings):
    async with Client(server_module.create_server(make_settings())) as client:
        ids = await _feeds(client)
        listed = (
            await client.call_tool("list_entries", {"subscription_id": ids["news.example"]})
        ).structured_content["entries"]
        target = listed[0]

        held = (
            await client.call_tool("hold_entry", {"entry_ids": [target["id"]], "reason": "rejected by filter"})
        ).structured_content
        assert held == {"held": 1, "matched": 1}

        for name, args in (
            ("list_entries", {"subscription_id": ids["news.example"]}),
            ("list_entries", {}),
            ("search_entries", {"query": target["title"]}),
            ("get_digest", {"per_feed": 10, "include_delivered": True}),
        ):
            payload = (await client.call_tool(name, args)).structured_content
            assert target["id"] not in {e["id"] for e in payload["entries"]}, (name, args)
        resource = json.loads((await client.read_resource("rss://entries/unread")).contents[0].text)
        assert target["id"] not in {e["id"] for e in resource["entries"]}

        sub = next(
            s
            for s in (await client.call_tool("list_subscriptions")).structured_content["subscriptions"]
            if s["id"] == ids["news.example"]
        )
        assert sub["unread_count"] == 2

        only_held = (await client.call_tool("list_entries", {"held_only": True})).structured_content
        assert [e["id"] for e in only_held["entries"]] == [target["id"]]
        assert only_held["entries"][0]["held"] is True
        assert only_held["entries"][0]["held_reason"] == "rejected by filter"
        searched = (
            await client.call_tool("search_entries", {"query": "story", "held_only": True})
        ).structured_content
        assert [e["id"] for e in searched["entries"]] == [target["id"]]

        opened = (await client.call_tool("read_entry", {"entry_id": target["id"]})).structured_content
        assert opened["title"] == target["title"] and opened["held"] is True


@pytest.mark.asyncio
async def test_hold_survives_a_refetch_and_release_restores_the_entry(make_settings):
    async with Client(server_module.create_server(make_settings())) as client:
        ids = await _feeds(client)
        entries = (
            await client.call_tool("list_entries", {"subscription_id": ids["safe.example"]})
        ).structured_content["entries"]
        target = entries[0]
        await client.call_tool("hold_entry", {"entry_ids": [target["id"]]})

        await client.call_tool("fetch_feed", {"subscription_id": ids["safe.example"]})
        after = (
            await client.call_tool("list_entries", {"subscription_id": ids["safe.example"]})
        ).structured_content["entries"]
        assert target["id"] not in {e["id"] for e in after}

        released = (await client.call_tool("release_entry", {"entry_ids": [target["id"], 99999]})).structured_content
        assert released == {"released": 1}
        back = (
            await client.call_tool("list_entries", {"subscription_id": ids["safe.example"]})
        ).structured_content["entries"]
        assert target["id"] in {e["id"] for e in back}
        assert (await client.call_tool("hold_entry", {"entry_ids": [target["id"]]})).structured_content[
            "held"
        ] == 1
        # Holding twice is a no-op.
        assert (await client.call_tool("hold_entry", {"entry_ids": [target["id"]]})).structured_content[
            "held"
        ] == 0


@pytest.mark.asyncio
async def test_a_digest_batch_can_be_held_as_a_whole(make_settings):
    async with Client(server_module.create_server(make_settings())) as client:
        await _feeds(client)

        digest = (await client.call_tool("get_digest", {"per_feed": 2})).structured_content
        delivered = {e["id"] for e in digest["entries"]}
        assert delivered and digest["batch"]

        held = (
            await client.call_tool("hold_entry", {"batch": digest["batch"], "reason": "provider 400"})
        ).structured_content
        assert held["held"] == held["matched"] >= len(delivered)

        again = (
            await client.call_tool("get_digest", {"per_feed": 10, "include_delivered": True})
        ).structured_content
        assert delivered.isdisjoint({e["id"] for e in again["entries"]})
        # Counts, never titles, say something is being withheld.
        assert again["withheld"]["held_entries"] >= len(delivered)
        assert "story" not in json.dumps(again["withheld"])

        assert (
            await client.call_tool("release_entry", {"entry_ids": sorted(delivered)})
        ).structured_content["released"] == len(delivered)


@pytest.mark.asyncio
async def test_hold_the_last_delivery_and_reject_bad_arguments(make_settings):
    async with Client(server_module.create_server(make_settings())) as client:
        await _feeds(client)
        digest = (await client.call_tool("get_digest", {"per_feed": 1})).structured_content
        assert digest["entries"]

        for args, reason in (
            ({}, "exactly one of"),
            ({"entry_ids": [1], "batch": "last"}, "exactly one of"),
            ({"batch": "2020-01-01T00:00:00Z"}, "no entries were delivered"),
        ):
            result = await _call(client, "hold_entry", args)
            assert result.is_error and reason in _err(result), args

        held = (await client.call_tool("hold_entry", {"batch": "last"})).structured_content
        assert held["held"] >= 1


@pytest.mark.asyncio
async def test_holding_a_keeper_lets_the_duplicate_copy_show(make_settings, monkeypatch):
    async def same_article(url: str, **_kwargs) -> FetchResult:
        host = urlsplit(url).hostname
        item = EntryInput(
            guid=f"{host}#1",
            url="https://origin.example/story",
            title="Shared wire story",
            summary="same article",
            published_at="2026-11-25T00:00:00Z",
        )
        return FetchResult(
            status="ok", entries=[item], etag=None, last_modified=None, feed_title=host, error=None
        )

    monkeypatch.setattr(server_module, "fetch_feed", same_article)
    async with Client(server_module.create_server(make_settings())) as client:
        a = (await client.call_tool("add_subscription", {"url": "https://a.example/f"})).structured_content
        await client.call_tool("fetch_feed", {"subscription_id": a["id"]})
        b = (await client.call_tool("add_subscription", {"url": "https://b.example/f"})).structured_content
        await client.call_tool("fetch_feed", {"subscription_id": b["id"]})

        visible = (await client.call_tool("list_entries")).structured_content["entries"]
        assert len(visible) == 1
        keeper = visible[0]

        await client.call_tool("hold_entry", {"entry_ids": [keeper["id"]]})
        shown = (await client.call_tool("list_entries")).structured_content["entries"]
        assert len(shown) == 1 and shown[0]["id"] != keeper["id"]

        await client.call_tool("release_entry", {"entry_ids": [keeper["id"]]})
        restored = (await client.call_tool("list_entries")).structured_content["entries"]
        assert len(restored) == 1


@pytest.mark.asyncio
async def test_held_entries_are_counted_in_status_and_survive_export_import(make_settings, tmp_path):
    settings = make_settings()
    async with Client(server_module.create_server(settings)) as client:
        ids = await _feeds(client)
        entry = (
            await client.call_tool("list_entries", {"subscription_id": ids["safe.example"]})
        ).structured_content["entries"][0]
        await client.call_tool("hold_entry", {"entry_ids": [entry["id"]], "reason": "kept for test"})
        status = (await client.call_tool("server_status")).structured_content
        assert status["database"]["held"] == 1

    from rss_mcp.db import connect_db, init_db
    from rss_mcp.portability import export_lines, import_lines

    conn = connect_db(settings)
    init_db(conn)
    lines = list(export_lines(conn))
    held_rows = [json.loads(l) for l in lines if '"held": 1' in l]
    assert len(held_rows) == 1 and held_rows[0]["held_reason"] == "kept for test"

    summary = import_lines(conn, io.StringIO("\n".join(lines)), replace=True)
    assert summary["entries_added"] == 6
    from rss_mcp.store import Store

    held_after = Store(conn).list_entries(held_only=True)
    assert len(held_after) == 1 and held_after[0].held_reason == "kept for test"
    conn.close()


@pytest.mark.asyncio
async def test_hold_tools_declare_themselves_safe_and_idempotent(make_settings):
    async with Client(server_module.create_server(make_settings())) as client:
        tools = {t.name: t.annotations for t in (await client.list_tools()).tools}
    for name in ("hold_entry", "release_entry"):
        assert tools[name].read_only_hint is False
        assert tools[name].destructive_hint is False
        assert tools[name].idempotent_hint is True
