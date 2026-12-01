# Observability

Three layers, each answering a different question: **logs** tell you what happened, **traces** tell you where a call went and how long it took, and **metrics** tell you the current state of the library (backlogs, stalls, lock contention).

## 1. Logs (on by default)

- Human-readable lines by default; `RSS_MCP_LOG_FORMAT=json` writes one JSON object per line to `stderr`.
- Fields: `ts` (ISO 8601 UTC), `level`, `logger`, `msg`; HTTP requests add `http_method`, `http_path`, `mcp_method`, `mcp_name`; when OTel is enabled, `trace_id` and `span_id` are included.
- Rate-limit rejections (`429`) log a `WARNING` with a hashed `client=` (token or IP, never raw), `path`, and limit. Logged at most once per minute per client so log volume does not scale with request rate; this path produces no span (see blind spots below), so the log line is the only trace.
- Auth failures (`401`) likewise log a `WARNING` at most once per minute per caller: `caller=` is a truncated hash of the presented token (or IP hash when no token was sent), plus `path`. Covers both `/mcp` bearer auth and `/metrics` token auth. Behind Caddy, container traffic shares the Docker bridge IP, so unauthenticated 401s throttle globally to once per minute.
- Common queries:

```bash
docker logs --since 1h rss-mcp | jq -c 'select(.level=="ERROR")'
docker logs rss-mcp | jq -c 'select(.msg|test("prune"))'
docker logs rss-mcp | jq -c 'select(.trace_id=="<id>")'   # correlate with Tempo
```

## 2. Traces (optional, requires `[otel]` extra)

```bash
pip install 'rss-mcp-server[otel]'
RSS_MCP_OTEL_OTLP_ENDPOINT=http://tempo:4318/v1/traces
```

- The MCP SDK's `OpenTelemetryMiddleware` wraps each JSON-RPC message in a span (`gen_ai.*` conventions) and propagates W3C `traceparent`.
- Custom spans: `rss.feed_fetch` (`rss.subscription.id`, `rss.feed.host`; **never records the full URL**, keeping credentials out of traces) and `rss.refresh_all` (`rss.round.*`).
- Outbound HTTP (feed fetches and full-article extraction) is instrumented via `httpx`, emitting `GET` client spans under `rss.feed_fetch` / `tools/call read_entry` with `http.status_code`. **URLs are stripped to scheme/host/port/path** (query, fragment, and userinfo never reach Tempo), and headers are never recorded. Set `OTEL_PYTHON_HTTPX_DISABLED=true` to disable httpx instrumentation alone. The instrumentation package ships in the `[otel]` extra; if missing at runtime, a single `WARNING` is logged and the rest of tracing continues.
- Zero overhead when off: no provider is installed without an endpoint.
- Resource attributes and sampling use standard `OTEL_*` variables without code changes — e.g. `OTEL_RESOURCE_ATTRIBUTES=deployment.environment=prod` separates production containers from local `uvx` runs in Tempo, and `OTEL_TRACES_SAMPLER` works as usual. These are not `RSS_MCP_*` variables and are outside the freeze manifest.

## 3. Metrics (`/metrics`, requires token)

When `RSS_MCP_METRICS_TOKEN` is unset, `/metrics` returns 404. When set, requests must present `Authorization: Bearer <token>`. Output is Prometheus text format; each scrape opens a dedicated connection outside the request-handling transaction.

| Metric | Type | Meaning |
|---|---|---|
| `rss_mcp_up` | gauge | `1` when the database was readable on this scrape (degrades to `up 0` on failure) |
| `rss_mcp_info{version,engine}` | gauge | Package version and storage engine |
| `rss_mcp_subscriptions{state}` | gauge | Mutually exclusive health buckets: `ok`, `failing`, `disabled`, `muted`, `never_fetched` (**sum = total subscriptions**) |
| `rss_mcp_feeds_empty` | gauge | Overlay metric: feeds whose last successful parse returned 0 items (`NULL` = never fetched, not counted) |
| `rss_mcp_entries{state}` | gauge | `total`, `unread`, `starred`, `filtered`, `held`, `duplicates_hidden` |
| `rss_mcp_feed_last_success_timestamp_seconds{host}` | gauge | Last successful fetch timestamp per host |
| `rss_mcp_feed_consecutive_failures{host}` | gauge | Sum of consecutive failures per host |
| `rss_mcp_last_successful_fetch_timestamp_seconds` | gauge | Most recent successful fetch across all feeds |
| `rss_mcp_refresh_interval_seconds` | gauge | In-process refresh interval; `0` = external driver |
| `rss_mcp_retention_days` | gauge | Retention window in days; `0` = disabled |
| `rss_mcp_prune_last_run_timestamp_seconds` | gauge | Timestamp of the last prune run (including no-ops); omitted if never run |
| `rss_mcp_prune_removed_total` | counter | Cumulative pruned entries |
| `rss_mcp_digest_pending` | gauge | Visible unread entries not yet delivered by a digest |
| `rss_mcp_digest_delivered_24h` | gauge | Entries delivered in the last 24 hours |
| `rss_mcp_tag_pending{tag}` | gauge | Pending unread count per tag (excludes `muted`, includes `disabled`) |
| `rss_mcp_db_idle_in_transaction` | gauge | Connections idle in transaction (PostgreSQL only) |
| `rss_mcp_db_lock_waiters` | gauge | Sessions waiting on locks (PostgreSQL only) |
| `rss_mcp_db_connections` | gauge | Total connections to the database (PostgreSQL only) |
| `rss_mcp_status_warnings` | gauge | Length of `server_status.warnings`; **alert on `> 0`** |

