"""Research step handlers for one mission.

Each handler turns one planned step into stored findings: SEC filings and XBRL,
press releases, price/volume facts, RSS headlines, claim verification and
optional Exa search. The runner owns the mission lifecycle and hands a step here;
handlers own their data sources and never write the final report.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from marketpulse.analysis import indicators as ta
from marketpulse.config import Settings
from marketpulse.db.repositories import Repositories
from marketpulse.logging_setup import get_logger
from marketpulse.providers.http import CachedFetcher, FetchError, ProviderUnavailable
from marketpulse.spider.claims import (
    Claim,
    claim_from_candidate,
    claim_similarity,
    domain_key,
    extract_claim_from_page,
    normalize_text,
    page_usable,
    select_claim_sources,
    verify_claim,
)
from marketpulse.spider.discovery import (
    Candidate,
    SecDiscoverer,
    exa_search,
    growth_metrics,
    rss_candidates,
)
from marketpulse.spider.extract import extract_lede, extract_sentences
from marketpulse.spider.fetch import PageFetcher
from marketpulse.spider.planner import MissionPlan
from marketpulse.spider.policies import PolicyError, domain_of
from marketpulse.spider.seed import run_seed_step

log = get_logger("marketpulse.spider.steps")


CATALYST_KEYWORDS = (
    "agreement", "contract", "partnership", "guidance", "revenue", "earnings",
    "acquisition", "merger", "launch", "approval", "fda", "clinical", "order",
    "backlog", "dividend", "buyback", "offering", "financing", "ceo", "resign",
    "investigation", "lawsuit", "recall", "delay", "layoff", "restructur",
)


class ResearchSteps:
    """Executes the planned research steps against stored sources."""

    def __init__(
        self,
        settings: Settings,
        repos: Repositories,
        fetcher: CachedFetcher,
        pages: PageFetcher,
        *,
        mission_id: int,
        plan: MissionPlan,
        gaps: List[str],
    ):
        self.settings = settings
        self.repos = repos
        self.fetcher = fetcher
        self.pages = pages
        self.mission_id = mission_id
        self.plan = plan
        self.gaps = gaps
        self.sec = SecDiscoverer(settings, fetcher)
        self.assets: Dict[str, Optional[Dict[str, Any]]] = {}
        self.press_docs: Dict[str, List[Dict[str, str]]] = {}
        self._rss_candidates: List[Candidate] = []
        self._finding_keys = set()
        self._quote_keys = set()

    # -- plan / steps -------------------------------------------------------
    def run(self, step: Dict[str, Any]) -> Dict[str, Any]:
        action = str(step.get("action") or "")
        target = str(step.get("target") or "")
        params = step.get("detail") or {}
        handler = {
            "resolve": self._step_resolve,
            "seed": self._step_seed,
            "sec_filings": self._step_sec_filings,
            "sec_facts": self._step_sec_facts,
            "press_release": self._step_press_release,
            "technical": self._step_technical,
            "rss": self._step_rss,
            "verify_claims": self._step_verify_claims,
            "exa": self._step_exa,
            "sec_fulltext": self._step_sec_fulltext,
            "synthesize": lambda _t, _p: {"status": "ok", "items": 0, "detail": {"note": "handled after all steps"}},
        }.get(action)
        if not handler:
            return {"status": "skipped", "error": "ukjent handling {}".format(action)}
        try:
            return handler(target, params)
        except (FetchError, ProviderUnavailable, PolicyError) as exc:
            return {"status": "degraded", "error": str(exc), "items": 0}
        except Exception as exc:
            log.exception("step %s failed", action)
            return {"status": "error", "error": "{}: {}".format(type(exc).__name__, exc), "items": 0}

    # -- steps --------------------------------------------------------------
    def _sec_ready(self) -> bool:
        if self.settings.sec_user_agent:
            return True
        gap = (
            "SEC_USER_AGENT mangler. Sett en ekte kontakt-e-post i .env for å bruke "
            "SEC-filings og XBRL-tall."
        )
        if gap not in self.gaps:
            self.gaps.append(gap)
        return False

    def _step_resolve(self, target: str, params: Dict[str, Any]) -> Dict[str, Any]:
        symbol = target.upper().strip()
        asset = self.repos.assets.resolve(symbol)
        if not asset and self._sec_ready() and re.match(r"^[A-Z.\-]{1,6}$", symbol):
            found = self.sec.lookup_ticker(symbol)
            if found:
                asset_id = self.repos.assets.ensure(symbol, "stock", found.get("title") or symbol)
                self.repos.assets.set_cik(asset_id, found["cik"])
                asset = self.repos.assets.get(asset_id)
        if asset:
            self.assets[symbol] = asset
            detail = {
                "asset_id": asset.get("id"),
                "name": asset.get("name"),
                "kind": asset.get("kind"),
                "cik": asset.get("cik"),
            }
            if asset.get("kind") in ("stock", "etf") and not asset.get("cik") and self._sec_ready():
                found = self.sec.lookup_ticker(symbol)
                if found:
                    self.repos.assets.set_cik(int(asset["id"]), found["cik"])
                    asset = self.repos.assets.get(int(asset["id"]))
                    self.assets[symbol] = asset
                    detail["cik"] = found["cik"]
                else:
                    self.gaps.append("Ingen SEC CIK funnet for {}.".format(symbol))
            return {"status": "ok", "items": 1, "detail": detail}
        self.assets[symbol] = None
        self.gaps.append(
            "{} ble ikke funnet i den lokale databasen eller SECs tickerliste.".format(symbol)
        )
        return {"status": "degraded", "items": 0, "detail": {"symbol": symbol}, "error": "ukjent symbol"}

    def _step_seed(self, target: str, params: Dict[str, Any]) -> Dict[str, Any]:
        return run_seed_step(
            target,
            pages=self.pages,
            plan=self.plan,
            gaps=self.gaps,
            add_finding=self._add_finding,
            add_table_findings=self._add_table_findings,
            catalyst_keywords=CATALYST_KEYWORDS,
        )

    def _step_sec_filings(self, target: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if not self._sec_ready():
            return {"status": "skipped", "items": 0, "error": "SEC_USER_AGENT mangler"}
        asset = self.assets.get(target.upper())
        if not asset or not asset.get("cik"):
            return {"status": "skipped", "items": 0, "error": "mangler CIK"}
        cik = str(asset["cik"])
        forms = params.get("forms") or ["8-K", "10-Q", "10-K"]
        filings = self.sec.recent_filings(
            cik, forms=forms, days=int(params.get("days") or 180), limit=8
        )
        if not filings:
            self.gaps.append("Ingen ferske SEC-filings for {} de siste 180 dagene.".format(target))
            return {"status": "ok", "items": 0}
        count = 0
        for filing in filings[:6]:
            signal = 0.1 if filing.form == "8-K" else 0.0
            claim = "{} innlevert {}".format(filing.form, filing.filed_at)
            if filing.items:
                claim += " (punkter: {})".format(filing.items)
            self._add_finding(
                claim=claim,
                value=filing.form,
                quote="{} — {} for perioden {}".format(
                    filing.title, filing.accession, filing.period or "ukjent"
                ),
                symbol=target.upper(),
                source_url=filing.url,
                source_title=filing.title,
                source_domain="www.sec.gov",
                published_at=filing.filed_at,
                confidence=0.9,
                corroboration="primary-source",
                evidence={
                    "group": "filings",
                    "form": filing.form,
                    "accession": filing.accession,
                    "official": True,
                    "signal": signal,
                    "metric": None,
                },
            )
            count += 1
            if filing.form == "8-K" and len(self.press_docs.get(target.upper()) or []) < 2:
                try:
                    docs = self.sec.press_release_documents(cik, filing.accession)
                    if docs:
                        self.press_docs.setdefault(target.upper(), []).extend(docs[:2])
                except (FetchError, ProviderUnavailable) as exc:
                    log.info("press release lookup failed: %s", exc)

        # Open the most recent primary document so the browser and its text are auditable.
        primary = next((f for f in filings if f.form == "8-K"), filings[0])
        if self.pages.can_fetch(primary.url):
            page = self.pages.fetch(primary.url)
            if page:
                sentences = extract_sentences(
                    page["extracted"].text,
                    CATALYST_KEYWORDS,
                    limit=3,
                    require_number=False,
                )
                for sentence in sentences:
                    self._add_finding(
                        claim="SEC-dokument: {}".format(sentence[:180]),
                        quote=sentence,
                        symbol=target.upper(),
                        source_url=page["extracted"].final_url,
                        source_title=page["extracted"].title or primary.title,
                        source_domain=domain_of(page["extracted"].final_url) or "www.sec.gov",
                        confidence=0.85,
                        corroboration="primary-source",
                        evidence={"group": "filings", "official": True, "signal": 0.05, "page_id": page["page_id"]},
                    )
                count += self._add_table_findings(page, target.upper())
        return {"status": "ok", "items": count, "detail": {"filings": len(filings), "cik": cik}}

    def _step_sec_facts(self, target: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if not self._sec_ready():
            return {"status": "skipped", "items": 0, "error": "SEC_USER_AGENT mangler"}
        asset = self.assets.get(target.upper())
        if not asset or not asset.get("cik"):
            return {"status": "skipped", "items": 0, "error": "mangler CIK"}
        result = self.sec.company_facts(str(asset["cik"]))
        metrics = result.get("metrics") or []
        if not metrics:
            self.gaps.append(
                "SEC XBRL ga ingen brukbare tall for {} ({})".format(target, result.get("error") or "tomt svar")
            )
            return {"status": "degraded", "items": 0, "error": result.get("error") or "ingen XBRL-tall"}
        source_url = result.get("source_url") or ""
        count = 0
        by_key = {m["key"]: m for m in metrics}
        for metric in metrics:
            signal = 0.05
            if metric["key"] == "revenue" and metric.get("growth_pct") is not None:
                growth = float(metric["growth_pct"])
                signal = 0.35 if growth >= 10 else (-0.3 if growth <= -5 else 0.05)
            elif metric["key"] == "net_income":
                signal = 0.15
            liabilities = by_key.get("liabilities")
            assets = by_key.get("assets")
            if metric["key"] == "liabilities" and assets and assets.get("value"):
                try:
                    ratio = float(metric["value"]) / float(assets["value"])
                    signal = -0.2 if ratio > 0.85 else 0.0
                except (TypeError, ValueError, ZeroDivisionError):
                    pass
            claim = "{}: {} for perioden {}".format(metric["label"], metric["display"], metric["period"])
            self._add_finding(
                claim=claim,
                value=metric["display"],
                unit=metric.get("unit"),
                quote="SEC XBRL concept {} = {} {} (period {}), rapportert i {} innlevert {}".format(
                    metric.get("tag"), metric["value"], metric.get("unit"), metric["period"], metric["form"], metric["filed"]
                ),
                symbol=target.upper(),
                source_url=source_url,
                source_title="SEC XBRL company facts — {}".format(result.get("entity") or target),
                source_domain="data.sec.gov",
                published_at=metric.get("filed"),
                confidence=0.9,
                corroboration="primary-source",
                evidence={
                    "group": "financials",
                    "metric": metric["key"],
                    "raw_value": metric["value"],
                    "unit": metric.get("unit"),
                    "period": metric["period"],
                    "form": metric["form"],
                    "tag": metric.get("tag"),
                    "official": True,
                    "signal": signal,
                    "growth_pct": metric.get("growth_pct"),
                },
            )
            count += 1
        for extra in growth_metrics(self._as_metrics(metrics)):
            if extra.get("key") == "net_margin":
                self._add_finding(
                    claim="Netto margin: {} ({} / {})".format(extra["value"], extra.get("period"), extra["form"]),
                    value=extra["value"],
                    quote="Beregnet fra rapporterte XBRL-tall: {}".format(extra.get("method")),
                    symbol=target.upper(),
                    source_url=source_url,
                    source_title="SEC XBRL — beregnet margin",
                    source_domain="data.sec.gov",
                    published_at=extra.get("period"),
                    confidence=0.85,
                    corroboration="derived-from-primary",
                    evidence={"group": "financials", "metric": "net_margin", "official": True, "signal": 0.1},
                )
                count += 1
        return {"status": "ok", "items": count, "detail": {"metrics": len(metrics)}}

    def _as_metrics(self, metrics: Sequence[Dict[str, Any]]) -> List[Any]:
        from marketpulse.spider.discovery import Metric

        out = []
        for item in metrics:
            try:
                out.append(
                    Metric(
                        key=item["key"],
                        label=item["label"],
                        value=float(item["value"]),
                        unit=item.get("unit") or "",
                        period=item.get("period") or "",
                        form=item.get("form") or "",
                        filed=item.get("filed") or "",
                        tag=item.get("tag") or "",
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def _step_press_release(self, target: str, params: Dict[str, Any]) -> Dict[str, Any]:
        docs = self.press_docs.get(target.upper()) or []
        if not docs:
            self.gaps.append("Fant ingen EX-99/pressemelding i de valgte 8-K-ene for {}.".format(target))
            return {"status": "ok", "items": 0}
        count = 0
        for doc in docs[: int(params.get("limit") or 2)]:
            if not self.pages.can_fetch(doc["url"]):
                break
            page = self.pages.fetch(doc["url"])
            if not page:
                continue
            sentences = extract_sentences(
                page["extracted"].text, CATALYST_KEYWORDS, limit=4
            )
            for sentence in sentences:
                self._add_finding(
                    claim="Pressemelding: {}".format(sentence[:200]),
                    quote=sentence,
                    symbol=target.upper(),
                    source_url=page["extracted"].final_url,
                    source_title=page["extracted"].title or doc["name"],
                    source_domain=domain_of(page["extracted"].final_url),
                    published_at=page["extracted"].published_at,
                    confidence=0.8,
                    corroboration="primary-source",
                    evidence={
                        "group": "filings",
                        "catalyst": True,
                        "signal": 0.2,
                        "page_id": page["page_id"],
                    },
                )
                count += 1
            count += self._add_table_findings(page, target.upper())
        return {"status": "ok", "items": count, "detail": {"documents": len(docs)}}

    def _step_technical(self, target: str, params: Dict[str, Any]) -> Dict[str, Any]:
        asset = self.assets.get(target.upper())
        if not asset:
            return {"status": "skipped", "items": 0, "error": "ukjent aktivum"}
        bars = self.repos.prices.bars(int(asset["id"]), limit=260)
        if len(bars) < 15:
            self.gaps.append(
                "For lite prishistorikk for {} ({} dager). Tekniske fakta er utelatt.".format(target, len(bars))
            )
            return {"status": "degraded", "items": 0, "error": "for lite historikk"}
        ind = ta.compute(bars)
        source_url = "/api/assets/{}/prices?limit=260".format(target.upper())
        provider = bars[-1].get("source") or "ukjent"
        period = "{} → {}".format(
            datetime.fromtimestamp(int(bars[0]["ts"]), tz=timezone.utc).strftime("%Y-%m-%d"),
            datetime.fromtimestamp(int(bars[-1]["ts"]), tz=timezone.utc).strftime("%Y-%m-%d"),
        )
        quote = "Beregnet fra {} daglige barer ({}, kilde: {}).".format(len(bars), period, provider)
        trend_label = {"up": "opp", "down": "ned", "sideways": "sidelengs"}.get(ind.trend, ind.trend)
        rows: List[Tuple[str, Any, str, str, float]] = [
            ("Trend", ind.trend, "", "close vs SMA20/SMA50 og 20-dagers stigning", (0.5 if ind.trend == "up" else -0.5 if ind.trend == "down" else 0.0)),
            ("RSI(14)", ind.rsi14, "", "Wilder RSI over 14 barer", 0.0),
            ("20-dagers endring", ind.change_20d_pct, "%", "(close/last 20 bars ago - 1) * 100", (0.15 if (ind.change_20d_pct or 0) > 5 else -0.15 if (ind.change_20d_pct or 0) < -5 else 0.0)),
            ("Volum-z-score", ind.volume_zscore, "", "siste volum mot 20-dagers baseline", (0.1 if (ind.volume_zscore or 0) > 2 else 0.0)),
            ("Maks drawdown (90d)", ind.max_drawdown_90d_pct, "%", "største fall fra topp siste 90 barer", (-0.2 if (ind.max_drawdown_90d_pct or 0) < -20 else 0.0)),
            ("Posisjon i 90-dagers range", ind.range_position_90d, " (0–1)", "(close - low90) / (high90 - low90)", (0.1 if (ind.range_position_90d or 0) > 0.8 else -0.1 if (ind.range_position_90d or 0) < 0.2 else 0.0)),
        ]
        count = 0
        for label, value, unit, formula, signal in rows:
            if value is None:
                continue
            if isinstance(value, float):
                display = "{:.2f}{}".format(value, unit)
            elif label == "Trend":
                display = "{}{}".format(trend_label, unit)
            else:
                display = "{}{}".format(value, unit)
            self._add_finding(
                claim="{}: {}".format(label, display),
                value=display,
                quote="{} — {}".format(quote, formula),
                symbol=target.upper(),
                source_url=source_url,
                source_title="Lagrede daglige barer — {}".format(target.upper()),
                source_domain="localhost",
                published_at=datetime.fromtimestamp(int(bars[-1]["ts"]), tz=timezone.utc).isoformat(),
                confidence=0.8,
                corroboration="derived-from-stored-data",
                evidence={
                    "group": "technical",
                    "metric": label.lower().replace(" ", "_"),
                    "signal": signal,
                    "provider": provider,
                    "bars": len(bars),
                    "formula": formula,
                },
            )
            count += 1
        return {"status": "ok", "items": count, "detail": {"bars": len(bars), "trend": ind.trend}}

    def _step_rss(self, target: str, params: Dict[str, Any]) -> Dict[str, Any]:
        symbols = [s.upper() for s in self.assets.keys()]
        names = [str(a.get("name")) for a in self.assets.values() if a]
        candidates = rss_candidates(
            self.settings,
            self.fetcher,
            symbols=symbols,
            names=names,
            limit_per_feed=int(params.get("limit") or 25),
        )
        self._rss_candidates = candidates
        if not candidates:
            self.gaps.append("Ingen RSS-overskrifter nevnte {} i de konfigurerte feedene.".format(target))
            return {"status": "ok", "items": 0}
        count = 0
        opened = 0
        for candidate in candidates[:10]:
            published = candidate.published_at
            quote = (candidate.snippet or candidate.title)[:2000]
            confidence = 0.55
            evidence: Dict[str, Any] = {"group": "news", "source": candidate.source, "signal": 0.02, "headline": True}
            source_url = candidate.url
            source_title = candidate.source
            source_domain = domain_of(candidate.url)
            # Open at most two article pages: this checks that the headline is
            # real and gives one accurate lede instead of many loose sentences.
            if opened < 2 and self.pages.can_fetch(candidate.url):
                page = self.pages.fetch(candidate.url)
                if page:
                    opened += 1
                    count += self._add_table_findings(page, symbols[0] if symbols else None)
                    similarity = claim_similarity(candidate.title, page["extracted"].title)
                    if similarity < 0.35:
                        self.gaps.append(
                            "Artikkelen på {} hadde en annen tittel enn RSS-overskriften; overskriften står alene.".format(candidate.source)
                        )
                    else:
                        lede = extract_lede(page["extracted"].text, candidate.title)
                        if lede:
                            quote = lede
                            confidence = 0.65
                            evidence["page_id"] = page["page_id"]
                            evidence["verified_page"] = True
                            source_url = page["extracted"].final_url
                            source_title = page["extracted"].title or candidate.source
                            source_domain = domain_of(page["extracted"].final_url)
                            published = page["extracted"].published_at or published
            added = self._add_finding(
                claim=candidate.title,
                quote=quote,
                symbol=(symbols[0] if symbols else None),
                source_url=source_url,
                source_title=source_title,
                source_domain=source_domain,
                published_at=published,
                confidence=confidence,
                corroboration="single-source",
                evidence=evidence,
            )
            if added:
                count += 1
        return {"status": "ok", "items": count, "detail": {"candidates": len(candidates), "opened": opened}}

    # -- claim verification --------------------------------------------------
    def _mission_page_index(self) -> Dict[str, Dict[str, Any]]:
        index: Dict[str, Dict[str, Any]] = {}
        for page in self.repos.missions.pages(self.mission_id, limit=200, include_text=True):
            for key in (page.get("url"), page.get("final_url")):
                normalized = re.sub(r"#.*$", "", str(key or ""))
                if normalized:
                    index[normalized] = page
        return index

    @staticmethod
    def _page_reason(page: Optional[Dict[str, Any]], fallback: str) -> str:
        if not page:
            return fallback
        if not str(page.get("text") or "").strip():
            return str(page.get("error") or "siden ble lagret uten tekst")
        return str(page.get("error") or "siden er lagret som {}".format(page.get("status")))

    def _open_claim_sources(
        self,
        candidates: Sequence[Candidate],
        page_index: Dict[str, Dict[str, Any]],
    ) -> Tuple[int, Dict[str, str]]:
        """Open the articles whose assertions will be checked.

        A headline is not enough on its own. The source page is opened first so
        the claim comes from the article, and so the report can quote it.
        """
        opened = 0
        unavailable: Dict[str, str] = {}
        for candidate in candidates:
            key = re.sub(r"#.*$", "", candidate.url or "")
            if not key:
                continue
            if key in page_index:
                page = page_index[key]
                if not page_usable(page):
                    unavailable[key] = self._page_reason(page, "kildesiden er ikke lagret med tekst")
                continue
            start = len(self.gaps)
            if not self.pages.can_fetch(key):
                unavailable[key] = "; ".join(self.gaps[start:]) or "policy eller budsjett stoppet siden"
                continue
            page = self.pages.fetch(key)
            if page:
                opened += 1
            else:
                unavailable[key] = "; ".join(self.gaps[start:]) or "siden ble ikke åpnet"
        return opened, unavailable

    def _open_claim_evidence(
        self,
        candidates: Sequence[Candidate],
        claims: Sequence[Claim],
        page_index: Dict[str, Dict[str, Any]],
        limit: int,
    ) -> int:
        """Open independent pages that could support or contradict the claims."""
        if limit <= 0:
            return 0
        source_domains = {domain_key(claim.source_domain) for claim in claims if claim.source_domain}
        source_urls = {claim.source_url for claim in claims if claim.source_url}

        def relevance(candidate: Candidate) -> float:
            text = "{} {}".format(candidate.title or "", candidate.snippet or "")
            score = 0.0
            for claim in claims:
                if candidate.domain and claim.source_domain and domain_key(candidate.domain) == domain_key(claim.source_domain):
                    continue
                score = max(score, claim_similarity(claim.text, text))
            return score

        opened = 0
        for candidate in sorted(candidates, key=lambda item: -relevance(item)):
            if opened >= limit:
                break
            key = re.sub(r"#.*$", "", candidate.url or "")
            if not key or key in page_index or key in source_urls:
                continue
            domain = domain_key(candidate.domain or candidate.url)
            if domain and domain in source_domains:
                continue
            start = len(self.gaps)
            if not self.pages.can_fetch(key):
                continue
            page = self.pages.fetch(key)
            if page:
                opened += 1
            else:
                reason = "; ".join(self.gaps[start:])
                if reason and reason not in self.gaps:
                    self.gaps.append(reason)
        return opened

    @staticmethod
    def _dedupe_claims(claims: Sequence[Claim]) -> List[Claim]:
        picked: List[Claim] = []
        for claim in claims:
            if any(claim_similarity(claim.text, existing.text) >= 0.8 for existing in picked):
                continue
            picked.append(claim)
        return picked

    def _step_verify_claims(self, target: str, params: Dict[str, Any]) -> Dict[str, Any]:
        limit = max(1, min(int(params.get("limit") or 3), 6))
        open_limit = max(0, min(int(params.get("open_limit") or 3), 4))
        candidates = self._rss_candidates
        if not candidates:
            gap = (
                "Ingen RSS-kandidater var tilgjengelige; påstandskontrollen kunne derfor "
                "ikke åpne en kilde å kontrollere."
            )
            self.gaps.append(gap)
            return {"status": "degraded", "items": 0, "error": gap, "detail": {"claims_checked": 0}}

        sources = select_claim_sources(candidates, limit=limit)
        if not sources:
            gap = (
                "Fant ingen konkret påstand i RSS-kildene; påstandskontrollen kunne "
                "derfor ikke utføres."
            )
            self.gaps.append(gap)
            return {"status": "degraded", "items": 0, "error": gap, "detail": {"claims_checked": 0}}

        page_index = self._mission_page_index()
        opened_sources, unavailable = self._open_claim_sources(sources, page_index)
        page_index = self._mission_page_index()

        claims: List[Claim] = []
        for candidate in sources:
            key = re.sub(r"#.*$", "", candidate.url or "")
            page = page_index.get(key)
            symbol = candidate.symbol or (self.plan.symbols[0] if self.plan.symbols else None)
            if page_usable(page):
                claim = extract_claim_from_page(
                    page,
                    fallback_title=candidate.title,
                    symbol=symbol,
                )
                if claim:
                    # Prefer the URL the browser actually landed on.
                    claim.source_url = str(page.get("final_url") or key)
                    claim.source_page_id = page.get("id")
                    claim.source_domain = str(page.get("domain") or claim.source_domain or "").lower()
                    claims.append(claim)
                    continue
            fallback = claim_from_candidate(candidate, symbol=symbol)
            if fallback:
                reason = unavailable.get(key) or self._page_reason(
                    page, "kildesiden ble ikke åpnet med tekst"
                )
                unavailable[key] = reason
                claims.append(fallback)
                if reason and reason not in self.gaps:
                    self.gaps.append(
                        "Påstandskilden {} ble ikke åpnet: {}".format(candidate.source or key, reason)
                    )

        claims = self._dedupe_claims(claims)
        if not claims:
            gap = (
                "Kildesidene ble åpnet, men ingen konkret påstand kunne leses ut av dem."
            )
            self.gaps.append(gap)
            return {"status": "degraded", "items": 0, "error": gap, "detail": {"claims_checked": 0}}

        opened_evidence = self._open_claim_evidence(candidates, claims, page_index, open_limit)
        page_index = self._mission_page_index()

        sec_enabled = self._sec_ready()
        sec_errors: Dict[str, str] = {}
        sec_hits: Dict[str, int] = {}
        if sec_enabled:
            for claim in claims:
                try:
                    hits = self.sec.full_text_search(
                        claim.query or claim.text, forms="8-K", limit=3
                    )
                except (FetchError, ProviderUnavailable, PolicyError) as exc:
                    sec_errors[claim.text] = str(exc)
                    continue
                sec_hits[claim.text] = len(hits)
                for hit in hits[:2]:
                    key = re.sub(r"#.*$", "", hit.url or "")
                    if not key or key in page_index:
                        continue
                    if self.pages.can_fetch(key) and self.pages.fetch(key):
                        opened_evidence += 1
            page_index = self._mission_page_index()

        if not sec_enabled:
            gap = (
                "SEC fulltekst er ikke konfigurert; påstandene ble bare kontrollert mot "
                "åpnede allowlistede artikler. Manglende uavhengig kilde er merket uverifisert."
            )
            if gap not in self.gaps:
                self.gaps.append(gap)

        # The index maps both the requested and the final URL to the same row.
        # Verify each stored page once.
        pages = list({
            page.get("id"): page
            for page in page_index.values()
            if page_usable(page)
        }.values())
        counts = {"corroborated": 0, "contradicted": 0, "unverifiable": 0}
        for claim in claims:
            key = re.sub(r"#.*$", "", claim.source_url or "")
            result = verify_claim(
                claim,
                pages,
                sec_checked=sec_enabled,
                sec_error=sec_errors.get(claim.text),
                sec_hits=sec_hits.get(claim.text, 0),
                source_unavailable_reason=unavailable.get(key),
            )
            verdict = result["verdict"]
            counts[verdict] = counts.get(verdict, 0) + 1
            self._add_finding(
                claim="Påstandskontroll: {}".format(claim.text[:180]),
                value=verdict,
                quote=result.get("quote") or None,
                symbol=claim.symbol or (self.plan.symbols[0] if self.plan.symbols else None),
                source_url=claim.source_url,
                source_title="Påstand: {}".format(claim.source_title or claim.source_domain or "ukjent kilde"),
                source_domain=claim.source_domain,
                published_at=claim.published_at,
                confidence=float(result["confidence"]),
                corroboration=verdict,
                evidence={
                    "group": "verification",
                    "verdict": verdict,
                    "claim_text": claim.text,
                    "claim_source": claim.source_url,
                    "source_kind": claim.source_kind,
                    "source_page_id": claim.source_page_id,
                    "evidence_urls": result["evidence_urls"],
                    "checks": result["checks"],
                    "independent_domains": result.get("independent_domains") or [],
                    "reason": result["reason"],
                    "unchecked_reason": result["reason"] if verdict == "unverifiable" else None,
                    "sec_checked": sec_enabled,
                    "sec_hits": sec_hits.get(claim.text, 0),
                    "checked_at": result.get("checked_at"),
                },
                kind="interpretation",
            )
        if counts["unverifiable"]:
            self.gaps.append(
                "{} påstand(er) er uverifisert; se påstandskontrollen for hvilke kilder som manglet.".format(
                    counts["unverifiable"]
                )
            )
        return {
            "status": "ok",
            "items": len(claims),
            "detail": {
                "claims_checked": len(claims),
                "opened_sources": opened_sources,
                "opened_evidence": opened_evidence,
                "sec_enabled": sec_enabled,
                **counts,
            },
        }

    def _step_exa(self, target: str, params: Dict[str, Any]) -> Dict[str, Any]:
        try:
            results = exa_search(self.settings, target, limit=int(params.get("limit") or 5))
        except (ProviderUnavailable, FetchError) as exc:
            self.gaps.append("Exa-søk utilgjengelig: {}".format(exc))
            return {"status": "degraded", "items": 0, "error": str(exc)}
        count = 0
        for result in results[:5]:
            self._add_finding(
                claim=result.title,
                quote=(result.snippet or result.title)[:1500],
                source_url=result.url,
                source_title="Exa result — {}".format(result.domain),
                source_domain=result.domain,
                published_at=result.published_at,
                confidence=0.4,
                corroboration="single-source",
                evidence={"group": "search", "signal": 0.0, "unverified_snippet": True},
            )
            count += 1
        for result in results[:2]:
            if not self.pages.can_fetch(result.url):
                continue
            page = self.pages.fetch(result.url)
            if page:
                lede = extract_lede(page["extracted"].text, result.title)
                if lede:
                    self._add_finding(
                        claim=result.title,
                        quote=lede,
                        source_url=page["extracted"].final_url,
                        source_title=page["extracted"].title or result.title,
                        source_domain=domain_of(page["extracted"].final_url),
                        published_at=page["extracted"].published_at or result.published_at,
                        confidence=0.6,
                        corroboration="single-source",
                        evidence={"group": "search", "page_id": page["page_id"], "signal": 0.0, "verified_page": True},
                    )
                    count += 1
                count += self._add_table_findings(page, target.upper())
        return {"status": "ok", "items": count, "detail": {"results": len(results)}}

    def _step_sec_fulltext(self, target: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if not self._sec_ready():
            return {"status": "skipped", "items": 0, "error": "SEC_USER_AGENT mangler"}
        query = target.strip()
        if not query:
            return {"status": "skipped", "items": 0}
        try:
            hits = self.sec.full_text_search(query, forms="8-K", limit=int(params.get("limit") or 6))
        except (FetchError, ProviderUnavailable) as exc:
            self.gaps.append("SEC fulltekstsøk feilet: {}".format(exc))
            return {"status": "degraded", "items": 0, "error": str(exc)}
        count = 0
        for hit in hits:
            self._add_finding(
                claim="SEC fullteksttreff: {}".format(hit.title[:180]),
                quote=hit.snippet or hit.title,
                source_url=hit.url,
                source_title="SEC EDGAR full-text search",
                source_domain="www.sec.gov",
                published_at=hit.published_at,
                confidence=0.75,
                corroboration="primary-source",
                evidence={"group": "filings", "signal": 0.05, "official": True},
            )
            count += 1
        return {"status": "ok", "items": count, "detail": {"hits": len(hits)}}

    # -- findings / artifacts ----------------------------------------------
    def _add_table_findings(self, page: Dict[str, Any], symbol: Optional[str]) -> int:
        """Turn extracted financial rows into attributable, quote-grounded findings."""
        extracted = page.get("extracted")
        if extracted is None:
            return 0
        count = 0
        source_url = extracted.final_url
        seen_quotes = set()
        for table in getattr(extracted, "tables", []) or []:
            headers = [str(header) for header in table.get("headers") or []]
            if len(headers) < 2:
                continue
            label_header = headers[0]
            for row in table.get("rows") or []:
                label = str(row.get(label_header) or "").strip()
                if not label:
                    continue
                values = [str(row.get(header) or "").strip() for header in headers]
                quote = re.sub(r"\s+", " ", " ".join(value for value in values if value)).strip()
                quote_key = quote.casefold()
                for header, value in zip(headers[1:], values[1:]):
                    if not value or not re.search(r"\d", value):
                        continue
                    if quote_key in seen_quotes:
                        continue
                    seen_quotes.add(quote_key)
                    if count >= 12:
                        return count
                    added = self._add_finding(
                        claim="{} — {}: {} {}".format(
                            str(table.get("caption") or extracted.title or "Tabell")[:160],
                            label[:100],
                            header[:60],
                            value[:60],
                        ),
                        value=value[:80],
                        symbol=symbol,
                        quote=quote,
                        source_url=source_url,
                        source_title=extracted.title or "Financial table",
                        source_domain=domain_of(source_url),
                        published_at=extracted.published_at,
                        confidence=0.85,
                        corroboration="primary-source",
                        evidence={
                            "group": "financials",
                            "table": table.get("caption") or "",
                            "row": label,
                            "column": header,
                            "page_id": page.get("page_id"),
                            "official": True,
                            "signal": 0.05,
                        },
                    )
                    if added:
                        count += 1
        return count

    def _add_finding(
        self,
        *,
        claim: str,
        quote: Optional[str],
        symbol: Optional[str] = None,
        value: Optional[str] = None,
        unit: Optional[str] = None,
        source_url: Optional[str] = None,
        source_title: Optional[str] = None,
        source_domain: Optional[str] = None,
        published_at: Optional[str] = None,
        confidence: float = 0.5,
        corroboration: str = "single-source",
        evidence: Optional[Dict[str, Any]] = None,
        kind: str = "fact",
    ) -> Optional[int]:
        clean_claim = normalize_text(claim)
        if len(clean_claim) < 8:
            return None
        key = (clean_claim.lower()[:300], source_url, value)
        quote_key = normalize_text(quote or "").casefold()
        if key in self._finding_keys or (quote_key and quote_key in self._quote_keys):
            return None
        self._finding_keys.add(key)
        if quote_key:
            self._quote_keys.add(quote_key)
        return self.repos.missions.add_finding(
            self.mission_id,
            claim=clean_claim,
            value=value,
            unit=unit,
            quote=quote,
            symbol=symbol,
            source_url=source_url,
            source_title=source_title,
            source_domain=source_domain or domain_of(source_url or ""),
            published_at=published_at,
            confidence=confidence,
            corroboration=corroboration,
            evidence=evidence,
            kind=kind,
        )

