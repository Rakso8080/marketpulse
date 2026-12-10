"""Broker abstraction and the Jupiter live adapter.

Paper and live share the same ``SignalCandidate`` and risk decision. The live
adapter adds the parts that can lose money: a real quote, a signed Solana
transaction, balance checks and an exchange result. It refuses to act when a
precondition is missing rather than guessing.
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Dict, Optional

from marketpulse.config import Settings
from marketpulse.db.repositories import Repositories
from marketpulse.domain import to_iso
from marketpulse.logging_setup import get_logger
from marketpulse.trading.jupiter import JupiterClient, JupiterError, JupiterUnavailable
from marketpulse.trading.models import USDC_MINT, RiskConfig, asset_spec
from marketpulse.trading.solana import SolanaRPC, SolanaUnavailable
from marketpulse.trading.verification import TokenRejected, TokenUnavailable, TokenVerifier
from marketpulse.trading.wallets import WalletService, WalletUnavailable

log = get_logger("marketpulse.trading.execution")


class LiveUnavailable(RuntimeError):
    pass


class JupiterBroker:
    def __init__(
        self,
        settings: Settings,
        repos: Repositories,
        jupiter: JupiterClient,
        wallets: WalletService,
        rpc: SolanaRPC,
        verifier: Optional[Any] = None,
    ):
        self.settings = settings
        self.repos = repos
        self.jupiter = jupiter
        self.wallets = wallets
        self.rpc = rpc
        self.verifier = verifier or TokenVerifier(settings, jupiter, rpc)

    def _blocked(self, action: str, symbol: str, reason: str, *, kind: str = "order", context: Optional[Dict[str, Any]] = None) -> LiveUnavailable:
        self.repos.trading.add_event(
            kind=kind,
            level="error",
            mode="live",
            message="Live {} blocked: {}".format(action, reason),
            context={"action": action, "symbol": symbol, "reason": reason, **(context or {})},
        )
        return LiveUnavailable(reason)

    def _verify_token(self, action: str, symbol: str, spec: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return self.verifier.verify(symbol, spec["mint"])
        except TokenUnavailable as exc:
            raise self._blocked(
                action,
                symbol,
                "token verification unavailable: {}".format(exc),
                kind="verification",
                context={"status": "unavailable"},
            ) from exc
        except TokenRejected as exc:
            raise self._blocked(
                action,
                symbol,
                "token verification failed: {}".format(exc),
                kind="verification",
                context={"status": "rejected", "reasons": exc.reasons, "checks": exc.checks, "metadata": exc.metadata},
            ) from exc

    def _slippage(self, action: str, symbol: str, slippage_bps: int, config: RiskConfig) -> None:
        if slippage_bps < 0 or slippage_bps > config.max_slippage_bps:
            raise self._blocked(
                action,
                symbol,
                "slippage {} bps is outside the allowed range 0-{} bps".format(
                    slippage_bps, config.max_slippage_bps
                ),
                kind="risk",
                context={"slippage_bps": slippage_bps, "max_slippage_bps": config.max_slippage_bps},
            )

    def _check_quote(self, quote: Dict[str, Any], config: RiskConfig) -> None:
        raw_impact = quote.get("priceImpact")
        if raw_impact is None:
            raise JupiterError("Jupiter quote is missing priceImpact; refusing to sign")
        try:
            impact_bps = abs(float(raw_impact)) * 100.0
        except (TypeError, ValueError) as exc:
            raise JupiterError("Jupiter quote has an invalid priceImpact; refusing to sign") from exc
        if impact_bps > config.max_price_impact_bps:
            raise JupiterError(
                "price impact {:.1f} bps exceeds the {} bps limit".format(
                    impact_bps, config.max_price_impact_bps
                )
            )
        quote_slippage = quote.get("slippageBps")
        try:
            if quote_slippage is not None and int(quote_slippage) > config.max_slippage_bps:
                raise JupiterError(
                    "quote slippage {} bps exceeds the {} bps limit".format(
                        quote_slippage, config.max_slippage_bps
                    )
                )
        except (TypeError, ValueError) as exc:
            raise JupiterError("Jupiter quote has an invalid slippageBps; refusing to sign") from exc
        try:
            out_atomic = int(quote.get("outAmount") or "0")
            threshold_atomic = int(quote.get("otherAmountThreshold") or "0")
        except (TypeError, ValueError) as exc:
            raise JupiterError("Jupiter quote has invalid output amounts; refusing to sign") from exc
        if out_atomic <= 0 or threshold_atomic <= 0 or threshold_atomic > out_atomic:
            raise JupiterError("Jupiter quote has no valid minimum output; refusing to sign")
        implied_bps = (out_atomic - threshold_atomic) / out_atomic * 10_000.0
        if implied_bps > config.max_slippage_bps + 1.0:
            raise JupiterError(
                "quote minimum output implies {:.1f} bps of slippage, above the {} bps limit".format(
                    implied_bps, config.max_slippage_bps
                )
            )

    def _wallet(self) -> Dict[str, Any]:
        wallet = self.wallets.bot()
        if not wallet:
            raise LiveUnavailable("create the bot wallet first")
        if not self.jupiter.configured:
            raise LiveUnavailable("JUPITER_API_KEY is not set")
        return wallet

    def buy(
        self,
        signal: Dict[str, Any],
        size_usd: float,
        slippage_bps: int = 50,
        *,
        config: Optional[RiskConfig] = None,
    ) -> Dict[str, Any]:
        wallet = self._wallet()
        spec = asset_spec(signal.get("symbol"))
        if not spec or spec.get("stable"):
            raise LiveUnavailable("asset is not on the allowlist")
        config = config or RiskConfig()
        self._slippage("buy", spec["symbol"], slippage_bps, config)
        self._verify_token("buy", spec["symbol"], spec)
        amount = int(round(float(size_usd) * 1_000_000))
        client_id = "live-{}".format(uuid.uuid4().hex)
        order_id = self.repos.trading.create_order(
            {
                "client_id": client_id,
                "signal_id": signal.get("id"),
                "mode": "live",
                "venue": "jupiter",
                "side": "buy",
                "asset_id": signal.get("asset_id"),
                "symbol": spec["symbol"],
                "input_mint": USDC_MINT,
                "output_mint": spec["mint"],
                "amount_in": amount / 1_000_000,
                "status": "pending",
            }
        )
        try:
            quote = self.jupiter.order(
                input_mint=USDC_MINT,
                output_mint=spec["mint"],
                amount=amount,
                taker=wallet["address"],
                slippage_bps=slippage_bps,
            )
            transaction = quote.get("transaction")
            request_id = quote.get("requestId")
            if not transaction or not request_id:
                raise JupiterError(quote.get("errorMessage") or "Jupiter did not return a transaction")
            self._check_quote(quote, config)
            out_atomic = int(str(quote.get("outAmount") or "0"))
            self.repos.trading.update_order(
                order_id,
                quote_json=quote,
                expected_out=out_atomic / (10 ** spec["decimals"]),
                min_out=float(quote.get("otherAmountThreshold") or 0) / (10 ** spec["decimals"]),
                status="submitted",
                submitted_at=to_iso(),
            )
            signed = self.wallets.sign_transaction(transaction)
            result = self.jupiter.execute(
                signed_transaction=signed["signedTransaction"], request_id=request_id
            )
            signature = result.get("signature")
            if result.get("status") != "Success":
                raise JupiterError(result.get("error") or "Jupiter execution failed")
            received = float(result.get("totalOutputAmount") or out_atomic) / (10 ** spec["decimals"])
            fill_price = float(size_usd) / received if received > 0 else 0.0
            self.repos.trading.update_order(
                order_id,
                status="confirmed",
                tx_signature=signature,
                confirmed_at=to_iso(),
            )
            self.repos.trading.insert_fill(
                order_id=order_id,
                price=fill_price,
                quantity=received,
                fee_usd=0.0,
                slippage_bps=float(slippage_bps),
                tx_signature=signature,
            )
            position_id = self.repos.trading.open_position_live(
                asset_id=int(signal["asset_id"]),
                symbol=spec["symbol"],
                mint=spec["mint"],
                quantity=received,
                price=fill_price,
                stop=signal.get("stop"),
                target=signal.get("target"),
                signal_id=signal.get("id"),
                fee_usd=0.0,
            )
            return {
                "order_id": order_id,
                "position_id": position_id,
                "signature": signature,
                "quantity": received,
                "price": fill_price,
            }
        except (JupiterError, JupiterUnavailable, WalletUnavailable, SolanaUnavailable, ValueError) as exc:
            self.repos.trading.update_order(order_id, status="failed", error=str(exc)[:300])
            self.repos.trading.add_event(
                kind="order",
                level="error",
                mode="live",
                message="Live buy failed: {}".format(exc),
                context={"symbol": spec["symbol"], "size_usd": size_usd},
            )
            raise LiveUnavailable(str(exc)) from exc

    def sell(
        self,
        position: Dict[str, Any],
        reason: str,
        slippage_bps: int = 50,
        *,
        config: Optional[RiskConfig] = None,
    ) -> Dict[str, Any]:
        wallet = self._wallet()
        spec = asset_spec(position.get("symbol"))
        if not spec:
            raise LiveUnavailable("asset is not on the allowlist")
        config = config or RiskConfig()
        self._slippage("sell", spec["symbol"], slippage_bps, config)
        self._verify_token("sell", spec["symbol"], spec)
        quantity = float(position["quantity"])
        amount = int(round(quantity * (10 ** spec["decimals"])))
        if amount <= 0:
            raise LiveUnavailable("position is too small to sell")
        client_id = "live-{}".format(uuid.uuid4().hex)
        order_id = self.repos.trading.create_order(
            {
                "client_id": client_id,
                "signal_id": position.get("signal_id"),
                "mode": "live",
                "venue": "jupiter",
                "side": "sell",
                "asset_id": position.get("asset_id"),
                "symbol": spec["symbol"],
                "input_mint": spec["mint"],
                "output_mint": USDC_MINT,
                "amount_in": quantity,
                "status": "pending",
            }
        )
        try:
            quote = self.jupiter.order(
                input_mint=spec["mint"],
                output_mint=USDC_MINT,
                amount=amount,
                taker=wallet["address"],
                slippage_bps=slippage_bps,
            )
            transaction = quote.get("transaction")
            request_id = quote.get("requestId")
            if not transaction or not request_id:
                raise JupiterError(quote.get("errorMessage") or "Jupiter did not return a transaction")
            self._check_quote(quote, config)
            self.repos.trading.update_order(
                order_id,
                quote_json=quote,
                status="submitted",
                submitted_at=to_iso(),
            )
            signed = self.wallets.sign_transaction(transaction)
            result = self.jupiter.execute(
                signed_transaction=signed["signedTransaction"], request_id=request_id
            )
            if result.get("status") != "Success":
                raise JupiterError(result.get("error") or "Jupiter execution failed")
            signature = result.get("signature")
            received = float(result.get("totalOutputAmount") or quote.get("outAmount") or 0) / 1_000_000
            exit_price = received / quantity if quantity > 0 else 0.0
            pnl = received - float(position["avg_entry"]) * quantity - float(position.get("fees_usd") or 0)
            self.repos.trading.update_order(
                order_id,
                status="confirmed",
                tx_signature=signature,
                confirmed_at=to_iso(),
            )
            self.repos.trading.insert_fill(
                order_id=order_id,
                price=exit_price,
                quantity=quantity,
                fee_usd=0.0,
                slippage_bps=float(slippage_bps),
                tx_signature=signature,
            )
            self.repos.trading.close_position(
                int(position["id"]),
                exit_price=exit_price,
                realized_pnl=pnl,
                reason=reason,
            )
            return {"order_id": order_id, "signature": signature, "pnl": pnl, "proceeds": received}
        except (JupiterError, JupiterUnavailable, WalletUnavailable, SolanaUnavailable, ValueError) as exc:
            self.repos.trading.update_order(order_id, status="failed", error=str(exc)[:300])
            self.repos.trading.add_event(
                kind="order",
                level="error",
                mode="live",
                message="Live sell failed: {}".format(exc),
                context={"symbol": spec["symbol"]},
            )
            raise LiveUnavailable(str(exc)) from exc

    def confirm(self, signature: str, timeout: float = 20.0) -> Optional[Dict[str, Any]]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            result = self.rpc.transaction(signature)
            if result:
                return result
            time.sleep(2)
        return None
