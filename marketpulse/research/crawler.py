"""Public-flow research crawler.

Collects public, attributable observations that can inform a thesis but are not
trading evidence: on-chain holder concentration and large-wallet flow,
published unlock schedules, exchange listing announcements, and public social
chatter.

Nothing here reads the trading tables, and no trading path reads these rows.
Every observation stores its source URL and observation timestamp so a reader
can check it rather than trust a summary.
"""

from __future__ import annotations

import re
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from marketpulse.db.repositories import Repositories
from marketpulse.domain import to_iso
from marketpulse.logging_setup import get_logger
from marketpulse.providers.http import CachedFetcher, FetchError
from marketpulse.providers.news import clean_text
from marketpulse.trading.models import TRADABLE_SYMBOLS, asset_spec

log = get_logger("marketpulse.research.crawler")

CMC_DETAIL_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/detail"
BINANCE_ANNOUNCEMENTS_URL = (
    "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
)
BINANCE_ARTICLE_URL = "https://www.binance.com/en/support/announcement/{}"
GECKO_API = "https://api.geckoterminal.com/api/v2"
GECKO_TOKEN_URL = "https://www.geckoterminal.com/solana/tokens/{}"
GECKO_POOL_URL = "https://www.geckoterminal.com/solana/pools/{}"
GECKO_HEADERS = {"Accept": "application/json;version=20230302"}
MASTODON_TAG_URL = "https://mastodon.social/api/v1/timelines/tag/{}"
MASTODON_POST_URL = "https://mastodon.social/@/{}/{}"
LARGE_TRADE_USD = 1000.0

# Public hashtag timelines, one per tradable asset. Kept here rather than in the
# trading allowlist: a missing tag only costs social coverage, never safety.
SOCIAL_TAGS = {
    "SOL": "solana",
    "JUP": "jupiter-exchange",
    "JitoSOL": "jitosol",
    "PYTH": "pyth",
    "JTO": "jto",
    "RAY": "raydium",
}

SOURCE_NAMES = {
    "holder_concentration": "GeckoTerminal holder distribution",
    "whale_flow": "GeckoTerminal large trades (top pool)",
    "unlock": "CoinMarketCap token-unlock data",
    "listing": "Binance announcements",
    "social": "Mastodon public hashtag timelines",
}
KINDS = tuple(SOURCE_NAMES)
DISCLAIMER = (
    "Public-flow research only. These observations are not trading evidence, "
    "are excluded from the promotion gate, and can be wrong or stale."
)


