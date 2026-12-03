# Tool Reference

17 tools, 2 resources, and 1 prompt. Exact schemas live in [`freeze-manifest.json`](./freeze-manifest.json) (enforced by CI against the live server); this page explains how to use them.

Conventions: `*` marks a required parameter. All timestamps accept ISO 8601, are stored as `YYYY-MM-DDTHH:MM:SSZ` and compared lexicographically, and timezone offsets are normalized at the boundary (`2026-11-02T07:00:00+08:00` → `2026-11-01T23:00:00Z`). List tools clamp `limit` (default 20, max 100, configurable by the deployment).

## Subscriptions

| Tool | Parameters |
|---|---|
| `add_subscription` * | `url*`, `title`, `tags`, `user_agent`, `headers`, `muted`, `include_keywords`, `exclude_keywords`, `fetch_interval`, `mark_existing_read` |
| `update_subscription` * | `subscription_id*`, `title`, `tags`, `user_agent`, `headers`, `disabled`, `muted`, `include_keywords`, `exclude_keywords`, `fetch_interval`, `url` |
| `remove_subscription` * | `subscription_id*` |
| `list_subscriptions` | `tag`, `failing_only` |
| `discover_feed` * | `url*` |

- `headers` is a string-to-string map for per-feed authentication (`Authorization`, `Cookie`, etc.), sent only to that feed's origin.
- `include_keywords` / `exclude_keywords` are case-insensitive substring matches. Entries matched by `exclude_keywords` (or missing `include_keywords`) are marked `filtered=1` and hidden from lists, digests, and search, while staying in the database so rule changes can be re-evaluated retroactively.
- `muted` feeds still fetch, are hidden from aggregate views (`get_digest`, `list_entries` without `subscription_id`), and remain visible when queried by `subscription_id`.
- `fetch_interval` is the per-feed minimum seconds between fetches (`0` or unset defers to RSS `ttl` or the global cadence; max `2147483647`).
- `failing_only=true` returns feeds with a non-empty `last_error` or auto-disabled status, along with a `remediation` hint (checks TLS first, then 401/403, 404/410, and falls back to transient errors).
- `disabled` feeds are skipped by every automated refresh (both Temporal and the in-process loop) and by a by-id `fetch_feed` alike. Re-enabling is an explicit decision: `update_subscription(disabled=False)` resets the failure count, then `fetch_feed(subscription_id=…)` refreshes it.

The `rss://subscriptions` resource returns the same payload as `list_subscriptions`; any subscription change emits `notifications/resources/updated`.

## Fetching

| Tool | Parameters |
|---|---|
| `fetch_feed` | `subscription_id` |
| `server_status` | — |

- `fetch_feed()` without an id fetches every eligible feed (subject to `disabled`, failure backoff, `fetch_interval`, `ttl`, and `skipHours`/`skipDays`, reporting `skipped` counts and a per-feed `reason`). Passing `subscription_id` fetches only that feed and bypasses the interval and hint gates; a disabled feed is skipped with `reason: disabled` (see above).
- `server_status()` returns `database` (engine and counts, including `read`), `feeds` (`ok` / `failing` / `disabled` / `muted` / `never_fetched` / `stale` / `empty`), `fetching`, `retention` (including the last prune run and cumulative removals), `reading` (`pending` / `delivered_24h` / `by_tag` / `top_unread` — the ten feeds with the deepest queues), `failing_feeds`, `stale_feeds`, and `warnings`. **An empty `warnings` list means there are no known issues.**

## Reading

| Tool | Parameters |
|---|---|
| `list_entries` | `subscription_id`, `unread_only`, `limit`, `since`, `include_duplicates`, `tag`, `starred`, `held_only` |
| `search_entries` * | `query*`, `subscription_id`, `unread_only`, `limit`, `include_duplicates`, `tag`, `since`, `held_only` |
| `read_entry` * | `entry_id*`, `fetch_full`, `mark_read` |
| `get_digest` | `since`, `tag`, `max_entries`, `per_feed`, `include_delivered`, `replay_days`, `mark_read` |
| `mark_entry` | `entry_ids`, `subscription_id`, `read`, `tag`, `before`, `all` |
| `hold_entry` | `entry_ids`, `batch`, `reason` |
| `release_entry` * | `entry_ids*` |
| `star_entry` * | `entry_ids*`, `starred` |

