"""Provider contracts.

Providers are *pure acquisition*: they turn HTTP responses into domain records
and never touch the database. Persisting, resolving assets and logging outcomes
is the job of ``marketpulse.services.ingest``. This keeps each provider small and
testable against a fake fetcher.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from marketpulse.config import Settings
from marketpulse.domain import AssetRecord, BarRecord, FilingRecord, NewsRecord, QuoteRecord
from marketpulse.providers.http import CachedFetcher


@dataclass(frozen=True)
class ProviderInfo:
    slug: str
    name: str
    category: str
    requires_key: bool
    key_present: bool
    docs_url: str
    limits: Tuple[str, ...] = ()
    notes: Tuple[str, ...] = ()
    available: bool = True
    unavailable_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "slug": self.slug,
            "name": self.name,
            "category": self.category,
            "requires_key": self.requires_key,
            "key_present": self.key_present,
            "available": self.available,
            "unavailable_reason": self.unavailable_reason,
            "docs_url": self.docs_url,
            "limits": list(self.limits),
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class MarketObservation:
    """One asset's metadata plus its latest quote from the same response."""

    asset: AssetRecord
    quote: QuoteRecord


@dataclass
class NewsCollection:
    records: List[NewsRecord] = field(default_factory=list)
    feeds: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


class BaseProvider:
    slug = "base"
    name = "Base"
    category = "data"
    requires_key = False
    docs_url = ""

    def __init__(self, settings: Settings, fetcher: CachedFetcher):
        self.settings = settings
        self.fetcher = fetcher

    # -- availability -------------------------------------------------------
    def availability(self) -> Tuple[bool, Optional[str]]:
        if self.requires_key and not self.settings.provider_key_present(self.slug):
            return False, "{} is not configured (set {})".format(
                self.name, self._env_var_hint()
            )
        if self.settings.offline:
            return False, "offline mode is enabled (MARKETPULSE_OFFLINE=1)"
        return True, None

    def _env_var_hint(self) -> str:
        return {
            "alphavantage": "ALPHA_VANTAGE_API_KEY",
            "reddit": "REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET",
            "sec": "SEC_USER_AGENT",
        }.get(self.slug, "the matching API key")

    def info(self) -> ProviderInfo:
        available, reason = self.availability()
        return ProviderInfo(
            slug=self.slug,
            name=self.name,
            category=self.category,
            requires_key=self.requires_key,
            key_present=self.settings.provider_key_present(self.slug),
            docs_url=self.docs_url,
            limits=self.limits(),
            notes=self.notes(),
            available=available,
            unavailable_reason=reason,
        )

    def limits(self) -> Tuple[str, ...]:
        return ()

    def notes(self) -> Tuple[str, ...]:
        return ()

    # -- helpers ------------------------------------------------------------
    def require_available(self) -> None:
        available, reason = self.availability()
        if not available:
            from marketpulse.providers.http import ProviderUnavailable

            raise ProviderUnavailable(reason or "{} is unavailable".format(self.name))


__all__ = [
    "BaseProvider",
    "MarketObservation",
    "NewsCollection",
    "ProviderInfo",
]
