# Roadmap

Principles: agent-only (no GUI/TUI), one SQLite file by default, lightweight core dependencies.

## 0.2.0 — released 2026-11-19

- **Multi-engine storage**: SQLite (default) or PostgreSQL via `RSS_MCP_DB_URL`, dialect layer (FTS5 ↔ tsvector, json_each ↔ jsonb, null-safe inequality), optional `rss-mcp-server[postgres]` extra, automatic schema migration on both engines.
- **`discover_feed` tool**: finds feed URLs from advertised `<link rel=alternate>` tags (honoring `<base href>`) and common-path probes; bounded reads, off-loop parsing, concurrent probes.
- **Cross-feed dedup**: canonical URL/title keys, 30-day window, earliest copy wins, keeper re-election on delete/prune, legacy backfill at startup; `include_duplicates` escape hatch on `list_entries`/`search_entries`.

## 0.3.0 — released 2026-11-19

- **Per-feed filter rules and mute**: keyword include/exclude lists (case-insensitive substring over title+summary) hide entries store-wide but retroactively and reversibly — rules re-apply to cached entries on edit. `muted` keeps a feed fetched while hiding it from aggregate views and unread counts.
- **`get_digest` tool**: one-call unread briefing (per-subscription groups + newest unread entries, dedup/mute/filter-aware) so hosts stop reassembling digests client-side.
- **Bulk catch-up and starring**: `mark_entry` sweeps by tag, before-timestamp, or `all=true`; `star_entry` pins entries — sweeps and retention pruning spare starred entries.
- **Live notifications**: `subscriptions/listen` is served; every mutation that changes a resource pushes `notifications/resources/updated` for it (fetches, read-state changes, stars, subscription edits, pruning). Delivery is best-effort and isolated per listener.
- **`daily-digest` prompt**: thin template driving `get_digest`; data lives in the tool so the prompt stays token-cheap.

## 0.3.1 — released 2026-11-19

- **Digest diversity**: `get_digest(per_feed=3)` caps each source's contribution; copies stand in for keepers that sit deeper than the per-feed window, so syndicated articles never vanish from briefings.
- **Plain-text snippets**: search snippets are cleaned with a real HTML parser (lxml), preserving escaped literals and dropping script/style bodies; residual angle brackets from mid-tag windows are neutralized.
- **Filter parity**: `tag`/`starred` on `list_entries`; `tag`/`since` on `search_entries`.
- **Feed triage**: `list_subscriptions(failing_only=true)` with per-feed `remediation` hints (status-anchored classification, TLS checked before HTTP codes).

## 0.3.2 — released 2026-11-19

- **Per-feed fetch intervals**: `fetch_interval` (seconds) on add/update_subscription gates bulk fetches per source (weekly feeds stop being knocked every 30 minutes); manual fetch by id always bypasses; `0` clears back to the global cadence.
- **CI uvx stdio smoke test**: builds the wheel, installs via uvx, runs a full MCP session against a local fixture feed — the host install path is now guarded on every push.
- **CI matrix extended to Python 3.14/3.15**; dependabot weekly for uv (root + scheduler) and GitHub Actions.

## 0.3.3 — released 2026-11-19

- **RSS 2.0 spec alignment** (rssboard.org/rss-specification): guid `isPermaLink` fallback when an item has no link; enclosure URLs restricted to http(s) per spec; channel `ttl` honored as the default refresh interval (explicit `fetch_interval` wins); `skipHours`/`skipDays` GMT hints gate bulk refreshes on both the server and the Temporal scheduler (manual fetch by id still bypasses). Hints are parsed directly from XML because feedparser flattens the skip lists; stored per subscription and preserved across 304s.

## 0.3.4 — released 2026-11-19

- **OpenTelemetry traces**: optional `[otel]` extra + `RSS_MCP_OTEL_OTLP_ENDPOINT` enables OTLP/HTTP trace export. Every inbound MCP request is traced by the SDK's built-in middleware (gen_ai semantic conventions, W3C trace-context extraction); custom `rss.feed_fetch` and `rss.refresh_all` spans carry feed host/status/duration/304 outcome. Without an endpoint or the extra, all spans stay no-ops. Metrics deferred to 0.5.x.

## 0.4.0 — released 2026-11-20

