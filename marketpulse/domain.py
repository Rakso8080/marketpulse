"""Typed contracts shared by providers, analysis and the API.

Write-side records are dataclasses so that a provider cannot accidentally store a
row without stating its source and observation time. Read-side rows stay as
``sqlite3.Row`` mappings and are shaped by ``marketpulse.api.serializers``.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

ASSET_KINDS = ("crypto", "stock", "etf", "forex", "commodity", "index")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(value: Optional[datetime] = None) -> str:
    moment = value or utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def to_epoch(value: Optional[datetime]) -> Optional[int]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp())


def from_epoch(value: Optional[int]) -> Optional[datetime]:
    if value is None:
        return None
    return datetime.fromtimestamp(int(value), tz=timezone.utc)


_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return _SLUG_RE.sub("-", normalized.lower()).strip("-")


def normalize_title(title: str) -> str:
    """Title fingerprint used for cross-source de-duplication.

    Two outlets rewording punctuation around the same headline should collapse to
    one item; genuinely different stories should not.
    """
    text = unicodedata.normalize("NFKC", title or "").lower()
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"\b(says|said|report|reports|update|updates|live|breaking)\b", " ", text)
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_url(url: str) -> str:
    """Strip tracking parameters and fragments so the same article hashes once."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    if not url:
        return ""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    drop = {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "fbclid",
        "gclid",
        "ref",
        "ref_src",
        "source",
        "mod",
        "siteid",
    }
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False) if k.lower() not in drop]
    netloc = parts.netloc.lower().replace("www.", "", 1) if parts.netloc else ""
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower() or "https", netloc, path, urlencode(sorted(query)), ""))


# ---------------------------------------------------------------------------
# Provider write records
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class AssetRecord:
    symbol: str
    name: str
    kind: str
    provider: Optional[str] = None
    external_id: Optional[str] = None
    cik: Optional[str] = None
    currency: str = "USD"
    exchange: Optional[str] = None
    sector: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if self.kind not in ASSET_KINDS:
            raise ValueError("unsupported asset kind: {}".format(self.kind))
        if not self.symbol.strip():
            raise ValueError("asset symbol is required")


@dataclass(frozen=True)
class QuoteRecord:
    price: float
    source_ts: int
    source: str
    volume: Optional[float] = None
    change_pct: Optional[float] = None
    market_cap: Optional[float] = None

    def validate(self) -> None:
        if self.price is None or self.price < 0:
            raise ValueError("quote price must be a non-negative number")


@dataclass(frozen=True)
class BarRecord:
    ts: int
    close: float
    source: str
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    volume: Optional[float] = None

    def validate(self) -> None:
        if self.close is None or self.close <= 0:
            raise ValueError("bar close must be positive")


@dataclass(frozen=True)
class NewsRecord:
    source: str
    url: str
    title: str
    published_ts: Optional[int] = None
    summary: Optional[str] = None
    author: Optional[str] = None
    category: Optional[str] = None
    tags: Tuple[str, ...] = ()
    symbols: Tuple[str, ...] = ()
    raw: Optional[Dict[str, Any]] = None
    # Filled in by the ingest service after deterministic scoring; providers
    # never invent sentiment.
    sentiment: Optional[float] = None
    sentiment_label: Optional[str] = None
    sentiment_method: Optional[str] = None

    @property
    def canonical(self) -> str:
        return canonical_url(self.url)

    @property
    def title_key(self) -> str:
        return hash_text(normalize_title(self.title))

    @property
    def url_key(self) -> str:
        return hash_text(self.canonical or self.url or self.title)


@dataclass(frozen=True)
class FilingRecord:
    cik: str
    accession: str
    form_type: str
    filed_ts: Optional[int]
    title: str
    url: str
    source: str = "sec-edgar"
    symbol: Optional[str] = None


@dataclass(frozen=True)
class ProviderOutcome:
    """The result of one provider operation, suitable for the audit log."""

    provider: str
    operation: str
    status: str  # ok | degraded | error | skipped
    items: int = 0
    message: str = ""
    error: Optional[str] = None
    requests: int = 0
    cache_hits: int = 0
    detail: Dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in {"ok", "degraded"}


# ---------------------------------------------------------------------------
# Analysis contracts
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Evidence:
    """A source citation attached to a fact."""

    source: str
    as_of: str
    description: str = ""
    url: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "as_of": self.as_of,
            "description": self.description,
            "url": self.url,
        }


@dataclass(frozen=True)
class Fact:
    """A verified, reproducible observation.

    ``formula`` documents how a derived number was produced so a user can check
    it. Facts are the only thing an interpretation is allowed to cite.
    """

    key: str
    label: str
    value: Any
    unit: Optional[str] = None
    formula: Optional[str] = None
    evidence: Tuple[Evidence, ...] = ()
    interpretation: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "value": self.value,
            "unit": self.unit,
            "formula": self.formula,
            "evidence": [e.to_dict() for e in self.evidence],
            "interpretation": self.interpretation,
            "verified": True,
        }


@dataclass(frozen=True)
class Interpretation:
    """Model-generated commentary. Always stored apart from facts."""

    text: str
    model: str
    prompt_version: str
    generated_at: str
    cited_fact_keys: Tuple[str, ...] = ()
    caveats: Tuple[str, ...] = ()
    ai_generated: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "text": self.text,
            "model": self.model,
            "prompt_version": self.prompt_version,
            "generated_at": self.generated_at,
            "cited_fact_keys": list(self.cited_fact_keys),
            "caveats": list(self.caveats),
            "ai_generated": True,
        }


@dataclass
class AnalysisResult:
    asset_id: int
    status: str  # ok | degraded | failed
    facts: List[Fact] = field(default_factory=list)
    evidence: List[Evidence] = field(default_factory=list)
    verdict: Optional[str] = None
    confidence: Optional[float] = None
    horizon: str = "swing"
    interpretation: Optional[Interpretation] = None
    data_as_of: Optional[str] = None
    model: Optional[str] = None
    prompt_version: Optional[str] = None
    error: Optional[str] = None
    duration_ms: Optional[int] = None
    notes: List[str] = field(default_factory=list)

    def fact_keys(self) -> Tuple[str, ...]:
        return tuple(f.key for f in self.facts)


@dataclass(frozen=True)
class Signal:
    asset_id: int
    symbol: str
    name: str
    kind: str
    signal_type: str
    severity: str
    score: float
    headline: str
    facts: Tuple[Fact, ...] = ()
    thresholds: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "asset_id": self.asset_id,
            "symbol": self.symbol,
            "name": self.name,
            "kind": self.kind,
            "signal_type": self.signal_type,
            "severity": self.severity,
            "score": round(float(self.score), 4),
            "headline": self.headline,
            "facts": [f.to_dict() for f in self.facts],
            "thresholds": self.thresholds,
        }


__all__ = [
    "ASSET_KINDS",
    "AnalysisResult",
    "AssetRecord",
    "BarRecord",
    "Evidence",
    "Fact",
    "FilingRecord",
    "Interpretation",
    "NewsRecord",
    "ProviderOutcome",
    "QuoteRecord",
    "Signal",
    "canonical_url",
    "from_epoch",
    "hash_text",
    "normalize_title",
    "parse_iso",
    "slugify",
    "to_epoch",
    "to_iso",
    "utcnow",
]
