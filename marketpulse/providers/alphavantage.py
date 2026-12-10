"""Alpha Vantage free tier for US equities/ETFs. Optional: requires an API key.

The free key is limited to 25 requests/day. MarketPulse enforces that budget
before sending anything, and treats the 200-with-"Note" responses that Alpha
Vantage uses for quota errors as a clean degradation rather than a crash.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from marketpulse.domain import BarRecord, QuoteRecord, to_epoch
from marketpulse.logging_setup import get_logger
from marketpulse.providers.base import BaseProvider
from marketpulse.providers.http import ProviderUnavailable, RateLimited

log = get_logger("marketpulse.provider.alphavantage")

BASE_URL = "https://www.alphavantage.co/query"


class AlphaVantageProvider(BaseProvider):
    slug = "alphavantage"
    name = "Alpha Vantage"
    category = "equities"
    requires_key = True
    docs_url = "https://www.alphavantage.co/documentation/"

    def limits(self) -> tuple:
        return (
            "Free tier: 25 requests/day and 5 requests/minute.",
            "MarketPulse stops at 25 calls per UTC day; set ALPHA_VANTAGE_API_KEY to enable.",
            "Without a key this provider reports 'unavailable' and no request is made.",
        )

    def notes(self) -> tuple:
        return (
            "Daily bars are split/dividend-unadjusted (TIME_SERIES_DAILY).",
            "Free tier does not include real-time quotes; values are delayed.",
        )

    def _call(self, params: Dict[str, Any]) -> Dict[str, Any]:
        self.require_available()
        payload = self.fetcher.get_json(
            self.slug,
            BASE_URL,
            params=params,
            ttl=self.settings.cache_ttls.get("alphavantage", 900),
        )
        if not isinstance(payload, dict):
            raise ProviderUnavailable("Alpha Vantage returned an unexpected payload", provider=self.slug)
        # Alpha Vantage signals quota and key problems with HTTP 200 + a message.
        for key in ("Error Message", "Note", "Information"):
            message = payload.get(key)
            if not message:
                continue
            text = str(message)
            if key == "Error Message" or "invalid" in text.lower() or "apikey" in text.lower():
                raise ProviderUnavailable(
                    "Alpha Vantage rejected the request: {}".format(text[:200]),
                    provider=self.slug,
                )
            raise RateLimited(
                "Alpha Vantage free-tier limit reached: {}".format(text[:200]),
                provider=self.slug,
            )
        return payload

    def daily_bars(self, symbol: str, outputsize: str = "compact") -> List[BarRecord]:
        data = self._call(
            {
                "function": "TIME_SERIES_DAILY",
                "symbol": symbol.upper(),
                "outputsize": outputsize,
                "datatype": "json",
                "apikey": self.settings.alpha_vantage_key,
            }
        )
        series = data.get("Time Series (Daily)")
        if not isinstance(series, dict):
            raise ProviderUnavailable(
                "Alpha Vantage returned no daily series for {}".format(symbol), provider=self.slug
            )
        bars: List[BarRecord] = []
        for date_str, row in series.items():
            if not isinstance(row, dict):
                continue
            try:
                moment = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                close = float(row["4. close"])
            except (KeyError, TypeError, ValueError):
                continue
            if close <= 0:
                continue
            bars.append(
                BarRecord(
                    ts=to_epoch(moment) or 0,
                    open=_float(row.get("1. open")),
                    high=_float(row.get("2. high")),
                    low=_float(row.get("3. low")),
                    close=close,
                    volume=_float(row.get("5. volume")),
                    source="alphavantage",
                )
            )
        bars.sort(key=lambda b: b.ts)
        return bars

    def global_quote(self, symbol: str) -> Optional[QuoteRecord]:
        data = self._call(
            {
                "function": "GLOBAL_QUOTE",
                "symbol": symbol.upper(),
                "datatype": "json",
                "apikey": self.settings.alpha_vantage_key,
            }
        )
        row = data.get("Global Quote") or {}
        price = _float(row.get("05. price"))
        if not price:
            return None
        trading_day = row.get("07. latest trading day")
        ts: Optional[int] = None
        if trading_day:
            try:
                ts = to_epoch(
                    datetime.strptime(str(trading_day), "%Y-%m-%d").replace(tzinfo=timezone.utc)
                )
            except ValueError:
                ts = None
        change_raw = str(row.get("10. change percent") or "").replace("%", "").strip()
        return QuoteRecord(
            price=price,
            source_ts=ts or int(datetime.now(timezone.utc).timestamp()),
            source=self.slug,
            volume=_float(row.get("06. volume")),
            change_pct=_float(change_raw),
        )


def _float(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
