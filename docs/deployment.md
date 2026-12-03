# Deployment

## Three setups

| Setup | Best for | Storage | Endpoint |
|---|---|---|---|
| `uvx rss-mcp-server` | Local host spawning stdio | SQLite | None |
| Docker + Streamable HTTP | Remote / multi-client | SQLite or PostgreSQL | `http://host:8000/mcp` |
| Docker + Temporal | Scheduled fetching across restarts | PostgreSQL | Same + worker |

## stdio (`uvx`)

```bash
uvx rss-mcp-server                     # default transport=stdio
RSS_MCP_DB=~/rss.db uvx rss-mcp-server
```

Host MCP configuration:

```json
{ "mcpServers": { "rss": { "command": "uvx", "args": ["rss-mcp-server"] } } }
```

`stdout` is the protocol channel; all logs go to `stderr`, so `RSS_MCP_LOG_FORMAT=json` is safe under stdio as well.

## Docker / HTTP

```bash
docker run -d --name rss-mcp -p 127.0.0.1:8000:8000 \
  -e RSS_MCP_AUTH_TOKEN=<bearer> \
  -v rss-data:/data \
  rss-mcp-server:0.8.3 serve --transport streamable-http --host 0.0.0.0 --port 8000
```

- The image sets `ENTRYPOINT ["rss-mcp"]` and `CMD ["serve", "--transport", "streamable-http", ...]`, so `docker run <image> status` runs a self-check directly.
- Authentication: `RSS_MCP_AUTH_TOKEN` (single token) or `RSS_MCP_AUTH_TOKENS` (comma-separated list for rotation). When unset, bearer auth is **disabled** and the server refuses to start on a non-loopback bind (`--host 0.0.0.0`, as in the image CMD) unless `RSS_MCP_ALLOW_UNAUTH=1` says an authenticating proxy fronts it; loopback binds stay open for local use. `/metrics` uses a separate policy: if `RSS_MCP_METRICS_TOKEN` is unset, the route returns 404.
- Reverse proxy: forward `POST`/`GET`/`DELETE /mcp` and `GET /healthz`; keep `/metrics` internal.
- Protocol negotiation: the same endpoint serves both MCP 2026-07-28 (stateless per-request `POST`) and ≤2025-11-25 (`initialize` handshake), selected automatically from headers and `_meta`.

## PostgreSQL

```bash
RSS_MCP_DB_URL=postgresql://rss:pass@postgres:5432/rss
```

- `RSS_MCP_DB_URL` takes precedence over `RSS_MCP_DB`; supports `postgresql://`, `postgres://`, and `sqlite:///absolute/path`.
- Tables and migrations run automatically on startup. Full-text search uses `tsvector` + `rss_unaccent` (folding diacritics when the `unaccent` extension is available, falling back to `simple` otherwise).
- Migrating from SQLite: `rss-mcp export-db --out x.jsonl` → point at PostgreSQL → `rss-mcp import-db --in x.jsonl`.

## Scheduled fetching

Choose one of two drivers:

1. **In-process**: `RSS_MCP_REFRESH_INTERVAL=900` (seconds). Good for a single container. Each feed fetch is bounded to 90 s in total — an origin that drips bytes forever is cut off and counts as a failure.
2. **Temporal** (recommended; durable across restarts): see `deploy/temporal/` for a self-hosted compose stack.
   - The worker calls the MCP HTTP endpoint, fanning out one child workflow per feed under `RefreshAllWorkflow`.
   - Retry policy: 1m → 1h, up to 5 attempts; `OverlapPolicy=Skip` prevents overlapping rounds.
   - Configure the cadence on the Temporal schedule and leave `RSS_MCP_REFRESH_INTERVAL` unset on the server.

Under either driver, `disabled` feeds are never auto-fetched, and `fetch_interval`, `ttl`, `skipHours`, and `skipDays` apply.

## Backup and restore

```bash
# Daily at 03:30 (cron)
docker exec rss-postgres pg_dump -U rss rss | gzip > /var/backups/rss-mcp/rss-$(date +%Y%m%d-%H%M%S).sql.gz
# Keep 14 backups
ls -1t /var/backups/rss-mcp/rss-*.sql.gz | tail -n +15 | xargs -r rm -f
```

**Run regular restore drills** (`/etc/rss-mcp/verify-backup.sh`, Sundays at 04:30):

1. Verify archive integrity with `gzip -t`.
2. Create a temporary database `rss_restore_check`.
3. Restore into it and check the exit code plus zero `ERROR`/`FATAL` lines.
4. Check that subscriptions and entries are non-empty with zero orphaned foreign keys (`entries`, `entry_state`, `digest_deliveries`).
5. Always drop the temporary database; append a JSON result line to `/var/log/rss-mcp/verify-backup.log`.

