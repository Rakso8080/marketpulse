"""Analysis contract: facts are verified and separate from AI interpretation."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from marketpulse.analysis import sentiment
from marketpulse.analysis.analyst import AnalysisEngine
from marketpulse.analysis.ollama import OllamaClient, OllamaStatus
from marketpulse.config import Settings
from marketpulse.db import Database, build_repositories
from marketpulse.domain import AssetRecord, BarRecord, NewsRecord, QuoteRecord


class UnavailableOllama:
    def status(self, refresh=False):
        return OllamaStatus(False, "http://localhost:11434", models=[], reason="no models installed")

    def generate_json(self, *args, **kwargs):
        raise AssertionError("must not be called when unavailable")


class AvailableOllama:
    def status(self, refresh=False):
        return OllamaStatus(True, "http://localhost:11434", models=["fake:latest"], model="fake:latest")

    def generate_json(self, model, system, prompt, temperature=0.2):
        return {
            "summary": "The stored facts show an uptrend with elevated momentum.",
            "drivers": [
                {"fact_key": "trend.direction", "commentary": "Trend classification is up."},
                {"fact_key": "invented.metric", "commentary": "This citation was never supplied."},
            ],
            "risks": ["Momentum can reverse."],
            "what_would_change_view": ["A close below the 50-day average."],
            "caveats": ["Past behaviour is not predictive."],
        }


class JsonSalvageTests(unittest.TestCase):
    def test_truncated_json_is_not_salvaged_by_default(self):
        raw = '{"answer": "Revenue rose 12% [4]. Costs fell.", "summary": "Mixed signal",'
        parsed = OllamaClient._parse(raw)
        self.assertTrue(parsed["_unstructured"])
        self.assertNotIn("answer", parsed)

    def test_synthesis_can_opt_into_salvaging_truncated_json(self):
        raw = '{"answer": "Revenue rose 12% [4]. Costs fell.", "summary": "Mixed signal",'
        parsed = OllamaClient._parse(raw, allow_partial=True)
        self.assertEqual(parsed["answer"], "Revenue rose 12% [4]. Costs fell.")
        self.assertEqual(parsed["summary"], "Mixed signal")
        self.assertTrue(parsed["_partial"])

    def test_truncated_json_without_answer_fields_stays_unstructured(self):
        parsed = OllamaClient._parse('{"counterpoints": ["one", "two"', allow_partial=True)
        self.assertTrue(parsed["_unstructured"])


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(data_dir=Path(self.tmp.name), db_filename="analysis.db")
        self.db = Database(self.settings.db_path)
        self.db.initialize()
        self.repos = build_repositories(self.db)
        self.asset_id = self.repos.assets.upsert(
            AssetRecord(symbol="BTC", name="Bitcoin", kind="crypto", provider="coingecko", external_id="bitcoin")
        )
        now = datetime.now(timezone.utc)
        bars = []
        for index in range(120):
            close = 100.0 + index * 1.2
            bars.append(
                BarRecord(
                    ts=int((now - timedelta(days=119 - index)).timestamp()),
                    close=close,
                    open=close - 0.3,
                    high=close + 0.8,
                    low=close - 0.9,
                    volume=1000.0 + (index % 7) * 50,
                    source="test",
                )
            )
        self.repos.prices.upsert_bars(self.asset_id, bars)
        self.repos.prices.upsert_quote(
            self.asset_id,
            QuoteRecord(price=242.8, source_ts=int(now.timestamp()), source="test", change_pct=1.1, volume=1800),
        )
        records = []
        for index, headline in enumerate(
            [
                "Bitcoin surges to a record high as inflows accelerate",
                "Analysts upgrade bitcoin outlook after strong demand",
                "Bitcoin adoption grows with new partnership",
            ]
        ):
            result = sentiment.score_text(headline)
            records.append(
                NewsRecord(
                    source="Test News",
                    url="https://news.example.com/{}".format(index),
                    title=headline,
                    published_ts=int(now.timestamp()) - index * 3600,
                    sentiment=result.score,
                    sentiment_label=result.label,
                    sentiment_method=result.method,
                    symbols=("BTC",),
                )
            )
        self.repos.news.insert_many(records)

    def tearDown(self):
        self.tmp.cleanup()

    def test_facts_have_evidence_and_no_ai_text(self):
        engine = AnalysisEngine(self.settings, self.repos, UnavailableOllama())
        result = engine.analyze_asset(self.asset_id, include_ai=True)
        self.assertEqual(result.verdict, "bullish")
        self.assertGreater(result.confidence, 0.5)
        self.assertIsNone(result.interpretation)
        self.assertEqual(result.status, "degraded")
        self.assertTrue(any("AI interpretation unavailable" in note for note in result.notes))

        price_fact = next(f for f in result.facts if f.key == "price.last")
        self.assertTrue(price_fact.evidence)
        self.assertEqual(price_fact.evidence[0].source, "coingecko")
        self.assertTrue(price_fact.evidence[0].as_of)
        self.assertTrue(result.evidence)
        self.assertTrue(all(item.source for item in result.evidence))

    def test_ai_text_is_separate_and_citations_validated(self):
        engine = AnalysisEngine(self.settings, self.repos, AvailableOllama())
        result = engine.analyze_asset(self.asset_id, include_ai=True)
        self.assertEqual(result.status, "ok")
        self.assertIsNotNone(result.interpretation)
        interpretation = result.interpretation
        self.assertTrue(interpretation.ai_generated)
        self.assertEqual(interpretation.model, "fake:latest")
        self.assertIn("trend.direction", interpretation.cited_fact_keys)
        self.assertNotIn("invented.metric", interpretation.cited_fact_keys)
        self.assertIn("(uncited)", interpretation.text)
        # The model's prose must not be merged into the verified facts.
        serialized = " ".join(str(f.value) for f in result.facts)
        self.assertNotIn("elevated momentum", serialized)

    def test_ai_can_be_skipped(self):
        engine = AnalysisEngine(self.settings, self.repos, UnavailableOllama())
        result = engine.analyze_asset(self.asset_id, include_ai=False)
        self.assertEqual(result.status, "ok")
        self.assertIn("skipped", " ".join(result.notes).lower())

    def test_missing_data_is_reported_as_failure(self):
        other_id = self.repos.assets.upsert(
            AssetRecord(symbol="NODATA", name="No Data", kind="stock", provider="alphavantage")
        )
        engine = AnalysisEngine(self.settings, self.repos, UnavailableOllama())
        result = engine.analyze_asset(other_id, include_ai=False)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.verdict, "insufficient_data")
        self.assertEqual(result.confidence, 0.0)
        self.assertTrue(result.error)


if __name__ == "__main__":
    unittest.main()
