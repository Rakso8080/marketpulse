"""SQLite persistence for the Sniper desk.

This module owns every trading table. The service layer computes signals, risk
and fills; it never writes SQL. Paper fills and the paper cash balance are
committed in one transaction so a crash cannot leave a position without its
cash movement.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Sequence

from marketpulse.db.database import Database
from marketpulse.domain import to_iso, utcnow
from marketpulse.logging_setup import get_logger

log = get_logger("marketpulse.db.trading")


def _load(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _dump(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, default=str)


def _signal(row: sqlite3.Row) -> Dict[str, Any]:
    data = dict(row)
    data["facts"] = _load(data.pop("facts_json", "[]"), [])
    data["evidence"] = _load(data.pop("evidence_json", "[]"), [])
    return data


def _order(row: sqlite3.Row) -> Dict[str, Any]:
    data = dict(row)
    data["quote"] = _load(data.pop("quote_json", "{}"), {})
    return data


def _backtest(row: sqlite3.Row) -> Dict[str, Any]:
    data = dict(row)
    data["params"] = _load(data.pop("params_json", "{}"), {})
    data["universe"] = _load(data.pop("universe_json", "[]"), [])
    data["metrics"] = _load(data.pop("metrics_json", "{}"), {})
    data["equity"] = _load(data.pop("equity_json", "[]"), [])
    data["trades"] = _load(data.pop("trades_json", "[]"), [])
    data["gate"] = _load(data.pop("gate_json", "{}"), {})
    return data


STATE_FIELDS = {
    "mode",
    "armed",
    "kill_reason",
    "strategy",
    "risk_percent",
    "daily_loss_percent",
    "max_positions",
    "max_asset_percent",
    "max_invested_percent",
    "max_order_usd",
    "slippage_bps",
    "scan_time_utc",
    "guard_minutes",
    "paper_cash",
    "gate_passed",
    "gate_reason",
    "last_scan_at",
    "next_scan_at",
    "last_guard_at",
    "last_bar_ts",
}


class TradingRepository:
    def __init__(self, db: Database):
        self.db = db
        self.ensure_state()

    # -- state --------------------------------------------------------------
    def ensure_state(self) -> None:
        now = to_iso()
        self.db.execute(
            """
            INSERT INTO bot_state(id, mode, armed, updated_at)
            VALUES(1, 'paper', 0, ?)
            ON CONFLICT(id) DO NOTHING
            """,
            (now,),
        )

    def state(self) -> Dict[str, Any]:
        self.ensure_state()
        row = self.db.query_one("SELECT * FROM bot_state WHERE id=1")
        return dict(row) if row else {}

    def update_state(self, **fields: Any) -> Dict[str, Any]:
        clean = {k: v for k, v in fields.items() if k in STATE_FIELDS}
        if not clean:
            return self.state()
        clean["updated_at"] = to_iso()
        columns = ", ".join("{}=?".format(key) for key in clean)
        self.db.execute(
            "UPDATE bot_state SET {} WHERE id=1".format(columns),
            tuple(clean.values()),
        )
        return self.state()

    # -- wallets ------------------------------------------------------------
    def upsert_wallet(
        self,
        *,
        kind: str,
        address: str,
        label: Optional[str] = None,
        encrypted_key_path: Optional[str] = None,
        keychain_service: Optional[str] = None,
        keychain_account: Optional[str] = None,
        network: str = "solana-mainnet",
    ) -> int:
        now = to_iso()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM wallets WHERE kind=? AND address=?", (kind, address)
            ).fetchone()
            if row:
                conn.execute(
                    """UPDATE wallets SET label=COALESCE(?,label),
                       encrypted_key_path=COALESCE(?,encrypted_key_path),
                       keychain_service=COALESCE(?,keychain_service),
                       keychain_account=COALESCE(?,keychain_account), network=?
                       WHERE id=?""",
                    (label, encrypted_key_path, keychain_service, keychain_account, network, row["id"]),
                )
                return int(row["id"])
            cur = conn.execute(
                """INSERT INTO wallets(kind, network, address, label, encrypted_key_path,
                       keychain_service, keychain_account, created_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (
                    kind,
                    network,
                    address,
                    label,
                    encrypted_key_path,
                    keychain_service,
                    keychain_account,
                    now,
                ),
            )
            return int(cur.lastrowid or 0)

    def wallet(self, kind: str) -> Optional[Dict[str, Any]]:
        row = self.db.query_one(
            "SELECT * FROM wallets WHERE kind=? ORDER BY id DESC LIMIT 1", (kind,)
        )
        return dict(row) if row else None

    def wallets(self) -> List[Dict[str, Any]]:
        return [dict(r) for r in self.db.query("SELECT * FROM wallets ORDER BY id DESC")]

    # -- signals ------------------------------------------------------------
    def insert_signal(self, data: Dict[str, Any]) -> int:
        return self.db.insert(
            """INSERT INTO trade_signals(created_at, bar_ts, asset_id, symbol, strategy,
                   direction, score, entry, stop, target, rr, size_usd, confidence,
                   facts_json, evidence_json, status, expires_at, reason)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                data.get("created_at") or to_iso(),
                data.get("bar_ts"),
                int(data["asset_id"]),
                data["symbol"],
                data["strategy"],
                data.get("direction", "long"),
                float(data.get("score") or 0),
                data.get("entry"),
                data.get("stop"),
                data.get("target"),
                data.get("rr"),
                data.get("size_usd"),
                data.get("confidence"),
                _dump(data.get("facts") or []),
                _dump(data.get("evidence") or []),
                data.get("status", "new"),
                data.get("expires_at"),
                data.get("reason"),
            ),
        )

    def signal(self, signal_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM trade_signals WHERE id=?", (int(signal_id),))
        return _signal(row) if row else None

    def signal_for_bar(self, asset_id: int, strategy: str, bar_ts: Optional[int]) -> Optional[Dict[str, Any]]:
        if bar_ts is None:
            return None
        row = self.db.query_one(
            """SELECT * FROM trade_signals WHERE asset_id=? AND strategy=? AND bar_ts=?
               ORDER BY id DESC LIMIT 1""",
            (int(asset_id), strategy, int(bar_ts)),
        )
        return _signal(row) if row else None

    def signal_count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM trade_signals") or 0)

    def latest_signals(self, limit: int = 30, status: Optional[str] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM trade_signals WHERE 1=1"
        params: List[Any] = []
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        return [_signal(r) for r in self.db.query(sql, params)]

    def update_signal(self, signal_id: int, **fields: Any) -> None:
        allowed = {"status", "size_usd", "entry", "stop", "target", "reason"}
        clean = {k: v for k, v in fields.items() if k in allowed}
        if not clean:
            return
        self.db.execute(
            "UPDATE trade_signals SET {} WHERE id=?".format(
                ", ".join("{}=?".format(k) for k in clean)
            ),
            tuple(clean.values()) + (int(signal_id),),
        )

    def expire_signals(self, before_iso: str) -> int:
        return self.db.execute(
            "UPDATE trade_signals SET status='expired' WHERE status='new' AND expires_at IS NOT NULL AND expires_at<?",
            (before_iso,),
        )

    # -- orders / fills -----------------------------------------------------
    def create_order(self, data: Dict[str, Any]) -> int:
        existing = self.db.query_one(
            "SELECT id FROM orders WHERE client_id=?", (data["client_id"],)
        )
        if existing:
            return int(existing["id"])
        return self.db.insert(
            """INSERT INTO orders(client_id, signal_id, mode, venue, side, asset_id, symbol,
                   input_mint, output_mint, amount_in, expected_out, min_out, quote_json,
                   status, created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                data["client_id"],
                data.get("signal_id"),
                data["mode"],
                data.get("venue", "jupiter"),
                data["side"],
                data.get("asset_id"),
                data.get("symbol"),
                data.get("input_mint"),
                data.get("output_mint"),
                data.get("amount_in"),
                data.get("expected_out"),
                data.get("min_out"),
                _dump(data.get("quote") or {}),
                data.get("status", "pending"),
                data.get("created_at") or to_iso(),
            ),
        )

    def update_order(self, order_id: int, **fields: Any) -> None:
        allowed = {
            "status",
            "tx_signature",
            "error",
            "submitted_at",
            "confirmed_at",
            "expected_out",
            "min_out",
            "quote_json",
        }
        clean = {k: v for k, v in fields.items() if k in allowed}
        if "quote_json" in clean and not isinstance(clean["quote_json"], str):
            clean["quote_json"] = _dump(clean["quote_json"] or {})
        if not clean:
            return
        self.db.execute(
            "UPDATE orders SET {} WHERE id=?".format(", ".join("{}=?".format(k) for k in clean)),
            tuple(clean.values()) + (int(order_id),),
        )

    def order(self, order_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM orders WHERE id=?", (int(order_id),))
        return _order(row) if row else None

    def order_by_client(self, client_id: str) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM orders WHERE client_id=?", (client_id,))
        return _order(row) if row else None

    def orders(self, limit: int = 100, mode: Optional[str] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM orders"
        params: List[Any] = []
        if mode:
            sql += " WHERE mode=?"
            params.append(mode)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        return [_order(r) for r in self.db.query(sql, params)]

    def insert_fill(
        self,
        *,
        order_id: int,
        price: float,
        quantity: float,
        fee_usd: float = 0.0,
        slippage_bps: float = 0.0,
        tx_signature: Optional[str] = None,
    ) -> int:
        return self.db.insert(
            """INSERT INTO fills(order_id, price, quantity, fee_usd, slippage_bps,
                   tx_signature, created_at) VALUES(?,?,?,?,?,?,?)""",
            (int(order_id), float(price), float(quantity), float(fee_usd), float(slippage_bps), tx_signature, to_iso()),
        )

    # -- positions / ledger -------------------------------------------------
    def positions(self, mode: Optional[str] = None, status: Optional[str] = "open") -> List[Dict[str, Any]]:
        sql = "SELECT * FROM positions WHERE 1=1"
        params: List[Any] = []
        if mode:
            sql += " AND mode=?"
            params.append(mode)
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id DESC"
        return [dict(r) for r in self.db.query(sql, params)]

    def position(self, position_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM positions WHERE id=?", (int(position_id),))
        return dict(row) if row else None

    def paper_buy(
        self,
        *,
        order: Dict[str, Any],
        price: float,
        quantity: float,
        fee_usd: float,
        stop: Optional[float],
        target: Optional[float],
        signal_id: Optional[int],
        mint: Optional[str],
    ) -> Dict[str, Any]:
        """Open a paper position and move cash in one transaction."""
        client_id = order["client_id"]
        existing = self.order_by_client(client_id)
        if existing:
            return existing
        with self.db.transaction() as conn:
            state = conn.execute("SELECT paper_cash FROM bot_state WHERE id=1").fetchone()
            cash = float(state["paper_cash"] if state else 10000.0)
            cost = float(price) * float(quantity) + float(fee_usd)
            if cost > cash + 1e-6:
                raise ValueError("paper cash is insufficient")
            cur = conn.execute(
                """INSERT INTO orders(client_id, signal_id, mode, venue, side, asset_id, symbol,
                       input_mint, output_mint, amount_in, expected_out, min_out, quote_json,
                       status, created_at, confirmed_at)
                   VALUES(?,?, 'paper','paper','buy',?,?,?,?,?,?,?,?, 'confirmed', ?, ?)""",
                (
                    client_id,
                    signal_id,
                    order.get("asset_id"),
                    order.get("symbol"),
                    order.get("input_mint"),
                    mint,
                    cost,
                    quantity,
                    quantity,
                    _dump(order.get("quote") or {}),
                    to_iso(),
                    to_iso(),
                ),
            )
            order_id = int(cur.lastrowid or 0)
            conn.execute(
                """INSERT INTO fills(order_id, price, quantity, fee_usd, slippage_bps, created_at)
                   VALUES(?,?,?,?,?,?)""",
                (order_id, float(price), float(quantity), float(fee_usd), 0.0, to_iso()),
            )
            cur = conn.execute(
                """INSERT INTO positions(mode, asset_id, symbol, mint, quantity, avg_entry,
                       stop, target, signal_id, status, opened_at, fees_usd)
                   VALUES('paper',?,?,?,?,?,?,?,?, 'open', ?, ?)""",
                (
                    order.get("asset_id"),
                    order.get("symbol"),
                    mint,
                    float(quantity),
                    float(price),
                    stop,
                    target,
                    signal_id,
                    to_iso(),
                    float(fee_usd),
                ),
            )
            position_id = int(cur.lastrowid or 0)
            conn.execute(
                "UPDATE bot_state SET paper_cash=?, updated_at=? WHERE id=1",
                (cash - cost, to_iso()),
            )
        return {"order_id": order_id, "position_id": position_id, "cash": cash - cost}

    def paper_sell(
        self,
        *,
        position: Dict[str, Any],
        price: float,
        fee_usd: float,
        reason: str,
        order: Dict[str, Any],
    ) -> Dict[str, Any]:
        position_id = int(position["id"])
        existing = self.order_by_client(order["client_id"])
        if existing:
            return existing
        quantity = float(position["quantity"])
        proceeds = float(price) * quantity - float(fee_usd)
        pnl = proceeds - float(position["avg_entry"]) * quantity - float(position.get("fees_usd") or 0)
        with self.db.transaction() as conn:
            cur = conn.execute(
                """INSERT INTO orders(client_id, signal_id, mode, venue, side, asset_id, symbol,
                       input_mint, output_mint, amount_in, expected_out, min_out, quote_json,
                       status, created_at, confirmed_at)
                   VALUES(?,?, 'paper','paper','sell',?,?,?,?,?,?,?,?, 'confirmed', ?, ?)""",
                (
                    order["client_id"],
                    position.get("signal_id"),
                    position.get("asset_id"),
                    position.get("symbol"),
                    position.get("mint"),
                    order.get("output_mint"),
                    quantity,
                    proceeds,
                    proceeds,
                    _dump(order.get("quote") or {}),
                    to_iso(),
                    to_iso(),
                ),
            )
            order_id = int(cur.lastrowid or 0)
            conn.execute(
                """INSERT INTO fills(order_id, price, quantity, fee_usd, slippage_bps, created_at)
                   VALUES(?,?,?,?,?,?)""",
                (order_id, float(price), quantity, float(fee_usd), 0.0, to_iso()),
            )
            conn.execute(
                """UPDATE positions SET status='closed', closed_at=?, exit_price=?,
                       realized_pnl=?, close_reason=? WHERE id=?""",
                (to_iso(), float(price), pnl, reason, position_id),
            )
            conn.execute(
                "UPDATE bot_state SET paper_cash=paper_cash+?, updated_at=? WHERE id=1",
                (proceeds, to_iso()),
            )
        return {"order_id": order_id, "position_id": position_id, "pnl": pnl}

    def open_position_live(
        self,
        *,
        asset_id: int,
        symbol: str,
        mint: Optional[str],
        quantity: float,
        price: float,
        stop: Optional[float],
        target: Optional[float],
        signal_id: Optional[int],
        fee_usd: float,
    ) -> int:
        return self.db.insert(
            """INSERT INTO positions(mode, asset_id, symbol, mint, quantity, avg_entry,
                   stop, target, signal_id, status, opened_at, fees_usd)
               VALUES('live',?,?,?,?,?,?,?,?, 'open', ?, ?)""",
            (asset_id, symbol, mint, quantity, price, stop, target, signal_id, to_iso(), fee_usd),
        )

    def close_position(
        self,
        position_id: int,
        *,
        exit_price: float,
        realized_pnl: float,
        reason: str,
        fee_usd: float = 0.0,
    ) -> None:
        self.db.execute(
            """UPDATE positions SET status='closed', closed_at=?, exit_price=?,
                   realized_pnl=?, fees_usd=fees_usd+?, close_reason=? WHERE id=?""",
            (to_iso(), float(exit_price), float(realized_pnl), float(fee_usd), reason, int(position_id)),
        )

    def snapshot(
        self,
        *,
        mode: str,
        equity: float,
        cash: float,
        invested: float,
        realized_pnl: float,
        unrealized_pnl: float,
        payload: Optional[Dict[str, Any]] = None,
    ) -> int:
        return self.db.insert(
            """INSERT INTO portfolio_snapshots(mode, ts, equity, cash, invested,
                   realized_pnl, unrealized_pnl, payload_json) VALUES(?,?,?,?,?,?,?,?)""",
            (mode, to_iso(), equity, cash, invested, realized_pnl, unrealized_pnl, _dump(payload or {})),
        )

    def snapshots(self, mode: str, limit: int = 200) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM portfolio_snapshots WHERE mode=? ORDER BY id DESC LIMIT ?",
            (mode, int(limit)),
        )
        out = []
        for row in reversed(rows):
            item = dict(row)
            item["payload"] = _load(item.pop("payload_json", "{}"), {})
            out.append(item)
        return out

    def reset_paper(self, cash: float = 10000.0) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM fills WHERE order_id IN (SELECT id FROM orders WHERE mode='paper')")
            conn.execute("DELETE FROM orders WHERE mode='paper'")
            conn.execute("DELETE FROM positions WHERE mode='paper'")
            conn.execute("DELETE FROM portfolio_snapshots WHERE mode='paper'")
            conn.execute(
                "UPDATE bot_state SET paper_cash=?, updated_at=? WHERE id=1",
                (float(cash), to_iso()),
            )

    def realized_pnl(self, mode: str) -> float:
        return float(
            self.db.scalar(
                "SELECT COALESCE(SUM(realized_pnl),0) FROM positions WHERE mode=? AND status='closed'",
                (mode,),
            )
            or 0
        )

    # -- backtests ----------------------------------------------------------
    def create_backtest(self, data: Dict[str, Any]) -> int:
        return self.db.insert(
            """INSERT INTO backtest_runs(created_at, strategy, params_json, universe_json,
                   start_ts, end_ts, bar_count, status)
               VALUES(?,?,?,?,?,?,?, 'running')""",
            (
                to_iso(),
                data.get("strategy", "composite"),
                _dump(data.get("params") or {}),
                _dump(data.get("universe") or []),
                data.get("start_ts"),
                data.get("end_ts"),
                int(data.get("bar_count") or 0),
            ),
        )

    def complete_backtest(
        self,
        run_id: int,
        *,
        metrics: Dict[str, Any],
        equity: List[Dict[str, Any]],
        trades: List[Dict[str, Any]],
        gate: Dict[str, Any],
        status: str = "completed",
        error: Optional[str] = None,
        start_ts: Optional[int] = None,
        end_ts: Optional[int] = None,
        bar_count: Optional[int] = None,
    ) -> None:
        self.db.execute(
            """UPDATE backtest_runs SET status=?, finished_at=?, metrics_json=?,
                   equity_json=?, trades_json=?, gate_json=?, error=?, start_ts=?,
                   end_ts=?, bar_count=? WHERE id=?""",
            (
                status,
                to_iso(),
                _dump(metrics),
                _dump(equity),
                _dump(trades),
                _dump(gate),
                error,
                start_ts,
                end_ts,
                int(bar_count or 0),
                int(run_id),
            ),
        )
        if trades:
            self.db.execute_many(
                """INSERT INTO backtest_trades(run_id, symbol, entry_ts, exit_ts, entry,
                       exit, quantity, pnl, pnl_pct, reason, bars_held)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    (
                        int(run_id),
                        t["symbol"],
                        int(t["entry_ts"]),
                        int(t["exit_ts"]),
                        float(t["entry"]),
                        float(t["exit"]),
                        float(t["quantity"]),
                        float(t["pnl"]),
                        float(t["pnl_pct"]),
                        t.get("reason"),
                        int(t.get("bars_held") or 0),
                    )
                    for t in trades
                ],
            )

    def backtest(self, run_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM backtest_runs WHERE id=?", (int(run_id),))
        return _backtest(row) if row else None

    def latest_backtest(self, strategy: str) -> Optional[Dict[str, Any]]:
        row = self.db.query_one(
            "SELECT * FROM backtest_runs WHERE strategy=? ORDER BY id DESC LIMIT 1",
            (strategy,),
        )
        return _backtest(row) if row else None

    def paper_evidence(self, strategy: str = "", symbols: Sequence[str] = ()) -> Dict[str, Any]:
        """Closed paper trades attributable to one rule on live-eligible assets.

        Promotion evidence must describe the desk that can actually trade. A
        position without a signal, a position from another rule, a manual
        close, or an asset that cannot pass the live verifier is excluded.
        """
        rows: List[sqlite3.Row] = []
        if strategy:
            rows = self.db.query(
                """SELECT p.symbol, p.realized_pnl, p.avg_entry, p.quantity,
                          p.fees_usd, p.closed_at, p.close_reason, s.strategy
                   FROM positions p JOIN trade_signals s ON s.id=p.signal_id
                   WHERE p.mode='paper' AND p.status='closed' AND s.strategy=?
                   ORDER BY p.closed_at""",
                (strategy,),
            )
        live = {str(symbol) for symbol in symbols}
        counted = [
            row
            for row in rows
            if row["close_reason"] != "manual" and row["symbol"] in live
        ]
        manual = [row for row in rows if row["close_reason"] == "manual"]
        research = [row for row in rows if row["symbol"] not in live]

        returns = []
        for row in counted:
            cost = abs(float(row["avg_entry"] or 0) * float(row["quantity"] or 0))
            cost += abs(float(row["fees_usd"] or 0))
            if cost > 0:
                returns.append(float(row["realized_pnl"] or 0) / cost * 100.0)
        return {
            "trades": len(counted),
            "expectancy_pct": sum(returns) / len(returns) if returns else 0.0,
            "total_pnl": sum(float(row["realized_pnl"] or 0) for row in counted),
            "last_closed_at": counted[-1]["closed_at"] if counted else None,
            "excluded_manual": len(manual),
            "excluded_research": len(research),
            "basis": (
                "rule '{}' · live-eligible assets only · manual closes excluded".format(strategy)
                if strategy
                else "no resolved rule; paper trades cannot count"
            ),
        }

    def record_scan(
        self,
        *,
        scanned_at: str,
        mode: str,
        strategy: Optional[str],
        rule: Optional[str],
        regime: Dict[str, Any],
        results: List[Dict[str, Any]],
        signal_count: int,
        message: Optional[str] = None,
    ) -> int:
        return self.db.insert(
            """INSERT INTO trading_scans(scanned_at, mode, strategy, rule,
                   regime_json, results_json, signal_count, message)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                scanned_at,
                mode,
                strategy,
                rule,
                _dump(regime),
                _dump(results),
                int(signal_count),
                message,
            ),
        )

    def last_scan(self) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM trading_scans ORDER BY id DESC LIMIT 1")
        if not row:
            return None
        data = dict(row)
        data["regime"] = _load(data.pop("regime_json", "{}"), {})
        data["results"] = _load(data.pop("results_json", "[]"), [])
        return data

    def backtests(self, limit: int = 20) -> List[Dict[str, Any]]:
        rows = self.db.query("SELECT * FROM backtest_runs ORDER BY id DESC LIMIT ?", (int(limit),))
        return [_backtest(r) for r in rows]

    # -- audit --------------------------------------------------------------
    def add_event(
        self,
        *,
        kind: str,
        message: str,
        level: str = "info",
        mode: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> int:
        return self.db.insert(
            "INSERT INTO trading_events(created_at, mode, level, kind, message, context_json) VALUES(?,?,?,?,?,?)",
            (to_iso(), mode, level, kind, message, _dump(context or {})),
        )

    def recent_catalyst(self, symbol: str, since_iso: str) -> Optional[Dict[str, Any]]:
        row = self.db.query_one(
            """
            SELECT id, symbol, claim, source_url, source_title, published_at, retrieved_at,
                   confidence, corroboration
            FROM mission_findings
            WHERE UPPER(COALESCE(symbol,''))=UPPER(?) AND kind='fact'
              AND confidence>=0.6 AND corroboration IN ('corroborated','single-source')
              AND retrieved_at>=?
            ORDER BY confidence DESC, id DESC LIMIT 1
            """,
            (symbol, since_iso),
        )
        if not row:
            return None
        item = dict(row)
        item["verified"] = True
        item["source"] = "mission finding"
        item["url"] = item.get("source_url")
        item["as_of"] = item.get("published_at") or item.get("retrieved_at")
        item["title"] = item.get("source_title") or item.get("claim")
        return item

    def events(self, limit: int = 100) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM trading_events ORDER BY id DESC LIMIT ?", (int(limit),)
        )
        out = []
        for row in rows:
            item = dict(row)
            item["context"] = _load(item.pop("context_json", "{}"), {})
            out.append(item)
        return out
