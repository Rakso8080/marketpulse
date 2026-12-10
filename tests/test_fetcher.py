"""The shared fetch layer: cache, limits, robots, retries, redaction."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from marketpulse.config import RateLimit, Settings
from marketpulse.db import Database, build_repositories
from marketpulse.providers.http import (
    CachedFetcher,
    ProviderUnavailable,
    RateLimited,
    RobotsDenied,
)


class FakeResponse:
    def __init__(self, status=200, body=b"{}", headers=None):
        self.status_code = status
        self.content = body
        self.headers = headers or {"Content-Type": "application/json"}


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": headers or {}})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FetcherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "fetch.db")
        self.db.initialize()
        self.repos = build_repositories(self.db)
        self.session = FakeSession([])
        self.fetcher = self._fetcher()

    def tearDown(self):
        self.tmp.cleanup()

    def _fetcher(self, **overrides):
        defaults = dict(
            data_dir=Path(self.tmp.name),
            db_filename="fetch.db",
            user_agent="TestBot/1.0 (test)",
            max_retries=0,
            cache_ttls={"test": 60, "robots": 86400},
            rate_limits={"test": RateLimit(10, 60), "robots": RateLimit(10, 60)},
        )
        defaults.update(overrides)
        settings = Settings(**defaults)
        self.session = FakeSession(getattr(self, "responses", []))
        return CachedFetcher(settings, self.repos.http_cache, self.repos.rate_limits, session=self.session)

    def test_cache_prevents_second_request(self):
        self.responses = [FakeResponse(body=b'{"ok": true}')]
        self.fetcher = self._fetcher()
        first = self.fetcher.get_json("test", "https://api.example.com/data")
        second = self.fetcher.get_json("test", "https://api.example.com/data")
        self.assertEqual(first, {"ok": True})
        self.assertFalse(self.session.calls[0]["headers"].get("If-None-Match"))
        self.assertTrue(second == {"ok": True})
        self.assertEqual(len(self.session.calls), 1)
        self.assertEqual(self.fetcher.stats.cache_hits, 1)

    def test_rate_limit_blocks_before_request(self):
        self.responses = [FakeResponse(), FakeResponse()]
        self.fetcher = self._fetcher(rate_limits={"test": RateLimit(1, 60)})
        self.fetcher.get_json("test", "https://api.example.com/a")
        with self.assertRaises(RateLimited):
            self.fetcher.get_json("test", "https://api.example.com/b")
        self.assertEqual(len(self.session.calls), 1)

    def test_429_is_respected_without_retry(self):
        self.responses = [FakeResponse(status=429, headers={"Retry-After": "30"})]
        self.fetcher = self._fetcher()
        with self.assertRaises(RateLimited) as caught:
            self.fetcher.get_json("test", "https://api.example.com/limited")
        self.assertEqual(caught.exception.retry_after, 30)
        self.assertEqual(len(self.session.calls), 1)

    def test_robots_denied_blocks_crawl(self):
        robots = b"User-agent: *\nDisallow: /private"
        self.responses = [FakeResponse(body=robots, headers={"Content-Type": "text/plain"})]
        self.fetcher = self._fetcher()
        with self.assertRaises(RobotsDenied):
            self.fetcher.get_text("test", "https://example.com/private/page", crawl=True)
        self.assertEqual(len(self.session.calls), 1, "only robots.txt may be fetched")

    def test_robots_allows_permitted_path(self):
        robots = b"User-agent: *\nDisallow: /private"
        self.responses = [
            FakeResponse(body=robots, headers={"Content-Type": "text/plain"}),
            FakeResponse(body=b"<rss></rss>", headers={"Content-Type": "application/rss+xml"}),
        ]
        self.fetcher = self._fetcher()
        response = self.fetcher.get_text("test", "https://example.com/public/feed", crawl=True)
        self.assertEqual(response.status, 200)
        self.assertEqual(len(self.session.calls), 2)

    def test_unreachable_robots_is_treated_as_disallow(self):
        self.responses = [FakeResponse(status=503)]
        self.fetcher = self._fetcher()
        with self.assertRaises(RobotsDenied):
            self.fetcher.get_text("test", "https://down.example.com/feed", crawl=True)

    def test_secrets_never_reach_cache_or_stats(self):
        self.responses = [FakeResponse(body=b'{"x": 1}')]
        self.fetcher = self._fetcher()
        self.fetcher.get_json(
            "test", "https://api.example.com/query?apikey=SUPERSECRET&symbol=AAPL"
        )
        row = self.db.query_one("SELECT url FROM http_cache")
        self.assertNotIn("SUPERSECRET", row["url"])
        self.assertIn("redacted", row["url"])
        self.assertIn("symbol=AAPL", row["url"])

    def test_network_failure_degrades_cleanly(self):
        self.responses = [requests.ConnectionError("no route")]
        self.fetcher = self._fetcher()
        with self.assertRaises(ProviderUnavailable) as caught:
            self.fetcher.get_json("test", "https://offline.example.com/data")
        self.assertIn("network error", str(caught.exception))

    def test_offline_mode_makes_no_request(self):
        self.responses = []
        self.fetcher = self._fetcher(offline=True)
        with self.assertRaises(ProviderUnavailable):
            self.fetcher.get_json("test", "https://api.example.com/data")
        self.assertEqual(self.session.calls, [])

    def test_retries_transient_server_error(self):
        self.responses = [FakeResponse(status=503), FakeResponse(body=b'{"ok": 1}')]
        self.fetcher = self._fetcher(max_retries=1)
        # Shorten the backoff so the suite stays fast.
        with patch.object(
            CachedFetcher, "_sleep_backoff", staticmethod(lambda attempt, override=None: None)
        ):
            payload = self.fetcher.get_json("test", "https://api.example.com/flaky")
        self.assertEqual(payload, {"ok": 1})
        self.assertEqual(len(self.session.calls), 2)


if __name__ == "__main__":
    unittest.main()
