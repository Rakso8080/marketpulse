"""Trading orchestration.

The service is the only place that sequences a scan, a risk decision and a
broker call. Strategy and risk are pure; repositories own SQL; brokers own the
venue. This module owns the desk's state transitions and the audit trail.
"""

from __future__ import annotations

import threading
from datetime import datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from marketpulse.config import Settings
from marketpulse.db.repositories import Repositories
from marketpulse.domain import AssetRecord, parse_iso, to_iso, utcnow
from marketpulse.logging_setup import get_logger
from marketpulse.providers import CachedFetcher
from marketpulse.trading import backtest as backtest_engine
from marketpulse.trading import history, preflight as preflight_engine, regime as regime_engine, rules as rulebook, strategy
from marketpulse.trading.execution import JupiterBroker, LiveUnavailable
from marketpulse.trading.jupiter import JupiterClient
from marketpulse.trading.models import (
    LIVE_SYMBOLS,
    TRADABLE_SYMBOLS,
    Portfolio,
    RiskConfig,
    SignalCandidate,
    asset,
    asset_spec,
)
from marketpulse.trading.paper import PaperBroker
from marketpulse.trading.risk import evaluate as risk_evaluate, live_size
from marketpulse.trading.solana import SolanaRPC, SolanaUnavailable
from marketpulse.trading.verification import TokenRejected, TokenUnavailable, TokenVerifier
from marketpulse.trading.wallets import WalletService, WalletUnavailable

log = get_logger("marketpulse.trading.service")

# Promotion evidence. A backtest is necessary but not sufficient: live also
# needs enough closed paper trades whose net expectancy is positive. Evidence
# older than the limit is ignored rather than carried forward indefinitely.
PAPER_MIN_TRADES = 20
PAPER_MIN_EXPECTANCY_PCT = 0.0
GATE_MAX_AGE_DAYS = 30


class TradingError(RuntimeError):
    pass


