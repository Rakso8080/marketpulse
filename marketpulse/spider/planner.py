"""Deterministic mission planning.

A plan is a list of *actions against known APIs and stored data*, never a list
of model-invented URLs. That distinction is the main safety property of the
planner: the local model may shape emphasis later, but it cannot cause the
browser to visit a URL the code did not validate.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence

from marketpulse.config import Settings
from marketpulse.db.repositories import Repositories

MISSION_KINDS = (
    "early_entry",
    "catalyst_scan",
    "technical_setup",
    "fundamental_check",
    "claim_check",
    "custom",
)

KIND_LABELS = {
    "early_entry": "Early entry",
    "catalyst_scan": "Catalyst scan",
    "technical_setup": "Technical setup",
    "fundamental_check": "Fundamental check",
    "claim_check": "Claim verification",
    "custom": "Custom research",
}

PLAYBOOKS: Dict[str, Dict[str, Any]] = {
    "early_entry": {
        "question": "Is there verifiable evidence of an early entry before the story is widely known?",
        "emphasis": ["recent material filings", "reported fundamentals", "confirmed headlines", "technical context"],
        "look_for": [
            "new 8-K items (agreements, guidance, financing, leadership)",
            "revenue / margin direction from reported XBRL facts",
            "headlines that add a primary-source fact, not just repetition",
            "specific claims labelled corroborated, contradicted or unverifiable",
            "price/volume context from stored bars",
        ],
    },
    "catalyst_scan": {
        "question": "Which verifiable events could change the near-term narrative?",
        "emphasis": ["SEC filings", "press releases", "news headlines"],
        "look_for": ["8-K item codes", "guidance changes", "contracts", "regulatory actions"],
    },
    "technical_setup": {
        "question": "What does the stored price history actually show?",
        "emphasis": ["trend", "momentum", "volume", "drawdown"],
        "look_for": ["price vs moving averages", "RSI", "volume z-score", "distance from 52-week high"],
    },
    "fundamental_check": {
        "question": "What do the latest reported financials say?",
        "emphasis": ["XBRL facts", "filings"],
        "look_for": ["revenue", "margins", "cash", "liabilities", "dilution"],
    },
    "claim_check": {
        "question": "Is this claim supported, contradicted, or unverifiable from primary sources?",
        "emphasis": ["SEC full-text search", "filings", "news headlines"],
        "look_for": ["the exact claim in a primary document", "independent corroboration", "conflicting numbers"],
    },
    "custom": {
        "question": "Answer the user's research question with verifiable sources.",
        "emphasis": ["filings", "reported facts", "headlines", "technical context"],
        "look_for": ["primary documents", "numbers with periods", "independent sources"],
    },
}


@dataclass
class PlanStep:
    action: str
    target: str
    reason: str
    params: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"action": self.action, "target": self.target, "reason": self.reason, "params": self.params}


@dataclass
class MissionPlan:
    goal: str
    kind: str
    symbols: List[str]
    steps: List[PlanStep]
    warnings: List[str] = field(default_factory=list)
    budget: Dict[str, int] = field(default_factory=dict)
    playbook: Dict[str, Any] = field(default_factory=dict)
    sources: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal": self.goal,
            "kind": self.kind,
            "symbols": self.symbols,
            "steps": [step.to_dict() for step in self.steps],
            "warnings": self.warnings,
            "budget": self.budget,
            "playbook": self.playbook,
            "sources": self.sources,
        }


def normalize_symbols(symbols: Iterable[str]) -> List[str]:
    out: List[str] = []
    for raw in symbols:
        for part in re.split(r"[,\s]+", str(raw or "")):
            cleaned = part.strip().upper().lstrip("$")
            if cleaned and cleaned not in out:
                out.append(cleaned[:20])
    return out[:4]


URL_RE = re.compile(r'https?://[^\s<>"\')]+', re.IGNORECASE)


def explicit_urls(goal: str, limit: int = 3) -> List[str]:
    """URLs the user typed in the goal, not URLs invented by a model."""
    found: List[str] = []
    for match in URL_RE.finditer(goal or ""):
        url = match.group(0).rstrip(".,;:!?)]}")
        if url and url not in found:
            found.append(url)
    return found[:limit]


def symbols_from_goal(repos: Repositories, goal: str) -> List[str]:
    found: List[str] = []
    upper = (goal or "").upper()
    for asset in repos.assets.list(limit=500):
        symbol = str(asset.get("symbol") or "").upper()
        name = str(asset.get("name") or "")
        if not symbol:
            continue
        if re.search(r"(?<![A-Z0-9])\$?{}\b".format(re.escape(symbol)), upper) or (
            len(name) >= 4 and name.lower() in goal.lower()
        ):
            if symbol not in found:
                found.append(symbol)
    for match in re.findall(r"\$([A-Z]{1,5})\b", upper):
        if match not in found:
            found.append(match)
    return found[:4]


def build_plan(
    settings: Settings,
    repos: Repositories,
    *,
    goal: str,
    kind: str = "early_entry",
    symbols: Sequence[str] = (),
    allow_web: bool = False,
    budget: Optional[Dict[str, Any]] = None,
) -> MissionPlan:
    kind = kind if kind in MISSION_KINDS else "custom"
    cleaned_goal = (goal or "").strip()
    if not cleaned_goal:
        raise ValueError("goal is required")
    chosen = normalize_symbols(symbols) or symbols_from_goal(repos, cleaned_goal)
    warnings: List[str] = []
    steps: List[PlanStep] = []
    sources: List[str] = ["SEC EDGAR"] if settings.sec_user_agent else []

    if not chosen and kind != "claim_check":
        warnings.append("Ingen ticker funnet i oppdraget. Oppgi et symbol for filings og tekniske data.")
    elif not chosen and kind == "claim_check":
        warnings.append("Ingen ticker oppgitt; påstanden søkes i RSS og SEC fulltekst uten selskapsfilter.")

    for symbol in chosen:
        steps.append(
            PlanStep(
                "resolve",
                symbol,
                "Slå opp aktivumet og eventuell SEC CIK før kildene brukes.",
            )
        )

    for url in explicit_urls(cleaned_goal):
        steps.append(
            PlanStep(
                "seed",
                url,
                "Åpne den eksplisitte kilden i oppdraget og bruk bare lagrede, sjekkbare funn.",
            )
        )
        sources.append("Eksplisitt kilde")

    needs_filings = kind in ("early_entry", "catalyst_scan", "fundamental_check", "claim_check", "custom")
    needs_technical = kind in ("early_entry", "technical_setup", "custom")
    sec_ready = bool(settings.sec_user_agent)
    if needs_filings and not sec_ready:
        warnings.append(
            "SEC_USER_AGENT mangler. SEC-filings og XBRL hoppes over; sett en ekte kontakt-e-post i .env for å låse dem opp."
        )
        if kind == "early_entry":
            warnings.append(
                "Påstandskontrollen bruker åpnede allowlistede artikler i stedet for SEC fulltekst; "
                "uten uavhengig kilde merkes påstanden uverifisert."
            )
    for symbol in chosen:
        asset = repos.assets.resolve(symbol)
        is_equity = bool(asset and asset.get("kind") in ("stock", "etf"))
        is_crypto = bool(asset and asset.get("kind") == "crypto")
        # Unknown symbols are assumed to be equities so a stock mission still
        # gets a CIK lookup; crypto assets never produce meaningless SEC steps.
        sec_subject = needs_filings and sec_ready and not is_crypto and (is_equity or not asset)
        if sec_subject:
            steps.append(
                PlanStep(
                    "sec_filings",
                    symbol,
                    "Hent materialfilings fra SEC og velg primærdokumenter.",
                    {"forms": list(("8-K", "10-Q", "10-K")), "days": 180},
                )
            )
            if kind in ("early_entry", "fundamental_check", "custom"):
                steps.append(
                    PlanStep(
                        "sec_facts",
                        symbol,
                        "Hent rapporterte XBRL-tall med periode og innleveringsform.",
                    )
                )
            if kind in ("early_entry", "catalyst_scan", "custom"):
                steps.append(
                    PlanStep(
                        "press_release",
                        symbol,
                        "Les pressemeldinger/EX-99-vedlegg til de ferskeste 8-K-ene.",
                        {"limit": 2},
                    )
                )
        if needs_technical:
            steps.append(
                PlanStep(
                    "technical",
                    symbol,
                    "Regn deterministiske indikatorer fra lagrede priser.",
                )
            )

    if chosen or kind in ("claim_check", "early_entry"):
        steps.append(
            PlanStep(
                "rss",
                ", ".join(chosen) or "markedet",
                "Finn bekreftede overskrifter i konfigurerte RSS-kilder.",
                {"limit": 25},
            )
        )
        sources.append("RSS: " + ", ".join(feed.name for feed in settings.feeds))

    fulltext_added = False
    if kind == "claim_check" and sec_ready:
        steps.append(
            PlanStep(
                "sec_fulltext",
                " ".join(chosen) or cleaned_goal[:200],
                "Søk i SECs fulltekstindeks etter den konkrete påstanden.",
                {"limit": 6},
            )
        )
        fulltext_added = True

    if allow_web:
        if settings.exa_api_key:
            steps.append(
                PlanStep(
                    "exa",
                    cleaned_goal[:300],
                    "Valgfritt bredt søk for å finne kilder utenfor listen.",
                    {"limit": 5},
                )
            )
            sources.append("Exa")
        else:
            warnings.append("Bredt nettsøk er valgt, men EXA_API_KEY mangler. Kun allowlistede kilder brukes.")
        if chosen and sec_ready and not fulltext_added:
            steps.append(
                PlanStep(
                    "sec_fulltext",
                    " ".join(chosen),
                    "Søk i SECs fulltekstindeks etter selskapets navn i filings.",
                    {"limit": 6},
                )
            )

    # early_entry is a research question, not just a headline feed. Always add
    # an explicit claim check; the runner chooses SEC or the opened allowlisted
    # articles depending on whether SEC_USER_AGENT is configured.
    if kind in ("early_entry", "claim_check"):
        route = (
            " SEC fulltekst og filings brukes som primærkilde."
            if sec_ready
            else " Uten SEC-nøkkel åpnes allowlistede artikler i Chrome; hver påstand må "
            "støttes av en uavhengig åpnet side for å bli bekreftet."
        )
        steps.append(
            PlanStep(
                "verify_claims",
                ", ".join(chosen) or cleaned_goal[:200],
                "Kontroller konkrete påstander mot uavhengige kilder og merk dem "
                "corroborated, contradicted eller unverifiable." + route,
                {"limit": 3, "open_limit": 3},
            )
        )
        sources.append("Påstandskontroll")

    steps.append(
        PlanStep(
            "synthesize",
            "evidence",
            "Kryssjekk funn, skill fakta fra tolkning og bygg rapport.",
        )
    )

    merged_budget = {
        "max_pages": int((budget or {}).get("max_pages") or settings.spider_max_pages),
        "max_minutes": int((budget or {}).get("max_minutes") or settings.spider_max_minutes),
        "max_per_domain": int((budget or {}).get("max_per_domain") or settings.spider_max_per_domain),
    }
    if merged_budget["max_pages"] > 60:
        warnings.append("Sidebudsjettet er kappet til 60 for å holde oppdraget håndterbart.")
        merged_budget["max_pages"] = 60
    if merged_budget["max_minutes"] > 30:
        warnings.append("Tidsbudsjettet er kappet til 30 minutter.")
        merged_budget["max_minutes"] = 30

    playbook = dict(PLAYBOOKS[kind])
    playbook["kind_label"] = KIND_LABELS[kind]
    return MissionPlan(
        goal=cleaned_goal,
        kind=kind,
        symbols=chosen,
        steps=steps,
        warnings=warnings,
        budget=merged_budget,
        playbook=playbook,
        sources=sources,
    )
