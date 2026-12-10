"""CoinGecko public API: crypto quotes and daily history. No key required."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from marketpulse.domain import AssetRecord, BarRecord, QuoteRecord, parse_iso, to_epoch
from marketpulse.logging_setup import get_logger
from marketpulse.providers.base import BaseProvider, MarketObservation
from marketpulse.providers.http import FetchError

log = get_logger("marketpulse.provider.coingecko")

BASE_URL = "https://api.coingecko.com/api/v3"


def _num(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


class CoinGeckoProvider(BaseProvider):
    slug = "coingecko"
    name = "CoinGecko"
    category = "crypto"
    requires_key = False
    docs_url = "https://docs.coingecko.com/reference/introduction"

    def limits(self) -> tuple:
        return (
            "Public API without a key: roughly 5-15 calls/minute, 10k calls/month.",
            "MarketPulse self-limits to 5 calls/minute, paces requests, and caches responses.",
            "Set COINGECKO_DEMO_API_KEY for a marginally higher demo allowance.",
        )

    def notes(self) -> tuple:
        return (
            "Prices are aggregated across exchanges, not a single venue.",
            "Daily history is derived from spot samples; it is close-only, not OHLC.",
        )

    def _headers(self) -> Dict[str, str]:
        if self.settings.coingecko_demo_key:
            return {"x-cg-demo-api-key": self.settings.coingecko_demo_key}
        return {}

    def fetch_markets(
        self,
        ids: Optional[Sequence[str]] = None,
        vs_currency: str = "usd",
        per_page: Optional[int] = None,
    ) -> List[MarketObservation]:
        """One request returns metadata and the latest quote for every asset."""
        self.require_available()
        params: Dict[str, Any] = {
            "vs_currency": vs_currency,
            "order": "market_cap_desc",
            "per_page": int(per_page or max(len(ids or []) or 50, 1)),
            "page": 1,
            "sparkline": "false",
            "price_change_percentage": "24h",
            "locale": "en",
        }
        if ids:
            params["ids"] = ",".join(ids)

        payload = self.fetcher.get_json(
            self.slug,
            BASE_URL + "/coins/markets",
            params=params,
            ttl=self.settings.cache_ttls.get("coingecko", 120),
            headers=self._headers(),
        )
        if not isinstance(payload, list):
            raise FetchError("CoinGecko /coins/markets returned an unexpected shape", provider=self.slug)
        if not payload:
            log.warning("CoinGecko returned no markets for ids=%s", ids)

        observations: List[MarketObservation] = []
        for row in payload:
            if not isinstance(row, dict):
                continue
            price = _num(row.get("current_price"))
            external_id = str(row.get("id") or "").strip()
            symbol = str(row.get("symbol") or "").strip().upper()
            if not external_id or not symbol or price is None or price <= 0:
                log.debug("skipping CoinGecko row without usable price: %s", row.get("id"))
                continue
            observed_at = parse_iso(row.get("last_updated")) or datetime.now(timezone.utc)
            metadata = {
                "coingecko_id": external_id,
                "market_cap_rank": row.get("market_cap_rank"),
                "image": row.get("image"),
                "circulating_supply": row.get("circulating_supply"),
                "total_supply": row.get("total_supply"),
            }
            quote = QuoteRecord(
                price=price,
                source_ts=to_epoch(observed_at) or 0,
                source=self.slug,
                volume=_num(row.get("total_volume")),
                change_pct=_num(row.get("price_change_percentage_24h")),
                market_cap=_num(row.get("market_cap")),
            )
            asset = AssetRecord(
                symbol=symbol,
                name=str(row.get("name") or symbol),
                kind="crypto",
                provider=self.slug,
                external_id=external_id,
                currency=vs_currency.upper(),
                metadata=metadata,
            )
            observations.append(MarketObservation(asset=asset, quote=quote))
        return observations

    def fetch_history(
        self, external_id: str, days: Optional[int] = None, vs_currency: str = "usd"
    ) -> List[BarRecord]:
        self.require_available()
        days = int(days or self.settings.crypto_history_days)
        payload = self.fetcher.get_json(
            self.slug,
            "{}/coins/{}/market_chart".format(BASE_URL, external_id),
            params={"vs_currency": vs_currency, "days": days},
            ttl=self.settings.cache_ttls.get("coingecko_history", 900),
            headers=self._headers(),
        )
        if not isinstance(payload, dict):
            raise FetchError(
                "CoinGecko /market_chart returned an unexpected shape for {}".format(external_id),
                provider=self.slug,
            )
        prices = payload.get("prices") or []
        volumes = payload.get("total_volumes") or []
        return self._to_daily_bars(prices, volumes)

    @staticmethod
    def _to_daily_bars(prices: Sequence[Any], volumes: Sequence[Any]) -> List[BarRecord]:
        """Collapse timestamped spot samples into UTC calendar-day close bars.

        Volume is taken from the last sample of the day rather than summed,
        because the API reports a rolling 24h figure.
        """
        by_day: Dict[int, Dict[str, Any]] = {}
        for point in prices:
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                continue
            try:
                ts_ms = int(point[0])
                price = float(point[1])
            except (TypeError, ValueError):
                continue
            if price <= 0:
                continue
            day = ts_ms // 1000 // 86400
            bucket = by_day.setdefault(day, {"samples": [], "volume": None})
            bucket["samples"].append(price)

        for point in volumes:
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                continue
            try:
                day = int(point[0]) // 1000 // 86400
                volume = float(point[1])
            except (TypeError, ValueError):
                continue
            if day in by_day:
                by_day[day]["volume"] = volume

        bars: List[BarRecord] = []
        for day in sorted(by_day):
            bucket = by_day[day]
            samples = bucket["samples"]
            if not samples:
                continue
            bars.append(
                BarRecord(
                    ts=day * 86400,
                    close=samples[-1],
                    open=samples[0],
                    high=max(samples),
                    low=min(samples),
                    volume=bucket["volume"],
                    source="coingecko",
                )
            )
        return bars
