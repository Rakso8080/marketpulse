"""Storage invariants: de-duplication, idempotent upserts, bounded quotes."""

import tempfile
import unittest
from pathlib import Path

from marketpulse.db import Database, build_repositories
from marketpulse.domain import AssetRecord, BarRecord, NewsRecord, QuoteRecord


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.db")
        self.db.initialize()
        self.repos = build_repositories(self.db)
        self.asset_id = self.repos.assets.upsert(
            AssetRecord(symbol="BTC", name="Bitcoin", kind="crypto", provider="coingecko", external_id="bitcoin")
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_asset_upsert_is_stable(self):
        again = self.repos.assets.upsert(
            AssetRecord(symbol="BTC", name="Bitcoin", kind="crypto", provider="coingecko", external_id="bitcoin")
        )
        self.assertEqual(self.asset_id, again)
        self.assertEqual(self.repos.assets.count(), 1)
        self.assertEqual(self.repos.assets.resolve("bitcoin")["symbol"], "BTC")

    def test_quote_upsert_keeps_one_row(self):
        self.repos.prices.upsert_quote(self.asset_id, QuoteRecord(price=100.0, source_ts=1, source="test"))
        self.repos.prices.upsert_quote(self.asset_id, QuoteRecord(price=110.0, source_ts=2, source="test"))
        quote = self.repos.prices.quote(self.asset_id)
        self.assertEqual(quote["price"], 110.0)
        self.assertEqual(self.db.scalar("SELECT COUNT(*) FROM quotes"), 1)

    def test_bars_are_idempotent(self):
        bars = [
            BarRecord(ts=86400, close=100.0, source="test"),
            BarRecord(ts=172800, close=105.0, source="test"),
        ]
        self.repos.prices.upsert_bars(self.asset_id, bars)
        self.repos.prices.upsert_bars(self.asset_id, [BarRecord(ts=172800, close=107.0, source="test")])
        self.assertEqual(self.repos.prices.bar_count(self.asset_id), 2)
        stored = self.repos.prices.bars(self.asset_id, limit=10)
        self.assertEqual(stored[-1]["close"], 107.0)
        self.assertEqual([b["ts"] for b in stored], sorted(b["ts"] for b in stored))

    def test_news_deduped_by_url_and_title(self):
        base = NewsRecord(
            source="Test",
            url="https://example.com/story?utm_source=feed",
            title="Bitcoin breaks a new record high",
            published_ts=1000,
        )
        summary = self.repos.news.insert_many([base])
        self.assertEqual(summary.inserted, 1)

        same_url = NewsRecord(
            source="Test",
            url="https://www.example.com/story/",
            title="A different headline about bitcoin",
            published_ts=1001,
        )
        result = self.repos.news.insert_many([same_url])
        self.assertEqual(result.inserted, 0)
        self.assertEqual(result.duplicates, 1)
        self.assertEqual(result.ids, (summary.ids[0],))

        same_title = NewsRecord(
            source="Other",
            url="https://other.example.net/another-url",
            title="Bitcoin breaks a new record high!",
            published_ts=1002,
        )
        result = self.repos.news.insert_many([same_title])
        self.assertEqual(result.inserted, 0)
        self.assertEqual(self.repos.news.count(), 1)

    def test_news_symbol_linking_and_sentiment_summary(self):
        self.repos.news.insert_many(
            [
                NewsRecord(source="T", url="https://e.com/1", title="Bitcoin surges to record high", symbols=("BTC",)),
                NewsRecord(source="T", url="https://e.com/2", title="Bitcoin fraud probe", symbols=("BTC",)),
            ]
        )
        rows = self.repos.news.list(asset_id=self.asset_id, limit=10)
        self.assertEqual(len(rows), 2)
        self.assertIn("BTC", rows[0]["symbols"])

    def test_watchlist_is_unique(self):
        self.assertTrue(self.repos.watchlist.add(self.asset_id))
        self.assertFalse(self.repos.watchlist.add(self.asset_id))
        self.assertEqual(len(self.repos.watchlist.list()), 1)
        self.assertTrue(self.repos.watchlist.remove(self.asset_id))

    def test_analysis_roundtrip_keeps_facts_and_interpretation_apart(self):
        from marketpulse.domain import AnalysisResult, Evidence, Fact, Interpretation

        result = AnalysisResult(
            asset_id=self.asset_id,
            status="ok",
            verdict="bullish",
            confidence=0.5,
            facts=[Fact(key="price.last", label="Last price", value=100.0, unit="USD")],
            evidence=[Evidence(source="test", as_of="2026-01-01T00:00:00Z", url="https://e.com")],
            interpretation=Interpretation(
                text="Model text", model="fake", prompt_version="v1", generated_at="2026-01-01T00:00:00Z"
            ),
            notes=["a note"],
        )
        self.repos.analyses.save(result)
        stored = self.repos.analyses.latest_for_asset(self.asset_id)
        self.assertEqual(stored["facts"][0]["key"], "price.last")
        self.assertTrue(stored["interpretation"]["ai_generated"])
        self.assertEqual(stored["notes"], ["a note"])


if __name__ == "__main__":
    unittest.main()
