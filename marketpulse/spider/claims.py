"""Claim extraction and verification.

A claim is only useful when two things are true: the article being checked
really says it, and an *independent page the mission opened* supports or
contradicts it. RSS summaries are used to choose which articles to open, never
as evidence. That keeps a headline from confirming itself through a feed
snippet the spider never read.

The functions here are pure: they do not fetch, open Chrome or write to the
database. ``MissionRunner`` supplies stored page text and records the verdict.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

CLAIM_KEYWORDS = (
    "agreement", "contract", "partnership", "guidance", "revenue", "earnings",
    "acquisition", "merger", "launch", "approval", "fda", "clinical", "order",
    "backlog", "dividend", "buyback", "offering", "financing", "ceo", "resign",
    "investigation", "lawsuit", "recall", "delay", "layoff", "restructur",
    "could", "may", "will", "expects", "plans", "denies", "denied", "confirms",
    "confirmed", "reports", "reported", "says", "said", "rumor", "rumour",
    "surge", "surged", "jump", "jumped", "fall", "fell", "rise", "rose",
    "acquire", "acquired", "sign", "signed", "wins", "won", "raises", "raised",
)

# Only used when the sentence already overlaps the claim. A bare "not" is
# deliberately absent: it produces false contradictions in ordinary prose such
# as "not only" and "not yet priced in".
CONTRADICTION_MARKERS = (
    "denies", "denied", "deny", "refutes", "refuted", "false", "misleading",
    "not true", "no evidence", "did not", "didn't", "does not", "doesn't",
    "was not", "wasn't", "were not", "weren't", "has not", "hasn't",
    "have not", "haven't", "never happened", "unlikely", "rejects", "rejected",
    "withdrawn", "withdrew", "cancelled", "canceled", "scrapped", "cannot",
    "can't", "won't", "wouldn't", "isn't", "aren't", "debunked", "debunks",
)

BOILERPLATE = (
    "subscribe", "newsletter", "sign up", "sign in", "log in", "cookie",
    "privacy policy", "terms of use", "advertisement", "read more", "follow us",
    "download the app", "all rights reserved", "share this article",
    "copy link", "watch now", "listen now", "most read", "related articles",
    "written by", "edited by", "staff writer", "staff editor", "latest news",
    "make preferred", "min read", "skip to main", "view full report",
)

_CLAIM_STOPWORDS = frozenset(
    "the a an and or but if then than that this these those is are was were be been being "
    "to of in on for from with at by as it its their his her our your about into over "
    "after before under could may will would can has have had say says said report reports "
    "reported according new latest update news market markets stock stocks company shares "
    "today now more most other some such no not only just also well very".split()
)
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")
_ABBREVIATION_RE = re.compile(
    r"\b(Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec|Inc|Corp|Ltd|Co|Mr|Ms|Dr|vs|etc|e\.g|i\.e)\.",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[a-z][a-z0-9'.-]{1,}")
_NUMBER_RE = re.compile(
    r"\$?\s*(\d+(?:[.,]\d+)?)\s*(%|percent|billion|million|trillion|bn|b|m)?",
    re.IGNORECASE,
)
_MULTIPLIERS = {
    "billion": 1_000_000_000.0,
    "bn": 1_000_000_000.0,
    "b": 1_000_000_000.0,
    "million": 1_000_000.0,
    "m": 1_000_000.0,
    "trillion": 1_000_000_000_000.0,
}


@dataclass
class Claim:
    """One concrete assertion, tied to the page it was read from."""

    text: str
    source_url: str
    source_title: str
    source_domain: str
    query: str
    source_page_id: Optional[int] = None
    published_at: Optional[str] = None
    symbol: Optional[str] = None
    source_kind: str = "page"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "text": self.text,
            "source_url": self.source_url,
            "source_title": self.source_title,
            "source_domain": self.source_domain,
            "query": self.query,
            "source_page_id": self.source_page_id,
            "published_at": self.published_at,
            "symbol": self.symbol,
            "source_kind": self.source_kind,
        }


def normalize_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def claim_tokens(text: str) -> set:
    """Content words used to compare a claim with a candidate sentence."""
    return {
        word.strip(".,;:!?\"'()[]")
        for word in _WORD_RE.findall((text or "").lower())
        if word.strip(".,;:!?\"'()[]") not in _CLAIM_STOPWORDS
    }


def _number_key(digits: str, suffix: Optional[str]) -> Optional[str]:
    try:
        value = float(digits.replace(",", ""))
    except (TypeError, ValueError):
        return None
    suffix = (suffix or "").lower()
    if suffix in ("%", "percent"):
        return "pct:{:.4f}".format(value)
    multiplier = _MULTIPLIERS.get(suffix)
    if multiplier:
        value *= multiplier
    return "num:{:.6f}".format(value)


def claim_numbers(text: str) -> set:
    """Normalised figures so ``$2 billion`` and ``2B`` compare as one number."""
    found = set()
    for match in _NUMBER_RE.finditer(text or ""):
        key = _number_key(match.group(1), match.group(2))
        if key:
            found.add(key)
    return found


def claim_material_numbers(text: str) -> set:
    """Figures that can carry a claim; small labels such as ``Hut 8`` cannot."""
    material = set()
    for key in claim_numbers(text):
        if key.startswith("pct:"):
            material.add(key)
            continue
        try:
            if float(key.split(":", 1)[1]) >= 1000:
                material.add(key)
        except (IndexError, ValueError):
            continue
    return material


def claim_similarity(left: str, right: str) -> float:
    a = claim_tokens(left)
    b = claim_tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))


_ENTITY_STOPWORDS = frozenset(
    "the a an this that these those its his her our your their shares share stock stocks "
    "company companies market markets new latest update report reports according could may "
    "will would should after before during while when where what who why how and but for "
    "from with into over under about more most other some such also just very today now "
    "ai ceo cfo sec us usa uk eu nasdaq nyse etf etfs btc eth crypto "
    "lands land faces facing rising rises costs cost lease leases deal deals shares share "
    "sinks sunk surges surge falls fall drops drop jumps jump gains gain slides slide "
    "soars soar plummets plummet misses miss beats beat tops top hits hit reports report "
    "announces announce announced signs sign signed new latest update".split()
)
_ENTITY_RE = re.compile(r"\b[A-Z][A-Za-z0-9&.'-]*")


def claim_entities(text: str) -> set:
    """Proper-name tokens a sentence has to mention to decide the whole claim.

    This is deliberately shallow: it stops a support verdict when one of the
    named subjects (for example ``Hut 8``) is missing from the other article,
    while leaving ordinary prose claims without entities unaffected.
    """
    found = set()
    for match in _ENTITY_RE.finditer(text or ""):
        token = match.group(0).strip("'.-&")
        low = token.lower()
        if len(low) < 2 or low in _ENTITY_STOPWORDS:
            continue
        found.add(low)
    return found


def looks_like_claim(text: str) -> bool:
    """True for a headline/sentence with a figure or a material assertion."""
    cleaned = normalize_text(text)
    if len(cleaned) < 18 or len(cleaned.split()) < 3:
        return False
    lower = cleaned.lower()
    return bool(_NUMBER_RE.search(cleaned)) or any(
        keyword in lower for keyword in CLAIM_KEYWORDS
    )


def claim_query(text: str) -> str:
    """Short, source-grounded query used for SEC full-text search."""
    words = [
        word for word in _WORD_RE.findall((text or "").lower())
        if word not in _CLAIM_STOPWORDS
    ][:6]
    numbers = [match.group(0).strip() for match in _NUMBER_RE.finditer(text or "")][:2]
    return " ".join(dict.fromkeys(words + numbers))[:160]


def _sentences(text: str) -> List[str]:
    """Split on paragraph breaks *and* sentence punctuation.

    News extraction keeps headings and bylines on their own lines. Splitting on
    punctuation alone glues those lines back together and produces a claim such
    as ``Headline Written by ... Published ...``.
    """
    out: List[str] = []
    for line in re.split(r"\n+", text or ""):
        # Keep date and company abbreviations inside one sentence.
        protected = _ABBREVIATION_RE.sub(lambda match: match.group(1) + "\u00a7", line)
        for raw in _SENTENCE_RE.split(protected):
            cleaned = normalize_text(raw).replace("\u00a7", ".")
            if cleaned:
                out.append(cleaned)
    return out


def _is_boilerplate(sentence: str) -> bool:
    lower = sentence.lower()
    return any(marker in lower for marker in BOILERPLATE)


def primary_clause(text: str) -> str:
    """Drop a trailing subordinate clause from a headline.

    ``Riot Lands $28B AI Lease as Hut 8 Faces Rising Costs`` contains two
    assertions. Checking only the main clause keeps the verdict about the
    subject the article is actually built around; the supporting context stays
    in the source title and can still be read by a human.
    """
    cleaned = normalize_text(text)
    match = re.search(r"\s+(?:as|but|while|after)\s+", cleaned, re.IGNORECASE)
    if not match:
        return cleaned
    head = cleaned[: match.start()].strip(" ,;:-|")
    return head if len(head) >= 20 and len(head.split()) >= 4 else cleaned


def claim_overlap(claim: str, text: str) -> Optional[Tuple[str, float]]:
    """Best relevant sentence even when it does not decide the claim.

    Used to record *partial* evidence with its quote, so a report can show why
    a source was relevant without pretending the claim has been confirmed.
    """
    claim_terms = claim_tokens(claim)
    if not claim_terms or not text:
        return None
    best: Optional[Tuple[float, str]] = None
    for sentence in _sentences(text):
        if len(sentence) < 12 or _is_boilerplate(sentence):
            continue
        terms = claim_tokens(sentence)
        shared = claim_terms & terms
        if len(shared) < 2:
            continue
        score = len(shared) / float(len(claim_terms | terms))
        if best is None or score > best[0]:
            best = (score, sentence)
    if not best:
        return None
    return best[1][:800], round(best[0], 3)


def classify_claim_evidence(claim: str, text: str) -> Optional[Tuple[str, str, float]]:
    """Compare a claim with one page's text.

    Returns ``(relation, sentence, score)`` where relation is ``support`` or
    ``contradict``. ``None`` means the page does not say enough to count either
    way. A material figure that disagrees in otherwise similar prose is a
    contradiction; a denial marker only counts when the sentence already shares
    meaningful terms with the claim.
    """
    if not claim or not text:
        return None
    claim_terms = claim_tokens(claim)
    claim_nums = claim_material_numbers(claim)
    claim_ents = claim_entities(claim)
    if not claim_terms:
        return None
    best: Optional[Tuple[int, float, str, str]] = None
    for sentence in _sentences(text):
        if len(sentence) < 12 or _is_boilerplate(sentence):
            continue
        terms = claim_tokens(sentence)
        shared = claim_terms & terms
        if len(shared) < 2:
            continue
        score = len(shared) / float(len(claim_terms | terms))
        evidence_nums = claim_material_numbers(sentence)
        lower = sentence.lower()
        entities_covered = claim_ents <= claim_entities(sentence)
        relation = ""
        number_conflict = (
            entities_covered
            and claim_nums
            and evidence_nums
            and not (claim_nums & evidence_nums)
            and score >= 0.4
        )
        denial = (
            entities_covered
            and score >= 0.28
            and any(marker in lower for marker in CONTRADICTION_MARKERS)
        )
        if number_conflict or denial:
            relation = "contradict"
        elif claim_nums:
            # A figure-bearing claim needs every material figure in the
            # sentence. One matching number is partial evidence, not proof.
            if entities_covered and claim_nums <= evidence_nums and len(shared) >= 2 and score >= 0.1:
                relation = "support"
        elif entities_covered and len(shared) >= 3 and score >= 0.33:
            relation = "support"
        if not relation:
            continue
        priority = 2 if relation == "contradict" else 1
        candidate = (priority, score, relation, sentence)
        if best is None or candidate[:2] > best[:2]:
            best = candidate
    if not best:
        return None
    _, score, relation, sentence = best
    return relation, sentence[:800], round(score, 3)


def extract_claim_from_page(
    page: Dict[str, Any],
    *,
    fallback_title: str = "",
    symbol: Optional[str] = None,
) -> Optional[Claim]:
    """Pick the concrete assertion a stored article actually makes.

    The article body is preferred over the RSS title: a headline may be a
    question or a teaser, while the lede usually states the figure or event.
    The title is used only when the body has no claim-like sentence.
    """
    text = str(page.get("text") or "")
    title = normalize_text(page.get("title") or fallback_title)
    title_claim = primary_clause(title)
    candidates: List[Tuple[float, int, str]] = []
    if looks_like_claim(title_claim):
        title_score = (
            len(claim_material_numbers(title_claim)) * 1.2
            + sum(1 for word in CLAIM_KEYWORDS if word in title_claim.lower()) * 0.25
            + 3.5
        )
        candidates.append((title_score, -1, title_claim))
    for order, sentence in enumerate(_sentences(text)[:50]):
        if len(sentence) < 30 or len(sentence) > 400 or _is_boilerplate(sentence):
            continue
        if title and claim_similarity(sentence, title) >= 0.9:
            # The page repeats its own headline as a body line. The title
            # candidate above already handles it (and trims a trailing clause).
            continue
        if not looks_like_claim(sentence):
            continue
        material = len(claim_material_numbers(sentence))
        keywords = sum(1 for word in CLAIM_KEYWORDS if word in sentence.lower())
        overlap = claim_similarity(title, sentence) if title else 0.0
        position = 1.0 / (1.0 + max(0, order) * 0.12)
        score = material * 1.2 + keywords * 0.25 + overlap * 3.0 + position
        if order >= 0 and material == 0 and overlap == 0:
            continue
        candidates.append((score, order, sentence))
    if not candidates:
        return None
    _, _, sentence = max(candidates, key=lambda entry: (entry[0], -entry[1]))
    return _claim_from_text(page, sentence, fallback_title, symbol, "page")


def _claim_from_text(
    page: Dict[str, Any],
    text: str,
    fallback_title: str,
    symbol: Optional[str],
    source_kind: str,
) -> Claim:
    url = str(page.get("final_url") or page.get("url") or "")
    domain = str(page.get("domain") or "").lower()
    return Claim(
        text=normalize_text(text)[:500],
        source_url=url,
        source_title=normalize_text(page.get("title") or fallback_title)[:400],
        source_domain=domain,
        query=claim_query(text) or fallback_title[:160],
        source_page_id=page.get("id"),
        published_at=page.get("published_at"),
        symbol=symbol,
        source_kind=source_kind,
    )


def claim_from_candidate(candidate: Any, *, symbol: Optional[str] = None) -> Optional[Claim]:
    """Headline-only claim, used when its source page could not be opened."""
    title = normalize_text(getattr(candidate, "title", ""))
    fallback = normalize_text(getattr(candidate, "snippet", ""))
    text = title if looks_like_claim(title) else fallback[:500]
    if not text or not looks_like_claim(text):
        return None
    domain = normalize_text(getattr(candidate, "domain", "")).lower()
    url = str(getattr(candidate, "url", "") or "")
    return Claim(
        text=text,
        source_url=url,
        source_title=normalize_text(getattr(candidate, "source", "")) or domain,
        source_domain=domain,
        query=claim_query(text) or title[:160],
        published_at=getattr(candidate, "published_at", None),
        symbol=symbol,
        source_kind="headline",
    )


def select_claim_sources(candidates: Sequence[Any], *, limit: int = 3) -> List[Any]:
    """Rank feed candidates before opening them.

    Prefer assertions another publisher also touches, because that is where an
    independent confirmation or a documented conflict can exist. A single
    publisher cannot fill every slot while another domain is available.
    """
    pool: List[Tuple[float, int, Any, str]] = []
    for order, candidate in enumerate(candidates):
        title = normalize_text(getattr(candidate, "title", ""))
        snippet = normalize_text(getattr(candidate, "snippet", ""))
        text = title if looks_like_claim(title) else snippet
        if not text or not looks_like_claim(text):
            continue
        domain = normalize_text(getattr(candidate, "domain", "")).lower()
        material = claim_material_numbers(text)
        score = 0.3 if material else 0.0
        for other in candidates:
            if other is candidate:
                continue
            other_domain = normalize_text(getattr(other, "domain", "")).lower()
            if domain and other_domain == domain:
                continue
            other_text = "{} {}".format(
                getattr(other, "title", ""), getattr(other, "snippet", "")
            )
            similarity = claim_similarity(text, other_text)
            if material and claim_numbers(other_text) & material:
                similarity += 0.8
            score = max(score, similarity + (0.25 if similarity > 0.05 else 0.0))
        pool.append((score, order, candidate, text))
    pool.sort(key=lambda entry: (-entry[0], entry[1]))
    domains_in_pool = {
        normalize_text(getattr(item[2], "domain", "")).lower()
        for item in pool
        if normalize_text(getattr(item[2], "domain", ""))
    }

    picked: List[Any] = []
    used_domains: set = set()
    for _, _, candidate, text in pool:
        if len(picked) >= max(1, int(limit)):
            break
        if any(claim_similarity(text, str(getattr(item, "title", ""))) >= 0.8 for item in picked):
            continue
        domain = normalize_text(getattr(candidate, "domain", "")).lower()
        if domain and domain in used_domains and len(domains_in_pool) > len(used_domains):
            continue
        picked.append(candidate)
        if domain:
            used_domains.add(domain)
    return picked


def domain_key(value: str) -> str:
    """Registrable host used for source independence checks."""
    host = normalize_text(value).lower().split("/")[0]
    host = host.split(":")[0].strip(".")
    if host.startswith("www."):
        host = host[4:]
    parts = host.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in {"co.uk", "com.au", "co.jp", "co.nz"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def page_usable(page: Optional[Dict[str, Any]]) -> bool:
    return bool(
        page
        and page.get("status") in ("ok", "http_fallback", "partial")
        and str(page.get("text") or "").strip()
    )


def _page_url(page: Dict[str, Any]) -> str:
    return str(page.get("final_url") or page.get("url") or "")


def verify_claim(
    claim: Claim,
    pages: Sequence[Dict[str, Any]],
    *,
    sec_checked: bool = False,
    sec_error: Optional[str] = None,
    sec_hits: int = 0,
    source_unavailable_reason: Optional[str] = None,
    checked_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Decide a claim from stored pages, never from feed snippets.

    The source page grounds what was said. Only pages from a different
    registrable domain can corroborate or contradict it. Every URL that was
    actually read is returned in ``checks`` and, when it carries relevant text,
    in ``evidence_urls``.
    """
    source_domain = domain_key(claim.source_domain or claim.source_url)
    source_page = next(
        (
            page for page in pages
            if str(page.get("id")) == str(claim.source_page_id)
            or _page_url(page) == claim.source_url
        ),
        None,
    )
    checks: List[Dict[str, Any]] = []
    evidence_urls: List[str] = [claim.source_url] if claim.source_url else []
    supports: List[Tuple[str, str, str]] = []
    contradictions: List[Tuple[str, str, str]] = []
    partials: List[Tuple[str, str, str]] = []
    source_state = "unavailable"
    source_reason = "kildesiden ble ikke åpnet med tekst"

    if page_usable(source_page):
        source_state = "source_match"
        source_text = str(source_page.get("text") or "")
        relation = classify_claim_evidence(claim.text, source_text)
        overlap = claim_overlap(claim.text, source_text)
        if relation:
            checks.append(
                {
                    "url": _page_url(source_page),
                    "state": "source_match" if relation[0] == "support" else "source_contradicts",
                    "quote": relation[1],
                    "score": relation[2],
                    "page_id": source_page.get("id"),
                }
            )
        elif overlap:
            checks.append(
                {
                    "url": _page_url(source_page),
                    "state": "source_no_match",
                    "reason": "kildesiden inneholder ikke et sitat som bærer hele påstanden; overskriften står alene",
                    "quote": overlap[0],
                    "score": overlap[1],
                    "page_id": source_page.get("id"),
                }
            )
        else:
            checks.append(
                {
                    "url": _page_url(source_page),
                    "state": "source_no_match",
                    "reason": "kildesiden inneholder ikke et sitat som bærer påstanden",
                    "page_id": source_page.get("id"),
                }
            )
    else:
        source_reason = source_unavailable_reason or str(
            (source_page or {}).get("error") or "siden er ikke lagret med tekst"
        )
        checks.append(
            {
                "url": claim.source_url,
                "state": "unavailable",
                "reason": source_reason,
                "page_id": (source_page or {}).get("id"),
            }
        )

    for page in pages:
        if page is source_page:
            continue
        if str(page.get("id")) == str((source_page or {}).get("id")):
            continue
        url = _page_url(page)
        if not url or url == claim.source_url:
            continue
        domain = domain_key(str(page.get("domain") or url))
        if source_domain and domain == source_domain:
            continue
        if not page_usable(page):
            continue
        relation = classify_claim_evidence(claim.text, str(page.get("text") or ""))
        if relation:
            relation_kind, quote, score = relation
            target = supports if relation_kind == "support" else contradictions
            target.append((url, quote, domain))
            checks.append(
                {
                    "url": url,
                    "state": "supports" if relation_kind == "support" else "contradicts",
                    "quote": quote,
                    "score": score,
                    "domain": domain,
                    "page_id": page.get("id"),
                }
            )
            if url not in evidence_urls:
                evidence_urls.append(url)
            continue
        overlap = claim_overlap(claim.text, str(page.get("text") or ""))
        if overlap:
            partials.append((url, overlap[0], domain))
            checks.append(
                {
                    "url": url,
                    "state": "partial",
                    "quote": overlap[0],
                    "score": overlap[1],
                    "domain": domain,
                    "reason": "deler ord eller tall med påstanden, men bekrefter den ikke",
                    "page_id": page.get("id"),
                }
            )
            if url not in evidence_urls:
                evidence_urls.append(url)

    if sec_checked:
        if sec_error:
            checks.append(
                {
                    "state": "unavailable",
                    "reason": "SEC fulltekst feilet: {}".format(sec_error),
                    "source": "sec-fulltext",
                }
            )
        else:
            checks.append(
                {
                    "state": "sec_checked",
                    "reason": "SEC fulltekst: {} treff åpnet".format(int(sec_hits)),
                    "source": "sec-fulltext",
                }
            )

    if contradictions:
        verdict = "contradicted"
        confidence = 0.8
        quote = contradictions[0][1]
        reason = "Uavhengig kilde {} motsier påstanden.".format(contradictions[0][2] or "utenfor kilden")
    elif supports:
        verdict = "corroborated"
        confidence = 0.8
        quote = supports[0][1]
        reason = "Uavhengig kilde {} støtter påstanden.".format(supports[0][2] or "utenfor kilden")
    else:
        verdict = "unverifiable"
        confidence = 0.2
        quote = ""
        if source_state == "unavailable":
            reason = "Kilden kunne ikke åpnes: {}".format(source_reason)
        elif partials:
            reason = (
                "Kilden ble åpnet, men {} uavhengig(e) side(r) ga bare delvis overlapp; "
                "det er ikke nok til å bekrefte hele påstanden.".format(len(partials))
            )
        elif sec_error:
            reason = "Kilden ble åpnet, men SEC fulltekst feilet: {}".format(sec_error)
        elif sec_checked:
            reason = (
                "Kilden ble åpnet; ingen uavhengig støtte eller motbevis ble funnet "
                "i SEC fulltekst eller de åpnede sidene."
            )
        else:
            reason = (
                "Kilden ble åpnet, men ingen uavhengig side ble funnet i de åpnede "
                "allowlistede artiklene. SEC fulltekst var ikke konfigurert."
            )

    independent = sorted({domain for _, _, domain in supports + contradictions if domain})
    return {
        "verdict": verdict,
        "confidence": confidence,
        "quote": quote,
        "reason": reason,
        "evidence_urls": list(dict.fromkeys(url for url in evidence_urls if url)),
        "checks": checks,
        "independent_domains": independent,
        "source_state": source_state,
        "sec_checked": bool(sec_checked),
        "checked_at": checked_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
