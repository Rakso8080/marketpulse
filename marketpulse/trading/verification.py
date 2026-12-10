"""Fail-closed token verification for the live Sniper path.

The static mint allowlist proves intent, not that the mint still behaves like a
tradeable token. Before an order can be quoted or signed, this module resolves
the exact mint on Solana and in Jupiter's public token metadata, then checks the
mint authorities, decimals, liquidity and 24-hour volume. A source failure is
reported as unavailable, not treated as a pass.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from marketpulse.config import Settings
from marketpulse.domain import to_iso
from marketpulse.trading.jupiter import JupiterError, JupiterUnavailable
from marketpulse.trading.models import asset_spec
from marketpulse.trading.solana import (
    TOKEN_2022_PROGRAM,
    TOKEN_PROGRAM,
    SolanaUnavailable,
)

SOURCES = ("solana-rpc", "jupiter-tokens-v2")


class TokenUnavailable(RuntimeError):
    """Verification could not be performed; live trading must stop."""


class TokenRejected(RuntimeError):
    """A resolved token failed one or more safety checks."""

    def __init__(
        self,
        reasons: List[str],
        *,
        checks: Optional[List[Dict[str, Any]]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        self.reasons = list(reasons)
        self.checks = checks or []
        self.metadata = metadata or {}
        super().__init__("; ".join(self.reasons) or "token verification failed")


class TokenVerifier:
    def __init__(self, settings: Settings, jupiter: Any, rpc: Any):
        self.settings = settings
        self.jupiter = jupiter
        self.rpc = rpc

    def verify(self, symbol: str, mint: str) -> Dict[str, Any]:
        spec = asset_spec(symbol)
        if not spec or spec["mint"] != mint:
            raise TokenRejected(["mint is not the configured allowlist mint"])
        symbol = spec["symbol"]

        checks: List[Dict[str, Any]] = []
        reasons: List[str] = []

        def check(name: str, passed: bool, detail: str, failure: str, **context: Any) -> None:
            checks.append({"name": name, "passed": bool(passed), "detail": detail, **context})
            if not passed:
                reasons.append(failure.format(**context))

        try:
            account = self.rpc.mint_info(mint)
        except SolanaUnavailable as exc:
            raise TokenUnavailable("on-chain mint lookup failed: {}".format(exc)) from exc
        check(
            "onchain_account",
            account is not None,
            "mint account exists on Solana",
            "mint account does not exist on Solana",
        )
        if account:
            check(
                "token_program",
                account.get("owner") in {TOKEN_PROGRAM, TOKEN_2022_PROGRAM},
                "mint is owned by an SPL token program",
                "mint is owned by {program}, not an SPL token program",
                program=account.get("owner"),
            )
            check(
                "mint_type",
                account.get("type") == "mint",
                "account is an SPL mint",
                "account is a {actual}, not an SPL mint",
                actual=account.get("type"),
            )
            check(
                "initialized",
                account.get("is_initialized") is True,
                "mint is initialized",
                "mint is not initialized",
            )
            check(
                "decimals",
                account.get("decimals") == spec["decimals"],
                "on-chain decimals match the allowlist",
                "on-chain decimals are {actual}, but the allowlist expects {expected}",
                expected=spec["decimals"],
                actual=account.get("decimals"),
            )
            check(
                "mint_authority",
                "mint_authority" in account and account.get("mint_authority") is None,
                "mint authority is disabled",
                "mint authority is enabled ({authority})",
                authority=account.get("mint_authority"),
            )
            check(
                "freeze_authority",
                "freeze_authority" in account and account.get("freeze_authority") is None,
                "freeze authority is disabled",
                "freeze authority is enabled ({authority})",
                authority=account.get("freeze_authority"),
            )

        try:
            token = self.jupiter.token(mint)
        except (JupiterUnavailable, JupiterError) as exc:
            raise TokenUnavailable("Jupiter token lookup failed: {}".format(exc)) from exc
        if not isinstance(token, dict):
            token = None
        check(
            "jupiter_record",
            token is not None,
            "Jupiter has a token record for this mint",
            "Jupiter has no token record for this mint",
        )
        if token:
            check(
                "jupiter_identity",
                str(token.get("id") or "") == mint,
                "Jupiter record matches the exact mint",
                "Jupiter record belongs to a different mint",
            )
            check(
                "jupiter_symbol",
                str(token.get("symbol") or "").upper() == symbol.upper(),
                "Jupiter symbol matches the allowlist",
                "Jupiter symbol {actual} does not match {expected}",
                expected=symbol,
                actual=token.get("symbol"),
            )
            check(
                "jupiter_decimals",
                token.get("decimals") == spec["decimals"],
                "Jupiter decimals match the allowlist",
                "Jupiter decimals are {actual}, but the allowlist expects {expected}",
                expected=spec["decimals"],
                actual=token.get("decimals"),
            )

            liquidity = _number(token.get("liquidity"))
            check(
                "liquidity",
                liquidity is not None and liquidity >= self.settings.token_min_liquidity_usd,
                "liquidity meets the configured minimum",
                "liquidity {liquidity_usd:,.0f} USD is below the {minimum_usd:,.0f} USD minimum"
                if liquidity is not None
                else "liquidity is unavailable from Jupiter",
                liquidity_usd=liquidity,
                minimum_usd=self.settings.token_min_liquidity_usd,
            )

            stats = token.get("stats24h") if isinstance(token.get("stats24h"), dict) else {}
            volume = _sum_numbers(stats.get("buyVolume"), stats.get("sellVolume"))
            check(
                "volume_24h",
                volume is not None and volume >= self.settings.token_min_volume_24h_usd,
                "24h volume meets the configured minimum",
                "24h volume {volume_24h_usd:,.0f} USD is below the {minimum_usd:,.0f} USD minimum"
                if volume is not None
                else "24h volume is unavailable from Jupiter",
                volume_24h_usd=volume,
                minimum_usd=self.settings.token_min_volume_24h_usd,
            )
        else:
            liquidity = None
            volume = None

        metadata = {
            "mint": mint,
            "symbol": (token or {}).get("symbol") or symbol,
            "name": (token or {}).get("name"),
            "decimals": (account or {}).get("decimals"),
            "liquidity_usd": liquidity,
            "volume_24h_usd": volume,
            "mint_authority": (account or {}).get("mint_authority"),
            "freeze_authority": (account or {}).get("freeze_authority"),
            "holder_count": (token or {}).get("holderCount"),
            "sources": list(SOURCES),
            "checked_at": to_iso(),
        }
        if reasons:
            raise TokenRejected(reasons, checks=checks, metadata=metadata)
        return {
            "verified": True,
            "symbol": symbol,
            "mint": mint,
            "checks": checks,
            "metadata": metadata,
            "thresholds": {
                "min_liquidity_usd": self.settings.token_min_liquidity_usd,
                "min_volume_24h_usd": self.settings.token_min_volume_24h_usd,
            },
        }


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _sum_numbers(*values: Any) -> Optional[float]:
    numbers = [_number(value) for value in values]
    if any(number is None for number in numbers):
        return None
    return sum(numbers)  # type: ignore[arg-type]
