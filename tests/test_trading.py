"""Sniper contracts: strategy, risk, backtest, paper ledger and API."""

import json
import tempfile
import unittest
from pathlib import Path

from marketpulse.analysis import indicators
from marketpulse.api.container import build_container
from marketpulse.api.router import Request
from marketpulse.config import Settings
from marketpulse.domain import AssetRecord, BarRecord
from marketpulse.trading import backtest as backtest_engine
from marketpulse.trading import preflight as preflight_engine
from marketpulse.trading import regime as regime_engine
from marketpulse.trading import rules as rulebook
from marketpulse.trading import strategy
from marketpulse.trading.history import HistoryService
from marketpulse.trading.jupiter import JupiterUnavailable
from marketpulse.trading.models import (
    ASSETS,
    TRADABLE_SYMBOLS,
    Portfolio,
    Regime,
    RiskConfig,
    SignalCandidate,
)
from marketpulse.trading.solana import TOKEN_PROGRAM, SolanaUnavailable
from marketpulse.trading.verification import TokenRejected, TokenUnavailable, TokenVerifier
from marketpulse.trading.paper import PaperBroker
from marketpulse.trading.risk import evaluate as risk_evaluate, live_size


def _trend_bars(count=300, start=1700000000):
    bars = []
    for i in range(count):
        close = 100 + i * 0.4
        bars.append(
            {
                "ts": start + i * 86400,
                "open": close - 0.2,
                "high": close + 0.4,
                "low": close - 0.5,
                "close": close,
                "volume": 1000 + i,
            }
        )
    return bars


def _breakout_only():
    bars = _trend_bars(300)
    close = bars[-1]["close"] * 1.06
    bars.append(
        {
            "ts": bars[-1]["ts"] + 86400,
            "open": bars[-1]["close"],
            "high": close + 1,
            "low": bars[-1]["close"] - 0.5,
            "close": close,
            "volume": 6000,
        }
    )
    return bars


def _breakout_bars():
    bars = _breakout_only()
    close = bars[-1]["close"]
    for i in range(30):
        value = close + i * 0.8
        bars.append(
            {
                "ts": bars[-1]["ts"] + 86400,
                "open": value - 0.2,
                "high": value + 1,
                "low": value - 1,
                "close": value,
                "volume": 1500,
            }
        )
    return bars


def _regime_up():
    return Regime(
        source="BTC",
        available=True,
        trend="up",
        change_20d_pct=2.0,
        slope_20d_pct=0.1,
        close=100.0,
        bars=200,
    )


class StrategyTests(unittest.TestCase):
    def test_breakout_is_deterministic_and_has_facts(self):
        bars = _breakout_only()
        first = strategy.evaluate(symbol="SOL", asset_id=7, bars=bars, regime=_regime_up())
        second = strategy.evaluate(symbol="SOL", asset_id=7, bars=bars, regime=_regime_up())
        self.assertIsNotNone(first)
        self.assertEqual(first.strategy, "breakout")
        self.assertEqual(first.to_dict(), second.to_dict())
        self.assertLess(first.stop, first.entry)
        self.assertGreater(first.target, first.entry)
        self.assertGreaterEqual(first.rr, 1.5)
        self.assertTrue(first.facts)
        self.assertTrue(all(f.get("verified") for f in first.facts))

    def test_too_little_history_returns_none(self):
        self.assertIsNone(strategy.evaluate(symbol="SOL", asset_id=1, bars=_trend_bars(20)))

    def test_wide_momentum_uses_wider_atr_and_respects_regime(self):
        bars = list(_flat_bars(200))
        value = 100.0
        for index in range(20):
            step = 1.0 if index % 2 == 0 else -0.35
            value += step
            bars.append(
                {
                    "ts": bars[-1]["ts"] + 86400,
                    "open": value - step,
                    "high": value + 0.3,
                    "low": value - 0.3,
                    "close": value,
                    "volume": 1000,
                }
            )
        prepared = rulebook.Prepared(bars)
        context = rulebook.Context("SOL", 1, prepared, len(bars) - 1, _regime_up())
        narrow = rulebook.signal("momentum", context)
        wide = rulebook.signal("momentum_wide", context)
        self.assertIsNotNone(narrow)
        self.assertIsNotNone(wide)
        atr = prepared.atr14[-1]
        self.assertAlmostEqual(narrow.entry - narrow.stop, 2.0 * atr, places=6)
        self.assertAlmostEqual(wide.entry - wide.stop, 3.0 * atr, places=6)
        self.assertAlmostEqual(wide.target - wide.entry, 6.0 * atr, places=6)
        self.assertIn("regime", [item["key"] for item in wide.facts])
        risk_off = Regime(
            source="BTC",
            available=True,
            trend="down",
            change_20d_pct=-12.0,
            slope_20d_pct=-2.0,
            close=100.0,
            bars=200,
        )
        self.assertIsNone(
            rulebook.signal(
                "momentum_wide", rulebook.Context("SOL", 1, prepared, len(bars) - 1, risk_off)
            )
        )

    def _candidate(self):
        return SignalCandidate(
            symbol="SOL",
            asset_id=7,
            strategy="breakout",
            direction="long",
            score=1.0,
            entry=100.0,
            stop=80.0,
            target=150.0,
            rr=2.5,
            confidence=0.7,
        )

    def test_paper_sizes_by_risk_and_live_applies_the_order_cap(self):
        candidate = self._candidate()
        portfolio = Portfolio(equity=10000, cash=10000, invested=0, open_positions=0, day_pnl=0, day_start_equity=10000)
        config = RiskConfig(max_order_usd=100, risk_percent=0.5)

        paper = risk_evaluate(candidate, portfolio, config)
        self.assertTrue(paper.approved)
        self.assertEqual(paper.size_usd, 250.0)  # $50 risk / $20 stop distance * $100 entry
        size_check = next(c for c in paper.checks if c["name"] == "size")
        self.assertIn("risk budget", size_check["message"])

        live = risk_evaluate(candidate, portfolio, config, mode="live", gate_passed=True)
        self.assertTrue(live.approved)
        self.assertEqual(live.size_usd, 100.0)
        self.assertIn("live order cap", next(c for c in live.checks if c["name"] == "size")["message"])

        duplicate = Portfolio(equity=10000, cash=10000, invested=100, open_positions=1, day_pnl=0, day_start_equity=10000, open_symbols=["SOL"])
        rejected = risk_evaluate(candidate, duplicate, config)
        self.assertFalse(rejected.approved)
        self.assertEqual(rejected.size_usd, 0)
        stale = risk_evaluate(candidate, portfolio, config, quote_age_seconds=999)
        self.assertFalse(stale.approved)
        self.assertIn("fresh_quote", [c["name"] for c in stale.checks if not c["passed"]])

    def test_a_binding_risk_limit_is_named(self):
        candidate = self._candidate()
        portfolio = Portfolio(equity=10000, cash=10000, invested=0, open_positions=0, day_pnl=0, day_start_equity=10000)
        # 0.3% of equity is $30, below the $250 the risk budget would size.
        decision = risk_evaluate(candidate, portfolio, RiskConfig(max_asset_percent=0.3))
        self.assertTrue(decision.approved)
        self.assertEqual(decision.size_usd, 30.0)
        self.assertIn("asset cap", next(c for c in decision.checks if c["name"] == "size")["message"])
        # Paper does not read the live cap at all.
        uncapped = risk_evaluate(candidate, portfolio, RiskConfig(max_order_usd=1))
        self.assertTrue(uncapped.approved)
        self.assertEqual(uncapped.size_usd, 250.0)

    def test_live_size_is_the_hard_cap(self):
        config = RiskConfig(max_order_usd=100)
        self.assertEqual(live_size(250.0, config), 100.0)
        self.assertEqual(live_size(40.0, config), 40.0)

    def test_daily_loss_limit_rejects(self):
        candidate = strategy.evaluate(symbol="SOL", asset_id=7, bars=_breakout_only(), regime=_regime_up())
        self.assertIsNotNone(candidate)
        config = RiskConfig(daily_loss_percent=2.0)
        portfolio = Portfolio(equity=9700, cash=9700, invested=0, open_positions=0, day_pnl=-300, day_start_equity=10000)
        decision = risk_evaluate(candidate, portfolio, config)
        self.assertFalse(decision.approved)
        self.assertIn("daily_loss", [c["name"] for c in decision.checks if not c["passed"]])

    def test_quality_and_reward_risk_checks_reject_a_weak_setup(self):
        candidate = self._candidate()
        candidate.score = 0.45
        candidate.confidence = 0.4
        candidate.rr = 1.7
        portfolio = Portfolio(equity=10000, cash=10000, invested=0, open_positions=0, day_pnl=0, day_start_equity=10000)
        decision = risk_evaluate(candidate, portfolio, RiskConfig())
        failed = [item["name"] for item in decision.checks if not item["passed"]]
        self.assertFalse(decision.approved)
        self.assertIn("score", failed)
        self.assertIn("confidence", failed)
        self.assertIn("rr", failed)


def _flat_bars(count=220, start=1700000000, close=100.0, band=6):
    return [
        {
            "ts": start + i * 86400,
            "open": close,
            "high": close + band,
            "low": close - band,
            "close": close,
            "volume": 1000,
        }
        for i in range(count)
    ]


