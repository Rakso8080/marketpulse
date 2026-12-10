"""SEC EDGAR: company filings for US-listed issuers.

SEC's acceptable-use policy requires a descriptive ``User-Agent`` containing a
contact address, so this provider stays unavailable until ``SEC_USER_AGENT`` is
set. That is deliberate: sending anonymous automated traffic to sec.gov is not
something MarketPulse will do.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from marketpulse.domain import FilingRecord, to_epoch
from marketpulse.logging_setup import get_logger
from marketpulse.providers.base import BaseProvider
from marketpulse.providers.http import FetchError

log = get_logger("marketpulse.provider.sec")

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{}.json"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{document}"

INTERESTING_FORMS = {
    "10-K",
    "10-Q",
    "8-K",
    "20-F",
    "40-F",
    "6-K",
    "S-1",
    "424B4",
    "DEF 14A",
    "SC 13D",
    "SC 13G",
}


class SecEdgarProvider(BaseProvider):
    slug = "sec"
    name = "SEC EDGAR"
    category = "filings"
    requires_key = False
    docs_url = "https://www.sec.gov/developer"

    def availability(self) -> Tuple[bool, Optional[str]]:
        agent = (self.settings.sec_user_agent or "").strip()
        if not agent:
            return False, (
                "SEC_USER_AGENT is not set. EDGAR requires a contact address, e.g. "
                "'MarketPulse/0.1 your-email@example.com'."
            )
        if "@" not in agent:
            return False, (
                "SEC_USER_AGENT must include a contact email address "
                "(SEC acceptable-use policy)."
            )
        return super().availability()

    def limits(self) -> tuple:
        return (
            "SEC asks for at most 10 requests/second and a descriptive User-Agent with contact.",
            "MarketPulse self-limits to 30 requests/minute and caches for an hour.",
            "Only public filings are read; no paywalled or authenticated content is used.",
        )

    def notes(self) -> tuple:
        return (
            "Filings are metadata + links to sec.gov; documents are not mirrored.",
            "Requires SEC_USER_AGENT containing a contact email.",
        )

    def company_tickers(self) -> Dict[str, Dict[str, Any]]:
        """Ticker -> {cik, title}. Cached for a week; it is a ~1 MB JSON file."""
        payload = self.fetcher.get_json(
            self.slug,
            TICKERS_URL,
            ttl=self.settings.cache_ttls.get("company_tickers", 604800),
        )
        if not isinstance(payload, dict):
            raise FetchError("SEC company_tickers.json had an unexpected shape", provider=self.slug)
        mapping: Dict[str, Dict[str, Any]] = {}
        for entry in payload.values():
            if not isinstance(entry, dict):
                continue
            ticker = str(entry.get("ticker") or "").strip().upper()
            cik = entry.get("cik_str")
            if not ticker or cik is None:
                continue
            mapping[ticker] = {
                "cik": str(int(cik)).zfill(10),
                "title": entry.get("title") or ticker,
            }
        return mapping

    def resolve_cik(self, ticker: str) -> Optional[str]:
        return (self.company_tickers().get(ticker.upper()) or {}).get("cik")

    def filings(self, cik: str, limit: int = 15) -> List[FilingRecord]:
        self.require_available()
        padded = str(cik).strip().zfill(10)
        payload = self.fetcher.get_json(
            self.slug,
            SUBMISSIONS_URL.format(padded),
            ttl=self.settings.cache_ttls.get("sec", 3600),
        )
        if not isinstance(payload, dict):
            raise FetchError("SEC submissions response had an unexpected shape", provider=self.slug)
        name = payload.get("name") or padded
        recent = (payload.get("filings") or {}).get("recent") or {}
        accs = recent.get("accessionNumber") or []
        forms = recent.get("form") or []
        dates = recent.get("filingDate") or []
        docs = recent.get("primaryDocument") or []
        descriptions = recent.get("primaryDocDescription") or []

        records: List[FilingRecord] = []
        for index, accession in enumerate(accs):
            if len(records) >= limit:
                break
            form = str(forms[index]) if index < len(forms) else ""
            if form not in INTERESTING_FORMS:
                continue
            filed = str(dates[index]) if index < len(dates) else ""
            document = str(docs[index]) if index < len(docs) and docs[index] else ""
            description = (
                str(descriptions[index]) if index < len(descriptions) and descriptions[index] else ""
            )
            accession = str(accession)
            filed_ts: Optional[int] = None
            try:
                filed_ts = to_epoch(
                    datetime.strptime(filed, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                )
            except ValueError:
                filed_ts = None
            cik_int = str(int(padded))
            url = ARCHIVE_URL.format(
                cik=cik_int, accession=accession.replace("-", ""), document=document
            )
            if not document:
                url = "https://www.sec.gov/Archives/edgar/data/{}/{}/".format(
                    cik_int, accession.replace("-", "")
                )
            title = "{} — {}".format(form, description or name)
            records.append(
                FilingRecord(
                    cik=padded,
                    accession=accession,
                    form_type=form,
                    filed_ts=filed_ts,
                    title=title.strip(),
                    url=url,
                    symbol=None,
                )
            )
        return records