- **`server_status` tool + `rss-mcp status` CLI**: one self-inspection payload — database counts, feed-health buckets, scheduling/retention configuration, the last prune run, feeds needing attention, and `warnings` for the silent-failure cases (retention that never ran or went stale, no successful fetch in a day, a library that has never fetched, failing feeds). Deliberately paused feeds are not warnings. A `server_meta` table records every prune cycle, including no-ops.
- **Prometheus `/metrics`**: state, not traffic (counts, per-host last success and consecutive failures, prune liveness and cumulative deletions, retention window, warning count), bearer-protected by `RSS_MCP_METRICS_TOKEN` and absent when unset; one throwaway connection per scrape.
- **Structured logging**: `RSS_MCP_LOG_FORMAT=json` emits one JSON object per line on stderr with `trace_id`/`span_id` from OTel and `mcp_method`/`mcp_name` per request; uvicorn hands its loggers back to the root handler.
- **`export-db` / `import-db`**: engine-agnostic JSONL export and import (read/star state, duplicate links, `--since`, `--no-content`, merge or `--replace`), which makes `sqlite -> postgres` migration a two-command operation.
- **CLI subcommands**: `serve` stays the default, so flag-only invocations (and the Docker image) are unchanged; the image now keeps its flags in `CMD` so `docker run <image> status` works.

## 0.5.0 — released 2026-11-20

- **Incremental digests**: `digest_deliveries` (both engines, cascade on entry delete) records what `get_digest` handed out; repeat calls return only new entries. `include_delivered`, `replay_days=N`, `mark_read=true` (starred entries spared), and `delivered`/`marked_read`/`pending` in the response. Delivery filtering happens in SQL, before each feed's `LIMIT`.
- **Reading state**: `server_status.reading` (`pending`, `delivered_24h`, `by_tag`), plus metrics `rss_mcp_digest_pending`, `rss_mcp_digest_delivered_24h`, `rss_mcp_tag_pending{tag}`.
- **Empty-feed detection**: feeds that fetch successfully but store no entries are a distinct bucket (`feeds.empty`, `rss_mcp_subscriptions{state="empty"}`) and a warning — the silent case that hid 10 feeds on the live library.

## 0.5.1 — released 2026-11-20

- `subscriptions.last_item_count` is nullable and means "items accepted by the last parsed fetch"; NULL (no fetch recorded yet) is not "zero items". 0.5.0 shipped the column as `NOT NULL DEFAULT 0`, which made every pre-existing feed look empty (79 false positives on the live library) until its next fetch. PostgreSQL startup now relaxes the column and clears the sentinel once.

## 0.5.2 — released 2026-11-21

- **Fix: a read transaction could freeze the server.** Long-lived Postgres connections left an implicit transaction open after a `SELECT`; that connection then held `ACCESS SHARE` on every table it read. The hourly prune ran `init_db` (all migrations, including `ALTER TABLE`), which needs `ACCESS EXCLUSIVE` — it blocked for 2h50m behind that read, and `/healthz` queued behind the blocked ALTER. Live symptom: `pg_stat_activity` showed one `idle in transaction` reader plus one `Lock/relation` waiter.
- Server-side connections (lifespan, prune loop, `/healthz`, `/metrics`) now use `autocommit=True`; the prune loop no longer runs schema migrations (the lifespan already did). CLI paths keep transactions, because `import-db --replace` depends on them for atomicity.
- Regression tests: a read on an autocommit connection leaves `transaction_status = IDLE` (while a manual connection stays in a transaction), and the prune loop performs exactly zero migrations.

## 0.6.0 — released 2026-11-21

Born from the 0.5.2 incident: the lock that froze `/healthz` was invisible and the migration behind it had no time limit.

- **Migrations are idempotent and fail fast.** A schema fingerprint (sha256 over every DDL statement) is recorded in `server_meta`; when it matches, `init_db` skips all DDL. Migrations run on a dedicated transactional connection with `lock_timeout = 5s`, so a blocked `ALTER` raises with a readable error instead of queueing for hours. Simulating an old schema in tests now requires clearing the fingerprint — that is the point.
- **Transaction health is observable.** `rss_mcp_db_idle_in_transaction`, `rss_mcp_db_lock_waiters`, `rss_mcp_db_connections` (PostgreSQL), `server_status.database_health`, and a `warnings` entry when a connection sits idle in a transaction for more than five minutes.
- **`rss-mcp digest`.** Terminal reading that shares the `get_digest` delivery cursor: markdown grouped by source, `--tag/--limit/--per-feed/--since/--mark-read/--json/--include-delivered/--replay-days`. The digest assembly was extracted so the tool and the CLI cannot diverge.
- Frozen surface updated deliberately: three metric families and the `digest` subcommand added to `docs/freeze-manifest.json`.

