"""Signal journal: one ledger row per unique signal and what happened later.

The journal is measured, not predicted. It takes every stored scanner signal and
Sniper setup, resolves the completed bar the signal was computed on, records the
market regime at that bar, and later fills the raw close-to-close return at 5,
20 and 60 stored daily bars.

Two rules keep the sample honest:

* The unique key includes the signal bar. Repeated scans of the same setup, or a
  scan on stale bars, update the existing row instead of adding a duplicate.
* Only signals with a stated direction enter the hit rate. Volume spikes and
  news bursts are recorded as observations, but they make no claim about the
  next move, so they stay out of the denominator.

The direction is the one the rule states: a breakout above/below its range, a
bullish/bearish crossover, a strongly positive/negative news tone, or a price
move in the same direction (continuation). The note in the payload says so.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from marketpulse.db.repositories import Repositories
from marketpulse.domain import from_epoch, parse_iso, to_epoch, to_iso
from marketpulse.trading.regime import RegimeSeries

HORIZONS = (5, 20, 60)
DIRECTIONAL = ("long", "short")
NOTE = (
    "Hit rate and average return are measured from the signal bar's close to the close "
    "5, 20 and 60 trading days later. No costs. A short is a hit when price falls, and a "
    "price move counts as continuation. Volume spikes and news bursts are observations "
    "and stay out of the hit rate."
)
DISCLAIMER = "This is a measurement of stored signals, not a recommendation."


def _number(facts: Dict[str, Any], key: str) -> Optional[float]:
    value = facts.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _entry_price(value: Any, bar: Dict[str, Any]) -> float:
    """The price the signal actually used, not a later revision of the bar.

    Scanner facts carry ``price.last`` for the directional rules and the Sniper
    stores its own entry reference. Both are more faithful than the current
    close, which a later provider sync can overwrite.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    return float(bar["close"])


def scanner_direction(signal_type: str, facts: Dict[str, Any]) -> str:
    """The direction a scanner rule states, or ``neutral`` when it states none."""
    if signal_type == "breakout":
        last = _number(facts, "price.last")
        level = _number(facts, "price.breakout_level")
        if last is not None and level is not None and last != level:
            return "long" if last > level else "short"
    elif signal_type == "trend_change":
        crossover = str(facts.get("trend.crossover") or "").lower()
        if "bull" in crossover:
            return "long"
        if "bear" in crossover:
            return "short"
    elif signal_type == "sentiment_extreme":
        average = _number(facts, "sentiment.average_72h")
        if average:
            return "long" if average > 0 else "short"
    elif signal_type == "price_move":
        change = _number(facts, "price.change_window_pct")
        if change:
            return "long" if change > 0 else "short"
    return "neutral"


