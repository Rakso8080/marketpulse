"""Deterministic rule catalog for the Sniper desk.

Every rule is a pure function of causal indicator arrays prepared once per
symbol, so a walk-forward can search the catalog without recomputing a decade
of averages at every bar. ``composite`` delegates to
:mod:`marketpulse.trading.strategy`, so the control entry cannot drift from the
desk's original rules.

``Prepared`` is pinned to ``analysis.indicators`` by the tests at the newest
bar; a divergence between the two is a test failure, not a second opinion.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, NamedTuple, Optional, Sequence

from marketpulse.analysis import indicators
from marketpulse.trading import strategy
from marketpulse.trading.models import Regime, SignalCandidate, fact

SELECTION_MIN_TRADES = 5


@dataclass(frozen=True)
class Rule:
    id: str
    label: str
    detail: str
    exit_sma: Optional[int] = None


# Order matters for a tie in the search: the control is considered first.
RULES: Dict[str, Rule] = {
    "composite": Rule(
        "composite",
        "Composite (control)",
        "the original pullback, breakout, mean-reversion and catalyst rules",
    ),
    "trend_flip": Rule(
        "trend_flip",
        "200-day trend flip",
        "buy the close above SMA200, leave below SMA50",
        50,
    ),
    "trend_cross": Rule(
        "trend_cross",
        "SMA50 / SMA20 cross",
        "buy SMA50 crossing above SMA20, leave below SMA20",
        20,
    ),
    "pullback": Rule(
        "pullback",
        "Uptrend pullback",
        "buy a 2-ATR dip in an uptrend, 2R target",
    ),
    "breakout": Rule(
        "breakout",
        "20-day breakout",
        "buy a 20-day high on volume, 2.5R target",
    ),
    "momentum": Rule(
        "momentum",
        "Momentum leader",
        "buy established strength, leave below SMA20",
        20,
    ),
    "momentum_wide": Rule(
        "momentum_wide",
        "Momentum leader (wider stops)",
        "same entry, 3 ATR stop / 6 ATR target, blocked when the regime is risk-off",
        20,
    ),
}

STRATEGY_IDS = ("search",) + tuple(RULES)


def _sma(values: Sequence[float], window: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    if len(values) < window:
        return out
    running = sum(values[:window])
    out[window - 1] = running / window
    for index in range(window, len(values)):
        running += values[index] - values[index - window]
        out[index] = running / window
    return out


def _atr(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int
) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(closes)
    if len(closes) < period + 1:
        return out
    ranges = [
        max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        for i in range(1, len(closes))
    ]
    value = sum(ranges[:period]) / period
    out[period] = value
    for index in range(period + 1, len(closes)):
        value = ((value * (period - 1)) + ranges[index - 1]) / period
        out[index] = value
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    return 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))


def _rsi(values: Sequence[float], period: int = 14) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    if len(values) < period + 1:
        return out
    gains = [0.0] + [max(values[i] - values[i - 1], 0.0) for i in range(1, len(values))]
    losses = [0.0] + [max(values[i - 1] - values[i], 0.0) for i in range(1, len(values))]
    avg_gain = sum(gains[1 : period + 1]) / period
    avg_loss = sum(losses[1 : period + 1]) / period
    out[period] = _rsi_value(avg_gain, avg_loss)
    for index in range(period + 1, len(values)):
        avg_gain = ((avg_gain * (period - 1)) + gains[index]) / period
        avg_loss = ((avg_loss * (period - 1)) + losses[index]) / period
        out[index] = _rsi_value(avg_gain, avg_loss)
    return out


def _ema(values: Sequence[float], period: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    if len(values) < period:
        return out
    multiplier = 2.0 / (period + 1.0)
    value = sum(values[:period]) / period
    out[period - 1] = value
    for index in range(period, len(values)):
        value = values[index] * multiplier + value * (1.0 - multiplier)
        out[index] = value
    return out


def _macd_histogram(values: Sequence[float]) -> List[Optional[float]]:
    fast = _ema(values, 12)
    slow = _ema(values, 26)
    line: List[Optional[float]] = [
        (fast[i] - slow[i]) if fast[i] is not None and slow[i] is not None else None
        for i in range(len(values))
    ]
    start = next((i for i, value in enumerate(line) if value is not None), None)
    out: List[Optional[float]] = [None] * len(values)
    if start is None:
        return out
    signal = _ema([float(value) for value in line[start:]], 9)
    for offset, value in enumerate(signal):
        if value is not None:
            index = start + offset
            out[index] = float(line[index]) - value
    return out


def _bollinger(
    values: Sequence[float], window: int = 20, deviations: float = 2.0
) -> Any:
    middle: List[Optional[float]] = [None] * len(values)
    lower: List[Optional[float]] = [None] * len(values)
    total = 0.0
    total_sq = 0.0
    for index, value in enumerate(values):
        total += value
        total_sq += value * value
        if index >= window:
            old = values[index - window]
            total -= old
            total_sq -= old * old
        if index >= window - 1:
            mean = total / window
            variance = max(0.0, total_sq / window - mean * mean)
            middle[index] = mean
            lower[index] = mean - deviations * math.sqrt(variance)
    return lower, middle


def _prior_high(highs: Sequence[float], window: int = 20) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(highs)
    for index in range(window, len(highs)):
        out[index] = max(highs[index - window : index])
    return out


def _volume_z(volumes: Sequence[Optional[float]], window: int = 20) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(volumes)
    for index in range(window, len(volumes)):
        sample = [float(v) for v in volumes[index - window : index] if v is not None]
        if len(sample) < window or volumes[index] is None:
            continue
        mean = sum(sample) / window
        variance = sum((v - mean) ** 2 for v in sample) / window
        if variance <= 0:
            continue
        out[index] = (float(volumes[index]) - mean) / math.sqrt(variance)
    return out


def _change(values: Sequence[float], periods: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    for index in range(periods, len(values)):
        start = values[index - periods]
        if start > 0:
            out[index] = (values[index] / start - 1.0) * 100.0
    return out


def _slope(values: Sequence[float], window: int = 20) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    for index in range(window - 1, len(values)):
        sample = values[index - window + 1 : index + 1]
        mean_x = (window - 1) / 2.0
        mean_y = sum(sample) / window
        denominator = sum((x - mean_x) ** 2 for x in range(window))
        if mean_y == 0 or denominator == 0:
            continue
        numerator = sum((x - mean_x) * (y - mean_y) for x, y in enumerate(sample))
        out[index] = (numerator / denominator) / mean_y * 100.0
    return out


class Prepared:
    """Indicator arrays aligned to ``bars`` and using only earlier values."""

    def __init__(self, bars: Sequence[Dict[str, Any]]):
        self.bars = list(bars)
        self.closes = [float(bar["close"]) for bar in self.bars]
        highs = [float(bar.get("high") or bar["close"]) for bar in self.bars]
        lows = [float(bar.get("low") or bar["close"]) for bar in self.bars]
        volumes = [
            float(bar["volume"]) if bar.get("volume") is not None else None
            for bar in self.bars
        ]
        self.sma20 = _sma(self.closes, 20)
        self.sma50 = _sma(self.closes, 50)
        self.sma200 = _sma(self.closes, 200)
        self.atr14 = _atr(highs, lows, self.closes, 14)
        self.rsi14 = _rsi(self.closes)
        self.macd_hist = _macd_histogram(self.closes)
        self.bb_lower, self.bb_middle = _bollinger(self.closes)
        self.prior_high = _prior_high(highs)
        self.volume_z = _volume_z(volumes)
        self.change20 = _change(self.closes, 20)
        self.slope20 = _slope(self.closes)

    def sma(self, window: int) -> List[Optional[float]]:
        return {20: self.sma20, 50: self.sma50, 200: self.sma200}[window]


class Context(NamedTuple):
    symbol: str
    asset_id: int
    prepared: Prepared
    index: int
    regime: Regime = Regime.unavailable("not supplied")


def _candidate(
    rule_id: str,
    context: Context,
    *,
    entry: float,
    stop: float,
    target: float,
    score: float,
    facts: List[Dict[str, Any]],
) -> Optional[SignalCandidate]:
    risk = entry - stop
    reward = target - entry
    if risk <= 0 or reward <= 0:
        return None
    rr = reward / risk
    if rr < 2.0:
        return None
    return SignalCandidate(
        symbol=context.symbol,
        asset_id=context.asset_id,
        strategy=rule_id,
        direction="long",
        score=score,
        entry=float(entry),
        stop=float(stop),
        target=float(target),
        rr=rr,
        confidence=round(min(0.86, 0.4 + score * 0.4), 3),
        facts=facts,
        bar_ts=context.prepared.bars[context.index].get("ts"),
        exit_sma=RULES[rule_id].exit_sma,
    )


def _composite(context: Context) -> Optional[SignalCandidate]:
    bars = context.prepared.bars[: context.index + 1]
    return strategy.evaluate(
        symbol=context.symbol,
        asset_id=context.asset_id,
        bars=bars,
        regime=context.regime,
    )


def _trend_flip(context: Context) -> Optional[SignalCandidate]:
    prepared, index = context.prepared, context.index
    if index < 1:
        return None
    previous, current = prepared.sma200[index - 1], prepared.sma200[index]
    atr = prepared.atr14[index]
    if previous is None or current is None or not atr:
        return None
    close = prepared.closes[index]
    if prepared.closes[index - 1] > previous or close <= current:
        return None
    return _candidate(
        "trend_flip",
        context,
        entry=close,
        stop=close - 3.0 * atr,
        target=close + 6.0 * atr,
        score=0.6,
        facts=[
            fact("close", "Close", close, "USD", "latest daily close"),
            fact("sma200", "SMA 200", current, "USD", "mean(close, 200)"),
            fact("atr14", "ATR 14", atr, "USD", "Wilder true range"),
            fact(
                "setup",
                "Setup",
                "close crossed above SMA200",
                None,
                "previous close <= previous SMA200 and close > SMA200",
            ),
            fact("exit", "Exit", "close below SMA50", None, "trend break"),
        ],
    )


def _trend_cross(context: Context) -> Optional[SignalCandidate]:
    prepared, index = context.prepared, context.index
    if index < 1:
        return None
    fast, slow = prepared.sma20[index], prepared.sma50[index]
    fast_prev, slow_prev = prepared.sma20[index - 1], prepared.sma50[index - 1]
    atr = prepared.atr14[index]
    if None in (fast, slow, fast_prev, slow_prev) or not atr:
        return None
    if slow_prev > fast_prev or slow <= fast:
        return None
    close = prepared.closes[index]
    return _candidate(
        "trend_cross",
        context,
        entry=close,
        stop=close - 2.5 * atr,
        target=close + 5.0 * atr,
        score=0.55,
        facts=[
            fact("close", "Close", close, "USD", "latest daily close"),
            fact("sma20", "SMA 20", fast, "USD", "mean(close, 20)"),
            fact("sma50", "SMA 50", slow, "USD", "mean(close, 50)"),
            fact("atr14", "ATR 14", atr, "USD", "Wilder true range"),
            fact(
                "setup",
                "Setup",
                "SMA50 crossed above SMA20",
                None,
                "previous SMA50 <= SMA20 and SMA50 > SMA20",
            ),
            fact("exit", "Exit", "close below SMA20", None, "trend break"),
        ],
    )


def _pullback(context: Context) -> Optional[SignalCandidate]:
    prepared, index = context.prepared, context.index
    if index < 1:
        return None
    fast, slow = prepared.sma50[index], prepared.sma200[index]
    rsi, histogram = prepared.rsi14[index], prepared.macd_hist[index]
    previous_histogram = prepared.macd_hist[index - 1]
    atr = prepared.atr14[index]
    if None in (fast, slow, rsi, histogram, previous_histogram) or not atr:
        return None
    close = prepared.closes[index]
    if not (
        close > slow
        and fast > slow
        and 32 <= rsi <= 58
        and histogram > previous_histogram
        and close >= fast - 2.0 * atr
    ):
        return None
    return _candidate(
        "pullback",
        context,
        entry=close,
        stop=close - 1.5 * atr,
        target=close + 3.0 * atr,
        score=0.62,
        facts=[
            fact("close", "Close", close, "USD", "latest daily close"),
            fact("sma50", "SMA 50", fast, "USD", "mean(close, 50)"),
            fact("sma200", "SMA 200", slow, "USD", "mean(close, 200)"),
            fact("rsi14", "RSI 14", rsi, "index", "Wilder RSI"),
            fact("atr14", "ATR 14", atr, "USD", "Wilder true range"),
            fact(
                "setup",
                "Setup",
                "uptrend pullback",
                None,
                "close>SMA200, SMA50>SMA200, RSI 32-58, close within 2 ATR of SMA50, MACD rising",
            ),
        ],
    )


def _breakout(context: Context) -> Optional[SignalCandidate]:
    prepared, index = context.prepared, context.index
    if context.regime.risk_off:
        return None
    high, volume_z = prepared.prior_high[index], prepared.volume_z[index]
    fast, atr = prepared.sma50[index], prepared.atr14[index]
    if high is None or volume_z is None or fast is None or not atr:
        return None
    close = prepared.closes[index]
    if not (close > high and volume_z >= 1.5 and close > fast):
        return None
    return _candidate(
        "breakout",
        context,
        entry=close,
        stop=close - 1.2 * atr,
        target=close + 3.0 * atr,
        score=0.72,
        facts=[
            fact("close", "Close", close, "USD", "latest daily close"),
            fact("prior_high", "20-day high", high, "USD", "max(high, previous 20 bars)"),
            fact("volume_z", "Volume z-score", volume_z, "sigma", "volume vs 20-day mean/stdev"),
            fact("atr14", "ATR 14", atr, "USD", "Wilder true range"),
            *context.regime.facts(),
        ],
    )


def _momentum_setup(
    context: Context,
    rule_id: str,
    *,
    stop_atr: float,
    target_atr: float,
    require_regime: bool,
) -> Optional[SignalCandidate]:
    prepared, index = context.prepared, context.index
    if require_regime and context.regime.risk_off:
        return None
    fast, slow = prepared.sma50[index], prepared.sma200[index]
    change, rsi, atr = prepared.change20[index], prepared.rsi14[index], prepared.atr14[index]
    if None in (fast, slow, change, rsi) or not atr:
        return None
    close = prepared.closes[index]
    if not (close > fast > slow and change >= 5.0 and 55 <= rsi <= 75):
        return None
    facts = [
        fact("close", "Close", close, "USD", "latest daily close"),
        fact("sma50", "SMA 50", fast, "USD", "mean(close, 50)"),
        fact("sma200", "SMA 200", slow, "USD", "mean(close, 200)"),
        fact("change20", "20-day change", change, "%", "close / close 20 bars ago - 1"),
        fact("rsi14", "RSI 14", rsi, "index", "Wilder RSI"),
        fact("atr14", "ATR 14", atr, "USD", "Wilder true range"),
        fact("exit", "Exit", "close below SMA20", None, "trend break"),
    ]
    if require_regime:
        facts.extend(context.regime.facts())
    return _candidate(
        rule_id,
        context,
        entry=close,
        stop=close - stop_atr * atr,
        target=close + target_atr * atr,
        score=0.65,
        facts=facts,
    )


def _momentum(context: Context) -> Optional[SignalCandidate]:
    return _momentum_setup(
        context, "momentum", stop_atr=2.0, target_atr=4.0, require_regime=False
    )


def _momentum_wide(context: Context) -> Optional[SignalCandidate]:
    return _momentum_setup(
        context, "momentum_wide", stop_atr=3.0, target_atr=6.0, require_regime=True
    )


_SIGNALS = {
    "composite": _composite,
    "trend_flip": _trend_flip,
    "trend_cross": _trend_cross,
    "pullback": _pullback,
    "breakout": _breakout,
    "momentum": _momentum,
    "momentum_wide": _momentum_wide,
}


def signal(rule_id: str, context: Context) -> Optional[SignalCandidate]:
    handler = _SIGNALS.get(rule_id)
    if not handler:
        raise ValueError("unknown rule: {}".format(rule_id))
    return handler(context)


def resolve(strategy_id: str, last_search: Optional[Dict[str, Any]]) -> Any:
    """Return ``(rule_id, note)`` for the desk's configured strategy.

    ``search`` trades the rule selected by the newest walk-forward fold, which
    was chosen on that fold's in-sample window. With no completed search the
    desk refuses to guess and returns a reason instead of a rule.
    """
    if strategy_id in RULES:
        return strategy_id, None
    if strategy_id == "search":
        folds = ((last_search or {}).get("gate") or {}).get("fold_results") or []
        chosen = folds[-1].get("selected_rule") if folds else None
        if chosen in RULES:
            return chosen, None
        return None, "no completed rule search; run one in the Backtest lab"
    return None, "unknown strategy '{}'".format(strategy_id)


def catalog() -> List[Dict[str, Any]]:
    """Strategies the desk can run, including the per-fold rule search."""
    return [
        {
            "id": "search",
            "label": "Rule search (per fold)",
            "detail": "measure every rule in-sample, trade the winner out of sample",
            "exit_sma": None,
        }
    ] + [
        {"id": rule.id, "label": rule.label, "detail": rule.detail, "exit_sma": rule.exit_sma}
        for rule in RULES.values()
    ]


def select(
    candidates: Sequence[Dict[str, Any]], fallback: str = "composite"
) -> Dict[str, Any]:
    """Pick the rule with the best in-sample expectancy, or fall back honestly.

    ``candidates`` are ``{"rule", "trades", "expectancy_pct", "profit_factor"}``
    rows measured on the fold's in-sample window only. The fallback is always a
    candidate, so a fold never trades a rule it did not measure.
    """
    eligible = [
        row
        for row in candidates
        if int(row.get("trades") or 0) >= SELECTION_MIN_TRADES
        and float(row.get("expectancy_pct") or 0.0) > 0
    ]
    if not eligible:
        if not any(row.get("rule") == fallback for row in candidates) and candidates:
            fallback = str(candidates[0].get("rule"))
        return {
            "rule": fallback,
            "qualified": False,
            "reason": "no rule had positive in-sample expectancy over {} trades".format(
                SELECTION_MIN_TRADES
            ),
        }
    best = max(
        eligible,
        key=lambda row: (
            float(row["expectancy_pct"]),
            float(row.get("profit_factor") or 0.0),
            int(row.get("trades") or 0),
        ),
    )
    return {"rule": best["rule"], "qualified": True, "reason": None}