Metric names and label keys are part of the 1.0 frozen surface; see [stability.md](./stability.md).

## Self-inspection (`server_status`)

The `server_status` tool and `rss-mcp status` CLI emit the same JSON:

```json
{
  "database": {"engine": "postgres", "subscriptions": 79, "entries": 5767, "unread": 5767,
               "starred": 0, "filtered": 0, "held": 0, "duplicates_hidden": 0},
  "feeds": {"ok": 79, "failing": 0, "disabled": 0, "muted": 0, "never_fetched": 0,
            "total": 79, "empty": 0},
  "fetching": {"driver": "external-or-manual", "last_successful_fetch_at": "...", "...": "..."},
  "retention": {"retention_days": 90, "last_prune_at": "...", "last_prune_removed": 0,
                "prune_total_removed": 0, "seconds_since_last_prune": 812},
  "reading": {"pending": 5767, "delivered_24h": 0, "by_tag": {"tech": 3705, "...": 0}},
  "failing_feeds": [],
  "warnings": []
}
```

`warnings` covers silent failures seen in practice: retention configured but prune never ran or is >3 hours overdue, no successful fetch in 24 hours, database older than a day with zero successful fetches, failing feeds, feeds that fetch cleanly with 0 items, and **any connection idle in transaction for more than 5 minutes** (which holds an `ACCESS SHARE` lock and blocks the next migration — the 2026-11-21 incident). `server_status.database_health` reports those counters directly. **Deliberately disabled feeds are not warnings.**

## Reference dashboard and alerts (Grafana)

`grafana.wuhan.dev/d/rss-mcp/rss-mcp` organizes its panels into three groups:

- **Traffic** (Tempo span metrics): request rate by span name, feed fetch latency p50/p95/p99, outcome breakdown (`status_code`)
- **Health** (`/metrics`): service up, unread/total entries, failing/disabled feeds, time since last prune
- **Consumption**: pending (undelivered), 24h delivered, empty feeds, pending by tag

Alert rules:

| Condition | Meaning |
|---|---|
| `rss_mcp_up < 1` | Database unreachable or `/metrics` scrape failing |
| `rss_mcp_status_warnings > 0` | Self-inspection reported a problem (check `warnings`) |
| `(time() - rss_mcp_prune_last_run_timestamp_seconds) > 21600` | Prune stalled for >6h (the 0.3.5 silent-failure mode) |
| `(rss_mcp_digest_pending > 500) and (rss_mcp_digest_delivered_24h == 0)` | Backlog growing with no digest consumed in 24h |
| `rss_mcp_db_lock_waiters > 0` for 5m | Sessions waiting on locks; risks blocking migrations |

> Note: Grafana 11.5.1's Tempo datasource does not support TraceQL search inside dashboard panels (`backend TraceQL search queries are not supported`). The dashboard uses Explore deep links plus span-metrics tables instead; this is a Grafana version limitation, not a data gap.

## Known blind spots

- **No HTTP-layer spans.** The SDK middleware wraps JSON-RPC messages only, so `/healthz`, `/metrics`, SSE `GET /mcp`, session `DELETE /mcp`, `401` auth rejections, and `429` rate-limit rejections do not emit traces. This is intentional: ASGI auto-instrumentation would double-count every `POST /mcp` in span metrics (HTTP span + message span) and require filtering health checks and scrapes. `401` and `429` go to logs (above); `/healthz` is covered by `rss_mcp_up`.
- Metrics reflect state **at scrape time** and miss short spikes between scrapes; use traces for per-call detail.
- `duplicates_hidden` counts entries with `duplicate_of` set; identical URLs across feeds without a shared keeper are not counted.
- Log rotation is left to the container runtime (`json-file`, 10 MB × 3); long-term retention requires an external collector.
