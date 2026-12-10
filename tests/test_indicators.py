"""Deterministic indicator behaviour, including the insufficient-data cases."""

import unittest

from marketpulse.analysis import indicators as ta


def bars_from_closes(closes, volumes=None):
    volumes = volumes or [1000.0] * len(closes)
    return [
        {"ts": 86400 * i, "close": float(c), "open": float(c), "high": float(c), "low": float(c), "volume": float(v)}
        for i, (c, v) in enumerate(zip(closes, volumes))
    ]


class MovingAverageTests(unittest.TestCase):
    def test_sma_uses_last_window(self):
        closes = [float(i) for i in range(1, 101)]
        self.assertAlmostEqual(ta.sma(closes, 20), 90.5)
        self.assertAlmostEqual(ta.sma(closes, 50), 75.5)
        self.assertIsNone(ta.sma(closes, 200))

    def test_ema_of_constant_series_is_the_constant(self):
        self.assertAlmostEqual(ta.ema([5.0] * 30, 12), 5.0)

    def test_rsi_bounds(self):
        rising = [float(i) for i in range(1, 40)]
        falling = [float(i) for i in range(40, 0, -1)]
        self.assertEqual(ta.rsi(rising, 14), 100.0)
        self.assertEqual(ta.rsi(falling, 14), 0.0)
        self.assertIsNone(ta.rsi([1.0, 2.0, 3.0], 14))

    def test_macd_requires_full_warmup(self):
        empty = ta.macd([float(i) for i in range(20)])
        self.assertIsNone(empty["macd"])
        full = ta.macd([float(i) for i in range(60)])
        self.assertIsNotNone(full["macd"])
        self.assertIsNotNone(full["signal"])
        self.assertAlmostEqual(full["histogram"], full["macd"] - full["signal"])

    def test_bollinger_percent_b(self):
        bands = ta.bollinger([10.0] * 20)
        self.assertIsNone(bands["percent_b"])  # zero variance: undefined, not 0.5
        varied = [10.0 + (i % 4) for i in range(25)]
        bands = ta.bollinger(varied)
        self.assertIsNotNone(bands["upper"])
        self.assertLessEqual(bands["lower"], bands["middle"])
        self.assertLessEqual(bands["middle"], bands["upper"])


class VolumeAndRiskTests(unittest.TestCase):
    def test_volume_zscore_excludes_the_current_bar(self):
        volumes = [100.0] * 20 + [400.0]
        z = ta.volume_zscore(volumes, 20)
        self.assertIsNone(z, "constant baseline has zero sigma, so z is undefined")
        volumes = [100.0, 110.0] * 10 + [400.0]
        z = ta.volume_zscore(volumes, 20)
        self.assertIsNotNone(z)
        self.assertGreater(z, 3.0)

    def test_max_drawdown(self):
        self.assertAlmostEqual(ta.max_drawdown([100.0, 120.0, 60.0], 90), -50.0)

    def test_annualized_volatility(self):
        flat = ta.annualized_volatility([100.0] * 40)
        self.assertEqual(flat, 0.0)
        self.assertIsNone(ta.annualized_volatility([100.0] * 10))


class ComputeTests(unittest.TestCase):
    def test_trend_classification_and_determinism(self):
        closes = [100.0 + i * 1.5 for i in range(120)]
        snapshot = ta.compute(bars_from_closes(closes))
        self.assertEqual(snapshot.trend, "up")
        self.assertEqual(snapshot.bars, 120)
        self.assertIsNotNone(snapshot.rsi14)
        self.assertGreater(snapshot.rsi14, 70)
        again = ta.compute(bars_from_closes(closes))
        self.assertEqual(snapshot.to_dict(), again.to_dict())

    def test_insufficient_history_is_reported_not_guessed(self):
        snapshot = ta.compute(bars_from_closes([100.0, 101.0, 102.0]))
        self.assertEqual(snapshot.trend, "insufficient_history")
        self.assertIsNone(snapshot.sma50)
        self.assertIsNone(snapshot.rsi14)
        self.assertIsNone(snapshot.volume_zscore)

    def test_crossover_detection(self):
        # Mild downtrend then a sharp rally: SMA20 crosses above SMA50 recently.
        closes = [200.0 - i * 0.2 for i in range(80)]
        for _ in range(6):
            closes.append(closes[-1] + 5.0)
        self.assertEqual(ta.sma_cross(closes, 20, 50, lookback=10), "bullish_cross")

        mirror = [100.0 + i * 0.2 for i in range(80)]
        for _ in range(6):
            mirror.append(mirror[-1] - 5.0)
        self.assertEqual(ta.sma_cross(mirror, 20, 50, lookback=10), "bearish_cross")

    def test_no_crossover_reported_when_none_happened(self):
        closes = [100.0 + i for i in range(90)]
        self.assertIsNone(ta.sma_cross(closes, 20, 50, lookback=10))


if __name__ == "__main__":
    unittest.main()
