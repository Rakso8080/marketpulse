"""Optional FastAPI surface.

FastAPI is the intended server, but it is not installed on every machine this
runs on. This factory therefore imports it lazily and raises an actionable error
instead of breaking the package. The application logic is shared with the
zero-dependency dev server through the same ASGI adapter, so switching servers
cannot change behaviour.

    pip install "fastapi>=0.110" "uvicorn[standard]>=0.29"
    uvicorn marketpulse.api.fastapi_app:create_app --factory --port 8787
"""

from __future__ import annotations

from typing import Any, Optional

from marketpulse import __version__
from marketpulse.analysis import DISCLAIMER
from marketpulse.api.asgi import ASGIApp
from marketpulse.api.container import build_container


def create_app(container: Optional[Any] = None) -> Any:
    try:
        from fastapi import FastAPI
    except ImportError as exc:  # pragma: no cover - depends on the machine
        raise RuntimeError(
            "FastAPI is not installed. Install it with: "
            'pip install "fastapi>=0.110" "uvicorn[standard]>=0.29" '
            "or run the zero-dependency server with: python -m marketpulse serve"
        ) from exc

    container = container or build_container()
    app = FastAPI(
        title="MarketPulse API",
        version=__version__,
        description=(
            "Local market research API. Facts are computed deterministically from stored "
            "data; AI interpretation is returned separately. " + DISCLAIMER
        ),
    )
    # Docs routes are registered first, so they are not shadowed by this mount.
    app.mount("/", ASGIApp(container), name="marketpulse")
    return app
