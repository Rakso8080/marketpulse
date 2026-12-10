"""Explicit-seed crawl: one page, one bounded hop, stored findings.

This module owns the seed step's link ranking and filtering, its page-by-page
finding construction and its no-findings policy. Cross-step de-duplication and
table extraction stay with ResearchSteps and enter through callbacks, so the
seed remains a pure projection of the pages it opens.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from marketpulse.spider.claims import normalize_text
from marketpulse.spider.extract import PROMOTIONAL_MARKERS, extract_lede, extract_sentences
from marketpulse.spider.fetch import PageFetcher
from marketpulse.spider.planner import MissionPlan
from marketpulse.spider.policies import domain_of

AddFinding = Callable[..., Optional[int]]
AddTableFindings = Callable[[Dict[str, Any], Optional[str]], int]

SEED_LINK_TERMS = (
    "financial", "financials", "filing", "filings", "earnings", "results",
    "revenue", "investor", "investors", "press", "news", "statement", "statistics",
    "annual", "quarter", "balance", "cash-flow", "cashflow", "income", "dividend",
    "sec", "10-k", "10-q", "8-k", "stock", "quote", "history",
)

SEED_LINK_NOISE = (
    "login", "signin", "sign-in", "signup", "register", "subscribe", "privacy",
    "cookie", "advert", "career", "facebook", "instagram", "linkedin", "twitter",
    "youtube", "pinterest", "tiktok",
)

SEED_MEDIA_SEGMENTS = {
    "audio", "video", "videos", "av", "iplayer", "programmes", "sounds",
    "podcast", "podcasts", "listen", "watch",
}

SEED_NAV_SEGMENTS = {
    "newsletters", "newsletter", "authors", "author", "topics", "topic",
    "tags", "tag", "category", "categories", "search",
}

SEED_HUB_TERMS = {
    "news", "business", "markets", "world", "politics", "technology", "tech",
    "science", "health", "sport", "sports", "football", "culture", "travel",
    "weather", "opinion", "latest", "home", "headlines", "newsletter",
    "newsletters", "topics", "tags", "category", "categories", "authors",
    "author",
}

SEED_STOPWORDS = {
    "about", "after", "again", "also", "been", "before", "being", "between",
    "could", "does", "from", "have", "into", "just", "more", "most", "other",
    "over", "same", "should", "than", "that", "their", "them", "there", "these",
    "they", "this", "those", "under", "what", "when", "where", "which", "while",
    "will", "with", "would", "your", "eller", "etter", "ikke", "hvordan",
    "hvorfor", "hvilke", "hvilken", "denne", "dette", "disse", "noen", "være",
    "blir", "ble", "har", "kan", "skal", "som", "til", "ved", "også", "bare",
}

SEED_ASSET_RE = re.compile(
    r"\.(?:png|jpe?g|gif|svg|webp|ico|css|js|mjs|pdf|zip|gz|mp4|mp3|woff2?)(?:$|\?)",
    re.IGNORECASE,
)

SOURCE_BLOCK_MARKERS = (
    "request rate threshold exceeded",
    "automated access to our sites",
    "access denied",
    "too many requests",
    "captcha",
    "enable javascript and cookies to continue",
)


def _blocked_page(extracted: Any) -> bool:
    if extracted is None:
        return False
    sample = "{} {}".format(extracted.title or "", extracted.text or "")[:2000].lower()
    return any(marker in sample for marker in SOURCE_BLOCK_MARKERS)


def _site_host(url: str) -> str:
    host = domain_of(url)
    return host[4:] if host.startswith("www.") else host


def _is_hub_url(url: str) -> bool:
    segments = [part for part in urlsplit(url).path.lower().strip("/").split("/") if part]
    if not segments:
        return True
    if any(segment in SEED_NAV_SEGMENTS for segment in segments):
        return True
    last = segments[-1]
    if last in SEED_HUB_TERMS:
        return True
    return any(token in SEED_HUB_TERMS for token in re.split(r"[-_]", last) if token)


def _term_present(term: str, haystack: str) -> bool:
    return bool(re.search(r"(?<![a-z0-9]){}(?![a-z0-9])".format(re.escape(term)), haystack))


def seed_links(page: Dict[str, Any], plan: MissionPlan) -> List[str]:
    """Rank one-hop links from the seed by local, mission-relevant terms."""
    extracted = page.get("extracted")
    if extracted is None:
        return []
    base_url = extracted.final_url or extracted.url
    base_host = _site_host(base_url)
    goal_terms = {
        word.lower()
        for word in re.findall(r"[a-zA-ZæøåÆØÅ]{4,}", plan.goal or "")
        if word.lower() not in SEED_STOPWORDS
    }
    goal_terms.update(symbol.lower() for symbol in plan.symbols)
    scored: List[Tuple[int, int, str]] = []
    for order, link in enumerate(getattr(extracted, "links", []) or []):
        url = str(link.get("url") or "").strip()
        text = str(link.get("text") or "").strip().lower()
        if not url or not text or _site_host(url) != base_host or _is_hub_url(url):
            continue
        parts = urlsplit(url)
        if SEED_MEDIA_SEGMENTS.intersection(part for part in parts.path.lower().split("/") if part):
            continue
        lowered_path = (parts.path + ("?" + parts.query if parts.query else "")).lower()
        if any(term in text or term in lowered_path for term in SEED_LINK_NOISE):
            continue
        if SEED_ASSET_RE.search(lowered_path):
            continue
        score = 0
        for term in SEED_LINK_TERMS:
            if _term_present(term, text):
                score += 3
            elif _term_present(term, lowered_path):
                score += 1
        for term in goal_terms:
            if _term_present(term, text):
                score += 3
            elif _term_present(term, lowered_path):
                score += 1
        if score > 0:
            scored.append((score, order, url))

    picked: List[str] = []
    seen = {base_url.rstrip("/")}
    for _score, _order, url in sorted(scored, key=lambda item: (-item[0], item[1])):
        key = url.rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        picked.append(url)
        if len(picked) >= 3:
            break
    return picked


def add_seed_findings(
    page: Dict[str, Any],
    symbol: Optional[str],
    *,
    add_finding: AddFinding,
    add_table_findings: AddTableFindings,
    catalyst_keywords: Sequence[str],
) -> int:
    """Store quote-backed text and table findings from one opened seed page."""
    extracted = page.get("extracted")
    if extracted is None:
        return 0
    source_url = extracted.final_url or extracted.url
    text = str(extracted.text or "").strip()
    count = 0
    seen_quotes: List[str] = []

    def add_quote(quote: str, confidence: float) -> int:
        cleaned = normalize_text(quote)
        if (
            len(cleaned) < 40
            or PROMOTIONAL_MARKERS.search(cleaned)
            or not re.search(r"[.!?][\"'”’)\]]?$", cleaned)
            or any(cleaned in existing or existing in cleaned for existing in seen_quotes)
        ):
            return 0
        added = add_finding(
            claim="Kilde: {}".format(cleaned[:180]),
            quote=quote,
            symbol=symbol,
            source_url=source_url,
            source_title=extracted.title or "Kilde",
            source_domain=domain_of(source_url),
            published_at=extracted.published_at,
            confidence=confidence,
            corroboration="single-source",
            evidence={
                "group": "search",
                "page_id": page.get("page_id"),
                "signal": 0.0,
                "verified_page": True,
            },
        )
        if added:
            seen_quotes.append(cleaned)
            return 1
        return 0

    lede = extract_lede(text, extracted.title, prefer_sentence=True)
    if lede:
        count += add_quote(lede, 0.6)
    for sentence in extract_sentences(
        text, catalyst_keywords, limit=2, require_number=False, keep_lines=True
    ):
        count += add_quote(sentence, 0.6)
    count += add_table_findings(page, symbol)
    return count


def run_seed_step(
    target: str,
    *,
    pages: PageFetcher,
    plan: MissionPlan,
    gaps: List[str],
    add_finding: AddFinding,
    add_table_findings: AddTableFindings,
    catalyst_keywords: Sequence[str],
) -> Dict[str, Any]:
    """Open the explicit source and crawl one bounded, relevant hop from it."""
    if not pages.can_fetch(target):
        return {
            "status": "degraded",
            "items": 0,
            "error": "kilden er ikke tillatt: {}".format(target),
        }
    page = pages.fetch(target)
    if not page:
        return {"status": "degraded", "items": 0, "error": "kilden ble ikke åpnet"}
    if _blocked_page(page.get("extracted")):
        gaps.append(
            "{} svarte med en blokkert eller begrenset side; den ble ikke brukt som bevis.".format(target)
        )
        return {
            "status": "degraded",
            "items": 0,
            "error": "kilden svarte med en blokkert eller begrenset side",
            "detail": {"tables": 0, "pages_opened": 1, "followed": 0},
        }

    opened = [page]
    for url in seed_links(page, plan):
        if not pages.can_fetch(url):
            continue
        followed = pages.fetch(url)
        if followed:
            opened.append(followed)

    symbol = plan.symbols[0] if plan.symbols else None
    count = 0
    tables = 0
    for item in opened:
        tables += len(getattr(item["extracted"], "tables", []) or [])
        count += add_seed_findings(
            item,
            symbol,
            add_finding=add_finding,
            add_table_findings=add_table_findings,
            catalyst_keywords=catalyst_keywords,
        )
    if not count:
        gaps.append(
            "Fant ingen sitérbar tekst eller finansiell tabell på {}.".format(target)
        )
    return {
        "status": "ok",
        "items": count,
        "detail": {
            "tables": tables,
            "pages_opened": len(opened),
            "followed": len(opened) - 1,
        },
    }
