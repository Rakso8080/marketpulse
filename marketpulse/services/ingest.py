"""Ingest services: provider output -> validated, de-duplicated rows.

Every public method returns a ``ProviderOutcome`` and writes an audit row, so the
API can answer "when did we last collect this, and did it work?" without reading
logs. One failing provider never prevents the others from running.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from marketpulse.analysis import sentiment
from marketpulse.config import Settings
from marketpulse.db.repositories import Repositories
from marketpulse.domain import NewsRecord, ProviderOutcome
from marketpulse.logging_setup import get_logger
from marketpulse.providers import FetchError, Providers, ProviderUnavailable, RateLimited

log = get_logger("marketpulse.ingest")

ETF_SYMBOLS = {"SPY", "QQQ", "IWM", "DIA", "VTI", "GLD", "SLV", "TLT", "ARKK"}
_CRYPTO_HISTORY_MIN_BARS = 20
_STALE_SECONDS = 36 * 3600


@dataclass
class SyncSummary:
    outcomes: List[ProviderOutcome] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(o.ok for o in self.outcomes)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "outcomes": [
                {
                    "provider": o.provider,
                    "operation": o.operation,
                    "status": o.status,
                    "items": o.items,
                    "message": o.message,
                    "error": o.error,
                    "requests": o.requests,
                    "cache_hits": o.cache_hits,
                    "detail": o.detail,
                }
                for o in self.outcomes
            ],
        }


class IngestService:
    def __init__(self, settings: Settings, repos: Repositories, providers: Providers):
        self.settings = settings
        self.repos = repos
        self.providers = providers
        self._asset_index: Optional[List[Dict[str, Any]]] = None

    # -- crypto -------------------------------------------------------------
    def sync_crypto(
        self, ids: Optional[Sequence[str]] = None, include_history: bool = True
    ) -> ProviderOutcome:
        started = time.perf_counter()
        before = self.providers.fetcher.stats.to_dict()
        provider = self.providers.coingecko
        ids = tuple(ids or self.settings.crypto_ids)
        detail: Dict[str, Any] = {"ids": list(ids), "bars_written": 0, "assets": 0}

        try:
            observations = provider.fetch_markets(ids=ids)
        except ProviderUnavailable as exc:
            return self._finalize(
                ProviderOutcome("coingecko", "quotes", "skipped", message=str(exc), detail=detail),
                started,
                before,
            )
        except FetchError as exc:
            return self._finalize(
                ProviderOutcome(
                    "coingecko", "quotes", "error", error=str(exc), detail=detail
                ),
                started,
                before,
            )

        history_targets: List[Tuple[int, str]] = []
        for observation in observations:
            asset_id = self.repos.assets.upsert(observation.asset)
            self.repos.prices.upsert_quote(asset_id, observation.quote)
            detail["assets"] += 1
            history_targets.append((asset_id, observation.asset.external_id or ""))

        history_errors: List[str] = []
        rate_limited = False
        if include_history:
            for asset_id, external_id in history_targets:
                if not external_id:
                    continue
                if not self._needs_history(asset_id, _CRYPTO_HISTORY_MIN_BARS):
                    detail["history_skipped_fresh"] = detail.get("history_skipped_fresh", 0) + 1
                    continue
                try:
                    bars = provider.fetch_history(external_id)
                    written = self.repos.prices.upsert_bars(asset_id, bars)
                    detail["bars_written"] += written
                except RateLimited as exc:
                    rate_limited = True
                    detail["history_stopped"] = str(exc)
                    log.info("crypto history stopped by rate limit: %s", exc)
                    break
                except FetchError as exc:
                    history_errors.append("{}: {}".format(external_id, exc))
                    log.warning("crypto history failed for %s: %s", external_id, exc)

        if history_errors:
            detail["history_errors"] = history_errors[:5]
        status = "ok" if not history_errors and not rate_limited else "degraded"
        message = "{} crypto assets updated".format(detail["assets"])
        if rate_limited:
            message += "; history paused by CoinGecko rate limit"
        elif history_errors:
            message += "; {} history requests failed".format(len(history_errors))

        return self._finalize(
            ProviderOutcome(
                "coingecko",
                "quotes+history",
                status,
                items=detail["assets"],
                message=message,
                detail=detail,
            ),
            started,
            before,
        )

    # -- news ---------------------------------------------------------------
    def sync_news(self) -> ProviderOutcome:
        started = time.perf_counter()
        before = self.providers.fetcher.stats.to_dict()
        provider = self.providers.news
        detail: Dict[str, Any] = {}

        try:
            collection = provider.fetch()
        except ProviderUnavailable as exc:
            return self._finalize(
                ProviderOutcome("rss", "news", "skipped", message=str(exc), detail=detail),
                started,
                before,
            )
        except FetchError as exc:
            return self._finalize(
                ProviderOutcome("rss", "news", "error", error=str(exc), detail=detail),
                started,
                before,
            )

        scored: List[NewsRecord] = []
        for record in collection.records:
            result = sentiment.score_text(record.title, record.summary)
            scored.append(
                replace(
                    record,
                    sentiment=round(result.score, 4),
                    sentiment_label=result.label,
                    sentiment_method=result.method,
                )
            )

        summary = self.repos.news.insert_many(scored)
        links = 0
        for record, news_id in zip(scored, summary.ids):
            links += self._link_news(news_id, record)

        detail.update(
            {
                "inserted": summary.inserted,
                "duplicates": summary.duplicates,
                "scored": len(scored),
                "asset_links": links,
                "feeds": collection.feeds,
                "feed_errors": collection.errors,
            }
        )
        blocked = [f for f in collection.feeds if f.get("status") == "blocked"]
        failed = [f for f in collection.feeds if f.get("status") == "error"]
        status = "ok" if not blocked and not failed else "degraded"
        message = "{} new headlines ({} duplicates skipped)".format(summary.inserted, summary.duplicates)
        if blocked:
            message += "; {} feed(s) disallowed by robots.txt".format(len(blocked))
        if failed:
            message += "; {} feed(s) failed".format(len(failed))

        return self._finalize(
            ProviderOutcome(
                "rss",
                "news",
                status,
                items=summary.inserted,
                message=message,
                detail=detail,
            ),
            started,
            before,
        )

    # -- equities -----------------------------------------------------------
    def sync_equities(
        self, symbols: Optional[Sequence[str]] = None, include_filings: bool = True
    ) -> ProviderOutcome:
        started = time.perf_counter()
        before = self.providers.fetcher.stats.to_dict()
        provider = self.providers.alphavantage
        symbols = tuple(symbols or self.settings.equity_symbols)
        detail: Dict[str, Any] = {"symbols": list(symbols), "quotes": 0, "bars_written": 0}

        available, reason = provider.availability()
        if not available:
            detail["alphavantage"] = reason or "Alpha Vantage unavailable"

        # Assets must exist even when price data is unavailable, otherwise SEC
        # filings could never be attached to their issuers.
        for symbol in symbols:
            self.repos.assets.ensure(
                symbol, "etf" if symbol.upper() in ETF_SYMBOLS else "stock"
            )

        errors: List[str] = []
        stopped: Optional[str] = None
        if available:
            for symbol in symbols:
                try:
                    asset_id = self.repos.assets.ensure(
                        symbol, "etf" if symbol.upper() in ETF_SYMBOLS else "stock"
                    )
                    bars = provider.daily_bars(symbol)
                    detail["bars_written"] += self.repos.prices.upsert_bars(asset_id, bars)
                    quote = provider.global_quote(symbol)
                    if quote:
                        self.repos.prices.upsert_quote(asset_id, quote)
                        detail["quotes"] += 1
                except RateLimited as exc:
                    stopped = str(exc)
                    break
                except ProviderUnavailable as exc:
                    stopped = str(exc)
                    break
                except FetchError as exc:
                    errors.append("{}: {}".format(symbol, exc))
                    continue

        filings_written = 0
        if include_filings:
            filings_written = self._sync_filings_for(symbols, detail)

        detail["filings_written"] = filings_written
        if errors:
            detail["errors"] = errors[:5]
        status = "ok"
        if stopped or errors:
            status = "degraded"
        if not available and not filings_written:
            status = "skipped"
        message = "{} quotes, {} bars, {} filings".format(
            detail["quotes"], detail["bars_written"], filings_written
        )
        if not available:
            message += "; price data skipped: {}".format(str(reason)[:120])
        if include_filings and not filings_written and detail.get("filings"):
            message += "; filings skipped: {}".format(str(detail["filings"])[:120])
        if stopped:
            message += "; stopped early: {}".format(stopped[:160])

        return self._finalize(
            ProviderOutcome(
                "alphavantage" if available else "sec",
                "equities+filings",
                status,
                items=detail["quotes"],
                message=message,
                detail=detail,
            ),
            started,
            before,
        )

    def _sync_filings_for(self, symbols: Sequence[str], detail: Dict[str, Any]) -> int:
        sec = self.providers.sec
        available, reason = sec.availability()
        if not available:
            detail["filings"] = reason
            return 0
        written = 0
        for symbol in symbols:
            try:
                cik = sec.resolve_cik(symbol)
                if not cik:
                    detail.setdefault("filings_errors", []).append(
                        "{}: no CIK found in SEC ticker map".format(symbol)
                    )
                    continue
                asset = self.repos.assets.find_by_symbol(symbol)
                if asset:
                    self.repos.assets.set_cik(asset["id"], cik)
                records = sec.filings(cik, limit=10)
                written += self.repos.filings.upsert_many(asset["id"] if asset else None, records)
            except FetchError as exc:
                detail.setdefault("filings_errors", []).append("{}: {}".format(symbol, exc))
                log.warning("filings failed for %s: %s", symbol, exc)
        return written

    # -- reddit -------------------------------------------------------------
    def sync_reddit(self) -> ProviderOutcome:
        started = time.perf_counter()
        before = self.providers.fetcher.stats.to_dict()
        provider = self.providers.reddit
        available, reason = provider.availability()
        if not available:
            return self._finalize(
                ProviderOutcome("reddit", "social", "skipped", message=reason or "unavailable"),
                started,
                before,
            )
        try:
            collection = provider.fetch_posts()
        except FetchError as exc:
            return self._finalize(
                ProviderOutcome("reddit", "social", "error", error=str(exc)),
                started,
                before,
            )

        scored = []
        for record in collection.records:
            scored_result = sentiment.score_text(record.title, record.summary)
            scored.append(
                replace(
                    record,
                    sentiment=round(scored_result.score, 4),
                    sentiment_label=scored_result.label,
                    sentiment_method=sentiment.METHOD,
                )
            )
        summary = self.repos.news.insert_many(scored)
        for record, news_id in zip(scored, summary.ids):
            self._link_news(news_id, record)
        detail = {
            "inserted": summary.inserted,
            "duplicates": summary.duplicates,
            "feeds": collection.feeds,
        }
        return self._finalize(
            ProviderOutcome(
                "reddit",
                "social",
                "ok" if not collection.errors else "degraded",
                items=summary.inserted,
                message="{} posts collected".format(summary.inserted),
                detail=detail,
            ),
            started,
            before,
        )

    # -- orchestration ------------------------------------------------------
    def collect_all(
        self,
        crypto=True,
        news=True,
        equities=True,
        reddit=True,
        include_history: bool = True,
    ) -> SyncSummary:
        outcomes: List[ProviderOutcome] = []
        if crypto:
            outcomes.append(self.sync_crypto(include_history=include_history))
        if news:
            outcomes.append(self.sync_news())
        if equities:
            outcomes.append(self.sync_equities())
        if reddit:
            outcomes.append(self.sync_reddit())
        return SyncSummary(outcomes=outcomes)

    # -- helpers ------------------------------------------------------------
    def _needs_history(self, asset_id: int, minimum: int) -> bool:
        latest = self.repos.prices.latest_bar(asset_id)
        if not latest or self.repos.prices.bar_count(asset_id) < minimum:
            return True
        age = int(datetime.now(timezone.utc).timestamp()) - int(latest["ts"])
        return age > _STALE_SECONDS

    def _link_news(self, news_id: int, record: NewsRecord) -> int:
        matched: Set[int] = set()
        for symbol in record.symbols:
            asset = self.repos.assets.resolve(symbol)
            if asset and asset.get("kind") in ("stock", "etf", "crypto"):
                matched.add(int(asset["id"]))
        text = "{} {}".format(record.title, record.summary or "").lower()
        for asset in self._matching_index():
            name = (asset.get("name") or "").strip()
            if len(name) < 4:
                continue
            if re.search(r"\b{}\b".format(re.escape(name.lower())), text):
                matched.add(int(asset["id"]))
        if not matched:
            return 0
        self.repos.news.link_assets(news_id, sorted(matched)[:8], "symbol_or_name_match")
        return len(matched)

    def _matching_index(self) -> List[Dict[str, Any]]:
        if self._asset_index is None:
            self._asset_index = self.repos.assets.list(limit=500)
        return self._asset_index

    def _finalize(
        self, outcome: ProviderOutcome, started: float, before: Dict[str, int]
    ) -> ProviderOutcome:
        after = self.providers.fetcher.stats.to_dict()
        outcome.detail["duration_ms"] = int((time.perf_counter() - started) * 1000)
        requests = max(0, after["requests"] - before["requests"])
        cache_hits = max(0, after["cache_hits"] - before["cache_hits"])
        outcome = replace(outcome, requests=requests, cache_hits=cache_hits)
        try:
            self.repos.providers.record(outcome)
        except Exception:  # auditing must never break ingestion
            log.exception("could not record provider run for %s", outcome.provider)
        return outcome
