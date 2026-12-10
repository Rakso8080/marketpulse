"""Virtual fills for the paper desk.

Paper fills use the same 10 bps fee and 50 bps slippage assumptions as the
backtest. They are deliberately conservative: a paper win that depends on a
perfect fill is not evidence.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from marketpulse.db.repositories import Repositories
from marketpulse.trading.models import SignalCandidate

FEE_BPS = 10.0
SLIPPAGE_BPS = 50.0


class PaperBroker:
    def __init__(self, repos: Repositories):
        self.repos = repos

    def buy(self, signal: Dict[str, Any], price: float, size_usd: float, quote: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        fill = float(price) * (1.0 + SLIPPAGE_BPS / 10000.0)
        fee = float(size_usd) * FEE_BPS / 10000.0
        quantity = (float(size_usd) - fee) / fill if fill > 0 else 0.0
        if quantity <= 0:
            raise ValueError("paper buy size is too small")
        order = {
            "client_id": "paper-{}".format(uuid.uuid4().hex),
            "asset_id": signal.get("asset_id"),
            "symbol": signal.get("symbol"),
            "input_mint": None,
            "quote": quote or {},
        }
        return self.repos.trading.paper_buy(
            order=order,
            price=fill,
            quantity=quantity,
            fee_usd=fee,
            stop=signal.get("stop"),
            target=signal.get("target"),
            signal_id=signal.get("id"),
            mint=signal.get("mint"),
        )

    def sell(self, position: Dict[str, Any], price: float, reason: str, quote: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        fill = float(price) * (1.0 - SLIPPAGE_BPS / 10000.0)
        proceeds = fill * float(position["quantity"])
        fee = proceeds * FEE_BPS / 10000.0
        order = {
            "client_id": "paper-{}".format(uuid.uuid4().hex),
            "output_mint": None,
            "quote": quote or {},
        }
        return self.repos.trading.paper_sell(
            position=position,
            price=fill,
            fee_usd=fee,
            reason=reason,
            order=order,
        )
