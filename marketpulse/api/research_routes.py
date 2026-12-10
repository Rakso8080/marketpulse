"""HTTP surface for public-flow research.

These routes expose observations, never trading evidence. The trading status
payload and promotion gate do not include or read this data.
"""

from __future__ import annotations

from typing import Any

from marketpulse.api.router import BadRequest, Request, Response
from marketpulse.research import DISCLAIMER


def register(router: Any, container: Any) -> None:
    research = container.research_flow

    @router.get("/api/research/status", "Latest public-flow observations and run status")
    def research_status(request: Request) -> Response:
        limit = max(1, min(request.query_int("limit", 100), 500))
        return Response.json(research.status(limit=limit))

    @router.get("/api/research/observations", "Stored public-flow observations")
    def research_observations(request: Request) -> Response:
        limit = max(1, min(request.query_int("limit", 100), 500))
        symbol = request.query_one("symbol")
        kind = request.query_one("kind")
        rows = container.repos.research.observations(
            limit=limit, symbol=symbol.upper() if symbol else None, kind=kind
        )
        return Response.json(
            {"count": len(rows), "observations": rows, "disclaimer": DISCLAIMER}
        )

    @router.post("/api/research/run", "Fetch public-flow observations for the watchlist")
    def research_run(request: Request) -> Response:
        body = request.json()
        symbols = body.get("symbols")
        if symbols is not None and not isinstance(symbols, list):
            raise BadRequest("symbols must be a list of ticker strings")
        return Response.json(research.run(symbols=symbols))
