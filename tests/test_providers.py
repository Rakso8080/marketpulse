"""Provider parsing and failure mapping, with no live network calls."""

import tempfile
import unittest
from pathlib import Path

from marketpulse.config import FeedSource, Settings
from marketpulse.providers.alphavantage import AlphaVantageProvider
from marketpulse.providers.coingecko import CoinGeckoProvider
from marketpulse.providers.http import ProviderUnavailable, RateLimited
from marketpulse.providers.news import parse_feed
from marketpulse.providers.reddit import RedditProvider
from marketpulse.providers.sec_edgar import SecEdgarProvider


class FakeFetcher:
    def __init__(self, payloads=None):
        self.payloads = payloads or {}
        self.calls = []

    def get_json(self, provider, url, **kwargs):
        self.calls.append({"provider": provider, "url": url})
        if url in self.payloads:
            return self.payloads[url]
        raise AssertionError("unexpected URL: {}".format(url))


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(data_dir=Path(self.tmp.name), db_filename="providers.db")

    def tearDown(self):
        self.tmp.cleanup()

    # -- SEC ---------------------------------------------------------------
    def test_sec_requires_a_contact_user_agent(self):
        provider = SecEdgarProvider(self.settings, FakeFetcher())
        available, reason = provider.availability()
        self.assertFalse(available)
        self.assertIn("SEC_USER_AGENT", reason)

    def test_sec_filings_parse_and_filter_forms(self):
        settings = Settings(
            data_dir=Path(self.tmp.name),
            db_filename="providers.db",
            sec_user_agent="MarketPulse Test test@example.com",
        )
        submissions_url = "https://data.sec.gov/submissions/CIK0000320193.json"
        payload = {
            "name": "Apple Inc.",
            "filings": {
                "recent": {
                    "accessionNumber": [
                        "0000320193-24-000123",
                        "0000320193-24-000124",
                        "0000320193-24-000125",
                    ],
                    "form": ["10-K", "4", "8-K"],
                    "filingDate": ["2024-11-01", "2024-11-02", "2024-11-03"],
                    "primaryDocument": ["aapl-20240928.htm", "xslF345X05/doc4.xml", "aapl-8k.htm"],
                    "primaryDocDescription": ["10-K", "Statement of changes", "8-K"],
                }
            },
        }
        fetcher = FakeFetcher({submissions_url: payload})
        provider = SecEdgarProvider(settings, fetcher)
        records = provider.filings("320193", limit=5)
        self.assertEqual([r.form_type for r in records], ["10-K", "8-K"])
        self.assertEqual(records[0].cik, "0000320193")
        self.assertIn("000032019324000123", records[0].url)
        self.assertIn("aapl-20240928.htm", records[0].url)
        self.assertEqual(records[0].filed_ts, 1730419200)
        self.assertEqual(len(fetcher.calls), 1)

    def test_sec_limit_is_respected(self):
        settings = Settings(
            data_dir=Path(self.tmp.name),
            db_filename="providers.db",
            sec_user_agent="MarketPulse Test test@example.com",
        )
        url = "https://data.sec.gov/submissions/CIK0000320193.json"
        payload = {
            "filings": {
                "recent": {
                    "accessionNumber": ["a-1", "a-2", "a-3"],
                    "form": ["10-K", "10-Q", "8-K"],
                    "filingDate": ["2024-01-01", "2024-01-02", "2024-01-03"],
                    "primaryDocument": ["a.htm", "b.htm", "c.htm"],
                    "primaryDocDescription": ["", "", ""],
                }
            }
        }
        provider = SecEdgarProvider(settings, FakeFetcher({url: payload}))
        self.assertEqual(len(provider.filings("320193", limit=2)), 2)

    def test_sec_ticker_map(self):
        settings = Settings(
            data_dir=Path(self.tmp.name),
            db_filename="providers.db",
            sec_user_agent="MarketPulse Test test@example.com",
        )
        url = "https://www.sec.gov/files/company_tickers.json"
        payload = {
            "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
            "1": {"cik_str": 789019, "ticker": "MSFT", "title": "Microsoft Corp"},
        }
        provider = SecEdgarProvider(settings, FakeFetcher({url: payload}))
        self.assertEqual(provider.resolve_cik("aapl"), "0000320193")
        self.assertEqual(provider.resolve_cik("msft"), "0000789019")
        self.assertIsNone(provider.resolve_cik("NOPE"))

    # -- Alpha Vantage -----------------------------------------------------
    def test_alphavantage_is_unavailable_without_key(self):
        provider = AlphaVantageProvider(self.settings, FakeFetcher())
        available, reason = provider.availability()
        self.assertFalse(available)
        self.assertIn("ALPHA_VANTAGE_API_KEY", reason)

    def test_alphavantage_maps_quota_notes(self):
        settings = Settings(data_dir=Path(self.tmp.name), db_filename="p.db", alpha_vantage_key="fake")
        url = "https://www.alphavantage.co/query"

        class Always(FakeFetcher):
            def __init__(self, payload):
                super().__init__()
                self.payload = payload

            def get_json(self, provider, url, **kwargs):
                self.calls.append(url)
                return self.payload

        with self.assertRaises(RateLimited):
            AlphaVantageProvider(settings, Always({"Note": "Thank you for using Alpha Vantage! Our free API limit is 25 requests per day."})).daily_bars("AAPL")
        with self.assertRaises(ProviderUnavailable):
            AlphaVantageProvider(settings, Always({"Error Message": "Invalid API call."})).daily_bars("AAPL")

    def test_alphavantage_daily_bars_are_ascending(self):
        settings = Settings(data_dir=Path(self.tmp.name), db_filename="p.db", alpha_vantage_key="fake")
        url = "https://www.alphavantage.co/query"

        class Always(FakeFetcher):
            def get_json(self, provider, url, **kwargs):
                return {
                    "Time Series (Daily)": {
                        "2024-01-03": {"1. open": "103", "2. high": "105", "3. low": "102", "4. close": "104", "5. volume": "1000"},
                        "2024-01-02": {"1. open": "100", "2. high": "102", "3. low": "99", "4. close": "101", "5. volume": "900"},
                    }
                }

        provider = AlphaVantageProvider(settings, Always())
        bars = provider.daily_bars("AAPL")
        self.assertEqual([b.close for b in bars], [101.0, 104.0])
        self.assertEqual(bars[0].ts, 1704153600)

    # -- CoinGecko ---------------------------------------------------------
    def test_coingecko_daily_aggregation(self):
        day = 86400 * 1000
        prices = [[day + 1000, 100.0], [day + 2000, 105.0], [day + 86_400_000 + 1000, 110.0]]
        volumes = [[day + 1000, 10.0], [day + 2000, 12.0], [day + 86_400_000 + 1000, 14.0]]
        bars = CoinGeckoProvider._to_daily_bars(prices, volumes)
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[0].close, 105.0)
        self.assertEqual(bars[0].open, 100.0)
        self.assertEqual(bars[0].high, 105.0)
        self.assertEqual(bars[0].volume, 12.0, "volume is a rolling 24h figure, so take the last sample")
        self.assertEqual(bars[1].ts, (day // 1000 // 86400 + 1) * 86400)

    # -- Reddit ------------------------------------------------------------
    def test_reddit_is_unavailable_without_credentials(self):
        provider = RedditProvider(self.settings, FakeFetcher())
        available, reason = provider.availability()
        self.assertFalse(available)
        self.assertIn("REDDIT_CLIENT_ID", reason)
        notes = " ".join(provider.notes())
        self.assertIn("robots.txt", notes)

    # -- RSS parsing -------------------------------------------------------
    def test_rss_parsing_and_deduplication(self):
        xml = """<?xml version="1.0"?>
        <rss version="2.0"><channel>
          <item>
            <title>Bitcoin &amp; ether rally as $BTC inflows grow</title>
            <link>https://news.example.com/a?utm_source=rss</link>
            <description><![CDATA[<p>Markets <b>surge</b> on strong demand.</p>]]></description>
            <pubDate>Wed, 05 Nov 2026 10:00:00 GMT</pubDate>
            <category>crypto</category>
          </item>
          <item>
            <title>Bitcoin &amp; ether rally as $BTC inflows grow!</title>
            <link>https://news.example.com/duplicate</link>
            <pubDate>Wed, 05 Nov 2026 10:05:00 GMT</pubDate>
          </item>
        </channel></rss>"""
        feed = FeedSource("Example", "https://news.example.com/rss", "crypto")
        records = parse_feed(xml, feed)
        self.assertEqual(len(records), 1, "duplicate titles within a feed collapse")
        record = records[0]
        self.assertEqual(record.title, "Bitcoin & ether rally as $BTC inflows grow")
        self.assertIn("Markets surge on strong demand.", record.summary)
        self.assertEqual(record.symbols, ("BTC",))
        self.assertIn("crypto", record.tags)
        self.assertIsNotNone(record.published_ts)

    def test_atom_parsing(self):
        xml = """<?xml version="1.0"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title type="html">&lt;b&gt;Solana&lt;/b&gt; upgrade goes live</title>
            <link rel="alternate" href="https://example.org/posts/solana"/>
            <updated>2026-11-05T09:30:00+00:00</updated>
            <summary>Validators adopt the new release.</summary>
            <author><name>Jane Doe</name></author>
          </entry>
        </feed>"""
        feed = FeedSource("Atom", "https://example.org/feed", "markets")
        records = parse_feed(xml, feed)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].url, "https://example.org/posts/solana")
        self.assertEqual(records[0].author, "Jane Doe")
        self.assertIn("Solana", records[0].title)


if __name__ == "__main__":
    unittest.main()