class TradingService:
    def __init__(
        self,
        settings: Settings,
        repos: Repositories,
        fetcher: CachedFetcher,
        *,
        paper: Optional[PaperBroker] = None,
        jupiter: Optional[JupiterClient] = None,
        wallets: Optional[WalletService] = None,
        rpc: Optional[SolanaRPC] = None,
        verifier: Optional[Any] = None,
        ollama: Optional[Any] = None,
    ):
        self.settings = settings
        self.repos = repos
        self.fetcher = fetcher
        self.paper = paper or PaperBroker(repos)
        self.jupiter = jupiter or JupiterClient(settings)
        self.wallets = wallets or WalletService(settings, repos)
        self.rpc = rpc or SolanaRPC(settings)
        self.verifier = verifier or TokenVerifier(settings, self.jupiter, self.rpc)
        self.ollama = ollama
        self.history = history.HistoryService(settings, repos, fetcher)
        self.live = JupiterBroker(
            settings,
            repos,
            self.jupiter,
            self.wallets,
            self.rpc,
            verifier=self.verifier,
        )
        self._lock = threading.Lock()
        self.recover()

    # -- state --------------------------------------------------------------
    def recover(self) -> None:
        state = self.repos.trading.state()
        if state.get("mode") == "live" and state.get("armed"):
            self.repos.trading.update_state(armed=0, kill_reason="restart: live requires a fresh arm")
            self.repos.trading.add_event(
                kind="safety",
                level="warning",
                mode="live",
                message="Live trading was disarmed after restart; open positions are guard-only until re-armed.",
            )

    def _config(self, state: Optional[Dict[str, Any]] = None) -> RiskConfig:
        return RiskConfig.from_state(state or self.repos.trading.state())

    def _ensure_asset(self, symbol: str) -> int:
        spec = asset(symbol)
        existing = self.repos.assets.find_by_symbol(spec["symbol"], "crypto")
        if existing:
            return int(existing["id"])
        return self.repos.assets.upsert(
            AssetRecord(
                symbol=spec["symbol"],
                name=spec["name"],
                kind="crypto",
                provider="coingecko",
                external_id=spec["external_id"],
            )
        )

    def _quote(self, asset_id: int) -> Optional[Dict[str, Any]]:
        return self.repos.prices.quote(asset_id)

    def _quote_age(self, quote: Optional[Dict[str, Any]]) -> Optional[float]:
        if not quote:
            return None
        moment = parse_iso(quote.get("fetched_at"))
        if not moment:
            return None
        return max(0.0, (utcnow() - moment).total_seconds())

    def _price(self, asset_id: int, fallback: Optional[float] = None) -> Optional[float]:
        quote = self._quote(asset_id)
        if quote and quote.get("price"):
            return float(quote["price"])
        return fallback

    @staticmethod
    def _age_days(value: Optional[str]) -> Optional[float]:
        moment = parse_iso(value)
        if not moment:
            return None
        return max(0.0, (utcnow() - moment).total_seconds() / 86400.0)

    def live_gate(self, state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Re-derive live readiness from stored evidence, never from a cached flag."""
        state = state or self.repos.trading.state()
        strategy = str(state.get("strategy") or "composite")
        checks: List[Dict[str, Any]] = []
        reasons: List[str] = []

        def check(
            name: str,
            passed: bool,
            ok_detail: str,
            fail_detail: str,
            reason: Optional[str] = None,
        ) -> None:
            passed = bool(passed)
            checks.append({"name": name, "passed": passed, "detail": ok_detail if passed else fail_detail})
            if not passed and reason is not None:
                reasons.append(reason)

        check(
            "trading_enabled",
            self.settings.trading_enabled,
            "trading is enabled",
            "trading is disabled",
            "trading is disabled",
        )
        kill_reason = state.get("kill_reason")
        kill_failure = "kill switch is engaged: {}".format(kill_reason) if kill_reason else "kill switch is engaged"
        check(
            "kill_switch",
            not kill_reason,
            "kill switch is clear",
            kill_failure,
            kill_failure if kill_reason else None,
        )
        check(
            "jupiter_key",
            bool(self.settings.jupiter_api_key),
            "JUPITER_API_KEY is set",
            "JUPITER_API_KEY is not set",
            "JUPITER_API_KEY is not set",
        )
        wallet = self.wallets.bot()
        check(
            "bot_wallet",
            bool(wallet),
            "bot wallet exists",
            "bot wallet has not been created",
            "bot wallet has not been created",
        )

        run = backtest_engine.published_run(self.repos.trading.latest_backtest(strategy))
        backtest_summary: Optional[Dict[str, Any]] = None
        if not run:
            missing = "no completed backtest for strategy '{}'".format(strategy)
            check("backtest", False, missing, missing, missing)
        elif run.get("status") != "completed":
            incomplete = "latest backtest #{} is {}".format(run.get("id"), run.get("status"))
            check(
                "backtest",
                False,
                incomplete,
                incomplete,
                "backtest #{} has not completed".format(run.get("id")),
            )
        else:
            gate = run.get("gate") or {}
            metrics = run.get("metrics") or {}
            failed = [item for item in gate.get("checks") or [] if not item.get("passed")]
            detail = "; ".join(
                "{} ({})".format(item.get("name"), item.get("detail") or "failed") for item in failed[:4]
            )
            finished_at = run.get("finished_at") or run.get("created_at")
            age = self._age_days(finished_at)
            backtest_summary = {
                "run_id": run.get("id"),
                "strategy": run.get("strategy"),
                "finished_at": finished_at,
                "method": gate.get("method"),
                "folds": gate.get("folds"),
                "passed": bool(gate.get("passed")),
                "trades": metrics.get("trades"),
                "expectancy_pct": metrics.get("expectancy_pct"),
                "regime": gate.get("regime"),
            }
            backtest_ok = bool(gate.get("passed"))
            check(
                "backtest",
                backtest_ok,
                "backtest #{} for '{}' passed".format(run.get("id"), strategy),
                "backtest #{} for '{}' failed".format(run.get("id"), strategy),
                "walk-forward gate failed: {}".format(detail or "stored checks did not pass"),
            )
            age_detail = "{} days old; limit {} days".format(
                round(age, 1) if age is not None else "unknown", GATE_MAX_AGE_DAYS
            )
            check(
                "backtest_fresh",
                age is not None and age <= GATE_MAX_AGE_DAYS,
                age_detail,
                age_detail,
                "backtest evidence is stale or has no timestamp",
            )

        rule_id, rule_note = rulebook.resolve(
            strategy, self.repos.trading.latest_backtest("search")
        )
        paper = self.repos.trading.paper_evidence(rule_id or "", LIVE_SYMBOLS)
        trades = int(paper.get("trades") or 0)
        expectancy = float(paper.get("expectancy_pct") or 0.0)
        paper_summary = {
            **paper,
            "rule": rule_id,
            "rule_note": rule_note,
            "live_symbols": list(LIVE_SYMBOLS),
            "min_trades": PAPER_MIN_TRADES,
            "min_expectancy_pct": PAPER_MIN_EXPECTANCY_PCT,
        }
        trade_detail = "{} / {} closed paper trades".format(trades, PAPER_MIN_TRADES)
        trade_reason = (
            "paper evidence has {} closed trades; {} required".format(trades, PAPER_MIN_TRADES)
            if rule_id
            else "paper evidence cannot be attributed: no resolved rule for strategy '{}'".format(strategy)
        )
        check(
            "paper_trades",
            trades >= PAPER_MIN_TRADES,
            trade_detail,
            trade_detail,
            trade_reason,
        )
        expectancy_detail = (
            "no closed paper trades" if trades == 0 else "{:.2f}% per trade after fees".format(expectancy)
        )
        check(
            "paper_expectancy",
            trades > 0 and expectancy > PAPER_MIN_EXPECTANCY_PCT,
            expectancy_detail,
            expectancy_detail,
            None if trades == 0 else "paper expectancy is {:.2f}% per trade after fees; must be positive".format(expectancy),
        )
        paper_age = self._age_days(paper.get("last_closed_at"))
        if trades:
            paper_age_detail = "last close {} days ago; limit {} days".format(
                round(paper_age, 1) if paper_age is not None else "unknown", GATE_MAX_AGE_DAYS
            )
            check(
                "paper_fresh",
                paper_age is not None and paper_age <= GATE_MAX_AGE_DAYS,
                paper_age_detail,
                paper_age_detail,
                "paper evidence is stale or has no timestamp",
            )

        return {
            "passed": all(item["passed"] for item in checks),
            "checked_at": to_iso(),
            "strategy": strategy,
            "reasons": reasons,
            "checks": checks,
            "backtest": backtest_summary,
            "paper": paper_summary,
            "evidence_basis": {
                "backtest_run_id": (run or {}).get("id"),
                "backtest_method": ((run or {}).get("gate") or {}).get("method"),
                "paper_rule": rule_id,
                "paper_symbols": list(LIVE_SYMBOLS),
                "paper_excluded_manual": paper.get("excluded_manual", 0),
                "paper_excluded_research": paper.get("excluded_research", 0),
            },
        }

    def _record_gate(self, decision: Dict[str, Any], action: str) -> None:
        passed = bool(decision.get("passed"))
        reasons = decision.get("reasons") or []
        message = "Live gate {} for {}{}".format(
            "passed" if passed else "blocked",
            action,
            "" if passed else ": " + "; ".join(reasons),
        )
        self.repos.trading.add_event(
            kind="gate",
            level="info" if passed else "warning",
            mode="live",
            message=message,
            context={
                "action": action,
                "passed": passed,
                "strategy": decision.get("strategy"),
                "reasons": reasons,
                "checks": decision.get("checks") or [],
                "backtest": decision.get("backtest"),
                "paper": decision.get("paper"),
                "evidence_basis": decision.get("evidence_basis"),
            },
        )

    def _require_live_gate(self, action: str, state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        decision = self.live_gate(state)
        if not decision["passed"]:
            self._record_gate(decision, action)
            raise TradingError("live gate blocked: " + "; ".join(decision["reasons"]))
        return decision

    # -- portfolio ----------------------------------------------------------
    def portfolio(self, mode: Optional[str] = None, *, include_live: bool = True) -> Dict[str, Any]:
        state = self.repos.trading.state()
        selected = mode or ("live" if state.get("mode") == "live" else "paper")
        positions = self.repos.trading.positions(selected, "open")
        quotes = {}
        invested = 0.0
        unrealized = 0.0
        priced = []
        for pos in positions:
            quote = self._quote(int(pos["asset_id"]))
            price = float(quote["price"]) if quote and quote.get("price") else float(pos["avg_entry"])
            value = price * float(pos["quantity"])
            pnl = (price - float(pos["avg_entry"])) * float(pos["quantity"])
            invested += value
            unrealized += pnl
            priced.append(
                {
                    **pos,
                    "price": price,
                    "value": round(value, 2),
                    "unrealized_pnl": round(pnl, 2),
                    "quote_age_seconds": self._quote_age(quote),
                }
            )
        cash = float(state.get("paper_cash") or 0.0)
        wallet = None
        if selected == "live" and include_live:
            try:
                wallet = self.wallets.bot()
                if wallet:
                    balances = self.rpc.balances(wallet["address"])
                    cash = float(balances.get("usdc") or 0.0)
            except (WalletUnavailable, SolanaUnavailable):
                cash = 0.0
        equity = cash + invested
        snapshots = self.repos.trading.snapshots(selected, limit=200)
        today = utcnow().date().isoformat()
        day_start = None
        for snap in snapshots:
            if str(snap.get("ts") or "").startswith(today):
                day_start = snap
                break
        start_equity = float(day_start["equity"]) if day_start else equity
        return {
            "mode": selected,
            "equity": round(equity, 2),
            "cash": round(cash, 2),
            "invested": round(invested, 2),
            "unrealized_pnl": round(unrealized, 2),
            "realized_pnl": round(self.repos.trading.realized_pnl(selected), 2),
            "day_pnl": round(equity - start_equity, 2),
            "day_start_equity": round(start_equity, 2),
            "open_positions": len(positions),
            "positions": priced,
            "wallet": wallet,
        }

    def _portfolio_for_risk(self, mode: str) -> Portfolio:
        data = self.portfolio(mode, include_live=(mode == "live"))
        return Portfolio(
            equity=float(data["equity"]),
            cash=float(data["cash"]),
            invested=float(data["invested"]),
            open_positions=int(data["open_positions"]),
            day_pnl=float(data["day_pnl"]),
            day_start_equity=float(data["day_start_equity"]),
            open_symbols=[p["symbol"] for p in data["positions"]],
        )

    # -- scanning -----------------------------------------------------------
    def scan(self, *, symbols: Optional[Sequence[str]] = None, execute_paper: bool = False) -> Dict[str, Any]:
        if not self.settings.trading_enabled:
            return {"status": "disabled", "signals": [], "message": "Trading is disabled in settings."}
        with self._lock:
            state = self.repos.trading.state()
            mode = state.get("mode") or "paper"
            strategy_id = str(state.get("strategy") or "composite")
            config = self._config(state)
            live_decision = None
            if mode == "live":
                live_decision = self.live_gate(state)
                if not live_decision["passed"]:
                    self._record_gate(live_decision, "scan")
            gate_passed = live_decision["passed"] if live_decision else bool(state.get("gate_passed"))
            portfolio = self._portfolio_for_risk("live" if mode == "live" else "paper")
            now = utcnow()
            if mode == "live" and state.get("kill_reason"):
                self.repos.trading.update_state(
                    last_scan_at=to_iso(now),
                    next_scan_at=self._next_scan_iso(now, state.get("scan_time_utc") or "00:10"),
                )
                message = "live scan refused: kill switch is engaged: {}".format(state["kill_reason"])
                self.repos.trading.add_event(kind="scan", level="warning", message=message)
                self.repos.trading.record_scan(
                    scanned_at=to_iso(now),
                    mode=mode,
                    strategy=strategy_id,
                    rule=None,
                    regime={},
                    results=[],
                    signal_count=0,
                    message=message,
                )
                return {
                    "status": "blocked",
                    "mode": mode,
                    "signals": [],
                    "skipped": [],
                    "message": message,
                    "scanned_at": to_iso(now),
                }
            created = []
            skipped = []
            outcomes = []
            rule_id, rule_note = rulebook.resolve(
                strategy_id, self.repos.trading.latest_backtest("search")
            )
            if not rule_id:
                message = "strategy '{}' cannot trade: {}".format(strategy_id, rule_note)
                self.repos.trading.update_state(
                    last_scan_at=to_iso(now),
                    next_scan_at=self._next_scan_iso(now, state.get("scan_time_utc") or "00:10"),
                )
                self.repos.trading.add_event(kind="scan", level="warning", message=message)
                self.repos.trading.record_scan(
                    scanned_at=to_iso(now),
                    mode=mode,
                    strategy=strategy_id,
                    rule=None,
                    regime={},
                    results=[],
                    signal_count=0,
                    message=message,
                )
                return {
                    "status": "skipped",
                    "mode": mode,
                    "strategy": strategy_id,
                    "signals": [],
                    "skipped": [],
                    "message": message,
                    "scanned_at": to_iso(now),
                }
            # A scan is a pure read of stored history: regime freshness belongs
            # to the explicit backfill. If the newest stored series is stale,
            # that real as_of is what the desk reports and acts on.
            btc_bars, sol_bars = self._regime_bars()
            regime_series = regime_engine.RegimeSeries(btc_bars, sol_bars)
            selected = [asset_spec(s) for s in (symbols or TRADABLE_SYMBOLS)]
            selected = [spec for spec in selected if spec and not spec.get("stable")]
            quote_refresh = self.history.refresh_quotes([spec["symbol"] for spec in selected])
            scan_ts = 0
            for spec in selected:
                symbol = spec["symbol"]
                asset_id = self._ensure_asset(symbol)
                bars = self.repos.prices.bars(asset_id, limit=2000)
                if len(bars) < strategy.MIN_BARS:
                    reason = "not enough stored bars ({})".format(len(bars))
                    skipped.append({"symbol": symbol, "reason": reason})
                    outcomes.append(
                        {
                            "symbol": symbol,
                            "bars": len(bars),
                            "outcome": "skipped",
                            "rule": rule_id,
                            "regime": {},
                            "reason": reason,
                        }
                    )
                    continue
                scan_ts = max(scan_ts, int(bars[-1]["ts"]))
                regime = regime_series.snapshot(int(bars[-1]["ts"]))
                regime_payload = regime.to_dict()
                prepared = rulebook.Prepared(bars)
                candidate = rulebook.signal(
                    rule_id,
                    rulebook.Context(
                        symbol=symbol,
                        asset_id=asset_id,
                        prepared=prepared,
                        index=len(prepared.closes) - 1,
                        regime=regime,
                    ),
                )
                if not candidate:
                    reason = "no qualified setup for rule '{}'".format(rule_id)
                    skipped.append({"symbol": symbol, "reason": reason})
                    outcomes.append(
                        {
                            "symbol": symbol,
                            "bars": len(bars),
                            "outcome": "skipped",
                            "rule": rule_id,
                            "regime": regime_payload,
                            "reason": reason,
                        }
                    )
                    continue
                if self.repos.trading.signal_for_bar(asset_id, candidate.strategy, candidate.bar_ts):
                    reason = "setup already recorded for this bar"
                    skipped.append({"symbol": symbol, "reason": reason})
                    outcomes.append(
                        {
                            "symbol": symbol,
                            "bars": len(bars),
                            "outcome": "skipped",
                            "rule": rule_id,
                            "regime": regime_payload,
                            "reason": reason,
                        }
                    )
                    continue
                decision = risk_evaluate(
                    candidate,
                    portfolio,
                    config,
                    mode="live" if mode == "live" else "paper",
                    gate_passed=gate_passed,
                    quote_age_seconds=self._quote_age(self._quote(asset_id)),
                )
                preflight = (
                    self._preflight(strategy_id, rule_id, candidate, regime)
                    if decision.approved
                    else None
                )
                signal_id = self.repos.trading.insert_signal(
                    {
                        "created_at": to_iso(now),
                        "bar_ts": candidate.bar_ts,
                        "asset_id": asset_id,
                        "symbol": symbol,
                        "strategy": candidate.strategy,
                        "direction": candidate.direction,
                        "score": candidate.score,
                        "entry": candidate.entry,
                        "stop": candidate.stop,
                        "target": candidate.target,
                        "rr": candidate.rr,
                        "size_usd": decision.size_usd if decision.approved else 0.0,
                        "confidence": candidate.confidence,
                        "facts": candidate.facts,
                        "evidence": candidate.evidence,
                        "status": "new" if decision.approved else "rejected",
                        "expires_at": to_iso(now + timedelta(days=2)),
                        "reason": None if decision.approved else self._first_failure(decision),
                    }
                )
                record = self.repos.trading.signal(signal_id)
                if record:
                    record["mint"] = spec["mint"]
                    record["risk"] = decision.to_dict()
                    created.append(record)
                outcome = {
                    "symbol": symbol,
                    "bars": len(bars),
                    "outcome": "signal" if decision.approved else "rejected",
                    "rule": rule_id,
                    "regime": regime_payload,
                    "signal_id": signal_id,
                    "size_usd": round(float(decision.size_usd), 2) if decision.approved else 0.0,
                    "preflight": preflight,
                    "reason": None if decision.approved else self._first_failure(decision),
                }
                outcomes.append(outcome)
                self.repos.trading.add_event(
                    kind="signal",
                    message="{} {} {}".format(
                        symbol,
                        candidate.strategy,
                        "approved" if decision.approved else "rejected",
                    ),
                    mode=mode,
                    context={"signal_id": signal_id, "checks": decision.checks, "preflight": preflight},
                )
                auto_entry = decision.approved and (
                    (execute_paper and mode == "paper")
                    or (mode == "live" and bool(state.get("armed")))
                )
                if auto_entry and preflight and not preflight["passed"]:
                    outcome["execution"] = "blocked"
                    outcome["reason"] = "preflight: " + str(preflight.get("reason") or "failed")
                    self.repos.trading.add_event(
                        kind="preflight",
                        level="warning",
                        mode=mode,
                        message="Automatic entry blocked for {}: {}".format(
                            symbol, preflight.get("reason") or "preflight failed"
                        ),
                        context={"signal_id": signal_id, "preflight": preflight},
                    )
                elif decision.approved and execute_paper and mode == "paper":
                    self._execute_paper(record or {"id": signal_id, **candidate.to_dict(), "mint": spec["mint"]})
                    outcome["execution"] = "paper_open"
                    portfolio = self._portfolio_for_risk("paper")
                elif decision.approved and mode == "live" and bool(state.get("armed")):
                    try:
                        result = self.live.buy(
                            record or {"id": signal_id, **candidate.to_dict(), "mint": spec["mint"]},
                            float(decision.size_usd),
                            int(state.get("slippage_bps") or 50),
                            config=config,
                        )
                        outcome["execution"] = "live_open"
                        self.repos.trading.update_signal(signal_id, status="live_open")
                        self.repos.trading.add_event(
                            kind="fill", mode="live",
                            message="Live buy submitted for {}".format(symbol),
                            context={"signal_id": signal_id, "result": result},
                        )
                        portfolio = self._portfolio_for_risk("live")
                    except LiveUnavailable as exc:
                        self.repos.trading.add_event(
                            kind="order", level="error", mode="live",
                            message="Live buy blocked for {}: {}".format(symbol, exc),
                        )
            self.repos.trading.update_state(
                last_scan_at=to_iso(now),
                next_scan_at=self._next_scan_iso(now, state.get("scan_time_utc") or "00:10"),
            )
            self.repos.trading.expire_signals(to_iso(now))
            self._snapshot("paper" if mode != "live" else "live")
            regime_payload = (
                regime_series.snapshot(scan_ts) if scan_ts else regime_series.latest()
            ).to_dict()
            self.repos.trading.record_scan(
                scanned_at=to_iso(now),
                mode=mode,
                strategy=strategy_id,
                rule=rule_id,
                regime=regime_payload,
                results=outcomes,
                signal_count=len(created),
            )
            return {
                "status": "ok",
                "mode": mode,
                "strategy": strategy_id,
                "rule": rule_id,
                "signals": created,
                "skipped": skipped,
                "outcomes": outcomes,
                "quotes": quote_refresh,
                "scanned_at": to_iso(now),
                "regime": regime_payload,
            }

    @staticmethod
    def _first_failure(decision: Any) -> str:
        for check in decision.checks:
            if not check["passed"]:
                return "{}: {}".format(check["name"], check.get("message") or "failed")
        return "risk rejected"

    def _preflight(
        self,
        strategy_id: str,
        rule_id: Optional[str],
        candidate: SignalCandidate,
        regime: Any,
    ) -> Dict[str, Any]:
        """Check the exact rule's fresh walk-forward evidence before an entry."""
        run = backtest_engine.published_run(
            self.repos.trading.latest_backtest(strategy_id)
        )
        finished_at = (run or {}).get("finished_at") or (run or {}).get("created_at")
        return preflight_engine.evaluate(
            signal=candidate,
            rule_id=rule_id,
            strategy_id=strategy_id,
            run=run,
            regime=regime,
            age_days=self._age_days(finished_at),
        )

    def _execute_paper(self, signal: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not signal.get("id"):
            return None
        price = self._price(int(signal["asset_id"]), signal.get("entry")) or signal.get("entry")
        if not price:
            return None
        try:
            result = self.paper.buy(signal, float(price), float(signal.get("size_usd") or 0))
            self.repos.trading.update_signal(int(signal["id"]), status="paper_open")
            self.repos.trading.add_event(
                kind="fill",
                message="Paper buy {} at {}".format(signal["symbol"], round(float(price), 6)),
                mode="paper",
                context={"signal_id": signal["id"], "position_id": result.get("position_id")},
            )
            return result
        except (ValueError, TypeError) as exc:
            self.repos.trading.add_event(
                kind="order", level="error", mode="paper", message="Paper buy failed: {}".format(exc)
            )
            return None

    def execute_signal(self, signal_id: int) -> Dict[str, Any]:
        signal = self.repos.trading.signal(signal_id)
        if not signal:
            raise TradingError("signal not found")
        if signal.get("status") not in {"new"}:
            raise TradingError("signal is not actionable")
        expires = parse_iso(signal.get("expires_at"))
        if expires and expires <= utcnow():
            self.repos.trading.update_signal(signal_id, status="expired")
            raise TradingError("signal has expired")
        state = self.repos.trading.state()
        if state.get("mode") == "live":
            decision = self.live_gate(state)
            self._record_gate(decision, "execute signal {}".format(signal_id))
            if not decision["passed"]:
                raise TradingError("live gate blocked: " + "; ".join(decision["reasons"]))
            if not state.get("armed"):
                raise TradingError("live mode is not armed")
            config = self._config(state)
            # A signal may have been sized in paper mode; live never passes the cap.
            size = live_size(float(signal.get("size_usd") or 0.0), config)
            if size < config.min_order_usd:
                raise TradingError(
                    "live order cap leaves ${:,.2f}, below the ${:,.2f} minimum".format(
                        size, config.min_order_usd
                    )
                )
            try:
                result = self.live.buy(
                    signal,
                    size,
                    int(state.get("slippage_bps") or 50),
                    config=config,
                )
            except LiveUnavailable as exc:
                raise TradingError(str(exc)) from exc
            self.repos.trading.update_signal(signal_id, status="live_open")
            self.repos.trading.add_event(
                kind="fill", mode="live", message="Live buy submitted for {}".format(signal["symbol"]),
                context={"signal_id": signal_id, "result": result},
            )
            return result
        result = self._execute_paper(signal)
        if not result:
            raise TradingError("paper order could not be filled")
        return result

    # -- guard / schedule ---------------------------------------------------
    def guard(self) -> Dict[str, Any]:
        state = self.repos.trading.state()
        mode = state.get("mode") or "paper"
        selected = "live" if mode == "live" else "paper"
        if selected == "live" and self.repos.trading.positions("live", "open"):
            decision = self.live_gate(state)
            if not decision["passed"]:
                self._record_gate(decision, "guard")
                self.repos.trading.update_state(last_guard_at=to_iso())
                return {
                    "status": "blocked",
                    "closed": [],
                    "guard_at": to_iso(),
                    "reason": "; ".join(decision["reasons"]),
                }
        closed = []
        config = self._config(state)
        for pos in self.repos.trading.positions(selected, "open"):
            price = self._price(int(pos["asset_id"]), float(pos["avg_entry"]))
            if not price:
                continue
            reason = None
            if pos.get("stop") and price <= float(pos["stop"]):
                reason = "stop"
            elif pos.get("target") and price >= float(pos["target"]):
                reason = "target"
            if not reason and self._below_exit_average(pos, price):
                reason = "trend_exit"
            if not reason:
                continue
            try:
                if selected == "live":
                    if not state.get("armed"):
                        self.repos.trading.add_event(
                            kind="risk", level="warning", mode="live",
                            message="{} would exit on {}, but live is disarmed".format(pos["symbol"], reason),
                        )
                        continue
                    result = self.live.sell(
                        pos,
                        reason,
                        int(state.get("slippage_bps") or 50),
                        config=config,
                    )
                else:
                    result = self.paper.sell(pos, price, reason, self._quote(int(pos["asset_id"])))
                closed.append({"position": pos["symbol"], "reason": reason, "result": result})
                if pos.get("signal_id"):
                    self.repos.trading.update_signal(int(pos["signal_id"]), status="closed")
                self.repos.trading.add_event(
                    kind="exit", mode=selected,
                    message="{} closed on {}".format(pos["symbol"], reason),
                    context={"position_id": pos["id"], "price": price},
                )
            except (LiveUnavailable, ValueError) as exc:
                self.repos.trading.add_event(
                    kind="order", level="error", mode=selected,
                    message="Exit failed for {}: {}".format(pos["symbol"], exc),
                )
        self.repos.trading.update_state(last_guard_at=to_iso())
        self._snapshot(selected)
        return {"status": "ok", "closed": closed, "guard_at": to_iso()}

    def _below_exit_average(self, position: Dict[str, Any], price: float) -> bool:
        """The rule that opened a position also owns its trend-break exit."""
        signal_id = position.get("signal_id")
        if not signal_id:
            return False
        signal = self.repos.trading.signal(int(signal_id))
        rule = rulebook.RULES.get(str((signal or {}).get("strategy") or ""))
        if not rule or not rule.exit_sma:
            return False
        bars = self.repos.prices.bars(
            int(position["asset_id"]), limit=max(60, rule.exit_sma + 5)
        )
        closes = [float(bar["close"]) for bar in bars]
        if len(closes) < rule.exit_sma:
            return False
        average = sum(closes[-rule.exit_sma :]) / rule.exit_sma
        return price < average

    def _snapshot(self, mode: str) -> None:
        data = self.portfolio(mode, include_live=False)
        self.repos.trading.snapshot(
            mode=mode,
            equity=float(data["equity"]),
            cash=float(data["cash"]),
            invested=float(data["invested"]),
            realized_pnl=float(data["realized_pnl"]),
            unrealized_pnl=float(data["unrealized_pnl"]),
            payload={"positions": data["open_positions"]},
        )

    @staticmethod
    def _next_scan_iso(now: datetime, scan_time: str) -> str:
        try:
            hour, minute = [int(x) for x in str(scan_time).split(":")[:2]]
        except (ValueError, AttributeError):
            hour, minute = 0, 10
        candidate = now.replace(hour=max(0, min(23, hour)), minute=max(0, min(59, minute)), second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        return to_iso(candidate)

    def tick(self, *, force: bool = False) -> Dict[str, Any]:
        state = self.repos.trading.state()
        if not self.settings.trading_enabled:
            return {"status": "disabled"}
        now = utcnow()
        next_scan = parse_iso(state.get("next_scan_at"))
        did_scan = False
        if force or (next_scan is None or next_scan <= now):
            self.scan(execute_paper=(state.get("mode") or "paper") == "paper")
            did_scan = True
        last_guard = parse_iso(state.get("last_guard_at"))
        guard_minutes = int(state.get("guard_minutes") or 15)
        if force or last_guard is None or (now - last_guard) >= timedelta(minutes=guard_minutes):
            self.guard()
        return {"status": "ok", "scanned": did_scan, "at": to_iso(now)}

    # -- backtests ----------------------------------------------------------
    def backtests(self, limit: int = 20) -> List[Dict[str, Any]]:
        return [
            backtest_engine.published_run(run)
            for run in self.repos.trading.backtests(limit=limit)
            if run
        ]

    def backtest(self, run_id: int) -> Optional[Dict[str, Any]]:
        return backtest_engine.published_run(self.repos.trading.backtest(run_id))

    def backfill(
        self, symbols: Optional[Sequence[str]] = None, limit: int = 2000
    ) -> Dict[str, Any]:
        result = self.history.backfill(symbols, limit)
        # The regime is a shared input, not a tradable asset. A deliberate
        # backfill is the only freshness path; a scan never triggers ingestion.
        regime = self.history.refresh_regime()
        result["results"].extend(regime)
        result["written"] += sum(item.get("bars", 0) for item in regime)
        result["sources"] = sorted(
            {item["source"] for item in result["results"] if item.get("source")}
        )
        return result

    def run_backtest(self, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload = payload or {}
        state = self.repos.trading.state()
        strategy_id = str(payload.get("strategy") or state.get("strategy") or "composite")
        if strategy_id not in rulebook.STRATEGY_IDS:
            raise TradingError(
                "strategy must be one of: {}".format(", ".join(rulebook.STRATEGY_IDS))
            )
        specs = [asset_spec(s) for s in (payload.get("symbols") or TRADABLE_SYMBOLS)]
        universe = [spec["symbol"] for spec in specs if spec]
        bars_by_symbol: Dict[str, List[Dict[str, Any]]] = {}
        assets: Dict[str, int] = {}
        for spec in specs:
            if not spec:
                continue
            symbol = spec["symbol"]
            asset_id = self._ensure_asset(symbol)
            bars = self.repos.prices.bars(asset_id, limit=2000)
            if bars:
                bars_by_symbol[symbol] = bars
                assets[symbol] = asset_id
        risk = self._config(state)
        if isinstance(payload.get("risk"), dict):
            for key in ("risk_percent", "daily_loss_percent", "max_positions", "max_asset_percent", "max_invested_percent", "max_order_usd", "slippage_bps"):
                if key in payload["risk"]:
                    setattr(risk, key, payload["risk"][key])
        params = backtest_engine.BacktestParams(
            initial_cash=float(payload.get("initial_cash") or 10000),
            fee_bps=float(payload.get("fee_bps") or backtest_engine.DEFAULT_FEE_BPS),
            slippage_bps=float(payload.get("slippage_bps") or backtest_engine.DEFAULT_SLIPPAGE_BPS),
            risk=risk,
        )
        run_id = self.repos.trading.create_backtest(
            {"strategy": strategy_id, "params": params.to_dict(), "universe": universe}
        )
        search = strategy_id == "search"
        try:
            regime_bars, fallback_bars = self._regime_bars()
            result = backtest_engine.run_walk_forward(
                bars_by_symbol=bars_by_symbol,
                assets=assets,
                params=params,
                rule="composite" if search else strategy_id,
                candidates=tuple(rulebook.RULES) if search else (),
                regime_bars=regime_bars,
                fallback_bars=fallback_bars,
            )
            self.repos.trading.complete_backtest(
                run_id,
                metrics=result["metrics"],
                equity=result["equity"],
                trades=result["trades"],
                gate=result["gate"],
                start_ts=result["start_ts"],
                end_ts=result["end_ts"],
                bar_count=result["bar_count"],
            )
            gate = result["gate"]
            promotion = self.live_gate()
            self.repos.trading.update_state(
                gate_passed=1 if promotion.get("passed") else 0,
                gate_reason="; ".join(promotion.get("reasons") or []) or "all promotion evidence is current",
            )
            self.repos.trading.add_event(
                kind="backtest",
                message="Walk-forward backtest #{} {}".format(
                    run_id, "passed" if gate.get("passed") else "did not pass the live gate"
                ),
                context={"run_id": run_id, "metrics": result["metrics"], "gate": gate},
            )
            return {"id": run_id, **result}
        except Exception as exc:
            self.repos.trading.complete_backtest(
                run_id, metrics={}, equity=[], trades=[], gate={}, status="failed", error=str(exc)
            )
            self.repos.trading.update_state(
                gate_passed=0,
                gate_reason="latest backtest #{} failed".format(run_id),
            )
            raise TradingError("backtest failed: {}".format(exc)) from exc

    # -- configuration / safety --------------------------------------------
    def configure(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        state = self.repos.trading.state()
        update: Dict[str, Any] = {}
        if "strategy" in payload and payload["strategy"] not in rulebook.STRATEGY_IDS:
            raise TradingError(
                "strategy must be one of: {}".format(", ".join(rulebook.STRATEGY_IDS))
            )
        for key in ("risk_percent", "daily_loss_percent", "max_positions", "max_asset_percent", "max_invested_percent", "max_order_usd", "slippage_bps", "guard_minutes", "strategy"):
            if key in payload:
                update[key] = payload[key]
        if "scan_time_utc" in payload:
            value = str(payload["scan_time_utc"])
            try:
                hour, minute = [int(x) for x in value.split(":")[:2]]
                if not (0 <= hour <= 23 and 0 <= minute <= 59):
                    raise ValueError
                update["scan_time_utc"] = "{:02d}:{:02d}".format(hour, minute)
                update["next_scan_at"] = self._next_scan_iso(utcnow(), update["scan_time_utc"])
            except ValueError as exc:
                raise TradingError("scan_time_utc must be HH:MM") from exc
        if "mode" in payload:
            mode = str(payload["mode"])
            if mode not in {"research", "paper", "live"}:
                raise TradingError("mode must be research, paper or live")
            if state.get("mode") == "live" and mode != "live" and self.repos.trading.positions("live", "open"):
                raise TradingError("close live positions before leaving live mode")
            if mode == "live":
                decision = self.live_gate(state)
                if not decision["passed"]:
                    self._record_gate(decision, "set mode live")
                    raise TradingError("live mode requires: " + ", ".join(decision["reasons"]))
                self._record_gate(decision, "set mode live")
            update["mode"] = mode
            update["armed"] = 0
        if update:
            self.repos.trading.update_state(**update)
            self.repos.trading.add_event(kind="config", mode=update.get("mode") or state.get("mode"), message="Trading configuration updated", context=update)
        return self.status()

    def readiness(self, state: Optional[Dict[str, Any]] = None) -> List[str]:
        return self.live_gate(state)["reasons"]

    def arm(self, confirm: str) -> Dict[str, Any]:
        if confirm != "ARM LIVE":
            raise TradingError("type ARM LIVE to confirm")
        decision = self._require_live_gate("arm")
        self._record_gate(decision, "arm")
        self.repos.trading.update_state(mode="live", armed=1)
        self.repos.trading.add_event(kind="safety", level="warning", mode="live", message="Live trading armed by the operator")
        return self.status()

    def disarm(self) -> Dict[str, Any]:
        self.repos.trading.update_state(armed=0)
        self.repos.trading.add_event(kind="safety", mode="live", message="Live trading disarmed")
        return self.status()

    def clear_kill(self) -> Dict[str, Any]:
        """Clear the operator stop without arming or enabling live trading."""
        state = self.repos.trading.state()
        self.repos.trading.update_state(armed=0, kill_reason=None)
        self.repos.trading.add_event(
            kind="safety",
            level="warning",
            mode=state.get("mode"),
            message="Kill switch cleared by the operator",
        )
        return self.status()

    def kill(self, *, close_positions: bool = False) -> Dict[str, Any]:
        state = self.repos.trading.state()
        self.repos.trading.update_state(armed=0, kill_reason="operator kill switch")
        closed = []
        if close_positions:
            mode = "live" if state.get("mode") == "live" else "paper"
            for pos in self.repos.trading.positions(mode, "open"):
                price = self._price(int(pos["asset_id"]), float(pos["avg_entry"]))
                if not price:
                    continue
                try:
                    if mode == "live":
                        self.live.sell(
                            pos,
                            "kill_switch",
                            int(state.get("slippage_bps") or 50),
                            config=self._config(state),
                        )
                    else:
                        self.paper.sell(pos, price, "kill_switch", self._quote(int(pos["asset_id"])))
                    closed.append(pos["symbol"])
                except (LiveUnavailable, ValueError) as exc:
                    self.repos.trading.add_event(kind="order", level="error", mode=mode, message="Kill-switch exit failed: {}".format(exc))
        self.repos.trading.add_event(
            kind="safety", level="warning", mode=state.get("mode"),
            message="Kill switch engaged", context={"close_positions": close_positions, "closed": closed},
        )
        return {"closed": closed, "status": self.status()}

    def close_position(self, position_id: int, reason: str = "manual") -> Dict[str, Any]:
        pos = self.repos.trading.position(position_id)
        if not pos or pos.get("status") != "open":
            raise TradingError("open position not found")
        price = self._price(int(pos["asset_id"]), float(pos["avg_entry"]))
        if not price:
            raise TradingError("no stored quote for this position")
        try:
            if pos["mode"] == "live":
                state = self.repos.trading.state()
                if not state.get("armed"):
                    raise TradingError("live is disarmed; re-arm to close this position")
                result = self.live.sell(
                    pos,
                    reason,
                    int(state.get("slippage_bps") or 50),
                    config=self._config(state),
                )
            else:
                result = self.paper.sell(pos, price, reason, self._quote(int(pos["asset_id"])))
        except LiveUnavailable as exc:
            raise TradingError(str(exc)) from exc
        if pos.get("signal_id"):
            self.repos.trading.update_signal(int(pos["signal_id"]), status="closed")
        self.repos.trading.add_event(
            kind="exit", mode=pos["mode"], message="{} closed manually".format(pos["symbol"]),
            context={"position_id": position_id, "result": result},
        )
        return result

    def reset_paper(self) -> Dict[str, Any]:
        self.repos.trading.reset_paper(10000.0)
        self.repos.trading.add_event(kind="paper", message="Paper portfolio reset to $10,000")
        return self.portfolio("paper")

    # -- wallet / status ----------------------------------------------------
    def wallet(self, *, balances: bool = False) -> Dict[str, Any]:
        bot = self.wallets.bot()
        phantom = self.repos.trading.wallet("phantom_watch")
        payload: Dict[str, Any] = {
            "bot": {"address": bot["address"]} if bot else None,
            "phantom": {"address": phantom["address"]} if phantom else None,
            "jupiter_configured": bool(self.settings.jupiter_api_key),
            "rpc": "helius" if self.settings.helius_api_key else "public",
        }
        if bot and balances:
            try:
                payload["bot"]["balances"] = self.rpc.balances(bot["address"])
            except SolanaUnavailable as exc:
                payload["bot"]["error"] = str(exc)
        return payload

    def create_wallet(self) -> Dict[str, Any]:
        try:
            return self.wallets.create_bot()
        except WalletUnavailable as exc:
            raise TradingError(str(exc)) from exc

    def link_phantom(self, address: str) -> Dict[str, Any]:
        try:
            return self.wallets.link_phantom(address)
        except ValueError as exc:
            raise TradingError(str(exc)) from exc

    def status(self) -> Dict[str, Any]:
        state = self.repos.trading.state()
        paper = self.portfolio("paper", include_live=False)
        signals = self.repos.trading.latest_signals(limit=20)
        backtests = self.backtests(limit=5)
        wallet = self.wallet(balances=False)
        promotion = self.live_gate(state)
        return {
            "enabled": self.settings.trading_enabled,
            "mode": state.get("mode") or "paper",
            "strategy": state.get("strategy") or "composite",
            "strategies": rulebook.catalog(),
            "universe": self._universe(),
            "armed": bool(state.get("armed")),
            "kill_reason": state.get("kill_reason"),
            "caps": self._config(state).to_dict(),
            "scan_time_utc": state.get("scan_time_utc"),
            "guard_minutes": state.get("guard_minutes"),
            "next_scan_at": state.get("next_scan_at"),
            "last_scan_at": state.get("last_scan_at"),
            "last_scan": self.repos.trading.last_scan(),
            "last_guard_at": state.get("last_guard_at"),
            "gate": {
                "passed": promotion["passed"],
                "reason": "; ".join(promotion["reasons"]) or "all promotion evidence is current",
                "reasons": promotion["reasons"],
                "checks": promotion["checks"],
                "strategy": promotion["strategy"],
                "backtest": promotion["backtest"],
                "paper": promotion["paper"],
                "evidence_basis": promotion["evidence_basis"],
                "checked_at": promotion["checked_at"],
            },
            "readiness": promotion["reasons"],
            "paper": paper,
            "signals": signals,
            "positions": self.repos.trading.positions("live" if state.get("mode") == "live" else "paper", "open"),
            "orders": self.repos.trading.orders(limit=20),
            "backtests": backtests,
            "events": self.repos.trading.events(limit=40),
            "wallet": wallet,
            "live_configured": bool(self.settings.jupiter_api_key),
            "disclaimer": "Signals are research, not advice. Backtests and paper results do not guarantee future returns.",
        }

    def _regime_bars(self) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """BTC and SOL over the same 2,000-bar window the lab and the scan share."""
        rows: Dict[str, List[Dict[str, Any]]] = {}
        for symbol in (regime_engine.PRIMARY, regime_engine.FALLBACK):
            record = self.repos.assets.find_by_symbol(symbol, "crypto")
            rows[symbol] = (
                self.repos.prices.bars(int(record["id"]), limit=2000) if record else []
            )
        return rows[regime_engine.PRIMARY], rows[regime_engine.FALLBACK]

    def _universe(self) -> List[Dict[str, Any]]:
        """Every tradable symbol with its stored daily coverage, for the hub."""
        rows = []
        for symbol in TRADABLE_SYMBOLS:
            spec = asset_spec(symbol) or {}
            record = self.repos.assets.find_by_symbol(symbol, "crypto")
            asset_id = int(record["id"]) if record else None
            latest = self.repos.prices.latest_bar(asset_id) if asset_id else None
            rows.append(
                {
                    "symbol": symbol,
                    "mint": spec.get("mint"),
                    "bars": self.repos.prices.bar_count(asset_id) if asset_id else 0,
                    "last_ts": latest.get("ts") if latest else None,
                }
            )
        return rows

    def explain_signal(self, signal_id: int) -> Dict[str, Any]:
        signal = self.repos.trading.signal(signal_id)
        if not signal:
            raise TradingError("signal not found")
        facts = signal.get("facts") or []
        verified = [
            "{}: {}{}".format(f.get("label") or f.get("key"), f.get("value"), " " + str(f.get("unit")) if f.get("unit") else "")
            for f in facts
        ]
        payload: Dict[str, Any] = {
            "signal_id": signal_id,
            "symbol": signal.get("symbol"),
            "strategy": signal.get("strategy"),
            "verified_facts": verified,
            "risk": signal.get("reason") or "approved by the deterministic risk engine",
            "evidence": signal.get("evidence") or [],
            "interpretation": None,
            "ai_generated": False,
        }
        if not self.ollama:
            return payload
        try:
            status = self.ollama.status()
            if not status.available:
                payload["ai_note"] = "AI unavailable: {}".format(status.reason)
                return payload
            import json

            prompt = json.dumps(
                {
                    "signal": {
                        "symbol": signal.get("symbol"),
                        "strategy": signal.get("strategy"),
                        "entry": signal.get("entry"),
                        "stop": signal.get("stop"),
                        "target": signal.get("target"),
                        "rr": signal.get("rr"),
                    },
                    "verified_facts": facts,
                    "instructions": "Explain what the facts show. Cite fact keys. No price predictions, no guarantees, no new facts.",
                },
                default=str,
            )
            raw = self.ollama.generate_json(
                status.model or "",
                "You are a cautious research analyst. Separate facts from interpretation. Never invent a number or a source.",
                prompt,
            )
            sections = [str(raw.get("summary") or "").strip()]
            risks = [str(r).strip() for r in (raw.get("risks") or []) if str(r).strip()]
            changes = [str(c).strip() for c in (raw.get("what_would_change_view") or []) if str(c).strip()]
            if risks:
                sections.append("Risks: " + "; ".join(risks))
            if changes:
                sections.append("What would change this view: " + "; ".join(changes))
            payload["interpretation"] = "\n\n".join(s for s in sections if s)
            payload["ai_generated"] = True
            payload["model"] = status.model
        except Exception as exc:  # a local model failure must not break the desk
            payload["ai_note"] = "AI unavailable: {}".format(exc)
        return payload

    def verify_token(self, symbol: str) -> Dict[str, Any]:
        spec = asset_spec(symbol)
        if not spec:
            raise TradingError("asset is not on the allowlist")
        symbol = spec["symbol"]
        try:
            return self.verifier.verify(symbol, spec["mint"])
        except TokenUnavailable as exc:
            self._record_verification_failure(
                symbol, spec["mint"], "unavailable", [str(exc)]
            )
            raise TradingError("token verification unavailable: {}".format(exc)) from exc
        except TokenRejected as exc:
            self._record_verification_failure(
                symbol,
                spec["mint"],
                "rejected",
                exc.reasons,
                checks=exc.checks,
                metadata=exc.metadata,
            )
            raise TradingError("token verification failed: {}".format(exc)) from exc

    def _record_verification_failure(
        self,
        symbol: str,
        mint: str,
        status: str,
        reasons: List[str],
        *,
        checks: Optional[List[Dict[str, Any]]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.repos.trading.add_event(
            kind="verification",
            level="error",
            mode="live",
            message="Token verification {} for {}: {}".format(
                status, symbol, "; ".join(reasons)
            ),
            context={
                "action": "preflight",
                "status": status,
                "symbol": symbol,
                "mint": mint,
                "reasons": reasons,
                "checks": checks or [],
                "metadata": metadata or {},
                "thresholds": {
                    "min_liquidity_usd": self.settings.token_min_liquidity_usd,
                    "min_volume_24h_usd": self.settings.token_min_volume_24h_usd,
                },
            },
        )

    def quote(self, symbol: str, amount_usd: float = 100.0) -> Dict[str, Any]:
        spec = asset_spec(symbol)
        if not spec:
            raise TradingError("asset is not on the allowlist")
        symbol = spec["symbol"]
        asset_id = self._ensure_asset(symbol)
        stored = self._quote(asset_id)
        payload: Dict[str, Any] = {
            "symbol": symbol,
            "mint": spec["mint"],
            "stored": stored,
            "stored_age_seconds": self._quote_age(stored),
        }
        if self.jupiter.configured and symbol != "USDC":
            try:
                body = self.jupiter.order(
                    input_mint=spec["mint"] if symbol == "SOL" else "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
                    output_mint="EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v" if symbol == "SOL" else spec["mint"],
                    amount=int(amount_usd * 1_000_000) if symbol != "SOL" else int((amount_usd / (stored["price"] if stored else 1)) * 1_000_000_000),
                )
                payload["jupiter"] = {
                    "in_amount": body.get("inAmount"),
                    "out_amount": body.get("outAmount"),
                    "price_impact": body.get("priceImpact"),
                    "request_id": body.get("requestId"),
                }
            except Exception as exc:
                payload["jupiter_error"] = str(exc)
        return payload
