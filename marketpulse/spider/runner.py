"""Mission execution: plan -> browse -> verify -> report.

One mission runs against one visible Chrome window (unless headless was chosen).
Every page is checked against robots.txt and the mission policy before
navigation, every finding keeps its URL/quote/timestamp, and a failing source
degrades the mission instead of aborting it.
"""

from __future__ import annotations

import json
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence

from marketpulse.analysis.ollama import OllamaClient
from marketpulse.config import Settings
from marketpulse.db.repositories import Repositories
from marketpulse.domain import to_iso
from marketpulse.logging_setup import get_logger
from marketpulse.providers.http import CachedFetcher
from marketpulse.spider.fetch import PageFetcher
from marketpulse.spider.planner import MissionPlan, build_plan
from marketpulse.spider.report import build_report, write_artifacts
from marketpulse.spider.steps import ResearchSteps
from marketpulse.spider.synthesis import synthesize
from marketpulse.spider.verify import cross_check

log = get_logger("marketpulse.spider.runner")

class MissionRunner:
    def __init__(
        self,
        settings: Settings,
        repos: Repositories,
        fetcher: CachedFetcher,
        ollama: OllamaClient,
        *,
        plan: MissionPlan,
        mission_id: int,
        headless: bool = False,
        include_ai: bool = True,
        allow_web: Optional[bool] = None,
        cancel_event: Optional[threading.Event] = None,
        browser_factory: Optional[Callable[[Settings, bool], Any]] = None,
    ):
        self.settings = settings
        self.repos = repos
        self.ollama = ollama
        self.plan = plan
        self.mission_id = mission_id
        self.include_ai = include_ai
        self.cancel_event = cancel_event or threading.Event()
        self.gaps: List[str] = []
        self.pages = PageFetcher(
            settings,
            repos,
            fetcher,
            mission_id,
            headless=headless,
            allow_web=settings.spider_open_web if allow_web is None else bool(allow_web),
            budget=plan.budget,
            gaps=self.gaps,
            browser_factory=browser_factory,
        )
        self.steps = ResearchSteps(
            settings,
            repos,
            fetcher,
            self.pages,
            mission_id=mission_id,
            plan=plan,
            gaps=self.gaps,
        )

    # -- lifecycle ----------------------------------------------------------
    def _stop_if_cancelled(self, progress: Optional[int] = None) -> Dict[str, Any]:
        mission = self.repos.missions.get(self.mission_id) or {}
        if mission.get("status") != "cancelled":
            self.repos.missions.set_status(
                self.mission_id, "cancelled", message="Avbrutt av bruker.", progress=progress
            )
            self.repos.missions.add_event(self.mission_id, "Oppdraget ble avbrutt.", "warning")
            mission = self.repos.missions.get(self.mission_id) or mission
        return mission

    def run(self) -> Dict[str, Any]:
        if self.cancel_event.is_set():
            return self._stop_if_cancelled()
        mission = self.repos.missions.get(self.mission_id)
        if not mission:
            raise ValueError("mission {} not found".format(self.mission_id))
        self.repos.missions.set_status(
            self.mission_id, "running", message="Planen er klar. Åpner kilder.", progress=4
        )
        self.repos.missions.add_event(
            self.mission_id,
            "Oppdrag startet: {} symbol(er), {} steg".format(
                len(self.plan.symbols), len(self.plan.steps)
            ),
        )
        started_at = to_iso()
        steps = self.repos.missions.steps(self.mission_id)
        total = max(1, len(steps))
        try:
            for index, step in enumerate(steps, start=1):
                if self.cancel_event.is_set():
                    return self._stop_if_cancelled(min(99, int(index / total * 85)))
                reason = self.pages.budget.exhausted()
                if reason:
                    self.repos.missions.add_event(
                        self.mission_id, "Stopper videre innhenting: {}".format(reason), "warning"
                    )
                    break
                step_started = to_iso()
                self.repos.missions.set_status(
                    self.mission_id,
                    "running",
                    message="{}: {}".format(step.get("action"), step.get("target") or ""),
                    progress=max(4, int((index - 1) / total * 85)),
                )
                self.repos.missions.mark_step_running(int(step["id"]))
                self.pages.step_id = int(step["id"])
                result = self.steps.run(step)
                self.pages.step_id = None
                self.repos.missions.finish_step(
                    int(step["id"]),
                    status=result.get("status", "ok"),
                    items=int(result.get("items") or 0),
                    error=result.get("error"),
                    detail=result.get("detail") or {},
                    started_at=step_started,
                )
                if result.get("error"):
                    self.repos.missions.add_event(
                        self.mission_id,
                        "{} feilet: {}".format(step.get("action"), result["error"]),
                        "warning",
                    )
                elif result.get("items"):
                    self.repos.missions.add_event(
                        self.mission_id,
                        "{}: {} funn fra {}".format(
                            step.get("action"), result.get("items"), step.get("target") or "kildene"
                        ),
                    )

            if self.cancel_event.is_set():
                return self._stop_if_cancelled(99)

            self.repos.missions.set_status(
                self.mission_id, "running", message="Kryssjekker funn og bygger rapport.", progress=90
            )
            verification = cross_check(self.repos, self.mission_id)
            if self.cancel_event.is_set():
                return self._stop_if_cancelled(94)
            findings = self.repos.missions.findings(self.mission_id)
            ai_result = None
            if self.include_ai and findings:
                ai_result = synthesize(
                    self.settings,
                    self.ollama,
                    self.plan,
                    findings,
                    self.gaps,
                    language=self.settings.spider_report_language,
                )
                if self.cancel_event.is_set():
                    return self._stop_if_cancelled(97)
                if ai_result.get("error"):
                    self.gaps.append("AI-tolkning utilgjengelig: {}".format(ai_result["error"]))
                self.repos.missions.add_event(
                    self.mission_id,
                    "Lokal AI-tolkning {}.".format("laget" if ai_result.get("ok") else "ikke tilgjengelig"),
                )
            mission = self.repos.missions.get(self.mission_id) or mission
            report = build_report(
                self.repos,
                mission,
                self.plan,
                verification,
                ai=(ai_result or {}).get("ai"),
                model=(ai_result or {}).get("model"),
                gaps=self.gaps,
                started_at=started_at,
            )
            report["budget_used"] = self.pages.budget.to_dict()
            if self.cancel_event.is_set():
                return self._stop_if_cancelled(99)
            self.repos.missions.set_report(self.mission_id, report)
            write_artifacts(report, self.settings.missions_dir / str(self.mission_id))
            if self.cancel_event.is_set():
                return self._stop_if_cancelled(99)
            self.repos.missions.set_status(
                self.mission_id,
                "completed",
                message="{} funn, {} kilder".format(len(report.get("findings") or []), len(report.get("sources") or [])),
                progress=100,
            )
            self.repos.missions.add_event(
                self.mission_id,
                "Rapport klar: {} funn, styrke «{}»".format(
                    len(report.get("findings") or []), report.get("stance")
                ),
            )
            return self.repos.missions.get(self.mission_id) or {}
        except Exception as exc:  # keep evidence; fail visibly
            log.exception("mission %s failed", self.mission_id)
            self.repos.missions.set_status(
                self.mission_id,
                "failed",
                message="Oppdraget feilet.",
                error="{}: {}".format(type(exc).__name__, exc),
            )
            self.repos.missions.add_event(
                self.mission_id, "Uventet feil: {}".format(exc), "error"
            )
            return self.repos.missions.get(self.mission_id) or {}
        finally:
            self.pages.close()



