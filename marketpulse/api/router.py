"""A tiny, dependency-free HTTP router.

The same route table is served by three adapters:

* ``api.devserver``  — stdlib HTTP server, works with zero installed packages
* ``api.asgi``       — pure ASGI, works under uvicorn/hypercorn if installed
* ``api.fastapi_app`` — real FastAPI app that mounts the ASGI adapter

So FastAPI is the intended production surface, but the application is not
hostage to an install that has not happened yet.
"""

from __future__ import annotations

import json
import re
import sqlite3
import traceback
from dataclasses import dataclass, field
from datetime import datetime, date, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote

from marketpulse.logging_setup import get_logger

log = get_logger("marketpulse.api")


class ApiError(Exception):
    status = 500
    code = "internal_error"

    def __init__(self, message: str, *, details: Any = None):
        super().__init__(message)
        self.message = message
        self.details = details


class BadRequest(ApiError):
    status = 400
    code = "bad_request"


class NotFound(ApiError):
    status = 404
    code = "not_found"


def _json_default(value: Any) -> Any:
    if isinstance(value, sqlite3.Row):
        return dict(value)
    if isinstance(value, (datetime, date)):
        moment = value
        if isinstance(moment, datetime) and moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.isoformat().replace("+00:00", "Z")
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, set):
        return sorted(value)
    return str(value)


def dumps(payload: Any) -> bytes:
    return json.dumps(payload, default=_json_default, separators=(",", ":")).encode("utf-8")


@dataclass
class Request:
    method: str
    path: str
    query: Dict[str, List[str]] = field(default_factory=dict)
    headers: Dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    scheme: str = "http"
    remote: str = ""

    def query_one(self, name: str, default: Optional[str] = None) -> Optional[str]:
        values = self.query.get(name)
        return values[0] if values else default

    def query_int(self, name: str, default: int) -> int:
        raw = self.query_one(name)
        if raw is None or raw == "":
            return default
        try:
            return int(raw)
        except ValueError:
            raise BadRequest("query parameter '{}' must be an integer".format(name))

    def query_bool(self, name: str, default: bool = False) -> bool:
        raw = self.query_one(name)
        if raw is None:
            return default
        return raw.lower() in {"1", "true", "yes", "on"}

    def json(self) -> Dict[str, Any]:
        if not self.body:
            return {}
        try:
            parsed = json.loads(self.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise BadRequest("request body must be valid JSON") from exc
        if not isinstance(parsed, dict):
            raise BadRequest("request body must be a JSON object")
        return parsed


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    content_type: str = "application/json; charset=utf-8"
    headers: Dict[str, str] = field(default_factory=dict)

    @classmethod
    def json(cls, payload: Any, status: int = 200) -> "Response":
        return cls(status=status, body=dumps(payload))

    @classmethod
    def text(cls, payload: str, status: int = 200, content_type: str = "text/plain; charset=utf-8") -> "Response":
        return cls(status=status, body=payload.encode("utf-8"), content_type=content_type)

    @classmethod
    def error(
        cls,
        message: str,
        status: int = 400,
        code: str = "bad_request",
        details: Any = None,
    ) -> "Response":
        payload: Dict[str, Any] = {"error": {"code": code, "message": message}}
        if details is not None:
            payload["error"]["details"] = details
        return cls.json(payload, status=status)

    def all_headers(self) -> Dict[str, str]:
        headers = dict(self.headers)
        headers.setdefault("Content-Type", self.content_type)
        headers["Content-Length"] = str(len(self.body))
        headers.setdefault("X-Content-Type-Options", "nosniff")
        return headers


@dataclass
class Route:
    method: str
    template: str
    handler: Callable[..., Response]
    summary: str = ""
    regex: re.Pattern = field(init=False)

    def __post_init__(self) -> None:
        pattern = re.sub(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", r"(?P<\1>[^/]+)", self.template)
        self.regex = re.compile("^" + pattern + "$")


class Router:
    def __init__(self, cors_origins: Tuple[str, ...] = ()):
        self.routes: List[Route] = []
        self.cors_origins = tuple(cors_origins)

    def add(
        self, method: str, template: str, handler: Callable[..., Response], summary: str = ""
    ) -> None:
        self.routes.append(Route(method.upper(), template, handler, summary))

    def get(self, template: str, summary: str = "") -> Callable:
        def decorator(handler: Callable[..., Response]) -> Callable[..., Response]:
            self.add("GET", template, handler, summary)
            return handler

        return decorator

    def post(self, template: str, summary: str = "") -> Callable:
        def decorator(handler: Callable[..., Response]) -> Callable[..., Response]:
            self.add("POST", template, handler, summary)
            return handler

        return decorator

    def delete(self, template: str, summary: str = "") -> Callable:
        def decorator(handler: Callable[..., Response]) -> Callable[..., Response]:
            self.add("DELETE", template, handler, summary)
            return handler

        return decorator

    def dispatch(self, request: Request) -> Response:
        path = request.path or "/"
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/")

        if request.method == "OPTIONS":
            return self._cors(request, Response(status=204))

        allowed: List[str] = []
        for route in self.routes:
            match = route.regex.match(path)
            if not match:
                continue
            allowed.append(route.method)
            if route.method != request.method:
                continue
            params = {k: unquote(v) for k, v in match.groupdict().items()}
            try:
                return self._cors(request, route.handler(request, **params))
            except ApiError as exc:
                return self._cors(
                    request,
                    Response.error(exc.message, status=exc.status, code=exc.code, details=exc.details),
                )
            except Exception as exc:  # never leak a traceback to a client
                log.error("unhandled error on %s %s: %s\n%s", request.method, path, exc, traceback.format_exc())
                return self._cors(
                    request,
                    Response.error(
                        "internal error while handling the request",
                        status=500,
                        code="internal_error",
                    ),
                )

        if allowed:
            response = Response.error(
                "method {} not allowed for {}".format(request.method, path),
                status=405,
                code="method_not_allowed",
            )
            response.headers["Allow"] = ", ".join(sorted(set(allowed)))
            return self._cors(request, response)
        return self._cors(
            request, Response.error("no route for {}".format(path), status=404, code="not_found")
        )

    def _cors(self, request: Request, response: Response) -> Response:
        origin = request.headers.get("origin")
        if origin and origin in self.cors_origins:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type, Accept"
            response.headers["Access-Control-Max-Age"] = "600"
        return response

    def describe(self) -> List[Dict[str, str]]:
        return [
            {"method": route.method, "path": route.template, "summary": route.summary}
            for route in self.routes
        ]
