"""Composition root.

Everything is constructed once here: settings, database, repositories, the shared
fetcher, providers, analysis engine, services and the router. CLI commands and
servers receive an ``AppContainer`` and never build dependencies themselves.
"""

from __future__ import annotations

import platform
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from marketpulse import __version__
from marketpulse.analysis import AnalysisEngine, DISCLAIMER, OllamaClient, OpportunityScanner
from marketpulse.config import Settings, load_settings
from marketpulse.db import Database, Repositories, build_repositories
from marketpulse.logging_setup import configure_logging, get_logger
from marketpulse.providers import CachedFetcher, Providers, build_providers
from marketpulse.research import ResearchCrawler
from marketpulse.services import AutomationService, IngestService, ResearchService, SignalJournal
from marketpulse.spider.browser import BrowserDriver
from marketpulse.spider.runner import MissionService
from marketpulse.trading.scheduler import TradingScheduler
from marketpulse.trading.service import TradingService

log = get_logger("marketpulse.container")


@dataclass
class AppContainer:
    settings: Settings
    db: Database
    repos: Repositories
    fetcher: CachedFetcher
    providers: Providers
    ollama: OllamaClient
    analyst: AnalysisEngine
    scanner: OpportunityScanner
    ingest: IngestService
    research: ResearchService
    spider: MissionService
    automation: AutomationService
    trading: TradingService
    trading_scheduler: TradingScheduler
    research_flow: ResearchCrawler
    journal: SignalJournal
    router: Any  # Router; typed loosely to avoid a circular import
    started_at: float

    # -- introspection ------------------------------------------------------
    def health(self) -> Dict[str, Any]:
        counts = self.db.table_counts()
        ollama = self.ollama.status()
        latest_quote = self.db.scalar("SELECT MAX(fetched_at) FROM quotes")
        latest_news = self.db.scalar("SELECT MAX(fetched_at) FROM news_items")
        latest_scan = self.repos.scans.latest_run()
        schema_version = self.db.schema_version()
        db_ok = schema_version is not None
        return {
            "status": "ok" if db_ok else "degraded",
            "version": __version__,
            "uptime_seconds": int(time.time() - self.started_at),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "database": {
                "ok": db_ok,
                "path": str(self.db.path),
                "schema_version": schema_version,
                "size_bytes": self.db.path.stat().st_size if self.db.path.exists() else 0,
                "counts": counts,
            },
            "providers": [
                {
                    "slug": info.slug,
                    "available": info.available,
                    "requires_key": info.requires_key,
                    "reason": info.unavailable_reason,
                }
                for info in self.providers.infos()
            ],
            "ollama": ollama.to_dict(),
            "spider": {
                "enabled": self.settings.spider_enabled,
                "browser": BrowserDriver(self.settings).status(),
                "active_missions": self.spider.active(),
                "open_web": self.settings.spider_open_web,
                "model": self.settings.spider_model,
                "report_language": self.settings.spider_report_language,
            },
            "trading": {
                "enabled": self.settings.trading_enabled,
                "mode": self.repos.trading.state().get("mode"),
                "live_configured": bool(self.settings.jupiter_api_key),
                "scheduler": self.trading_scheduler.status(),
            },
            "cache": self.repos.http_cache.stats(),
            "freshness": {
                "latest_quote_fetched_at": latest_quote,
                "latest_news_fetched_at": latest_news,
                "last_scan_at": (latest_scan or {}).get("finished_at"),
            },
            "disclaimer": DISCLAIMER,
        }

    def provider_payloads(self) -> List[Dict[str, Any]]:
        from marketpulse.api.serializers import provider_payload

        last_runs = self.repos.providers.latest_by_provider()
        payloads = []
        for provider in self.providers.all():
            payloads.append(
                provider_payload(
                    provider.info().to_dict(),
                    self.fetcher.quota(provider.slug),
                    last_runs.get(provider.slug),
                )
            )
        return payloads


def build_container(settings: Optional[Settings] = None, initialize_db: bool = True) -> AppContainer:
    settings = settings or load_settings()
    settings.ensure_dirs()
    configure_logging(settings.log_level, settings.log_dir)

    db = Database(settings.db_path)
    if initialize_db:
        db.initialize()
    repos = build_repositories(db)
    fetcher = CachedFetcher(settings, repos.http_cache, repos.rate_limits)
    providers = build_providers(settings, fetcher)
    ollama = OllamaClient(settings)
    analyst = AnalysisEngine(settings, repos, ollama)
    scanner = OpportunityScanner(settings, repos)
    ingest = IngestService(settings, repos, providers)
    research = ResearchService(settings, repos, ingest, analyst)
    spider = MissionService(settings, repos, fetcher, ollama)
    spider.recover()
    automation = AutomationService(settings, repos, ingest, spider)
    trading = TradingService(settings, repos, fetcher, ollama=ollama)
    trading_scheduler = TradingScheduler(trading)
    research_flow = ResearchCrawler(repos, fetcher)
    journal = SignalJournal(repos)

    container = AppContainer(
        settings=settings,
        db=db,
        repos=repos,
        fetcher=fetcher,
        providers=providers,
        ollama=ollama,
        analyst=analyst,
        scanner=scanner,
        ingest=ingest,
        research=research,
        spider=spider,
        automation=automation,
        trading=trading,
        trading_scheduler=trading_scheduler,
        research_flow=research_flow,
        journal=journal,
        router=None,
        started_at=time.time(),
    )

    from marketpulse.api.routes import build_router

    container.router = build_router(container)
    log.info(
        "MarketPulse %s ready (db=%s, providers=%s)",
        __version__,
        settings.db_path,
        ",".join(
            "{}:{}".format(i.slug, "on" if i.available else "off") for i in providers.infos()
        ),
    )
    return container
