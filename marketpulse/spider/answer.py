"""The short, source-linked answer shown at the top of a mission report.

Only stored findings and stored pages are read.  The builder never fetches,
extracts or invents: every point is a finding that already exists, and every
link is either the stored page that produced it or the finding's own external
source URL.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

ANSWER_VERSION = 2

_NEGATIVE = re.compile(
    r"\b(shed|sheds|outflow|outflows|drop|drops|dropped|tumble|tumbles|tumbled|"
    r"selloff|sell-off|fall|falls|fell|shutdown|shut\s+down|halt|halted|hack|hacked|"
    r"risk|loss|losses|liquidat\w*|bearish|declin\w*|down|weak|plunge\w*|crisis|"
    r"frozen|failed|fails|scandal|cheat\w*|slump\w*|sink\w*|sank|cut|cuts|lose|loses|losing)\b",
    re.IGNORECASE,
)
_POSITIVE = re.compile(
    r"\b(recover\w*|rally|rallies|gain\w*|rise\w*|rose|surge\w*|up|strong\w*|beat\w*|"
    r"growth|approv\w*|record|high|steady|steadies|support\w*|back|bounce\w*|"
    r"rebound\w*|bullish|free|earn\w*)\b",
    re.IGNORECASE,
)
_DIRECTION_LABEL = {
    "down": "Kildene peker ned",
    "up": "Kildene peker opp",
    "mixed": "Kildene er delte",
    "insufficient": "Beviset er for tynt",
}
_NEWS_GROUPS = {"news", "filings", "financials", "analysis"}
_SYMBOL_TERMS = {
    "BTC": ("btc", "bitcoin"),
    "ETH": ("eth", "ethereum"),
    "SOL": ("sol", "solana"),
    "XRP": ("xrp", "ripple"),
}
_GOAL_STOPWORDS = {
    "jeg", "nå", "hva", "sier", "de", "ferske", "kildene", "vis", "setningene",
    "edderkoppen", "plukker", "skal", "kjøpe", "burde", "daglig", "briefing", "for",
    "oppsummer", "verifiserbare", "pris", "volum", "nyhetsendringer", "viktige",
    "hendelser", "som", "bør", "undersøkes", "videre", "skill", "fakta", "fra",
    "tolkning", "svar", "kort", "the", "what", "does", "say", "show", "sentences",
    "spider", "picks", "should", "buy", "now", "daily", "summary", "and", "with",
    "from", "this", "that", "are", "about", "news", "sources", "fresh", "short",
    "answer", "investigate", "next",
}


def _facts(findings: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        finding
        for finding in findings
        if finding.get("kind") == "fact"
        and str((finding.get("evidence") or {}).get("group") or "") != "verification"
    ]


def _http(url: Any) -> Optional[str]:
    value = str(url or "").strip()
    if not value:
        return None
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return value


def _page_key(url: Any) -> Optional[Tuple[str, str, str]]:
    value = _http(url)
    if not value:
        return None
    parsed = urlsplit(value)
    return (
        parsed.netloc.lower(),
        parsed.path.rstrip("/") or "/",
        parsed.query,
    )


def _page_index(pages: Sequence[Dict[str, Any]]) -> Tuple[Dict[str, Dict[str, Any]], Dict[Tuple[str, str, str], Dict[str, Any]]]:
    by_id: Dict[str, Dict[str, Any]] = {}
    by_url: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for page in pages:
        page_id = page.get("id")
        if page_id is not None:
            by_id[str(page_id)] = page
        for field in ("url", "final_url"):
            key = _page_key(page.get(field))
            if key and key not in by_url:
                by_url[key] = page
    return by_id, by_url


def _page_for(
    finding: Dict[str, Any],
    by_id: Dict[str, Dict[str, Any]],
    by_url: Dict[Tuple[str, str, str], Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    evidence = finding.get("evidence") or {}
    page_id = evidence.get("page_id") or finding.get("page_id")
    if page_id is not None:
        page = by_id.get(str(page_id))
        if page:
            return page
    key = _page_key(finding.get("source_url"))
    if key:
        return by_url.get(key)
    return None


def _page_url(page: Optional[Dict[str, Any]]) -> Optional[str]:
    if not page:
        return None
    return _http(page.get("final_url")) or _http(page.get("url"))


def _source(finding: Dict[str, Any], page: Optional[Dict[str, Any]]) -> Optional[str]:
    page_url = _page_url(page)
    if page_url:
        return page_url
    return _http(finding.get("source_url"))


def _fetched(page: Optional[Dict[str, Any]]) -> bool:
    if not page:
        return False
    return str(page.get("status") or "") not in {"blocked", "robots_denied", "error"}


def _text(finding: Dict[str, Any]) -> str:
    claim = str(finding.get("claim") or "").strip()
    value = finding.get("value")
    if value and str(value) not in claim:
        claim = "{} — {}".format(claim, value) if claim else str(value)
    claim = re.sub(r"\s+", " ", claim).strip()
    return claim[:179] + "…" if len(claim) > 180 else claim


def _quote(finding: Dict[str, Any]) -> str:
    quote = re.sub(r"\s+", " ", str(finding.get("quote") or "")).strip()
    return quote[:259] + "…" if len(quote) > 260 else quote


def _goal_terms(goal: str) -> List[str]:
    return [
        token
        for token in re.findall(r"[^\W\d_]{3,}", goal.lower())
        if token not in _GOAL_STOPWORDS
    ]


def _symbol_terms(symbols: Sequence[Any]) -> List[str]:
    terms: List[str] = []
    for symbol in symbols:
        key = str(symbol or "").upper()
        terms.extend(_SYMBOL_TERMS.get(key, (key.lower(),)))
    return [term for term in terms if term]


def _relevance(finding: Dict[str, Any], goal_terms: Sequence[str], symbol_terms: Sequence[str]) -> int:
    text = "{} {}".format(finding.get("claim") or "", finding.get("quote") or "").lower()
    score = 0
    for term in symbol_terms:
        if re.search(r"\b{}\b".format(re.escape(term)), text):
            score += 6
    for term in goal_terms:
        if term in text:
            score += 1
    return score


def _direction(stance: str, score: Optional[float], facts: Sequence[Dict[str, Any]]) -> str:
    if not facts or stance == "insufficient":
        return "insufficient"
    if score is not None:
        if score <= -0.15:
            return "down"
        if score >= 0.15:
            return "up"
        return "mixed"
    if stance == "cautious":
        return "down"
    if stance == "constructive":
        return "up"
    return "mixed"


def _consistent(finding: Dict[str, Any], direction: str) -> bool:
    text = "{} {}".format(finding.get("claim") or "", finding.get("quote") or "")
    negative = len(_NEGATIVE.findall(text))
    positive = len(_POSITIVE.findall(text))
    if direction == "down":
        return negative > 0 or positive == 0
    if direction == "up":
        return positive > 0 or negative == 0
    return True


def _rank(
    finding: Dict[str, Any],
    direction: str,
    page: Optional[Dict[str, Any]],
    relevance: int = 0,
) -> float:
    try:
        confidence = float(finding.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    evidence = finding.get("evidence") or {}
    score = confidence * 10
    if page:
        score += 8
    if str(evidence.get("group") or "") in _NEWS_GROUPS:
        score += 2
    score += relevance
    text = "{} {}".format(finding.get("claim") or "", finding.get("quote") or "")
    negative = len(_NEGATIVE.findall(text))
    positive = len(_POSITIVE.findall(text))
    if direction == "down":
        score += 2 * (negative - positive) + 6 * max(0, negative - positive)
    elif direction == "up":
        score += 2 * (positive - negative) + 6 * max(0, positive - negative)
    return score


def _point(finding: Dict[str, Any], page: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    evidence = finding.get("evidence") or {}
    return {
        "finding_id": finding.get("id"),
        "text": _text(finding),
        "quote": _quote(finding),
        "domain": (page or {}).get("domain") or finding.get("source_domain"),
        "url": _source(finding, page),
        "fetched": _fetched(page),
    }


def _local_note(finding: Dict[str, Any]) -> str:
    evidence = finding.get("evidence") or {}
    if str(evidence.get("group") or "") == "technical":
        return "lokal prisdata — ingen ekstern lenke"
    return "kilden har ingen lagret lenke"


def _local_context(facts: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "finding_id": finding.get("id"),
            "text": _text(finding),
            "source_note": _local_note(finding),
        }
        for finding in facts[:3]
    ]


def _answer_headline(direction: str, top: Optional[Dict[str, Any]], local: bool) -> str:
    label = _DIRECTION_LABEL.get(direction, "Kildene er delte")
    if not top:
        return label + "."
    text = _text(top).rstrip(".")
    if local:
        return "{} (lokale data, ingen ekstern lenke): {}.".format(label, text)
    return "{}: {}.".format(label, text)


def build_answer(report: Dict[str, Any]) -> Dict[str, Any]:
    """Build an answer from one stored report.  Deterministic and side-effect free."""
    findings = list(report.get("findings") or [])
    pages = list(report.get("pages") or [])
    facts = _facts(findings)
    verification = report.get("verification") or {}
    claims = report.get("claim_verification") or {}
    verdicts = [
        finding
        for finding in findings
        if str((finding.get("evidence") or {}).get("group") or "") == "verification"
    ]

    def verdict_count(name: str) -> int:
        value = claims.get(name)
        if value is not None:
            return int(value or 0)
        return sum(
            1
            for finding in verdicts
            if str((finding.get("evidence") or {}).get("verdict") or "") == name
        )

    checked = int(claims.get("checked") if claims.get("checked") is not None else len(verdicts))
    corroborated = verdict_count("corroborated")
    contradicted = verdict_count("contradicted")
    unverified = verdict_count("unverifiable")
    gaps = [str(gap).strip() for gap in (report.get("gaps") or []) if str(gap).strip()]
    domains = len({fact.get("source_domain") for fact in facts if fact.get("source_domain")})
    stance = str(report.get("stance") or "insufficient")
    score = report.get("score")
    try:
        score_value = float(score) if score is not None else None
    except (TypeError, ValueError):
        score_value = None
    direction = _direction(stance, score_value, facts)
    goal = str(report.get("goal") or "").strip()
    goal_terms = _goal_terms(goal)
    symbol_terms = _symbol_terms(report.get("symbols") or [])

    if not facts:
        headline = (
            "Ingen verifiserbare funn ble lagret; rapporten kan ikke svare på «{}».".format(goal)
            if goal
            else "Ingen verifiserbare funn ble lagret; rapporten kan ikke svare."
        )
        return {
            "version": ANSWER_VERSION,
            "direction": direction,
            "headline": headline,
            "points": [],
            "local_context": [],
            "counterpoint": None,
            "what_would_change": gaps[:3],
            "basis": {
                "facts": 0,
                "domains": 0,
                "checked": checked,
                "corroborated": corroborated,
                "contradicted": contradicted,
                "unverified": unverified,
                "gaps": len(gaps),
            },
        }

    by_id, by_url = _page_index(pages)
    matched: List[Tuple[float, Dict[str, Any], Optional[Dict[str, Any]]]] = []
    local: List[Dict[str, Any]] = []
    for finding in facts:
        page = _page_for(finding, by_id, by_url)
        if not _quote(finding):
            continue
        if _source(finding, page):
            relevance = _relevance(finding, goal_terms, symbol_terms)
            matched.append((_rank(finding, direction, page, relevance), finding, page))
        else:
            local.append(finding)

    matched.sort(key=lambda item: (item[0], int(item[1].get("id") or 0)), reverse=True)
    preferred = [item for item in matched if _consistent(item[1], direction)]
    if len(preferred) < 2:
        preferred = matched
    relevant = [
        item
        for item in preferred
        if _relevance(item[1], goal_terms, symbol_terms) > 0
    ]
    if len(relevant) >= 2:
        preferred = relevant
    chosen = preferred[:1]
    chosen.extend(item for item in preferred[1:] if _fetched(item[2]))
    if len(chosen) < 3:
        chosen.extend(
            item for item in preferred[1:] if not _fetched(item[2]) and item not in chosen
        )
    chosen = chosen[:3]
    points = [_point(finding, page) for _, finding, page in chosen]

    local.sort(
        key=lambda finding: _rank(
            finding,
            direction,
            None,
            _relevance(finding, goal_terms, symbol_terms),
        ),
        reverse=True,
    )
    local_context = _local_context(local) if not points else []
    top = chosen[0][1] if chosen else (local[0] if local else None)
    headline = _answer_headline(direction, top, local=not points and bool(top))

    counterpoint = None
    contradicted_item = next(
        (item for item in (claims.get("items") or []) if item.get("verdict") == "contradicted"),
        None,
    )
    if contradicted_item:
        claim = str(contradicted_item.get("claim") or "påstand").strip()
        reason = str(contradicted_item.get("reason") or "").strip()
        counterpoint = "Motsagt: {}{}".format(claim, " — {}".format(reason) if reason else "")
    elif unverified:
        counterpoint = "{} av {} kontrollerte påstander er uverifiserte.".format(unverified, checked)
    elif gaps:
        counterpoint = "Mangler: {}".format(gaps[0])

    what_would_change: List[str] = []
    if unverified:
        what_would_change.append(
            "En uavhengig kilde som bekrefter eller motsier de uverifiserte påstandene."
        )
    if facts and not corroborated:
        what_would_change.append("Minst én uavhengig bekreftelse av funnene.")
    for gap in gaps:
        if len(what_would_change) >= 3:
            break
        if gap != counterpoint and gap not in what_would_change:
            what_would_change.append(gap)

    return {
        "version": ANSWER_VERSION,
        "direction": direction,
        "headline": headline,
        "points": points,
        "local_context": local_context,
        "counterpoint": counterpoint,
        "what_would_change": what_would_change[:3],
        "basis": {
            "facts": len(facts),
            "domains": domains,
            "checked": checked,
            "corroborated": corroborated,
            "contradicted": contradicted,
            "unverified": unverified,
            "gaps": len(gaps),
        },
    }


def answer_from_report(report: Dict[str, Any]) -> Dict[str, Any]:
    return build_answer(report)
