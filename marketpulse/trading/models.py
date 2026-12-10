"""Trading domain types and the hard asset allowlist.

Only mints listed here can ever be traded. Symbols are display names; the mint
address is the identity the execution path checks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SOL_MINT = "So11111111111111111111111111111111111111112"

# Conservative blue-chip set. Market cap alone is not enough: each of these has
# a long trading history and a verified Jupiter token record.
ASSETS: Dict[str, Dict[str, Any]] = {
    "SOL": {
        "symbol": "SOL",
        "name": "Solana",
        "mint": SOL_MINT,
        "decimals": 9,
        "external_id": "solana",
        "binance_symbol": "SOLUSDT",
        "cmc_slug": "solana",
    },
    "USDC": {
        "symbol": "USDC",
        "name": "USD Coin",
        "mint": USDC_MINT,
        "decimals": 6,
        "external_id": "usd-coin",
        "binance_symbol": "USDCUSDT",
        "stable": True,
    },
    "JUP": {
        "symbol": "JUP",
        "name": "Jupiter",
        "mint": "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",
        "decimals": 6,
        "external_id": "jupiter-exchange-solana",
        "binance_symbol": "JUPUSDT",
        "cmc_slug": "jupiter",
    },
    "JitoSOL": {
        "symbol": "JitoSOL",
        "name": "Jito Staked SOL",
        "mint": "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn",
        "decimals": 9,
        "external_id": "jito-staked-sol",
        "binance_symbol": "",
        "cmc_slug": "jito-staked-sol",
        # Research/backtest only: the live token verifier refuses this mint
        # because its mint authority is still active. It must never count
        # toward promotion paper evidence.
        "live_eligible": False,
    },
    "PYTH": {
        "symbol": "PYTH",
        "name": "Pyth Network",
        "mint": "HZ1JovNiVvGrGNiiYvEozEVgZ58xaU3RKwX8eACQBCt3",
        "decimals": 6,
        "external_id": "pyth-network",
        "binance_symbol": "PYTHUSDT",
        "cmc_slug": "pyth-network",
    },
    # JTO is the only additional blue-chip that passes the desk's token policy:
    # mint and freeze authorities are both disabled and Jupiter reports enough
    # liquidity and volume. cbBTC and wETH are not in this table; the verifier
    # refuses symbols outside it before it can produce evidence for either.
    "JTO": {
        "symbol": "JTO",
        "name": "Jito",
        "mint": "jtojtomepa8beP8AuQc6eXt5FriJwfFMwQx2v2f9mCL",
        "decimals": 9,
        "external_id": "jito",
        "binance_symbol": "JTOUSDT",
        "cmc_slug": "jito",
    },
    "RAY": {
        "symbol": "RAY",
        "name": "Raydium",
        "mint": "4k3Dyjzvzp8eMZWUXbBCjEvwSkkk59S5iCNLY3QrkX6R",
        "decimals": 6,
        "external_id": "raydium",
        "binance_symbol": "RAYUSDT",
        "cmc_slug": "raydium",
    },
}

TRADABLE_SYMBOLS = tuple(s for s in ASSETS if not ASSETS[s].get("stable"))
LIVE_SYMBOLS = tuple(s for s in TRADABLE_SYMBOLS if ASSETS[s].get("live_eligible", True))

# Symbols are case-insensitive on input but keep their canonical display form:
# ``JitoSOL`` must resolve without rewriting stored symbols to ``JITOSOL``.
ASSETS_BY_UPPER = {symbol.upper(): spec for symbol, spec in ASSETS.items()}


def asset_spec(symbol: str) -> Optional[Dict[str, Any]]:
    return ASSETS_BY_UPPER.get(str(symbol or "").upper())


def asset(symbol: str) -> Dict[str, Any]:
    return ASSETS_BY_UPPER[str(symbol).upper()]


def is_allowed_mint(mint: str) -> bool:
    return any(spec["mint"] == mint for spec in ASSETS.values())


def fact(
    key: str,
    label: str,
    value: Any,
    unit: Optional[str] = None,
    formula: Optional[str] = None,
) -> Dict[str, Any]:
    """One reproducible input behind a signal, shown in the hub and the report."""
    return {
        "key": key,
        "label": label,
        "value": round(value, 6) if isinstance(value, float) else value,
        "unit": unit,
        "formula": formula,
        "verified": True,
    }


@dataclass(frozen=True)
class Regime:
    """The market filter every regime-dependent rule reads, resolved at one bar.

    ``source`` is the series actually used: BTC when it has enough bars at that
    bar, otherwise SOL as a labelled proxy. ``available`` False means neither
    series had enough history; ``risk_off`` is then True so a regime-dependent
    setup never fires on missing data. The lab and the desk both build this
    through :class:`marketpulse.trading.regime.RegimeSeries`.
    """

    source: Optional[str] = None
    proxy: bool = False
    available: bool = False
    trend: str = "unavailable"
    change_20d_pct: Optional[float] = None
    slope_20d_pct: Optional[float] = None
    close: Optional[float] = None
    bars: int = 0
    as_of: Optional[int] = None
    reason: Optional[str] = None

    @property
    def risk_off(self) -> bool:
        if not self.available:
            return True
        return self.trend == "down" or (self.change_20d_pct or 0.0) <= -10.0

    @property
    def label(self) -> str:
        if not self.available:
            return "unavailable"
        return "{} {}{}".format(self.source, self.trend, " (proxy)" if self.proxy else "")

    @classmethod
    def unavailable(cls, reason: str, as_of: Optional[int] = None) -> "Regime":
        return cls(reason=reason, as_of=as_of)

    def facts(self) -> List[Dict[str, Any]]:
        return [
            fact("regime", "Market regime", self.label, None, "BTC, or a labelled SOL proxy; unavailable fails closed"),
            fact("regime_trend", "Regime trend", self.trend, None, "close vs SMA20/SMA50 and 20-day slope"),
            fact("regime_change20", "Regime 20-day change", self.change_20d_pct, "%", "regime close / close 20 bars ago - 1"),
        ]

    def to_dict(self) -> Dict[str, Any]:
        def rounded(value: Optional[float]) -> Optional[float]:
            return round(value, 4) if value is not None else None

        return {
            "source": self.source,
            "proxy": self.proxy,
            "available": self.available,
            "trend": self.trend,
            "change_20d_pct": rounded(self.change_20d_pct),
            "slope_20d_pct": rounded(self.slope_20d_pct),
            "close": rounded(self.close),
            "bars": self.bars,
            "as_of": self.as_of,
            "risk_off": self.risk_off,
            "label": self.label,
            "reason": self.reason,
        }


@dataclass
class SignalCandidate:
    symbol: str
    asset_id: int
    strategy: str
    direction: str
    score: float
    entry: float
    stop: float
    target: float
    rr: float
    confidence: float
    facts: List[Dict[str, Any]] = field(default_factory=list)
    evidence: List[Dict[str, Any]] = field(default_factory=list)
    bar_ts: Optional[int] = None
    liquidity_usd: Optional[float] = None
    exit_sma: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "asset_id": self.asset_id,
            "strategy": self.strategy,
            "direction": self.direction,
            "score": round(float(self.score), 3),
            "entry": round(float(self.entry), 8),
            "stop": round(float(self.stop), 8),
            "target": round(float(self.target), 8),
            "rr": round(float(self.rr), 3),
            "confidence": round(float(self.confidence), 3),
            "facts": self.facts,
            "evidence": self.evidence,
            "bar_ts": self.bar_ts,
            "liquidity_usd": self.liquidity_usd,
            "exit_sma": self.exit_sma,
        }


@dataclass
class RiskConfig:
    risk_percent: float = 0.5
    daily_loss_percent: float = 2.0
    max_positions: int = 3
    max_asset_percent: float = 20.0
    max_invested_percent: float = 60.0
    max_order_usd: float = 100.0
    slippage_bps: int = 50
    max_slippage_bps: int = 100
    min_order_usd: float = 10.0
    max_price_impact_bps: float = 50.0
    max_quote_age_seconds: int = 300

    @classmethod
    def from_state(cls, state: Dict[str, Any]) -> "RiskConfig":
        return cls(
            risk_percent=float(state.get("risk_percent") or 0.5),
            daily_loss_percent=float(state.get("daily_loss_percent") or 2.0),
            max_positions=int(state.get("max_positions") or 3),
            max_asset_percent=float(state.get("max_asset_percent") or 20.0),
            max_invested_percent=float(state.get("max_invested_percent") or 60.0),
            max_order_usd=float(state.get("max_order_usd") or 100.0),
            slippage_bps=int(state.get("slippage_bps") or 50),
            max_slippage_bps=int(state.get("max_slippage_bps") or 100),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "risk_percent": self.risk_percent,
            "daily_loss_percent": self.daily_loss_percent,
            "max_positions": self.max_positions,
            "max_asset_percent": self.max_asset_percent,
            "max_invested_percent": self.max_invested_percent,
            "max_order_usd": self.max_order_usd,
            "slippage_bps": self.slippage_bps,
            "max_slippage_bps": self.max_slippage_bps,
            "min_order_usd": self.min_order_usd,
            "max_price_impact_bps": self.max_price_impact_bps,
            "max_quote_age_seconds": self.max_quote_age_seconds,
        }


@dataclass
class Portfolio:
    equity: float
    cash: float
    invested: float
    open_positions: int
    day_pnl: float = 0.0
    day_start_equity: float = 0.0
    asset_exposure: Dict[str, float] = field(default_factory=dict)
    open_symbols: List[str] = field(default_factory=list)


@dataclass
class RiskDecision:
    approved: bool
    size_usd: float = 0.0
    quantity: float = 0.0
    checks: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "approved": self.approved,
            "size_usd": round(float(self.size_usd), 4),
            "quantity": self.quantity,
            "checks": self.checks,
        }
