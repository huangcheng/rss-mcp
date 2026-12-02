from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import urljoin

import anyio
import httpx
from lxml import html as lxml_html
from readability import Document

from rss_mcp.url_guard import MAX_REDIRECTS, ensure_safe_target, validate_http_url

logger = logging.getLogger(__name__)
MAX_ARTICLE_BYTES = 5 * 1024 * 1024
# lxml has no parse deadline: a hostile document can keep a worker thread busy
# for minutes. The caller gives up after this and falls back to the summary.
_EXTRACT_SECONDS = 30.0
_WHITESPACE = re.compile(r"[^\S\n]+")
_BLANK_LINES = re.compile(r"\n{3,}")
_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "caption",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "ul",
    }
)
_HTML_TYPES = frozenset(
    {
        "text/html",
        "text/plain",
        "application/xhtml+xml",
        "application/xml",
        "text/xml",
    }
)


def _media_type(response: httpx.Response) -> str | None:
    raw = response.headers.get("content-type")
    if not isinstance(raw, str) or not raw.strip():
        return None
    return raw.split(";", 1)[0].strip().lower() or None


def _allows_extract(response: httpx.Response) -> bool:
    media = _media_type(response)
    if media is None:
        return True
    return media in _HTML_TYPES or media.endswith("+xml")


def _looks_textual(body: bytes) -> bool:
    sample = body[:4096]
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return True
    return b"\x00" not in sample


async def _read_limited(response: httpx.Response) -> bytes | None:
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > MAX_ARTICLE_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _separate_blocks(root) -> None:
    for element in root.iter():
        tag = element.tag
        if not isinstance(tag, str) or tag.lower() not in _BLOCK_TAGS:
            continue
        element.tail = "\n" + (element.tail or "")


def _plain_text(summary_html: str) -> str | None:
    root = lxml_html.fromstring(summary_html)
    _separate_blocks(root)
    text = root.text_content().replace("\r\n", "\n").replace("\r", "\n")
    text = _WHITESPACE.sub(" ", text)
    text = _BLANK_LINES.sub("\n\n", text)
    lines = [line.strip() for line in text.split("\n")]
    cleaned = "\n".join(line for line in lines if line).strip()
    return cleaned or None


def _extract_sync(body: bytes, url: str) -> str | None:
    summary = Document(body, url=url).summary()
    return _plain_text(summary)


async def fetch_article_text(
    url: str,
    *,
    user_agent: str,
    timeout: float = 30.0,
) -> str | None:
    try:
        current = validate_http_url(url, allow_private=False)
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            headers={"User-Agent": user_agent},
        ) as client:
            body: bytes | None = None
            final_url = current
            for _ in range(MAX_REDIRECTS + 1):
                current = await ensure_safe_target(client, current, allow_private=False)
                async with client.stream("GET", current, follow_redirects=False) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            return None
                        current = urljoin(str(response.url), location)
                        continue
                    if response.status_code != 200 or not _allows_extract(response):
                        return None
                    body = await _read_limited(response)
                    final_url = str(response.url)
                    break
            else:
                return None
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeEncodeError, ValueError):
        return None
    if not body or not body.strip() or not _looks_textual(body):
        return None
    try:
        with anyio.fail_after(_EXTRACT_SECONDS):
            return await asyncio.to_thread(_extract_sync, body, final_url)
    except TimeoutError:
        # The parse itself cannot be interrupted; the caller stops waiting and
        # the executor thread finishes on its own.
        logger.warning("article extraction exceeded %.0fs: %s", _EXTRACT_SECONDS, final_url)
        return None
    except Exception:
        return None
