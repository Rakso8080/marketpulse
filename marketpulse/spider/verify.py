"""Cross-checking stored findings into verification counters.

Verification is deliberately rule-based. A second independent domain repeating
a headline raises confidence; two sources with different numbers produce a
conflict rather than an averaged "truth". The model's prose never enters this
module's arithmetic; report construction lives in report.py.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from marketpulse.db.repositories import Repositories
from marketpulse.domain import parse_iso, to_iso
from marketpulse.spider.policies import domain_of

PRIMARY_DOMAINS = {"sec.gov", "www.sec.gov", "data.sec.gov", "efts.sec.gov"}

STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "for", "to", "of", "in", "on", "at",
    "is", "are", "was", "were", "be", "been", "it", "this", "that", "with",
    "as", "by", "from", "after", "before", "says", "said", "new", "will",
}


def _tokens(text: str) -> set:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if len(w) > 2 and w not in STOPWORDS}


def _similar(a: str, b: str) -> float:
    left, right = _tokens(a), _tokens(b)
    if not left or not right:
        return 0.0
    return len(left & right) / float(len(left | right))


def _is_primary(url: str) -> bool:
    host = domain_of(url)
    return any(host == d or host.endswith("." + d) for d in PRIMARY_DOMAINS)


# A number only contributes to a conflict when it is attached to a figure a
# reader would recognise. This keeps technical indicators such as RSI out of the
# comparison pool while allowing the same metric to be compared across sources.
_METRIC_PATTERNS = (
    ("gross_profit", re.compile(r"\bgross profit\b", re.I)),
    ("operating_income", re.compile(r"\boperating income\b", re.I)),
    ("net_income", re.compile(r"\b(net income|net profit|profit)\b", re.I)),
    ("revenue", re.compile(r"\b(revenue|revenues|sales|top line)\b", re.I)),
    ("eps", re.compile(r"\b(eps|earnings per share|diluted eps)\b", re.I)),
    ("liabilities", re.compile(r"\b(total liabilities|liabilities)\b", re.I)),
    ("assets", re.compile(r"\b(total assets|assets)\b", re.I)),
    ("cash", re.compile(r"\b(cash and equivalents|cash)\b", re.I)),
    ("margin", re.compile(r"\b(gross|net|operating)?\s*margin\b", re.I)),
)

_MONEY_RE = re.compile(
    r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*(billion|million|thousand|bn|mn|b|m|k)?\b",
    re.I,
)
_SCALED_RE = re.compile(
    r"\b([0-9][0-9,]*(?:\.[0-9]+)?)\s*(billion|million|thousand|bn|mn|b|m|k)\b",
    re.I,
)
_PERCENT_RE = re.compile(r"\b([0-9][0-9,]*(?:\.[0-9]+)?)\s*%")
_METRIC_ALIASES = {"eps_diluted": "eps", "net_margin": "margin"}
_SCALES = {
    "billion": 1_000_000_000,
    "bn": 1_000_000_000,
    "b": 1_000_000_000,
    "million": 1_000_000,
    "mn": 1_000_000,
    "m": 1_000_000,
    "thousand": 1_000,
    "k": 1_000,
}

_QUOTE_TRANSLATION = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
    }
)


def _metric_for_text(text: str) -> Optional[str]:
    candidates = []
    for name, pattern in _METRIC_PATTERNS:
        match = pattern.search(text or "")
        if match:
            candidates.append((match.start(), name))
    if not candidates:
        return None
    return min(candidates, key=lambda item: item[0])[1]


def _scaled_number(raw: str, scale: Optional[str]) -> Optional[float]:
    try:
        value = float((raw or "").replace(",", ""))
    except (TypeError, ValueError):
        return None
    return value * _SCALES.get((scale or "").lower(), 1)


def _number_for_text(text: str, metric: str) -> Optional[float]:
    if metric == "margin":
        match = _PERCENT_RE.search(text or "")
        return _scaled_number(match.group(1), None) if match else None
    match = _MONEY_RE.search(text or "")
    if match:
        return _scaled_number(match.group(1), match.group(2))
    match = _SCALED_RE.search(text or "")
    if match:
        return _scaled_number(match.group(1), match.group(2))
    return None


def _numeric_claim(finding: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A comparable number with the metric, period and source it belongs to."""
    evidence = finding.get("evidence") or {}
    text = "{} {}".format(finding.get("claim") or "", finding.get("value") or "")
    metric = str(evidence.get("metric") or "").strip().lower()
    if not metric:
        metric = _metric_for_text(str(finding.get("claim") or ""))
    metric = _METRIC_ALIASES.get(metric, metric)
    if not metric:
        return None
    value: Optional[float] = None
    raw = evidence.get("raw_value")
    if raw is not None:
        try:
            value = float(str(raw).replace(",", ""))
        except (TypeError, ValueError):
            value = None
    if value is None:
        value = _number_for_text(text, metric)
    if value is None:
        return None
    source = str(finding.get("source_url") or finding.get("source_domain") or "")
    return {
        "symbol": str(finding.get("symbol") or ""),
        "metric": metric,
        "value": value,
        "period": str(evidence.get("period") or ""),
        "source": source,
        "finding": finding,
    }


