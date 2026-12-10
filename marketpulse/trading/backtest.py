"""Event-driven daily backtester.

No lookahead: a signal is computed from a completed bar and filled at the next
bar's open. Stops and targets are checked against the bar's high/low, and when
both are inside the same bar the stop is assumed to hit first. Fees and slippage
are charged on both sides.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from marketpulse.trading import regime as regime_engine
from marketpulse.trading import rules as rulebook
from marketpulse.trading import strategy
from marketpulse.trading.models import Portfolio, RiskConfig
from marketpulse.trading.risk import evaluate as risk_evaluate

DEFAULT_FEE_BPS = 10.0
DEFAULT_SLIPPAGE_BPS = 50.0
WALK_FORWARD_FOLDS = 5
WALK_FORWARD_IN_SAMPLE_RATIO = 0.5
MIN_FOLD_TRADES = 3
LEGACY_GATE_KEYS = ("oos_trades", "oos_profit_factor", "oos_expectancy_pct")


@dataclass
class BacktestParams:
    initial_cash: float = 10000.0
    fee_bps: float = DEFAULT_FEE_BPS
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS
    risk: RiskConfig = field(default_factory=RiskConfig)
    # The lab simulates paper, so it sizes by the configured risk rather than
    # the live order cap. Stored runs from before this marker carry no key and
    # were measured with the cap applied.
    sizing: str = "risk"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "initial_cash": self.initial_cash,
            "fee_bps": self.fee_bps,
            "slippage_bps": self.slippage_bps,
            "risk": self.risk.to_dict(),
            "sizing": self.sizing,
        }


def _bar_map(bars: Sequence[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    return {int(b["ts"]): b for b in bars if b.get("ts") is not None}


def _concentration(trades: List[Dict[str, Any]]) -> float:
    by_symbol: Dict[str, float] = {}
    for trade in trades:
        by_symbol[trade["symbol"]] = by_symbol.get(trade["symbol"], 0.0) + max(0.0, float(trade["pnl"]))
    total_profit = sum(by_symbol.values())
    return max(by_symbol.values()) / total_profit if total_profit > 0 else 1.0


def _metrics(equity: List[Dict[str, Any]], trades: List[Dict[str, Any]], initial: float) -> Dict[str, Any]:
    if not equity:
        return {"trades": len(trades), "total_return_pct": 0.0}
    values = [float(p["equity"]) for p in equity]
    final = values[-1]
    total_return = (final / initial - 1.0) * 100.0 if initial else 0.0
    peak = values[0]
    max_dd = 0.0
    for value in values:
        peak = max(peak, value)
        if peak > 0:
            max_dd = max(max_dd, (peak - value) / peak * 100.0)
    days = max(1.0, (equity[-1]["ts"] - equity[0]["ts"]) / 86400.0)
    cagr = ((final / initial) ** (365.0 / days) - 1.0) * 100.0 if initial > 0 and final > 0 else -100.0
    returns = []
    for prev, cur in zip(values, values[1:]):
        if prev > 0:
            returns.append(cur / prev - 1.0)
    sharpe = 0.0
    if len(returns) > 1:
        sd = statistics.pstdev(returns)
        if sd > 0:
            sharpe = statistics.mean(returns) / sd * math.sqrt(365)
    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    gross_profit = sum(t["pnl"] for t in wins)
    gross_loss = abs(sum(t["pnl"] for t in losses))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (float("inf") if gross_profit > 0 else 0.0)
    pnl_pcts = [float(t["pnl_pct"]) for t in trades]
    by_strategy = {}
    for trade in trades:
        bucket = by_strategy.setdefault(
            trade.get("strategy") or "unknown", {"trades": 0, "pnl": 0.0, "wins": 0}
        )
        bucket["trades"] += 1
        bucket["pnl"] += float(trade["pnl"])
        if trade["pnl"] > 0:
            bucket["wins"] += 1
    for bucket in by_strategy.values():
        bucket["pnl"] = round(bucket["pnl"], 2)
        bucket["win_rate_pct"] = round(bucket["wins"] / bucket["trades"] * 100, 1) if bucket["trades"] else 0.0
    return {
        "trades": len(trades),
        "by_strategy": by_strategy,
        "total_return_pct": round(total_return, 2),
        "cagr_pct": round(cagr, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "sharpe": round(sharpe, 2),
        "profit_factor": round(profit_factor, 2) if math.isfinite(profit_factor) else 99.0,
        "win_rate_pct": round(len(wins) / len(trades) * 100.0, 1) if trades else 0.0,
        "expectancy_pct": round(statistics.mean(pnl_pcts), 2) if pnl_pcts else 0.0,
        "concentration": round(_concentration(trades), 4),
        "avg_bars_held": round(statistics.mean([t["bars_held"] for t in trades]), 1) if trades else 0.0,
    }


def run(
    *,
    bars_by_symbol: Dict[str, List[Dict[str, Any]]],
    assets: Dict[str, int],
    params: Optional[BacktestParams] = None,
    start_ts: Optional[int] = None,
    end_ts: Optional[int] = None,
    rule: str = "composite",
    regime_series: Optional[regime_engine.RegimeSeries] = None,
) -> Dict[str, Any]:
    params = params or BacktestParams()
    fee_rate = params.fee_bps / 10000.0
    slip = params.slippage_bps / 10000.0
    series: Dict[str, List[Dict[str, Any]]] = {
        symbol: sorted([b for b in bars if b.get("ts") is not None and b.get("close")], key=lambda b: b["ts"])
        for symbol, bars in bars_by_symbol.items()
        if len(bars) >= strategy.MIN_BARS
    }
    if not series:
        return {
            "metrics": {"trades": 0, "total_return_pct": 0.0},
            "equity": [],
            "trades": [],
            "params": params.to_dict(),
            "bar_count": 0,
        }

    maps = {symbol: _bar_map(bars) for symbol, bars in series.items()}
    indices = {symbol: {int(b["ts"]): i for i, b in enumerate(bars)} for symbol, bars in series.items()}
    dates = sorted({int(b["ts"]) for bars in series.values() for b in bars})
    active_dates = [
        ts
        for ts in dates
        if (start_ts is None or ts >= int(start_ts)) and (end_ts is None or ts <= int(end_ts))
    ]
    if not active_dates:
        return {
            "metrics": {"trades": 0, "total_return_pct": 0.0},
            "equity": [],
            "trades": [],
            "params": params.to_dict(),
            "bar_count": sum(len(b) for b in series.values()),
            "start_ts": start_ts,
            "end_ts": start_ts,
        }
    prepared = {symbol: rulebook.Prepared(bars) for symbol, bars in series.items()}
    if regime_series is None:
        regime_series = regime_engine.RegimeSeries(None, series.get("SOL"))

    cash = float(params.initial_cash)
    positions: List[Dict[str, Any]] = []
    trades: List[Dict[str, Any]] = []
    pending: List[Dict[str, Any]] = []
    equity_curve: List[Dict[str, Any]] = []
    previous_equity = cash
    day_start_equity = cash

    def close_position(pos: Dict[str, Any], bar: Dict[str, Any], price: float, reason: str) -> None:
        nonlocal cash
        exit_fill = max(0.00000001, price * (1.0 - slip))
        proceeds = pos["quantity"] * exit_fill
        fee = proceeds * fee_rate
        cash += proceeds - fee
        pnl = proceeds - fee - pos["cost"]
        trades.append(
            {
                "symbol": pos["symbol"],
                "strategy": pos.get("strategy"),
                "entry_ts": pos["entry_ts"],
                "exit_ts": int(bar["ts"]),
                "entry": pos["entry"],
                "exit": exit_fill,
                "quantity": pos["quantity"],
                "pnl": pnl,
                "pnl_pct": (pnl / pos["cost"] * 100.0) if pos["cost"] else 0.0,
                "reason": reason,
                "bars_held": pos["bars_held"],
            }
        )

    for ts in active_dates:
        day_start_equity = previous_equity
        # 1. Manage exits with this bar's range. Stop first is conservative.
        for pos in list(positions):
            bar = maps[pos["symbol"]].get(ts)
            if not bar:
                continue
            pos["bars_held"] += 1
            open_price = float(bar.get("open") or bar["close"])
            high = float(bar.get("high") or bar["close"])
            low = float(bar.get("low") or bar["close"])
            if low <= pos["stop"]:
                close_position(pos, bar, min(open_price, pos["stop"]), "stop")
                positions.remove(pos)
            elif high >= pos["target"]:
                close_position(pos, bar, max(open_price, pos["target"]), "target")
                positions.remove(pos)
            elif pos.get("exit_sma"):
                average = prepared[pos["symbol"]].sma(int(pos["exit_sma"]))[indices[pos["symbol"]][ts]]
                if average is not None and float(bar["close"]) < average:
                    close_position(pos, bar, float(bar["close"]), "trend_exit")
                    positions.remove(pos)

        # 2. Fill yesterday's signals at today's open.
        for item in list(pending):
            if item["execute_ts"] != ts:
                continue
            pending.remove(item)
            bar = maps[item["symbol"]].get(ts)
            if not bar:
                continue
            open_price = float(bar.get("open") or bar["close"])
            sig = item["signal"]
            if open_price <= sig.stop * 1.001 or open_price >= sig.target * 0.999:
                continue
            if any(p["symbol"] == sig.symbol for p in positions):
                continue
            current_prices = {
                p["symbol"]: float((maps[p["symbol"]].get(ts) or {}).get("close") or p["entry"])
                for p in positions
            }
            invested = sum(p["quantity"] * current_prices.get(p["symbol"], p["entry"]) for p in positions)
            equity = cash + invested
            portfolio = Portfolio(
                equity=equity,
                cash=cash,
                invested=invested,
                open_positions=len(positions),
                day_pnl=equity - day_start_equity,
                day_start_equity=day_start_equity,
                open_symbols=[p["symbol"] for p in positions],
            )
            decision = risk_evaluate(sig, portfolio, params.risk)
            if not decision.approved or decision.size_usd < params.risk.min_order_usd:
                continue
            fill = open_price * (1.0 + slip)
            quantity = decision.size_usd / fill
            notional = quantity * fill
            fee = notional * fee_rate
            if notional + fee > cash:
                continue
            cash -= notional + fee
            positions.append(
                {
                    "symbol": sig.symbol,
                    "strategy": sig.strategy,
                    "entry": fill,
                    "quantity": quantity,
                    "stop": sig.stop,
                    "target": sig.target,
                    "exit_sma": sig.exit_sma,
                    "entry_ts": ts,
                    "bars_held": 0,
                    "cost": notional + fee,
                }
            )

        # 3. Evaluate completed bars and queue next-open entries.
        for symbol, bars in series.items():
            bar = maps[symbol].get(ts)
            if not bar:
                continue
            idx = indices[symbol][ts]
            if idx + 1 >= len(bars) or idx < strategy.MIN_BARS - 1:
                continue
            if any(p["symbol"] == symbol for p in positions) or any(p["symbol"] == symbol for p in pending):
                continue
            candidate = rulebook.signal(
                rule,
                rulebook.Context(
                    symbol=symbol,
                    asset_id=int(assets.get(symbol) or 0),
                    prepared=prepared[symbol],
                    index=idx,
                    regime=regime_series.snapshot(ts),
                ),
            )
            if candidate:
                pending.append(
                    {
                        "symbol": symbol,
                        "signal": candidate,
                        "execute_ts": int(bars[idx + 1]["ts"]),
                    }
                )

        # 4. Mark to market at the close.
        invested = 0.0
        for pos in positions:
            bar = maps[pos["symbol"]].get(ts)
            if bar:
                invested += pos["quantity"] * float(bar["close"])
            else:
                invested += pos["quantity"] * pos["entry"]
        equity = cash + invested
        equity_curve.append({"ts": ts, "equity": round(equity, 2), "cash": round(cash, 2), "invested": round(invested, 2)})
        previous_equity = equity

    # Close anything still open at the final close so metrics include it. A
    # position with no final bar (a gap in that symbol's series) is reported by
    # its last mark rather than silently duplicated as a zero-PnL trade.
    last_ts = active_dates[-1]
    for pos in list(positions):
        bar = maps[pos["symbol"]].get(last_ts)
        if bar:
            close_position(pos, bar, float(bar["close"]), "end_of_test")
        else:
            mark = float(pos["entry"])
            trades.append(
                {
                    "symbol": pos["symbol"],
                    "strategy": pos.get("strategy"),
                    "entry_ts": pos["entry_ts"],
                    "exit_ts": last_ts,
                    "entry": mark,
                    "exit": mark,
                    "quantity": pos["quantity"],
                    "pnl": 0.0,
                    "pnl_pct": 0.0,
                    "reason": "missing_final_bar",
                    "bars_held": pos["bars_held"],
                }
            )
    positions.clear()

    metrics = _metrics(equity_curve, trades, params.initial_cash)
    return {
        "metrics": metrics,
        "equity": equity_curve,
        "trades": trades,
        "params": params.to_dict(),
        "bar_count": sum(len(b) for b in series.values()),
        "start_ts": active_dates[0],
        "end_ts": active_dates[-1],
        "regime": regime_series.snapshot(active_dates[-1]).to_dict(),
    }


def _walk_forward_gate(
    fold_results: List[Dict[str, Any]],
    metrics: Dict[str, Any],
) -> Dict[str, Any]:
    """Threshold checks over the aggregate OOS metrics, read from one object."""
    trades = int(metrics.get("trades") or 0)
    expectancy = float(metrics.get("expectancy_pct") or 0.0)
    profit_factor = float(metrics.get("profit_factor") or 0.0)
    drawdown = float(metrics.get("max_drawdown_pct") or 0.0)
    concentration = float(metrics.get("concentration") or 0.0)
    fold_trades = [int((fold.get("metrics") or {}).get("trades") or 0) for fold in fold_results]
    empty_folds = [
        str(fold.get("fold") or index + 1)
        for index, (fold, count) in enumerate(zip(fold_results, fold_trades))
        if count == 0
    ]
    thin_folds = [
        str(fold.get("fold") or index + 1)
        for index, (fold, count) in enumerate(zip(fold_results, fold_trades))
        if 0 < count < MIN_FOLD_TRADES
    ]
    positive_folds = [
        fold
        for fold, count in zip(fold_results, fold_trades)
        if count > 0 and float((fold.get("metrics") or {}).get("expectancy_pct") or 0.0) > 0
    ]
    majority = len(fold_results) // 2 + 1
    checks = [
        {
            "name": "walk_forward_folds",
            "passed": len(fold_results) >= WALK_FORWARD_FOLDS,
            "detail": "{} rolling folds".format(len(fold_results)),
        },
        {
            "name": "fold_trades",
            "passed": not empty_folds,
            "detail": (
                "all {} folds traded".format(len(fold_results))
                if not empty_folds
                else "fold(s) {} have no trades".format(", ".join(empty_folds))
            ),
        },
        {
            "name": "fold_sample",
            "passed": not thin_folds,
            "detail": (
                "every fold has at least {} trades".format(MIN_FOLD_TRADES)
                if not thin_folds
                else "fold(s) {} have fewer than {} trades".format(
                    ", ".join(thin_folds), MIN_FOLD_TRADES
                )
            ),
        },
        {
            "name": "fold_majority",
            "passed": len(positive_folds) >= majority,
            "detail": "{} of {} folds positive; {} required".format(
                len(positive_folds), len(fold_results), majority
            ),
        },
        {"name": "oos_trades", "passed": trades >= 40, "detail": "{} / 40 required".format(trades)},
        {
            "name": "oos_expectancy",
            "passed": expectancy > 0,
            "detail": "{:.2f}% per trade".format(expectancy),
        },
        {
            "name": "oos_profit_factor",
            "passed": profit_factor >= 1.2,
            "detail": "{:.2f} / 1.2 required".format(profit_factor),
        },
        {
            "name": "max_drawdown",
            "passed": drawdown <= 25.0,
            "detail": "{:.2f}% / 25% limit".format(drawdown),
        },
        {
            "name": "concentration",
            "passed": concentration <= 0.6,
            "detail": "{:.1f}% of profits from one asset".format(concentration * 100),
        },
    ]
    selected = [fold.get("selected_rule") for fold in fold_results if fold.get("selected_rule")]
    return {
        "passed": all(check["passed"] for check in checks),
        "method": "walk_forward",
        "checks": checks,
        "fold_results": fold_results,
        "folds": len(fold_results),
        "rule_selection": "in_sample_per_fold" if any(
            fold.get("selection") for fold in fold_results
        ) else "fixed_rule",
        "selected_rules": selected,
        "regime": {
            "min_bars": regime_engine.MIN_BARS,
            "primary": regime_engine.PRIMARY,
            "fallback": regime_engine.FALLBACK,
            "last": fold_results[-1].get("regime") if fold_results else None,
            "folds": [fold.get("regime") for fold in fold_results],
        },
    }


def published_run(run: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """A completed run whose displayed metrics and gate share one calculation.

    The stored metrics table is the owner. Rows written before this contract
    carry a second expectancy in their gate payload; rebuild those gate checks
    from the metrics table and keep the stored verdict. Add concentration where
    an old row did not store it.
    """
    if not run or run.get("status") != "completed":
        return run
    gate = run.get("gate") or {}
    metrics = dict(run.get("metrics") or {})
    trades = run.get("trades") or []
    if trades and "concentration" not in metrics:
        metrics["concentration"] = round(_concentration(trades), 4)
    published = dict(run)
    published["metrics"] = metrics
    folds = gate.get("fold_results") or []
    legacy = any(key in gate for key in LEGACY_GATE_KEYS)
    if gate.get("method") == "walk_forward" and folds and legacy:
        rebuilt = _walk_forward_gate(folds, metrics)
        rebuilt["passed"] = bool(gate.get("passed"))
        published["gate"] = rebuilt
    else:
        published["gate"] = {
            key: value
            for key, value in gate.items()
            if key not in LEGACY_GATE_KEYS
        }
        published["gate"].setdefault("method", "holdout")
    return published


def run_walk_forward(
    *,
    bars_by_symbol: Dict[str, List[Dict[str, Any]]],
    assets: Dict[str, int],
    params: Optional[BacktestParams] = None,
    folds: int = WALK_FORWARD_FOLDS,
    in_sample_ratio: float = WALK_FORWARD_IN_SAMPLE_RATIO,
    rule: str = "composite",
    candidates: Sequence[str] = (),
    regime_bars: Optional[Sequence[Dict[str, Any]]] = None,
    fallback_bars: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Rolling walk-forward over the stored history.

    The first ``in_sample_ratio`` of dates is the expanding warm-up window.
    The rest is split into sequential out-of-sample folds; each fold trades a
    fresh portfolio with every bar up to its own end and never sees later bars.

    With more than one candidate rule, every fold measures the candidates on
    its own in-sample window, selects the best positive-expectancy rule there,
    and only then trades that rule out of sample. A fold where nothing
    qualifies falls back to the composite control and says so.
    """
    params = params or BacktestParams()
    folds = max(2, int(folds))
    candidates = tuple(candidates) or (rule,)
    series: Dict[str, List[Dict[str, Any]]] = {
        symbol: sorted([b for b in bars if b.get("ts") is not None and b.get("close")], key=lambda b: b["ts"])
        for symbol, bars in bars_by_symbol.items()
        if len(bars) >= strategy.MIN_BARS
    }
    bar_count = sum(len(bars) for bars in series.values())
    regime_series = regime_engine.RegimeSeries(
        regime_bars,
        fallback_bars if fallback_bars is not None else bars_by_symbol.get("SOL"),
    )

    def failure(detail: str) -> Dict[str, Any]:
        return {
            "metrics": {"trades": 0, "total_return_pct": 0.0, "folds": 0},
            "equity": [],
            "trades": [],
            "gate": {
                "passed": False,
                "method": "walk_forward",
                "checks": [{"name": "walk_forward_folds", "passed": False, "detail": detail}],
                "fold_results": [],
                "folds": 0,
            },
            "params": params.to_dict(),
            "bar_count": bar_count,
            "start_ts": None,
            "end_ts": None,
        }

    if not series:
        return failure("not enough bars for the {} required indicators".format(strategy.MIN_BARS))
    dates = sorted({int(b["ts"]) for bars in series.values() for b in bars})
    if len(dates) < strategy.MIN_BARS + folds * 10:
        return failure(
            "{} dates; at least {} required for {} folds".format(
                len(dates), strategy.MIN_BARS + folds * 10, folds
            )
        )

    first_test = max(strategy.MIN_BARS, int(len(dates) * float(in_sample_ratio)))
    oos_dates = dates[first_test:]
    fold_size = len(oos_dates) // folds
    aggregate_equity: List[Dict[str, Any]] = []
    all_trades: List[Dict[str, Any]] = []
    fold_results: List[Dict[str, Any]] = []
    running_equity = float(params.initial_cash)

    for index in range(folds):
        offset = index * fold_size
        end = offset + fold_size if index < folds - 1 else len(oos_dates)
        test_dates = oos_dates[offset:end]
        test_start, test_end = int(test_dates[0]), int(test_dates[-1])
        truncated = {
            symbol: [bar for bar in bars if int(bar["ts"]) <= test_end]
            for symbol, bars in series.items()
        }
        selection = None
        selected_rule = candidates[0]
        if len(candidates) > 1:
            rows = []
            for candidate_rule in candidates:
                sample = run(
                    bars_by_symbol=truncated,
                    assets=assets,
                    params=params,
                    end_ts=test_start - 1,
                    rule=candidate_rule,
                    regime_series=regime_series,
                )
                sample_metrics = sample["metrics"]
                rows.append(
                    {
                        "rule": candidate_rule,
                        "trades": int(sample_metrics.get("trades") or 0),
                        "expectancy_pct": round(
                            float(sample_metrics.get("expectancy_pct") or 0.0), 2
                        ),
                        "profit_factor": round(
                            float(sample_metrics.get("profit_factor") or 0.0), 2
                        ),
                    }
                )
            control = rule if rule in candidates else candidates[0]
            selection = {**rulebook.select(rows, control), "candidates": rows}
            selected_rule = selection["rule"]
        fold = run(
            bars_by_symbol=truncated,
            assets=assets,
            params=params,
            start_ts=test_start,
            rule=selected_rule,
            regime_series=regime_series,
        )
        if fold["equity"] and params.initial_cash:
            scale = running_equity / params.initial_cash
            for point in fold["equity"]:
                aggregate_equity.append(
                    {
                        "ts": int(point["ts"]),
                        "equity": round(float(point["equity"]) * scale, 2),
                        "cash": round(float(point.get("cash") or 0.0) * scale, 2),
                        "invested": round(float(point.get("invested") or 0.0) * scale, 2),
                        "fold": index + 1,
                    }
                )
            running_equity = aggregate_equity[-1]["equity"]
        for trade in fold["trades"]:
            all_trades.append({**trade, "fold": index + 1})
        fold_results.append(
            {
                "fold": index + 1,
                "in_sample_start_ts": int(dates[0]),
                "in_sample_end_ts": int(dates[first_test + offset - 1]),
                "test_start_ts": test_start,
                "test_end_ts": test_end,
                "test_days": int((test_end - test_start) // 86400) + 1,
                "selected_rule": selected_rule,
                "selection": selection,
                "metrics": fold["metrics"],
                "regime": fold.get("regime"),
            }
        )

    metrics = _metrics(aggregate_equity, all_trades, params.initial_cash)
    metrics["folds"] = len(fold_results)
    metrics["oos_days"] = sum(item["test_days"] for item in fold_results)
    return {
        "metrics": metrics,
        "equity": aggregate_equity,
        "trades": all_trades,
        "gate": _walk_forward_gate(fold_results, metrics),
        "params": params.to_dict(),
        "bar_count": bar_count,
        "start_ts": int(oos_dates[0]),
        "end_ts": int(oos_dates[-1]),
        "regime": fold_results[-1].get("regime") if fold_results else None,
    }
