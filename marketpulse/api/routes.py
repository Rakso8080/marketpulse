"""HTTP endpoints.

Handlers are thin: validate input, call a service or repository, serialize. No
SQL and no indicator maths live here.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

from marketpulse import __version__
from marketpulse.analysis import DISCLAIMER, indicators as ta
from marketpulse.api.router import BadRequest, NotFound, Request, Response, Router
from marketpulse.api.serializers import (
    analysis_payload,
    asset_payload,
    bar_payload,
    filing_payload,
    news_payload,
    opportunity_payload,
    reading_payload,
)
from marketpulse.config import ScannerThresholds
from marketpulse.domain import ASSET_KINDS
from marketpulse.services import AssetNotFound
from marketpulse.spider.planner import MISSION_KINDS

SIGNAL_TYPES = (
    "volume_spike",
    "price_move",
    "trend_change",
    "breakout",
    "sentiment_extreme",
    "news_burst",
)
SEVERITIES = ("low", "medium", "high")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
# Whitelist of servable names -> content type. Names are also the filenames.
STATIC_FILES = {
    name: "application/javascript; charset=utf-8"
    for name in (
        "api.js",
        "ui.js",
        "app.js",
        "mission-client.js",
        "mission-view.js",
        "spider-playback.js",
        "spider-live.js",
        "view-overview.js",
        "view-asset.js",
        "view-signals.js",
        "view-news.js",
        "view-providers.js",
        "view-briefing.js",
        "sniper.js",
        "sniper-ui.js",
        "desk-signals.js",
        "desk-positions.js",
        "desk-backtest.js",
        "desk-research.js",
        "desk-bot.js",
        "desk-audit.js",
    )
}
STATIC_FILES.update(
    {
        "styles.css": "text/css; charset=utf-8",
        "sniper.css": "text/css; charset=utf-8",
        "favicon.svg": "image/svg+xml",
    }
)


def _wants_html(request: Request) -> bool:
    """True for browsers, false for API clients and curl."""
    return "text/html" in (request.headers.get("accept") or "").lower()


def _dashboard_response() -> Response:
    try:
        html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    except OSError:
        raise NotFound("the dashboard bundle is missing from marketpulse/web")
    response = Response.text(html, content_type="text/html; charset=utf-8")
    response.headers["Cache-Control"] = "no-cache"
    return response


def _limit(request: Request, default: int, maximum: int) -> int:
    value = request.query_int("limit", default)
    return max(1, min(value, maximum))


def _resolve_or_404(container: Any, identifier: str) -> Dict[str, Any]:
    asset = container.repos.assets.resolve(identifier)
    if not asset:
        raise NotFound(
            "no stored asset matches '{}'".format(identifier),
            details={
                "hint": "Run POST /api/sync (or `python -m marketpulse sync`) to populate the universe.",
            },
        )
    return asset


def build_router(container: Any) -> Router:
    router = Router(container.settings.cors_origins)

    # -- index --------------------------------------------------------------
    @router.get("/", "Dashboard for browsers, service index for API clients")
    def index(request: Request) -> Response:
        if _wants_html(request):
            return _dashboard_response()
        return Response.json(
            {
                "name": "MarketPulse",
                "version": __version__,
                "status": "ok",
                "description": "Local, evidence-first market research engine.",
                "endpoints": router.describe(),
                "disclaimer": DISCLAIMER,
            }
        )

    @router.get("/dashboard", "The local dashboard")
    def dashboard(request: Request) -> Response:
        return _dashboard_response()

    @router.get("/sniper", "The Sniper paper/live trading desk")
    def sniper(request: Request) -> Response:
        try:
            html = (WEB_DIR / "sniper.html").read_text(encoding="utf-8")
        except OSError:
            raise NotFound("the Sniper page is missing from marketpulse/web")
        response = Response.text(html, content_type="text/html; charset=utf-8")
        response.headers["Cache-Control"] = "no-cache"
        return response

    @router.get("/static/{name}", "Dashboard static assets")
    def static_asset(request: Request, name: str) -> Response:
        content_type = STATIC_FILES.get(name)
        if not content_type:
            raise NotFound("unknown static asset '{}'".format(name))
        try:
            body = (WEB_DIR / name).read_bytes()
        except OSError:
            raise NotFound("static asset '{}' is missing".format(name))
        response = Response(body=body, content_type=content_type)
        # A local tool is edited often; never let the browser reuse stale JS or CSS.
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.get("/api/health", "Health, storage counts, provider availability")
    def health(request: Request) -> Response:
        return Response.json(container.health())

    @router.get("/api/providers", "Provider availability, quotas and recent runs")
    def providers(request: Request) -> Response:
        return Response.json(
            {
                "providers": container.provider_payloads(),
                "cache": container.repos.http_cache.stats(),
                "notes": [
                    "Every provider call goes through one cached fetch layer that enforces "
                    "rate limits and checks robots.txt before crawling.",
                    "Missing keys produce an 'unavailable' provider, never a failed request.",
                ],
            }
        )

    # -- assets -------------------------------------------------------------
    @router.get("/api/assets", "List or search stored assets")
    def assets(request: Request) -> Response:
        kind = request.query_one("kind")
        if kind and kind not in ASSET_KINDS:
            raise BadRequest("kind must be one of {}".format(", ".join(ASSET_KINDS)))
        query = request.query_one("q")
        rows = container.repos.assets.list(
            kind=kind, query=query, limit=_limit(request, 100, 500)
        )
        quotes = container.repos.prices.quotes_for([row["id"] for row in rows])
        return Response.json(
            {
                "count": len(rows),
                "assets": [asset_payload(row, quotes.get(row["id"])) for row in rows],
            }
        )

    @router.get("/api/assets/{symbol}", "Asset detail with indicators and latest analysis")
    def asset_detail(request: Request, symbol: str) -> Response:
        asset = _resolve_or_404(container, symbol)
        quote = container.repos.prices.quote(int(asset["id"]))
        bars = container.repos.prices.bars(int(asset["id"]), limit=260)
        indicators = ta.compute(bars).to_dict() if bars else None
        analysis = container.repos.analyses.latest_for_asset(int(asset["id"]))
        news_summary = container.repos.news.sentiment_summary(
            asset_id=int(asset["id"]),
            since_ts=int(datetime.now(timezone.utc).timestamp()) - 30 * 86400,
        )
        filings = container.repos.filings.for_asset(int(asset["id"]), limit=5)
        watchlisted = any(
            item["asset_id"] == asset["id"] for item in container.repos.watchlist.list()
        )
        return Response.json(
            {
                "asset": asset_payload(asset, quote),
                "indicators": indicators,
                "analysis": analysis_payload(analysis) if analysis else None,
                "news": news_summary,
                "filings": [filing_payload(row) for row in filings],
                "watchlisted": watchlisted,
                "history_bars": len(bars),
                "disclaimer": DISCLAIMER,
            }
        )

    @router.get("/api/assets/{symbol}/prices", "Daily OHLCV history")
    def asset_prices(request: Request, symbol: str) -> Response:
        asset = _resolve_or_404(container, symbol)
        limit = _limit(request, 250, 2000)
        bars = container.repos.prices.bars(int(asset["id"]), limit=limit)
        return Response.json(
            {
                "symbol": asset["symbol"],
                "granularity": "1d",
                "count": len(bars),
                "bars": [bar_payload(bar) for bar in bars],
            }
        )

    @router.get("/api/assets/{symbol}/news", "Stored headlines for an asset")
    def asset_news(request: Request, symbol: str) -> Response:
        asset = _resolve_or_404(container, symbol)
        rows = container.repos.news.list(limit=_limit(request, 30, 200), asset_id=int(asset["id"]))
        return Response.json({"symbol": asset["symbol"], "news": [news_payload(r) for r in rows]})

    @router.get("/api/assets/{symbol}/analysis", "Latest stored analysis")
    def asset_analysis(request: Request, symbol: str) -> Response:
        asset = _resolve_or_404(container, symbol)
        row = container.repos.analyses.latest_for_asset(int(asset["id"]))
        if not row:
            raise NotFound(
                "no analysis stored for {}".format(asset["symbol"]),
                details={
                    "hint": "POST /api/assets/{}/analyze".format(asset["symbol"]),
                },
            )
        return Response.json(
            {"asset": asset_payload(asset), "analysis": analysis_payload(row), "disclaimer": DISCLAIMER}
        )

    @router.post("/api/assets/{symbol}/analyze", "Run a research analysis on demand")
    def asset_analyze(request: Request, symbol: str) -> Response:
        body = request.json()
        include_ai = bool(body.get("include_ai", True))
        refresh = bool(body.get("refresh", False))
        _resolve_or_404(container, symbol)
        try:
            result = container.research.analyze(symbol, include_ai=include_ai, refresh=refresh)
        except AssetNotFound:
            raise NotFound("asset '{}' is not stored".format(symbol))
        payload = analysis_payload(result["analysis"] or {})
        return Response.json(
            {
                "asset": asset_payload(result["asset"]),
                "analysis": payload,
                "refresh": result.get("refresh"),
                "disclaimer": DISCLAIMER,
            },
            status=201,
        )

    @router.get("/api/analyses", "Recent analyses")
    def analyses(request: Request) -> Response:
        rows = container.repos.analyses.recent(limit=_limit(request, 20, 200))
        return Response.json(
            {
                "count": len(rows),
                "analyses": [analysis_payload(row, include_facts=False) for row in rows],
            }
        )

    # -- news ---------------------------------------------------------------
    @router.get("/api/news", "Stored headlines, optionally for one asset")
    def news(request: Request) -> Response:
        symbol = request.query_one("symbol")
        asset_id = None
        if symbol:
            asset_id = int(_resolve_or_404(container, symbol)["id"])
        rows = container.repos.news.list(
            limit=_limit(request, 40, 300),
            asset_id=asset_id,
            category=request.query_one("category"),
        )
        return Response.json(
            {
                "count": len(rows),
                "news": [news_payload(row) for row in rows],
                "sentiment_method": "lexicon-v1",
            }
        )

    # -- scanner ------------------------------------------------------------
    @router.get("/api/opportunities", "Stored scanner signals")
    def opportunities(request: Request) -> Response:
        signal_type = request.query_one("type")
        if signal_type and signal_type not in SIGNAL_TYPES:
            raise BadRequest("type must be one of {}".format(", ".join(SIGNAL_TYPES)))
        severity = request.query_one("severity")
        if severity and severity not in SEVERITIES:
            raise BadRequest("severity must be one of {}".format(", ".join(SEVERITIES)))
        since = request.query_one("since")
        if since is None:
            since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = container.repos.scans.opportunities(
            limit=_limit(request, 50, 500),
            since_iso=since,
            signal_type=signal_type,
            severity=severity,
        )
        return Response.json(
            {
                "count": len(rows),
                "since": since,
                "signals": [opportunity_payload(row) for row in rows],
            }
        )

    @router.get("/api/journal", "Signal journal with 5/20/60-day outcomes (derived)")
    def journal(request: Request) -> Response:
        # The journal is a materialized view of stored signals; syncing only
        # writes derived rows and never changes a source signal or a price bar.
        return Response.json(container.journal.sync())

    @router.post("/api/scan", "Run the opportunity scanner")
    def scan(request: Request) -> Response:
        body = request.json()
        thresholds = ScannerThresholds.from_dict(body.get("thresholds") or body)
        kinds = body.get("kinds")
        if kinds is not None:
            if not isinstance(kinds, list) or any(k not in ASSET_KINDS for k in kinds):
                raise BadRequest("kinds must be a list of {}".format(", ".join(ASSET_KINDS)))
        report = container.scanner.scan(
            thresholds=thresholds,
            kinds=kinds,
            only_watchlist=bool(body.get("only_watchlist", False)),
            limit=int(body.get("limit", 500)),
        )
        return Response.json(report.to_dict())

    @router.get("/api/scans", "Recent scanner runs")
    def scans(request: Request) -> Response:
        return Response.json({"runs": container.repos.scans.runs(limit=_limit(request, 10, 50))})

    # -- watchlist ----------------------------------------------------------
    @router.get("/api/watchlist", "Watchlist with latest quotes")
    def watchlist(request: Request) -> Response:
        rows = container.repos.watchlist.list()
        return Response.json(
            {
                "count": len(rows),
                "items": [
                    {
                        "asset_id": row["asset_id"],
                        "symbol": row["symbol"],
                        "name": row["name"],
                        "kind": row["kind"],
                        "note": row["note"],
                        "added_at": row["created_at"],
                        "quote": {
                            "price": row.get("price"),
                            "change_pct": row.get("change_pct"),
                            "observed_at": row.get("source_ts"),
                            "fetched_at": row.get("fetched_at"),
                        },
                    }
                    for row in rows
                ],
            }
        )

    @router.post("/api/watchlist", "Add an asset to the watchlist")
    def watchlist_add(request: Request) -> Response:
        body = request.json()
        symbol = str(body.get("symbol") or "").strip()
        if not symbol:
            raise BadRequest("body must include 'symbol'")
        asset = _resolve_or_404(container, symbol)
        created = container.repos.watchlist.add(int(asset["id"]), body.get("note"))
        return Response.json(
            {"added": created, "asset": asset_payload(asset)}, status=201 if created else 200
        )

    @router.delete("/api/watchlist/{symbol}", "Remove an asset from the watchlist")
    def watchlist_remove(request: Request, symbol: str) -> Response:
        asset = _resolve_or_404(container, symbol)
        removed = container.repos.watchlist.remove(int(asset["id"]))
        return Response.json({"removed": removed, "symbol": asset["symbol"]})

    # -- alerts -------------------------------------------------------------
    @router.get("/api/alerts", "Alert rules and recent events")
    def alerts(request: Request) -> Response:
        return Response.json(
            {
                "rules": container.repos.alerts.rules(),
                "events": container.repos.alerts.events(limit=_limit(request, 30, 200)),
                "note": "Alerts are local records only; nothing is sent to a third party.",
            }
        )

    @router.post("/api/alerts", "Create an alert rule for a signal type")
    def alert_add(request: Request) -> Response:
        body = request.json()
        signal_type = str(body.get("signal_type") or "")
        if signal_type not in SIGNAL_TYPES:
            raise BadRequest("signal_type must be one of {}".format(", ".join(SIGNAL_TYPES)))
        min_severity = str(body.get("min_severity") or "medium")
        if min_severity not in SEVERITIES:
            raise BadRequest("min_severity must be one of {}".format(", ".join(SEVERITIES)))
        asset_id = None
        symbol = body.get("symbol")
        if symbol:
            asset_id = int(_resolve_or_404(container, str(symbol))["id"])
        rule_id = container.repos.alerts.upsert_rule(asset_id, signal_type, min_severity)
        return Response.json({"id": rule_id, "signal_type": signal_type}, status=201)

    @router.delete("/api/alerts/{rule_id}", "Delete an alert rule")
    def alert_delete(request: Request, rule_id: str) -> Response:
        try:
            parsed = int(rule_id)
        except ValueError:
            raise BadRequest("rule_id must be an integer")
        return Response.json({"removed": container.repos.alerts.delete_rule(parsed)})

    # -- ingestion ----------------------------------------------------------
    @router.post("/api/sync", "Collect fresh data from all available providers")
    def sync(request: Request) -> Response:
        body = request.json()
        summary = container.ingest.collect_all(
            crypto=bool(body.get("crypto", True)),
            news=bool(body.get("news", True)),
            equities=bool(body.get("equities", True)),
            reddit=bool(body.get("reddit", True)),
            include_history=bool(body.get("include_history", True)),
        )
        return Response.json(summary.to_dict())

    @router.get("/api/sync/status", "Recent provider runs and latest scan")
    def sync_status(request: Request) -> Response:
        return Response.json(
            {
                "runs": container.repos.providers.recent(limit=_limit(request, 20, 100)),
                "latest_scan": container.repos.scans.latest_run(),
                "cache": container.repos.http_cache.stats(),
            }
        )

    # -- local automation ----------------------------------------------------
    @router.get("/api/automation", "Daily briefing schedule and recent briefings")
    def automation_status(request: Request) -> Response:
        return Response.json(container.automation.status())

    @router.post("/api/automation", "Enable or configure the daily briefing")
    def automation_configure(request: Request) -> Response:
        body = request.json()
        if "enabled" not in body and "interval_minutes" not in body:
            raise BadRequest("body must include 'enabled' or 'interval_minutes'")
        try:
            status = container.automation.configure(
                enabled=bool(body["enabled"]) if "enabled" in body else None,
                interval_minutes=(
                    int(body["interval_minutes"]) if body.get("interval_minutes") is not None else None
                ),
            )
        except (TypeError, ValueError) as exc:
            raise BadRequest(str(exc))
        return Response.json(status)

    @router.post("/api/automation/run", "Run one briefing tick now")
    def automation_run(request: Request) -> Response:
        result = container.automation.tick(force=True)
        return Response.json(result)

    @router.get("/api/briefings", "Dated briefing history")
    def briefings(request: Request) -> Response:
        rows = container.repos.automation.briefings(limit=_limit(request, 10, 50))
        return Response.json({"count": len(rows), "briefings": rows})

    @router.get("/api/briefings/{briefing_id}", "One dated briefing report")
    def briefing_detail(request: Request, briefing_id: str) -> Response:
        try:
            parsed = int(briefing_id)
        except ValueError:
            raise BadRequest("briefing_id must be an integer")
        row = container.repos.automation.briefing(parsed)
        if not row:
            raise NotFound("briefing {} not found".format(parsed))
        return Response.json({"briefing": row})

    # -- spider missions ----------------------------------------------------
    @router.get("/api/spider/status", "Browser driver, policy and active missions")
    def spider_status(request: Request) -> Response:
        driver = container.health()["spider"]["browser"]
        return Response.json(
            {
                "enabled": container.settings.spider_enabled,
                "browser": driver,
                "active_missions": container.spider.active(),
                "open_web": container.settings.spider_open_web,
                "allowed_domains": _spider_domains(container),
                "limits": {
                    "max_pages": container.settings.spider_max_pages,
                    "max_minutes": container.settings.spider_max_minutes,
                    "max_per_domain": container.settings.spider_max_per_domain,
                },
                "model": container.settings.spider_model,
                "policy": {
                    "no_trades": True,
                    "no_login": True,
                    "no_paywall_bypass": True,
                    "robots_txt": True,
                    "prompt_injection_flagged": True,
                },
            }
        )

    @router.get("/api/spider/playbooks", "Mission types and their evidence playbooks")
    def spider_playbooks(request: Request) -> Response:
        from marketpulse.spider.planner import KIND_LABELS, PLAYBOOKS

        return Response.json(
            {
                "playbooks": [
                    {"kind": kind, "label": KIND_LABELS[kind], **PLAYBOOKS[kind]}
                    for kind in MISSION_KINDS
                ]
            }
        )

    @router.post("/api/missions/plan", "Preview a mission plan without saving it")
    def mission_plan(request: Request) -> Response:
        body = request.json()
        goal = str(body.get("goal") or "").strip()
        if len(goal) < 4:
            raise BadRequest("goal must be at least 4 characters")
        kind = str(body.get("kind") or "early_entry")
        if kind not in MISSION_KINDS:
            raise BadRequest("kind must be one of {}".format(", ".join(MISSION_KINDS)))
        try:
            plan = container.spider.plan_preview(
                goal,
                kind=kind,
                symbols=body.get("symbols") or [],
                allow_web=bool(body.get("allow_web", False)),
                budget=body.get("budget") if isinstance(body.get("budget"), dict) else {},
            )
        except ValueError as exc:
            raise BadRequest(str(exc))
        return Response.json(
            {
                "plan": plan,
                "browser": container.health()["spider"]["browser"],
                "note": "A plan is a list of approved actions, not model-invented URLs.",
            }
        )

    @router.post("/api/missions", "Create and start a browser research mission")
    def mission_create(request: Request) -> Response:
        body = request.json()
        goal = str(body.get("goal") or "").strip()
        if len(goal) < 4:
            raise BadRequest("body must include a goal of at least 4 characters")
        if len(goal) > 1000:
            raise BadRequest("goal is too long (max 1000 characters)")
        kind = str(body.get("kind") or "early_entry")
        if kind not in MISSION_KINDS:
            raise BadRequest("kind must be one of {}".format(", ".join(MISSION_KINDS)))
        mode = str(body.get("mode") or "headed")
        if mode not in ("headed", "headless"):
            raise BadRequest("mode must be 'headed' or 'headless'")
        raw_symbols = body.get("symbols") or []
        if isinstance(raw_symbols, str):
            raw_symbols = [raw_symbols]
        if not isinstance(raw_symbols, list):
            raise BadRequest("symbols must be a list or a comma-separated string")
        symbols = [str(s).strip() for s in raw_symbols if str(s).strip()][:4]
        budget = body.get("budget") if isinstance(body.get("budget"), dict) else {}
        mission = container.spider.create(
            goal=goal,
            kind=kind,
            symbols=symbols,
            mode=mode,
            allow_web=bool(body.get("allow_web", False)),
            budget=budget,
            include_ai=bool(body.get("include_ai", True)),
        )
        return Response.json({"mission": _mission_detail(container, mission)}, status=201)

    @router.get("/api/missions", "Recent spider missions")
    def missions(request: Request) -> Response:
        rows = container.repos.missions.list(limit=_limit(request, 20, 100))
        return Response.json(
            {"count": len(rows), "missions": [_mission_summary(row) for row in rows]}
        )

    @router.get("/api/missions/{mission_id}", "One mission with steps, pages and findings")
    def mission_detail(request: Request, mission_id: str) -> Response:
        mission = _mission_or_404(container, mission_id)
        return Response.json({"mission": _mission_detail(container, mission)})

    @router.post("/api/missions/{mission_id}/cancel", "Ask a running mission to stop")
    def mission_cancel(request: Request, mission_id: str) -> Response:
        mission = _mission_or_404(container, mission_id)
        cancelled = container.spider.cancel(int(mission["id"]))
        return Response.json({"cancelled": cancelled, "mission": _mission_summary(container.repos.missions.get(int(mission["id"])) or mission)})

    @router.delete("/api/missions/{mission_id}", "Delete a mission and its evidence")
    def mission_delete(request: Request, mission_id: str) -> Response:
        mission = _mission_or_404(container, mission_id)
        if mission.get("status") in ("queued", "planning", "running"):
            raise BadRequest("cancel the mission before deleting it")
        removed = container.repos.missions.delete(int(mission["id"]))
        if removed:
            # The database cascade removes rows; screenshots and reports are files.
            shutil.rmtree(
                container.settings.missions_dir / str(int(mission["id"])),
                ignore_errors=True,
            )
        return Response.json({"removed": removed})

    @router.get("/api/missions/{mission_id}/report.md", "Mission report as Markdown")
    def mission_report_markdown(request: Request, mission_id: str) -> Response:
        from marketpulse.spider.report import report_markdown

        mission = _mission_or_404(container, mission_id)
        report = mission.get("report") or {}
        if not report:
            raise NotFound("mission has no report yet")
        return Response.text(report_markdown(report), content_type="text/markdown; charset=utf-8")

    @router.get("/media/{mission_id}/{filename}", "Mission page screenshots")
    def mission_media(request: Request, mission_id: str, filename: str) -> Response:
        try:
            clean_id = int(mission_id)
        except ValueError:
            raise BadRequest("mission_id must be an integer")
        if "/" in filename or "\\" in filename or not filename.lower().endswith(".png"):
            raise NotFound("only PNG screenshots are served")
        path = container.settings.missions_dir / str(clean_id) / filename
        try:
            body = path.read_bytes()
        except OSError:
            raise NotFound("screenshot not found")
        response = Response(body=body, content_type="image/png")
        response.headers["Cache-Control"] = "private, max-age=300"
        return response

    from marketpulse.api.research_routes import register as register_research
    from marketpulse.api.trading_routes import register as register_trading

    register_research(router, container)
    register_trading(router, container)
    return router


def _spider_domains(container: Any):
    from marketpulse.spider.policies import UrlPolicy

    return sorted(UrlPolicy(container.settings).allowed)


def _mission_or_404(container: Any, mission_id: str) -> Dict[str, Any]:
    try:
        parsed = int(mission_id)
    except ValueError:
        raise BadRequest("mission_id must be an integer")
    mission = container.repos.missions.get(parsed)
    if not mission:
        raise NotFound("mission {} not found".format(parsed))
    return mission


def _mission_summary(mission: Dict[str, Any]) -> Dict[str, Any]:
    report = mission.get("report") or {}
    return {
        "id": mission.get("id"),
        "goal": mission.get("goal"),
        "kind": mission.get("kind"),
        "symbols": mission.get("symbols") or [],
        "status": mission.get("status"),
        "mode": mission.get("mode"),
        "progress": mission.get("progress"),
        "message": mission.get("message"),
        "error": mission.get("error"),
        "created_at": mission.get("created_at"),
        "started_at": mission.get("started_at"),
        "finished_at": mission.get("finished_at"),
        "stance": report.get("stance"),
        "findings": len(report.get("findings") or []),
    }


def _mission_detail(container: Any, mission: Dict[str, Any]) -> Dict[str, Any]:
    mission_id = int(mission["id"])
    findings = container.repos.missions.findings(mission_id)
    pages = container.repos.missions.pages(mission_id, limit=100, include_text=True)
    for page in pages:
        text = page.pop("text", "") or ""
        page["excerpt"] = text[:600]
        page["chars"] = len(text)
        page["reading"] = reading_payload(page.get("id"), text, findings)
    report = mission.get("report") or {}
    from marketpulse.spider.answer import ANSWER_VERSION
    from marketpulse.spider.report import answer_from_report

    if report and (report.get("answer") or {}).get("version") != ANSWER_VERSION:
        # Answers are a deterministic projection of stored findings and pages.
        # Rebuild old or versionless answer blocks at read time without rewriting
        # the stored mission row.
        report = dict(report)
        report["answer"] = answer_from_report(report)
    detail = _mission_summary(mission)
    detail.update(
        {
            "budget": mission.get("budget") or {},
            "plan": mission.get("plan") or {},
            "model": mission.get("model"),
            "report": report,
            "steps": container.repos.missions.steps(mission_id),
            "events": container.repos.missions.events(mission_id, limit=200),
            "findings": findings,
            "pages": pages,
        }
    )
    return detail
