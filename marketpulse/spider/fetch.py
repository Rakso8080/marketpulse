"""One page, fetched under one policy.

The mission runner asks for a URL; this module decides whether the mission may
spend a page on it, opens it in the mission browser (or the cached HTTP layer),
re-checks where a redirect landed, stores the page and returns its text. It owns
the page budget, the browser lifetime and the duplicate/paywall decisions, so
the runner only sequences research steps.
"""

from __future__ import annotations

import base64
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from marketpulse.config import PROJECT_ROOT, Settings
from marketpulse.db.repositories import Repositories
from marketpulse.logging_setup import get_logger
from marketpulse.providers.http import CachedFetcher, FetchError, ProviderUnavailable
from marketpulse.spider.browser import BrowserDriver, BrowserUnavailable
from marketpulse.spider.extract import ExtractedPage, extract_html
from marketpulse.spider.policies import PolicyError, UrlPolicy, domain_of

log = get_logger("marketpulse.spider.fetch")


@dataclass
class Budget:
    max_pages: int
    max_minutes: int
    max_per_domain: int
    pages: int = 0
    per_domain: Counter = field(default_factory=Counter)
    started: float = field(default_factory=time.monotonic)

    def exhausted(self) -> Optional[str]:
        if self.pages >= self.max_pages:
            return "sidebudsjettet er brukt opp ({} sider)".format(self.max_pages)
        if time.monotonic() - self.started > self.max_minutes * 60:
            return "tidsbudsjettet er brukt opp ({} min)".format(self.max_minutes)
        return None

    def can_fetch(self, domain: str) -> Optional[str]:
        reason = self.exhausted()
        if reason:
            return reason
        if self.per_domain[domain] >= self.max_per_domain:
            return "domene-grensen er nådd for {}".format(domain)
        return None

    def record(self, domain: str) -> None:
        self.pages += 1
        self.per_domain[domain] += 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "max_pages": self.max_pages,
            "max_minutes": self.max_minutes,
            "max_per_domain": self.max_per_domain,
            "pages_used": self.pages,
            "domains": dict(self.per_domain),
        }


