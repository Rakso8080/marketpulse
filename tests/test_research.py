"""Public-flow research is stored, attributable, and outside trading evidence."""

import json
import tempfile
import unittest
from pathlib import Path

from marketpulse.api.container import build_container
from marketpulse.api.router import Request
from marketpulse.config import Settings
from marketpulse.research import ResearchCrawler


class FakeFetcher:
    def __init__(self, fail_mastodon=False):
        self.calls = []
        self.fail_mastodon = fail_mastodon

    def get_json(self, provider, url, params=None, ttl=0, headers=None, crawl=False):
        self.calls.append((provider, url, dict(params or {})))
        if "coinmarketcap" in url:
            return {
                "data": {
                    "tokenUnlockLatest": {
                        "totalUnlockedPercentage": 49.12,
                        "tokenLockedAmount": 22620857.13,
                        "selfReported": True,
                        "updateTime": "2026-11-06T10:38:40.030Z",
                        "nextUnlocked": {
                            "tokenAmount": 11310428.57,
                            "tokenAmountUsd": 3831436.28,
                            "tokenAmountPercentage": 1.15,
                            "date": 1794009600000,
                        },
                        "nextUnlockedDetail": [
                            {
                                "allocationName": "Contributors",
                                "vestingType": "linear",
                                "tokenAmount": 6806100.0,
                            }
                        ],
                    }
                }
            }
        if "binance" in url:
            return {
                "data": {
                    "catalogs": [
                        {
                            "catalogName": "New Cryptocurrency Listing",
                            "articles": [
                                {
                                    "id": 1,
                                    "code": "listing-code",
                                    "title": "Binance Will List Solana (SOL) with Seed Tag Applied",
                                    "releaseDate": 1793960728600,
                                }
                            ],
                        }
                    ]
                }
            }
        if "mastodon" in url:
            if self.fail_mastodon:
                raise ValueError("Mastodon returned HTTP 503")
            return [
                {
                    "id": "status-1",
                    "content": "<p>SOL validators are discussing the next upgrade.</p>",
                    "created_at": "2026-11-06T10:40:00Z",
                    "url": "https://mastodon.social/@example/status-1",
                    "account": {"acct": "example"},
                    "replies_count": 2,
                    "reblogs_count": 3,
                    "favourites_count": 4,
                    "language": "en",
                }
            ]
        if "/tokens/multi/" in url:
            return {
                "data": [
                    {
                        "attributes": {
                            "address": "So11111111111111111111111111111111111111112",
                            "symbol": "SOL",
                        },
                        "relationships": {
                            "top_pools": {"data": [{"id": "solana_pool-1", "type": "pool"}]}
                        },
                    }
                ]
            }
        if "/info" in url:
            return {
                "data": {
                    "attributes": {
                        "holders": {
                            "count": 1000,
                            "distribution_percentage": {
                                "top_10": "65.1834",
                                "11_20": "6.4333",
                                "21_40": "5.6793",
                                "rest": "22.704",
                            },
                            "last_updated": "2026-11-06T09:54:05Z",
                        },
                        "developer_holding_percentage": "1.2",
                    },
                }
            }
        if "/trades" in url:
            return {
                "data": [
                    {
                        "attributes": {
                            "block_timestamp": "2026-11-06T09:49:24Z",
                            "tx_from_address": "wallet-a",
                            "kind": "buy",
                            "volume_in_usd": "2000",
                        }
                    },
                    {
                        "attributes": {
                            "block_timestamp": "2026-11-06T09:50:24Z",
                            "tx_from_address": "wallet-b",
                            "kind": "sell",
                            "volume_in_usd": "500",
                        }
                    },
                    {
                        "attributes": {
                            "block_timestamp": "2026-11-06T09:51:24Z",
                            "tx_from_address": "wallet-c",
                            "kind": "buy",
                            "volume_in_usd": "1500",
                        }
                    },
                ]
            }
        raise AssertionError("unexpected URL " + url)


class ResearchCrawlerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.container = build_container(
            Settings(data_dir=Path(self.tmp.name), db_filename="research.db")
        )
        self.crawler = ResearchCrawler(self.container.repos, FakeFetcher())

    def test_run_stores_attributable_observations_outside_trading(self):
        result = self.crawler.run(["SOL"])
        self.assertEqual(result["run"]["counts"]["holder_concentration"], 1)
        self.assertEqual(result["run"]["counts"]["whale_flow"], 1)
        self.assertEqual(result["run"]["counts"]["unlock"], 1)
        self.assertEqual(result["run"]["counts"]["listing"], 1)
        self.assertEqual(result["run"]["counts"]["social"], 1)

        rows = self.container.repos.research.observations(limit=20)
        kinds = {row["kind"] for row in rows}
        self.assertEqual(
            kinds, {"holder_concentration", "whale_flow", "unlock", "listing", "social"}
        )
        for row in rows:
            self.assertTrue(row["source_url"].startswith("http"))
            self.assertTrue(row["observed_at"])
            self.assertTrue(row["source"])
        holder = next(row for row in rows if row["kind"] == "holder_concentration")
        self.assertEqual(holder["metrics"]["top10_pct"], 65.1834)
        self.assertEqual(holder["metrics"]["holder_count"], 1000)
        flow = next(row for row in rows if row["kind"] == "whale_flow")
        self.assertEqual(flow["metrics"]["net_usd"], 3000.0)
        self.assertEqual(flow["metrics"]["wallets"], 3)
        unlock = next(row for row in rows if row["kind"] == "unlock")
        self.assertEqual(unlock["observed_at"], "2026-11-06T10:38:40.030000Z")
        self.assertEqual(unlock["metrics"]["next_pct_supply"], 1.15)
        listing = next(row for row in rows if row["kind"] == "listing")
        self.assertIn("listing-code", listing["source_url"])
        social = next(row for row in rows if row["kind"] == "social")
        self.assertEqual(social["metrics"]["tag"], "solana")
        self.assertIn("validators", social["summary"])

        statuses = {item["kind"]: item["status"] for item in result["run"]["sources"]}
        self.assertEqual(
            statuses,
            {
                "holder_concentration": "ok",
                "whale_flow": "ok",
                "unlock": "ok",
                "listing": "ok",
                "social": "ok",
            },
        )

        gate = json.dumps(self.container.trading.live_gate()).lower()
        self.assertNotIn("holder_concentration", gate)
        self.assertNotIn("whale_flow", gate)
        self.assertNotIn("research_observations", gate)
        self.assertEqual(self.container.trading.live_gate()["paper"]["trades"], 0)

    def test_a_later_snapshot_records_the_concentration_change(self):
        previous_run = self.container.repos.research.start_run(["SOL"])
        self.container.repos.research.add_observation(
            previous_run,
            {
                "kind": "holder_concentration",
                "symbol": "SOL",
                "source": "test",
                "source_url": "https://example.test/token",
                "observed_at": "2026-01-01T00:00:00Z",
                "metrics": {"top10_pct": 60.0, "holder_count": 900},
            },
        )
        result = self.crawler.run(["SOL"])
        holder = next(
            row for row in result["observations"] if row["kind"] == "holder_concentration"
        )
        self.assertEqual(holder["metrics"]["previous_top10_pct"], 60.0)
        self.assertEqual(holder["metrics"]["top10_change_pp"], 5.1834)

    def test_a_repeat_run_with_no_new_rows_is_not_a_failure(self):
        self.crawler.run(["SOL"])
        result = self.crawler.run(["SOL"])
        self.assertEqual(sum(result["run"]["counts"].values()), 0)
        self.assertEqual(result["run"]["status"], "completed")
        self.assertTrue(all(item["status"] == "ok" for item in result["run"]["sources"]))

    def test_a_broken_source_is_unavailable_and_never_fabricated(self):
        self.crawler.fetcher = FakeFetcher(fail_mastodon=True)
        result = self.crawler.run(["SOL"])
        social = next(item for item in result["run"]["sources"] if item["kind"] == "social")
        self.assertEqual(social["status"], "unavailable")
        self.assertEqual(social["observations"], 0)
        self.assertTrue(any("503" in note for note in social["notes"]))
        self.assertEqual(
            [row for row in result["observations"] if row["kind"] == "social"], []
        )

    def test_api_run_and_status_return_the_same_rows_and_sources(self):
        self.container.research_flow.fetcher = FakeFetcher()

        response = self.container.router.dispatch(
            Request(
                method="POST",
                path="/api/research/run",
                body=json.dumps({"symbols": ["SOL"]}).encode("utf-8"),
                headers={},
            )
        )
        self.assertEqual(response.status, 200)
        body = json.loads(response.body.decode("utf-8"))
        self.assertGreaterEqual(len(body["observations"]), 5)
        self.assertEqual(len(body["run"]["sources"]), 5)

        response = self.container.router.dispatch(
            Request(method="GET", path="/api/research/status", query={}, headers={})
        )
        self.assertEqual(response.status, 200)
        status = json.loads(response.body.decode("utf-8"))
        self.assertEqual(status["run"]["id"], body["run"]["id"])
        self.assertEqual(len(status["run"]["sources"]), 5)
        self.assertIn("excluded from the promotion gate", status["disclaimer"])


if __name__ == "__main__":
    unittest.main()
