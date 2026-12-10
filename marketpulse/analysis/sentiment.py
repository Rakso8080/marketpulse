"""Deterministic, auditable headline sentiment.

A hand-built finance lexicon, not a model. The value of this module is that it is
inspectable: every score can be traced to the words that produced it, which is
exactly what an "evidence" requirement demands. It is also knowingly crude —
negation, sarcasm and context are handled only in the shallowest way, so the
output is labelled ``lexicon-v1`` everywhere it is stored.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Sequence, Tuple

METHOD = "lexicon-v1"

# Weights are deliberately small integers so a score can be explained by hand.
_LEXICON: Dict[str, float] = {
    # Positive corporate / market events
    "beat": 1.2, "beats": 1.2, "record": 0.6, "surge": 1.0, "surges": 1.0, "soar": 1.2,
    "soars": 1.2, "rally": 0.9, "rallies": 0.9, "jump": 0.8, "jumps": 0.8, "gain": 0.6,
    "gains": 0.6, "upgrade": 1.2, "upgraded": 1.2, "outperform": 1.0, "buyback": 0.8,
    "dividend": 0.4, "profit": 0.7, "profits": 0.7, "growth": 0.6, "expansion": 0.6,
    "approval": 0.8, "approved": 0.8, "partnership": 0.6, "adoption": 0.7,
    "breakthrough": 0.9, "bullish": 1.0, "optimistic": 0.7, "strong": 0.6,
    "positive": 0.6, "recovery": 0.7, "rebound": 0.8, "inflow": 0.7, "inflows": 0.7,
    "milestone": 0.5, "wins": 0.7, "awarded": 0.5, "raises": 0.5, "raised": 0.5,
    "buy": 0.4, "accumulate": 0.5, "undervalued": 0.8, "upside": 0.8,
    # Negative corporate / market events
    "miss": -1.1, "misses": -1.1, "plunge": -1.2, "plunges": -1.2, "plummet": -1.2,
    "crash": -1.3, "crashes": -1.3, "tumble": -0.9, "tumbles": -0.9, "drop": -0.6,
    "drops": -0.6, "fall": -0.6, "falls": -0.6, "decline": -0.6, "declines": -0.6,
    "downgrade": -1.2, "downgraded": -1.2, "underperform": -1.0, "loss": -0.9,
    "losses": -0.9, "lawsuit": -1.0, "probe": -0.9, "investigation": -0.9,
    "charges": -0.8, "fraud": -1.4, "bankruptcy": -1.5, "default": -1.3,
    "layoffs": -0.9, "recall": -0.8, "hack": -1.4, "hacked": -1.4, "exploit": -1.1,
    "breach": -1.1, "warning": -0.8, "warns": -0.9, "cut": -0.7, "cuts": -0.7,
    "slash": -0.8, "slashes": -0.8, "weak": -0.7, "weakness": -0.7, "bearish": -1.0,
    "selloff": -1.0, "sell-off": -1.0, "outflow": -0.7, "outflows": -0.7,
    "overvalued": -0.8, "downside": -0.7, "recession": -1.1, "inflation": -0.4,
    "delay": -0.5, "delays": -0.5, "halt": -0.8, "halts": -0.8, "suspend": -0.9,
    "delisting": -1.2, "subpoena": -1.1, "settlement": -0.4, "short": -0.3,
    "dilution": -0.7, "insolvency": -1.4,
    # Macro tone
    "stimulus": 0.7, "easing": 0.5, "dovish": 0.4, "hawkish": -0.4,
    "hike": -0.5, "hikes": -0.5, "tightening": -0.6, "uncertainty": -0.5,
    "volatility": -0.3, "risk": -0.3, "risks": -0.3, "conflict": -0.7,
    "sanctions": -0.8, "tariff": -0.6, "tariffs": -0.6, "slowdown": -0.8,
    "contraction": -1.0, "downturn": -1.0, "uncertain": -0.5, "stable": 0.2,
    "resilient": 0.6, "cooling": -0.2,
}

_PHRASES: Dict[str, float] = {
    "record high": 1.3,
    "all-time high": 1.2,
    "record low": -1.2,
    "short squeeze": 0.9,
    "profit warning": -1.2,
    "guidance cut": -1.2,
    "raises guidance": 1.1,
    "beats estimates": 1.3,
    "misses estimates": -1.3,
    "rate hike": -0.7,
    "rate cut": 0.8,
    "class action": -0.9,
    "insider buying": 0.7,
    "insider selling": -0.6,
    "mass layoffs": -1.2,
    "supply chain": -0.2,
    "data breach": -1.2,
    "going concern": -1.4,
    "share repurchase": 0.8,
    "better than expected": 1.1,
    "worse than expected": -1.1,
    "beat expectations": 1.1,
    "missed expectations": -1.1,
}

_NEGATORS = {"not", "no", "never", "without", "fails", "failed", "unlikely", "denies", "denied", "isn't", "wasn't", "won't", "cannot"}
_INTENSIFIERS = {"very", "sharply", "significantly", "massive", "hugely", "extremely", "record"}
_TOKEN_RE = re.compile(r"[a-z0-9'-]+")


@dataclass
class SentimentResult:
    score: float
    label: str
    method: str = METHOD
    positive_hits: int = 0
    negative_hits: int = 0
    matches: List[Dict[str, Any]] = field(default_factory=list)
    tokens: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "score": round(self.score, 4),
            "label": self.label,
            "method": self.method,
            "positive_hits": self.positive_hits,
            "negative_hits": self.negative_hits,
            "matches": self.matches,
            "tokens": self.tokens,
        }


def _label(score: float) -> str:
    if score >= 0.15:
        return "positive"
    if score <= -0.15:
        return "negative"
    return "neutral"


def score_text(*parts: Any) -> SentimentResult:
    text = " ".join(str(p) for p in parts if p)
    lowered = text.lower()
    tokens = _TOKEN_RE.findall(lowered)
    if not tokens:
        return SentimentResult(score=0.0, label="neutral", tokens=0)

    raw = 0.0
    matches: List[Dict[str, Any]] = []
    positive = 0
    negative = 0

    for phrase, weight in _PHRASES.items():
        if phrase in lowered:
            raw += weight
            matches.append({"term": phrase, "weight": weight, "kind": "phrase"})
            if weight > 0:
                positive += 1
            else:
                negative += 1

    for index, token in enumerate(tokens):
        weight = _LEXICON.get(token)
        if not weight:
            continue
        modifier = 1.0
        negated = False
        for back in range(1, 4):
            if index - back < 0:
                break
            previous = tokens[index - back]
            if previous in _NEGATORS:
                negated = True
                break
            if previous in _INTENSIFIERS:
                modifier = 1.35
        applied = weight * modifier
        if negated:
            applied *= -0.8
        raw += applied
        matches.append(
            {
                "term": token,
                "weight": round(applied, 3),
                "kind": "negated" if negated else "token",
            }
        )
        if applied > 0:
            positive += 1
        elif applied < 0:
            negative += 1

    # Squash to (-1, 1) while keeping the scale of a single strong headline
    # meaningful. Identical text always yields an identical score.
    score = math.tanh(raw / 3.0) if raw else 0.0
    return SentimentResult(
        score=score,
        label=_label(score),
        positive_hits=positive,
        negative_hits=negative,
        matches=matches[:25],
        tokens=len(tokens),
    )


def aggregate(scores: Sequence[float]) -> Dict[str, Any]:
    clean = [float(s) for s in scores if s is not None]
    if not clean:
        return {"items": 0, "average": None, "positive": 0, "negative": 0, "neutral": 0}
    return {
        "items": len(clean),
        "average": round(sum(clean) / len(clean), 4),
        "positive": sum(1 for s in clean if s >= 0.15),
        "negative": sum(1 for s in clean if s <= -0.15),
        "neutral": sum(1 for s in clean if -0.15 < s < 0.15),
    }


def label_for(score: float) -> str:
    return _label(score)


def lexicon_size() -> int:
    return len(_LEXICON) + len(_PHRASES)
