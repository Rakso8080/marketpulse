"""Provider registry.

Adding a source means adding one module that subclasses ``BaseProvider`` and
registering it here; the fetch layer, caching, rate limits, audit log and API
provider listing apply automatically.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List

from marketpulse.config import Settings
from marketpulse.providers.alphavantage import AlphaVantageProvider
from marketpulse.providers.base import BaseProvider, NewsCollection, ProviderInfo
from marketpulse.providers.coingecko import CoinGeckoProvider
from marketpulse.providers.http import (
    CachedFetcher,
    FetchError,
    ProviderUnavailable,
    RateLimited,
    RobotsDenied,
)
from marketpulse.providers.news import NewsProvider
from marketpulse.providers.reddit import RedditProvider
from marketpulse.providers.sec_edgar import SecEdgarProvider


@dataclass
class Providers:
    coingecko: CoinGeckoProvider
    alphavantage: AlphaVantageProvider
    sec: SecEdgarProvider
    news: NewsProvider
    reddit: RedditProvider
    fetcher: CachedFetcher

    def all(self) -> List[BaseProvider]:
        return [self.coingecko, self.alphavantage, self.sec, self.news, self.reddit]

    def infos(self) -> List[ProviderInfo]:
        return [p.info() for p in self.all()]

    def by_slug(self, slug: str) -> BaseProvider:
        for provider in self.all():
            if provider.slug == slug:
                return provider
        raise KeyError(slug)


def build_providers(settings: Settings, fetcher: CachedFetcher) -> Providers:
    return Providers(
        coingecko=CoinGeckoProvider(settings, fetcher),
        alphavantage=AlphaVantageProvider(settings, fetcher),
        sec=SecEdgarProvider(settings, fetcher),
        news=NewsProvider(settings, fetcher),
        reddit=RedditProvider(settings, fetcher),
        fetcher=fetcher,
    )


__all__ = [
    "CachedFetcher",
    "FetchError",
    "NewsCollection",
    "ProviderInfo",
    "ProviderUnavailable",
    "Providers",
    "RateLimited",
    "RobotsDenied",
    "build_providers",
]