def _normalise_quote(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").translate(_QUOTE_TRANSLATION)).strip().casefold()


def _is_table_row(finding: Dict[str, Any]) -> bool:
    """A stored table row is evidence in its cells, not prose in the page."""
    evidence = finding.get("evidence") or {}
    return (
        str(evidence.get("group") or "") == "financials"
        and bool(evidence.get("row"))
        and bool(evidence.get("column"))
    )


def _quote_state(
    finding: Dict[str, Any], pages_by_id: Dict[int, Dict[str, Any]]
) -> Tuple[str, Optional[str], Optional[float]]:
    """Ground a finding's quote in the page text that was actually stored.

    Returns (state, reason, confidence_cap). A missing or unreadable page is an
    explicit `unverified` state, not a silent pass. A quote that is absent from
    a page we did store is `not_found` and is demoted, never presented as proof.
    """
    evidence = finding.get("evidence") or {}
    group = str(evidence.get("group") or "other")
    if group == "technical":
        return "derived", None, None
    if _is_table_row(finding):
        return "structured", "table row; stored cells are the evidence", None

    raw_page_id = evidence.get("page_id")
    if raw_page_id is None:
        if evidence.get("official") or group == "financials":
            return "structured", "structured source; no page quote to check", None
        return "unverified", "no stored page for this source", 0.5

    try:
        page = pages_by_id.get(int(raw_page_id))
    except (TypeError, ValueError):
        page = None
    if not page:
        return "unverified", "stored page is missing", 0.5
    text = page.get("text") or ""
    if not text:
        return "unverified", "stored page has no text", 0.5
    if str(page.get("status") or "") in {"blocked", "robots_denied", "error", "paywall"}:
        return "unverified", "stored page was not usable ({})".format(page.get("status")), 0.5
    quote = str(finding.get("quote") or "")
    if not quote:
        return "not_found", "finding has no quote", 0.3
    if _normalise_quote(quote) in _normalise_quote(text):
        return "verified", None, None
    return "not_found", "quote not found in stored page text", 0.3


FRESHNESS_WINDOWS = {
    "news": (7, 30),
    "search": (30, 180),
    "filings": (90, 365),
    "financials": (120, 365),
    "other": (30, 180),
}


def freshness_of(
    group: str, published_at: Optional[str], now: Optional[datetime] = None
) -> Tuple[str, Optional[int]]:
    """Age label for a source, with different windows per evidence type.

    A 10-K from eight months ago is normal; an eight-month-old headline is not.
    """
    if group == "technical":
        return "derived", None
    moment = parse_iso(published_at or "")
    if moment is None:
        return "unknown", None
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    age = max(0, int((current - moment).total_seconds() // 86400))
    fresh_days, aging_days = FRESHNESS_WINDOWS.get(group, (30, 180))
    if age <= fresh_days:
        return "fresh", age
    if age <= aging_days:
        return "aging", age
    return "stale", age


def cross_check(repos: Repositories, mission_id: int) -> Dict[str, Any]:
    findings = repos.missions.findings(mission_id)
    facts = [
        f for f in findings
        if f.get("kind") == "fact"
        and str((f.get("evidence") or {}).get("group") or "") != "verification"
    ]
    conflicts: List[Dict[str, Any]] = []
    corroborated: List[int] = []
    single: List[int] = []

    pages_by_id = {
        int(page["id"]): page
        for page in repos.missions.pages(int(mission_id), limit=500, include_text=True)
    }
    quote_counts: Dict[str, int] = {
        "verified": 0,
        "not_found": 0,
        "unverified": 0,
        "structured": 0,
        "derived": 0,
    }
    quote_states: Dict[int, Tuple[str, Optional[str], Optional[float]]] = {}
    quote_details: List[Dict[str, Any]] = []
    for finding in facts:
        fid = int(finding["id"])
        state, reason, cap = _quote_state(finding, pages_by_id)
        quote_states[fid] = (state, reason, cap)
        quote_counts[state] = quote_counts.get(state, 0) + 1
        if state in ("not_found", "unverified"):
            quote_details.append(
                {
                    "finding_id": fid,
                    "state": state,
                    "reason": reason,
                    "page_id": (finding.get("evidence") or {}).get("page_id"),
                    "source_url": finding.get("source_url"),
                }
            )

    # Group comparable figures by symbol and metric. Structured XBRL facts and
    # the same metric named in prose are compared in the same pool, so two
    # sources disagreeing on revenue is caught even when only one is structured.
    numeric: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    for finding in facts:
        claim = _numeric_claim(finding)
        if claim:
            numeric[(claim["symbol"], claim["metric"])].append(claim)

    for (symbol, metric), group in numeric.items():
        if len(group) < 2:
            continue
        base = group[0]
        comparable = []
        for other in group[1:]:
            if not base["source"] or not other["source"]:
                continue
            if base["source"] == other["source"]:
                continue
            if base["period"] and other["period"] and base["period"] != other["period"]:
                continue
            comparable.append(other)
        if not comparable:
            continue
        base_value = base["value"]
        different = False
        for other in comparable:
            value = other["value"]
            if base_value == 0:
                different = value != 0
            else:
                different = abs(value - base_value) / abs(base_value) > 0.05
            if not different:
                continue
            conflicts.append(
                {
                    "symbol": symbol,
                    "metric": metric,
                    "a": {
                        "value": base["finding"].get("value"),
                        "source": base["source"],
                    },
                    "b": {
                        "value": other["finding"].get("value"),
                        "source": other["source"],
                    },
                    "finding_ids": [int(base["finding"]["id"]), int(other["finding"]["id"])],
                    "note": "Two sources report {} values that differ by more than 5%.".format(metric),
                }
            )
            break
        if not different:
            corroborated.extend([int(base["finding"]["id"])] + [int(item["finding"]["id"]) for item in comparable])

    # Headline corroboration: same story on two independent domains.
    headlines = [f for f in facts if (f.get("evidence") or {}).get("group") == "news"]
    for index, finding in enumerate(headlines):
        hosts = {domain_of(finding.get("source_url") or "")}
        match = False
        for other in headlines[index + 1 :]:
            if _similar(finding.get("claim") or "", other.get("claim") or "") >= 0.72:
                other_host = domain_of(other.get("source_url") or "")
                if other_host and other_host not in hosts:
                    hosts.add(other_host)
                    match = True
        if match:
            corroborated.append(int(finding["id"]))

    corroborated_set = set(corroborated)
    derived_ids = set()
    freshness_counts: Dict[str, int] = {"fresh": 0, "aging": 0, "stale": 0, "unknown": 0, "derived": 0}
    stale_ids: List[int] = []
    for finding in facts:
        fid = int(finding["id"])
        base = 0.9 if _is_primary(finding.get("source_url") or "") else 0.55
        evidence = finding.get("evidence") or {}
        group = str(evidence.get("group") or "other")
        freshness, _age = freshness_of(group, finding.get("published_at"))
        freshness_counts[freshness] = freshness_counts.get(freshness, 0) + 1
        if freshness == "stale":
            stale_ids.append(fid)
            # Old commentary should not carry the same weight as a current filing.
            if group in ("news", "search"):
                base -= 0.1
        if evidence.get("official"):
            base = max(base, 0.9)
        quote_state, _quote_reason, quote_cap = quote_states.get(fid, ("not-applicable", None, None))
        if quote_state == "not_found":
            base = min(base, quote_cap or 0.3)
        elif quote_state == "unverified":
            base = min(base, quote_cap or 0.5)
        elif quote_state == "verified":
            base = min(0.95, base + 0.05)
        if group == "technical":
            derived_ids.add(fid)
            repos.missions.update_finding_verification(
                fid, "derived-from-stored-data", 0.8
            )
        elif fid in corroborated_set:
            repos.missions.update_finding_verification(
                fid, "corroborated", min(0.95, base + 0.1)
            )
        else:
            single.append(fid)
            repos.missions.update_finding_verification(
                fid, "single-source", min(base, 0.7)
            )

    # A conflict lowers confidence on the findings that actually disagree.
    conflict_ids = set()
    for conflict in conflicts:
        for fid in conflict.get("finding_ids") or []:
            conflict_ids.add(int(fid))
            repos.missions.update_finding_verification(int(fid), "conflicting", 0.4)

    # Quote failures stay visible even when the finding is also corroborated or
    # conflicting. They cap confidence and carry the state in the same field the
    # hub renders, rather than being dropped from the report.
    for finding in facts:
        fid = int(finding["id"])
        state, _reason, cap = quote_states.get(fid, ("not-applicable", None, None))
        if state not in ("not_found", "unverified"):
            continue
        label = "conflicting" if fid in conflict_ids else (
            "quote-not-found" if state == "not_found" else "quote-unverified"
        )
        confidence = cap or (0.3 if state == "not_found" else 0.5)
        if fid in conflict_ids:
            confidence = min(confidence, 0.4)
        repos.missions.update_finding_verification(fid, label, confidence)

    return {
        "facts": len(facts),
        "corroborated": len(corroborated_set),
        "single_source": len(
            [f for f in facts if int(f["id"]) not in corroborated_set and int(f["id"]) not in derived_ids]
        ),
        "conflicts": conflicts,
        "quotes": {
            "verified": quote_counts["verified"],
            "not_found": quote_counts["not_found"],
            "unverified": quote_counts["unverified"],
            "not_applicable": quote_counts["structured"],
            "derived": quote_counts["derived"],
            "details": quote_details,
        },
        "freshness": freshness_counts,
        "stale": len(stale_ids),
        "checked_at": to_iso(),
    }
