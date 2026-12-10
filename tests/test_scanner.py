"""Scanner rules, thresholds and persistence."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from marketpulse.analysis.scanner import OpportunityScanner
from marketpulse.config import ScannerThresholds, Settings
from marketpulse.db import Database, build_repositories
from marketpulse.domain import AssetRecord, BarRecord, QuoteRecord


class ScannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(data_dir=Path(self.tmp.name), db_filename="scan.db")
        self.db = Database(self.settings.db_path)
        self.db.initialize()
        self.repos = build_repositories(self.db)
        self.asset_id = self.repos.assets.upsert(
            AssetRecord(symbol="SPIKE", name="Spike Coin", kind="crypto", provider="coingecko", external_id="spike")
        )
        now = datetime.now(timezone.utc)
        bars = []
        price = 100.0
        for index in range(60):
            if index == 59:
                price = price * 1.12  # breakout + large move
            volumes = 900.0 + (index % 6) * 40
            bars.append(
                BarRecord(
                    ts=int((now - timedelta(days=59 - index)).timestamp()),
                    close=price,
                    open=price * 0.995,
                    high=price * 1.01,
                    low=price * 0.99,
                    volume=5000.0 if index == 59 else volumes,
                    source="test",
                )
            )
            price += 0.2
        self.repos.prices.upsert_bars(self.asset_id, bars)
        self.repos.prices.upsert_quote(
            self.asset_id, QuoteRecord(price=price, source_ts=int(now.timestamp()), source="test", volume=5000)
        )
        # A second asset with too little history to evaluate.
        self.thin_id = self.repos.assets.upsert(
            AssetRecord(symbol="THIN", name="Thin Data", kind="crypto", provider="coingecko", external_id="thin")
        )
        self.repos.prices.upsert_bars(
            self.thin_id, [BarRecord(ts=int(now.timestamp()) - 86400, close=1.0, source="test")]
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_rules_fire_with_evidence(self):
        scanner = OpportunityScanner(self.settings, self.repos)
        thresholds = ScannerThresholds(
            volume_zscore=1.5,
            price_move_pct=3.0,
            min_history_bars=30,
            breakout_window=20,
            kinds=("crypto",),
        )
        report = scanner.scan(thresholds=thresholds, kinds=["crypto"])
        types = {signal.signal_type for signal in report.signals}
        self.assertIn("volume_spike", types)
        self.assertIn("breakout", types)
        self.assertIn("price_move", types)
        self.assertEqual(report.assets_scanned, 1)
        self.assertTrue(any("THIN" in item for item in report.insufficient))
        for signal in report.signals:
            self.assertTrue(signal.facts, "every signal must carry the numbers behind it")
            self.assertIn(signal.severity, {"low", "medium", "high"})
        stored = self.repos.scans.opportunities(limit=50)
        self.assertGreaterEqual(len(stored), 3)
        self.assertTrue(all(row["facts"] for row in stored))

    def test_high_thresholds_suppress_signals(self):
        scanner = OpportunityScanner(self.settings, self.repos)
        thresholds = ScannerThresholds(
            volume_zscore=99.0,
            price_move_pct=99.0,
            sentiment_extreme=0.99,
            news_burst_count=99,
            breakout_min_pct=99.0,
            min_history_bars=30,
            kinds=("crypto",),
        )
        report = scanner.scan(thresholds=thresholds, kinds=["crypto"], persist=False)
        self.assertEqual(report.signals, [])

    def test_watchlist_filter(self):
        scanner = OpportunityScanner(self.settings, self.repos)
        thresholds = ScannerThresholds(volume_zscore=1.5, min_history_bars=30, kinds=("crypto",))
        none = scanner.scan(thresholds=thresholds, only_watchlist=True, persist=False)
        self.assertEqual(none.assets_scanned, 0)
        self.repos.watchlist.add(self.asset_id)
        some = scanner.scan(thresholds=thresholds, only_watchlist=True, persist=False)
        self.assertEqual(some.assets_scanned, 1)

    def test_alert_rule_creates_one_event_per_window(self):
        self.repos.alerts.upsert_rule(None, "volume_spike", "low")
        scanner = OpportunityScanner(self.settings, self.repos)
        thresholds = ScannerThresholds(volume_zscore=1.5, min_history_bars=30, kinds=("crypto",))
        scanner.scan(thresholds=thresholds, kinds=["crypto"])
        scanner.scan(thresholds=thresholds, kinds=["crypto"])
        events = self.repos.alerts.events()
        self.assertEqual(len(events), 1, "the 6h dedupe window must prevent duplicate alerts")


if __name__ == "__main__":
    unittest.main()
