"""Local trading scheduler.

One daemon thread owns the trading cadence, separate from the briefing
scheduler. The persisted ``next_scan_at`` and ``last_guard_at`` are the source of
truth, so a restart resumes rather than duplicating a daily scan.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, Optional

from marketpulse.logging_setup import get_logger
from marketpulse.trading.service import TradingService

log = get_logger("marketpulse.trading.scheduler")

POLL_SECONDS = 20.0


class TradingScheduler:
    def __init__(self, service: TradingService, *, poll_seconds: float = POLL_SECONDS):
        self.service = service
        self.poll_seconds = max(1.0, float(poll_seconds))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="marketpulse-trading", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=self.poll_seconds + 1.0)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.service.tick()
            except Exception:
                log.exception("trading tick failed")
            self._stop.wait(self.poll_seconds)

    def status(self) -> Dict[str, Any]:
        return {
            "running": bool(self._thread and self._thread.is_alive()),
            "poll_seconds": self.poll_seconds,
        }
