from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from rss_mcp import __version__

_DEFAULT_USER_AGENT = f"rss-mcp/{__version__} (+https://github.com/huangcheng/rss-mcp)"


def _int_env(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _optional_int_env(name: str) -> int | None:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def _bool_env(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


def _token_tools_env(name: str) -> dict[str, tuple[str, ...]]:
    """Per-token tool allowlists keyed by the token's 12-character fingerprint
    (the same `rss-mcp-<hash>` id the server logs and reports).

    `RSS_MCP_TOKEN_TOOLS="7e35aaaea6b8=list_subscriptions,fetch_feed;..."`
    """
    mapping: dict[str, tuple[str, ...]] = {}
    for entry in (os.environ.get(name) or "").split(";"):
        fingerprint, sep, tools = entry.strip().partition("=")
        if not sep:
            continue
        allowed = tuple(tool.strip() for tool in tools.split(",") if tool.strip())
        if fingerprint.strip() and allowed:
            mapping[fingerprint.strip().lower()] = allowed
    return mapping


@dataclass(frozen=True)
class Settings:
    db_path: Path
    user_agent: str
    db_url: str | None = None
    default_limit: int = 20
    max_limit: int = 100
    fetch_entry_cap: int = 50
    auth_token: str | None = None
    auth_tokens: tuple[str, ...] = ()
    fetch_concurrency: int = 8
    refresh_interval: int | None = None
    disable_after_failures: int = 5
    retention_days: int | None = None
    rate_limit_per_minute: int = 120
    otel_otlp_endpoint: str | None = None
    metrics_token: str | None = None
    # Tags whose feeds are never fetched or shown to any caller. No tool
    # argument can lift this.
    blocked_tags: tuple[str, ...] = ()
    # Serve streamable-HTTP without a bearer token on a non-loopback bind.
    # Only for deployments fronted by an authenticating proxy.
    allow_unauth: bool = False
    # Optional per-token tool allowlists, keyed by token fingerprint.
    token_tools: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # Ceiling on the refresh interval a feed may request through its own ttl
    # hint (minutes). 0 disables the clamp.
    max_ttl_minutes: int = 10080

    def tokens(self) -> list[str]:
        combined = list(self.auth_tokens)
        if self.auth_token:
            combined.append(self.auth_token)
        seen: set[str] = set()
        unique: list[str] = []
        for token in combined:
            if token and token not in seen:
                seen.add(token)
                unique.append(token)
        return unique


def _tag_list_env(name: str) -> tuple[str, ...]:
    """Comma-separated tags from an env var: trimmed, blanks and repeats dropped."""
    return tuple(
        dict.fromkeys(
            part.strip() for part in (os.environ.get(name) or "").split(",") if part.strip()
        )
    )


def load_settings() -> Settings:
    raw_db = os.environ.get("RSS_MCP_DB")
    if raw_db and raw_db.strip():
        db_path = Path(raw_db.strip()).expanduser()
    else:
        db_path = Path.home() / ".local" / "share" / "rss-mcp" / "rss.db"
    user_agent = os.environ.get("RSS_MCP_USER_AGENT") or _DEFAULT_USER_AGENT
    auth_token = (os.environ.get("RSS_MCP_AUTH_TOKEN") or "").strip() or None
    auth_tokens = tuple(
        part.strip()
        for part in (os.environ.get("RSS_MCP_AUTH_TOKENS") or "").split(",")
        if part.strip()
    )
    return Settings(
        db_path=db_path,
        user_agent=user_agent,
        db_url=(os.environ.get("RSS_MCP_DB_URL") or "").strip() or None,
        auth_token=auth_token,
        auth_tokens=auth_tokens,
        fetch_concurrency=max(1, _int_env("RSS_MCP_FETCH_CONCURRENCY", 8)),
        refresh_interval=_optional_int_env("RSS_MCP_REFRESH_INTERVAL"),
        disable_after_failures=max(0, _int_env("RSS_MCP_DISABLE_AFTER_FAILURES", 5)),
        retention_days=_optional_int_env("RSS_MCP_RETENTION_DAYS"),
        rate_limit_per_minute=max(0, _int_env("RSS_MCP_RATE_LIMIT_PER_MINUTE", 120)),
        otel_otlp_endpoint=(os.environ.get("RSS_MCP_OTEL_OTLP_ENDPOINT") or "").strip() or None,
        metrics_token=(os.environ.get("RSS_MCP_METRICS_TOKEN") or "").strip() or None,
        blocked_tags=_tag_list_env("RSS_MCP_BLOCKED_TAGS"),
        allow_unauth=_bool_env("RSS_MCP_ALLOW_UNAUTH"),
        token_tools=_token_tools_env("RSS_MCP_TOKEN_TOOLS"),
        max_ttl_minutes=_int_env("RSS_MCP_MAX_TTL_MINUTES", 10080),
    )