"""Local scheduling for the daily briefing.

The scheduler is deliberately small: one thread wakes periodically, asks SQLite
whether the configured cadence is due, then runs the normal ingest and spider
mission. A dated row in ``briefings`` is claimed before any network work, so a
second tick or a restarted process can never create a duplicate briefing.

A briefing is dated, so the shortest meaningful cadence is one day; the hub and
CLI offer 1, 2 or 7 days.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

from marketpulse.config import Settings
from marketpulse.db.repositories import Repositories
from marketpulse.domain import parse_iso, to_iso, utcnow
from marketpulse.logging_setup import get_logger

log = get_logger("marketpulse.automation")

MIN_INTERVAL_MINUTES = 24 * 60
MAX_INTERVAL_MINUTES = 30 * 24 * 60
DEFAULT_INTERVAL_MINUTES = 24 * 60
POLL_SECONDS = 5.0


class BriefingRun(NamedTuple):
    """What one briefing tick produced, before it is written to SQLite."""

    status: str
    summary: List[str]
    sources: List[Dict[str, Any]]
    report: Dict[str, Any]
    sync: Dict[str, Any]
    mission_id: Optional[int]
    error: Optional[str]


class AutomationService:
    """Owns the persisted schedule and the local tick loop."""

    def __init__(
        self,
        settings: Settings,
        repos: Repositories,
        ingest: Any,
        spider: Any,
        *,
        poll_seconds: float = POLL_SECONDS,
    ):
        self.settings = settings
        self.repos = repos
        self.ingest = ingest
        self.spider = spider
        self.poll_seconds = max(0.1, float(poll_seconds))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._thread_lock = threading.Lock()
        self._run_lock = threading.Lock()
        self.repos.automation.ensure()

    # -- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        with self._thread_lock:
            if self._thread and self._thread.is_alive():
                return
            self.repos.automation.mark_running_failed()
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop,
                name="marketpulse-automation",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._thread_lock:
            thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=self.poll_seconds + 1.0)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # a scheduled tick must never kill the server
                log.exception("automation tick failed")
            self._stop.wait(self.poll_seconds)

    # -- configuration / status --------------------------------------------
    def status(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        config = self.repos.automation.config()
        latest = self.repos.automation.latest()
        return {
            "enabled": bool(config.get("enabled")),
            "interval_minutes": int(config.get("interval_minutes") or DEFAULT_INTERVAL_MINUTES),
            "next_run_at": config.get("next_run_at"),
            "last_run_at": config.get("last_run_at"),
            "last_result": config.get("last_result"),
            "last_message": config.get("last_message"),
            "scheduler_running": bool(self._thread and self._thread.is_alive()),
            "ticking": self._run_lock.locked(),
            "latest_briefing": latest,
            "briefing_count": self.repos.automation.count(),
            "briefings": self.repos.automation.briefings(limit=10),
        }

    def configure(
        self,
        *,
        enabled: Optional[bool] = None,
        interval_minutes: Optional[int] = None,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        now = now or utcnow()
        config = self.repos.automation.config()
        was_enabled = bool(config.get("enabled"))
        current_interval = int(config.get("interval_minutes") or DEFAULT_INTERVAL_MINUTES)
        next_enabled = was_enabled if enabled is None else bool(enabled)
        next_interval = current_interval
        if interval_minutes is not None:
            next_interval = int(interval_minutes)
            if next_interval < MIN_INTERVAL_MINUTES or next_interval > MAX_INTERVAL_MINUTES:
                raise ValueError(
                    "interval_minutes must be between {} and {}".format(
                        MIN_INTERVAL_MINUTES, MAX_INTERVAL_MINUTES
                    )
                )

        today = now.date().isoformat()
        has_today = self.repos.automation.briefing_by_date(today) is not None
        next_run = config.get("next_run_at")
        if not next_enabled:
            next_run = None
        elif not was_enabled and not has_today:
            # Enabling starts the first briefing right away; there is no point
            # making the user wait a whole cadence for the first result.
            next_run = to_iso(now)
        elif interval_minutes is not None and next_interval != current_interval:
            next_run = to_iso(now + timedelta(minutes=next_interval))
        elif not next_run:
            next_run = to_iso(now + timedelta(minutes=next_interval))

        self.repos.automation.update(
            enabled=1 if next_enabled else 0,
            interval_minutes=next_interval,
            next_run_at=next_run,
        )
        if not next_enabled:
            self.repos.automation.update(
                last_result="disabled",
                last_message="Automatikk er slått av.",
            )
        return self.status(now=now)

    # -- one tick -----------------------------------------------------------
    def tick(self, *, force: bool = False, now: Optional[datetime] = None) -> Dict[str, Any]:
        if not self._run_lock.acquire(blocking=False):
            return {"status": "busy", "message": "En briefing kjører allerede."}
        try:
            clock = now
            now = now or utcnow()
            config = self.repos.automation.config()
            interval = int(config.get("interval_minutes") or DEFAULT_INTERVAL_MINUTES)
            if not force and not bool(config.get("enabled")):
                return {
                    "status": "disabled",
                    "message": "Automatikk er slått av.",
                    "next_run_at": config.get("next_run_at"),
                }
            next_at = parse_iso(config.get("next_run_at"))
            if not force and next_at and next_at > now:
                return {
                    "status": "not_due",
                    "message": "Neste kjøring er ikke nådd.",
                    "next_run_at": config.get("next_run_at"),
                }

            date = now.date().isoformat()
            existing = self.repos.automation.briefing_by_date(date)
            if existing:
                next_run = to_iso(now + timedelta(minutes=interval))
                self.repos.automation.update(
                    last_run_at=to_iso(now),
                    last_result="skipped",
                    last_message="Briefing for {} finnes allerede; ingen duplikat ble laget.".format(date),
                    next_run_at=next_run,
                )
                return {
                    "status": "skipped",
                    "message": "Briefing for {} finnes allerede.".format(date),
                    "briefing": existing,
                    "next_run_at": next_run,
                }

            symbols, scope = self._briefing_symbols()
            title = "Daglig briefing — {}".format(date)
            briefing_id, claimed = self.repos.automation.claim_briefing(
                date,
                title=title,
                scope=scope,
                symbols=symbols,
                started_at=to_iso(now),
            )
            if not claimed:
                existing = self.repos.automation.briefing(briefing_id)
                return {
                    "status": "skipped",
                    "message": "Briefing for {} finnes allerede.".format(date),
                    "briefing": existing,
                    "next_run_at": to_iso(now + timedelta(minutes=interval)),
                }

            run = self._run_briefing(symbols, scope)
            status, summary, sources, report, sync, mission_id, error = run
            # A supplied clock keeps tests deterministic; a real tick records the
            # actual completion time, which is what the hub shows.
            finished = clock or utcnow()
            next_run = to_iso(finished + timedelta(minutes=interval))
            self.repos.automation.update_briefing(
                briefing_id,
                status=status,
                summary_json=json.dumps(summary, separators=(",", ":"), default=str),
                sources_json=json.dumps(sources, separators=(",", ":"), default=str),
                report_json=json.dumps(report, separators=(",", ":"), default=str),
                sync_json=json.dumps(sync, separators=(",", ":"), default=str),
                mission_id=mission_id,
                generated_at=to_iso(finished),
                error=error,
            )
            message = "Briefing {}: {} ({} funn, {} kilder)".format(
                date,
                status,
                report.get("findings") or 0,
                len(sources),
            )
            self.repos.automation.update(
                last_run_at=to_iso(finished),
                last_result=status,
                last_message=message[:1000],
                next_run_at=next_run,
            )
            return {
                "status": status,
                "message": message,
                "briefing": self.repos.automation.briefing(briefing_id),
                "next_run_at": next_run,
            }
        finally:
            self._run_lock.release()

    def _briefing_symbols(self) -> Tuple[List[str], str]:
        symbols: List[str] = []
        for row in self.repos.watchlist.list():
            symbol = str(row.get("symbol") or "").strip().upper()
            if symbol and symbol not in symbols:
                symbols.append(symbol)
        if symbols:
            return symbols[:4], "watchlist"
        for asset in self.repos.assets.list(limit=4):
            symbol = str(asset.get("symbol") or "").strip().upper()
            if symbol and symbol not in symbols:
                symbols.append(symbol)
        return symbols[:4], "tracked"

    def _run_briefing(self, symbols: Sequence[str], scope: str) -> BriefingRun:
        sync: Dict[str, Any] = {}
        sync_error: Optional[str] = None
        try:
            summary = self.ingest.collect_all(
                crypto=True,
                news=True,
                equities=True,
                reddit=True,
                include_history=False,
            )
            sync = summary.to_dict()
        except Exception as exc:
            sync_error = "{}: {}".format(type(exc).__name__, exc)
            log.exception("scheduled sync failed")

        if not symbols:
            summary = ["Ingen watchlist eller lagrede assets å lage en briefing for."]
            digest = {
                "gaps": ["Legg minst ett aktivum til i watchlisten."],
                "findings": 0,
                "stance": "insufficient",
            }
            return BriefingRun("skipped", summary, [], digest, sync, None, sync_error)

        mission_id: Optional[int] = None
        mission_status = "failed"
        report: Dict[str, Any] = {}
        mission_error: Optional[str] = None
        try:
            mission = self.spider.create(
                goal=(
                    "Daglig briefing for {}: oppsummer verifiserbare pris-, volum- og "
                    "nyhetsendringer, viktige hendelser og hva som bør undersøkes videre. "
                    "Skill fakta fra tolkning."
                ).format(", ".join(symbols)),
                kind="early_entry",
                symbols=symbols,
                mode="headless",
                allow_web=False,
                budget={"max_pages": 10, "max_minutes": 8, "max_per_domain": 3},
                include_ai=True,
                start=False,
            )
            mission_id = int(mission["id"])
            result = self.spider.run_sync(mission_id) or {}
            mission_status = str(result.get("status") or "failed")
            report = result.get("report") or {}
        except Exception as exc:
            mission_error = "{}: {}".format(type(exc).__name__, exc)
            log.exception("scheduled briefing mission failed")

        summary = [str(line) for line in (report.get("summary") or [])]
        if not summary:
            summary = [
                "Briefing for {} kunne ikke bygges ({}).".format(
                    ", ".join(symbols), mission_status
                )
            ]
        gaps = [str(gap) for gap in (report.get("gaps") or [])]
        if sync_error:
            gaps.append("Planlagt sync feilet: {}".format(sync_error))
        if mission_error:
            gaps.append("Briefing-oppdraget feilet: {}".format(mission_error))
        if len(symbols) >= 4 and scope == "watchlist":
            gaps.append("Briefing-oppdraget dekker de fire første watchlist-symbolene.")
        # Public sources only: technical facts cite the local API as their evidence,
        # which is not a citable source in a briefing that promises external links.
        sources = [
            source
            for source in (report.get("sources") or [])
            if str(source.get("url") or "").startswith(("http://", "https://"))
            and "localhost" not in str(source.get("url") or "")
            and "127.0.0.1" not in str(source.get("url") or "")
        ]
        if mission_status == "completed" and report:
            status = "degraded" if (sync_error or not sources) else "completed"
        elif mission_status == "failed":
            status = "failed"
        else:
            status = "degraded"
        error = mission_error or sync_error
        claims = report.get("claim_verification") or {}
        digest = {
            "stance": report.get("stance") or "insufficient",
            "findings": len(report.get("findings") or []),
            "claims": {
                key: claims.get(key, 0)
                for key in ("checked", "corroborated", "contradicted", "unverifiable")
            },
            "gaps": gaps,
        }
        return BriefingRun(status, summary, sources, digest, sync, mission_id, error)