## 0.7.0 — released 2026-11-30

- **Feed address changes in place**: `update_subscription(url=…)` moves a subscription to a new feed URL. Entries, read state, tags and filters are kept; ETag/Last-Modified, RSS `ttl`/`skipHours`/`skipDays` hints, last-fetched time and failure state reset so the next refresh is a clean full fetch. Rejected if the new URL is already subscribed to another id. Additive optional argument; the freeze manifest is regenerated.

## 0.7.1 — released 2026-11-30

- **Security hardening**: subscription URLs must be http(s) without control characters and may not target cloud metadata or link-local addresses. Feed and article fetches follow redirects manually: per-feed headers (`Cookie`, `X-Api-Key`, …) are dropped on cross-origin hops, and public hosts cannot redirect into loopback/private/metadata addresses. `read_entry(fetch_full=true)` blocks private and local targets.
- **HTTP**: non-ASCII bearer tokens return 401 instead of 500; the rate limiter only keys on recognized tokens and its bucket map is bounded.
- **PostgreSQL parity**: `update_subscription(url=…, disabled=false)` no longer fails with a duplicate-column SQL error; failed batch writes roll back; the search index is only created when missing.
- **Consistency**: `since` filters treat undated entries by fetch time; a changed URL clears a stale duplicate link; `export-db`/`import-db` keep `last_item_count`; Prometheus host labels are escaped.
- **Scheduler**: a feed auto-disabled by the server is not retried by Temporal (retries would re-enable it).
- **Packaging**: the sdist no longer includes local agent scratch files.

## 0.5.x — remaining robustness work

- `curl_cffi` (TLS impersonation) stays deferred. 2026-11-20: the live library had 0 failing and 0 empty feeds, and 24h of JSON logs contained no 403/429. Revisit only when a feed you want to keep fails with 403/429 plus a Cloudflare challenge; deleting the feed is still the cheaper answer.

## 1.0.0 — stability commitment (drafted 2026-11-20, soak started)

Drafted and implemented ahead of the release, so the contract is enforced from
now on rather than written after the fact:

- `docs/freeze-manifest.json` lists the 15 tool schemas, 2 resource URIs, 1 prompt,
  CLI subcommands/flags, every `RSS_MCP_*` env var and every metric family.
  `tests/test_freeze_manifest.py` compares it against the running server, the parsed
  CLI, the env vars the source reads and an actual scrape — silent drift fails CI.
- `docs/stability.md` defines the breaking-change set, the two-release deprecation
  window, and the soak gate (14 days without a frozen-surface change, `warnings = 0`,
  two successful backup drills, at least one real digest day).
- `docs/` covers tools, deployment and observability; `docs/README.md` is the index.
- Remaining: MCP protocol revision tracking (currently follows the SDK).

## 0.7.2 — released 2026-11-30

Primitive audit: every tool, resource and prompt was swept with hostile and malformed input on SQLite and PostgreSQL (`tests/test_tool_contracts.py`).

- **Response size**: list-style payloads (`list_entries`, `search_entries`, `get_digest`, `rss://entries/unread`) cap `summary` at ~1500 characters. Feeds that put whole articles in the summary made ten search hits ~180 KB, past the MCP client's 1 MiB event limit at 50 results. `read_entry` still returns everything.
- **No more nameless errors**: ids beyond 64 bits answer "not found" (SQLite raised `OverflowError`); `replay_days` above 36500 is a clear error (was `OverflowError`); NUL bytes in search queries, titles, tags or feed items no longer fail PostgreSQL writes or searches.
- **Input that stored fine and broke later**: header names/values and `user_agent` with control characters are rejected up front; tags are trimmed and de-duplicated; subscription URLs are normalized (scheme/host case, `#fragment`) so one feed cannot be subscribed twice.
- **Clearer contracts**: `discover_feed` explains an unusable URL instead of returning no candidates; every tool carries MCP annotations (read-only / destructive / idempotent / open-world); the `daily-digest` prompt tolerates non-numeric arguments and quotes `tag`.

