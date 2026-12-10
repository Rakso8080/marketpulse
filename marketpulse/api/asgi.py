"""Pure-ASGI adapter for the framework-neutral router.

No third-party dependency: this works under uvicorn, hypercorn, daphne, or the
``asgi2`` test harness. It is the app FastAPI mounts.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict
from urllib.parse import parse_qs

from marketpulse.api.router import Request
from marketpulse.logging_setup import get_logger

log = get_logger("marketpulse.api.asgi")


class ASGIApp:
    def __init__(self, container: Any):
        self.container = container
        self.router = container.router

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "lifespan":
            while True:
                message = await receive()
                if message.get("type") == "lifespan.startup":
                    self.container.automation.start()
                    self.container.trading_scheduler.start()
                    await send({"type": "lifespan.startup.complete"})
                elif message.get("type") == "lifespan.shutdown":
                    self.container.trading_scheduler.stop()
                    self.container.automation.stop()
                    await send({"type": "lifespan.shutdown.complete"})
                    return

        if scope.get("type") != "http":
            return

        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body", False):
                break

        headers = {}
        for key, value in scope.get("headers") or []:
            try:
                headers[key.decode("latin-1").lower()] = value.decode("latin-1")
            except (UnicodeDecodeError, AttributeError):
                continue

        request = Request(
            method=str(scope.get("method") or "GET").upper(),
            path=str(scope.get("path") or "/"),
            query=parse_qs((scope.get("query_string") or b"").decode("latin-1"), keep_blank_values=True),
            headers=headers,
            body=body,
            scheme=str(scope.get("scheme") or "http"),
            remote=str((scope.get("client") or ("", 0))[0]),
        )

        # Handlers do blocking SQLite/HTTP work, so keep them off the event loop.
        response = await asyncio.to_thread(self.router.dispatch, request)

        raw_headers = [
            (key.lower().encode("latin-1"), value.encode("latin-1"))
            for key, value in response.all_headers().items()
        ]
        await send(
            {"type": "http.response.start", "status": response.status, "headers": raw_headers}
        )
        await send({"type": "http.response.body", "body": response.body})
