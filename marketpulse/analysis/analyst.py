"""The analyst: deterministic facts first, model commentary second.

Pipeline for one asset:

    stored bars + quote + news + filings
        -> technical indicators and lexicon sentiment   (VERIFIED)
        -> rule-based verdict + data-quality confidence   (DERIVED, documented)
        -> optional Ollama explanation that may only cite those facts (AI)

The two halves are stored in separate columns. If Ollama is missing the analysis
still completes; it is marked ``degraded`` so nobody mistakes facts-only output
for a full report.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from marketpulse.analysis import indicators as ta
from marketpulse.analysis.ollama import OllamaClient, OllamaStatus, OllamaUnavailable
from marketpulse.config import Settings
from marketpulse.db.repositories import Repositories
from marketpulse.domain import (
    AnalysisResult,
    Evidence,
    Fact,
    Interpretation,
    from_epoch,
    to_iso,
    utcnow,
)
from marketpulse.logging_setup import get_logger

log = get_logger("marketpulse.analyst")

PROMPT_VERSION = "analyst-v1"
DISCLAIMER = (
    "Research output only. Not investment advice. Facts are computed from stored "
    "market data and may be delayed or incomplete; AI text can be wrong. Nothing "
    "here is a prediction or a guarantee."
)

_SYSTEM_PROMPT = """You are the interpretation layer of MarketPulse, a local research tool.
You are given a JSON object of VERIFIED FACTS computed from stored market data.

Rules:
1. Use ONLY the numbers present in the facts. Never invent, extrapolate or estimate a price,
   percentage, date or target.
2. Cite fact keys (for example "trend.direction") for every claim that rests on a number.
3. Separate observation from speculation. No price targets, no "will", no guarantees.
4. Be concise and skeptical. If the evidence is thin or contradictory, say so.
5. Return ONLY this JSON shape:
{"summary": string,
 "drivers": [{"fact_key": string, "commentary": string}],
 "risks": [string],
 "what_would_change_view": [string],
 "caveats": [string]}
