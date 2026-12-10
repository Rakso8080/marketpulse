"""Command line interface.

    python -m marketpulse init
    python -m marketpulse sync
    python -m marketpulse scan
    python -m marketpulse analyze bitcoin
    python -m marketpulse automation --status
    python -m marketpulse automation --enable --interval-minutes 1440
    python -m marketpulse serve
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Sequence

from marketpulse import __version__
from marketpulse.api.container import AppContainer, build_container
from marketpulse.config import ScannerThresholds
from marketpulse.domain import ASSET_KINDS
from marketpulse.services import AssetNotFound


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, default=str))


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return "{:,.{d}f}".format(value, d=digits)
    return str(value)


# -- commands ---------------------------------------------------------------
def cmd_init(container: AppContainer, args: argparse.Namespace) -> int:
    health = container.health()
    print("MarketPulse {} — database initialised".format(__version__))
    print("  path:   {}".format(health["database"]["path"]))
    print("  schema: v{}".format(health["database"]["schema_version"]))
    print("  tables: {}".format(", ".join("{}={}".format(k, v) for k, v in health["database"]["counts"].items())))
    print("\nNext: `python -m marketpulse sync` to collect data, then `serve`.")
    return 0


def cmd_serve(container: AppContainer, args: argparse.Namespace) -> int:
    from marketpulse.api.devserver import serve

    serve(container, host=args.host or container.settings.host, port=args.port or container.settings.port)
    return 0


def cmd_sync(container: AppContainer, args: argparse.Namespace) -> int:
    summary = container.ingest.collect_all(
        crypto=not args.no_crypto,
        news=not args.no_news,
        equities=not args.no_equities,
        reddit=not args.no_reddit,
        include_history=not args.no_history,
    )
    if args.json:
        _print_json(summary.to_dict())
    else:
        print("Provider sync")
        for outcome in summary.outcomes:
            print(
                "  {provider:14s} {status:9s} {items:>4} items  "
                "{requests:>2} req / {cache_hits} cached".format(
                    provider=outcome.provider,
                    status=outcome.status,
                    items=outcome.items,
                    requests=outcome.requests,
                    cache_hits=outcome.cache_hits,
                )
            )
            if outcome.message:
                print("      {}".format(outcome.message))
            if outcome.error:
                print("      error: {}".format(outcome.error))
        counts = container.db.table_counts()
        print(
            "\nStored: {assets} assets, {quotes} quotes, {bars} bars, {news} news, "
            "{filings} filings, {analyses} analyses".format(
                assets=counts["assets"],
                quotes=counts["quotes"],
                bars=counts["price_bars"],
                news=counts["news_items"],
                filings=counts["filings"],
                analyses=counts["analyses"],
            )
        )
    return 0 if summary.ok else 3


def cmd_scan(container: AppContainer, args: argparse.Namespace) -> int:
    overrides: Dict[str, Any] = {}
    if args.volume_z is not None:
        overrides["volume_zscore"] = args.volume_z
    if args.price_move is not None:
        overrides["price_move_pct"] = args.price_move
    if args.sentiment is not None:
        overrides["sentiment_extreme"] = args.sentiment
    if args.news_burst is not None:
        overrides["news_burst_count"] = args.news_burst
    if args.min_bars is not None:
        overrides["min_history_bars"] = args.min_bars
    thresholds = ScannerThresholds.from_dict(overrides)
    kinds = tuple(args.kind) if args.kind else thresholds.kinds
    report = container.scanner.scan(
        thresholds=thresholds, kinds=kinds, only_watchlist=args.watchlist, limit=args.limit
    )
    if args.json:
        _print_json(report.to_dict())
        return 0
    print(
        "Scan #{} — {} assets, {} signals, {} insufficient, {}ms".format(
            report.run_id, report.assets_scanned, len(report.signals), len(report.insufficient), report.duration_ms
        )
    )
    if not report.signals:
        print("  No rule fired. Loosen thresholds or collect more history.")
    for signal in report.signals:
        print("  [{:6s}] {:<12s} {:<22s} {}".format(signal.severity, signal.symbol, signal.signal_type, signal.headline))
        for fact in signal.facts[:3]:
            print("           · {} = {}".format(fact.label, _fmt(fact.value)))
    if report.insufficient:
        print("\n  insufficient data: {}".format(", ".join(report.insufficient[:8])))
    return 0


def cmd_journal(container: AppContainer, args: argparse.Namespace) -> int:
    report = container.journal.sync()
    if args.json:
        _print_json(report)
        return 0
    summary = report["summary"]
    duplicates = summary["occurrences"] - summary["signals"]
    print(
        "Signal journal — {} unique signals ({} directional, {} observations)".format(
            summary["signals"], summary["directional"], summary["neutral"]
        )
    )
    print(
        "  {} stored scanner hits and {} Sniper signals; {} duplicates merged".format(
            summary["scanner_rows"], summary["sniper_rows"], duplicates
        )
    )
    print("  Price data through: {}".format(report.get("data_through") or "—"))
    for horizon in report["horizons"]:
        if horizon["measured"]:
            print(
                "  {:>2}d: {:>5.1f}% hit, {:+.2f}% average ({} measured, {} pending)".format(
                    horizon["days"],
                    horizon["hit_rate"],
                    horizon["avg_return_pct"],
                    horizon["measured"],
                    horizon["pending"],
                )
            )
        else:
            print(
                "  {:>2}d: not measurable yet ({} pending)".format(
                    horizon["days"], horizon["pending"]
                )
            )
    if report["skipped"]:
        print("\n  skipped: {}".format(", ".join(report["skipped"][:5])))
    return 0


def cmd_analyze(container: AppContainer, args: argparse.Namespace) -> int:
    try:
        result = container.research.analyze(args.asset, include_ai=not args.no_ai, refresh=args.refresh)
    except AssetNotFound:
        print(
            "No stored asset matches '{}'. Run `python -m marketpulse sync` first, "
            "or use a symbol that exists in the database.".format(args.asset),
            file=sys.stderr,
        )
        return 2
    analysis = result["analysis"] or {}
    if args.json:
        _print_json(result)
        return 0
    asset = result["asset"]
    print("{} ({}) — {}".format(asset["symbol"], asset["kind"], asset["name"]))
    print(
        "Verdict: {}   confidence: {}   status: {}   data as of: {}".format(
            str(analysis.get("verdict", "")).upper(),
            analysis.get("confidence"),
            analysis.get("status"),
            analysis.get("data_as_of"),
        )
    )
    print("\nVERIFIED FACTS (computed, reproducible)")
    for fact in analysis.get("facts") or []:
        unit = " {}".format(fact["unit"]) if fact.get("unit") else ""
        print("  {:<34s} {}{}".format(fact["key"], _fmt(fact.get("value")), unit))
    interpretation = analysis.get("interpretation")
    print("\nAI INTERPRETATION (generated, unverified prose)")
    if interpretation:
        print("  model: {}   prompt: {}".format(interpretation.get("model"), interpretation.get("prompt_version")))
        for line in interpretation.get("text", "").splitlines():
            print("  " + line)
        for caveat in interpretation.get("caveats") or []:
            print("  ! {}".format(caveat))
    else:
        print("  unavailable — facts above stand on their own.")
    for note in analysis.get("notes") or []:
        print("  note: {}".format(note))
    print("\n{}".format(result["disclaimer"]))
    return 0


def cmd_providers(container: AppContainer, args: argparse.Namespace) -> int:
    payloads = container.provider_payloads()
    if args.json:
        _print_json({"providers": payloads, "cache": container.repos.http_cache.stats()})
        return 0
    for provider in payloads:
        state = "available" if provider["available"] else "UNAVAILABLE"
        print("{} — {} ({})".format(provider["name"], state, provider["slug"]))
        if provider.get("unavailable_reason"):
            print("  reason: {}".format(provider["unavailable_reason"]))
        quota = provider.get("quota") or {}
        if quota:
            budget = quota.get("daily_budget")
            print(
                "  quota: {}/{} per {}s{}".format(
                    quota.get("window_used"),
                    quota.get("window_limit"),
                    quota.get("window_seconds"),
                    " · daily {}/{}".format(quota.get("daily_used"), budget) if budget else "",
                )
            )
        for limit in provider.get("limits") or []:
            print("  · {}".format(limit))
        print()
    print("HTTP cache: {entries} entries, {bytes} bytes".format(**container.repos.http_cache.stats()))
    return 0


def cmd_news(container: AppContainer, args: argparse.Namespace) -> int:
    asset_id = None
    if args.symbol:
        asset = container.repos.assets.resolve(args.symbol)
        if not asset:
            print("No stored asset matches '{}'".format(args.symbol), file=sys.stderr)
            return 2
        asset_id = int(asset["id"])
    rows = container.repos.news.list(limit=args.limit, asset_id=asset_id)
    if args.json:
        _print_json({"count": len(rows), "news": rows})
        return 0
    for row in rows:
        score = row.get("sentiment")
        print(
            "[{:>6}] {:>5} {:>6.2f}  {}".format(
                (row.get("published_ts") or 0),
                row.get("source") or "?",
                score if score is not None else 0.0,
                row.get("title") or "",
            )
        )
        print("           {}".format(row.get("url")))
    print("\n{} items".format(len(rows)))
    return 0


def cmd_automation(container: AppContainer, args: argparse.Namespace) -> int:
    changed = bool(args.enable or args.disable or args.interval_minutes is not None)
    if args.enable and args.disable:
        print("Choose --enable or --disable, not both.", file=sys.stderr)
        return 2
    if changed:
        try:
            container.automation.configure(
                enabled=True if args.enable else False if args.disable else None,
                interval_minutes=args.interval_minutes,
            )
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2

    result = None
    if args.run_now:
        result = container.automation.tick(force=True)
    status = container.automation.status()
    if args.json:
        _print_json({"status": status, "run": result})
        return 0 if (result is None or result.get("status") not in {"failed", "busy"}) else 3

    print("Daily briefing automation")
    print(
        "  state:    {}{}".format(
            "enabled" if status["enabled"] else "disabled",
            " · every {} min".format(status["interval_minutes"]) if status["enabled"] else "",
        )
    )
    print("  scheduler: {}".format("running" if status["scheduler_running"] else "not started (serve starts it)"))
    print("  next:     {}".format(status.get("next_run_at") or "—"))
    print(
        "  last:     {} · {} · {}".format(
            status.get("last_result") or "—",
            status.get("last_run_at") or "—",
            status.get("last_message") or "",
        )
    )
    if result is not None:
        print("\nTick: {} — {}".format(result.get("status"), result.get("message") or ""))
    latest = status.get("latest_briefing")
    if latest:
        print("\nLatest briefing: {} · {} · {}".format(latest["briefing_date"], latest["status"], latest.get("generated_at") or ""))
        for line in latest.get("summary") or []:
            print("  - {}".format(line))
        for source in latest.get("sources") or []:
            print("  source: {}".format(source.get("url") or source.get("title") or source))
    return 0 if (result is None or result.get("status") not in {"failed", "busy"}) else 3


def cmd_stats(container: AppContainer, args: argparse.Namespace) -> int:
    health = container.health()
    if args.json:
        _print_json(health)
        return 0
    print("MarketPulse {} on Python {}".format(health["version"], health["python"]))
    print("  db:    {} (v{})".format(health["database"]["path"], health["database"]["schema_version"]))
    print("  size:  {} bytes".format(health["database"]["size_bytes"]))
    for name, count in health["database"]["counts"].items():
        print("    {:<16s} {}".format(name, count))
    print("  cache: {} entries, {} bytes".format(**health["cache"]))
    print("  ai:    {}".format(health["ollama"]["reason"] or "{} via {}".format(health["ollama"]["model"], health["ollama"]["base_url"])))
    for provider in health["providers"]:
        print("    {:<14s} {}".format(provider["slug"], "on" if provider["available"] else "off — {}".format(provider["reason"])))
    return 0


def cmd_mission(container: AppContainer, args: argparse.Namespace) -> int:
    if args.check:
        driver = container.health()["spider"]["browser"]
        print("Browser driver: {}".format("ready" if driver["available"] else "NOT READY"))
        print("  chrome: {}".format(driver.get("chrome") or "not found"))
        print("  node:   {}".format(driver.get("node") or "not found"))
        print("  profile: {}".format(driver.get("profile")))
        for problem in driver.get("problems") or []:
            print("  problem: {}".format(problem))
        print("Local model: {}".format(container.ollama.status().to_dict()))
        return 0 if driver["available"] else 3

    if args.list:
        rows = container.repos.missions.list(limit=args.limit)
        for row in rows:
            print(
                "#{:<3d} {:<11s} {:<14s} {:>3d}%  {}".format(
                    int(row["id"]), row["status"], row.get("kind") or "", int(row.get("progress") or 0), row["goal"][:70]
                )
            )
        print("\n{} mission(s)".format(len(rows)))
        return 0

    if args.show:
        mission = container.repos.missions.get(int(args.show))
        if not mission:
            print("No mission #{}".format(args.show), file=sys.stderr)
            return 2
        print("#{} {} — {}".format(mission["id"], mission["status"], mission["goal"]))
        print("  symbols: {}".format(", ".join(mission.get("symbols") or []) or "—"))
        print("  message: {}".format(mission.get("message") or ""))
        for step in container.repos.missions.steps(int(mission["id"])):
            print("  [{:<8s}] {:<14s} {}".format(step["status"], step["action"], step.get("target") or ""))
        findings = container.repos.missions.findings(int(mission["id"]))
        print("\n{} findings".format(len(findings)))
        for finding in findings[:20]:
            print("  · {} — {} ({})".format(finding.get("claim"), finding.get("value") or "", finding.get("source_domain") or ""))
        report = mission.get("report") or {}
        if report:
            print("\nStance: {}  confidence: {}".format(report.get("stance"), report.get("confidence")))
            for line in report.get("summary") or []:
                print("  - {}".format(line))
            print("  markdown: {}/report.md".format(container.settings.missions_dir / str(mission["id"])))
        return 0

    if args.cancel:
        print("cancelled" if container.spider.cancel(int(args.cancel)) else "nothing to cancel")
        return 0

    if not args.goal:
        print("Provide --goal, or use --list/--show/--cancel/--check.", file=sys.stderr)
        return 2
    mission = container.spider.create(
        goal=args.goal,
        kind=args.kind,
        symbols=[s for s in (args.symbols or "").split(",") if s.strip()],
        mode="headless" if args.headless else "headed",
        allow_web=args.open_web,
        budget={"max_pages": args.max_pages} if args.max_pages else {},
        include_ai=not args.no_ai,
        start=False,
    )
    if args.plan_only:
        _print_json(mission.get("plan") or {})
        return 0
    print("Mission #{} — browsing. A Chrome window will open.".format(mission["id"]))
    result = container.spider.run_sync(int(mission["id"]))
    report = (result or {}).get("report") or {}
    print("\nStatus: {}".format(result.get("status")))
    print("Stance: {}  confidence: {}".format(report.get("stance"), report.get("confidence")))
    for line in report.get("summary") or []:
        print("  - {}".format(line))
    print("\nReport: {}/report.md".format(container.settings.missions_dir / str(mission["id"])))
    return 0 if result.get("status") == "completed" else 3


# -- parser -----------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="marketpulse",
        description="MarketPulse — local, evidence-first market research engine.",
    )
    parser.add_argument("--version", action="version", version="MarketPulse " + __version__)
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="create/upgrade the SQLite database and exit")
    init.set_defaults(func=cmd_init)

    serve = sub.add_parser("serve", help="run the HTTP API (stdlib server, no install needed)")
    serve.add_argument("--host", default=None)
    serve.add_argument("--port", type=int, default=None)
    serve.set_defaults(func=cmd_serve)

    sync = sub.add_parser("sync", help="collect data from every available provider")
    sync.add_argument("--no-crypto", action="store_true")
    sync.add_argument("--no-news", action="store_true")
    sync.add_argument("--no-equities", action="store_true")
    sync.add_argument("--no-reddit", action="store_true")
    sync.add_argument("--no-history", action="store_true", help="skip per-asset price history")
    sync.add_argument("--json", action="store_true")
    sync.set_defaults(func=cmd_sync)

    scan = sub.add_parser("scan", help="run the opportunity scanner over stored data")
    scan.add_argument("--volume-z", type=float, help="volume z-score threshold")
    scan.add_argument("--price-move", type=float, help="abs % move threshold over the window")
    scan.add_argument("--sentiment", type=float, help="abs sentiment threshold (-1..1)")
    scan.add_argument("--news-burst", type=int, help="headline count threshold")
    scan.add_argument("--min-bars", type=int, help="minimum daily bars per asset")
    scan.add_argument("--kind", action="append", choices=list(ASSET_KINDS), help="asset kind (repeatable)")
    scan.add_argument("--watchlist", action="store_true", help="scan only watchlisted assets")
    scan.add_argument("--limit", type=int, default=500)
    scan.add_argument("--json", action="store_true")
    scan.set_defaults(func=cmd_scan)

    journal = sub.add_parser(
        "journal", help="measure stored signals 5, 20 and 60 days later"
    )
    journal.add_argument("--json", action="store_true")
    journal.set_defaults(func=cmd_journal)

    analyze = sub.add_parser("analyze", help="research one asset (facts + optional AI text)")
    analyze.add_argument("asset", help="symbol, CoinGecko id, or CIK")
    analyze.add_argument("--no-ai", action="store_true", help="skip local LLM interpretation")
    analyze.add_argument("--refresh", action="store_true", help="collect fresh data first")
    analyze.add_argument("--json", action="store_true")
    analyze.set_defaults(func=cmd_analyze)

    providers = sub.add_parser("providers", help="show provider availability and quotas")
    providers.add_argument("--json", action="store_true")
    providers.set_defaults(func=cmd_providers)

    news = sub.add_parser("news", help="list stored headlines")
    news.add_argument("--limit", type=int, default=20)
    news.add_argument("--symbol", default=None)
    news.add_argument("--json", action="store_true")
    news.set_defaults(func=cmd_news)

    stats = sub.add_parser("stats", help="database and provider status")
    stats.add_argument("--json", action="store_true")
    stats.set_defaults(func=cmd_stats)

    automation = sub.add_parser("automation", help="configure and inspect the daily briefing scheduler")
    automation.add_argument("--enable", action="store_true", help="enable scheduled briefings")
    automation.add_argument("--disable", action="store_true", help="disable scheduled briefings")
    automation.add_argument(
        "--interval-minutes",
        type=int,
        default=None,
        help="cadence in minutes (default 1440 = daily)",
    )
    automation.add_argument("--run-now", action="store_true", help="run one tick immediately")
    automation.add_argument("--json", action="store_true")
    automation.set_defaults(func=cmd_automation)

    mission = sub.add_parser("mission", help="run a browser research mission (spider)")
    mission.add_argument("--goal", default=None, help="what to research, e.g. 'Is NVDA an early entry?'")
    mission.add_argument(
        "--kind",
        default="early_entry",
        choices=["early_entry", "catalyst_scan", "technical_setup", "fundamental_check", "claim_check", "custom"],
    )
    mission.add_argument("--symbols", default="", help="comma-separated tickers, e.g. NVDA,AMD")
    mission.add_argument("--headless", action="store_true", help="hide the Chrome window")
    mission.add_argument("--open-web", action="store_true", help="allow domains outside the allowlist")
    mission.add_argument("--no-ai", action="store_true", help="skip local-model interpretation")
    mission.add_argument("--max-pages", type=int, default=None)
    mission.add_argument("--plan-only", action="store_true", help="print the plan and exit")
    mission.add_argument("--check", action="store_true", help="check Chrome/Playwright/model readiness")
    mission.add_argument("--list", action="store_true", help="list recent missions")
    mission.add_argument("--show", type=int, default=None, metavar="ID")
    mission.add_argument("--cancel", type=int, default=None, metavar="ID")
    mission.add_argument("--limit", type=int, default=20)
    mission.set_defaults(func=cmd_mission)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    container = build_container()
    try:
        return int(args.func(container, args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
