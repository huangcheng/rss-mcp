# Stability Policy (1.0 Freeze Draft)

Status: **candidate-freeze** (soaking since 2026-11-20, targeting 1.0.0)

This document defines what counts as a breaking change after 1.0 and the process required to make one. The machine-readable contract lives in [`freeze-manifest.json`](./freeze-manifest.json) and is enforced in CI by `tests/test_freeze_manifest.py`: any change to tool schemas, resources, prompts, CLI flags, environment variables, or metric names without an intentional manifest update fails CI.

## Frozen surface (after 1.0, changes must follow the process below)

| Surface | Scope | Manifest field |
|---|---|---|
| MCP tools | Names and full `inputSchema` of all 17 tools (parameter names, types, required flags, defaults, `anyOf` structure) | `mcp.tools` |
| MCP resources | URIs for `rss://subscriptions` and `rss://entries/unread` | `mcp.resources` |
| MCP prompts | `daily-digest` | `mcp.prompts` |
| CLI | Subcommands `serve`/`status`/`digest`/`export-db`/`import-db`, the four `serve` flags, and default subcommand `serve` | `cli` |
| Environment variables | `RSS_MCP_*` names and semantics (widening accepted values is non-breaking; renaming is breaking) | `env` |
| Metrics | `rss_mcp_*` metric family names and label keys (adding new metrics is non-breaking; renaming or removing is breaking) | `metrics` |
| Database schema | Table, column, and index names; migrations are additive only and never alter semantics without a migration | — (covered by migration tests) |

**Not frozen**: tool description copy, log phrasing, dashboard layouts, internal module layout, README wording. These may change at any time without deprecation.

## What counts as a breaking change

- Removing or renaming a tool, parameter, resource, prompt, subcommand, environment variable, or metric
- Making an optional parameter required, or narrowing its type (`str` → `int`, dropping an `anyOf` branch)
- Renaming, removing, or changing the type of a frozen response field
- Changing a default value in a way that alters the meaning of existing calls (e.g. `per_feed` default `3` → `0`)

**Non-breaking**: adding tools, optional parameters, response fields, metrics, or environment variables; widening types; documentation or copy edits.

## Deprecation process

1. **Mark**: annotate `deprecated since 0.x` in the docstring and docs/README with the replacement, shipping the replacement at the same time.
2. **Keep for at least one minor release**: deprecated in `0.A` → earliest removal is `0.A+2` (leaving at least one full minor release for hosts to migrate).
3. **Record**: update `docs/freeze-manifest.json` in the same commit and add a line under `Deprecations` in `ROADMAP.md` (symbol, replacement, planned removal version).
4. **Remove**: update the manifest and docs alongside the removal; CI verifies all three stay in sync.

## Versioning

- `0.x.y`: bumping `x` adds features or changes behavior; bumping `y` is fixes and docs.
- From `1.0.0` onward: `MAJOR` is reserved for breaking changes defined above, `MINOR` adds capabilities, `PATCH` fixes bugs.
- MCP protocol tracking: `serverInfo.version` follows the package version; protocol negotiation is tested separately on SDK upgrades and is not considered a breaking change of this project.

## 1.0 entry criteria (soak gate)

All five must hold:

1. **14 consecutive days** since 2026-11-20 with no schema migrations and no frozen-surface changes (proven by the manifest test).
2. 14 consecutive days in production with `rss_mcp_up = 1`, `rss_mcp_status_warnings = 0`, and no failing or empty feeds.
3. At least 2 consecutive successful Sunday runs of `verify-backup.sh` logging `status:"ok"`.
4. Real digest consumption on at least 7 days (`rss_mcp_digest_delivered_24h > 0`), proving the incremental reading loop is exercised in practice.
5. `docs/` covers tool reference, deployment, and observability, matching the freeze manifest.

If any criterion is unmet, stay on `0.x` rather than cutting 1.0 early.

## Updating the freeze manifest

```bash
# After an intentional frozen-surface change:
uv run python scripts/update_freeze_manifest.py   # or edit manual sections (env, metrics, cli) directly
# Verify:
uv run pytest tests/test_freeze_manifest.py -q
```

> The manifest is a **hand-reviewed contract**, not a build artifact — auto-generating it blindly would defeat the point of explicit review. The test checks parity; a human decides whether the change is deliberate.
