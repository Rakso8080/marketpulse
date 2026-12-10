"""Deterministic technical indicators.

Every function here is pure: same bars in, same numbers out. No network, no
clock, no model. That is what makes the "verified fact" half of an analysis
trustworthy — and why an AI interpretation can never introduce a number of its
own.

Bars are dicts with at least ``ts`` and ``close``, ordered oldest -> newest.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Sequence

Number = Optional[float]


def _values(bars: Sequence[Dict[str, Any]], key: str = "close") -> List[float]:
    out: List[float] = []
    for bar in bars:
        value = bar.get(key)
        if value is None:
            continue
        try:
            out.append(float(value))
        except (TypeError, ValueError):
            continue
    return out


def _safe_div(numerator: Number, denominator: Number) -> Number:
    if numerator is None or denominator in (None, 0):
        return None
    return numerator / denominator


def mean(values: Sequence[float]) -> Number:
    return sum(values) / len(values) if values else None


def stdev(values: Sequence[float]) -> Number:
    if len(values) < 2:
        return None
    avg = sum(values) / len(values)
    variance = sum((v - avg) ** 2 for v in values) / len(values)  # population
    return math.sqrt(variance)


def sma(values: Sequence[float], window: int) -> Number:
    if window <= 0 or len(values) < window:
        return None
    return sum(values[-window:]) / window


def sma_series(values: Sequence[float], window: int) -> List[Number]:
    if len(values) < window:
        return []
    out: List[Number] = []
    running = sum(values[:window])
    out.append(running / window)
    for index in range(window, len(values)):
        running += values[index] - values[index - window]
        out.append(running / window)
    return out


def ema_series(values: Sequence[float], period: int) -> List[Number]:
    if period <= 0 or len(values) < period:
        return []
    multiplier = 2.0 / (period + 1.0)
    seed = sum(values[:period]) / period
    out: List[Number] = [None] * (period - 1) + [seed]
    current = seed
    for value in values[period:]:
        current = (value * multiplier) + (current * (1 - multiplier))
        out.append(current)
    return out


def ema(values: Sequence[float], period: int) -> Number:
    series = ema_series(values, period)
    return series[-1] if series else None


def rsi(values: Sequence[float], period: int = 14) -> Number:
    """Wilder's RSI. Needs ``period + 1`` closes."""
    if len(values) < period + 1:
        return None
    gains: List[float] = []
    losses: List[float] = []
    for index in range(1, len(values)):
        delta = values[index] - values[index - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for index in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[index]) / period
        avg_loss = (avg_loss * (period - 1) + losses[index]) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def macd(
    values: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> Dict[str, Number]:
    """MACD line, signal line and histogram, plus the prior histogram."""
    empty = {"macd": None, "signal": None, "histogram": None, "histogram_prev": None}
    if len(values) < slow + signal:
        return empty
    fast_series = ema_series(values, fast)
    slow_series = ema_series(values, slow)
    line: List[float] = []
    for i in range(slow - 1, len(values)):
        f = fast_series[i] if i < len(fast_series) else None
        s = slow_series[i] if i < len(slow_series) else None
        if f is None or s is None:
            continue
        line.append(f - s)
    if len(line) < signal:
        return empty
    signal_series = ema_series(line, signal)
    if not signal_series:
        return empty
    signal_value = signal_series[-1]
    macd_value = line[-1]
    previous = None
    if len(line) >= signal + 1 and len(signal_series) >= 2:
        prev_signal = signal_series[-2]
        if prev_signal is not None:
            previous = line[-2] - prev_signal
    return {
        "macd": macd_value,
        "signal": signal_value,
        "histogram": (macd_value - signal_value) if signal_value is not None else None,
        "histogram_prev": previous,
    }


def bollinger(values: Sequence[float], window: int = 20, deviations: float = 2.0) -> Dict[str, Number]:
    if len(values) < window:
        return {"upper": None, "middle": None, "lower": None, "percent_b": None, "bandwidth": None}
    sample = values[-window:]
    middle = sum(sample) / window
    sd = stdev(sample)
    if sd is None:
        return {"upper": None, "middle": middle, "lower": None, "percent_b": None, "bandwidth": None}
    upper = middle + deviations * sd
    lower = middle - deviations * sd
    close = values[-1]
    width = upper - lower
    return {
        "upper": upper,
        "middle": middle,
        "lower": lower,
        "percent_b": _safe_div(close - lower, width),
        "bandwidth": _safe_div(width, middle),
    }


def atr(bars: Sequence[Dict[str, Any]], period: int = 14) -> Number:
    if len(bars) < period + 1:
        return None
    true_ranges: List[float] = []
    for index in range(1, len(bars)):
        bar = bars[index]
        previous_close = bars[index - 1].get("close")
        high = bar.get("high")
        low = bar.get("low")
        close = bar.get("close")
        if close is None:
            continue
        if high is None or low is None:
            if previous_close is None:
                continue
            true_ranges.append(abs(float(close) - float(previous_close)))
            continue
        high = float(high)
        low = float(low)
        if previous_close is None:
            true_ranges.append(high - low)
            continue
        true_ranges.append(
            max(high - low, abs(high - float(previous_close)), abs(low - float(previous_close)))
        )
    if len(true_ranges) < period:
        return None
    value = sum(true_ranges[:period]) / period
    for tr in true_ranges[period:]:
        value = ((value * (period - 1)) + tr) / period
    return value


def volume_zscore(volumes: Sequence[float], window: int = 20) -> Number:
    """Z-score of the newest volume against the *preceding* window.

    Excluding the newest point keeps a spike from inflating its own baseline.
    """
    if len(volumes) < window + 1:
        return None
    history = volumes[-(window + 1) : -1]
    baseline = sum(history) / len(history)
    sd = stdev(history)
    if sd is None or sd == 0:
        return None
    return (volumes[-1] - baseline) / sd


def pct_change(values: Sequence[float], periods: int) -> Number:
    if len(values) <= periods:
        return None
    start = values[-(periods + 1)]
    end = values[-1]
    if start == 0:
        return None
    return (end / start - 1.0) * 100.0


def log_returns(values: Sequence[float]) -> List[float]:
    out: List[float] = []
    for index in range(1, len(values)):
        if values[index - 1] > 0 and values[index] > 0:
            out.append(math.log(values[index] / values[index - 1]))
    return out


def annualized_volatility(values: Sequence[float], window: int = 30, periods_per_year: int = 365) -> Number:
    if len(values) < window + 1:
        return None
    if window < 2:
        return None
    returns = log_returns(values[-(window + 1) :])
    sd = stdev(returns)
    if sd is None:
        return None
    return sd * math.sqrt(periods_per_year) * 100.0


def max_drawdown(values: Sequence[float], window: int = 90) -> Number:
    if len(values) < 2:
        return None
    sample = values[-window:]
    peak = sample[0]
    worst = 0.0
    for value in sample:
        peak = max(peak, value)
        if peak > 0:
            worst = min(worst, (value / peak) - 1.0)
    return worst * 100.0


def slope_pct_per_day(values: Sequence[float], window: int = 10) -> Number:
    """Least-squares slope of price, as a percentage of the mean price per bar."""
    if len(values) < window or window < 2:
        return None
    sample = values[-window:]
    n = len(sample)
    xs = list(range(n))
    mean_x = sum(xs) / n
    mean_y = sum(sample) / n
    denominator = sum((x - mean_x) ** 2 for x in xs)
    if denominator == 0 or mean_y == 0:
        return None
    numerator = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, sample))
    return (numerator / denominator) / mean_y * 100.0


