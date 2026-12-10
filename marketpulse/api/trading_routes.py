"""HTTP surface for the Sniper desk.

Handlers stay thin: validate, call ``container.trading``, return JSON. Every
secret stays server-side; the wallet endpoint exposes public addresses only.
"""

from __future__ import annotations

from typing import Any

from marketpulse.api.router import BadRequest, NotFound, Request, Response
from marketpulse.trading.service import TradingError


def _body(request: Request) -> dict:
    return request.json()


def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except TradingError as exc:
        raise BadRequest(str(exc)) from exc


def register(router: Any, container: Any) -> None:
    trading = container.trading

    @router.get("/api/trading/status", "Sniper status, caps, signals and audit")
    def trading_status(request: Request) -> Response:
        return Response.json(trading.status())

    @router.get("/api/trading/signals", "Latest Sniper signals")
    def trading_signals(request: Request) -> Response:
        limit = max(1, min(request.query_int("limit", 30), 100))
        return Response.json({"signals": container.repos.trading.latest_signals(limit=limit)})

    @router.post("/api/trading/scan", "Run the deterministic Sniper scan")
    def trading_scan(request: Request) -> Response:
        body = _body(request)
        symbols = body.get("symbols") if isinstance(body.get("symbols"), list) else None
        return Response.json(_call(trading.scan, symbols=symbols, execute_paper=bool(body.get("execute_paper", False))))

    @router.post("/api/trading/backfill", "Backfill long daily history for backtests")
    def trading_backfill(request: Request) -> Response:
        body = _body(request)
        symbols = body.get("symbols") if isinstance(body.get("symbols"), list) else None
        limit = max(100, min(int(body.get("limit") or 2000), 3000))
        return Response.json(_call(trading.backfill, symbols, limit))

    @router.post("/api/trading/backtests", "Run a historical backtest")
    def trading_backtest(request: Request) -> Response:
        return Response.json(_call(trading.run_backtest, _body(request)))

    @router.get("/api/trading/backtests", "Recent backtests")
    def trading_backtests(request: Request) -> Response:
        return Response.json({"backtests": trading.backtests(limit=20)})

    @router.get("/api/trading/backtests/{run_id}", "One backtest with trades and equity")
    def trading_backtest_one(request: Request, run_id: str) -> Response:
        try:
            parsed = int(run_id)
        except ValueError as exc:
            raise BadRequest("run_id must be an integer") from exc
        run = trading.backtest(parsed)
        if not run:
            raise NotFound("backtest not found")
        return Response.json(run)

    @router.post("/api/trading/execute/{signal_id}", "Execute one approved signal")
    def trading_execute(request: Request, signal_id: str) -> Response:
        try:
            parsed = int(signal_id)
        except ValueError as exc:
            raise BadRequest("signal_id must be an integer") from exc
        return Response.json(_call(trading.execute_signal, parsed))

    @router.post("/api/trading/signals/{signal_id}/explain", "Explain a signal with facts and optional local AI")
    def trading_explain(request: Request, signal_id: str) -> Response:
        try:
            parsed = int(signal_id)
        except ValueError as exc:
            raise BadRequest("signal_id must be an integer") from exc
        return Response.json(_call(trading.explain_signal, parsed))

    @router.get("/api/trading/positions", "Open Sniper positions")
    def trading_positions(request: Request) -> Response:
        mode = request.query_one("mode")
        if mode not in (None, "paper", "live"):
            raise BadRequest("mode must be paper or live")
        return Response.json({"positions": container.repos.trading.positions(mode, "open")})

    @router.post("/api/trading/positions/{position_id}/close", "Close one paper or live position")
    def trading_close(request: Request, position_id: str) -> Response:
        try:
            parsed = int(position_id)
        except ValueError as exc:
            raise BadRequest("position_id must be an integer") from exc
        return Response.json(_call(trading.close_position, parsed))

    @router.get("/api/trading/orders", "Recent Sniper orders")
    def trading_orders(request: Request) -> Response:
        return Response.json({"orders": container.repos.trading.orders(limit=100)})

    @router.post("/api/trading/paper/reset", "Reset the paper portfolio")
    def trading_paper_reset(request: Request) -> Response:
        return Response.json(trading.reset_paper())

    @router.post("/api/trading/guard", "Run the stop/target guard now")
    def trading_guard(request: Request) -> Response:
        return Response.json(trading.guard())

    @router.get("/api/trading/wallet", "Bot and Phantom addresses, optionally balances")
    def trading_wallet(request: Request) -> Response:
        return Response.json(trading.wallet(balances=request.query_bool("balances", False)))

    @router.post("/api/trading/wallet", "Create the dedicated bot wallet")
    def trading_wallet_create(request: Request) -> Response:
        return Response.json(_call(trading.create_wallet))

    @router.post("/api/trading/wallet/phantom", "Link a Phantom address read-only")
    def trading_wallet_phantom(request: Request) -> Response:
        body = _body(request)
        address = str(body.get("address") or "")
        return Response.json(_call(trading.link_phantom, address))

    @router.post("/api/trading/bot", "Configure caps, mode or arm/disarm the bot")
    def trading_bot(request: Request) -> Response:
        body = _body(request)
        action = body.pop("action", None)
        if action == "arm":
            return Response.json(_call(trading.arm, str(body.get("confirm") or "")))
        if action == "disarm":
            return Response.json(trading.disarm())
        if action == "clear_kill":
            return Response.json(trading.clear_kill())
        if action == "kill":
            return Response.json(trading.kill(close_positions=bool(body.get("close_positions"))))
        if action:
            raise BadRequest("unknown bot action")
        return Response.json(_call(trading.configure, body))

    @router.get("/api/trading/token", "Verify an allowlisted mint before live execution")
    def trading_token(request: Request) -> Response:
        symbol = request.query_one("symbol") or "JUP"
        return Response.json(_call(trading.verify_token, symbol))

    @router.get("/api/trading/quote", "Stored quote and optional Jupiter quote")
    def trading_quote(request: Request) -> Response:
        symbol = request.query_one("symbol") or "SOL"
        amount = request.query_int("amount_usd", 100)
        return Response.json(_call(trading.quote, symbol, float(amount)))
