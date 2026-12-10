"""Shaping stored rows into API payloads.

Reads stay flat and explicit. Every analysis payload keeps ``facts`` (verified)
and ``interpretation`` (AI) in separate keys, and repeats the disclaimer, so a
consumer cannot accidentally merge the two.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from marketpulse.domain import from_epoch, to_iso
from marketpulse.spider.extract import reading_view


def iso(ts: Optional[int]) -> Optional[str]:
    if not ts:
        return None
    return to_iso(from_epoch(int(ts)))


def asset_payload(asset: Dict[str, Any], quote: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    payload = {
        "id": asset["id"],
        "symbol": asset["symbol"],
        "name": asset["name"],
        "kind": asset["kind"],
        "provider": asset.get("provider"),
        "currency": asset.get("currency"),
        "exchange": asset.get("exchange"),
        "sector": asset.get("sector"),
        "cik": asset.get("cik"),
    }
    if quote:
        payload["quote"] = quote_payload(quote)
    return payload


def quote_payload(quote: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "price": quote.get("price"),
        "volume": quote.get("volume"),
        "change_pct": quote.get("change_pct"),
        "market_cap": quote.get("market_cap"),
        "source": quote.get("source"),
        "observed_at": iso(quote.get("source_ts")),
        "fetched_at": quote.get("fetched_at"),
    }


def bar_payload(bar: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "t": iso(bar.get("ts")),
        "ts": bar.get("ts"),
        "open": bar.get("open"),
        "high": bar.get("high"),
        "low": bar.get("low"),
        "close": bar.get("close"),
        "volume": bar.get("volume"),
    }


def news_payload(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row.get("id"),
        "source": row.get("source"),
        "category": row.get("category"),
        "title": row.get("title"),
        "url": row.get("url"),
        "summary": row.get("summary"),
        "author": row.get("author"),
        "published_at": iso(row.get("published_ts")),
        "fetched_at": row.get("fetched_at"),
        "sentiment": {
            "score": row.get("sentiment"),
            "label": row.get("sentiment_label"),
            "method": row.get("sentiment_method"),
        },
        "tags": row.get("tags") or [],
        "symbols": row.get("symbols") or [],
    }


def analysis_payload(row: Dict[str, Any], include_facts: bool = True) -> Dict[str, Any]:
    payload = {
        "id": row.get("id"),
        "asset_id": row.get("asset_id"),
        "symbol": row.get("symbol"),
        "name": row.get("name"),
        "kind": row.get("kind"),
        "status": row.get("status"),
        "verdict": row.get("verdict"),
        "confidence": row.get("confidence"),
        "horizon": row.get("horizon"),
        "generated_at": row.get("generated_at"),
        "data_as_of": row.get("data_as_of"),
        "model": row.get("model"),
        "prompt_version": row.get("prompt_version"),
        "notes": row.get("notes") or [],
        "error": row.get("error"),
        "interpretation": row.get("interpretation"),
        "ai_generated": bool(row.get("interpretation")),
        "disclaimer": (
            "Research output only, not investment advice. Facts are computed from stored "
            "data and can be delayed or incomplete; AI interpretation can be wrong."
        ),
    }
    if include_facts:
        payload["facts"] = row.get("facts") or []
        payload["evidence"] = row.get("evidence") or []
    return payload


def analysis_summary(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    return {
        "id": row.get("id"),
        "verdict": row.get("verdict"),
        "confidence": row.get("confidence"),
        "status": row.get("status"),
        "generated_at": row.get("generated_at"),
        "data_as_of": row.get("data_as_of"),
        "has_ai_interpretation": bool(row.get("interpretation")),
        "model": row.get("model"),
    }


def opportunity_payload(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row.get("id"),
        "asset_id": row.get("asset_id"),
        "symbol": row.get("symbol"),
        "name": row.get("name"),
        "kind": row.get("kind"),
        "signal_type": row.get("signal_type"),
        "severity": row.get("severity"),
        "score": row.get("score"),
        "headline": row.get("headline"),
        "facts": row.get("facts") or [],
        "thresholds": row.get("thresholds") or {},
        "created_at": row.get("created_at"),
        "run_id": row.get("run_id"),
    }


def provider_payload(
    info: Dict[str, Any], quota: Optional[Dict[str, Any]], last_run: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    return {
        **info,
        "quota": quota,
        "last_run": last_run,
    }


def filing_payload(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row.get("id"),
        "form_type": row.get("form_type"),
        "filed_at": iso(row.get("filed_ts")),
        "title": row.get("title"),
        "url": row.get("url"),
        "accession": row.get("accession"),
        "source": row.get("source"),
    }


def reading_payload(
    page_id: Any,
    text: Optional[str],
    findings: Optional[list] = None,
) -> Optional[Dict[str, Any]]:
    """Reading projection for one stored page, grounded in its own findings."""
    if not (text or "").strip():
        return None
    quotes = []
    for finding in findings or []:
        evidence = finding.get("evidence") or {}
        if str(evidence.get("page_id") or "") != str(page_id):
            continue
        quote = str(finding.get("quote") or "").strip()
        if quote:
            quotes.append({"finding_id": finding.get("id"), "quote": quote})
    return reading_view(text or "", quotes)
