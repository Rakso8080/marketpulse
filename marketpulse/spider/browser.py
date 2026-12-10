"""Thin Python client for the Playwright/Chrome driver.

The Node process is long-lived for the duration of a mission, so the visible
Chrome window stays open between pages instead of flashing per request. If the
driver or Chrome is missing, callers get ``BrowserUnavailable`` and the mission
degrades to HTTP-only evidence rather than failing.
"""

from __future__ import annotations

import json
import queue
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from marketpulse.config import PROJECT_ROOT, Settings
from marketpulse.logging_setup import get_logger

log = get_logger("marketpulse.spider.browser")


class BrowserUnavailable(RuntimeError):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class BrowserDriver:
    def __init__(self, settings: Settings, *, headless: Optional[bool] = None):
        self.settings = settings
        self.headless = settings.spider_headless if headless is None else bool(headless)
        self.process: Optional[subprocess.Popen] = None
        self._responses: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self._next_id = 0
        self._lock = threading.Lock()
        self._stderr_tail = []
        self.last_error: Optional[str] = None

    # -- capability ---------------------------------------------------------
    @staticmethod
    def node_path() -> Optional[str]:
        return shutil.which("node")

    def status(self) -> Dict[str, Any]:
        node = self.node_path()
        driver = self.settings.browser_driver_path
        package = PROJECT_ROOT / "node_modules" / "playwright-core" / "package.json"
        chrome_candidates = [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/usr/bin/google-chrome"),
            Path("/usr/bin/chromium"),
        ]
        chrome = next((str(p) for p in chrome_candidates if p.exists()), "")
        problems = []
        if not node:
            problems.append("Node.js is not installed")
        if not driver.exists():
            problems.append("browser_driver.mjs is missing")
        if not package.exists():
            problems.append("playwright-core is not installed (run: npm install)")
        if not chrome:
            problems.append("Chrome was not found in the usual locations")
        return {
            "available": not problems,
            "node": node or None,
            "chrome": chrome or None,
            "driver": str(driver),
            "headless": self.headless,
            "profile": str(self.settings.browser_profile_dir),
            "problems": problems,
            "hint": "npm install && npx playwright-core install chrome" if problems else "",
        }

    def ensure_available(self) -> None:
        status = self.status()
        if not status["available"]:
            raise BrowserUnavailable("; ".join(status["problems"]))

    # -- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        if self.process and self.process.poll() is None:
            return
        self.ensure_available()
        options = {
            "profile": str(self.settings.browser_profile_dir),
            "headless": self.headless,
            "width": 1440,
            "height": 960,
            "locale": "en-US",
        }
        node = self.node_path() or "node"
        try:
            self.process = subprocess.Popen(
                [node, str(self.settings.browser_driver_path), json.dumps(options)],
                cwd=str(PROJECT_ROOT),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            raise BrowserUnavailable("could not start the browser driver: {}".format(exc)) from exc
        threading.Thread(target=self._read_stdout, name="spider-browser-out", daemon=True).start()
        threading.Thread(target=self._read_stderr, name="spider-browser-err", daemon=True).start()

    def _read_stdout(self) -> None:
        process = self.process
        if not process or not process.stdout:
            return
        for line in process.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self._responses.put(json.loads(line))
            except ValueError:
                log.debug("browser driver non-JSON output: %s", line[:300])

    def _read_stderr(self) -> None:
        process = self.process
        if not process or not process.stderr:
            return
        for line in process.stderr:
            line = line.rstrip()
            if not line:
                continue
            self._stderr_tail.append(line[-400:])
            self._stderr_tail = self._stderr_tail[-20:]
            log.debug("browser driver: %s", line[:400])

    def _request(self, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        self.start()
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            body = dict(payload)
            body["id"] = request_id
            process = self.process
            if not process or not process.stdin:
                raise BrowserUnavailable("browser driver is not running")
            try:
                process.stdin.write(json.dumps(body) + "\n")
                process.stdin.flush()
            except (OSError, ValueError) as exc:
                self.close()
                raise BrowserUnavailable("browser driver stopped accepting commands: {}".format(exc)) from exc

            while True:
                try:
                    reply = self._responses.get(timeout=timeout)
                except queue.Empty:
                    self.last_error = "browser timed out after {:.0f}s".format(timeout)
                    self.close()
                    raise BrowserUnavailable(self.last_error)
                if reply.get("id") != request_id:
                    if reply.get("fatal"):
                        self.last_error = str(reply.get("fatal"))
                    continue
                if reply.get("fatal") and not reply.get("ok"):
                    self.last_error = str(reply.get("fatal"))
                    raise BrowserUnavailable(self.last_error)
                return reply

    def open(self, url: str, *, timeout: float = 45.0, screenshot: bool = True) -> Dict[str, Any]:
        reply = self._request(
            {
                "cmd": "open",
                "url": url,
                "timeout": int(min(timeout, 90) * 1000),
                "settle": 900,
                "screenshot": screenshot,
            },
            timeout=timeout + 15,
        )
        if not reply.get("ok") and not reply.get("html"):
            self.last_error = str(reply.get("error") or "browser could not load the page")
            raise BrowserUnavailable(self.last_error)
        return reply

    def ping(self) -> Dict[str, Any]:
        return self._request({"cmd": "ping"}, timeout=20)

    def close(self) -> None:
        process = self.process
        self.process = None
        if not process:
            return
        try:
            if process.poll() is None and process.stdin:
                process.stdin.write(json.dumps({"id": 0, "cmd": "close"}) + "\n")
                process.stdin.flush()
                process.wait(timeout=5)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
        self._responses = queue.Queue()

    @property
    def stderr_tail(self) -> str:
        return "\n".join(self._stderr_tail[-8:])
