"""Reddit public discussion sentiment, via Reddit's OAuth API.

Deliberately **not** implemented by scraping. Reddit's robots.txt disallows
crawling ``/r/*/.rss`` and the public JSON endpoints now return 403 without
OAuth, so the only permitted path is the official API with client credentials.
Without ``REDDIT_CLIENT_ID`` / ``REDDIT_CLIENT_SECRET`` this provider reports
itself unavailable and makes no request.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from marketpulse.domain import NewsRecord
from marketpulse.logging_setup import get_logger
from marketpulse.providers.base import BaseProvider, NewsCollection
from marketpulse.providers.http import FetchError, ProviderUnavailable
from marketpulse.providers.news import clean_text, extract_cashtags

log = get_logger("marketpulse.provider.reddit")

TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
API_BASE = "https://oauth.reddit.com"


class RedditProvider(BaseProvider):
    slug = "reddit"
    name = "Reddit (OAuth)"
    category = "social"
    requires_key = True
    docs_url = "https://www.reddit.com/dev/api/"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._token: Optional[str] = None
        self._token_expires: float = 0.0

    def limits(self) -> tuple:
        return (
            "Reddit OAuth free tier: 100 queries/minute per client.",
            "MarketPulse self-limits to 10 requests/minute and caches for 10 minutes.",
            "Requires REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET ('script' or 'web' app).",
        )

    def notes(self) -> tuple:
        return (
            "No scraping: Reddit's robots.txt disallows /r/*/.rss for generic agents.",
            "This provider cannot be exercised without your own Reddit API credentials.",
        )

    def _access_token(self) -> str:
        if self._token and time.time() < self._token_expires - 30:
            return self._token
        payload = self.fetcher.post_form_json(
            self.slug,
            TOKEN_URL,
            {"grant_type": "client_credentials"},
            auth=(self.settings.reddit_client_id, self.settings.reddit_client_secret),
        )
        token = (payload or {}).get("access_token") if isinstance(payload, dict) else None
        if not token:
            raise ProviderUnavailable(
                "Reddit rejected the client credentials; check REDDIT_CLIENT_ID/SECRET",
                provider=self.slug,
            )
        expires_in = 3600
        try:
            expires_in = int((payload or {}).get("expires_in") or 3600)
        except (TypeError, ValueError):
            pass
        self._token = str(token)
        self._token_expires = time.time() + expires_in
        return self._token

    def fetch_posts(
        self,
        subreddits: Optional[Sequence[str]] = None,
        limit_per_sub: int = 25,
    ) -> NewsCollection:
        self.require_available()
        token = self._access_token()
        collection = NewsCollection()
        for subreddit in list(subreddits or self.settings.reddit_subreddits):
            status: Dict[str, Any] = {"feed": "r/" + subreddit, "items": 0}
            try:
                payload = self.fetcher.get_json(
                    self.slug,
                    "{}/r/{}/hot".format(API_BASE, subreddit),
                    params={"limit": int(limit_per_sub), "raw_json": 1},
                    ttl=self.settings.cache_ttls.get("reddit", 600),
                    headers={"Authorization": "Bearer " + token},
                )
                records = self._records(payload if isinstance(payload, dict) else {})
                collection.records.extend(records)
                status.update({"status": "ok", "items": len(records)})
            except FetchError as exc:
                status.update({"status": "error", "error": str(exc)})
                collection.errors.append("r/{}: {}".format(subreddit, exc))
            collection.feeds.append(status)
        return collection

    @staticmethod
    def _records(payload: Dict[str, Any]) -> List[NewsRecord]:
        children = ((payload.get("data") or {}).get("children")) or []
        records: List[NewsRecord] = []
        for child in children:
            post = (child or {}).get("data") or {}
            if post.get("stickied") or post.get("over_18"):
                continue
            title = clean_text(post.get("title"), limit=400)
            permalink = post.get("permalink")
            if not title or not permalink:
                continue
            body = clean_text(post.get("selftext"), limit=600)
            meta = "r/{} · {} upvotes · {} comments".format(
                post.get("subreddit", "?"), post.get("score", 0), post.get("num_comments", 0)
            )
            flair = post.get("link_flair_text")
            records.append(
                NewsRecord(
                    source="Reddit",
                    url="https://www.reddit.com" + str(permalink),
                    title=title,
                    summary=(body + " — " + meta) if body else meta,
                    author=post.get("author"),
                    published_ts=int(post.get("created_utc") or 0) or None,
                    category="social",
                    tags=tuple(
                        t
                        for t in ("reddit", post.get("subreddit"), flair)
                        if t
                    ),
                    symbols=extract_cashtags(title, body),
                    raw={
                        "score": post.get("score"),
                        "comments": post.get("num_comments"),
                        "subreddit": post.get("subreddit"),
                    },
                )
            )
        return records
