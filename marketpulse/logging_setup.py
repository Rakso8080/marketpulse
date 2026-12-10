"""Logging that is safe to ship: no secrets, and every line names its source."""

from __future__ import annotations

import logging
import logging.handlers
import re
from pathlib import Path
from typing import Optional

_CONFIGURED = False
_CONSOLE_FORMAT = "%(asctime)s %(levelname)-7s %(name)-28s %(message)s"
_REDACTION = re.compile(r"(apikey|api_key|token|access_token|client_secret)=([^&\s]+)", re.I)


def redact(value: str) -> str:
    """Mask credential-looking query parameters before logging."""
    return _REDACTION.sub(lambda m: "{}=<redacted>".format(m.group(1)), value)


class _RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - defensive
            return True
        redacted = redact(message)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


def configure_logging(level: str = "INFO", log_dir: Optional[Path] = None) -> None:
    """Idempotently configure console + rotating file logging."""
    global _CONFIGURED
    if _CONFIGURED:
        return

    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    formatter = logging.Formatter(_CONSOLE_FORMAT)
    redactor = _RedactingFilter()

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    console.addFilter(redactor)
    root.addHandler(console)

    if log_dir is not None:
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            file_handler = logging.handlers.RotatingFileHandler(
                str(log_dir / "marketpulse.log"), maxBytes=2_000_000, backupCount=3
            )
            file_handler.setFormatter(formatter)
            file_handler.addFilter(redactor)
            root.addHandler(file_handler)
        except OSError:
            # A read-only data directory must not prevent the app from starting.
            pass

    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("requests").setLevel(logging.WARNING)
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