"""


def _round(value: Any, digits: int = 4) -> Any:
    if isinstance(value, float):
        return round(value, digits)
    return value


def _source_url(asset: Dict[str, Any]) -> Optional[str]:
    provider = (asset.get("provider") or "").lower()
    if provider == "coingecko" and asset.get("external_id"):
        return "https://www.coingecko.com/en/coins/{}".format(asset["external_id"])
    if provider == "alphavantage":
        return "https://www.alphavantage.co/query?function=TIME_SERIES_DAILY&symbol={}".format(
            asset.get("symbol")
        )
    return None


def _as_of(ts: Optional[int]) -> str:
    moment = from_epoch(ts) if ts else None
    return to_iso(moment)


class AnalysisEngine:
    def __init__(
        self,
        settings: Settings,
        repos: Repositories,
        ollama: Optional[OllamaClient] = None,
    ):
        self.settings = settings
        self.repos = repos
        self.ollama = ollama or OllamaClient(settings)

    # -- public -------------------------------------------------------------
    def analyze_asset(self, asset_id: int, include_ai: bool = True) -> AnalysisResult:
        started = time.perf_counter()
        asset = self.repos.assets.get(asset_id)
        if not asset:
            raise ValueError("asset {} not found".format(asset_id))

        bars = self.repos.prices.bars(asset_id, limit=260)
        quote = self.repos.prices.quote(asset_id)
        now = int(datetime.now(timezone.utc).timestamp())
        news = self.repos.news.list(limit=25, asset_id=asset_id, since_ts=now - 30 * 86400)
        filings = self.repos.filings.for_asset(asset_id, limit=10)

        result = AnalysisResult(asset_id=asset_id, status="ok", horizon="swing")
        source_url = _source_url(asset)

        if not bars and not quote and not news:
            result.status = "failed"
            result.verdict = "insufficient_data"
            result.confidence = 0.0
            result.error = "no stored market data for this asset"
            result.notes.append("Run a sync or a manual research request to collect data first.")
            result.duration_ms = int((time.perf_counter() - started) * 1000)
            return result

        indicators = ta.compute(bars) if bars else None
        facts: List[Fact] = []
        evidence: List[Evidence] = []
        notes: List[str] = []

        price_evidence = Evidence(
            source=asset.get("provider") or "stored",
            as_of=_as_of((quote or {}).get("source_ts") or (bars[-1]["ts"] if bars else None)),
            description="latest stored quote for {}".format(asset["symbol"]),
            url=source_url,
        )

        if quote:
            facts.append(
                Fact(
                    key="price.last",
                    label="Last price",
                    value=_round(quote["price"]),
                    unit=asset.get("currency") or "USD",
                    formula="stored latest quote from {}".format(quote.get("source")),
                    evidence=(price_evidence,),
                )
            )
            facts.append(
                Fact(
                    key="price.change_24h_pct",
                    label="24h change",
                    value=_round(quote.get("change_pct"), 3),
                    unit="%",
                    formula="provider-reported 24h change",
                    evidence=(price_evidence,),
                )
            )
            evidence.append(price_evidence)
            age_hours = max(0.0, (now - int(quote.get("source_ts") or now)) / 3600.0)
            if age_hours > 36:
                notes.append(
                    "Latest quote is {:.0f}h old; treat price-derived facts as stale.".format(age_hours)
                )
        elif bars:
            facts.append(
                Fact(
                    key="price.last",
                    label="Last close",
                    value=_round(bars[-1]["close"]),
                    unit=asset.get("currency") or "USD",
                    formula="close of most recent stored daily bar",
                    evidence=(
                        Evidence(
                            source=asset.get("provider") or "stored",
                            as_of=_as_of(bars[-1]["ts"]),
                            description="daily close",
                            url=source_url,
                        ),
                    ),
                )
            )

        if indicators:
            bar_evidence = Evidence(
                source=asset.get("provider") or "stored",
                as_of=_as_of(indicators.last_ts),
                description="{} daily bars, {} to {}".format(
                    indicators.bars, _as_of(indicators.first_ts), _as_of(indicators.last_ts)
                ),
                url=source_url,
            )
            facts.extend(self._technical_facts(indicators, bar_evidence, asset))
            evidence.append(bar_evidence)
            if indicators.bars < 50:
                notes.append(
                    "Only {} daily bars stored; 50+ are recommended before trusting trend signals.".format(
                        indicators.bars
                    )
                )

        sentiment = self.repos.news.sentiment_summary(asset_id=asset_id, since_ts=now - 30 * 86400)
        if sentiment["items"]:
            news_evidence = [
                Evidence(
                    source=item.get("source") or "news",
                    as_of=_as_of(item.get("published_ts")),
                    description=item.get("title") or "",
                    url=item.get("url"),
                )
                for item in news[:6]
            ]
            facts.append(
                Fact(
                    key="sentiment.average",
                    label="News sentiment (30d)",
                    value=sentiment["average"],
                    unit="score (-1..1)",
                    formula="tanh(sum(lexicon weights)/3) averaged over {} matched headlines".format(
                        sentiment["items"]
                    ),
                    evidence=tuple(news_evidence),
                )
            )
            facts.append(
                Fact(
                    key="sentiment.distribution",
                    label="Headline tone split",
                    value={
                        "positive": sentiment["positive"],
                        "negative": sentiment["negative"],
                        "neutral": sentiment["neutral"],
                    },
                    unit="headlines",
                    formula="counts of lexicon-v1 scores >=0.15 / <=-0.15",
                    evidence=tuple(news_evidence[:3]),
                )
            )
            evidence.extend(news_evidence[:6])
        else:
            notes.append("No matched news in the last 30 days; sentiment is unavailable.")

        if filings:
            latest = filings[0]
            filing_evidence = Evidence(
                source="SEC EDGAR",
                as_of=_as_of(latest.get("filed_ts")),
                description=latest.get("title") or latest.get("form_type") or "filing",
                url=latest.get("url"),
            )
            facts.append(
                Fact(
                    key="filings.recent_count",
                    label="SEC filings stored",
                    value=len(filings),
                    unit="filings",
                    formula="stored filings for this CIK, newest first",
                    evidence=(filing_evidence,),
                )
            )
            facts.append(
                Fact(
                    key="filings.latest_form",
                    label="Latest SEC form",
                    value="{} · {}".format(
                        latest.get("form_type"), _as_of(latest.get("filed_ts")).split("T")[0]
                    ),
                    formula="most recent stored filing",
                    evidence=(filing_evidence,),
                )
            )
            evidence.append(filing_evidence)
        elif asset.get("kind") in ("stock", "etf"):
            notes.append(
                "No SEC filings stored. Set SEC_USER_AGENT (with a contact email) and sync filings."
            )

        facts.append(
            Fact(
                key="data.coverage",
                label="Stored data coverage",
                value={
                    "daily_bars": len(bars),
                    "news_30d": len(news),
                    "filings": len(filings),
                    "quote": bool(quote),
                },
                formula="row counts in the local database at analysis time",
            )
        )

        verdict, confidence, risk_flags = self._verdict(indicators, sentiment, facts)
        if risk_flags:
            facts.append(
                Fact(
                    key="risk.flags",
                    label="Risk flags",
                    value=risk_flags,
                    formula="threshold checks over computed indicators and sentiment",
                    evidence=tuple(evidence[:4]),
                )
            )

        result.facts = facts
        result.evidence = self._dedupe_evidence(evidence)
        result.verdict = verdict
        result.confidence = confidence
        result.data_as_of = self._data_as_of(quote, indicators, news, filings)
        result.notes.extend(notes)

        if not bars or (indicators and indicators.bars < 20):
            result.status = "degraded"

        if include_ai:
            interpretation, ai_note = self._interpret(asset, facts, indicators, sentiment)
            if interpretation:
                result.interpretation = interpretation
                result.model = interpretation.model
                result.prompt_version = interpretation.prompt_version
            if ai_note:
                result.notes.append(ai_note)
                if result.status == "ok":
                    result.status = "degraded"
        else:
            result.notes.append("AI interpretation skipped for this request.")

        result.duration_ms = int((time.perf_counter() - started) * 1000)
        return result

    # -- facts --------------------------------------------------------------
    def _technical_facts(
        self, ind: ta.Indicators, evidence: Evidence, asset: Dict[str, Any]
    ) -> List[Fact]:
        def fact(key: str, label: str, value: Any, unit: Optional[str], formula: str) -> Fact:
            return Fact(
                key=key,
                label=label,
                value=_round(value),
                unit=unit,
                formula=formula,
                evidence=(evidence,),
            )

        facts = [
            fact("price.change_5d_pct", "5-day change", ind.change_5d_pct, "%", "(close/last 5 bars ago - 1) * 100"),
            fact("price.change_20d_pct", "20-day change", ind.change_20d_pct, "%", "(close/last 20 bars ago - 1) * 100"),
            fact("trend.direction", "Trend classification", ind.trend, None,
                 "close > SMA20 > SMA50 and 20-bar slope > 0 => up; inverse => down"),
            fact("indicator.sma20", "SMA 20", ind.sma20, asset.get("currency") or "USD", "mean of last 20 closes"),
            fact("indicator.sma50", "SMA 50", ind.sma50, asset.get("currency") or "USD", "mean of last 50 closes"),
            fact("indicator.rsi14", "RSI 14", ind.rsi14, "index 0-100", "Wilder's RSI over 14 periods"),
            fact("indicator.macd_histogram", "MACD histogram", ind.macd_histogram, None,
                 "EMA12 - EMA26, minus its 9-period EMA signal"),
            fact("indicator.atr14_pct", "ATR 14 (% of price)", ind.atr_pct, "%",
                 "Wilder ATR(14) divided by last close"),
            fact("indicator.bollinger_percent_b", "Bollinger %B", ind.bb_percent_b, "0..1",
                 "(close - lower band) / (upper - lower), 20 periods, 2 sigma"),
            fact("indicator.volatility_30d_annualized_pct", "30d annualised volatility",
                 ind.volatility_30d_annualized_pct, "%",
                 "stdev(log returns, 30) * sqrt(365) for crypto, sqrt(252) otherwise, * 100"),
            fact("indicator.max_drawdown_90d_pct", "Max drawdown (90d)", ind.max_drawdown_90d_pct, "%",
                 "worst peak-to-trough decline over the last 90 closes"),
            fact("indicator.range_position_90d", "Position in 90d range", ind.range_position_90d, "0..1",
                 "(close - 90d low) / (90d high - 90d low)"),
            fact("indicator.volume_zscore", "Volume z-score", ind.volume_zscore, "sigma",
                 "(latest volume - mean of prior 20) / stdev of prior 20"),
        ]
        if ind.sma_cross:
            facts.append(
                fact(
                    "indicator.sma_cross",
                    "SMA20/SMA50 crossover",
                    ind.sma_cross,
                    None,
                    "fast SMA crossing slow SMA within the last 5 bars",
                )
            )
        return facts

    # -- judgement ----------------------------------------------------------
    def _verdict(
        self,
        ind: Optional[ta.Indicators],
        sentiment: Dict[str, Any],
        facts: Sequence[Fact],
    ) -> Tuple[str, float, List[str]]:
        """A transparent additive score with a documented confidence measure."""
        if not ind or ind.bars < 15 or ind.last_close is None:
            return "insufficient_data", 0.1, []

        score = 0.0
        if ind.trend == "up":
            score += 1.0
        elif ind.trend == "down":
            score -= 1.0
        else:
            score += 0.0

        if ind.rsi14 is not None:
            if ind.rsi14 < 30:
                score += 0.5
            elif ind.rsi14 > 70:
                score -= 0.5

        if ind.macd_histogram is not None:
            score += 0.5 if ind.macd_histogram > 0 else -0.5

        if ind.sma50 is not None:
            score += 0.5 if ind.last_close > ind.sma50 else -0.5

        average_sentiment = sentiment.get("average")
        if average_sentiment is not None and sentiment.get("items", 0) >= self.settings.scanner.sentiment_min_items:
            if average_sentiment >= 0.15:
                score += 0.5
            elif average_sentiment <= -0.15:
                score -= 0.5

        if ind.sma_cross == "bullish_cross":
            score += 0.5
        elif ind.sma_cross == "bearish_cross":
            score -= 0.5

        normalised = score / 3.5
        if normalised >= 0.25:
            verdict = "bullish"
        elif normalised <= -0.25:
            verdict = "bearish"
        else:
            verdict = "neutral"

        completeness = 0.0
        if ind.bars >= 200:
            completeness += 0.35
        elif ind.bars >= 50:
            completeness += 0.3
        elif ind.bars >= 20:
            completeness += 0.15
        if sentiment.get("items", 0) >= 5:
            completeness += 0.15
        elif sentiment.get("items", 0) >= 1:
            completeness += 0.08
        coverage = next((f for f in facts if f.key == "data.coverage"), None)
        if coverage and (coverage.value or {}).get("quote"):
            completeness += 0.1
        if coverage and (coverage.value or {}).get("filings"):
            completeness += 0.05

        agreement = min(1.0, abs(normalised)) * 0.25
        confidence = round(min(0.85, 0.15 + completeness + agreement), 2)

        risk_flags: List[str] = []
        if ind.volatility_30d_annualized_pct is not None and ind.volatility_30d_annualized_pct >= 80:
            risk_flags.append(
                "annualised volatility {:.0f}%".format(ind.volatility_30d_annualized_pct)
            )
        if ind.rsi14 is not None and ind.rsi14 >= 70:
            risk_flags.append("RSI {:.0f} (overbought)".format(ind.rsi14))
        if ind.rsi14 is not None and ind.rsi14 <= 30:
            risk_flags.append("RSI {:.0f} (oversold)".format(ind.rsi14))
        if ind.max_drawdown_90d_pct is not None and ind.max_drawdown_90d_pct <= -25:
            risk_flags.append("90d drawdown {:.0f}%".format(ind.max_drawdown_90d_pct))
        if ind.volume_zscore is not None and abs(ind.volume_zscore) >= 3:
            risk_flags.append("unusual volume ({:.1f} sigma)".format(ind.volume_zscore))
        if average_sentiment is not None and average_sentiment <= -0.15:
            risk_flags.append("negative news tone ({:.2f})".format(average_sentiment))
        return verdict, confidence, risk_flags

    # -- AI -----------------------------------------------------------------
    def _interpret(
        self,
        asset: Dict[str, Any],
        facts: Sequence[Fact],
        indicators: Optional[ta.Indicators],
        sentiment: Dict[str, Any],
    ) -> Tuple[Optional[Interpretation], Optional[str]]:
        status: OllamaStatus = self.ollama.status()
        if not status.available:
            return None, "AI interpretation unavailable: {}".format(status.reason)

        payload = {
            "asset": {
                "symbol": asset.get("symbol"),
                "name": asset.get("name"),
                "kind": asset.get("kind"),
                "currency": asset.get("currency"),
            },
            "facts": [
                {
                    "key": f.key,
                    "label": f.label,
                    "value": f.value,
                    "unit": f.unit,
                }
                for f in facts
            ],
            "news_sentiment": sentiment,
            "instructions": "Explain what the facts show. Cite fact keys. No price targets.",
        }
        prompt = json.dumps(payload, separators=(",", ":"), default=str)
        try:
            raw = self.ollama.generate_json(status.model or "", _SYSTEM_PROMPT, prompt)
        except OllamaUnavailable as exc:
            return None, "AI interpretation unavailable: {}".format(exc)

        known = {f.key for f in facts}
        cited: List[str] = []
        drivers_text: List[str] = []
        for driver in raw.get("drivers") or []:
            if not isinstance(driver, dict):
                continue
            key = str(driver.get("fact_key") or "").strip()
            commentary = str(driver.get("commentary") or "").strip()
            if not commentary:
                continue
            if key and key not in known:
                # A citation to a fact we never supplied is a hallucination signal.
                drivers_text.append("- (uncited) {}".format(commentary))
                continue
            if key:
                cited.append(key)
                drivers_text.append("- [{}] {}".format(key, commentary))
            else:
                drivers_text.append("- {}".format(commentary))

        caveats = [str(c) for c in (raw.get("caveats") or []) if str(c).strip()][:5]
        if raw.get("_unstructured"):
            caveats.append("The local model returned unstructured text; it was stored verbatim.")
        caveats.append("AI-generated interpretation, not investment advice.")

        sections = [str(raw.get("summary") or "").strip()]
        if drivers_text:
            sections.append("Key drivers:\n" + "\n".join(drivers_text))
        risks = [str(r).strip() for r in (raw.get("risks") or []) if str(r).strip()]
        if risks:
            sections.append("Risks noted by the model:\n" + "\n".join("- " + r for r in risks))
        changes = [
            str(c).strip() for c in (raw.get("what_would_change_view") or []) if str(c).strip()
        ]
        if changes:
            sections.append(
                "What would change this view:\n" + "\n".join("- " + c for c in changes)
            )
        text = "\n\n".join(section for section in sections if section)
        if not text:
            return None, "AI interpretation unavailable: model returned no usable text"

        return (
            Interpretation(
                text=text,
                model=status.model or "unknown",
                prompt_version=PROMPT_VERSION,
                generated_at=to_iso(utcnow()),
                cited_fact_keys=tuple(dict.fromkeys(cited)),
                caveats=tuple(caveats),
            ),
            None,
        )

    # -- helpers ------------------------------------------------------------
    @staticmethod
    def _dedupe_evidence(items: Sequence[Evidence]) -> List[Evidence]:
        seen = set()
        out: List[Evidence] = []
        for item in items:
            key = (item.source, item.as_of, item.url)
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
        return out

    @staticmethod
    def _data_as_of(
        quote: Optional[Dict[str, Any]],
        indicators: Optional[ta.Indicators],
        news: Sequence[Dict[str, Any]],
        filings: Sequence[Dict[str, Any]],
    ) -> str:
        stamps: List[int] = []
        if quote and quote.get("source_ts"):
            stamps.append(int(quote["source_ts"]))
        if indicators and indicators.last_ts:
            stamps.append(int(indicators.last_ts))
        for item in list(news)[:5]:
            if item.get("published_ts"):
                stamps.append(int(item["published_ts"]))
        for filing in list(filings)[:3]:
            if filing.get("filed_ts"):
                stamps.append(int(filing["filed_ts"]))
        if not stamps:
            return to_iso()
        return _as_of(max(stamps))