class PageFetcher:
    """Opens and stores mission pages; one instance per mission."""

    def __init__(
        self,
        settings: Settings,
        repos: Repositories,
        fetcher: CachedFetcher,
        mission_id: int,
        *,
        headless: bool,
        allow_web: bool,
        budget: Optional[Dict[str, Any]],
        gaps: List[str],
        browser_factory: Optional[Callable[[Settings, bool], Any]] = None,
    ):
        self.settings = settings
        self.repos = repos
        self.fetcher = fetcher
        self.mission_id = int(mission_id)
        self.step_id: Optional[int] = None
        self.headless = headless
        self.gaps = gaps
        self.policy = UrlPolicy(settings, open_web=bool(allow_web))
        plan_budget = budget or {}
        self.budget = Budget(
            max_pages=int(plan_budget.get("max_pages") or settings.spider_max_pages),
            max_minutes=int(plan_budget.get("max_minutes") or settings.spider_max_minutes),
            max_per_domain=int(plan_budget.get("max_per_domain") or settings.spider_max_per_domain),
        )
        self.browser_factory = browser_factory or (
            lambda cfg, headless_flag: BrowserDriver(cfg, headless=headless_flag)
        )
        self.browser = None
        self._seen_urls = set()
        self._content_hashes = set()
        self._screenshot_index = 0

    def can_fetch(self, url: str) -> bool:
        domain = domain_of(url)
        reason = self.budget.can_fetch(domain)
        if reason:
            if reason not in self.gaps:
                self.gaps.append(reason)
            return False
        try:
            self.policy.check(url)
        except PolicyError as exc:
            if str(exc) not in self.gaps:
                self.gaps.append(str(exc))
            return False
        return True

    def fetch(self, url: str) -> Optional[Dict[str, Any]]:
        normalized = re.sub(r"#.*$", "", url)
        if normalized in self._seen_urls:
            return None
        domain = domain_of(normalized)
        allowed, robots_reason = self.policy.robots_allowed(self.fetcher, normalized)
        if not allowed:
            self.repos.missions.add_page(
                self.mission_id,
                url=normalized,
                status="robots_denied",
                step_id=self.step_id,
                robots_allowed=False,
                error=robots_reason,
            )
            if robots_reason not in self.gaps:
                self.gaps.append("robots.txt blokkerte {}".format(domain))
            return None
        self._seen_urls.add(normalized)
        self.budget.record(domain)
        extracted: Optional[ExtractedPage] = None
        http_status = None
        screenshot_path = None
        final_url = normalized
        status = "ok"
        error = None
        if self._ensure_browser():
            try:
                reply = self.browser.open(normalized, timeout=45)
                http_status = reply.get("status")
                final_url = reply.get("final_url") or normalized
                try:
                    final_url = self.policy.check_visit(self.fetcher, final_url)
                except PolicyError as exc:
                    self._record_blocked_visit(normalized, final_url, str(exc), http_status)
                    return None
                extracted = extract_html(reply.get("html") or "", normalized, final_url)
                screenshot_path = self._save_screenshot(reply.get("screenshot"))
                if reply.get("error"):
                    status = "partial"
                    error = str(reply.get("error"))[:500]
            except BrowserUnavailable as exc:
                error = str(exc)
                status = "browser_error"
        if extracted is None:
            # Browser missing or failed: fetch the HTML through the cached layer.
            try:
                response = self.fetcher.get_text(
                    "spider",
                    normalized,
                    crawl=True,
                    ttl=1800,
                    headers={"Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8"},
                )
                http_status = response.status
                final_url = response.url
                try:
                    final_url = self.policy.check_visit(self.fetcher, final_url)
                except PolicyError as exc:
                    self._record_blocked_visit(normalized, final_url, str(exc), http_status)
                    return None
                extracted = extract_html(response.text, normalized, final_url)
                status = "http_fallback" if status == "browser_error" else status
                if error:
                    self.gaps.append("Nettleseren feilet for {}; brukte HTTP-kopi.".format(domain))
            except (FetchError, ProviderUnavailable) as exc:
                self.repos.missions.add_page(
                    self.mission_id,
                    url=normalized,
                    status="error",
                    http_status=http_status,
                    step_id=self.step_id,
                    error=str(exc),
                    robots_allowed=allowed,
                )
                self.gaps.append("Kunne ikke hente {}: {}".format(domain, exc))
                return None
        if extracted.content_hash in self._content_hashes:
            self.repos.missions.add_page(
                self.mission_id,
                url=normalized,
                final_url=final_url,
                title=extracted.title,
                status="duplicate",
                http_status=http_status,
                content_hash=extracted.content_hash,
                screenshot_path=screenshot_path,
                step_id=self.step_id,
                robots_allowed=allowed,
            )
            return None
        self._content_hashes.add(extracted.content_hash)
        if extracted.paywall_marker:
            self.repos.missions.add_page(
                self.mission_id,
                url=normalized,
                final_url=final_url,
                title=extracted.title,
                status="paywall",
                http_status=http_status,
                content_hash=extracted.content_hash,
                text=extracted.text[:20000],
                screenshot_path=screenshot_path,
                step_id=self.step_id,
                robots_allowed=allowed,
                error="paywall marker: {}".format(extracted.paywall_marker),
            )
            self.gaps.append("{} viste en betalingsmur og ble ikke brukt som bevis.".format(domain))
            return None
        page_id = self.repos.missions.add_page(
            self.mission_id,
            url=normalized,
            final_url=final_url,
            title=extracted.title,
            status=status,
            http_status=http_status,
            published_at=extracted.published_at,
            content_hash=extracted.content_hash,
            text=extracted.text,
            screenshot_path=screenshot_path,
            step_id=self.step_id,
            robots_allowed=allowed,
            error=error,
        )
        if extracted.injection_flags:
            self.repos.missions.add_event(
                self.mission_id,
                "Side med instruksjonslignende tekst ble flagget og ekskludert: {}".format(domain),
                "warning",
            )
            self.gaps.append(
                "{} inneholdt instruksjonslignende tekst. Siden er lagret, men tekstinnholdet er ikke brukt som funn.".format(domain)
            )
            extracted.text = ""
        return {
            "page_id": page_id,
            "extracted": extracted,
            "http_status": http_status,
            "final_url": final_url,
        }

    def close(self) -> None:
        if not self.browser:
            return
        try:
            self.browser.close()
        except Exception:
            log.debug("could not close browser", exc_info=True)
        self.browser = None

    def _ensure_browser(self) -> bool:
        if self.browser:
            return True
        if not self.settings.spider_enabled:
            self.gaps.append("Edderkoppens nettleser er deaktivert (MARKETPULSE_SPIDER_ENABLED=0).")
            return False
        try:
            self.browser = self.browser_factory(self.settings, self.headless)
            status = self.browser.status()
            if not status.get("available"):
                self.gaps.append("Chrome-driveren er ikke klar: {}".format("; ".join(status.get("problems") or [])))
                self.browser = None
                return False
            self.browser.start()
            self.repos.missions.add_event(
                self.mission_id,
                "Chrome-vindu åpnet{}".format(" (headless)" if self.headless else ""),
            )
            return True
        except BrowserUnavailable as exc:
            self.gaps.append("Nettleseren er utilgjengelig: {}".format(exc))
            self.browser = None
            return False

    def _record_blocked_visit(
        self,
        url: str,
        final_url: str,
        reason: str,
        http_status: Optional[int],
    ) -> None:
        self.repos.missions.add_page(
            self.mission_id,
            url=url,
            final_url=final_url,
            status="blocked",
            http_status=http_status,
            step_id=self.step_id,
            robots_allowed=False,
            error=reason,
        )
        message = "Blokkert omdirigering: {} -> {} ({})".format(url, final_url, reason)
        self.repos.missions.add_event(self.mission_id, message, "warning")
        if message not in self.gaps:
            self.gaps.append(message)

    def _save_screenshot(self, encoded: Optional[str]) -> Optional[str]:
        if not encoded:
            return None
        target_dir: Path = self.settings.missions_dir / str(self.mission_id)
        target_dir.mkdir(parents=True, exist_ok=True)
        self._screenshot_index += 1
        path = target_dir / "page-{:02d}.png".format(self._screenshot_index)
        try:
            path.write_bytes(base64.b64decode(encoded))
        except (ValueError, OSError):
            return None
        try:
            return path.relative_to(PROJECT_ROOT).as_posix()
        except ValueError:
            return str(path)
