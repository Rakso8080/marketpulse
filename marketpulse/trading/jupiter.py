"""Jupiter Swap v2 client.

Endpoint shapes verified against the current Jupiter developer docs:
GET /swap/v2/order returns a quote and an unsigned transaction when ``taker`` is
supplied; POST /swap/v2/execute takes the signed transaction plus the order's
requestId. We never retry an execute blindly: the requestId is the idempotency
key and a timeout is reconciled by signature.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

import requests

from marketpulse.config import Settings
from marketpulse.logging_setup import get_logger

log = get_logger("marketpulse.trading.jupiter")

BASE_URL = "https://api.jup.ag/swap/v2"
TOKEN_URL = "https://lite-api.jup.ag/tokens/v2/search"


class JupiterUnavailable(RuntimeError):
    pass


class JupiterError(RuntimeError):
    pass


class JupiterClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.session = requests.Session()
        self._last = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.settings.jupiter_api_key)

    def _headers(self) -> Dict[str, str]:
        if not self.settings.jupiter_api_key:
            raise JupiterUnavailable("JUPITER_API_KEY is not set; live quotes and execution are disabled")
        return {"x-api-key": self.settings.jupiter_api_key, "Accept": "application/json"}

    def _throttle(self) -> None:
        elapsed = time.time() - self._last
        if elapsed < 1.0:
            time.sleep(1.0 - elapsed)
        self._last = time.time()

    def token(self, mint: str) -> Optional[Dict[str, Any]]:
        """Resolve public token metadata from Jupiter's unauthenticated mirror."""
        self._throttle()
        try:
            response = self.session.get(
                TOKEN_URL,
                params={"query": mint},
                headers={"Accept": "application/json"},
                timeout=min(20.0, self.settings.request_timeout),
            )
        except requests.RequestException as exc:
            raise JupiterUnavailable("Jupiter token lookup is unreachable") from exc
        if response.status_code == 429:
            raise JupiterUnavailable("Jupiter rate limit reached during token lookup")
        if response.status_code >= 400:
            raise JupiterError("Jupiter token lookup returned HTTP {}".format(response.status_code))
        try:
            rows = response.json()
        except ValueError as exc:
            raise JupiterError("Jupiter token lookup returned non-JSON") from exc
        if not isinstance(rows, list):
            raise JupiterError("Jupiter token lookup returned an unexpected shape")
        for row in rows:
            if isinstance(row, dict) and str(row.get("id") or "") == mint:
                return row
        return None

    def order(
        self,
        *,
        input_mint: str,
        output_mint: str,
        amount: int,
        taker: Optional[str] = None,
        slippage_bps: int = 50,
    ) -> Dict[str, Any]:
        params = {
            "inputMint": input_mint,
            "outputMint": output_mint,
            "amount": str(int(amount)),
            "slippageBps": str(int(slippage_bps)),
            "swapMode": "ExactIn",
        }
        if taker:
            params["taker"] = taker
        self._throttle()
        try:
            response = self.session.get(
                BASE_URL + "/order",
                params=params,
                headers=self._headers(),
                timeout=min(30.0, self.settings.request_timeout + 10),
            )
        except requests.RequestException as exc:
            raise JupiterUnavailable("Jupiter is unreachable") from exc
        if response.status_code == 429:
            raise JupiterUnavailable("Jupiter rate limit reached; wait before retrying")
        if response.status_code >= 400:
            raise JupiterError("Jupiter /order returned HTTP {}: {}".format(response.status_code, response.text[:200]))
        try:
            body = response.json()
        except ValueError as exc:
            raise JupiterError("Jupiter /order returned non-JSON") from exc
        if not isinstance(body, dict):
            raise JupiterError("Jupiter /order returned an unexpected shape")
        return body

    def execute(self, *, signed_transaction: str, request_id: str) -> Dict[str, Any]:
        self._throttle()
        try:
            response = self.session.post(
                BASE_URL + "/execute",
                json={"signedTransaction": signed_transaction, "requestId": request_id},
                headers=self._headers(),
                timeout=60,
            )
        except requests.RequestException as exc:
            raise JupiterUnavailable("Jupiter execution request failed") from exc
        if response.status_code >= 400:
            raise JupiterError("Jupiter /execute returned HTTP {}: {}".format(response.status_code, response.text[:200]))
        try:
            body = response.json()
        except ValueError as exc:
            raise JupiterError("Jupiter /execute returned non-JSON") from exc
        return body if isinstance(body, dict) else {}

    def price(self, *, input_mint: str, output_mint: str, amount: int = 1_000_000, taker: Optional[str] = None) -> Optional[float]:
        body = self.order(input_mint=input_mint, output_mint=output_mint, amount=amount, taker=taker)
        try:
            return float(body.get("outAmount")) / float(amount)
        except (TypeError, ValueError, ZeroDivisionError):
            return None