> Verified on 2026-11-20: a 5.2 MB dump restored 79 subscriptions and 5,767 entries, matching production with 0 orphans.

Portable export (across engines or hosts):

```bash
rss-mcp export-db --out backup.jsonl            # includes read/starred, deliveries, dedup links
rss-mcp export-db --out small.jsonl --no-content
rss-mcp import-db --in backup.jsonl             # merges by URL/guid, idempotent
rss-mcp import-db --in backup.jsonl --replace   # wipes and reloads in one transaction; bad input leaves DB intact
```

Exports carry stored per-feed credentials (the `headers` column), so `export-db` creates the file owner-only (`0600`) and refuses to write through a symlink; the SQLite library and its `-wal`/`-shm` files are `0600` as well. Keep backups that way too.

## Upgrades

1. Pull code / build the new image → restart the container (migrations run automatically on startup and are strictly additive).
   - Migrations run on a dedicated transactional connection with `lock_timeout = 5s`, failing fast if a table lock is held instead of queueing behind a stuck reader for hours (the 2026-11-21 incident).
   - The schema fingerprint is stored in `server_meta`; when it matches, startup **skips DDL completely**.
2. `curl /healthz` to confirm `version`.
3. `docker exec rss-mcp rss-mcp status` to confirm `warnings` is empty.
4. `curl -H "Authorization: Bearer $RSS_MCP_METRICS_TOKEN" /metrics | grep rss_mcp_up`.
5. After the first prune cycle (1 hour after deploy), confirm `rss_mcp_prune_last_run_timestamp_seconds` advances.

## CLI

```
rss-mcp [serve] [--transport stdio|streamable-http] [--host H] [--port P] [--path /mcp]
rss-mcp status                 # same JSON payload as the server_status tool
rss-mcp digest [--tag T] [--limit N] [--per-feed N] [--mark-read] [--json]
                               # terminal briefing sharing the get_digest cursor
rss-mcp export-db --out -      # stdout; --since ISO; --no-content
rss-mcp import-db --in -       # stdin; --replace
```

`serve` is the default subcommand, so `rss-mcp --transport streamable-http …` continues to work.

## Environment variables

| Variable | Default | Description |
|---|---|---|
| `RSS_MCP_DB` | `~/.local/share/rss-mcp/rss.db` | SQLite database path |
| `RSS_MCP_DB_URL` | unset | Overrides `RSS_MCP_DB`; `postgresql://`, `postgres://`, or `sqlite:///` |
| `RSS_MCP_AUTH_TOKEN` | unset | HTTP bearer token; when unset (and `RSS_MCP_AUTH_TOKENS` is unset), HTTP auth is disabled |
| `RSS_MCP_AUTH_TOKENS` | unset | Comma-separated bearer tokens for rotation |
| `RSS_MCP_USER_AGENT` | `rss-mcp/<version> (+repo)` | Default fetch `User-Agent` (overridable per feed) |
| `RSS_MCP_FETCH_CONCURRENCY` | `8` | Max concurrent feed fetches |
| `RSS_MCP_REFRESH_INTERVAL` | unset | In-process refresh interval in seconds; leave unset when using Temporal |
| `RSS_MCP_DISABLE_AFTER_FAILURES` | `5` | Consecutive failures before auto-disabling (`0` = never auto-disable) |
| `RSS_MCP_RETENTION_DAYS` | unset | Retention window in days; prunes hourly when set (starred entries are kept) |
| `RSS_MCP_RATE_LIMIT_PER_MINUTE` | `120` | Requests per minute per token/IP (`0` = disabled) |
| `RSS_MCP_OTEL_OTLP_ENDPOINT` | unset | OTLP/HTTP trace endpoint; requires the `[otel]` extra |
| `RSS_MCP_METRICS_TOKEN` | unset | Bearer token for `/metrics`; when unset, `/metrics` returns 404 |
| `RSS_MCP_BLOCKED_TAGS` | unset | Comma-separated tags whose feeds are never fetched, listed, edited, or read by any caller (no tool argument lifts it). Blocked feeds look absent; stored entries remain in the database but are hidden |
| `RSS_MCP_ALLOW_UNAUTH` | unset | `1` allows streamable-HTTP without a bearer token on a non-loopback bind; otherwise that combination is refused at startup (for deployments behind an authenticating proxy) |
| `RSS_MCP_TOKEN_TOOLS` | unset | Per-token tool allowlists keyed by the token fingerprint (`<sha256[:12]>=list_subscriptions,fetch_feed`), e.g. to keep the Temporal worker from holding full authority. `tools/list` is filtered too |
| `RSS_MCP_MAX_TTL_MINUTES` | `10080` | Ceiling on the refresh interval a feed may request through its RSS `ttl` hint; `0` disables the clamp |
| `RSS_MCP_LOG_FORMAT` | unset | Set to `json` for JSON Lines logs on stderr |
