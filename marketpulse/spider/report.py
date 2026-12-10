"""Mission report construction and export.

The report is assembled from stored findings, verification counters and the
plan. It is deterministic apart from the optional, clearly-labelled AI block.
Markdown export lives here too, next to the fields it renders, so the runner
never needs to know the report format.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from marketpulse.analysis import DISCLAIMER
from marketpulse.db.repositories import Repositories
from marketpulse.domain import to_iso
from marketpulse.logging_setup import get_logger
from marketpulse.spider.answer import ANSWER_VERSION, answer_from_report
from marketpulse.spider.planner import MissionPlan
from marketpulse.spider.verify import freshness_of

log = get_logger("marketpulse.spider.report")


def write_artifacts(report: Dict[str, Any], target_dir: Path) -> None:
    """Write report.json and report.md; a filesystem error never fails a mission."""
    target_dir.mkdir(parents=True, exist_ok=True)
    try:
        (target_dir / "report.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
        )
        (target_dir / "report.md").write_text(report_markdown(report), encoding="utf-8")
    except OSError as exc:
        log.warning("could not write mission artifacts: %s", exc)


def build_report(
    repos: Repositories,
    mission: Dict[str, Any],
    plan: MissionPlan,
    verification: Dict[str, Any],
    *,
    ai: Optional[Dict[str, Any]] = None,
    model: Optional[str] = None,
    gaps: Optional[Sequence[str]] = None,
    started_at: Optional[str] = None,
) -> Dict[str, Any]:
    findings = repos.missions.findings(int(mission["id"]))
    facts = [
        f for f in findings
        if f.get("kind") == "fact"
        and str((f.get("evidence") or {}).get("group") or "") != "verification"
    ]
    verdicts = [
        f for f in findings
        if str((f.get("evidence") or {}).get("group") or "") == "verification"
    ]
    pages = repos.missions.pages(int(mission["id"]), limit=100, include_text=False)

    score = 0.0
    for finding in facts:
        try:
            score += float((finding.get("evidence") or {}).get("signal") or 0.0)
        except (TypeError, ValueError):
            continue
    score -= 0.5 * len(verification.get("conflicts") or [])

    if len(facts) < 3:
        stance = "insufficient"
    elif score >= 0.9:
        stance = "constructive"
    elif score <= -0.9:
        stance = "cautious"
    else:
        stance = "mixed"

    confidence = 0.25 + min(0.45, 0.07 * len(facts)) + min(0.15, 0.03 * verification.get("corroborated", 0))
    if verification.get("conflicts"):
        confidence -= 0.1
    quote_counts = verification.get("quotes") or {}
    # A fact whose quote could not be grounded should not lift the report as
    # much as a verified or computed fact.
    confidence -= min(
        0.2,
        0.02 * int(quote_counts.get("not_found") or 0)
        + 0.01 * int(quote_counts.get("unverified") or 0),
    )
    if len(facts) < 3:
        confidence = min(confidence, 0.35)
    confidence = round(max(0.1, min(0.85, confidence)), 2)

    groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for finding in facts:
        group = str((finding.get("evidence") or {}).get("group") or "other")
        groups[group].append(finding)

    now = datetime.now(timezone.utc)

    section_titles = {
        "filings": "SEC-filings og hendelser",
        "financials": "Rapporterte tall",
        "news": "Nyheter",
        "technical": "Pris- og volumfakta",
        "search": "\u00c5pne kilder",
        "other": "Andre bevis",
    }
    sections = []
    if verdicts:
        sections.append(
            {
                "id": "verification",
                "title": "Påstandskontroll",
                "items": [
                    {
                        "id": item["id"],
                        "claim": item["claim"],
                        "value": item.get("value"),
                        "quote": item.get("quote"),
                        "source_url": item.get("source_url"),
                        "source_title": item.get("source_title"),
                        "source_domain": item.get("source_domain"),
                        "published_at": item.get("published_at"),
                        "retrieved_at": item.get("retrieved_at"),
                        "confidence": item.get("confidence"),
                        "corroboration": item.get("corroboration"),
                        "symbol": item.get("symbol"),
                        "group": "verification",
                        "freshness": "fresh",
                        "age_days": None,
                        "verdict": (item.get("evidence") or {}).get("verdict"),
                        "claim_text": (item.get("evidence") or {}).get("claim_text"),
                        "source_page_id": (item.get("evidence") or {}).get("source_page_id"),
                        "source_kind": (item.get("evidence") or {}).get("source_kind"),
                        "verified_at": (item.get("evidence") or {}).get("checked_at"),
                        "independent_domains": (item.get("evidence") or {}).get("independent_domains") or [],
                        "evidence_urls": (item.get("evidence") or {}).get("evidence_urls") or [],
                        "checks": (item.get("evidence") or {}).get("checks") or [],
                        "reason": (item.get("evidence") or {}).get("reason"),
                        "unchecked_reason": (item.get("evidence") or {}).get("unchecked_reason"),
                    }
                    for item in verdicts
                ],
            }
        )
    for key in ("filings", "financials", "technical", "news", "search", "other"):
        items = groups.get(key) or []
        if not items:
            continue
        sections.append(
            {
                "id": key,
                "title": section_titles[key],
                "items": [
                    {
                        "id": item["id"],
                        "claim": item["claim"],
                        "value": item.get("value"),
                        "unit": item.get("unit"),
                        "quote": item.get("quote"),
                        "page_id": (item.get("evidence") or {}).get("page_id"),
                        "source_url": item.get("source_url"),
                        "source_title": item.get("source_title"),
                        "source_domain": item.get("source_domain"),
                        "published_at": item.get("published_at"),
                        "retrieved_at": item.get("retrieved_at"),
                        "confidence": item.get("confidence"),
                        "corroboration": item.get("corroboration"),
                        "symbol": item.get("symbol"),
                        "group": key,
                        "freshness": freshness_of(key, item.get("published_at"), now)[0],
                        "age_days": freshness_of(key, item.get("published_at"), now)[1],
                    }
                    for item in items
                ],
            }
        )

    gaps_list = list(dict.fromkeys(list(plan.warnings) + list(gaps or [])))
    if not facts:
        gaps_list.append("Fant ingen verifiserbare funn. Rapporten er ikke et grunnlag for en konklusjon.")
    if not pages:
        gaps_list.append("Ingen nettsider ble hentet med nettleseren i dette oppdraget.")
    stale_count = int((verification.get("freshness") or {}).get("stale") or 0)
    if stale_count:
        gaps_list.append(
            "{} funn er eldre enn ferskhetsgrensen for kategorien sin; de er merket som eldre bevis.".format(stale_count)
        )
    if quote_counts.get("not_found"):
        gaps_list.append(
            "{} funn hadde et sitat som ikke finnes i den lagrede sideteksten; de er degradert og kan ikke brukes som bevis.".format(
                quote_counts["not_found"]
            )
        )
    if quote_counts.get("unverified"):
        gaps_list.append(
            "{} funn kunne ikke sitatkontrolleres fordi kilden ikke ble lagret som en side med tekst.".format(
                quote_counts["unverified"]
            )
        )
    claim_counts = {
        verdict: sum(1 for item in verdicts if (item.get("evidence") or {}).get("verdict") == verdict)
        for verdict in ("corroborated", "contradicted", "unverifiable")
    }
    if verdicts and not claim_counts["corroborated"] and not claim_counts["contradicted"]:
        gaps_list.append(
            "Ingen påstander ble bekreftet eller motbevist; alle er merket uverifisert med årsak."
        )

    summary = _deterministic_summary(facts, verification, stance, gaps_list, verdicts=verdicts)
    report = {
        "mission_id": int(mission["id"]),
        "goal": mission.get("goal"),
        "kind": mission.get("kind"),
        "symbols": mission.get("symbols") or [],
        "generated_at": to_iso(),
        "started_at": started_at,
        "stance": stance,
        "confidence": confidence,
        "score": round(score, 3),
        "summary": summary,
        "sections": sections,
        "findings": findings,
        "verification": verification,
        "claim_verification": {
            "checked": len(verdicts),
            **claim_counts,
            "items": [
                {
                    "claim": (item.get("evidence") or {}).get("claim_text") or item.get("claim"),
                    "verdict": (item.get("evidence") or {}).get("verdict"),
                    "confidence": item.get("confidence"),
                    "quote": item.get("quote"),
                    "reason": (item.get("evidence") or {}).get("reason"),
                    "unchecked_reason": (item.get("evidence") or {}).get("unchecked_reason"),
                    "source_url": item.get("source_url"),
                    "source_page_id": (item.get("evidence") or {}).get("source_page_id"),
                    "independent_domains": (item.get("evidence") or {}).get("independent_domains") or [],
                    "evidence_urls": (item.get("evidence") or {}).get("evidence_urls") or [],
                }
                for item in verdicts
            ],
        },
        "pages": pages,
        "gaps": gaps_list,
        "sources": _sources(pages, facts, verdicts),
        "ai_interpretation": ai or None,
        "model": model if ai else None,
        "playbook": plan.playbook,
        "budget": plan.budget,
        "disclaimer": DISCLAIMER,
        "method": (
            "Findings are extracted deterministically from SEC documents, XBRL facts, "
            "RSS headlines and stored price bars. Confidence and corroboration are rule-based. "
            "The optional local model writes interpretation only; it is shown separately and "
            "never changes the evidence, score or confidence."
        ),
    }
    report["answer"] = answer_from_report(report)
    return report


def _deterministic_summary(
    facts: Sequence[Dict[str, Any]],
    verification: Dict[str, Any],
    stance: str,
    gaps: Sequence[str],
    verdicts: Sequence[Dict[str, Any]] = (),
) -> List[str]:
    bullets: List[str] = []
    bullets.append(
        "{} verifiserbare funn fra {} domener".format(
            len(facts), len({f.get("source_domain") for f in facts if f.get("source_domain")})
        )
    )
    if facts:
        strongest = sorted(
            facts,
            key=lambda f: (-(float(f.get("confidence") or 0)), str(f.get("claim"))),
        )[:3]
        for finding in strongest:
            value = finding.get("value")
            claim = str(finding.get("claim") or "")
            suffix = ""
            if value and str(value) not in claim:
                suffix = " — {}".format(value)
            bullets.append(claim + suffix)
    if verification.get("corroborated"):
        bullets.append(
            "{} funn er bekreftet av en uavhengig kilde".format(verification["corroborated"])
        )
    if verification.get("conflicts"):
        bullets.append(
            "{} motstridende tall er flagget; de er ikke slått sammen".format(len(verification["conflicts"]))
        )
    if verdicts:
        counts = {
            verdict: sum(1 for item in verdicts if (item.get("evidence") or {}).get("verdict") == verdict)
            for verdict in ("corroborated", "contradicted", "unverifiable")
        }
        bullets.append(
            "{} påstand(er) kontrollert: {} bekreftet, {} motsagt, {} uverifisert".format(
                len(verdicts), counts["corroborated"], counts["contradicted"], counts["unverifiable"]
            )
        )
    if stance == "insufficient":
        bullets.append("Bevisgrunnlaget er for tynt for en retning. Rapporten sier det eksplisitt.")
    if not facts and gaps:
        bullets.append("Manglende data: {}".format(gaps[0]))
    return bullets


def _sources(
    pages: Sequence[Dict[str, Any]],
    facts: Sequence[Dict[str, Any]],
    verdicts: Sequence[Dict[str, Any]] = (),
) -> List[Dict[str, Any]]:
    seen = {}
    for page in pages:
        if str(page.get("status") or "") in {"blocked", "robots_denied", "error"}:
            continue
        url = page.get("final_url") or page.get("url")
        if url and url not in seen:
            seen[url] = {
                "url": url,
                "title": page.get("title"),
                "domain": page.get("domain"),
                "published_at": page.get("published_at"),
                "fetched_at": page.get("fetched_at"),
                "screenshot": page.get("screenshot_path"),
            }
    for finding in list(facts) + list(verdicts):
        urls = [finding.get("source_url")]
        urls.extend((finding.get("evidence") or {}).get("evidence_urls") or [])
        for url in urls:
            if not url or url in seen:
                continue
            seen[url] = {
                "url": url,
                "title": finding.get("source_title"),
                "domain": finding.get("source_domain"),
                "published_at": finding.get("published_at"),
                "fetched_at": finding.get("retrieved_at"),
                "screenshot": None,
            }
    return list(seen.values())


def report_markdown(report: Dict[str, Any]) -> str:
    lines = [
        "# MarketPulse mission report",
        "",
        "**Goal:** {}".format(report.get("goal") or ""),
        "",
        "**Stance:** {}  |  **Confidence:** {:.0%}  |  **Generated:** {}".format(
            report.get("stance"), float(report.get("confidence") or 0), report.get("generated_at")
        ),
        "",
        "> {}".format(report.get("disclaimer") or DISCLAIMER),
        "",
    ]
    answer = report.get("answer") or {}
    if answer.get("version") != ANSWER_VERSION:
        answer = answer_from_report(report)
    if answer:
        lines.extend(["## Svar", "", answer.get("headline") or ""])
        for point in answer.get("points") or []:
            text = point.get("text") or ""
            if point.get("url"):
                lines.append("- {} ([kilde]({}))".format(text, point["url"]))
            else:
                lines.append("- {} ({})".format(text, point.get("source_note") or "ingen ekstern lenke"))
            if point.get("quote"):
                lines.append("  > {}".format(str(point["quote"]).replace("\n", " ")))
        local = answer.get("local_context") or []
        if local:
            lines.extend(["", "**Lokale data (ingen ekstern lenke):**"])
            for item in local:
                lines.append("- {} ({})".format(item.get("text") or "", item.get("source_note") or "ingen ekstern lenke"))
        if answer.get("counterpoint"):
            lines.extend(["", "**Motpunkt:** {}".format(answer["counterpoint"])])
        if answer.get("what_would_change"):
            lines.extend(["", "**Dette mangler:**"])
            for item in answer["what_would_change"]:
                lines.append("- {}".format(item))
        basis = answer.get("basis") or {}
        if basis:
            lines.extend(
                [
                    "",
                    "Basis: {} fakta fra {} domener · {} påstander kontrollert ({} bekreftet, {} motsagt, {} uverifisert).".format(
                        basis.get("facts", 0),
                        basis.get("domains", 0),
                        basis.get("checked", 0),
                        basis.get("corroborated", 0),
                        basis.get("contradicted", 0),
                        basis.get("unverified", 0),
                    ),
                ]
            )
    lines.extend(["", "## Summary", ""])
    for bullet in report.get("summary") or []:
        lines.append("- {}".format(bullet))
    for section in report.get("sections") or []:
        lines.extend(["", "## {}".format(section["title"]), ""])
        for item in section.get("items") or []:
            raw_value = item.get("value")
            value = " — **{}**".format(raw_value) if raw_value and str(raw_value) not in str(item.get("claim") or "") else ""
            lines.append("### {}{}".format(item["claim"], value))
            if item.get("quote"):
                lines.append("> {}".format(str(item["quote"]).replace("\n", " ")))
            if item.get("reason") and item.get("reason") != item.get("unchecked_reason"):
                lines.append("**Verdict:** {}".format(item["reason"]))
            if item.get("unchecked_reason"):
                lines.append("**Not verified:** {}".format(item["unchecked_reason"]))
            meta = "Source: {}".format(item.get("source_title") or item.get("source_domain") or "n/a")
            if item.get("published_at"):
                meta += " | Published: {}".format(item["published_at"])
            if item.get("retrieved_at"):
                meta += " | Retrieved: {}".format(item["retrieved_at"])
            if item.get("page_id"):
                meta += " | Page: #{}".format(item["page_id"])
            meta += " | Confidence: {:.0%} | {}".format(
                float(item.get("confidence") or 0), item.get("corroboration") or "single-source"
            )
            lines.extend([meta, ""])
            if item.get("source_url"):
                lines.append("[Open source]({})".format(item["source_url"]))
                lines.append("")
            for check in item.get("checks") or []:
                if check.get("quote") and check.get("url"):
                    lines.append(
                        "- {}: {} — {}".format(
                            check.get("state") or "check",
                            str(check["quote"]).replace("\n", " "),
                            check["url"],
                        )
                    )
                elif check.get("state") == "unavailable" and check.get("reason"):
                    lines.append("- unavailable: {}".format(check["reason"]))
            for url in item.get("evidence_urls") or []:
                if url != item.get("source_url"):
                    lines.append("- Evidence: [{}]({})".format(url, url))
            if item.get("evidence_urls"):
                lines.append("")
    if report.get("gaps"):
        lines.extend(["## Gaps and limitations", ""])
        for gap in report["gaps"]:
            lines.append("- {}".format(gap))
    ai = report.get("ai_interpretation")
    if ai:
        lines.extend(
            [
                "",
                "## AI interpretation (generated, not verified)",
                "",
                "Model: `{}`".format(report.get("model") or "unknown"),
                "",
            ]
        )
        for key in ("answer", "summary", "interpretation", "counterpoints", "what_would_change", "risks", "open_questions"):
            value = ai.get(key)
            if not value:
                continue
            lines.append("**{}**".format(key.replace("_", " ").title()))
            if isinstance(value, list):
                lines.extend(["- {}".format(v) for v in value])
            else:
                lines.append(str(value))
            lines.append("")
        if ai.get("caveat"):
            lines.append("*{}*".format(ai["caveat"]))
    lines.extend(
        [
            "",
            "## Method",
            "",
            report.get("method") or "",
            "",
            "This is research software, not investment advice. It does not place orders.",
            "",
        ]
    )
    return "\n".join(lines)