class MissionService:
    """Threaded facade used by the API and CLI."""

    def __init__(
        self,
        settings: Settings,
        repos: Repositories,
        fetcher: CachedFetcher,
        ollama: OllamaClient,
        *,
        browser_factory: Optional[Callable[[Settings, bool], Any]] = None,
    ):
        self.settings = settings
        self.repos = repos
        self.fetcher = fetcher
        self.ollama = ollama
        self.browser_factory = browser_factory
        self._threads: Dict[int, threading.Thread] = {}
        self._cancel: Dict[int, threading.Event] = {}
        self._lock = threading.Lock()
        self._semaphore = threading.Semaphore(1)

    def plan_preview(
        self,
        goal: str,
        kind: str = "early_entry",
        symbols: Sequence[str] = (),
        allow_web: Optional[bool] = None,
        budget: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        plan = build_plan(
            self.settings,
            self.repos,
            goal=goal,
            kind=kind,
            symbols=symbols,
            allow_web=self.settings.spider_open_web if allow_web is None else allow_web,
            budget=budget,
        )
        return plan.to_dict()

    def create(
        self,
        *,
        goal: str,
        kind: str = "early_entry",
        symbols: Sequence[str] = (),
        mode: str = "headed",
        allow_web: Optional[bool] = None,
        budget: Optional[Dict[str, Any]] = None,
        include_ai: bool = True,
        start: bool = True,
    ) -> Dict[str, Any]:
        plan = build_plan(
            self.settings,
            self.repos,
            goal=goal,
            kind=kind,
            symbols=symbols,
            allow_web=self.settings.spider_open_web if allow_web is None else allow_web,
            budget=budget,
        )
        merged_budget = dict(plan.budget)
        merged_budget["allow_web"] = bool(self.settings.spider_open_web if allow_web is None else allow_web)
        merged_budget["include_ai"] = bool(include_ai)
        model = self.ollama.status().model or self.settings.spider_model
        mission_id = self.repos.missions.create(
            goal=goal,
            kind=kind,
            symbols=plan.symbols,
            mode=mode,
            budget=merged_budget,
            model=model,
        )
        self.repos.missions.set_plan(mission_id, plan.to_dict())
        self._register_steps(mission_id, plan)
        if start:
            self.start(mission_id)
        return self.repos.missions.get(mission_id) or {}

    def _register_steps(self, mission_id: int, plan: MissionPlan) -> None:
        for index, step in enumerate(plan.steps):
            self.repos.missions.start_step(mission_id, index, step.action, step.target, step.reason)
            self.repos.db.execute(
                "UPDATE mission_steps SET status='pending', started_at=NULL, detail_json=? "
                "WHERE mission_id=? AND idx=?",
                (json.dumps(step.params, separators=(",", ":"), default=str), mission_id, index),
            )

    def start(self, mission_id: int) -> None:
        with self._lock:
            existing = self._threads.get(mission_id)
            if existing and existing.is_alive():
                return
            mission = self.repos.missions.get(mission_id)
            if not mission:
                raise ValueError("mission not found")
            event = threading.Event()
            self._cancel[mission_id] = event
            thread = threading.Thread(
                target=self._run_thread,
                args=(mission_id, event),
                name="spider-mission-{}".format(mission_id),
                daemon=True,
            )
            self._threads[mission_id] = thread
            thread.start()

    def _run_thread(self, mission_id: int, cancel_event: threading.Event) -> None:
        acquired = False
        try:
            with self._semaphore:
                acquired = True
                if cancel_event.is_set():
                    self.repos.missions.set_status(mission_id, "cancelled", message="Avbrutt før start.")
                    return
                mission = self.repos.missions.get(mission_id)
                if not mission:
                    return
                self.repos.missions.set_status(mission_id, "planning", message="Bygger plan.", progress=1)
                plan = build_plan(
                    self.settings,
                    self.repos,
                    goal=mission.get("goal") or "",
                    kind=mission.get("kind") or "early_entry",
                    symbols=mission.get("symbols") or [],
                    allow_web=bool((mission.get("budget") or {}).get("allow_web", self.settings.spider_open_web)),
                    budget=mission.get("budget") or {},
                )
                if not self.repos.missions.steps(mission_id):
                    self._register_steps(mission_id, plan)
                runner = MissionRunner(
                    self.settings,
                    self.repos,
                    self.fetcher,
                    self.ollama,
                    plan=plan,
                    mission_id=mission_id,
                    headless=(mission.get("mode") or "headed") == "headless",
                    include_ai=bool((mission.get("budget") or {}).get("include_ai", True)),
                    allow_web=bool((mission.get("budget") or {}).get("allow_web", self.settings.spider_open_web)),
                    cancel_event=cancel_event,
                    browser_factory=self.browser_factory,
                )
                runner.run()
        except Exception as exc:
            log.exception("mission thread failed")
            self.repos.missions.set_status(
                mission_id, "failed", message="Oppdraget feilet.", error="{}: {}".format(type(exc).__name__, exc)
            )
        finally:
            if acquired:
                self._semaphore.release()
            with self._lock:
                self._threads.pop(mission_id, None)
                self._cancel.pop(mission_id, None)

    def run_sync(self, mission_id: int) -> Dict[str, Any]:
        mission = self.repos.missions.get(mission_id)
        if not mission:
            raise ValueError("mission not found")
        plan = build_plan(
            self.settings,
            self.repos,
            goal=mission.get("goal") or "",
            kind=mission.get("kind") or "early_entry",
            symbols=mission.get("symbols") or [],
            allow_web=bool((mission.get("budget") or {}).get("allow_web", self.settings.spider_open_web)),
            budget=mission.get("budget") or {},
        )
        if not self.repos.missions.steps(mission_id):
            self._register_steps(mission_id, plan)
        runner = MissionRunner(
            self.settings,
            self.repos,
            self.fetcher,
            self.ollama,
            plan=plan,
            mission_id=mission_id,
            headless=(mission.get("mode") or "headed") == "headless",
            include_ai=bool((mission.get("budget") or {}).get("include_ai", True)),
            allow_web=bool((mission.get("budget") or {}).get("allow_web", self.settings.spider_open_web)),
            browser_factory=self.browser_factory,
        )
        return runner.run()

    def cancel(self, mission_id: int) -> bool:
        mission = self.repos.missions.get(mission_id)
        if not mission:
            return False
        if mission.get("status") in ("completed", "failed", "cancelled", "interrupted"):
            return False
        event = self._cancel.get(mission_id)
        if event:
            event.set()
        self.repos.missions.set_status(mission_id, "cancelled", message="Avbrutt av bruker.")
        self.repos.missions.add_event(mission_id, "Oppdraget ble avbrutt.", "warning")
        return True

    def recover(self) -> int:
        count = self.repos.missions.mark_interrupted()
        if count:
            log.warning("marked %s interrupted spider mission(s) from a previous process", count)
        return count

    def active(self) -> List[int]:
        with self._lock:
            return [mid for mid, thread in self._threads.items() if thread.is_alive()]
