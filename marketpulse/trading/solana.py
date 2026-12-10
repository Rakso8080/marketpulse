"""Read-only Solana RPC helpers.

No private key ever reaches this module. It answers balance and confirmation
questions for the UI and for pre-trade checks.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import requests

from marketpulse.config import Settings
from marketpulse.trading.models import USDC_MINT

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"


class SolanaUnavailable(RuntimeError):
    pass


class SolanaRPC:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.session = requests.Session()

    def _call(self, method: str, params: List[Any]) -> Any:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        try:
            response = self.session.post(
                self.settings.rpc_url,
                json=payload,
                timeout=min(20.0, self.settings.request_timeout),
                headers={"Accept": "application/json"},
            )
        except requests.RequestException as exc:
            raise SolanaUnavailable("Solana RPC is unreachable") from exc
        if response.status_code >= 400:
            raise SolanaUnavailable("Solana RPC returned HTTP {}".format(response.status_code))
        try:
            body = response.json()
        except ValueError as exc:
            raise SolanaUnavailable("Solana RPC returned non-JSON") from exc
        if body.get("error"):
            raise SolanaUnavailable(str(body["error"].get("message") or "RPC error"))
        return body.get("result")

    def balances(self, address: str) -> Dict[str, Any]:
        lamports = self._call("getBalance", [address, {"commitment": "confirmed"}])
        tokens: List[Dict[str, Any]] = []
        for program in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
            try:
                result = self._call(
                    "getTokenAccountsByOwner",
                    [address, {"programId": program}, {"encoding": "jsonParsed", "commitment": "confirmed"}],
                )
            except SolanaUnavailable:
                continue
            for item in (result or {}).get("value", []):
                info = ((item.get("account") or {}).get("data") or {}).get("parsed", {}).get("info", {})
                amount = (info.get("tokenAmount") or {}).get("uiAmount")
                mint = info.get("mint")
                if mint and amount:
                    tokens.append({"mint": mint, "amount": float(amount)})
        sol = float((lamports or {}).get("value") or 0) / 1_000_000_000
        usdc = sum(t["amount"] for t in tokens if t["mint"] == USDC_MINT)
        return {
            "address": address,
            "sol": round(sol, 6),
            "usdc": round(usdc, 6),
            "tokens": tokens,
            "rpc": "helius" if "helius" in self.settings.rpc_url else "public",
        }

    def mint_info(self, mint: str) -> Optional[Dict[str, Any]]:
        """Return parsed mint account fields, or ``None`` when the account is absent."""
        result = self._call(
            "getAccountInfo",
            [mint, {"encoding": "jsonParsed", "commitment": "confirmed"}],
        )
        value = (result or {}).get("value")
        if not value:
            return None
        parsed = (value.get("data") or {}).get("parsed") or {}
        info = parsed.get("info") or {}
        if not parsed.get("type"):
            raise SolanaUnavailable("Solana RPC returned an unparsed mint account")
        return {
            "owner": value.get("owner"),
            "type": parsed.get("type"),
            "decimals": info.get("decimals"),
            "mint_authority": info.get("mintAuthority"),
            "freeze_authority": info.get("freezeAuthority"),
            "is_initialized": info.get("isInitialized"),
            "supply": info.get("supply"),
        }

    def transaction(self, signature: str) -> Optional[Dict[str, Any]]:
        result = self._call(
            "getTransaction",
            [signature, {"encoding": "json", "maxSupportedTransactionVersion": 0, "commitment": "confirmed"}],
        )
        if not result:
            return None
        return {
            "signature": signature,
            "slot": result.get("slot"),
            "err": result.get("meta", {}).get("err"),
        }