def _cross_then_break():
    bars = _flat_bars()
    last = bars[-1]["ts"]
    bars.append(
        {
            "ts": last + 86400,
            "open": 100,
            "high": 131,
            "low": 99,
            "close": 130,
            "volume": 1000,
        }
    )
    value = 130.0
    for _ in range(120):
        value -= 0.5
        bars.append(
            {
                "ts": bars[-1]["ts"] + 86400,
                "open": value + 0.5,
                "high": value + 2,
                "low": value - 2,
                "close": value,
                "volume": 1000,
            }
        )
    return bars


class RuleTests(unittest.TestCase):
    def test_prepared_arrays_match_the_analysis_indicators(self):
        bars = _trend_bars(260)
        prepared = rulebook.Prepared(bars)
        computed = indicators.compute(bars)
        self.assertAlmostEqual(prepared.sma20[-1], computed.sma20, places=6)
        self.assertAlmostEqual(prepared.sma50[-1], computed.sma50, places=6)
        self.assertAlmostEqual(prepared.sma200[-1], computed.sma200, places=6)
        self.assertAlmostEqual(prepared.atr14[-1], computed.atr14, places=6)
        self.assertAlmostEqual(prepared.rsi14[-1], computed.rsi14, places=6)
        self.assertAlmostEqual(prepared.macd_hist[-1], computed.macd_histogram, places=6)
        self.assertAlmostEqual(prepared.bb_middle[-1], computed.bb_middle, places=6)
        self.assertAlmostEqual(prepared.bb_lower[-1], computed.bb_lower, places=6)
        self.assertAlmostEqual(prepared.change20[-1], computed.change_20d_pct, places=6)
        self.assertAlmostEqual(prepared.volume_z[-1], computed.volume_zscore, places=6)
        self.assertAlmostEqual(prepared.slope20[-1], computed.slope_20d_pct_per_day, places=6)
        highs = [float(bar.get("high") or bar["close"]) for bar in bars]
        self.assertAlmostEqual(prepared.prior_high[-1], max(highs[-21:-1]), places=6)

    def test_trend_flip_fires_on_a_close_above_sma200_with_a_trend_exit(self):
        bars = _cross_then_break()[:221]
        prepared = rulebook.Prepared(bars)
        candidate = rulebook.signal(
            "trend_flip",
            rulebook.Context(symbol="SOL", asset_id=1, prepared=prepared, index=len(bars) - 1),
        )
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate.strategy, "trend_flip")
        self.assertEqual(candidate.exit_sma, 50)
        self.assertGreaterEqual(candidate.rr, 1.5)
        self.assertLess(candidate.stop, candidate.entry)
        self.assertTrue(all(item["verified"] for item in candidate.facts))
        self.assertIn("exit", [item["key"] for item in candidate.facts])

    def test_rule_allowlist_is_derived_from_the_asset_table(self):
        self.assertIn("JTO", TRADABLE_SYMBOLS)
        self.assertNotIn("USDC", TRADABLE_SYMBOLS)
        candidate = SignalCandidate(
            symbol="JTO",
            asset_id=1,
            strategy="trend_flip",
            direction="long",
            score=0.6,
            entry=100,
            stop=95,
            target=110,
            rr=2.0,
            confidence=0.6,
        )
        portfolio = Portfolio(
            equity=10000, cash=10000, invested=0, open_positions=0, day_start_equity=10000
        )
        allowed = risk_evaluate(candidate, portfolio, RiskConfig())
        self.assertTrue(next(c for c in allowed.checks if c["name"] == "allowlist")["passed"])
        candidate.symbol = "USDC"
        rejected = risk_evaluate(candidate, portfolio, RiskConfig())
        self.assertFalse(next(c for c in rejected.checks if c["name"] == "allowlist")["passed"])


class PreflightTests(unittest.TestCase):
    def _signal(self, **overrides):
        values = {
            "symbol": "SOL",
            "asset_id": 7,
            "strategy": "composite",
            "direction": "long",
            "score": 0.72,
            "entry": 100.0,
            "stop": 90.0,
            "target": 125.0,
            "rr": 2.5,
            "confidence": 0.66,
        }
        values.update(overrides)
        return SignalCandidate(**values)

    def _run(self, **overrides):
        values = {
            "id": 12,
            "status": "completed",
            "strategy": "composite",
            "gate": {
                "passed": True,
                "method": "walk_forward",
                "folds": 5,
                "fold_results": [{"fold": index} for index in range(1, 6)],
                "selected_rules": ["composite"],
            },
            "metrics": {
                "trades": 50,
                "expectancy_pct": 0.4,
                "profit_factor": 1.4,
                "max_drawdown_pct": 8.0,
                "concentration": 0.2,
            },
        }
        values.update(overrides)
        return values

    def test_a_clean_signal_with_fresh_evidence_passes(self):
        result = preflight_engine.evaluate(
            signal=self._signal(),
            rule_id="composite",
            strategy_id="composite",
            run=self._run(),
            regime=_regime_up(),
            age_days=2.0,
        )
        self.assertTrue(result["passed"])
        self.assertIsNone(result["reason"])
        self.assertTrue(all(item["passed"] for item in result["checks"]))

    def test_risk_off_missing_or_stale_evidence_blocks_the_entry(self):
        risk_off = Regime(
            source="BTC",
            available=True,
            trend="down",
            change_20d_pct=-12.0,
            slope_20d_pct=-2.0,
            close=100.0,
            bars=200,
        )
        cases = [
            (self._run(), risk_off, 2.0, "regime"),
            (None, _regime_up(), 2.0, "backtest"),
            (self._run(), _regime_up(), 45.0, "backtest_fresh"),
        ]
        for run, regime, age, expected in cases:
            with self.subTest(failure=expected):
                result = preflight_engine.evaluate(
                    signal=self._signal(),
                    rule_id="composite",
                    strategy_id="composite",
                    run=run,
                    regime=regime,
                    age_days=age,
                )
                failed = [item["name"] for item in result["checks"] if not item["passed"]]
                self.assertFalse(result["passed"])
                self.assertIn(expected, failed)

    def test_weak_signal_is_blocked_before_the_order(self):
        result = preflight_engine.evaluate(
            signal=self._signal(score=0.5, confidence=0.4, rr=1.7),
            rule_id="composite",
            strategy_id="composite",
            run=self._run(),
            regime=_regime_up(),
            age_days=2.0,
        )
        failed = [item["name"] for item in result["checks"] if not item["passed"]]
        self.assertFalse(result["passed"])
        self.assertIn("score", failed)
        self.assertIn("confidence", failed)
        self.assertIn("rr", failed)


class RegimeTests(unittest.TestCase):
    def test_the_lab_and_the_scan_resolve_the_same_btc_regime(self):
        bars = _trend_bars(200)
        snapshot = regime_engine.RegimeSeries(bars, _trend_bars(300)).snapshot(
            int(bars[-1]["ts"])
        )

        self.assertEqual(snapshot.source, "BTC")
        self.assertFalse(snapshot.proxy)
        self.assertTrue(snapshot.available)
        self.assertFalse(snapshot.risk_off)
        self.assertEqual(snapshot.as_of, int(bars[-1]["ts"]))
        self.assertGreaterEqual(snapshot.bars, regime_engine.MIN_BARS)

    def test_btc_shorter_than_the_shared_minimum_uses_a_labelled_sol_proxy(self):
        primary = _trend_bars(regime_engine.MIN_BARS - 1)
        fallback = _trend_bars(300)
        snapshot = regime_engine.RegimeSeries(primary, fallback).snapshot(
            int(fallback[-1]["ts"])
        )

        self.assertEqual(snapshot.source, "SOL")
        self.assertTrue(snapshot.proxy)
        self.assertTrue(snapshot.available)

    def test_missing_regime_series_fails_closed(self):
        snapshot = regime_engine.RegimeSeries(
            _trend_bars(regime_engine.MIN_BARS - 1),
            _trend_bars(regime_engine.MIN_BARS - 1),
        ).snapshot(1700000000)

        self.assertFalse(snapshot.available)
        self.assertEqual(snapshot.trend, "unavailable")
        self.assertTrue(snapshot.risk_off)
        self.assertIn("no BTC or SOL", snapshot.reason)

    def test_regime_dependent_breakout_is_skipped_when_the_regime_is_unavailable(self):
        bars = _breakout_only()
        context = rulebook.Context(
            symbol="SOL",
            asset_id=1,
            prepared=rulebook.Prepared(bars),
            index=len(bars) - 1,
            regime=Regime.unavailable("missing series"),
        )

        self.assertIsNone(rulebook.signal("breakout", context))


