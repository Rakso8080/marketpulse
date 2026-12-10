"""Deterministic swing strategy.

The strategy never calls an LLM. Given daily bars and optional verified
catalysts, it returns a signal with every threshold written into ``facts`` so a
reader can reproduce the decision. Direction is long-only because execution is
spot swaps.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from marketpulse.analysis import indicators
from marketpulse.trading.models import Regime, SignalCandidate, fact

MIN_BARS = 60


def _confidence(score: float, strategy: str) -> float:
    base = 0.36 + max(0.0, min(1.0, score)) * 0.42
    if strategy == "mean_reversion":
        base -= 0.06
    if strategy == "catalyst":
        base += 0.04
    return round(max(0.3, min(0.86, base)), 3)


def _mk(
    *,
    symbol: str,
    asset_id: int,
    strategy: str,
    score: float,
    entry: float,
    stop: float,
    target: float,
    bars: Sequence[Dict[str, Any]],
    ind: Any,
    facts: List[Dict[str, Any]],
    evidence: Optional[List[Dict[str, Any]]] = None,
    liquidity: Optional[float] = None,
) -> Optional[SignalCandidate]:
    if not (stop < entry < target):
        return None
    risk = entry - stop
    reward = target - entry
    if risk <= 0 or reward <= 0:
        return None
    rr = reward / risk
    if rr < 2.0:
        return None
    return SignalCandidate(
        symbol=symbol,
        asset_id=asset_id,
        strategy=strategy,
        direction="long",
        score=score,
        entry=float(entry),
        stop=float(stop),
        target=float(target),
        rr=rr,
        confidence=_confidence(score, strategy),
        facts=facts,
        evidence=evidence or [],
        bar_ts=bars[-1].get("ts") if bars else None,
        liquidity_usd=liquidity,
    )


def evaluate(
    *,
    symbol: str,
    asset_id: int,
    bars: Sequence[Dict[str, Any]],
    regime: Optional[Regime] = None,
    catalyst: Optional[Dict[str, Any]] = None,
) -> Optional[SignalCandidate]:
    """Return the strongest qualified setup, or None when no rule fires."""
    if len(bars) < MIN_BARS:
        return None
    closes = [float(b["close"]) for b in bars if b.get("close") is not None]
    if len(closes) < MIN_BARS:
        return None
    ind = indicators.compute(bars)
    last = float(closes[-1])
    atr = float(ind.atr14 or 0)
    if atr <= 0 or last <= 0:
        return None

    regime = regime or Regime.unavailable("no regime supplied")
    regime_ok = not regime.risk_off

    candidates: List[SignalCandidate] = []

    # 1. Trend pullback: an uptrend, a controlled dip, momentum turning up.
    if (
        ind.sma200
        and ind.sma50
        and last > ind.sma200
        and ind.sma50 > ind.sma200
        and 32 <= (ind.rsi14 or 0) <= 58
        and (ind.macd_histogram or 0) > (ind.macd_histogram_prev or 0)
        and last >= ind.sma50 - 2.0 * atr
    ):
        stop = last - 1.5 * atr
        target = last + 2.0 * (last - stop)
        score = 0.62
        if ind.volume_zscore and ind.volume_zscore > 0.3:
            score += 0.08
        if ind.sma_cross == "bullish":
            score += 0.08
        facts = [
            fact("close", "Close", last, "USD", "latest daily close"),
            fact("sma200", "SMA 200", ind.sma200, "USD", "mean(close, 200)"),
            fact("sma50", "SMA 50", ind.sma50, "USD", "mean(close, 50)"),
            fact("sma50_band", "SMA50 pullback band", ind.sma50 - 2.0 * atr, "USD", "SMA50 - 2*ATR14"),
            fact("rsi14", "RSI 14", ind.rsi14, "index", "Wilder RSI"),
            fact("macd_hist", "MACD histogram", ind.macd_histogram, "USD", "MACD - signal"),
            fact("atr14", "ATR 14", atr, "USD", "Wilder true range"),
            fact("setup", "Setup", "uptrend pullback", None, "close>SMA200, SMA50>SMA200, RSI 32-58, close within 2 ATR below SMA50"),
        ]
        item = _mk(
            symbol=symbol,
            asset_id=asset_id,
            strategy="trend_pullback",
            score=score,
            entry=last,
            stop=stop,
            target=target,
            bars=bars,
            ind=ind,
            facts=facts,
        )
        if item:
            candidates.append(item)

    # 2. Twenty-day breakout with volume confirmation.
    prior = bars[-21:-1]
    if len(prior) == 20 and regime_ok:
        prior_high = max(float(b.get("high") or b["close"]) for b in prior)
        if last > prior_high and (ind.volume_zscore or 0) >= 1.5 and last > (ind.sma50 or 0):
            stop = last - 1.2 * atr
            target = last + 2.5 * (last - stop)
            score = 0.72 + min(0.15, (ind.volume_zscore - 1.5) * 0.05)
            facts = [
                fact("close", "Close", last, "USD", "latest daily close"),
                fact("prior_high", "20-day high", prior_high, "USD", "max(high, previous 20 bars)"),
                fact("volume_z", "Volume z-score", ind.volume_zscore, "sigma", "volume vs 20-day mean/stdev"),
                fact("atr14", "ATR 14", atr, "USD", "Wilder true range"),
                *regime.facts(),
            ]
            item = _mk(
                symbol=symbol,
                asset_id=asset_id,
                strategy="breakout",
                score=score,
                entry=last,
                stop=stop,
                target=target,
                bars=bars,
                ind=ind,
                facts=facts,
            )
            if item:
                candidates.append(item)

    # 3. Mean reversion only inside a long-term uptrend; small and cautious.
    if (
        ind.sma200
        and last > ind.sma200
        and (ind.rsi14 or 100) < 32
        and ind.bb_lower
        and last <= ind.bb_lower
        and regime_ok
    ):
        stop = last - 2.0 * atr
        target = ind.bb_middle or last + 2.0 * (last - stop)
        facts = [
            fact("close", "Close", last, "USD", "latest daily close"),
            fact("rsi14", "RSI 14", ind.rsi14, "index", "Wilder RSI"),
            fact("bb_lower", "Lower Bollinger", ind.bb_lower, "USD", "20-period, 2 sigma"),
            fact("sma200", "SMA 200", ind.sma200, "USD", "mean(close, 200)"),
            fact("setup", "Setup", "dip in an uptrend", None, "close>SMA200 and RSI<32"),
            *regime.facts(),
        ]
        item = _mk(
            symbol=symbol,
            asset_id=asset_id,
            strategy="mean_reversion",
            score=0.55,
            entry=last,
            stop=stop,
            target=target,
            bars=bars,
            ind=ind,
            facts=facts,
        )
        if item:
            candidates.append(item)

    # 4. Verified catalyst only; a rumor alone is not evidence.
    if catalyst and catalyst.get("verified") and regime_ok and last > (ind.sma50 or 0):
        stop = last - 1.5 * atr
        target = last + 2.0 * (last - stop)
        facts = [
            fact("close", "Close", last, "USD", "latest daily close"),
            fact("atr14", "ATR 14", atr, "USD", "Wilder true range"),
            fact("catalyst", "Verified catalyst", catalyst.get("claim") or catalyst.get("title"), None, "mission finding with source"),
            *regime.facts(),
        ]
        evidence = [
            {
                "source": catalyst.get("source") or "mission",
                "url": catalyst.get("url"),
                "as_of": catalyst.get("as_of"),
                "description": catalyst.get("claim") or catalyst.get("title"),
            }
        ]
        item = _mk(
            symbol=symbol,
            asset_id=asset_id,
            strategy="catalyst",
            score=0.68,
            entry=last,
            stop=stop,
            target=target,
            bars=bars,
            ind=ind,
            facts=facts,
            evidence=evidence,
        )
        if item:
            candidates.append(item)

    if not candidates:
        return None
    return sorted(candidates, key=lambda c: (c.score, c.rr), reverse=True)[0]
