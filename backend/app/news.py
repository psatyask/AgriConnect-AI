"""Real headlines for the news ticker: official RSS feeds, read by the server and cached.

Only fixed addresses listed here are ever fetched (nothing a visitor types reaches this code). If a feed is down we keep showing the last
headlines we got; if we never got any, the page falls back to its labelled demo ticker.
"""
import logging
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests
from fastapi import APIRouter

log = logging.getLogger("assistant")
router = APIRouter(prefix="/api", tags=["news"])

# country -> [(name shown next to a headline, feed address)]. India is parked, so it has no real feed yet.
FEEDS: dict[str, list[tuple[str, str]]] = {
    "US": [("USDA", "https://www.usda.gov/rss/latest-releases.xml")],
}
FRESH_SECONDS = 30 * 60          # ask the feed again after this long
KEEP_SECONDS = 24 * 60 * 60      # serve the old headlines this long if the feed stops answering
MAX_BYTES = 1_000_000
PER_COUNTRY = 12

_cache: dict[str, tuple[float, list[dict]]] = {}   # country -> (when fetched, headlines)


def _when(text: str) -> str | None:
    """An RSS (RFC 822) or Atom (ISO 8601) date as an ISO string in UTC, or None if it cannot be read."""
    for parse in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            d = parse(text.strip().replace("Z", "+00:00"))
            return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError):
            continue
    return None


def parse_feed(xml_bytes: bytes, source: str) -> list[dict]:
    """Headlines from an RSS 2.0 or Atom feed: {"title", "source", "url", "published"}. Only http(s) links are kept."""
    root = ET.fromstring(xml_bytes)
    out = []
    for item in root.iter():
        tag = item.tag.rsplit("}", 1)[-1]
        if tag not in ("item", "entry"):
            continue
        kids = {c.tag.rsplit("}", 1)[-1]: c for c in item}
        title = (kids["title"].text or "").strip() if "title" in kids else ""
        link = kids.get("link")
        url = ((link.get("href") if link is not None and link.get("href") else link.text) or "").strip() if link is not None else ""
        date = next((kids[k].text for k in ("pubDate", "published", "updated", "date") if k in kids and kids[k].text), "")
        if title and url.startswith(("http://", "https://")):
            out.append({"title": title[:200], "source": source, "url": url, "published": _when(date) if date else None})
    return out


def _fetch(source: str, url: str) -> list[dict]:
    r = requests.get(url, timeout=8, headers={"User-Agent": "AgriConnect/1.0 (news ticker)"}, stream=True)
    r.raise_for_status()
    body = r.raw.read(MAX_BYTES + 1, decode_content=True)
    if len(body) > MAX_BYTES:
        raise ValueError("feed is too large")
    return parse_feed(body, source)


def headlines(country: str, now: float | None = None) -> list[dict]:
    """The newest headlines for a country, from cache when fresh, else from the feeds, else the last good copy."""
    now = time.time() if now is None else now
    feeds = FEEDS.get(country, [])
    if not feeds:
        return []
    cached = _cache.get(country)
    if cached and now - cached[0] < FRESH_SECONDS:
        return cached[1]
    items: list[dict] = []
    for source, url in feeds:
        try:
            items += _fetch(source, url)
        except Exception as exc:   # one broken feed must not take the ticker down
            log.warning("news feed %s failed: %s: %s", source, type(exc).__name__, str(exc)[:150])
    if items:
        items = sorted(items, key=lambda i: i["published"] or "", reverse=True)[:PER_COUNTRY]
        _cache[country] = (now, items)
        return items
    if cached and now - cached[0] < KEEP_SECONDS:
        return cached[1]                                # the feed is down: the old headlines are better than none
    return []


@router.get("/news")
def news(country: str = "US") -> dict:
    return {"items": headlines(country.upper()[:2])}
