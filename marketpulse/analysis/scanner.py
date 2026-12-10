"""Opportunity scanner.

Rules compare *stored* observations against explicit thresholds. Each signal
carries the numbers and thresholds that triggered it, so "why did this appear?"
is answerable without trusting the scanner. A rule that cannot be evaluated is
counted as insufficient data, never silently passed.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from marketpulse.analysis import indicators as ta
from marketpulse.config import ScannerThresholds, Settings
from marketpulse.db.repositories import Repositories
from marketpulse.domain import Evidence, Fact, Signal, from_epoch, to_iso, utcnow
from marketpulse.logging_setup import get_logger

log = get_logger("marketpulse.scanner")

SEVERITY_ORDER = {"low": 1, "medium": 2, "high": 3}


@dataclass
class ScanReport:
    run_id: int
    status: str
    assets_scanned: int
    signals: List[Signal] = field(default_factory=list)
    insufficient: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    thresholds: Dict[str, Any] = field(default_factory=dict)
    duration_ms: int = 0
    started_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "started_at": self.started_at,
            "duration_ms": self.duration_ms,
            "assets_scanned": self.assets_scanned,
            "signals_found": len(self.signals),
            "insufficient_data": self.insufficient,
            "errors": self.errors,
            "thresholds": self.thresholds,
            "signals": [s.to_dict() for s in self.signals],
        }


class OpportunityScanner:
    def __init__(self, settings: Settings, repos: Repositories):
        self.settings = settings
        self.repos = repos

    def scan(
        self,
        thresholds: Optional[ScannerThresholds] = None,
        kinds: Optional[Sequence[str]] = None,
        limit: int = 500,
        only_watchlist: bool = False,
        persist: bool = True,
    ) -> ScanReport:
        started_clock = time.perf_counter()
        started_iso = to_iso()
        thresholds = thresholds or self.settings.scanner
        kinds = tuple(kinds or thresholds.kinds)
        now_epoch = int(datetime.now(timezone.utc).timestamp())

        run_id = self.repos.scans.start_run(thresholds.to_dict()) if persist else 0
        report = ScanReport(
            run_id=run_id,
            status="ok",
            assets_scanned=0,
            thresholds=thresholds.to_dict(),
            started_at=started_iso,
        )

        watchlist_ids = {item["asset_id"] for item in self.repos.watchlist.list()}
        assets: List[Dict[str, Any]] = []
        for kind in kinds:
            assets.extend(self.repos.assets.list(kind=kind, limit=limit))

        signals: List[Signal] = []
        for asset in assets[:limit]:
            if only_watchlist and asset["id"] not in watchlist_ids:
                continue
            try:
                asset_signals, reason = self._scan_asset(asset, thresholds, now_epoch)
            except Exception as exc:  # one bad asset must not abort a scan
                log.exception("scan failed for %s", asset.get("symbol"))
                report.errors.append("{}: {}".format(asset.get("symbol"), exc))
                continue
            if reason:
                # Not enough data to evaluate: report it, but do not count the
                # asset as scanned, otherwise coverage looks better than it is.
                report.insufficient.append(reason)
                continue
            report.assets_scanned += 1
            signals.extend(asset_signals)

        signals.sort(key=lambda s: (SEVERITY_ORDER.get(s.severity, 0), s.score), reverse=True)
        report.signals = signals

        if persist:
            self.repos.scans.add_signals(run_id, signals)
            if report.errors:
                report.status = "degraded"
            self.repos.scans.finish_run(
                run_id,
                report.status,
                report.assets_scanned,
                len(signals),
                "; ".join(report.errors[:3]) or None,
            )
            self._fire_alerts(signals)

        report.duration_ms = int((time.perf_counter() - started_clock) * 1000)
        log.info(
            "scan run=%s assets=%s signals=%s insufficient=%s",
            run_id,
            report.assets_scanned,
            len(signals),
            len(report.insufficient),
        )
        return report

    # -- rules --------------------------------------------------------------
    def _scan_asset(
        self, asset: Dict[str, Any], thresholds: ScannerThresholds, now_epoch: int
    ) -> Tuple[List[Signal], Optional[str]]:
        bars = self.repos.prices.bars(asset["id"], limit=260)
        if len(bars) < thresholds.min_history_bars:
            return [], "{}: only {} bars (need {})".format(
                asset["symbol"], len(bars), thresholds.min_history_bars
            )
        ind = ta.compute(bars)
        quote = self.repos.prices.quote(asset["id"])
        if quote and thresholds.min_quote_volume_usd:
            volume = quote.get("volume") or 0
            if volume < thresholds.min_quote_volume_usd:
                return [], None

        source_url = None
        if asset.get("provider") == "coingecko" and asset.get("external_id"):
            source_url = "https://www.coingecko.com/en/coins/{}".format(asset["external_id"])
        elif asset.get("provider") == "alphavantage":
            source_url = "https://www.alphavantage.co/query?function=TIME_SERIES_DAILY&symbol={}".format(
                asset["symbol"]
            )

        evidence = Evidence(
            source=asset.get("provider") or "stored",
            as_of=to_iso(from_epoch(ind.last_ts)),
            description="{} daily bars".format(ind.bars),
            url=source_url,
        )

        def fact(key: str, label: str, value: Any, unit: Optional[str], formula: str) -> Fact:
            return Fact(
                key=key,
                label=label,
                value=round(value, 4) if isinstance(value, float) else value,
                unit=unit,
                formula=formula,
                evidence=(evidence,),
            )

        signals: List[Signal] = []

        # 1. Unusual volume
        if ind.volume_zscore is not None and ind.volume_zscore >= thresholds.volume_zscore:
            ratio = ind.volume_zscore / thresholds.volume_zscore
            signals.append(
                Signal(
                    asset_id=asset["id"],
                    symbol=asset["symbol"],
                    name=asset["name"],
                    kind=asset["kind"],
                    signal_type="volume_spike",
                    severity=self._severity(ratio),
                    score=ind.volume_zscore,
                    headline="{} volume is {:.1f} sigma above its 20-day baseline".format(
                        asset["symbol"], ind.volume_zscore
                    ),
                    facts=(
                        fact("volume.zscore", "Volume z-score", ind.volume_zscore, "sigma",
                             "(latest - mean of prior 20) / stdev of prior 20"),
                        fact("volume.latest", "Latest volume", ind.volume_latest, "units",
                             "most recent stored bar volume"),
                        fact("volume.average20", "20-bar average volume", ind.volume_avg20, "units",
                             "mean volume of the prior 20 bars"),
                    ),
                    thresholds={"volume_zscore": thresholds.volume_zscore},
                )
            )

        # 2. Significant price movement
        change = ind.change_5d_pct
        if change is not None and abs(change) >= thresholds.price_move_pct:
            ratio = abs(change) / thresholds.price_move_pct
            signals.append(
                Signal(
                    asset_id=asset["id"],
                    symbol=asset["symbol"],
                    name=asset["name"],
                    kind=asset["kind"],
                    signal_type="price_move",
                    severity=self._severity(ratio),
                    score=abs(change),
                    headline="{} moved {:+.1f}% over {} sessions".format(
                        asset["symbol"], change, thresholds.price_move_window
                    ),
                    facts=(
                        fact("price.change_window_pct", "Window change", change, "%",
                             "(close / close N sessions ago - 1) * 100"),
                        fact("price.last", "Last close", ind.last_close, asset.get("currency") or "USD",
                             "most recent stored close"),
                    ),
                    thresholds={
                        "price_move_pct": thresholds.price_move_pct,
                        "window": thresholds.price_move_window,
                    },
                )
            )

        # 3. Trend change (moving-average crossover)
        if ind.sma_cross:
            direction = "bullish" if ind.sma_cross == "bullish_cross" else "bearish"
            signals.append(
                Signal(
                    asset_id=asset["id"],
                    symbol=asset["symbol"],
                    name=asset["name"],
                    kind=asset["kind"],
                    signal_type="trend_change",
                    severity="medium",
                    score=2.0,
                    headline="{} printed a {} SMA20/SMA50 crossover".format(
                        asset["symbol"], direction
                    ),
                    facts=(
                        fact("trend.crossover", "SMA crossover", ind.sma_cross, None,
                             "SMA20 vs SMA50 relationship within the last 5 bars"),
                        fact("indicator.sma20", "SMA20", ind.sma20 or 0, asset.get("currency") or "USD",
                             "mean of last 20 closes"),
                        fact("indicator.sma50", "SMA50", ind.sma50 or 0, asset.get("currency") or "USD",
                             "mean of last 50 closes"),
                    ),
                    thresholds={"trend_fast": thresholds.trend_fast, "trend_slow": thresholds.trend_slow},
                )
            )

        # 4. Breakout of the recent range
        window = thresholds.breakout_window
        if len(bars) >= window + 2 and ind.last_close is not None:
            prior = bars[-(window + 1) : -1]
            highs = [b.get("high") or b.get("close") for b in prior]
            lows = [b.get("low") or b.get("close") for b in prior]
            highs = [float(h) for h in highs if h is not None]
            lows = [float(l) for l in lows if l is not None]
            if highs and lows:
                if ind.last_close > max(highs):
                    distance = (ind.last_close / max(highs) - 1.0) * 100.0
                    if distance >= thresholds.breakout_min_pct:
                        signals.append(
                            self._breakout_signal(asset, ind, thresholds, "up", max(highs), fact)
                        )
                elif ind.last_close < min(lows):
                    distance = (min(lows) / ind.last_close - 1.0) * 100.0
                    if distance >= thresholds.breakout_min_pct:
                        signals.append(
                            self._breakout_signal(asset, ind, thresholds, "down", min(lows), fact)
                        )

        # 5/6. News-driven signals
        sentiment = self.repos.news.sentiment_summary(
            asset_id=asset["id"], since_ts=now_epoch - 72 * 3600
        )
        if (
            sentiment["items"] >= thresholds.sentiment_min_items
            and sentiment["average"] is not None
            and abs(sentiment["average"]) >= thresholds.sentiment_extreme
        ):
            average = sentiment["average"]
            ratio = abs(average) / thresholds.sentiment_extreme
            news_rows = self.repos.news.list(limit=5, asset_id=asset["id"], since_ts=now_epoch - 72 * 3600)
            news_evidence = tuple(
                Evidence(
                    source=row.get("source") or "news",
                    as_of=to_iso(from_epoch(row.get("published_ts"))),
                    description=row.get("title") or "",
                    url=row.get("url"),
                )
                for row in news_rows
            )
            signals.append(
                Signal(
                    asset_id=asset["id"],
                    symbol=asset["symbol"],
                    name=asset["name"],
                    kind=asset["kind"],
                    signal_type="sentiment_extreme",
                    severity=self._severity(ratio),
                    score=abs(average) * 10,
                    headline="{} news tone is {} ({:+.2f} over {} headlines)".format(
                        asset["symbol"],
                        "strongly positive" if sentiment["average"] > 0 else "strongly negative",
                        average,
                        sentiment["items"],
                    ),
                    facts=(
                        Fact(
                            key="sentiment.average_72h",
                            label="72h news sentiment",
                            value=average,
                            unit="score (-1..1)",
                            formula="mean lexicon-v1 score of matched headlines in the last 72h",
                            evidence=news_evidence,
                        ),
                        Fact(
                            key="sentiment.items_72h",
                            label="Headlines scored",
                            value=sentiment["items"],
                            unit="items",
                            formula="count of matched headlines in the last 72h",
                            evidence=news_evidence[:3],
                        ),
                    ),
                    thresholds={"sentiment_extreme": thresholds.sentiment_extreme},
                )
            )

        burst_since = now_epoch - thresholds.news_burst_window_hours * 3600
        burst = self.repos.news.count_since(since_ts=burst_since, asset_id=asset["id"])
        if burst >= thresholds.news_burst_count:
            news_rows = self.repos.news.list(
                limit=5, asset_id=asset["id"], since_ts=burst_since
            )
            news_evidence = tuple(
                Evidence(
                    source=row.get("source") or "news",
                    as_of=to_iso(from_epoch(row.get("published_ts"))),
                    description=row.get("title") or "",
                    url=row.get("url"),
                )
                for row in news_rows
            )
            signals.append(
                Signal(
                    asset_id=asset["id"],
                    symbol=asset["symbol"],
                    name=asset["name"],
                    kind=asset["kind"],
                    signal_type="news_burst",
                    severity=self._severity(burst / max(1, thresholds.news_burst_count)),
                    score=float(burst),
                    headline="{} news volume is elevated: {} items in {}h".format(
                        asset["symbol"], burst, thresholds.news_burst_window_hours
                    ),
                    facts=(
                        Fact(
                            key="news.count_window",
                            label="Headlines in window",
                            value=burst,
                            unit="items",
                            formula="stored news linked to this asset within the window",
                            evidence=news_evidence,
                        ),
                    ),
                    thresholds={
                        "news_burst_count": thresholds.news_burst_count,
                        "window_hours": thresholds.news_burst_window_hours,
                    },
                )
            )

        return signals, None

    def _breakout_signal(
        self,
        asset: Dict[str, Any],
        ind: ta.Indicators,
        thresholds: ScannerThresholds,
        direction: str,
        level: float,
        fact_factory: Any,
    ) -> Signal:
        volume_confirmed = (
            ind.volume_zscore is not None and ind.volume_zscore >= thresholds.volume_zscore
        )
        return Signal(
            asset_id=asset["id"],
            symbol=asset["symbol"],
            name=asset["name"],
            kind=asset["kind"],
            signal_type="breakout",
            severity="high" if volume_confirmed else "medium",
            score=3.0 if volume_confirmed else 2.0,
            headline="{} closed {} its {}-session {}{}".format(
                asset["symbol"],
                "above" if direction == "up" else "below",
                thresholds.breakout_window,
                "high" if direction == "up" else "low",
                " on elevated volume" if volume_confirmed else "",
            ),
            facts=(
                fact_factory(
                    "price.breakout_level",
                    "Broken level",
                    level,
                    asset.get("currency") or "USD",
                    "extreme of the previous {} bars".format(thresholds.breakout_window),
                ),
                fact_factory(
                    "price.last",
                    "Last close",
                    ind.last_close or 0,
                    asset.get("currency") or "USD",
                    "most recent stored close",
                ),
            ),
            thresholds={"breakout_window": thresholds.breakout_window},
        )

    # -- alerts -------------------------------------------------------------
    def _fire_alerts(self, signals: Sequence[Signal]) -> int:
        """Create alert events for rules that match, at most once per 6 hours."""
        rules = self.repos.alerts.rules()
        if not rules:
            return 0
        cutoff = to_iso(utcnow() - timedelta(hours=6))
        fired = 0
        for rule in rules:
            for signal in signals:
                if rule["signal_type"] != signal.signal_type:
                    continue
                if rule.get("asset_id") and int(rule["asset_id"]) != signal.asset_id:
                    continue
                if SEVERITY_ORDER.get(signal.severity, 0) < SEVERITY_ORDER.get(rule["min_severity"], 2):
                    continue
                if self.repos.alerts.has_recent_event(rule["id"], signal.asset_id, cutoff):
                    continue
                self.repos.alerts.record_event(
                    rule_id=rule["id"],
                    opportunity_id=None,
                    asset_id=signal.asset_id,
                    message=signal.headline,
                )
                fired += 1
        return fired

    @staticmethod
    def _severity(ratio: float) -> str:
        if ratio >= 1.6:
            return "high"
        if ratio >= 1.15:
            return "medium"
        return "low"