def _iso_from_ms(value: Any) -> Optional[str]:
    try:
        moment = datetime.fromtimestamp(int(value) / 1000.0, tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None
    return moment.isoformat().replace("+00:00", "Z")


def _iso_from_value(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        return None
    if text.isdigit():
        return _iso_from_ms(text)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _number(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _matches(text: str, spec: Dict[str, Any]) -> bool:
    haystack = str(text or "")
    if not haystack:
        return False
    symbol = str(spec.get("symbol") or "")
    name = str(spec.get("name") or "")
    if symbol and re.search(r"\b{}\b".format(re.escape(symbol)), haystack, re.IGNORECASE):
        return True
    return bool(name and re.search(r"\b{}\b".format(re.escape(name)), haystack, re.IGNORECASE))


class ResearchCrawler:
    def __init__(self, repos: Repositories, fetcher: CachedFetcher):
        self.repos = repos
        self.fetcher = fetcher
        self._run_lock = threading.Lock()

    # -- entry point --------------------------------------------------------
    def run(self, symbols: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        requested = symbols or TRADABLE_SYMBOLS
        specs = []
        for symbol in requested:
            spec = asset_spec(str(symbol))
            if spec and not spec.get("stable"):
                specs.append(spec)
        if not specs:
            specs = [asset_spec(s) for s in TRADABLE_SYMBOLS if asset_spec(s)]

        if not self._run_lock.acquire(blocking=False):
            payload = self.status(limit=200)
            payload.update(
                status="busy", message="a research run is already in progress"
            )
            return payload
        try:
            return self._run(specs)
        finally:
            self._run_lock.release()

    def _run(self, specs: List[Dict[str, Any]]) -> Dict[str, Any]:
        run_id = self.repos.research.start_run([spec["symbol"] for spec in specs])
        counts = {kind: 0 for kind in KINDS}
        sources: List[Dict[str, Any]] = []

        def keep(observation: Dict[str, Any]) -> None:
            if self.repos.research.add_observation(run_id, observation):
                counts[observation["kind"]] += 1

        def source(
            kind: str,
            total: int,
            succeeded: int,
            detail: str,
            notes: Optional[List[str]] = None,
        ) -> None:
            if succeeded == 0:
                status = "unavailable"
            elif succeeded < total:
                status = "partial"
            else:
                status = "ok"
            sources.append(
                {
                    "source": SOURCE_NAMES[kind],
                    "kind": kind,
                    "status": status,
                    "detail": detail,
                    "observations": int(counts.get(kind) or 0),
                    "notes": (notes or [])[:6],
                }
            )

        try:
            holders_ok = 0
            holder_notes: List[str] = []
            for spec in specs:
                try:
                    self._holder_observation(spec, keep)
                    holders_ok += 1
                except (FetchError, ValueError, KeyError, TypeError) as exc:
                    holder_notes.append("{}: {}".format(spec["symbol"], exc))
            source(
                "holder_concentration",
                len(specs),
                holders_ok,
                "{} / {} assets".format(holders_ok, len(specs)),
                holder_notes,
            )

            unlock_fetched = 0
            unlock_with_data = 0
            unlock_notes: List[str] = []
            for spec in specs:
                try:
                    if self._unlock_observation(spec, keep):
                        unlock_with_data += 1
                    unlock_fetched += 1
                except (FetchError, ValueError, KeyError, TypeError) as exc:
                    unlock_notes.append("{}: {}".format(spec["symbol"], exc))
            source(
                "unlock",
                len(specs),
                unlock_fetched,
                "{} / {} assets fetched; {} published an unlock schedule".format(
                    unlock_fetched, len(specs), unlock_with_data
                ),
                unlock_notes,
            )

            try:
                whale_ok, whale_total, whale_with_flow, whale_notes = self._whale_observations(
                    specs, keep
                )
                source(
                    "whale_flow",
                    whale_total,
                    whale_ok,
                    "{} / {} pools fetched; {} had large trades".format(
                        whale_ok, whale_total, whale_with_flow
                    ),
                    whale_notes,
                )
            except (FetchError, ValueError, KeyError, TypeError) as exc:
                source(
                    "whale_flow",
                    len(specs),
                    0,
                    "{} / {} assets".format(0, len(specs)),
                    [str(exc)],
                )

            try:
                self._listing_observations(specs, keep)
                source(
                    "listing",
                    1,
                    1,
                    "1 query; {} matching announcements".format(counts["listing"]),
                )
            except (FetchError, ValueError, KeyError, TypeError) as exc:
                source("listing", 1, 0, "1 query", [str(exc)])

            try:
                social_ok, social_total, social_notes = self._social_observations(specs, keep)
                source(
                    "social",
                    social_total,
                    social_ok,
                    "{} / {} tags fetched".format(social_ok, social_total),
                    social_notes,
                )
            except (FetchError, ValueError, KeyError, TypeError) as exc:
                source(
                    "social",
                    len(specs),
                    0,
                    "0 / {} tags".format(len(specs)),
                    [str(exc)],
                )
        except Exception as exc:
            self.repos.research.finish_run(
                run_id, status="failed", counts=counts, sources=sources, errors=[str(exc)]
            )
            raise

        status = (
            "completed"
            if any(item["status"] in ("ok", "partial") for item in sources)
            else "failed"
        )
        self.repos.research.finish_run(
            run_id, status=status, counts=counts, sources=sources
        )
        return self.status(limit=200)

    def status(self, limit: int = 100) -> Dict[str, Any]:
        return {
            "run": self.repos.research.latest_run(),
            "observations": self.repos.research.observations(limit=limit),
            "disclaimer": DISCLAIMER,
        }

    # -- on-chain holders / whale flow -------------------------------------
    def _holder_observation(self, spec: Dict[str, Any], keep: Any) -> None:
        symbol = spec["symbol"]
        payload = self.fetcher.get_json(
            "geckoterminal",
            "{}/networks/solana/tokens/{}/info".format(GECKO_API, spec["mint"]),
            ttl=1800,
            headers=GECKO_HEADERS,
        )
        attributes = ((payload or {}).get("data") or {}).get("attributes") or {}
        holders = attributes.get("holders") or {}
        distribution = holders.get("distribution_percentage") or {}
        top10_pct = _number(distribution.get("top_10"))
        mid_pct = _number(distribution.get("11_20"))
        count = holders.get("count")
        if top10_pct is None:
            raise ValueError("GeckoTerminal returned no holder distribution")
        observed_at = holders.get("last_updated") or to_iso()
        source_url = GECKO_TOKEN_URL.format(spec["mint"])
        previous = self.repos.research.previous_holder_snapshot(symbol)
        previous_pct = ((previous or {}).get("metrics") or {}).get("top10_pct")
        change = round(float(top10_pct) - float(previous_pct), 4) if previous_pct is not None else None
        keep(
            {
                "kind": "holder_concentration",
                "symbol": symbol,
                "source": SOURCE_NAMES["holder_concentration"],
                "source_url": source_url,
                "observed_at": observed_at,
                "title": "Top 10 holders own {:.1f}% of {}".format(top10_pct, symbol),
                "summary": (
                    "Top 10 wallets hold {:.1f}% and wallets 11-20 hold {:.1f}% of supply; "
                    "{} holders are tracked. {} Distribution from an on-chain indexer; "
                    "this is concentration, not intent.".format(
                        top10_pct,
                        mid_pct or 0.0,
                        "{:,}".format(int(count)) if count is not None else "an unknown number of",
                        (
                            "Top-10 share is {:+.1f} percentage points versus the previous snapshot.".format(change)
                            if change is not None
                            else "No previous snapshot to compare."
                        ),
                    )
                ),
                "metrics": {
                    "holder_count": count,
                    "top10_pct": round(float(top10_pct), 4),
                    "top11_20_pct": round(float(mid_pct), 4) if mid_pct is not None else None,
                    "previous_top10_pct": previous_pct,
                    "top10_change_pp": change,
                    "developer_holding_pct": _number(attributes.get("developer_holding_percentage")),
                    "last_updated": observed_at,
                },
            }
        )

    def _gecko_pools(self, specs: List[Dict[str, Any]]) -> Dict[str, str]:
        """One call resolves the deepest pool for every asset in the run."""
        mints = [spec["mint"] for spec in specs if spec.get("mint")]
        if not mints:
            return {}
        payload = self.fetcher.get_json(
            "geckoterminal",
            "{}/networks/solana/tokens/multi/{}".format(GECKO_API, ",".join(mints)),
            ttl=1800,
            headers=GECKO_HEADERS,
        )
        by_mint = {spec["mint"]: spec["symbol"] for spec in specs if spec.get("mint")}
        pools: Dict[str, str] = {}
        for token in (payload or {}).get("data") or []:
            attributes = (token or {}).get("attributes") or {}
            mint = str(attributes.get("address") or "")
            symbol = by_mint.get(mint)
            top_pools = ((token.get("relationships") or {}).get("top_pools") or {}).get("data") or []
            if symbol and top_pools:
                pools[symbol] = str(top_pools[0].get("id") or "").split("_", 1)[-1]
        return pools

    def _whale_observations(
        self, specs: List[Dict[str, Any]], keep: Any
    ) -> Tuple[int, int, int, List[str]]:
        pools = self._gecko_pools(specs)
        succeeded = 0
        with_flow = 0
        notes: List[str] = []
        for spec in specs:
            pool = pools.get(spec["symbol"])
            if not pool:
                notes.append("{}: no GeckoTerminal pool".format(spec["symbol"]))
                continue
            try:
                if self._whale_observation(spec, pool, keep):
                    with_flow += 1
                succeeded += 1
            except (FetchError, ValueError, KeyError, TypeError) as exc:
                notes.append("{}: {}".format(spec["symbol"], exc))
        return succeeded, len(specs), with_flow, notes

    def _whale_observation(self, spec: Dict[str, Any], pool: str, keep: Any) -> bool:
        symbol = spec["symbol"]
        trades_payload = self.fetcher.get_json(
            "geckoterminal",
            "{}/networks/solana/pools/{}/trades".format(GECKO_API, pool),
            params={"trade_volume_in_usd_greater_than": int(LARGE_TRADE_USD)},
            ttl=600,
            headers=GECKO_HEADERS,
        )
        trades = [
            (item or {}).get("attributes") or {}
            for item in (trades_payload or {}).get("data") or []
            if isinstance(item, dict)
        ]
        if not trades:
            return False
        buys = [item for item in trades if item.get("kind") == "buy"]
        sells = [item for item in trades if item.get("kind") == "sell"]
        buy_usd = sum(_number(item.get("volume_in_usd")) or 0.0 for item in buys)
        sell_usd = sum(_number(item.get("volume_in_usd")) or 0.0 for item in sells)
        net_usd = buy_usd - sell_usd
        wallets = {item.get("tx_from_address") for item in trades if item.get("tx_from_address")}
        largest = max(trades, key=lambda item: _number(item.get("volume_in_usd")) or 0.0)
        observed_at = max(
            (str(item.get("block_timestamp")) for item in trades if item.get("block_timestamp")),
            default=to_iso(),
        )
        direction = "bought" if net_usd > 0 else "sold"
        keep(
            {
                "kind": "whale_flow",
                "symbol": symbol,
                "source": SOURCE_NAMES["whale_flow"],
                "source_url": GECKO_POOL_URL.format(pool),
                "observed_at": observed_at,
                "title": "Large wallets {} a net ${:,.0f} of {} in recent trades".format(
                    direction, abs(net_usd), symbol
                ),
                "summary": (
                    "{} trades of at least ${:,.0f} through the top pool: {} buys worth ${:,.0f} "
                    "and {} sells worth ${:,.0f}, from {} distinct wallet(s). Largest single "
                    "trade was ${:,.0f}. Public on-chain trades, not proof of intent.".format(
                        len(trades),
                        LARGE_TRADE_USD,
                        len(buys),
                        buy_usd,
                        len(sells),
                        sell_usd,
                        len(wallets),
                        _number(largest.get("volume_in_usd")) or 0.0,
                    )
                ),
                "metrics": {
                    "net_usd": round(net_usd, 2),
                    "buy_usd": round(buy_usd, 2),
                    "sell_usd": round(sell_usd, 2),
                    "buys": len(buys),
                    "sells": len(sells),
                    "wallets": len(wallets),
                    "largest_usd": round(_number(largest.get("volume_in_usd")) or 0.0, 2),
                    "min_trade_usd": LARGE_TRADE_USD,
                    "pool": pool,
                    "trade_count": len(trades),
                },
            }
        )
        return True

    # -- published unlock schedule ------------------------------------------
    def _unlock_observation(self, spec: Dict[str, Any], keep: Any) -> bool:
        slug = spec.get("cmc_slug")
        if not slug:
            return False
        payload = self.fetcher.get_json(
            "research",
            CMC_DETAIL_URL,
            params={"slug": slug},
            ttl=3600,
            headers={"Accept": "application/json"},
        )
        data = (payload or {}).get("data") or {}
        unlock = data.get("tokenUnlockLatest") or {}
        if not unlock:
            return False
        symbol = spec["symbol"]
        next_unlock = unlock.get("nextUnlocked") or {}
        amount = _number(next_unlock.get("tokenAmount"))
        percent = _number(next_unlock.get("tokenAmountPercentage"))
        usd = _number(next_unlock.get("tokenAmountUsd"))
        next_date = _iso_from_ms(next_unlock.get("date"))
        observed_at = _iso_from_value(unlock.get("updateTime")) or to_iso()
        source_url = "https://coinmarketcap.com/currencies/{}/".format(slug)
        allocations = [
            {
                "allocation": item.get("allocationName"),
                "vesting": item.get("vestingType"),
                "tokens": _number(item.get("tokenAmount")),
            }
            for item in unlock.get("nextUnlockedDetail") or []
            if isinstance(item, dict)
        ]
        if next_date and amount:
            title = "Next unlock {}: {:,.0f} {} ({:.2f}% of supply)".format(
                next_date[:10], amount, symbol, percent or 0.0
            )
        else:
            title = "No scheduled unlock; supply fully unlocked"
        keep(
            {
                "kind": "unlock",
                "symbol": symbol,
                "source": SOURCE_NAMES["unlock"],
                "source_url": source_url,
                "observed_at": observed_at,
                "title": title,
                "summary": (
                    "{} of {} is locked ({:.2f}% of supply). Next release: {} ({} {}, {}% of supply, ${}). "
                    "Self-reported tokenomics; verify against the project.".format(
                        "{:,.0f}".format(_number(unlock.get("tokenLockedAmount")) or 0.0),
                        symbol,
                        100.0 - (_number(unlock.get("totalUnlockedPercentage")) or 0.0),
                        next_date[:10] if next_date else "none",
                        "{:,.0f}".format(amount) if amount else "0",
                        symbol,
                        "{:.2f}".format(percent) if percent is not None else "0",
                        "{:,.0f}".format(usd) if usd else "0",
                    )
                ),
                "metrics": {
                    "total_unlocked_pct": _number(unlock.get("totalUnlockedPercentage")),
                    "locked_tokens": _number(unlock.get("tokenLockedAmount")),
                    "next_date": next_date,
                    "next_tokens": amount,
                    "next_usd": usd,
                    "next_pct_supply": percent,
                    "allocations": allocations,
                    "self_reported": bool(unlock.get("selfReported")),
                },
            }
        )
        return True

    # -- exchange listings / announcements ---------------------------------
    def _listing_observations(self, specs: List[Dict[str, Any]], keep: Any) -> None:
        payload = self.fetcher.get_json(
            "research",
            BINANCE_ANNOUNCEMENTS_URL,
            params={"type": 1, "pageNo": 1, "pageSize": 50},
            ttl=1800,
            headers={"Accept": "application/json"},
        )
        catalogs = ((payload or {}).get("data") or {}).get("catalogs") or []
        articles: Dict[str, Dict[str, Any]] = {}
        for catalog in catalogs:
            for article in (catalog or {}).get("articles") or []:
                if isinstance(article, dict) and article.get("code"):
                    articles[article["code"]] = {**article, "catalog": catalog.get("catalogName")}
        for article in articles.values():
            title = clean_text(article.get("title"), limit=400)
            if not title:
                continue
            matched = next((spec for spec in specs if _matches(title, spec)), None)
            if not matched:
                continue
            observed_at = _iso_from_ms(article.get("releaseDate")) or to_iso()
            keep(
                {
                    "kind": "listing",
                    "symbol": matched["symbol"],
                    "source": SOURCE_NAMES["listing"],
                    "source_url": BINANCE_ARTICLE_URL.format(article["code"]),
                    "observed_at": observed_at,
                    "title": title,
                    "summary": "{} announcement matched {} by name or ticker.".format(
                        article.get("catalog") or "Binance", matched["symbol"]
                    ),
                    "metrics": {
                        "catalog": article.get("catalog"),
                        "article_id": article.get("id"),
                    },
                }
            )

    # -- public social chatter --------------------------------------------
    def _social_observations(
        self, specs: List[Dict[str, Any]], keep: Any
    ) -> Tuple[int, int, List[str]]:
        tagged = [spec for spec in specs if SOCIAL_TAGS.get(spec["symbol"])]
        succeeded = 0
        notes: List[str] = []
        for spec in tagged:
            tag = SOCIAL_TAGS[spec["symbol"]]
            try:
                payload = self.fetcher.get_json(
                    "mastodon",
                    MASTODON_TAG_URL.format(tag),
                    params={"limit": 5},
                    ttl=900,
                    headers={"Accept": "application/json"},
                )
            except (FetchError, ValueError, KeyError, TypeError) as exc:
                notes.append("#{}: {}".format(tag, exc))
                continue
            succeeded += 1
            for status in payload or []:
                if not isinstance(status, dict):
                    continue
                text = clean_text(status.get("content"), limit=700)
                if not text:
                    continue
                account = (status.get("account") or {}).get("acct") or "unknown"
                status_id = str(status.get("id") or "")
                url = status.get("url") or (
                    MASTODON_POST_URL.format(account, status_id) if status_id else ""
                )
                if not url:
                    continue
                keep(
                    {
                        "kind": "social",
                        "symbol": spec["symbol"],
                        "source": "Mastodon #{} (public timeline)".format(tag),
                        "source_url": url,
                        "observed_at": status.get("created_at") or to_iso(),
                        "title": "@{} on #{}".format(account, tag),
                        "summary": text,
                        "metrics": {
                            "tag": tag,
                            "account": account,
                            "replies": status.get("replies_count"),
                            "reblogs": status.get("reblogs_count"),
                            "favourites": status.get("favourites_count"),
                            "language": status.get("language"),
                        },
                    }
                )
        return succeeded, len(tagged), notes


__all__ = ["DISCLAIMER", "ResearchCrawler"]