## 0.8.0 — released 2026-11-30

Content guard: some feeds carry news or adult content that makes a downstream model provider reject the whole request (DashScope `data_inspection_failed`), and a rejected digest stays in the conversation, so every later turn fails too.

- **`exclude_tags`** on `list_entries`, `search_entries`, `get_digest` and `mark_entry`, with a server default (`RSS_MCP_DEFAULT_EXCLUDE_TAGS`). Naming a feed or the tag itself opts back in; sweeps never mark withheld feeds read.
- **`hold_entry` / `release_entry`**: quarantine single entries or a whole digest `batch` (`"last"` for the most recent). Held entries disappear from every view and count, survive refetches, and are released explicitly. `get_digest` reports `withheld` counts only, never titles.
- Held entries are in `server_status`, `rss_mcp_entries{state="held"}` and the export/import format.

## 0.8.1 — released 2026-11-30

Observability follow-ups from the OpenTelemetry review. Traces already covered every MCP message; the gaps were the requests that never reach the SDK, and the outbound fetches.

- **Rejected requests leave a trace in the logs.** A 429 from the rate limiter and a 401 from bearer auth (also on `/metrics`) are a `WARNING` once a minute per client — hashed token or IP, path, limit. Neither path has a span, so the log line is the only evidence.
- **Outbound fetches are traced.** Feed and article fetches get an httpx `GET` client span under `rss.feed_fetch` / `tools/call read_entry`. The URL is cut to scheme/host/port/path — query, fragment and userinfo never reach Tempo — and headers are never recorded. `opentelemetry-instrumentation-httpx` joins the `[otel]` extra; an image without it logs a warning and keeps the rest of tracing.
- `docs/observability.md` documents `OTEL_RESOURCE_ATTRIBUTES` (no code needed) and the HTTP-tier blind spots: no span for `/healthz`, `/metrics`, the SSE `GET /mcp`, session teardown, 401 or 429 — by design.

## 0.8.2 — released 2026-11-30

Dependency bumps only — the repo's first three Dependabot PRs: `pydantic` 2.14.3 → 2.14.4 (#3), GitHub Actions `actions/checkout` 4 → 7 (#2) and `astral-sh/setup-uv` 5 → 7 (#1). The two workflow bumps conflicted on adjacent `uses:` lines and were merged with both kept; CI ran green on the combined result before the release was cut. No code changes.

## 0.8.3 — released 2026-12-01

Hard block for sources an operator will not expose to agents.

- **`RSS_MCP_BLOCKED_TAGS`**: feeds carrying a blocked tag are never fetched (bulk or by id), are absent from `list_subscriptions` and `rss://subscriptions`, cannot be edited or removed, and their entries cannot be read, marked or starred. No tool argument lifts the block; blocked and absent get the same answer (a "not found" error for one feed, an empty list for `list_entries` / `search_entries`). Stored entries are kept but hidden.
## 0.9.0 — released 2026-12-01

One tag concept: the soft exclusion layer is removed because the hard block already covers its purpose.

- **Removed `exclude_tags`** from `list_entries`, `search_entries`, `get_digest` and `mark_entry`, and removed `RSS_MCP_DEFAULT_EXCLUDE_TAGS`. Soft exclusion could be lifted by any caller (`exclude_tags=[]`, naming the feed, or passing the tag), so it added no protection over `RSS_MCP_BLOCKED_TAGS`. Pre-1.0 removal without the two-release deprecation window, since only the operator's own agents used the parameter. Callers that still pass `exclude_tags` get a schema error.
- **`get_digest` `withheld`** now reports `held_entries` only; `excluded_feeds` and `excluded_tags` are gone.
- Bulk `mark_entry` sweeps (`tag`, `before`, `all`) skip blocked feeds, as before, so catch-up never marks them read.
- Holds (`hold_entry` / `release_entry`) and `RSS_MCP_BLOCKED_TAGS` are unchanged.

## Not planned

- Multi-user / OAuth / per-user databases (user decision 2026-11-19: single-user product).
- robots.txt checks for feeds (a feed URL is an explicit invitation to syndicate).
- GUI / TUI / interactive CLI.
- Built-in LLM summarization (hosts summarize; the server carries no model dependency).
- Email / webhook delivery (outside the agent-only boundary).