class HistoryTests(unittest.TestCase):
    def test_quote_refresh_uses_compact_binance_symbols(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        container = build_container(Settings(data_dir=Path(tmp.name), db_filename="history.db"))
        captured = {}

        class FakeFetcher:
            def get_json(self, provider, url, params=None, ttl=0):
                captured["provider"] = provider
                captured["params"] = params
                return [
                    {
                        "symbol": "SOLUSDT",
                        "lastPrice": "101.5",
                        "closeTime": "1700000000000",
                        "quoteVolume": "2500000",
                        "priceChangePercent": "2.4",
                    }
                ]

        service = HistoryService(container.settings, container.repos, FakeFetcher())
        result = service.refresh_quotes(["SOL"])
        self.assertEqual(result["updated"], ["SOL"])
        # Binance rejects requests whose JSON array contains a space.
        self.assertEqual(captured["params"]["symbols"], '["SOLUSDT"]')
        asset = container.repos.assets.find_by_symbol("SOL", "crypto")
        quote = container.repos.prices.quote(int(asset["id"]))
        self.assertEqual(quote["price"], 101.5)
        self.assertEqual(quote["source"], "binance")

    def test_history_pages_backwards_past_the_binance_cap(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        container = build_container(Settings(data_dir=Path(tmp.name), db_filename="history.db"))
        base = 1600000000
        calls = []

        class PagedFetcher:
            def get_json(self, provider, url, params=None, ttl=0):
                calls.append(dict(params or {}))
                if "endTime" not in (params or {}):
                    stamps = [base + i * 86400 for i in range(1000)]
                else:
                    stamps = [base - (200 - i) * 86400 for i in range(200)]
                return [[stamp * 1000, "1", "2", "0.5", "1.5", "10"] for stamp in stamps]

        service = HistoryService(container.settings, container.repos, PagedFetcher())
        result = service.backfill(["SOL"], limit=1200)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["limit"], 1000)
        self.assertNotIn("endTime", calls[0])
        self.assertEqual(calls[1]["limit"], 200)
        self.assertEqual(calls[1]["endTime"], base * 1000 - 1)
        self.assertEqual(result["written"], 1200)

    def test_default_backfill_uses_the_coingecko_fallback_for_jitosol(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        container = build_container(Settings(data_dir=Path(tmp.name), db_filename="history.db"))
        base = 1600000000
        calls = []

        class MixedFetcher:
            def get_json(self, provider, url, params=None, ttl=0, headers=None):
                calls.append((provider, url))
                if provider == "coingecko":
                    return {
                        "prices": [[base * 1000, "2.0"], [(base + 86400) * 1000, "2.1"]],
                        "total_volumes": [[base * 1000, "10"], [(base + 86400) * 1000, "11"]],
                    }
                return [
                    [base * 1000, "1", "2", "0.5", "1.5", "10"],
                    [(base + 86400) * 1000, "1", "2", "0.5", "1.5", "10"],
                ]

        service = HistoryService(container.settings, container.repos, MixedFetcher())
        result = service.backfill(limit=10)
        self.assertTrue(any("jito-staked-sol" in url for _, url in calls))
        jito = next(item for item in result["results"] if item["symbol"] == "JitoSOL")
        self.assertEqual(jito["source"], "coingecko")
        asset = container.repos.assets.find_by_symbol("JitoSOL", "crypto")
        self.assertEqual(container.repos.prices.bar_count(int(asset["id"])), 2)

    def test_desk_backfill_keeps_the_btc_regime_series_current(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        container = build_container(Settings(data_dir=Path(tmp.name), db_filename="history.db"))
        base = 1790000000
        calls = []

        class RegimeFetcher:
            def get_json(self, provider, url, params=None, ttl=0):
                calls.append(dict(params or {}))
                return [
                    [(base + day * 86400) * 1000, "1", "2", "0.5", "1.5", "10"]
                    for day in range(3)
                ]

        container.trading.history = HistoryService(
            container.settings, container.repos, RegimeFetcher()
        )
        result = container.trading.backfill(["SOL"], limit=10)

        self.assertTrue(any(call.get("symbol") == "BTCUSDT" for call in calls))
        self.assertEqual({item["symbol"] for item in result["results"]}, {"SOL", "BTC"})
        self.assertEqual(result["written"], 6)
        btc = container.repos.assets.find_by_symbol("BTC", "crypto")
        self.assertEqual(container.repos.prices.bar_count(int(btc["id"])), 3)
        self.assertNotIn("BTC", TRADABLE_SYMBOLS)


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = Settings(data_dir=Path(self.tmp.name), db_filename="verification.db")
        self.mint = ASSETS["JUP"]["mint"]

    def _record(self):
        return {
            "id": self.mint,
            "symbol": "JUP",
            "name": "Jupiter",
            "decimals": 6,
            "liquidity": 5_000_000.0,
            "holderCount": 1000,
            "stats24h": {"buyVolume": 2_000_000.0, "sellVolume": 2_000_000.0},
        }

    def _account(self):
        return {
            "owner": TOKEN_PROGRAM,
            "type": "mint",
            "decimals": 6,
            "mint_authority": None,
            "freeze_authority": None,
            "is_initialized": True,
        }

    def _verifier(self, *, record=None, account=None, jupiter_error=None, rpc_error=None):
        class FakeJupiter:
            def token(self, mint):
                if jupiter_error:
                    raise jupiter_error
                return record

        class FakeRPC:
            def mint_info(self, mint):
                if rpc_error:
                    raise rpc_error
                return account

        return TokenVerifier(self.settings, FakeJupiter(), FakeRPC())

    def test_accepts_a_fully_verified_allowlisted_token(self):
        result = self._verifier(record=self._record(), account=self._account()).verify(
            "JUP", self.mint
        )
        self.assertTrue(result["verified"])
        self.assertEqual(result["metadata"]["liquidity_usd"], 5_000_000.0)
        self.assertEqual(result["metadata"]["volume_24h_usd"], 4_000_000.0)
        self.assertTrue(all(item["passed"] for item in result["checks"]))

    def test_rejects_authority_decimals_liquidity_and_volume_failures(self):
        cases = []
        account = self._account()
        account["mint_authority"] = "authority"
        cases.append(("mint authority", account, self._record(), "mint authority is enabled (authority)"))
        account = self._account()
        account["freeze_authority"] = "authority"
        cases.append(("freeze authority", account, self._record(), "freeze authority is enabled (authority)"))
        account = self._account()
        account["decimals"] = 9
        cases.append(("on-chain decimals", account, self._record(), "on-chain decimals are 9"))
        record = self._record()
        record["decimals"] = 9
        cases.append(("Jupiter decimals", self._account(), record, "Jupiter decimals are 9"))
        record = self._record()
        record["liquidity"] = 100.0
        cases.append(("low liquidity", self._account(), record, "liquidity 100 USD is below"))
        record = self._record()
        record["stats24h"] = {"buyVolume": 10.0, "sellVolume": 10.0}
        cases.append(("low volume", self._account(), record, "24h volume 20 USD is below"))
        record = self._record()
        record["stats24h"] = {}
        cases.append(("missing volume", self._account(), record, "24h volume is unavailable"))
        for name, account, record, expected in cases:
            with self.subTest(name=name):
                with self.assertRaises(TokenRejected) as caught:
                    self._verifier(record=record, account=account).verify("JUP", self.mint)
                self.assertTrue(any(expected in reason for reason in caught.exception.reasons))

    def test_rejects_a_missing_mint_or_record(self):
        with self.assertRaises(TokenRejected):
            self._verifier(record=self._record(), account=None).verify("JUP", self.mint)
        with self.assertRaises(TokenRejected):
            self._verifier(record=None, account=self._account()).verify("JUP", self.mint)

    def test_resolves_mixed_case_allowlist_symbols(self):
        spec = ASSETS["JitoSOL"]
        record = dict(
            self._record(), id=spec["mint"], symbol="JitoSOL", name=spec["name"], decimals=9
        )
        account = dict(self._account(), decimals=9)
        result = self._verifier(record=record, account=account).verify("jitosol", spec["mint"])
        self.assertTrue(result["verified"])
        self.assertEqual(result["symbol"], "JitoSOL")

    def test_fails_closed_when_a_source_is_unavailable(self):
        with self.assertRaises(TokenUnavailable):
            self._verifier(
                record=self._record(), account=self._account(), jupiter_error=JupiterUnavailable("down")
            ).verify("JUP", self.mint)
        with self.assertRaises(TokenUnavailable):
            self._verifier(
                record=self._record(), account=self._account(), rpc_error=SolanaUnavailable("down")
            ).verify("JUP", self.mint)


class BacktestTests(unittest.TestCase):
    def test_backtest_is_causal_and_charges_costs(self):
        bars = _breakout_bars()
        result = backtest_engine.run(
            bars_by_symbol={"SOL": bars},
            assets={"SOL": 1},
            params=backtest_engine.BacktestParams(initial_cash=10000, fee_bps=10, slippage_bps=50),
        )
        self.assertEqual(result["params"]["sizing"], "risk")
        self.assertGreater(max(t["entry"] * t["quantity"] for t in result["trades"]), 100)
        self.assertGreater(result["metrics"]["trades"], 0)
        self.assertEqual(result["bar_count"], len(bars))
        self.assertTrue(result["equity"])
        for trade in result["trades"]:
            self.assertGreaterEqual(trade["exit_ts"], trade["entry_ts"])
            self.assertIn("pnl_pct", trade)
        # One entry per asset at a time: finalising must not append a second
        # zero-PnL trade for a position already closed at the last bar.
        entries = [(t["symbol"], t["entry_ts"]) for t in result["trades"]]
        self.assertEqual(len(entries), len(set(entries)))
        self.assertNotIn("missing_final_bar", [t["reason"] for t in result["trades"]])

    def test_no_data_is_an_explicit_failure(self):
        result = backtest_engine.run_walk_forward(bars_by_symbol={}, assets={})
        self.assertEqual(result["metrics"]["trades"], 0)
        self.assertFalse(result["gate"]["passed"])
        self.assertEqual(result["gate"]["checks"][0]["name"], "walk_forward_folds")


class WalkForwardTests(unittest.TestCase):
    def test_folds_are_sequential_and_trade_only_inside_their_window(self):
        result = backtest_engine.run_walk_forward(
            bars_by_symbol={"SOL": _breakout_bars()}, assets={"SOL": 1}, folds=3
        )
        gate = result["gate"]
        folds = gate["fold_results"]
        self.assertEqual(gate["method"], "walk_forward")
        self.assertEqual([f["fold"] for f in folds], [1, 2, 3])
        metrics = result["metrics"]
        checks = {check["name"]: check for check in gate["checks"]}
        self.assertEqual(checks["oos_trades"]["detail"], "{} / 40 required".format(metrics["trades"]))
        self.assertEqual(checks["oos_expectancy"]["detail"], "{:.2f}% per trade".format(metrics["expectancy_pct"]))
        self.assertEqual(checks["oos_profit_factor"]["detail"], "{:.2f} / 1.2 required".format(metrics["profit_factor"]))
        self.assertEqual(checks["max_drawdown"]["detail"], "{:.2f}% / 25% limit".format(metrics["max_drawdown_pct"]))
        self.assertEqual(
            checks["concentration"]["detail"],
            "{:.1f}% of profits from one asset".format(metrics["concentration"] * 100),
        )
        self.assertNotIn("oos_expectancy_pct", gate)
        self.assertEqual(result["start_ts"], folds[0]["test_start_ts"])
        self.assertEqual(result["end_ts"], folds[-1]["test_end_ts"])
        for previous, current in zip(folds, folds[1:]):
            self.assertLess(previous["test_end_ts"], current["test_start_ts"])
        for trade in result["trades"]:
            window = next(f for f in folds if f["fold"] == trade["fold"])
            self.assertGreaterEqual(trade["entry_ts"], window["test_start_ts"])
            self.assertLessEqual(trade["exit_ts"], window["test_end_ts"])
        for point in result["equity"]:
            self.assertTrue(any(f["test_start_ts"] <= point["ts"] <= f["test_end_ts"] for f in folds))

    def test_published_run_rebuilds_a_stale_gate_from_metrics(self):
        result = backtest_engine.run_walk_forward(
            bars_by_symbol={"SOL": _breakout_bars()}, assets={"SOL": 1}, folds=3
        )
        stale = dict(result)
        stale["status"] = "completed"
        stale["gate"] = {
            **result["gate"],
            "passed": False,
            "checks": [{"name": "oos_expectancy", "passed": False, "detail": "-0.0% per trade"}],
            "oos_expectancy_pct": -0.0,
            "oos_trades": 0,
        }
        published = backtest_engine.published_run(stale)
        check = next(item for item in published["gate"]["checks"] if item["name"] == "oos_expectancy")
        self.assertEqual(check["detail"], "{:.2f}% per trade".format(published["metrics"]["expectancy_pct"]))
        self.assertEqual(published["metrics"]["concentration"], result["metrics"]["concentration"])
        self.assertFalse(published["gate"]["passed"])
        self.assertNotIn("oos_expectancy_pct", published["gate"])

    def test_fold_majority_and_empty_fold_are_gate_failures(self):
        folds = [
            {"fold": 1, "metrics": {"trades": 10, "expectancy_pct": 2.0}},
            {"fold": 2, "metrics": {"trades": 10, "expectancy_pct": -1.5}},
            {"fold": 3, "metrics": {"trades": 0, "expectancy_pct": 0.0}},
            {"fold": 4, "metrics": {"trades": 10, "expectancy_pct": -2.0}},
            {"fold": 5, "metrics": {"trades": 10, "expectancy_pct": 1.0}},
        ]
        gate = backtest_engine._walk_forward_gate(
            folds,
            {
                "trades": 40,
                "expectancy_pct": 1.0,
                "profit_factor": 1.5,
                "max_drawdown_pct": 5.0,
                "concentration": 0.3,
            },
        )
        checks = {check["name"]: check for check in gate["checks"]}
        self.assertFalse(checks["fold_trades"]["passed"])
        self.assertIn("3", checks["fold_trades"]["detail"])
        self.assertFalse(checks["fold_majority"]["passed"])
        self.assertIn("2 of 5", checks["fold_majority"]["detail"])
        self.assertFalse(gate["passed"])

    def test_a_thin_fold_fails_the_sample_check(self):
        folds = [
            {"fold": 1, "metrics": {"trades": 10, "expectancy_pct": 2.0}},
            {"fold": 2, "metrics": {"trades": 2, "expectancy_pct": 4.0}},
            {"fold": 3, "metrics": {"trades": 10, "expectancy_pct": 1.0}},
            {"fold": 4, "metrics": {"trades": 10, "expectancy_pct": 0.5}},
            {"fold": 5, "metrics": {"trades": 10, "expectancy_pct": 1.0}},
        ]
        gate = backtest_engine._walk_forward_gate(
            folds,
            {
                "trades": 42,
                "expectancy_pct": 1.0,
                "profit_factor": 1.5,
                "max_drawdown_pct": 5.0,
                "concentration": 0.3,
            },
        )
        checks = {check["name"]: check for check in gate["checks"]}
        self.assertFalse(checks["fold_sample"]["passed"])
        self.assertIn("2", checks["fold_sample"]["detail"])

    def test_short_history_is_an_explicit_walk_forward_failure(self):
        result = backtest_engine.run_walk_forward(
            bars_by_symbol={"SOL": _trend_bars(80)}, assets={"SOL": 1}
        )
        self.assertEqual(result["metrics"]["trades"], 0)
        self.assertFalse(result["gate"]["passed"])
        self.assertEqual(result["gate"]["checks"][0]["name"], "walk_forward_folds")

    def test_trend_exit_closes_a_position_below_its_sma(self):
        result = backtest_engine.run(
            bars_by_symbol={"SOL": _cross_then_break()},
            assets={"SOL": 1},
            rule="trend_flip",
        )
        self.assertIn("trend_exit", [trade["reason"] for trade in result["trades"]])

    def test_search_picks_each_fold_rule_from_in_sample_rows_only(self):
        result = backtest_engine.run_walk_forward(
            bars_by_symbol={"SOL": _cross_then_break()},
            assets={"SOL": 1},
            folds=3,
            candidates=("trend_flip", "momentum", "pullback"),
        )
        folds = result["gate"]["fold_results"]
        self.assertEqual(result["gate"]["rule_selection"], "in_sample_per_fold")
        self.assertEqual(len(result["gate"]["selected_rules"]), 3)
        for fold in folds:
            self.assertIn(fold["selected_rule"], {"trend_flip", "momentum", "pullback"})
            self.assertEqual(
                [row["rule"] for row in fold["selection"]["candidates"]],
                ["trend_flip", "momentum", "pullback"],
            )
            self.assertLess(fold["in_sample_end_ts"], fold["test_start_ts"])

    def test_selection_prefers_expectancy_among_qualified_rules(self):
        rows = [
            {"rule": "composite", "trades": 20, "expectancy_pct": 0.5, "profit_factor": 1.3},
            {"rule": "trend_flip", "trades": 8, "expectancy_pct": 2.0, "profit_factor": 1.4},
            {"rule": "momentum", "trades": 2, "expectancy_pct": 9.0, "profit_factor": 9.0},
            {"rule": "pullback", "trades": 10, "expectancy_pct": -1.0, "profit_factor": 0.8},
        ]
        pick = rulebook.select(rows)
        self.assertEqual(pick["rule"], "trend_flip")
        self.assertTrue(pick["qualified"])

    def test_search_resolves_to_the_newest_fold_pick_and_refuses_without_one(self):
        completed = {
            "gate": {"fold_results": [{"selected_rule": "trend_flip"}, {"selected_rule": "momentum"}]}
        }
        self.assertEqual(rulebook.resolve("search", completed), ("momentum", None))
        rule, note = rulebook.resolve("search", None)
        self.assertIsNone(rule)
        self.assertIn("no completed rule search", note)
        self.assertEqual(rulebook.resolve("composite", None), ("composite", None))

    def test_selection_falls_back_when_no_rule_qualifies(self):
        pick = rulebook.select(
            [{"rule": "trend_flip", "trades": 2, "expectancy_pct": 5.0, "profit_factor": 2.0}]
        )
        self.assertEqual(pick["rule"], "trend_flip")
        self.assertFalse(pick["qualified"])
        self.assertIn("in-sample", pick["reason"])


class TradingApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.container = build_container(
            Settings(
                data_dir=Path(self.tmp.name),
                db_filename="trading.db",
                jupiter_api_key="test-jupiter-key",
            )
        )
        self.router = self.container.router

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, method, path, body=None, query=None):
        raw = json.dumps(body or {}).encode("utf-8") if body is not None else b""
        response = self.router.dispatch(
            Request(method=method, path=path, body=raw, query=query or {}, headers={})
        )
        return response.status, json.loads(response.body.decode("utf-8"))

    def test_status_and_sniper_page(self):
        status, payload = self.call("GET", "/api/trading/status")
        self.assertEqual(status, 200)
        self.assertEqual(payload["mode"], "paper")
        self.assertFalse(payload["armed"])
        self.assertTrue(payload["enabled"])
        page = self.router.dispatch(Request(method="GET", path="/sniper"))
        self.assertEqual(page.status, 200)
        self.assertIn(b"Sniper", page.body)
        self.assertIn("JTO", [row["symbol"] for row in payload["universe"]])
        self.assertIn("search", [row["id"] for row in payload["strategies"]])
        self.assertGreaterEqual(payload["universe"][0]["bars"], 0)

    def test_search_backtest_persists_a_per_fold_rule_selection(self):
        asset_id = self.container.repos.assets.ensure("SOL", "crypto", "Solana")
        self.container.repos.prices.upsert_bars(
            asset_id,
            [
                BarRecord(
                    ts=b["ts"], open=b["open"], high=b["high"], low=b["low"],
                    close=b["close"], volume=b["volume"], source="test"
                )
                for b in _cross_then_break()
            ],
        )
        status, run = self.call(
            "POST", "/api/trading/backtests", {"symbols": ["SOL"], "strategy": "search"}
        )
        self.assertEqual(status, 200)
        gate = run["gate"]
        self.assertEqual(gate["rule_selection"], "in_sample_per_fold")
        self.assertEqual(len(gate["fold_results"]), 5)
        self.assertEqual(
            [fold["selected_rule"] for fold in gate["fold_results"]], gate["selected_rules"]
        )
        status, stored = self.call("GET", "/api/trading/backtests/{}".format(run["id"]))
        self.assertEqual(status, 200)
        self.assertEqual(stored["strategy"], "search")
        self.assertEqual(
            stored["gate"]["fold_results"][-1]["selected_rule"], gate["selected_rules"][-1]
        )

    def test_scan_refuses_rule_search_without_a_completed_selection(self):
        self.container.trading.configure({"strategy": "search"})
        status, payload = self.call("POST", "/api/trading/scan", body={})
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "skipped")
        self.assertIn("no completed rule search", payload["message"])

    def test_unknown_strategy_is_refused(self):
        status, payload = self.call(
            "POST", "/api/trading/backtests", {"symbols": ["SOL"], "strategy": "oracle"}
        )
        self.assertEqual(status, 400)
        self.assertIn("strategy must be one of", payload["error"]["message"])

    def test_live_cannot_be_configured_or_armed_while_blocked(self):
        from marketpulse.trading.service import TradingError

        with self.assertRaises(TradingError):
            self.container.trading.configure({"mode": "live"})
        with self.assertRaises(TradingError):
            self.container.trading.arm("ARM LIVE")
        self.assertEqual(self.container.repos.trading.state()["mode"], "paper")
        self.assertFalse(self.container.repos.trading.state()["armed"])

    def test_kill_switch_latch_blocks_arm_and_clears_without_arming(self):
        self._seed_wallet()
        self._seed_backtest(passed=True)
        self._seed_paper_trades(20, exit_price=110.0)
        self.container.repos.trading.update_state(kill_reason="operator kill switch")

        gate = self.container.trading.live_gate()
        self.assertFalse(gate["passed"])
        self.assertTrue(any("kill switch" in reason for reason in gate["reasons"]))
        kill_check = next(item for item in gate["checks"] if item["name"] == "kill_switch")
        self.assertFalse(kill_check["passed"])
        self.assertIn("engaged", kill_check["detail"])
        self.assertNotIn("clear", kill_check["detail"])

        status, payload = self.call(
            "POST", "/api/trading/bot", body={"action": "arm", "confirm": "ARM LIVE"}
        )
        self.assertEqual(status, 400)
        self.assertIn("kill switch", payload["error"]["message"])
        self.assertTrue(any("kill switch" in reason for reason in self._gate_event("arm")["context"]["reasons"]))
        state = self.container.repos.trading.state()
        self.assertEqual(state["mode"], "paper")
        self.assertFalse(state["armed"])

        status, cleared = self.call("POST", "/api/trading/bot", body={"action": "clear_kill"})
        self.assertEqual(status, 200)
        self.assertIsNone(cleared["kill_reason"])
        state = self.container.repos.trading.state()
        self.assertEqual(state["mode"], "paper")
        self.assertFalse(state["armed"])
        cleared_gate = self.container.trading.live_gate()
        self.assertTrue(cleared_gate["passed"])
        clear_check = next(item for item in cleared_gate["checks"] if item["name"] == "kill_switch")
        self.assertTrue(clear_check["passed"])
        self.assertIn("clear", clear_check["detail"])
        self.assertNotIn("engaged", clear_check["detail"])
        self.assertEqual(
            [order for order in self.container.repos.trading.orders(limit=50) if order["mode"] == "live"],
            [],
        )

    def test_gate_check_details_describe_the_failed_state(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        container = build_container(
            Settings(data_dir=Path(tmp.name), db_filename="gate.db", jupiter_api_key="")
        )
        checks = {item["name"]: item for item in container.trading.live_gate()["checks"]}

        self.assertFalse(checks["jupiter_key"]["passed"])
        self.assertIn("not set", checks["jupiter_key"]["detail"])
        self.assertFalse(checks["bot_wallet"]["passed"])
        self.assertIn("not been created", checks["bot_wallet"]["detail"])
        self.assertFalse(checks["backtest"]["passed"])
        self.assertIn("no completed backtest", checks["backtest"]["detail"])

    def test_clear_kill_does_not_bypass_remaining_gate_blockers(self):
        self._seed_wallet()
        self._seed_backtest(passed=True)
        self.container.repos.trading.update_state(kill_reason="operator kill switch")

        status, cleared = self.call("POST", "/api/trading/bot", body={"action": "clear_kill"})
        self.assertEqual(status, 200)
        self.assertIsNone(cleared["kill_reason"])
        gate = self.container.trading.live_gate()
        self.assertFalse(gate["passed"])
        self.assertTrue(any("paper evidence" in reason for reason in gate["reasons"]))

        status, payload = self.call(
            "POST", "/api/trading/bot", body={"action": "arm", "confirm": "ARM LIVE"}
        )
        self.assertEqual(status, 400)
        self.assertIn("paper evidence", payload["error"]["message"])
        self.assertFalse(self.container.repos.trading.state()["armed"])
        self.assertEqual(self.container.repos.trading.orders(limit=10), [])

    def test_live_scan_is_refused_while_kill_switch_is_engaged(self):
        self.container.repos.trading.update_state(
            mode="live", armed=1, kill_reason="operator kill switch"
        )

        status, payload = self.call("POST", "/api/trading/scan", body={})

        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("kill switch", payload["message"])
        self.assertEqual(payload["signals"], [])
        self.assertTrue(
            any(
                "kill switch" in reason
                for reason in self._gate_event("scan")["context"]["reasons"]
            )
        )
        self.assertEqual(self.container.repos.trading.orders(limit=10), [])

    def test_a_second_scan_does_not_duplicate_the_same_bar_signal(self):
        asset_id = self.container.repos.assets.ensure("SOL", "crypto", "Solana")
        from marketpulse.domain import BarRecord

        self.container.repos.prices.upsert_bars(
            asset_id,
            [
                BarRecord(
                    ts=b["ts"], open=b["open"], high=b["high"], low=b["low"],
                    close=b["close"], volume=b["volume"], source="test"
                )
                for b in _breakout_only()
            ],
        )
        status, first = self.call("POST", "/api/trading/scan", body={"execute_paper": False})
        self.assertEqual(status, 200)
        self.assertEqual(len([s for s in first["signals"] if s["symbol"] == "SOL"]), 1)
        status, second = self.call("POST", "/api/trading/scan", body={"execute_paper": False})
        self.assertEqual(status, 200)
        self.assertEqual([s for s in second["signals"] if s["symbol"] == "SOL"], [])
        stored = [s for s in self.container.repos.trading.latest_signals(50) if s["symbol"] == "SOL"]
        self.assertEqual(len(stored), 1)
        self.assertTrue(any("already recorded" in item["reason"] for item in second["skipped"]))

    def test_automatic_paper_entry_requires_a_passed_preflight(self):
        self._store_bars("SOL", _breakout_only())
        self.container.trading.history.refresh_quotes = lambda *a, **k: {
            "updated": [], "source": "test"
        }

        status, payload = self.call(
            "POST", "/api/trading/scan", body={"execute_paper": True}
        )

        self.assertEqual(status, 200)
        outcomes = [item for item in payload["outcomes"] if item["symbol"] == "SOL"]
        self.assertEqual(len(outcomes), 1)
        outcome = outcomes[0]
        self.assertEqual(outcome["outcome"], "signal")
        self.assertEqual(outcome["execution"], "blocked")
        self.assertFalse(outcome["preflight"]["passed"])
        self.assertIn("backtest", outcome["preflight"]["reason"])
        self.assertEqual(self.container.repos.trading.positions("paper"), [])
        event = next(
            item for item in self.container.repos.trading.events(limit=20)
            if item["kind"] == "preflight"
        )
        self.assertIn("Automatic entry blocked", event["message"])

    def test_automatic_paper_entry_fills_after_a_passing_preflight(self):
        self._store_bars("BTC", _trend_bars(200))
        self._store_bars("SOL", _breakout_only())
        self.container.trading.history.refresh_quotes = lambda *a, **k: {
            "updated": [], "source": "test"
        }
        run_id = self.container.repos.trading.create_backtest(
            {"strategy": "composite", "params": {}, "universe": ["SOL"]}
        )
        self.container.repos.trading.complete_backtest(
            run_id,
            metrics={
                "trades": 50,
                "expectancy_pct": 0.4,
                "profit_factor": 1.4,
                "max_drawdown_pct": 8.0,
                "concentration": 0.2,
            },
            equity=[],
            trades=[],
            gate={
                "passed": True,
                "method": "walk_forward",
                "folds": 5,
                "fold_results": [{"fold": index} for index in range(1, 6)],
                "selected_rules": ["composite"],
            },
        )

        status, payload = self.call(
            "POST", "/api/trading/scan", body={"execute_paper": True}
        )

        self.assertEqual(status, 200)
        outcomes = [item for item in payload["outcomes"] if item["symbol"] == "SOL"]
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0]["execution"], "paper_open")
        self.assertTrue(outcomes[0]["preflight"]["passed"])
        self.assertEqual(len(self.container.repos.trading.positions("paper")), 1)

    def test_manual_paper_close_is_excluded_from_promotion_evidence(self):
        asset_id = self.container.repos.assets.ensure("SOL", "crypto", "Solana")
        signal_id = self.container.repos.trading.insert_signal(
            {
                "asset_id": asset_id,
                "symbol": "SOL",
                "strategy": "composite",
                "entry": 100,
                "stop": 95,
                "target": 120,
                "rr": 2,
                "size_usd": 50,
                "status": "new",
            }
        )
        result = self.container.trading.execute_signal(signal_id)
        self.assertGreater(result["position_id"], 0)
        self.assertEqual(self.container.repos.trading.signal(signal_id)["status"], "paper_open")
        self.container.trading.close_position(result["position_id"])
        self.assertEqual(self.container.repos.trading.signal(signal_id)["status"], "closed")
        paper = self.container.trading.live_gate()["paper"]
        self.assertEqual(paper["trades"], 0)
        self.assertEqual(paper["excluded_manual"], 1)

    def test_a_rule_exit_counts_as_paper_evidence(self):
        asset_id = self.container.repos.assets.ensure("SOL", "crypto", "Solana")
        signal_id = self.container.repos.trading.insert_signal(
            {
                "asset_id": asset_id,
                "symbol": "SOL",
                "strategy": "composite",
                "entry": 100,
                "stop": 95,
                "target": 120,
                "rr": 2,
                "size_usd": 50,
                "status": "new",
            }
        )
        result = self.container.trading.execute_signal(signal_id)
        position = self.container.repos.trading.position(result["position_id"])
        PaperBroker(self.container.repos).sell(position, 120.0, "target")
        paper = self.container.trading.live_gate()["paper"]
        self.assertEqual(paper["trades"], 1)
        self.assertGreater(paper["expectancy_pct"], 0)
        self.assertEqual(paper["excluded_manual"], 0)

    def test_scheduler_tick_records_a_scan_and_guard(self):
        result = self.container.trading.tick(force=True)
        self.assertTrue(result["scanned"])
        state = self.container.repos.trading.state()
        self.assertIsNotNone(state["last_scan_at"])
        self.assertIsNotNone(state["last_guard_at"])

    def test_token_preflight_route_returns_verification_and_records_refusals(self):
        class PassingVerifier:
            def verify(self, symbol, mint):
                return {"verified": True, "symbol": symbol, "mint": mint, "checks": []}

        self.container.trading.verifier = PassingVerifier()
        status, payload = self.call("GET", "/api/trading/token", query={"symbol": ["JUP"]})
        self.assertEqual(status, 200)
        self.assertTrue(payload["verified"])

        class RejectingVerifier:
            def verify(self, symbol, mint):
                raise TokenRejected(["liquidity below minimum"])

        self.container.trading.verifier = RejectingVerifier()
        status, payload = self.call("GET", "/api/trading/token", query={"symbol": ["JUP"]})
        self.assertEqual(status, 400)
        self.assertIn("liquidity below minimum", payload["error"]["message"])
        event = next(e for e in self.container.repos.trading.events(limit=20) if e["kind"] == "verification")
        self.assertIn("liquidity below minimum", event["message"])

    def test_wallet_endpoint_never_returns_a_secret(self):
        status, payload = self.call("GET", "/api/trading/wallet")
        self.assertEqual(status, 200)
        self.assertIsNone(payload["bot"])
        self.assertNotIn("secret", json.dumps(payload).lower())

    def test_scan_and_backtest_with_stored_bars(self):
        asset_id = self.container.repos.assets.ensure("SOL", "crypto", "Solana")
        from marketpulse.domain import BarRecord

        def store(items):
            self.container.repos.prices.upsert_bars(
                asset_id,
                [
                    BarRecord(
                        ts=b["ts"], open=b["open"], high=b["high"], low=b["low"],
                        close=b["close"], volume=b["volume"], source="test"
                    )
                    for b in items
                ],
            )

        store(_breakout_only())
        status, scan = self.call("POST", "/api/trading/scan", body={"execute_paper": False})
        self.assertEqual(status, 200)
        self.assertTrue(any(s["symbol"] == "SOL" for s in scan["signals"]))
        sol_outcome = next(o for o in scan["outcomes"] if o["symbol"] == "SOL")
        self.assertEqual(sol_outcome["outcome"], "signal")
        self.assertGreater(sol_outcome["bars"], 0)
        status, desk = self.call("GET", "/api/trading/status")
        self.assertEqual(status, 200)
        stored_scan = desk["last_scan"]
        self.assertEqual(stored_scan["rule"], "composite")
        self.assertEqual(
            next(o for o in stored_scan["results"] if o["symbol"] == "SOL")["outcome"],
            "signal",
        )
        store(_breakout_bars())
        status, run = self.call(
            "POST",
            "/api/trading/backtests",
            body={"symbols": ["SOL"], "initial_cash": 10000, "fee_bps": 10, "slippage_bps": 50},
        )
        self.assertEqual(status, 200)
        self.assertGreater(run["metrics"]["trades"], 0)
        self.assertIn("gate", run)
        self.assertEqual(run["gate"]["method"], "walk_forward")
        self.assertEqual(len(run["gate"]["fold_results"]), 5)
        self.assertEqual(run["metrics"]["folds"], 5)
        status, stored = self.call("GET", "/api/trading/backtests/{}".format(run["id"]))
        self.assertEqual(status, 200)
        self.assertEqual(stored["gate"]["fold_results"], run["gate"]["fold_results"])
        self.assertEqual(stored["metrics"]["trades"], run["metrics"]["trades"])
        self.assertEqual(stored["bar_count"], run["bar_count"])
        self.assertEqual(stored["start_ts"], run["start_ts"])
        self.assertEqual(stored["end_ts"], run["end_ts"])

    def _store_bars(self, symbol, bars):
        asset_id = self.container.repos.assets.ensure(symbol, "crypto", symbol)
        self.container.repos.prices.upsert_bars(
            asset_id,
            [
                BarRecord(
                    ts=b["ts"], open=b["open"], high=b["high"], low=b["low"],
                    close=b["close"], volume=b["volume"], source="test"
                )
                for b in bars
            ],
        )
        return asset_id

    def test_scan_reads_the_stored_regime_without_refreshing_it(self):
        btc = _trend_bars(200)
        btc_id = self._store_bars("BTC", btc)
        self._store_bars("SOL", _trend_bars(300))
        self.container.trading.configure({"strategy": "momentum_wide"})

        def must_not_refresh(*args, **kwargs):
            raise AssertionError("a scan must not refresh the regime feed")

        self.container.trading.history.refresh_regime = must_not_refresh
        self.container.trading.history.refresh_quotes = lambda *a, **k: {
            "updated": [], "source": "test"
        }
        status, payload = self.call("POST", "/api/trading/scan", body={"execute_paper": False})

        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["regime"]["source"], "BTC")
        self.assertEqual(payload["regime"]["as_of"], btc[-1]["ts"])
        self.assertEqual(payload["regime"]["bars"], 200)
        self.assertEqual(self.container.repos.prices.bar_count(btc_id), 200)

    def test_scan_stands_down_when_the_stored_regime_is_below_min_bars(self):
        below = _trend_bars(regime_engine.MIN_BARS - 1)
        self._store_bars("BTC", below)
        self._store_bars("SOL", below)
        self._store_bars("RAY", _trend_bars(300))
        self.container.trading.configure({"strategy": "momentum_wide"})
        self.container.trading.history.refresh_regime = lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("a scan must not refresh the regime feed")
        )
        self.container.trading.history.refresh_quotes = lambda *a, **k: {
            "updated": [], "source": "test"
        }

        status, payload = self.call("POST", "/api/trading/scan", body={"execute_paper": False})

        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "ok")
        self.assertFalse(payload["regime"]["available"])
        self.assertTrue(payload["regime"]["risk_off"])
        self.assertEqual(payload["regime"]["bars"], 0)
        self.assertTrue(all(item["outcome"] == "skipped" for item in payload["outcomes"]))

    def test_live_broker_signs_and_records_a_fill_without_network(self):
        from marketpulse.trading.execution import JupiterBroker

        asset_id = self.container.repos.assets.ensure("SOL", "crypto", "Solana")
        signal = {
            "id": None,
            "symbol": "SOL",
            "asset_id": asset_id,
            "stop": 90.0,
            "target": 120.0,
        }
        address = "4Nd1mBQtrMJVYVfKf2PJy9NZUZdTAsp7D4xWLs4gDB4T"

        class FakeJupiter:
            configured = True

            def order(self, **kwargs):
                assert kwargs["taker"] == address
                return {
                    "transaction": "unsigned-base64",
                    "requestId": "req-1",
                    "outAmount": "1000000000",
                    "otherAmountThreshold": "995000000",
                    "priceImpact": 0.01,
                    "slippageBps": 50,
                }

            def execute(self, **kwargs):
                assert kwargs == {"signed_transaction": "signed-base64", "request_id": "req-1"}
                return {"status": "Success", "signature": "sig-1", "totalOutputAmount": "1000000000"}

        class FakeWallet:
            def bot(self):
                return {"address": address}

            def sign_transaction(self, transaction):
                assert transaction == "unsigned-base64"
                return {"signedTransaction": "signed-base64", "address": address}

        class FakeVerifier:
            def verify(self, symbol, mint):
                return {"verified": True}

        broker = JupiterBroker(
            self.container.settings,
            self.container.repos,
            FakeJupiter(),
            FakeWallet(),
            object(),
            verifier=FakeVerifier(),
        )
        result = broker.buy(signal, 100.0, 50)
        self.assertEqual(result["signature"], "sig-1")
        self.assertEqual(result["quantity"], 1.0)
        positions = self.container.repos.trading.positions("live", "open")
        self.assertEqual(len(positions), 1)
        self.assertEqual(positions[0]["symbol"], "SOL")
        self.assertEqual(self.container.repos.trading.orders(limit=10)[0]["status"], "confirmed")

    def test_live_broker_blocks_token_verification_before_quote(self):
        from marketpulse.trading.execution import JupiterBroker, LiveUnavailable

        self._seed_wallet()
        signal = {"id": None, "symbol": "jitosol", "asset_id": 1, "stop": 0.2, "target": 0.4}

        class RejectingVerifier:
            def verify(self, symbol, mint):
                assert symbol == "JitoSOL", symbol
                raise TokenRejected(["freeze authority is enabled"])

        class NeverQuoted:
            configured = True

            def order(self, **kwargs):
                raise AssertionError("a rejected token must not be quoted")

        class Wallet:
            def bot(self):
                return {"address": "4Nd1mBQtrMJVYVfKf2PJy9NZUZdTAsp7D4xWLs4gDB4T"}

            def sign_transaction(self, transaction):
                raise AssertionError("a rejected token must not be signed")

        broker = JupiterBroker(
            self.container.settings, self.container.repos, NeverQuoted(), Wallet(), object(),
            verifier=RejectingVerifier(),
        )
        with self.assertRaises(LiveUnavailable):
            broker.buy(signal, 50.0, 50)
        event = next(e for e in self.container.repos.trading.events(limit=20) if e["kind"] == "verification")
        self.assertEqual(event["context"]["action"], "buy")
        self.assertEqual(event["context"]["symbol"], "JitoSOL")
        self.assertIn("freeze authority", event["message"])
        self.assertEqual(self.container.repos.trading.orders(limit=10), [])

    def test_live_broker_verifies_before_a_sell_is_quoted(self):
        from marketpulse.trading.execution import JupiterBroker, LiveUnavailable

        self._seed_wallet()
        position = {"id": 1, "symbol": "SOL", "asset_id": 1, "quantity": 0.5, "avg_entry": 100.0}

        class RejectingVerifier:
            def verify(self, symbol, mint):
                raise TokenRejected(["liquidity is unavailable from Jupiter"])

        class NeverQuoted:
            configured = True

            def order(self, **kwargs):
                raise AssertionError("a rejected token must not be quoted")

        class Wallet:
            def bot(self):
                return {"address": "4Nd1mBQtrMJVYVfKf2PJy9NZUZdTAsp7D4xWLs4gDB4T"}

            def sign_transaction(self, transaction):
                raise AssertionError("a rejected token must not be signed")

        broker = JupiterBroker(
            self.container.settings, self.container.repos, NeverQuoted(), Wallet(), object(),
            verifier=RejectingVerifier(),
        )
        with self.assertRaises(LiveUnavailable):
            broker.sell(position, "stop", 50)
        event = next(e for e in self.container.repos.trading.events(limit=20) if e["kind"] == "verification")
        self.assertEqual(event["context"]["action"], "sell")
        self.assertIn("liquidity is unavailable", event["message"])
        self.assertEqual(self.container.repos.trading.orders(limit=10), [])

    def test_live_broker_blocks_high_price_impact_before_signing(self):
        from marketpulse.trading.execution import JupiterBroker, LiveUnavailable

        self._seed_wallet()
        asset_id = self.container.repos.assets.ensure("JUP", "crypto", "Jupiter")
        signal = {"id": None, "symbol": "JUP", "asset_id": asset_id, "stop": 0.2, "target": 0.4}

        class Verifier:
            def verify(self, symbol, mint):
                return {"verified": True}

        class HighImpactJupiter:
            configured = True

            def order(self, **kwargs):
                return {
                    "transaction": "unsigned",
                    "requestId": "req-impact",
                    "outAmount": "1000000000",
                    "otherAmountThreshold": "995000000",
                    "priceImpact": 1.5,
                    "slippageBps": 50,
                }

            def execute(self, **kwargs):
                raise AssertionError("must not execute")

        class Wallet:
            def bot(self):
                return {"address": "4Nd1mBQtrMJVYVfKf2PJy9NZUZdTAsp7D4xWLs4gDB4T"}

            def sign_transaction(self, transaction):
                raise AssertionError("must not sign a high-impact quote")

        broker = JupiterBroker(
            self.container.settings, self.container.repos, HighImpactJupiter(), Wallet(), object(),
            verifier=Verifier(),
        )
        with self.assertRaises(LiveUnavailable):
            broker.buy(signal, 50.0, 50)
        order = self.container.repos.trading.orders(limit=10)[0]
        self.assertEqual(order["status"], "failed")
        event = next(e for e in self.container.repos.trading.events(limit=20) if e["kind"] == "order")
        self.assertIn("price impact", event["message"])

    def test_live_broker_blocks_slippage_above_the_hard_cap(self):
        from marketpulse.trading.execution import JupiterBroker, LiveUnavailable

        self._seed_wallet()
        signal = {"id": None, "symbol": "JUP", "asset_id": 1, "stop": 0.2, "target": 0.4}

        class NeverQuoted:
            configured = True

            def order(self, **kwargs):
                raise AssertionError("bad slippage must not be quoted")

        class Wallet:
            def bot(self):
                return {"address": "4Nd1mBQtrMJVYVfKf2PJy9NZUZdTAsp7D4xWLs4gDB4T"}

        broker = JupiterBroker(
            self.container.settings, self.container.repos, NeverQuoted(), Wallet(), object(),
            verifier=object(),
        )
        with self.assertRaises(LiveUnavailable):
            broker.buy(signal, 50.0, 500)
        event = next(e for e in self.container.repos.trading.events(limit=20) if e["kind"] == "risk")
        self.assertIn("slippage", event["message"])
        self.assertEqual(self.container.repos.trading.orders(limit=10), [])

    def test_paper_fill_and_reset(self):
        asset_id = self.container.repos.assets.ensure("SOL", "crypto", "Solana")
        signal_id = self.container.repos.trading.insert_signal(
            {
                "asset_id": asset_id,
                "symbol": "SOL",
                "strategy": "breakout",
                "entry": 100,
                "stop": 95,
                "target": 110,
                "rr": 2,
                "size_usd": 50,
                "confidence": 0.6,
                "status": "new",
            }
        )
        signal = self.container.repos.trading.signal(signal_id)
        broker = PaperBroker(self.container.repos)
        result = broker.buy(signal, 100, 50)
        self.assertGreater(result["position_id"], 0)
        portfolio = self.container.trading.portfolio("paper")
        self.assertLess(portfolio["cash"], 10000)
        self.assertEqual(portfolio["open_positions"], 1)
        closed = broker.sell(self.container.repos.trading.position(result["position_id"]), 110, "manual")
        self.assertGreater(closed["pnl"], 0)
        self.assertEqual(self.container.trading.portfolio("paper")["open_positions"], 0)
        self.container.trading.reset_paper()
        self.assertEqual(self.container.trading.portfolio("paper")["cash"], 10000)

    def test_arm_is_refused_without_live_preconditions(self):
        status, payload = self.call(
            "POST", "/api/trading/bot", body={"action": "arm", "confirm": "ARM LIVE"}
        )
        self.assertEqual(status, 400)
        self.assertIn("bot wallet", payload["error"]["message"])
        event = self._gate_event("arm")
        self.assertIn("bot wallet", event["message"])

    # -- promotion evidence ------------------------------------------------
    def _seed_wallet(self):
        self.container.repos.trading.upsert_wallet(
            kind="bot",
            address="4Nd1mBQtrMJVYVfKf2PJy9NZUZdTAsp7D4xWLs4gDB4T",
        )

    def _seed_backtest(self, *, passed=True):
        run_id = self.container.repos.trading.create_backtest(
            {"strategy": "composite", "params": {}, "universe": ["SOL"]}
        )
        self.container.repos.trading.complete_backtest(
            run_id,
            metrics={
                "trades": 100,
                "max_drawdown_pct": 5.0,
                "expectancy_pct": 0.5 if passed else -0.5,
            },
            equity=[],
            trades=[],
            gate={
                "passed": passed,
                "checks": [
                    {"name": "oos_trades", "passed": passed, "detail": "50 / 40 required"},
                    {"name": "oos_expectancy", "passed": passed, "detail": "0.50% per trade"},
                ],
            },
        )
        return run_id

    def _seed_paper_trades(
        self,
        count=20,
        exit_price=110.0,
        symbol="SOL",
        strategy="composite",
        close_reason="test",
    ):
        asset_id = self.container.repos.assets.ensure(symbol, "crypto", symbol)
        broker = PaperBroker(self.container.repos)
        for index in range(count):
            signal_id = self.container.repos.trading.insert_signal(
                {
                    "asset_id": asset_id,
                    "symbol": symbol,
                    "strategy": strategy,
                    "entry": 100,
                    "stop": 95,
                    "target": 120,
                    "rr": 2,
                    "size_usd": 50,
                    "confidence": 0.6,
                    "status": "new",
                }
            )
            signal = self.container.repos.trading.signal(signal_id)
            result = broker.buy(signal, 100.0, 50.0)
            broker.sell(
                self.container.repos.trading.position(result["position_id"]),
                exit_price,
                close_reason,
            )

    def _gate_event(self, action):
        events = self.container.repos.trading.events(limit=20)
        event = next(
            (item for item in events if item["kind"] == "gate" and item["context"].get("action") == action),
            None,
        )
        self.assertIsNotNone(event)
        return event

    def test_arm_refuses_a_passing_backtest_without_paper_evidence(self):
        self._seed_wallet()
        self._seed_backtest(passed=True)
        status, payload = self.call(
            "POST", "/api/trading/bot", body={"action": "arm", "confirm": "ARM LIVE"}
        )
        self.assertEqual(status, 400)
        self.assertIn("paper evidence", payload["error"]["message"])
        event = self._gate_event("arm")
        self.assertFalse(event["context"]["passed"])
        self.assertTrue(any("paper evidence" in reason for reason in event["context"]["reasons"]))
        self.assertEqual(self.container.repos.trading.state()["mode"], "paper")

    def test_paper_evidence_is_rule_bound_and_excludes_manual_and_research_trades(self):
        self._seed_wallet()
        self._seed_backtest(passed=True)
        self._seed_paper_trades(20, exit_price=110.0)
        self._seed_paper_trades(1, exit_price=90.0, close_reason="manual")
        self._seed_paper_trades(1, exit_price=110.0, symbol="JitoSOL")
        self._seed_paper_trades(1, exit_price=110.0, strategy="breakout")

        gate = self.container.trading.live_gate()
        paper = gate["paper"]
        self.assertTrue(gate["passed"])
        self.assertEqual(paper["trades"], 20)
        self.assertEqual(paper["rule"], "composite")
        self.assertEqual(paper["excluded_manual"], 1)
        self.assertEqual(paper["excluded_research"], 1)
        self.assertIn("live-eligible", paper["basis"])
        self.assertNotIn("JitoSOL", paper["live_symbols"])

    def test_gate_event_snapshots_the_evidence_basis(self):
        self._seed_wallet()
        self._seed_backtest(passed=True)
        self._seed_paper_trades(1, exit_price=90.0, close_reason="manual")
        status, payload = self.call(
            "POST", "/api/trading/bot", body={"action": "arm", "confirm": "ARM LIVE"}
        )
        self.assertEqual(status, 400)
        self.assertIn("paper evidence", payload["error"]["message"])
        event = self._gate_event("arm")
        basis = event["context"]["evidence_basis"]
        self.assertEqual(basis["paper_rule"], "composite")
        self.assertEqual(basis["paper_excluded_manual"], 1)
        self.assertNotIn("JitoSOL", basis["paper_symbols"])
        self.assertEqual(event["context"]["paper"]["trades"], 0)

    def test_arm_passes_with_a_fresh_backtest_and_positive_paper_track(self):
        self._seed_wallet()
        self._seed_backtest(passed=True)
        self._seed_paper_trades(20, exit_price=110.0)
        self.assertTrue(self.container.trading.live_gate()["passed"])
        status, payload = self.call(
            "POST", "/api/trading/bot", body={"action": "arm", "confirm": "ARM LIVE"}
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["armed"])
        self.assertEqual(payload["mode"], "live")
        self.assertTrue(self._gate_event("arm")["context"]["passed"])

    def test_live_execute_is_refused_and_audited_without_paper_evidence(self):
        self._seed_wallet()
        self._seed_backtest(passed=True)
        asset_id = self.container.repos.assets.ensure("SOL", "crypto", "Solana")
        signal_id = self.container.repos.trading.insert_signal(
            {
                "asset_id": asset_id,
                "symbol": "SOL",
                "strategy": "breakout",
                "entry": 100,
                "stop": 95,
                "target": 120,
                "rr": 2,
                "size_usd": 50,
                "status": "new",
            }
        )
        self.container.repos.trading.update_state(mode="live", armed=1)
        status, payload = self.call("POST", "/api/trading/execute/{}".format(signal_id))
        self.assertEqual(status, 400)
        self.assertIn("paper evidence", payload["error"]["message"])
        event = self._gate_event("execute signal {}".format(signal_id))
        self.assertIn("paper evidence", event["message"])
        self.assertEqual(self.container.repos.trading.orders(limit=10), [])

    def test_live_execute_passes_with_full_evidence(self):
        self._seed_wallet()
        self._seed_backtest(passed=True)
        self._seed_paper_trades(20, exit_price=110.0)
        asset_id = self.container.repos.assets.ensure("SOL", "crypto", "Solana")
        signal_id = self.container.repos.trading.insert_signal(
            {
                "asset_id": asset_id,
                "symbol": "SOL",
                "strategy": "breakout",
                "entry": 100,
                "stop": 95,
                "target": 120,
                "rr": 2,
                "size_usd": 50,
                "status": "new",
            }
        )
        self.container.repos.trading.update_state(mode="live", armed=1)

        class FakeLive:
            def buy(self, signal, size_usd, slippage_bps, **kwargs):
                assert signal["id"] == signal_id
                assert size_usd == 50
                return {"order_id": 99, "position_id": 99, "signature": "fake-sig"}

        self.container.trading.live = FakeLive()
        status, payload = self.call("POST", "/api/trading/execute/{}".format(signal_id))
        self.assertEqual(status, 200)
        self.assertEqual(payload["signature"], "fake-sig")
        self.assertEqual(
            self.container.repos.trading.signal(signal_id)["status"], "live_open"
        )
        self.assertTrue(self._gate_event("execute signal {}".format(signal_id))["context"]["passed"])

    def test_live_execute_caps_a_paper_sized_signal(self):
        self._seed_wallet()
        self._seed_backtest(passed=True)
        self._seed_paper_trades(20, exit_price=110.0)
        asset_id = self.container.repos.assets.ensure("SOL", "crypto", "Solana")
        signal_id = self.container.repos.trading.insert_signal(
            {
                "asset_id": asset_id,
                "symbol": "SOL",
                "strategy": "breakout",
                "entry": 100,
                "stop": 80,
                "target": 150,
                "rr": 2.5,
                "size_usd": 250,
                "status": "new",
            }
        )
        self.container.repos.trading.update_state(mode="live", armed=1)
        sizes = []

        class FakeLive:
            def buy(self, signal, size_usd, slippage_bps, **kwargs):
                sizes.append(size_usd)
                return {"order_id": 1, "position_id": 1, "signature": "capped-sig"}

        self.container.trading.live = FakeLive()
        status, payload = self.call("POST", "/api/trading/execute/{}".format(signal_id))
        self.assertEqual(status, 200)
        self.assertEqual(payload["signature"], "capped-sig")
        self.assertEqual(sizes, [100.0])

    def test_live_scan_and_guard_refuse_without_paper_evidence(self):
        asset_id = self.container.repos.assets.ensure("SOL", "crypto", "Solana")
        from marketpulse.domain import BarRecord

        self.container.repos.prices.upsert_bars(
            asset_id,
            [
                BarRecord(
                    ts=bar["ts"], open=bar["open"], high=bar["high"], low=bar["low"],
                    close=bar["close"], volume=bar["volume"], source="test"
                )
                for bar in _breakout_only()
            ],
        )
        self.container.repos.trading.update_state(mode="live", armed=1)
        status, scan = self.call("POST", "/api/trading/scan", body={})
        self.assertEqual(status, 200)
        self.assertTrue(all(signal["status"] == "rejected" for signal in scan["signals"]))
        self._gate_event("scan")

        self.container.repos.trading.open_position_live(
            asset_id=asset_id,
            symbol="SOL",
            mint=None,
            quantity=0.5,
            price=100.0,
            stop=105.0,
            target=120.0,
            signal_id=None,
            fee_usd=0.0,
        )
        status, guard = self.call("POST", "/api/trading/guard")
        self.assertEqual(status, 200)
        self.assertEqual(guard["status"], "blocked")
        self.assertIn("paper evidence", guard["reason"])
        self._gate_event("guard")
        self.assertEqual(self.container.repos.trading.orders(limit=10), [])

    def test_a_newer_failed_backtest_invalidates_an_older_pass(self):
        self._seed_wallet()
        self._seed_backtest(passed=True)
        self._seed_paper_trades(20, exit_price=110.0)
        self.assertTrue(self.container.trading.live_gate()["passed"])

        self._seed_backtest(passed=False)
        gate = self.container.trading.live_gate()
        self.assertFalse(gate["passed"])
        self.assertTrue(any("walk-forward gate failed" in reason for reason in gate["reasons"]))

    def test_stale_or_negative_evidence_blocks_the_gate(self):
        self._seed_wallet()
        self._seed_backtest(passed=True)
        self._seed_paper_trades(20, exit_price=90.0)
        gate = self.container.trading.live_gate()
        self.assertFalse(gate["passed"])
        self.assertTrue(any("expectancy" in reason for reason in gate["reasons"]))

        self.container.db.execute(
            "UPDATE positions SET closed_at='2020-01-01T00:00:00Z' WHERE mode='paper'"
        )
        self.container.db.execute(
            "UPDATE backtest_runs SET finished_at='2020-01-01T00:00:00Z'"
        )
        gate = self.container.trading.live_gate()
        self.assertFalse(gate["passed"])
        self.assertTrue(any("stale" in reason for reason in gate["reasons"]))


if __name__ == "__main__":
    unittest.main()
