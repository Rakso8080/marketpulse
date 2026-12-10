"""One owner for the market regime the lab and the live desk both read.

The regime is a trend filter, not a forecast: a regime-dependent setup is
allowed while the market series is not risk-off. BTC is the primary series,
with SOL used only as a clearly labelled proxy when BTC does not yet have
``MIN_BARS`` daily bars at the bar being evaluated. When neither series has
enough history the regime is unavailable, and ``Regime.risk_off`` treats that
as risk-off so missing data can never enable a trade.

Every caller resolves a bar through :class:`RegimeSeries`; there is no second
definition of the regime in the backtester or in the scan.
"""

from __future__ import annotations

import bisect
from typing import Any, Dict, List, Optional, Sequence

from marketpulse.trading import rules, strategy
from marketpulse.trading.models import Regime

MIN_BARS = strategy.MIN_BARS
PRIMARY = "BTC"
FALLBACK = "SOL"


def _clean(bars: Optional[Sequence[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    return sorted(
        [bar for bar in (bars or []) if bar.get("ts") is not None and bar.get("close")],
        key=lambda bar: int(bar["ts"]),
    )


def _prepared(bars: Optional[Sequence[Dict[str, Any]]]) -> Optional[rules.Prepared]:
    clean = _clean(bars)
    return rules.Prepared(clean) if len(clean) >= MIN_BARS else None


def _resolve(
    prepared: Optional[rules.Prepared],
    dates: Sequence[int],
    ts: int,
    source: str,
    proxy: bool,
) -> Regime:
    if prepared is None:
        return Regime.unavailable("no {} series with {} daily bars".format(source, MIN_BARS))
    index = bisect.bisect_right(dates, int(ts)) - 1
    if index < MIN_BARS - 1:
        return Regime.unavailable(
            "{} has {} daily bars at this date; {} required".format(
                source, max(0, index + 1), MIN_BARS
            ),
            as_of=int(ts),
        )
    close = prepared.closes[index]
    fast, slow = prepared.sma20[index], prepared.sma50[index]
    change, slope = prepared.change20[index], prepared.slope20[index]
    as_of = int(prepared.bars[index]["ts"])
    if fast is None or slow is None or change is None or slope is None:
        return Regime.unavailable(
            "{} indicators are not ready at this date".format(source), as_of=as_of
        )
    if close > fast > slow and slope > 0:
        trend = "up"
    elif close < fast < slow and slope < 0:
        trend = "down"
    else:
        trend = "mixed"
    return Regime(
        source=source,
        proxy=proxy,
        available=True,
        trend=trend,
        change_20d_pct=float(change),
        slope_20d_pct=float(slope),
        close=float(close),
        bars=index + 1,
        as_of=as_of,
    )


class RegimeSeries:
    """Resolve the shared regime at any bar from the same stored series."""

    def __init__(
        self,
        primary_bars: Optional[Sequence[Dict[str, Any]]] = None,
        fallback_bars: Optional[Sequence[Dict[str, Any]]] = None,
    ):
        self.primary = _prepared(primary_bars)
        self.fallback = _prepared(fallback_bars)
        self.primary_dates = [int(bar["ts"]) for bar in self.primary.bars] if self.primary else []
        self.fallback_dates = [int(bar["ts"]) for bar in self.fallback.bars] if self.fallback else []

    def snapshot(self, ts: int) -> Regime:
        primary = _resolve(self.primary, self.primary_dates, ts, PRIMARY, False)
        if primary.available:
            return primary
        fallback = _resolve(self.fallback, self.fallback_dates, ts, FALLBACK, True)
        if fallback.available:
            return fallback
        return Regime.unavailable(
            "no BTC or SOL series with {} daily bars at this date".format(MIN_BARS),
            as_of=int(ts),
        )

    def latest(self) -> Regime:
        dates = [
            int(prepared.bars[-1]["ts"])
            for prepared in (self.primary, self.fallback)
            if prepared is not None
        ]
        return self.snapshot(max(dates)) if dates else Regime.unavailable(
            "no BTC or SOL series with {} daily bars".format(MIN_BARS)
        )
