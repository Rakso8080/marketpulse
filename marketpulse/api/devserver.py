"""Stdlib HTTP server for the same router.

Exists so the backend runs on a machine with no installable web framework. It is
a development server: single-process, threaded, no TLS, bound to loopback by
default. Production use should go through the FastAPI/ASGI app under uvicorn.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Tuple
from urllib.parse import parse_qs, urlsplit

from marketpulse import __version__
from marketpulse.api.router import Request
from marketpulse.logging_setup import get_logger

log = get_logger("marketpulse.api.devserver")


class _Handler(BaseHTTPRequestHandler):
    server_version = "MarketPulse/" + __version__
    protocol_version = "HTTP/1.1"

    def _dispatch(self) -> None:
        parsed = urlsplit(self.path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length else b""
        headers: Dict[str, str] = {}
        for key, value in self.headers.items():
            headers[key.lower()] = value

        request = Request(
            method=self.command,
            path=parsed.path or "/",
            query=parse_qs(parsed.query, keep_blank_values=True),
            headers=headers,
            body=body,
            remote=self.client_address[0] if self.client_address else "",
        )
        response = self.server.container.router.dispatch(request)
        self.send_response(response.status)
        for key, value in response.all_headers().items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(response.body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    do_GET = _dispatch
    do_POST = _dispatch
    do_DELETE = _dispatch
    do_OPTIONS = _dispatch
    do_HEAD = _dispatch

    def log_message(self, fmt: str, *args: Any) -> None:
        log.info("%s - %s", self.address_string(), fmt % args)


class DevServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: Tuple[str, int], container: Any):
        self.container = container
        super().__init__(address, _Handler)


def create_server(container: Any, host: str = "127.0.0.1", port: int = 8787) -> DevServer:
    return DevServer((host, int(port)), container)


def serve(container: Any, host: str = "127.0.0.1", port: int = 8787) -> None:
    server = create_server(container, host, port)
    url = "http://{}:{}".format(host, server.server_address[1])
    print("MarketPulse {} listening on {}".format(__version__, url))
    print("Bind is loopback-only by default. Press Ctrl+C to stop.")
    container.automation.start()
    container.trading_scheduler.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nshutting down")
    finally:
        container.trading_scheduler.stop()
        container.automation.stop()
        server.server_close()
