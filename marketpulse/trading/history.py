"""Long daily history for backtests.

CoinGecko's free daily endpoint is short; Binance's public market-data mirror
caps each request at 1000 daily candles, so this service pages backwards to the
requested span without an account. It writes those bars into the same
``price_bars`` table the charts use, so a backtest can state its real coverage
instead of pretending 180 days is a sample.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence

from marketpulse.config import Settings
from marketpulse.db.repositories import Repositories
from marketpulse.domain import AssetRecord, BarRecord, QuoteRecord
from marketpulse.logging_setup import get_logger
from marketpulse.providers import CachedFetcher, FetchError
from marketpulse.trading.models import TRADABLE_SYMBOLS, asset_spec

log = get_logger("marketpulse.trading.history")

BINANCE_URL = "https://data-api.binance.vision/api/v3/klines"
BINANCE_TICKER_URL = "https://data-api.binance.vision/api/v3/ticker/24hr"

# The regime's primary series is not tradable, so it is not in ASSETS and the
# normal backfill would never touch it. A short window updates the series
# without rewriting the older bars the regime already has.
REGIME_SERIES = (
    {"symbol": "BTC", "name": "Bitcoin", "external_id": "bitcoin", "binance_symbol": "BTCUSDT"},
)
REGIME_WINDOW = 120


class HistoryService:
    def __init__(self, settings: Settings, repos: Repositories, fetcher: CachedFetcher):
        self.settings = settings
        self.repos = repos
        self.fetcher = fetcher

    def backfill(self, symbols: Optional[Sequence[str]] = None, limit: int = 2000) -> Dict[str, Any]:
        # Default to every tradable asset. Binance pairs get paged daily bars;
        # assets without a pair, such as JitoSOL, use the CoinGecko fallback.
        default = list(TRADABLE_SYMBOLS)
        results = []
        for symbol in symbols or default:
            spec = asset_spec(symbol)
            if not spec:
                continue
            results.append(self._one(spec["symbol"], spec, limit))
        return {
            "results": results,
            "written": sum(r.get("bars", 0) for r in results),
            "sources": sorted({r["source"] for r in results if r.get("source")}),
        }

    def refresh_regime(self, limit: int = REGIME_WINDOW) -> List[Dict[str, Any]]:
        """Refresh the regime's primary daily series for a deliberate backfill.

        This is the only writer of the regime series. It is called by the desk's
        backfill action, never by a scan: scans read whatever is stored, so a
        slow or unreachable provider can make the snapshot stale but cannot
        make a scan wait. Failures leave the stored series untouched.
        """
        results = []
        for spec in REGIME_SERIES:
            asset_id = self._asset(spec["symbol"], spec)
            pair = spec.get("binance_symbol") or ""
            try:
                bars = self._binance_bars(pair, limit)
                written = self.repos.prices.upsert_bars(asset_id, bars)
                results.append(
                    {
                        "symbol": spec["symbol"],
                        "asset_id": asset_id,
                        "source": "binance",
                        "bars": written,
                        "first_ts": bars[0].ts if bars else None,
                        "last_ts": bars[-1].ts if bars else None,
                    }
                )
            except (FetchError, ValueError, TypeError) as exc:
                log.warning("regime history failed for %s: %s", pair, exc)
                results.append(
                    {
                        "symbol": spec["symbol"],
                        "asset_id": asset_id,
                        "source": None,
                        "bars": 0,
                        "error": str(exc),
                    }
                )
        return results

    def refresh_quotes(self, symbols: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """Refresh the Sniper universe from Binance's public 24h ticker.

        One request serves every allowlisted pair, so a scan does not spend a
        provider call per symbol. Failures leave the stored quotes untouched;
        the scan still runs and risk will report a missing or stale quote.
        """
        pairs: Dict[str, Dict[str, Any]] = {}
        for symbol in symbols or TRADABLE_SYMBOLS:
            spec = asset_spec(symbol)
            pair = (spec or {}).get("binance_symbol")
            if pair:
                pairs[pair] = spec
        if not pairs:
            return {"updated": [], "source": "binance"}
        try:
            rows = self.fetcher.get_json(
                "binance",
                BINANCE_TICKER_URL,
                params={"symbols": json.dumps(list(pairs), separators=(",", ":"))},
                ttl=15,
            )
        except (FetchError, ValueError, TypeError) as exc:
            log.warning("binance quote refresh failed: %s", exc)
            return {"updated": [], "source": "binance", "error": str(exc)}
        if isinstance(rows, dict):
            rows = [rows]
        updated = []
        for row in rows if isinstance(rows, list) else []:
            spec = pairs.get(str(row.get("symbol") or ""))
            try:
                price = float(row["lastPrice"])
            except (KeyError, TypeError, ValueError):
                continue
            if not spec or price <= 0:
                continue
            symbol = spec["symbol"]
            self.repos.prices.upsert_quote(
                self._asset(symbol, spec),
                QuoteRecord(
                    price=price,
                    source_ts=int(row.get("closeTime") or 0) // 1000,
                    source="binance",
                    volume=float(row.get("quoteVolume") or 0) or None,
                    change_pct=float(row.get("priceChangePercent") or 0),
                ),
            )
            updated.append(symbol)
        return {"updated": updated, "source": "binance"}

    def _asset(self, symbol: str, spec: Dict[str, Any]) -> int:
        existing = self.repos.assets.find_by_symbol(symbol, "crypto")
        if existing:
            return int(existing["id"])
        return self.repos.assets.upsert(
            AssetRecord(
                symbol=symbol,
                name=spec["name"],
                kind="crypto",
                provider="coingecko",
                external_id=spec["external_id"],
            )
        )

    def _binance_bars(self, pair: str, limit: int) -> List[BarRecord]:
        """Page backwards through Binance's 1000-candle cap."""
        remaining = max(1, int(limit))
        end_time: Optional[int] = None
        pages: List[List[Any]] = []
        while remaining > 0:
            params: Dict[str, Any] = {
                "symbol": pair,
                "interval": "1d",
                "limit": min(1000, remaining),
            }
            if end_time is not None:
                params["endTime"] = end_time
            page = self.fetcher.get_json("binance", BINANCE_URL, params=params, ttl=3600)
            if not isinstance(page, list) or not page:
                break
            pages.append(page)
            if len(page) < 1000:
                break
            remaining -= len(page)
            end_time = int(page[0][0]) - 1
        by_ts: Dict[int, BarRecord] = {}
        for page in reversed(pages):
            for row in page:
                if not isinstance(row, list) or len(row) < 6:
                    continue
                ts = int(row[0]) // 1000
                by_ts[ts] = BarRecord(
                    ts=ts,
                    open=float(row[1]),
                    high=float(row[2]),
                    low=float(row[3]),
                    close=float(row[4]),
                    volume=float(row[5]),
                    source="binance",
                )
        ordered = [by_ts[ts] for ts in sorted(by_ts)]
        return ordered[-int(limit):]

    def _one(self, symbol: str, spec: Dict[str, Any], limit: int) -> Dict[str, Any]:
        asset_id = self._asset(symbol, spec)
        pair = spec.get("binance_symbol") or ""
        if pair:
            try:
                bars = self._binance_bars(pair, limit)
                written = self.repos.prices.upsert_bars(asset_id, bars)
                return {
                    "symbol": symbol,
                    "asset_id": asset_id,
                    "source": "binance",
                    "bars": written,
                    "first_ts": bars[0].ts if bars else None,
                    "last_ts": bars[-1].ts if bars else None,
                }
            except (FetchError, ValueError, TypeError) as exc:
                log.warning("binance history failed for %s: %s", pair, exc)
        return self._coingecko(symbol, asset_id, spec)

    def _coingecko(self, symbol: str, asset_id: int, spec: Dict[str, Any]) -> Dict[str, Any]:
        try:
            from marketpulse.providers import CoinGeckoProvider

            provider = CoinGeckoProvider(self.settings, self.fetcher)
            bars = provider.fetch_history(spec["external_id"], days=365)
            written = self.repos.prices.upsert_bars(asset_id, bars)
            return {
                "symbol": symbol,
                "asset_id": asset_id,
                "source": "coingecko",
                "bars": written,
                "first_ts": bars[0].ts if bars else None,
                "last_ts": bars[-1].ts if bars else None,
            }
        except Exception as exc:  # provider failure must not break the desk
            return {
                "symbol": symbol,
                "asset_id": asset_id,
                "source": None,
                "bars": 0,
                "error": str(exc),
            }
