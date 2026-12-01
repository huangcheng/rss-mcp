# rss-mcp Documentation

An agent-only RSS and Atom server with a single job: fetch subscriptions and hand them out in the shape your host needs. No GUI, no multi-user accounts, no built-in model — summarization and judgment belong to the host.

## Start here

- **[Tool reference](./tools.md)** — parameters and semantics for all 17 tools, plus when the two resources push updates
- **[Deployment](./deployment.md)** — stdio, Docker, PostgreSQL, Temporal, backup/restore, and environment variables
- **[Observability](./observability.md)** — logs, traces, `/metrics`, `server_status`, and the reference dashboard
- **[Stability policy](./stability.md)** — the 1.0 frozen surface, breaking-change rules, deprecation process, and soak gate

## Thirty-second version

```bash
# Local stdio
uvx rss-mcp-server

# Remote HTTP (protected by a bearer token)
docker run -d --name rss-mcp -p 127.0.0.1:8000:8000 \
  -e RSS_MCP_AUTH_TOKEN=<bearer> -v rss-data:/data rss-mcp-server:0.8.3
```

Connect your host to `http://127.0.0.1:8000/mcp` (`Authorization: Bearer <bearer>`), call `server_status` to check health, add feeds with `add_subscription` or `import_opml`, and start reading with `get_digest`.

## Design trade-offs

1. **Single-user, no auth system**: one bearer token (or a comma-separated list for rotation). No accounts, no OAuth, no per-user databases.
2. **Agent-only**: every output is structured JSON; no HTML pages, no email or push notifications — the host handles presentation.
3. **Cache, not archive**: entries older than `RSS_MCP_RETENTION_DAYS` are pruned (starred entries are spared). Export with `export-db` or raise the retention window if you need long-term storage.
4. **Polite fetching**: honors RSS `ttl`, `skipHours`, and `skipDays`, per-feed minimum intervals, conditional requests (`ETag` / `Last-Modified`), and a global concurrency cap. Does not check `robots.txt` (subscribing to a feed URL is itself the request); feeds behind aggressive bot blockers are better removed.

## Directory layout

```
src/rss_mcp/         Server (server.py is the MCP layer; store/dialect are storage)
scheduler/           Temporal worker (optional external fetch driver)
deploy/temporal/     Self-hosted Temporal compose stack
docs/                This directory
scripts/             uvx smoke test and freeze-manifest updater
tests/               Unit, PostgreSQL integration, and live-network tests
```
