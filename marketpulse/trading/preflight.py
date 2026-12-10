"""Pre-trade analysis for automated Sniper entries.

Signals are research until the desk can show that the exact rule being traded
has survived its own walk-forward test. This module is pure: it receives the
candidate, the resolved rule, the newest stored backtest and the current market
regime. The service decides whether to use the result; no order code is here.

The checks are deliberately stricter than the signal rules:
* the current regime must be available and risk-on;
* the setup must have enough score, confidence and reward/risk;
* the newest backtest must be a fresh, passed walk-forward run for that rule;
* the out-of-sample sample must be large enough and profitable after costs.

None of these checks predicts the future. They only stop the bot from placing
an order when its own evidence is weak, stale or missing.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

MIN_SCORE = 0.55
MIN_CONFIDENCE = 0.50
MIN_RR = 2.0
MIN_FOLDS = 5
MIN_OOS_TRADES = 40
MIN_PROFIT_FACTOR = 1.2
MAX_DRAWDOWN_PCT = 25.0
MAX_CONCENTRATION = 0.6
MAX_AGE_DAYS = 30.0


def _get(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


def evaluate(
    *,
    signal: Any,
    rule_id: Optional[str],
    strategy_id: Optional[str],
    run: Optional[Dict[str, Any]],
    regime: Any,
    age_days: Optional[float],
) -> Dict[str, Any]:
    """Return a reproducible preflight verdict with every check recorded."""
    checks: List[Dict[str, Any]] = []

    def check(name: str, passed: bool, message: str, **context: Any) -> None:
        checks.append(
            {
                "name": name,
                "passed": bool(passed),
                "message": message,
                **{key: value for key, value in context.items() if value is not None},
            }
        )

    score = float(_get(signal, "score", 0.0) or 0.0)
    confidence = float(_get(signal, "confidence", 0.0) or 0.0)
    rr = float(_get(signal, "rr", 0.0) or 0.0)
    entry = float(_get(signal, "entry", 0.0) or 0.0)
    stop = float(_get(signal, "stop", 0.0) or 0.0)
    target = float(_get(signal, "target", 0.0) or 0.0)

    check("setup", stop < entry < target, "stop < entry < target")
    check(
        "score",
        score >= MIN_SCORE,
        "setup score is at least {}".format(MIN_SCORE),
        score=round(score, 3),
    )
    check(
        "confidence",
        confidence >= MIN_CONFIDENCE,
        "confidence is at least {}".format(MIN_CONFIDENCE),
        confidence=round(confidence, 3),
    )
    check(
        "rr",
        rr >= MIN_RR,
        "reward/risk is at least {}:1".format(MIN_RR),
        rr=round(rr, 2),
    )

    regime_available = bool(_get(regime, "available", False))
    regime_risk_off = bool(_get(regime, "risk_off", True))
    check(
        "regime",
        regime_available and not regime_risk_off,
        "market regime is available and risk-on",
        regime=_get(regime, "label", None),
    )

    gate = (_get(run, "gate", {}) or {}) if run else {}
    metrics = (_get(run, "metrics", {}) or {}) if run else {}
    run_id = _get(run, "id", None) if run else None
    status = _get(run, "status", None) if run else None
    backtest_passed = status == "completed" and bool(gate.get("passed"))
    check(
        "backtest",
        backtest_passed,
        "newest completed walk-forward test passed",
        run_id=run_id,
        status=status,
    )

    folds = int(gate.get("folds") or len(gate.get("fold_results") or []) or 0)
    check(
        "walk_forward",
        gate.get("method") == "walk_forward" and folds >= MIN_FOLDS,
        "walk-forward test has at least {} folds".format(MIN_FOLDS),
        folds=folds,
    )
    check(
        "backtest_fresh",
        age_days is not None and age_days <= MAX_AGE_DAYS,
        "test evidence is no older than {} days".format(MAX_AGE_DAYS),
        age_days=round(age_days, 1) if age_days is not None else None,
    )

    selected_rules = gate.get("selected_rules") or []
    if strategy_id == "search":
        expected_rule = selected_rules[-1] if selected_rules else None
    else:
        expected_rule = strategy_id
    run_strategy = _get(run, "strategy", None) if run else None
    rule_ok = bool(rule_id) and rule_id == expected_rule
    if strategy_id != "search" and run_strategy not in (None, strategy_id):
        rule_ok = False
    check(
        "rule",
        rule_ok,
        "newest test belongs to the rule being traded",
        expected=expected_rule,
        tested=rule_id,
    )

    trades = int(metrics.get("trades") or 0)
    expectancy = float(metrics.get("expectancy_pct") or 0.0)
    profit_factor = float(metrics.get("profit_factor") or 0.0)
    drawdown = float(metrics.get("max_drawdown_pct") or 0.0)
    concentration = float(metrics.get("concentration") or 0.0)

    check(
        "oos_trades",
        trades >= MIN_OOS_TRADES,
        "at least {} out-of-sample trades".format(MIN_OOS_TRADES),
        trades=trades,
    )
    check(
        "expectancy",
        expectancy > 0,
        "positive out-of-sample expectancy after costs",
        expectancy_pct=round(expectancy, 2),
    )
    check(
        "profit_factor",
        profit_factor >= MIN_PROFIT_FACTOR,
        "profit factor is at least {}".format(MIN_PROFIT_FACTOR),
        profit_factor=round(profit_factor, 2),
    )
    check(
        "max_drawdown",
        drawdown <= MAX_DRAWDOWN_PCT,
        "drawdown is no more than {}%".format(MAX_DRAWDOWN_PCT),
        max_drawdown_pct=round(drawdown, 2),
    )
    check(
        "concentration",
        concentration <= MAX_CONCENTRATION,
        "no more than {}% of profit comes from one asset".format(
            int(MAX_CONCENTRATION * 100)
        ),
        concentration=round(concentration, 4),
    )

    failed = [item for item in checks if not item["passed"]]
    return {
        "passed": not failed,
        "reason": None
        if not failed
        else "{}: {}".format(failed[0]["name"], failed[0]["message"]),
        "checks": checks,
        "run_id": run_id,
        "rule": rule_id,
        "strategy": strategy_id,
        "metrics": {
            "trades": trades,
            "expectancy_pct": round(expectancy, 2),
            "profit_factor": round(profit_factor, 2),
            "max_drawdown_pct": round(drawdown, 2),
            "concentration": round(concentration, 4),
        },
    }
