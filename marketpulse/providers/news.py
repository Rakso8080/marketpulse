"""Public RSS/Atom news collection.

Feeds are fetched through the shared cached fetcher with ``crawl=True``, so the
site's ``robots.txt`` is consulted and honoured. A single failing or disallowed
feed never aborts collection from the others; each feed's status is reported.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional, Sequence

from marketpulse.config import FeedSource
from marketpulse.domain import NewsRecord, normalize_title, to_epoch
from marketpulse.logging_setup import get_logger
from marketpulse.providers.base import BaseProvider, NewsCollection
from marketpulse.providers.http import (
    FetchError,
    ProviderUnavailable,
    RateLimited,
    RobotsDenied,
)

log = get_logger("marketpulse.provider.news")

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_CASHTAG_RE = re.compile(r"\$([A-Za-z]{1,6})\b")


def clean_text(value: Optional[str], limit: int = 1200) -> str:
    if not value:
        return ""
    text = html.unescape(html.unescape(value))
    text = _TAG_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    return text[:limit]


def extract_cashtags(*values: Optional[str]) -> tuple:
    found = set()
    for value in values:
        if not value:
            continue
        for match in _CASHTAG_RE.finditer(value):
            found.add(match.group(1).upper())
    return tuple(sorted(found))


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _children(element: ET.Element, name: str) -> List[ET.Element]:
    return [child for child in list(element) if _local(child.tag) == name]


def _child(element: ET.Element, name: str) -> Optional[ET.Element]:
    for child in list(element):
        if _local(child.tag) == name:
            return child
    return None


def _child_text(element: ET.Element, *names: str) -> str:
    for name in names:
        child = _child(element, name)
        if child is not None and child.text and child.text.strip():
            return child.text.strip()
    return ""


def _parse_date(element: ET.Element) -> Optional[int]:
    raw = _child_text(element, "pubdate", "published", "updated", "date", "issued")
    if not raw:
        return None
    moment: Optional[datetime] = None
    try:
        parsed = parsedate_to_datetime(raw)
        moment = parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, IndexError):
        try:
            moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    ts = to_epoch(moment)
    if ts is None:
        return None
    # A feed with a clock skew must not be able to fabricate "future" news that
    # would distort the scanner's recency windows.
    now = int(datetime.now(timezone.utc).timestamp())
    return min(ts, now + 300)


def _item_link(element: ET.Element) -> str:
    # RSS 2.0: <link>text</link>; Atom: <link rel="alternate" href="..."/>
    for child in _children(element, "link"):
        href = child.get("href")
        rel = (child.get("rel") or "alternate").lower()
        if href and rel in ("alternate", ""):
            return href.strip()
    text = _child_text(element, "link")
    if text:
        return text
    guid = _child_text(element, "guid", "id")
    if guid.startswith("http"):
        return guid
    return ""


def parse_feed(text: str, feed: FeedSource, limit: int = 40) -> List[NewsRecord]:
    """Parse RSS 2.0, RSS 1.0 (RDF) and Atom into news records."""
    payload = text.lstrip("\ufeff \t\r\n")
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise FetchError("could not parse {} feed: {}".format(feed.name, exc)) from exc

    root_name = _local(root.tag)
    if root_name == "rss":
        channel = _child(root, "channel")
        items = _children(channel, "item") if channel is not None else []
    elif root_name == "rdf":
        items = _children(root, "item")
    elif root_name == "feed":
        items = _children(root, "entry")
    else:
        raise FetchError("{} returned an unsupported feed root <{}>".format(feed.name, root_name))

    records: List[NewsRecord] = []
    seen = set()
    for item in items:
        if len(records) >= limit:
            break
        title = clean_text(_child_text(item, "title"), limit=400)
        if not title:
            continue
        url = _item_link(item)
        if not url:
            continue
        key = normalize_title(title)
        if not key or key in seen:
            continue
        seen.add(key)

        summary = clean_text(
            _child_text(item, "description", "summary", "content", "encoded"), limit=1200
        )
        author = clean_text(_child_text(item, "author", "creator"), limit=120)
        if not author:
            author_node = _child(item, "author")
            if author_node is not None:
                author = clean_text(_child_text(author_node, "name"), limit=120)

        categories = []
        for node in _children(item, "category"):
            if node.get("term"):
                categories.append(node.get("term"))
            elif node.text:
                categories.append(node.text.strip())
        tags = tuple(dict.fromkeys([feed.category] + [c for c in categories if c][:5]))

        records.append(
            NewsRecord(
                source=feed.name,
                url=url,
                title=title,
                summary=summary or None,
                author=author or None,
                published_ts=_parse_date(item),
                category=feed.category,
                tags=tags,
                symbols=extract_cashtags(title, summary),
                raw={"feed": feed.url},
            )
        )
    return records


class NewsProvider(BaseProvider):
    slug = "rss"
    name = "Public RSS feeds"
    category = "news"
    requires_key = False
    docs_url = "https://www.rssboard.org/rss-specification"

    def limits(self) -> tuple:
        return (
            "Feed polling is capped at 10 requests/minute per host with a 10-minute cache.",
            "robots.txt is checked before each feed host is polled.",
        )

    def notes(self) -> tuple:
        return (
            "Headlines and summaries only; full article text is never mirrored.",
            "Sentiment is computed from headline + summary with a transparent lexicon.",
        )

    def fetch(
        self,
        feeds: Optional[Sequence[FeedSource]] = None,
        limit_per_feed: Optional[int] = None,
    ) -> NewsCollection:
        self.require_available()
        feeds = list(feeds or self.settings.feeds)
        limit = int(limit_per_feed or self.settings.news_limit_per_feed)
        collection = NewsCollection()
        seen_titles = set()

        for feed in feeds:
            status: Dict[str, Any] = {"feed": feed.name, "url": feed.url, "items": 0}
            try:
                response = self.fetcher.get_text(
                    self.slug,
                    feed.url,
                    ttl=self.settings.cache_ttls.get("news", 600),
                    crawl=True,
                )
                records = parse_feed(response.text, feed, limit=limit)
                fresh = 0
                for record in records:
                    key = normalize_title(record.title)
                    if key in seen_titles:
                        continue
                    seen_titles.add(key)
                    collection.records.append(record)
                    fresh += 1
                status.update(
                    {
                        "status": "ok",
                        "items": fresh,
                        "from_cache": response.from_cache,
                    }
                )
            except RobotsDenied as exc:
                status.update({"status": "blocked", "error": str(exc)})
                collection.errors.append("{}: {}".format(feed.name, exc))
                log.info("feed %s blocked by robots.txt", feed.name)
            except RateLimited as exc:
                # One throttled host must not stop the other feeds.
                status.update({"status": "error", "error": str(exc)})
                collection.errors.append("{}: {}".format(feed.name, exc))
                log.warning("feed %s rate-limited: %s", feed.name, exc)
            except ProviderUnavailable as exc:
                # Offline/quota problems are fatal for the whole collection.
                raise exc
            except FetchError as exc:
                status.update({"status": "error", "error": str(exc)})
                collection.errors.append("{}: {}".format(feed.name, exc))
                log.warning("feed %s failed: %s", feed.name, exc)
            collection.feeds.append(status)

        return collection
