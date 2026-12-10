"""Hard risk caps.

Every check is recorded, including failures. The engine is pure: it receives a
signal, a portfolio snapshot and a config, and returns an approved size or a
list of reasons. The live and paper paths call the same function. Paper is
sized by the configured risk budget with no order cap; live keeps the
operator's hard cap. Whichever constraint binds is reported in the checks.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from marketpulse.trading.models import (
    TRADABLE_SYMBOLS,
    Portfolio,
    RiskConfig,
    RiskDecision,
    SignalCandidate,
)

MIN_SCORE = 0.55
MIN_CONFIDENCE = 0.50
MIN_RR = 2.0


def live_size(size_usd: float, config: RiskConfig) -> float:
    """The operator's hard live cap. Live is never sized past it; paper is."""
    return min(float(size_usd), float(config.max_order_usd))


def evaluate(
    signal: SignalCandidate,
    portfolio: Portfolio,
    config: RiskConfig,
    *,
    mode: str = "paper",
    gate_passed: bool = True,
    quote_age_seconds: Optional[float] = None,
    price_impact_bps: Optional[float] = None,
) -> RiskDecision:
    checks = []

    def check(name: str, passed: bool, message: str, **context: Any) -> None:
        checks.append(
            {
                "name": name,
                "passed": bool(passed),
                "message": message,
                **{k: v for k, v in context.items() if v is not None},
            }
        )

    check("setup", signal.stop < signal.entry < signal.target, "stop < entry < target")
    check("rr", signal.rr >= MIN_RR, "reward/risk at least {}".format(MIN_RR), rr=round(signal.rr, 3))
    check(
        "score",
        signal.score >= MIN_SCORE,
        "setup score at least {}".format(MIN_SCORE),
        score=round(float(signal.score), 3),
    )
    check(
        "confidence",
        signal.confidence >= MIN_CONFIDENCE,
        "confidence at least {}".format(MIN_CONFIDENCE),
        confidence=round(float(signal.confidence), 3),
    )
    check("allowlist", signal.symbol in TRADABLE_SYMBOLS, "asset is on the mint allowlist")
    check("open_positions", portfolio.open_positions < config.max_positions, "maximum open positions", open=portfolio.open_positions, max=config.max_positions)
    check("duplicate", signal.symbol not in portfolio.open_symbols, "no second position in the same asset")
    check("gate", mode != "live" or gate_passed, "live mode requires current backtest and paper evidence")
    if quote_age_seconds is not None:
        check("fresh_quote", quote_age_seconds <= config.max_quote_age_seconds, "quote is fresh", age_seconds=round(quote_age_seconds, 1))
    if price_impact_bps is not None:
        check("price_impact", price_impact_bps <= config.max_price_impact_bps, "price impact is acceptable", impact_bps=round(price_impact_bps, 1))

    equity = max(0.0, float(portfolio.equity))
    start_equity = float(portfolio.day_start_equity or equity)
    loss_limit = start_equity * config.daily_loss_percent / 100.0
    check("daily_loss", portfolio.day_pnl > -loss_limit, "daily loss cap not reached", day_pnl=round(portfolio.day_pnl, 2), limit=round(-loss_limit, 2))
    check("equity", equity > 0, "account has equity")

    risk_per_unit = signal.entry - signal.stop
    risk_amount = equity * config.risk_percent / 100.0
    qty_by_risk = risk_amount / risk_per_unit if risk_per_unit > 0 else 0.0
    size_by_risk = qty_by_risk * signal.entry

    cash_cap = max(0.0, float(portfolio.cash) * 0.98)
    asset_cap = equity * config.max_asset_percent / 100.0
    invested_cap = max(0.0, equity * config.max_invested_percent / 100.0 - float(portfolio.invested))
    limits = (
        ("risk budget", size_by_risk),
        ("cash", cash_cap),
        ("asset cap", asset_cap),
        ("invested cap", invested_cap),
    )
    limited_by, size = min(limits, key=lambda item: item[1])
    if mode == "live":
        capped = live_size(size, config)
        if capped < size:
            limited_by = "live order cap"
        size = capped
    check(
        "size",
        size > 0,
        "order sized by {} at ${:,.2f}".format(limited_by, size),
        limited_by=limited_by,
    )
    check("min_order", size >= config.min_order_usd, "order is above the minimum", size=round(size, 2), minimum=config.min_order_usd)
    check("risk_size", size_by_risk > 0, "stop distance allows a position", size_by_risk=round(size_by_risk, 2))

    approved = all(item["passed"] for item in checks)
    final_size = size if approved else 0.0
    quantity = final_size / signal.entry if signal.entry > 0 else 0.0
    return RiskDecision(approved=approved, size_usd=round(final_size, 4), quantity=quantity, checks=checks)
