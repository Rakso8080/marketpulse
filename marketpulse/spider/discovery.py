"""Primary-source discovery for spider missions.

Everything here is a *lookup*, not an opinion:

* SEC company tickers -> CIK -> submissions -> filing documents
* SEC XBRL company facts -> reported values with period and form
* configured RSS feeds -> headlines that mention the subject
* optional Exa search -> extra candidate URLs (only with a key)

All HTTP goes through :class:`CachedFetcher`, so rate limits, robots rules and
the cache behave exactly as they do for the rest of MarketPulse.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from marketpulse.config import Settings
from marketpulse.logging_setup import get_logger
from marketpulse.providers.http import CachedFetcher, FetchError, ProviderUnavailable
from marketpulse.providers.news import parse_feed

log = get_logger("marketpulse.spider.discovery")

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS = "https://data.sec.gov/submissions/CIK{cik}.json"
SEC_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
SEC_FULLTEXT = "https://efts.sec.gov/LATEST/search-index"
SEC_ARCHIVE = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{name}"
SEC_FILING_INDEX = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/index.json"

MATERIAL_FORMS = ("8-K", "10-Q", "10-K", "4", "SC 13D", "SC 13G", "S-1", "424B5")
PRESS_FORM_RE = re.compile(r"(ex.?99|exhibit.?99|press.?release|pr\d*\.htm)", re.IGNORECASE)


@dataclass
class Filing:
    cik: str
    accession: str
    form: str
    filed_at: str
    period: Optional[str]
    primary_document: str
    title: str
    url: str
    items: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cik": self.cik,
            "accession": self.accession,
            "form": self.form,
            "filed_at": self.filed_at,
            "period": self.period,
            "title": self.title,
            "url": self.url,
            "items": self.items,
        }


@dataclass
class Candidate:
    url: str
    title: str
    source: str
    snippet: str = ""
    published_at: Optional[str] = None
    symbol: Optional[str] = None
    domain: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "source": self.source,
            "snippet": self.snippet,
            "published_at": self.published_at,
            "symbol": self.symbol,
            "domain": self.domain,
        }


@dataclass
class Metric:
    key: str
    label: str
    value: float
    unit: str
    period: str
    form: str
    filed: str
    tag: str
    prior_value: Optional[float] = None
    prior_period: Optional[str] = None

    @property
    def growth_pct(self) -> Optional[float]:
        if self.prior_value in (None, 0) or self.value is None:
            return None
        try:
            return (float(self.value) - float(self.prior_value)) / abs(float(self.prior_value)) * 100.0
        except (TypeError, ValueError, ZeroDivisionError):
            return None

    def display(self) -> str:
        if self.unit in ("USD", "USD/shares"):
            if abs(self.value) >= 1_000_000_000:
                return "${:,.2f}B".format(self.value / 1_000_000_000)
            if abs(self.value) >= 1_000_000:
                return "${:,.1f}M".format(self.value / 1_000_000)
            return "${:,.2f}".format(self.value)
        if self.unit == "shares":
            return "{:,.0f} shares".format(self.value)
        return "{:,.4g}".format(self.value)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "value": self.value,
            "display": self.display(),
            "unit": self.unit,
            "period": self.period,
            "form": self.form,
            "filed": self.filed,
            "tag": self.tag,
            "prior_value": self.prior_value,
            "prior_period": self.prior_period,
            "growth_pct": self.growth_pct,
        }


# -- SEC lookups -------------------------------------------------------------
def cik_padded(cik: str) -> str:
    digits = re.sub(r"\D", "", str(cik or ""))
    return digits.zfill(10) if digits else ""


class SecDiscoverer:
    def __init__(self, settings: Settings, fetcher: CachedFetcher):
        self.settings = settings
        self.fetcher = fetcher
        self._tickers: Optional[Dict[str, Dict[str, Any]]] = None
        self._tickers_loaded_at: Optional[datetime] = None

    def ticker_map(self, refresh: bool = False) -> Dict[str, Dict[str, Any]]:
        if self._tickers is not None and not refresh:
            if self._tickers_loaded_at and datetime.now(timezone.utc) - self._tickers_loaded_at < timedelta(hours=12):
                return self._tickers
        payload = self.fetcher.get_json(
            "sec", SEC_TICKERS_URL, ttl=int(self.settings.cache_ttls.get("company_tickers", 604800))
        )
        mapping: Dict[str, Dict[str, Any]] = {}
        source = payload.values() if isinstance(payload, dict) else payload
        for item in source or []:
            if not isinstance(item, dict):
                continue
            ticker = str(item.get("ticker") or "").upper().strip()
            cik = cik_padded(str(item.get("cik_str") or ""))
            if not ticker or not cik:
                continue
            mapping[ticker] = {
                "ticker": ticker,
                "cik": cik,
                "title": str(item.get("title") or ticker).strip(),
            }
        if not mapping:
            raise FetchError("SEC company ticker list was empty", provider="sec", url=SEC_TICKERS_URL)
        self._tickers = mapping
        self._tickers_loaded_at = datetime.now(timezone.utc)
        return mapping

    def lookup_ticker(self, ticker: str) -> Optional[Dict[str, Any]]:
        key = (ticker or "").upper().strip()
        if not key:
            return None
        mapping = self.ticker_map()
        if key in mapping:
            return mapping[key]
        # Class shares such as BRK.B are listed as BRK-B.
        alternate = key.replace(".", "-")
        return mapping.get(alternate)

    def recent_filings(
        self,
        cik: str,
        *,
        forms: Sequence[str] = MATERIAL_FORMS,
        days: int = 180,
        limit: int = 12,
    ) -> List[Filing]:
        padded = cik_padded(cik)
        if not padded:
            return []
        payload = self.fetcher.get_json("sec", SEC_SUBMISSIONS.format(cik=padded), ttl=900)
        recent = ((payload or {}).get("filings") or {}).get("recent") or {}
        accessions = recent.get("accessionNumber") or []
        cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))
        wanted = {f.upper() for f in forms}
        out: List[Filing] = []
        for index, accession in enumerate(accessions):
            form = str(_at(recent, "form", index) or "")
            if wanted and form.upper() not in wanted:
                continue
            filed = str(_at(recent, "filingDate", index) or "")
            if filed:
                try:
                    filed_dt = datetime.strptime(filed, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                    if filed_dt < cutoff:
                        continue
                except ValueError:
                    pass
            document = str(_at(recent, "primaryDocument", index) or "")
            if not document:
                continue
            accession_nodash = accession.replace("-", "")
            url = SEC_ARCHIVE.format(cik=padded, accession=accession_nodash, name=document)
            out.append(
                Filing(
                    cik=padded,
                    accession=accession,
                    form=form,
                    filed_at=filed,
                    period=str(_at(recent, "reportDate", index) or "") or None,
                    primary_document=document,
                    title="{} {} filed {}".format(
                        (payload or {}).get("name", "SEC filer"), form, filed
                    ),
                    url=url,
                    items=str(_at(recent, "items", index) or ""),
                )
            )
            if len(out) >= limit:
                break
        return out

    def filing_documents(self, cik: str, accession: str) -> List[Dict[str, str]]:
        padded = cik_padded(cik)
        accession_nodash = accession.replace("-", "")
        payload = self.fetcher.get_json(
            "sec", SEC_FILING_INDEX.format(cik=padded, accession=accession_nodash), ttl=86400
        )
        items = ((payload or {}).get("directory") or {}).get("item") or []
        documents = []
        for item in items:
            name = str(item.get("name") or "")
            if not name or not name.lower().endswith((".htm", ".html", ".txt")):
                continue
            documents.append(
                {
                    "name": name,
                    "url": SEC_ARCHIVE.format(cik=padded, accession=accession_nodash, name=name),
                    "size": str(item.get("size") or ""),
                }
            )
        return documents

    def press_release_documents(self, cik: str, accession: str) -> List[Dict[str, str]]:
        documents = self.filing_documents(cik, accession)
        preferred = [d for d in documents if PRESS_FORM_RE.search(d["name"])]
        return preferred[:2]

    def company_facts(self, cik: str) -> Dict[str, Any]:
        padded = cik_padded(cik)
        if not padded:
            return {"metrics": [], "source_url": "", "error": "no CIK"}
        url = SEC_FACTS.format(cik=padded)
        try:
            payload = self.fetcher.get_json("sec", url, ttl=3600)
        except (FetchError, ProviderUnavailable) as exc:
            return {"metrics": [], "source_url": url, "error": str(exc)}
        metrics = extract_xbrl_metrics(payload, url)
        return {
            "metrics": [m.to_dict() for m in metrics],
            "source_url": url,
            "entity": (payload or {}).get("entityName"),
        }

    def full_text_search(self, query: str, *, forms: str = "8-K", limit: int = 8) -> List[Candidate]:
        clean = re.sub(r"\s+", " ", (query or "").strip())[:180]
        if not clean:
            return []
        payload = self.fetcher.get_json(
            "sec",
            SEC_FULLTEXT,
            params={"q": '"{}"'.format(clean), "forms": forms},
            ttl=1800,
        )
        hits = (((payload or {}).get("hits") or {}).get("hits")) or []
        out = []
        for hit in hits[:limit]:
            source = hit.get("_source") or {}
            identifier = str(hit.get("_id") or "")
            accession, _, filename = identifier.partition(":")
            ciks = source.get("ciks") or []
            cik = cik_padded(ciks[0]) if ciks else ""
            if not cik or not accession:
                continue
            url = SEC_ARCHIVE.format(cik=cik, accession=accession.replace("-", ""), name=filename or "index.htm")
            names = source.get("display_names") or []
            out.append(
                Candidate(
                    url=url,
                    title=str(names[0] if names else source.get("form") or "SEC filing"),
                    source="sec-fulltext",
                    snippet=str(source.get("file_date") or ""),
                    published_at=str(source.get("file_date") or ""),
                    domain="www.sec.gov",
                )
            )
        return out


def _at(payload: Dict[str, Any], key: str, index: int) -> Any:
    values = payload.get(key) or []
    if index < len(values):
        return values[index]
    return None


# -- XBRL --------------------------------------------------------------------
CONCEPTS: Tuple[Tuple[str, str, Tuple[str, ...], str], ...] = (
    ("revenue", "Revenue", ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"), "USD"),
    ("gross_profit", "Gross profit", ("GrossProfit",), "USD"),
    ("operating_income", "Operating income", ("OperatingIncomeLoss",), "USD"),
    ("net_income", "Net income", ("NetIncomeLoss", "ProfitLoss"), "USD"),
    ("eps_diluted", "Diluted EPS", ("EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"), "USD/shares"),
    ("assets", "Total assets", ("Assets",), "USD"),
    ("liabilities", "Total liabilities", ("Liabilities",), "USD"),
    ("cash", "Cash and equivalents", ("CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"), "USD"),
    ("shares", "Shares outstanding", ("EntityCommonStockSharesOutstanding",), "shares"),
)

ANNUAL_FORMS = {"10-K", "10-K/A", "20-F"}
QUARTERLY_FORMS = {"10-Q", "10-Q/A", "6-K"}


def extract_xbrl_metrics(payload: Dict[str, Any], source_url: str = "") -> List[Metric]:
    """Pull the most recent reported value for a small, explainable metric set.

    We prefer annual (10-K) values and fall back to quarterly only for balance
    sheet items, which are point-in-time facts. Nothing is annualised, estimated
    or adjusted; the period and form travel with each value.
    """
    if not isinstance(payload, dict):
        return []
    facts = payload.get("facts") or {}
    dei = facts.get("dei") or {}
    us_gaap = facts.get("us-gaap") or {}
    out: List[Metric] = []
    for key, label, tags, unit in CONCEPTS:
        namespace = dei if key == "shares" else us_gaap
        chosen = _pick_metric(namespace, tags, unit, key)
        if chosen:
            out.append(chosen)
    return out


def _pick_metric(namespace: Dict[str, Any], tags: Sequence[str], unit: str, key: str) -> Optional[Metric]:
    for tag in tags:
        concept = namespace.get(tag)
        if not isinstance(concept, dict):
            continue
        units = concept.get("units") or {}
        entries = units.get(unit)
        if not isinstance(entries, list) or not entries:
            continue
        candidates = []
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("val") is None:
                continue
            form = str(entry.get("form") or "")
            end = str(entry.get("end") or "")
            if not end:
                continue
            if key in ("assets", "liabilities", "cash", "shares"):
                forms = ANNUAL_FORMS | QUARTERLY_FORMS
            else:
                forms = ANNUAL_FORMS
            if form and form not in forms:
                continue
            try:
                value = float(entry["val"])
            except (TypeError, ValueError):
                continue
            candidates.append((end, str(entry.get("filed") or ""), form, value))
        if not candidates:
            continue
        candidates.sort(key=lambda item: (item[0], item[1]))
        end, filed, form, value = candidates[-1]
        prior_value = None
        prior_period = None
        if key in ("revenue", "net_income") and len(candidates) >= 2:
            prior_end, _prior_filed, _prior_form, prior = candidates[-2]
            if end[:4] != prior_end[:4]:
                prior_value, prior_period = prior, prior_end
        return Metric(
            key=key,
            label=next((label for k, label, _, _ in CONCEPTS if k == key), key),
            value=value,
            unit=unit,
            period=end,
            form=form,
            filed=filed,
            tag=tag,
            prior_value=prior_value,
            prior_period=prior_period,
        )
    return None


def growth_metrics(metrics: Sequence[Metric]) -> List[Dict[str, Any]]:
    """Compute deterministic period-over-period deltas from reported values.

    Only balance-sheet-free metrics are compared; the latest value is not
    annualised. Growth is ``None`` when a prior period is unavailable.
    """
    by_key = {m.key: m for m in metrics}
    revenue = by_key.get("revenue")
    net = by_key.get("net_income")
    assets = by_key.get("assets")
    liabilities = by_key.get("liabilities")
    out: List[Dict[str, Any]] = []
    if revenue and revenue.value:
        item = {
            "key": "revenue_reported",
            "label": "Reported revenue",
            "value": revenue.display(),
            "period": revenue.period,
            "form": revenue.form,
        }
        if revenue.growth_pct is not None:
            item["growth_pct"] = round(revenue.growth_pct, 2)
            item["prior_period"] = revenue.prior_period
        out.append(item)
    if assets and liabilities and assets.value:
        out.append(
            {
                "key": "liabilities_to_assets",
                "label": "Liabilities / assets",
                "value": "{:.1f}%".format(liabilities.value / assets.value * 100.0),
                "period": assets.period,
                "form": assets.form,
                "method": "reported liabilities / reported assets",
            }
        )
    if revenue and net and revenue.value:
        out.append(
            {
                "key": "net_margin",
                "label": "Net margin",
                "value": "{:.1f}%".format(net.value / revenue.value * 100.0),
                "period": revenue.period,
                "form": revenue.form,
                "method": "reported net income / reported revenue",
            }
        )
    return out


def rss_candidates(
    settings: Settings,
    fetcher: CachedFetcher,
    *,
    symbols: Sequence[str] = (),
    names: Sequence[str] = (),
    limit_per_feed: int = 25,
) -> List[Candidate]:
    terms = [s.lower() for s in symbols if s] + [n.lower() for n in names if n]
    out: List[Candidate] = []
    seen = set()
    for feed in settings.feeds:
        try:
            response = fetcher.get_text("rss", feed.url, crawl=True, ttl=600)
        except (FetchError, ProviderUnavailable) as exc:
            log.info("spider RSS skip %s: %s", feed.name, exc)
            continue
        try:
            records = parse_feed(response.text, feed, limit=limit_per_feed)
        except FetchError as exc:
            log.info("spider RSS parse failed %s: %s", feed.name, exc)
            continue
        for record in records:
            haystack = "{} {}".format(record.title, record.summary or "").lower()
            if terms and not any(term in haystack for term in terms):
                continue
            key = record.canonical or record.url
            if key in seen:
                continue
            seen.add(key)
            out.append(
                Candidate(
                    url=record.url,
                    title=record.title,
                    source=feed.name,
                    snippet=(record.summary or "")[:1000],
                    published_at=_epoch_to_iso(record.published_ts),
                    symbol=symbols[0] if symbols else None,
                    domain=(record.url.split("/")[2] if "://" in record.url else "").lower(),
                )
            )
    return out


def exa_search(settings: Settings, query: str, *, limit: int = 5) -> List[Candidate]:
    if not settings.exa_api_key:
        raise ProviderUnavailable("EXA_API_KEY is not set", provider="exa")
    import requests

    try:
        response = requests.post(
            "https://api.exa.ai/search",
            headers={"x-api-key": settings.exa_api_key, "Content-Type": "application/json"},
            json={
                "query": query[:400],
                "numResults": max(1, min(int(limit), 8)),
                "type": "auto",
                "contents": {"text": {"maxCharacters": 1200}},
            },
            timeout=25.0,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise FetchError("Exa search failed: {}".format(type(exc).__name__), provider="exa") from exc

    out = []
    for result in (payload.get("results") or [])[:limit]:
        url = str(result.get("url") or "")
        if not url:
            continue
        out.append(
            Candidate(
                url=url,
                title=str(result.get("title") or url)[:400],
                source="exa",
                snippet=str(result.get("text") or result.get("summary") or "")[:1200],
                published_at=str(result.get("publishedDate") or "") or None,
                domain=(url.split("/")[2] if "://" in url else "").lower(),
            )
        )
    return out


def _epoch_to_iso(value: Optional[int]) -> Optional[str]:
    if not value:
        return None
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except (ValueError, OSError):
        return None