- `list_entries` and `search_entries` omit bodies (`content=None`); use `read_entry` for full content.
- List-style responses (`list_entries`, `search_entries`, `get_digest`, `rss://entries/unread`) cap `summary` at ~1500 characters (ending with `…` when truncated); use `read_entry` for the complete `summary` and `content`.
- Every tool carries MCP annotations: read-only tools (`list_*`, `search_entries`, `server_status`, `export_opml`, `discover_feed`) set `readOnlyHint`; `remove_subscription` sets `destructiveHint`; `read_entry` and `get_digest` mutate state (read state / delivery cursor) so they are not marked read-only.
- Invalid input returns a clear error: ids beyond 64 bits answer "not found", `replay_days` is capped at `36500`, control characters in header names/values or `user_agent` and unusable `discover_feed` URLs are rejected. Subscription URLs are normalized (lowercase scheme/host, `#fragment` stripped) so case variants cannot create duplicates; tags are trimmed and de-duplicated.
- `include_duplicates=false` (default) hides cross-feed duplicate copies; duplicates point to their keeper via `duplicate_of`.
- `get_digest` is the primary reading entry point: takes up to `per_feed` items per source, de-duplicates across feeds, and skips entries already handed out by an earlier digest.
  - `include_delivered=true` disables the delivery filter (returns everything unread)
  - `replay_days=N` re-delivers entries whose previous delivery is older than `N` days
  - `mark_read=true` marks the returned entries read (**starred entries are untouched**) and notifies `rss://entries/unread`
  - `delivered`, `marked_read`, and `pending` report how many were returned, how many were marked read, and how many undelivered unread entries remain
- Bulk `mark_entry` sweeps (`tag`, `before`, `all`) **never touch starred entries**; pass `entry_ids` explicitly to change them. `entry_ids` accepts at most 500 ids per call (`mark_entry`, `hold_entry`, `release_entry`, `star_entry`).
- `read_entry(fetch_full=true)` fetches the original article URL and extracts readable text; `mark_read=true` marks it read in the same call.

### Content guard: `RSS_MCP_BLOCKED_TAGS` and holds

Some downstream model providers (such as DashScope's input moderation) reject an entire request when any single news item trips their filter, and the rejected digest then remains in conversation history so every subsequent turn fails too. Two controls address this:

- **Hard block (`RSS_MCP_BLOCKED_TAGS`)**: feeds carrying a blocked tag (e.g. `sensitive`) are never fetched by `fetch_feed` (bulk or by id). Queries naming their `subscription_id` return an empty list for `list_entries` / `search_entries` and "not found" for `fetch_feed` / `mark_entry`; `read_entry` and `star_entry` treat their entries as absent; aggregate views (`get_digest`, `rss://entries/unread`) and bulk `mark_entry` sweeps skip them; `list_subscriptions` and `rss://subscriptions` hide them; and `update_subscription` / `remove_subscription` refuse to modify them (so an agent cannot untag a feed to unblock it). No tool argument (`subscription_id`, `tag`, or an entry id) lifts the block; only the operator changing the environment variable does. Because the Temporal worker discovers feeds via `list_subscriptions`, it stops fetching them as well.
- **Entry-level hold (`hold_entry` / `release_entry`)**: `hold_entry` quarantines entries out of all lists, search, digests, unread counts, and resources (`read_entry` can still open a held entry by id, and `list_entries(held_only=true)` lists them). Pass `entry_ids`, or pass `batch` (the `batch` value from a `get_digest` response, or `"last"` for the most recent delivery) to hold an entire digest together. Holds survive refetches; `release_entry` undoes them.
- `get_digest` includes a `withheld` object with a count only (`held_entries`) and never titles, so an agent knows items were withheld without pulling their text back into context.
- **Recommended agent recovery loop**: when a provider returns a moderation error (e.g. `data_inspection_failed`), drop that `get_digest` tool result from the conversation, call `hold_entry(batch="last")`, and retry once.

`rss://entries/unread` returns the unread list; read-state changes (`read_entry`, `mark_entry`, `get_digest(mark_read=true)`) push updates.

## Import and export

| Tool | Parameters |
|---|---|
| `import_opml` * | `opml*`, `mark_existing_read` |
| `export_opml` | — |

- `import_opml` turns OPML folder names into tags and skips URLs that are already subscribed; at most 500 outlines per call. `mark_existing_read=true` starts each new feed at zero: its first successful fetch marks the backlog it brought read (the same option on `add_subscription`).
- `export_opml` writes standard OPML ready for other feed readers. Like every other reader it withholds feeds carrying a blocked tag.
- For full database portability (including read/starred state, delivery history, and duplicate links), use the CLI `rss-mcp export-db` and `rss-mcp import-db` — see [deployment.md](./deployment.md#backup-and-restore).

## Prompt

`daily-digest` — a ready-to-use prompt instructing the host model to call `get_digest` and summarize the day's unread items.