def sma_cross(values: Sequence[float], fast: int, slow: int, lookback: int = 5) -> Optional[str]:
    """Detect a fast/slow SMA crossover within the last ``lookback`` bars."""
    if len(values) < slow + lookback + 1:
        return None
    fast_series = sma_series(values, fast)
    slow_series = sma_series(values, slow)
    if not fast_series or not slow_series:
        return None
    # Both series end at the same bar, so negative indexing aligns them.
    pairs = []
    for index in range(1, lookback + 1):
        fast_value = fast_series[-index]
        slow_value = slow_series[-index]
        fast_prev = fast_series[-(index + 1)] if len(fast_series) > index else None
        slow_prev = slow_series[-(index + 1)] if len(slow_series) > index else None
        if None in (fast_value, slow_value, fast_prev, slow_prev):
            continue
        pairs.append((fast_prev - slow_prev, fast_value - slow_value))
    for previous, current in pairs:  # newest first
        if previous <= 0 < current:
            return "bullish_cross"
        if previous >= 0 > current:
            return "bearish_cross"
    return None


@dataclass
class Indicators:
    bars: int
    last_close: Number
    change_1d_pct: Number
    change_5d_pct: Number
    change_20d_pct: Number
    sma20: Number
    sma50: Number
    sma200: Number
    ema12: Number
    ema26: Number
    rsi14: Number
    macd: Number
    macd_signal: Number
    macd_histogram: Number
    macd_histogram_prev: Number
    bb_upper: Number
    bb_middle: Number
    bb_lower: Number
    bb_percent_b: Number
    bb_bandwidth: Number
    atr14: Number
    atr_pct: Number
    volume_latest: Number
    volume_avg20: Number
    volume_zscore: Number
    volatility_30d_annualized_pct: Number
    max_drawdown_90d_pct: Number
    high_90d: Number
    low_90d: Number
    range_position_90d: Number
    slope_20d_pct_per_day: Number
    sma_cross: Optional[str]
    trend: str
    first_ts: Optional[int]
    last_ts: Optional[int]

    def to_dict(self) -> Dict[str, Any]:
        return {k: (round(v, 6) if isinstance(v, float) else v) for k, v in asdict(self).items()}