class SignalJournal:
    def __init__(self, repos: Repositories):
        self.repos = repos

    # -- building -----------------------------------------------------------
    def sync(self) -> Dict[str, Any]:
        """Collect new signals, fill outcomes that are now measurable, report."""
        entries, skipped = self._collect()
        self.repos.journal.upsert_many(list(entries.values()))
        self._evaluate()
        return self.report(skipped=skipped)

    def _collect(self) -> Tuple[Dict[Tuple[Any, ...], Dict[str, Any]], List[str]]:
        entries: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
        skipped: List[str] = []
        regime = self._regime_series()

        for row in self.repos.scans.opportunities(limit=100000):
            created = parse_iso(row.get("created_at"))
            created_ts = to_epoch(created) if created else None
            if created_ts is None:
                skipped.append("{}: missing timestamp".format(row.get("symbol")))
                continue
            bar = self.repos.prices.bar_at_or_before(int(row["asset_id"]), created_ts)
            if not bar:
                skipped.append("{}: no price bar on or before the signal".format(row.get("symbol")))
                continue
            facts = {
                str(fact.get("key")): fact.get("value")
                for fact in row.get("facts") or []
                if isinstance(fact, dict) and fact.get("key")
            }
            self._add(
                entries,
                source="scanner",
                source_id=int(row["id"]),
                asset_id=int(row["asset_id"]),
                symbol=row.get("symbol") or "?",
                rule=row.get("signal_type") or "unknown",
                direction=scanner_direction(str(row.get("signal_type") or ""), facts),
                bar=bar,
                entry_close=_entry_price(facts.get("price.last"), bar),
                regime=regime,
            )

        for row in self.repos.trading.latest_signals(limit=100000):
            if row.get("direction") != "long":
                continue  # a "wait" row is not a signal
            asset_id = int(row["asset_id"])
            bar_ts = row.get("bar_ts")
            if bar_ts is None:
                created = parse_iso(row.get("created_at"))
                bar_ts = to_epoch(created) if created else None
            if bar_ts is None:
                skipped.append("{}: missing signal bar".format(row.get("symbol")))
                continue
            bar = self.repos.prices.bar_at_or_before(asset_id, int(bar_ts))
            if not bar:
                skipped.append("{}: no price bar on or before the signal".format(row.get("symbol")))
                continue
            self._add(
                entries,
                source="sniper",
                source_id=int(row["id"]),
                asset_id=asset_id,
                symbol=row.get("symbol") or "?",
                rule=row.get("strategy") or "unknown",
                direction="long",
                bar=bar,
                entry_close=_entry_price(row.get("entry"), bar),
                regime=regime,
            )

        return entries, skipped

    def _regime_series(self) -> RegimeSeries:
        def bars(symbol: str) -> List[Dict[str, Any]]:
            asset = self.repos.assets.resolve(symbol)
            if not asset:
                return []
            return self.repos.prices.bars(int(asset["id"]), limit=100000)

        return RegimeSeries(bars("BTC"), bars("SOL"))

    @staticmethod
    def _add(
        entries: Dict[Tuple[Any, ...], Dict[str, Any]],
        *,
        source: str,
        source_id: int,
        asset_id: int,
        symbol: str,
        rule: str,
        direction: str,
        bar: Dict[str, Any],
        entry_close: float,
        regime: RegimeSeries,
    ) -> None:
        bar_ts = int(bar["ts"])
        key = (source, asset_id, rule, bar_ts)
        existing = entries.get(key)
        if existing is not None:
            existing["occurrences"] += 1
            existing["source_id"] = min(int(existing["source_id"]), int(source_id))
            return
        snapshot = regime.snapshot(bar_ts)
        available = bool(snapshot.available)
        entries[key] = {
            "source": source,
            "source_id": int(source_id),
            "asset_id": int(asset_id),
            "symbol": symbol,
            "rule": rule,
            "direction": direction,
            "regime": snapshot.label if available else None,
            "regime_risk_off": (1 if snapshot.risk_off else 0) if available else None,
            "regime_source": snapshot.source if available else None,
            "signal_bar_ts": bar_ts,
            "signal_at": to_iso(from_epoch(bar_ts)),
            "entry_close": float(entry_close),
            "occurrences": 1,
        }

    # -- outcomes -----------------------------------------------------------
    def _evaluate(self) -> None:
        for row in self.repos.journal.rows():
            pending = [
                days
                for days in HORIZONS
                if row.get("fwd_{}d_pct".format(days)) is None
            ]
            if not pending:
                continue
            bars = self.repos.prices.bars_after(
                int(row["asset_id"]),
                int(row["signal_bar_ts"]),
                limit=max(HORIZONS),
            )
            entry = float(row["entry_close"])
            if not entry:
                continue
            for days in pending:
                if len(bars) < days:
                    continue
                close = float(bars[days - 1]["close"])
                value = round((close / entry - 1.0) * 100.0, 4)
                self.repos.journal.set_outcome(int(row["id"]), days, value)

    # -- reporting ----------------------------------------------------------
    def report(self, skipped: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        rows = self.repos.journal.rows()
        directional = [row for row in rows if row["direction"] in DIRECTIONAL]
        horizons = []
        for days in HORIZONS:
            column = "fwd_{}d_pct".format(days)
            signed = []
            for row in directional:
                value = row.get(column)
                if value is None:
                    continue
                signed.append(-value if row["direction"] == "short" else value)
            hits = sum(1 for value in signed if value > 0)
            horizons.append(
                {
                    "days": days,
                    "measured": len(signed),
                    "hits": hits,
                    "hit_rate": round(100.0 * hits / len(signed), 1) if signed else None,
                    "avg_return_pct": round(sum(signed) / len(signed), 3) if signed else None,
                    "pending": len(directional) - len(signed),
                }
            )

        latest_ts = self.repos.prices.latest_ts()
        scanner_rows = self.repos.scans.count_opportunities()
        sniper_rows = self.repos.trading.signal_count()
        return {
            "generated_at": to_iso(),
            "data_through": to_iso(from_epoch(latest_ts)) if latest_ts else None,
            "summary": {
                "signals": len(rows),
                "directional": len(directional),
                "neutral": len(rows) - len(directional),
                "occurrences": sum(int(row.get("occurrences") or 1) for row in rows),
                "from_scanner": len([row for row in rows if row["source"] == "scanner"]),
                "from_sniper": len([row for row in rows if row["source"] == "sniper"]),
                "scanner_rows": scanner_rows,
                "sniper_rows": sniper_rows,
            },
            "horizons": horizons,
            "entries": [
                {
                    "id": row["id"],
                    "source": row["source"],
                    "symbol": row["symbol"],
                    "rule": row["rule"],
                    "direction": row["direction"],
                    "regime": row.get("regime"),
                    "regime_risk_off": row.get("regime_risk_off"),
                    "signal_at": row["signal_at"],
                    "entry_close": row["entry_close"],
                    "occurrences": row["occurrences"],
                    "fwd_5d_pct": row.get("fwd_5d_pct"),
                    "fwd_20d_pct": row.get("fwd_20d_pct"),
                    "fwd_60d_pct": row.get("fwd_60d_pct"),
                }
                for row in rows[:50]
            ],
            "skipped": list(dict.fromkeys(skipped or []))[:20],
            "note": NOTE,
            "disclaimer": DISCLAIMER,
        }
