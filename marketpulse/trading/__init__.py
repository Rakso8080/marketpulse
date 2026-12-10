"""Sniper trading desk: deterministic strategy, risk, backtest and execution."""

from marketpulse.trading.models import ASSETS, TRADABLE_SYMBOLS, RiskConfig, SignalCandidate
from marketpulse.trading.service import TradingError, TradingService

__all__ = [
    "ASSETS",
    "TRADABLE_SYMBOLS",
    "RiskConfig",
    "SignalCandidate",
    "TradingError",
    "TradingService",
]
