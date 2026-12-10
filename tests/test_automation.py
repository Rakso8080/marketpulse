"""Scheduled daily briefing: persistence, idempotency and restart behaviour."""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from marketpulse.config import Settings
from marketpulse.db import Database, build_repositories
from marketpulse.domain import AssetRecord, parse_iso
from marketpulse.services.automation import AutomationService


class _Summary:
    def to_dict(self):
        return {
            "ok": True,
            "outcomes": [{"provider": "rss", "status": "ok", "items": 2}],
        }


class _Ingest:
    def __init__(self):
        self.calls = 0

    def collect_all(self, **kwargs):
        self.calls += 1
        return _Summary()


class _Spider:
    def __init__(self, repos):
        self.repos = repos
        self.created = 0
        self.ran = 0

    def create(self, **kwargs):
        self.created += 1
        mission_id = self.repos.missions.create(
            goal=kwargs.get("goal", "test briefing"),
            kind=kwargs.get("kind", "early_entry"),
            symbols=kwargs.get("symbols") or [],
            mode=kwargs.get("mode", "headless"),
        )
        return {"id": mission_id, "status": "queued"}

    def run_sync(self, mission_id):
        self.ran += 1
        self.repos.missions.set_status(mission_id, "completed")
        return {
            "id": mission_id,
            "status": "completed",
            "report": {
                "summary": ["BTC handles at a verifiable price point."],
                "sources": [{"url": "https://example.com/btc", "title": "BTC source"}],
                "findings": [{"id": 1, "claim": "BTC fact"}],
                "gaps": [],
            },
        }


class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(data_dir=Path(self.tmp.name), db_filename="automation.db")
        self.db = Database(self.settings.db_path)
        self.db.initialize()
        self.repos = build_repositories(self.db)
        self.asset_id = self.repos.assets.upsert(
            AssetRecord(symbol="BTC", name="Bitcoin", kind="crypto", provider="coingecko", external_id="bitcoin")
        )
        self.repos.watchlist.add(self.asset_id, "daily briefing")
        self.ingest = _Ingest()
        self.spider = _Spider(self.repos)
        self.now = datetime(2026, 11, 5, 8, 0, tzinfo=timezone.utc)
        self.service = AutomationService(self.settings, self.repos, self.ingest, self.spider)

    def tearDown(self):
        self.tmp.cleanup()

    def test_tick_writes_one_dated_briefing_and_force_tick_does_not_duplicate(self):
        self.service.configure(enabled=True, interval_minutes=1440, now=self.now)
        first = self.service.tick(now=self.now)
        later = datetime(2026, 11, 5, 10, 0, tzinfo=timezone.utc)

        self.assertEqual(first["status"], "completed")
        self.assertEqual(self.ingest.calls, 1)
        self.assertEqual(self.spider.created, 1)
        self.assertEqual(self.spider.ran, 1)
        latest = self.repos.automation.latest()
        self.assertEqual(latest["briefing_date"], "2026-11-05")
        self.assertEqual(latest["scope"], "watchlist")
        self.assertEqual(latest["symbols"], ["BTC"])
        self.assertEqual(latest["status"], "completed")
        self.assertEqual(latest["sources"][0]["url"], "https://example.com/btc")
        self.assertIsNotNone(latest["mission_id"])
        self.assertEqual(latest["report"]["findings"], 1)
        self.assertEqual(latest["summary"], ["BTC handles at a verifiable price point."])
        self.assertTrue(latest["sync"]["ok"])

        second = self.service.tick(force=True, now=later)
        self.assertEqual(second["status"], "skipped")
        self.assertEqual(self.ingest.calls, 1)
        self.assertEqual(self.spider.ran, 1)
        self.assertEqual(len(self.repos.automation.briefings(limit=10)), 1)
        self.assertEqual(self.repos.automation.config()["last_result"], "skipped")

    def test_new_service_after_restart_reuses_same_day_briefing(self):
        self.service.configure(enabled=True, interval_minutes=1440, now=self.now)
        self.service.tick(now=self.now)
        later = datetime(2026, 11, 5, 10, 0, tzinfo=timezone.utc)

        restarted = AutomationService(self.settings, self.repos, self.ingest, self.spider)
        result = restarted.tick(force=True, now=later)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(len(self.repos.automation.briefings(limit=10)), 1)
        self.assertEqual(self.spider.ran, 1)

    def test_disabled_and_not_due_ticks_do_no_work(self):
        disabled = self.service.tick(now=self.now)
        self.assertEqual(disabled["status"], "disabled")
        self.assertEqual(self.ingest.calls, 0)

        self.service.configure(enabled=True, interval_minutes=1440, now=self.now)
        self.assertEqual(self.service.tick(now=self.now)["status"], "completed")
        later = datetime(2026, 11, 5, 9, 0, tzinfo=timezone.utc)
        early = self.service.tick(now=later)
        self.assertEqual(early["status"], "not_due")
        self.assertEqual(self.ingest.calls, 1)

    def test_interval_validation_and_reenable(self):
        for invalid in (0, 60):
            with self.assertRaises(ValueError):
                self.service.configure(enabled=True, interval_minutes=invalid)
        configured = self.service.configure(enabled=True, interval_minutes=2880, now=self.now)
        self.assertTrue(configured["enabled"])
        self.assertEqual(configured["interval_minutes"], 2880)
        self.assertIsNotNone(configured["next_run_at"])
        paused = self.service.configure(enabled=False, now=self.now)
        self.assertFalse(paused["enabled"])
        self.assertIsNone(paused["next_run_at"])
        resumed = self.service.configure(enabled=True, now=self.now)
        self.assertEqual(parse_iso(resumed["next_run_at"]), self.now)


if __name__ == "__main__":
    unittest.main()
