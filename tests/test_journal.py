"""Signal journal: deduplication, forward returns, hit rate and the API row."""

import json
import tempfile
import unittest
from pathlib import Path

from marketpulse.api.container import build_container
from marketpulse.api.router import Request
from marketpulse.config import Settings
from marketpulse.domain import AssetRecord, BarRecord, from_epoch, to_iso
from marketpulse.services.journal import scanner_direction

BASE = 1700000000
SIGNAL_INDEX = 60


def _bars(count=140):
    """Rise into the signal bar, then fall every day: a short setup that works."""
    bars = []
    for i in range(count):
        if i <= SIGNAL_INDEX:
            close = 50.0 + i * (50.0 / SIGNAL_INDEX)
        else:
            close = 100.0 - (i - SIGNAL_INDEX)
        bars.append(BarRecord(ts=BASE + i * 86400, close=close, source="test"))
    return bars


class ScannerDirectionTests(unittest.TestCase):
    def test_rules_state_a_direction_or_none(self):
        self.assertEqual(
            scanner_direction(
                "breakout", {"price.last": 100.0, "price.breakout_level": 101.0}
            ),
            "short",
        )
        self.assertEqual(
            scanner_direction(
                "breakout", {"price.last": 102.0, "price.breakout_level": 101.0}
            ),
            "long",
        )
        self.assertEqual(
            scanner_direction("trend_change", {"trend.crossover": "bullish_cross"}),
            "long",
        )
        self.assertEqual(
            scanner_direction("trend_change", {"trend.crossover": "bearish_cross"}),
            "short",
        )
        self.assertEqual(
            scanner_direction("sentiment_extreme", {"sentiment.average_72h": -0.6}),
            "short",
        )
        self.assertEqual(
            scanner_direction("price_move", {"price.change_window_pct": -8.0}), "short"
        )
        self.assertEqual(scanner_direction("volume_spike", {}), "neutral")
        self.assertEqual(scanner_direction("news_burst", {}), "neutral")


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(data_dir=Path(self.tmp.name), db_filename="journal.db")
        self.container = build_container(self.settings)
        self.repos = self.container.repos
        self.asset_id = self.repos.assets.upsert(
            AssetRecord(
                symbol="BTC",
                name="Bitcoin",
                kind="crypto",
                provider="coingecko",
                external_id="bitcoin",
            )
        )
        self.repos.prices.upsert_bars(self.asset_id, _bars())
        self.signal_ts = BASE + SIGNAL_INDEX * 86400
        self.created_at = to_iso(from_epoch(self.signal_ts + 3600))

    def tearDown(self):
        self.tmp.cleanup()

    def add_opportunity(self, signal_type="breakout", facts=None, created_at=None):
        run_id = self.repos.scans.start_run({})
        self.container.db.execute(
            """INSERT INTO opportunities(run_id, asset_id, signal_type, severity, score,
                   headline, facts_json, threshold_json, created_at)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                run_id,
                self.asset_id,
                signal_type,
                "high",
                3.0,
                "test setup",
                json.dumps(facts if facts is not None else [
                    {"key": "price.last", "value": 100.0},
                    {"key": "price.breakout_level", "value": 101.0},
                ]),
                "{}",
                created_at or self.created_at,
            ),
        )

    def test_short_breakout_measures_hits_and_average(self):
        self.add_opportunity()
        report = self.container.journal.sync()

        self.assertEqual(report["summary"]["signals"], 1)
        self.assertEqual(report["summary"]["directional"], 1)
        five = report["horizons"][0]
        self.assertEqual(five["days"], 5)
        self.assertEqual(five["measured"], 1)
        self.assertEqual(five["hit_rate"], 100.0)
        self.assertAlmostEqual(five["avg_return_pct"], 5.0, places=3)
        self.assertEqual(five["pending"], 0)

        entry = report["entries"][0]
        self.assertEqual(entry["direction"], "short")
        self.assertEqual(entry["entry_close"], 100.0)
        self.assertAlmostEqual(entry["fwd_5d_pct"], -5.0, places=3)
        self.assertEqual(entry["regime"], "BTC up")
        self.assertEqual(report["data_through"], to_iso(from_epoch(BASE + 139 * 86400)))

    def test_repeated_scans_collapse_and_neutral_is_excluded(self):
        self.add_opportunity()
        self.add_opportunity()  # same rule, same asset, same bar, second run
        self.add_opportunity("volume_spike", [])

        report = self.container.journal.sync()
        summary = report["summary"]
        self.assertEqual(summary["signals"], 2)
        self.assertEqual(summary["directional"], 1)
        self.assertEqual(summary["neutral"], 1)
        self.assertEqual(summary["occurrences"], 3)
        self.assertEqual(summary["scanner_rows"], 3)

        breakout = [e for e in report["entries"] if e["rule"] == "breakout"][0]
        self.assertEqual(breakout["occurrences"], 2)
        self.assertEqual(report["horizons"][0]["measured"], 1)

        # A second sync is idempotent: no new rows and no inflated sample.
        again = self.container.journal.sync()
        self.assertEqual(again["summary"]["signals"], 2)
        self.assertEqual(again["summary"]["occurrences"], 3)

    def test_forward_bars_are_not_invented(self):
        self.repos.prices.upsert_bars(self.asset_id, [])  # no-op, keeps the API honest
        # Replace the history with four bars after the signal bar.
        with self.container.db.connection() as conn:
            conn.execute("DELETE FROM price_bars")
        self.repos.prices.upsert_bars(self.asset_id, _bars(count=SIGNAL_INDEX + 5))
        self.add_opportunity()

        report = self.container.journal.sync()
        five = report["horizons"][0]
        self.assertEqual(five["measured"], 0)
        self.assertEqual(five["pending"], 1)
        self.assertIsNone(five["hit_rate"])
        self.assertIsNone(report["entries"][0]["fwd_5d_pct"])

    def test_entry_and_regime_are_frozen_at_first_sight(self):
        self.add_opportunity()
        first = self.container.journal.sync()
        entry = first["entries"][0]
        self.assertEqual(entry["entry_close"], 100.0)
        first_return = entry["fwd_5d_pct"]

        # A later provider sync can rewrite the historical bar. The ledger must
        # keep the price and regime the signal actually saw.
        self.repos.prices.upsert_bars(
            self.asset_id, [BarRecord(ts=self.signal_ts, close=200.0, source="test2")]
        )
        again = self.container.journal.sync()["entries"][0]
        self.assertEqual(again["entry_close"], 100.0)
        self.assertEqual(again["regime"], entry["regime"])
        self.assertAlmostEqual(again["fwd_5d_pct"], first_return, places=6)

    def test_sniper_signal_is_journaled_as_long(self):
        self.repos.trading.insert_signal(
            {
                "asset_id": self.asset_id,
                "symbol": "BTC",
                "strategy": "trend_pullback",
                "bar_ts": self.signal_ts,
                "entry": 100.0,
                "direction": "long",
                "status": "new",
            }
        )
        report = self.container.journal.sync()
        self.assertEqual(report["summary"]["from_sniper"], 1)
        entry = [e for e in report["entries"] if e["source"] == "sniper"][0]
        self.assertEqual(entry["rule"], "trend_pullback")
        self.assertEqual(entry["direction"], "long")
        self.assertAlmostEqual(entry["fwd_5d_pct"], -5.0, places=3)
        five = report["horizons"][0]
        self.assertEqual(five["hit_rate"], 0.0)
        self.assertAlmostEqual(five["avg_return_pct"], -5.0, places=3)

    def test_api_returns_the_pooled_report(self):
        self.add_opportunity()
        request = Request(
            method="GET", path="/api/journal", body=b"", query={}, headers={}
        )
        response = self.container.router.dispatch(request)
        self.assertEqual(response.status, 200)
        body = json.loads(response.body.decode("utf-8"))
        self.assertEqual(body["summary"]["signals"], 1)
        self.assertEqual([h["days"] for h in body["horizons"]], [5, 20, 60])
        self.assertTrue(body["note"])
        self.assertEqual(body["disclaimer"], report_disclaimer())
        self.assertEqual(len(body["entries"]), 1)


def report_disclaimer():
    from marketpulse.services.journal import DISCLAIMER

    return DISCLAIMER


if __name__ == "__main__":
    unittest.main()