def compute(bars: Sequence[Dict[str, Any]]) -> Indicators:
    closes = _values(bars, "close")
    volumes = _values(bars, "volume")
    last_close = closes[-1] if closes else None
    macd_values = macd(closes)
    bands = bollinger(closes)
    atr_value = atr(bars)
    high_90 = max(closes[-90:]) if closes else None
    low_90 = min(closes[-90:]) if closes else None
    range_position = None
    if last_close is not None and high_90 is not None and low_90 is not None and high_90 > low_90:
        range_position = (last_close - low_90) / (high_90 - low_90)

    fast = sma(closes, 20)
    slow = sma(closes, 50)
    slope = slope_pct_per_day(closes, window=20)
    trend = "insufficient_history"
    if last_close is not None and fast is not None and slow is not None:
        if last_close > fast > slow and (slope or 0) > 0:
            trend = "up"
        elif last_close < fast < slow and (slope or 0) < 0:
            trend = "down"
        else:
            trend = "mixed"

    return Indicators(
        bars=len(closes),
        last_close=last_close,
        change_1d_pct=pct_change(closes, 1),
        change_5d_pct=pct_change(closes, 5),
        change_20d_pct=pct_change(closes, 20),
        sma20=fast,
        sma50=slow,
        sma200=sma(closes, 200),
        ema12=ema(closes, 12),
        ema26=ema(closes, 26),
        rsi14=rsi(closes),
        macd=macd_values["macd"],
        macd_signal=macd_values["signal"],
        macd_histogram=macd_values["histogram"],
        macd_histogram_prev=macd_values["histogram_prev"],
        bb_upper=bands["upper"],
        bb_middle=bands["middle"],
        bb_lower=bands["lower"],
        bb_percent_b=bands["percent_b"],
        bb_bandwidth=bands["bandwidth"],
        atr14=atr_value,
        atr_pct=(atr_value / last_close * 100.0)
        if atr_value is not None and last_close not in (None, 0)
        else None,
        volume_latest=volumes[-1] if volumes else None,
        volume_avg20=mean(volumes[-20:]) if len(volumes) >= 20 else None,
        volume_zscore=volume_zscore(volumes, 20),
        volatility_30d_annualized_pct=annualized_volatility(closes),
        max_drawdown_90d_pct=max_drawdown(closes, 90),
        high_90d=high_90,
        low_90d=low_90,
        range_position_90d=range_position,
        slope_20d_pct_per_day=slope,
        sma_cross=sma_cross(closes, 20, 50, lookback=5),
        trend=trend,
        first_ts=bars[0].get("ts") if bars else None,
        last_ts=bars[-1].get("ts") if bars else None,
    )
