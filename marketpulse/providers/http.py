"""The single HTTP path used by every provider.

Responsibilities, in order:

1. Refuse to run when the provider is unconfigured or offline mode is on.
2. Enforce a persistent sliding-window rate limit, a minimum inter-request
   interval and an optional daily budget, so quotas hold across processes.
3. Check ``robots.txt`` before crawling user-facing pages (cached for a day).
4. Serve from the SQLite HTTP cache when fresh, and revalidate with ETag.
5. Retry transient failures with exponential backoff and honour ``Retry-After``.
6. Redact credentials from every URL that is logged or cached.

Nothing else in the codebase calls ``requests`` directly.
"""

from __future__ import annotations

import hashlib
import json
import random
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import requests

from marketpulse.config import RateLimit, Settings
from marketpulse.db.repositories import HttpCacheStore, RateLimitStore
from marketpulse.domain import to_iso
from marketpulse.logging_setup import get_logger, redact

log = get_logger("marketpulse.fetch")

SECRET_PARAMS = {"apikey", "api_key", "api-key", "token", "access_token", "client_secret", "key"}


class FetchError(Exception):
    """Any non-retryable failure while acquiring data."""

    def __init__(self, message: str, *, provider: str = "", url: str = "", status: int = 0):
        super().__init__(message)
        self.provider = provider
        self.url = url
        self.status = status


class ProviderUnavailable(FetchError):
    """The provider cannot be used right now (no key, offline, quota spent)."""


class RateLimited(ProviderUnavailable):
    def __init__(self, message: str, *, provider: str = "", retry_after: Optional[int] = None):
        super().__init__(message, provider=provider)
        self.retry_after = retry_after


class RobotsDenied(FetchError):
    """``robots.txt`` disallows this URL for our user agent."""


@dataclass
class FetchResponse:
    text: str
    status: int
    url: str
    content_type: str
    from_cache: bool
    fetched_at: str

    def json(self) -> Any:
        return json.loads(self.text)


@dataclass
class FetchStats:
    requests: int = 0
    cache_hits: int = 0
    bytes: int = 0

    def to_dict(self) -> Dict[str, int]:
        return {"requests": self.requests, "cache_hits": self.cache_hits, "bytes": self.bytes}


def _redact_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        query = parse_qsl(parts.query, keep_blank_values=True)
        safe = [
            (k, "<redacted>" if k.lower() in SECRET_PARAMS and v else v) for k, v in query
        ]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(safe), parts.fragment))
    except ValueError:
        return redact(url)


def _charset(content_type: str) -> str:
    for part in (content_type or "").split(";"):
        part = part.strip()
        if part.lower().startswith("charset="):
            return part.split("=", 1)[1].strip().strip('"') or "utf-8"
    return "utf-8"


def _decode(body: bytes, content_type: str) -> str:
    try:
        return body.decode(_charset(content_type), errors="replace")
    except (LookupError, UnicodeError):
        return body.decode("utf-8", errors="replace")


def _cache_key(provider: str, method: str, url: str, accept: str) -> str:
    # Built from the *redacted* URL so a key can never leak into a cache key.
    material = "|".join([provider, method, _redact_url(url), accept])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


class CachedFetcher:
    def __init__(
        self,
        settings: Settings,
        cache: HttpCacheStore,
        rate_limits: RateLimitStore,
        session: Optional[requests.Session] = None,
    ):
        self.settings = settings
        self.cache = cache
        self.rate_limits = rate_limits
        self.session = session or requests.Session()
        self.stats = FetchStats()
        self._robots_cache: Dict[str, Tuple[RobotFileParser, float]] = {}

    # -- public API ---------------------------------------------------------
    def get_json(
        self,
        provider: str,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        ttl: Optional[int] = None,
        headers: Optional[Dict[str, str]] = None,
        crawl: bool = False,
    ) -> Any:
        response = self.get(
            provider,
            url,
            params=params,
            ttl=ttl,
            headers=headers,
            accept="application/json",
            crawl=crawl,
        )
        try:
            return response.json()
        except ValueError as exc:
            raise FetchError(
                "{} returned a non-JSON body".format(provider),
                provider=provider,
                url=response.url,
                status=response.status,
            ) from exc

    def get_text(
        self,
        provider: str,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        ttl: Optional[int] = None,
        headers: Optional[Dict[str, str]] = None,
        accept: str = "application/rss+xml, application/xml;q=0.9, */*;q=0.8",
        crawl: bool = False,
    ) -> FetchResponse:
        return self.get(
            provider,
            url,
            params=params,
            ttl=ttl,
            headers=headers,
            accept=accept,
            crawl=crawl,
        )

    def get(
        self,
        provider: str,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        ttl: Optional[int] = None,
        headers: Optional[Dict[str, str]] = None,
        accept: str = "*/*",
        crawl: bool = False,
    ) -> FetchResponse:
        if self.settings.offline:
            raise ProviderUnavailable(
                "offline mode is enabled (MARKETPULSE_OFFLINE=1); serving stored data only",
                provider=provider,
            )

        request_url = self._build_url(url, params)
        safe_url = _redact_url(request_url)
        ttl = int(ttl if ttl is not None else self.settings.cache_ttls.get(provider, 300))
        key = _cache_key(provider, "GET", request_url, accept)
        now = int(time.time())

        cached = self.cache.get(key)
        if cached and int(cached.get("expires_ts") or 0) > now:
            self.stats.cache_hits += 1
            return FetchResponse(
                text=_decode(cached["body"], cached.get("content_type") or ""),
                status=int(cached["status"]),
                url=safe_url,
                content_type=cached.get("content_type") or "",
                from_cache=True,
                fetched_at=cached.get("fetched_at") or to_iso(),
            )

        if crawl:
            self._assert_robots_allowed(url)

        self._enforce_rate_limit(provider)

        request_headers = {
            "User-Agent": self._user_agent_for(provider, url),
            "Accept": accept,
            "Accept-Encoding": "gzip, deflate",
        }
        if headers:
            request_headers.update(headers)
        if cached and cached.get("etag"):
            request_headers["If-None-Match"] = cached["etag"]

        response = self._request_with_retries(provider, request_url, request_headers)

        if response.status_code == 304 and cached:
            self.stats.cache_hits += 1
            self.cache.put(
                key,
                provider,
                safe_url,
                int(cached["status"]),
                cached.get("content_type"),
                cached.get("etag"),
                cached["body"],
                now + ttl,
            )
            return FetchResponse(
                text=_decode(cached["body"], cached.get("content_type") or ""),
                status=int(cached["status"]),
                url=safe_url,
                content_type=cached.get("content_type") or "",
                from_cache=True,
                fetched_at=cached.get("fetched_at") or to_iso(),
            )

        if response.status_code >= 400:
            # Error bodies are deliberately not cached: a 429 or 500 page should
            # never be served later as if it were data.
            raise FetchError(
                "{} returned HTTP {}".format(provider, response.status_code),
                provider=provider,
                url=safe_url,
                status=response.status_code,
            )

        content_type = response.headers.get("Content-Type", "")
        body = response.content
        etag = response.headers.get("ETag")
        self.cache.put(key, provider, safe_url, response.status_code, content_type, etag, body, now + ttl)
        self.stats.bytes += len(body)

        return FetchResponse(
            text=_decode(body, content_type),
            status=response.status_code,
            url=safe_url,
            content_type=content_type,
            from_cache=False,
            fetched_at=to_iso(),
        )

    # -- rate limiting ------------------------------------------------------
    def _limits_for(self, provider: str) -> RateLimit:
        return self.settings.rate_limits.get(
            provider, RateLimit(max_requests=30, window_seconds=60, min_interval_seconds=0.0)
        )

    def _enforce_rate_limit(self, provider: str) -> None:
        limits = self._limits_for(provider)
        now = int(time.time())

        if limits.daily_budget:
            day_start = int(
                datetime.now(timezone.utc)
                .replace(hour=0, minute=0, second=0, microsecond=0)
                .timestamp()
            )
            used_today = self.rate_limits.count_since(provider, day_start)
            if used_today >= limits.daily_budget:
                raise RateLimited(
                    "daily free-tier budget for {} is spent ({}/{} requests today)".format(
                        provider, used_today, limits.daily_budget
                    ),
                    provider=provider,
                    retry_after=max(1, day_start + 86400 - now),
                )

        window_start = now - limits.window_seconds
        used = self.rate_limits.count_since(provider, window_start)
        if used >= limits.max_requests:
            oldest = self.rate_limits.last_ts(provider) or now
            wait = max(1, limits.window_seconds - (now - oldest))
            raise RateLimited(
                "rate limit for {} reached ({}/{} per {}s); retry in ~{}s".format(
                    provider, used, limits.max_requests, limits.window_seconds, wait
                ),
                provider=provider,
                retry_after=wait,
            )

        if limits.min_interval_seconds:
            last = self.rate_limits.last_ts(provider)
            if last is not None:
                elapsed = time.time() - last
                delay = limits.min_interval_seconds - elapsed
                if delay > 0:
                    # Honour the configured interval instead of silently
                    # truncating it; slow providers need long gaps.
                    time.sleep(min(delay, 30.0))

    def quota(self, provider: str) -> Dict[str, Any]:
        limits = self._limits_for(provider)
        now = int(time.time())
        day_start = int(
            datetime.now(timezone.utc)
            .replace(hour=0, minute=0, second=0, microsecond=0)
            .timestamp()
        )
        window_used = self.rate_limits.count_since(provider, now - limits.window_seconds)
        day_used = self.rate_limits.count_since(provider, day_start)
        return {
            "provider": provider,
            "window_used": window_used,
            "window_limit": limits.max_requests,
            "window_seconds": limits.window_seconds,
            "daily_used": day_used,
            "daily_budget": limits.daily_budget,
        }

    # -- robots -------------------------------------------------------------
    def robots_allowed(self, url: str) -> bool:
        """Public, non-raising wrapper used by the spider before navigation."""
        try:
            self._assert_robots_allowed(url)
            return True
        except RobotsDenied:
            return False

    def _assert_robots_allowed(self, url: str) -> None:
        parts = urlsplit(url)
        if not parts.scheme.startswith("http"):
            return
        origin = "{}://{}".format(parts.scheme, parts.netloc)
        parser = self._robots_for(origin)
        if parser is None:
            return
        target = urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))
        if not parser.can_fetch(self.settings.user_agent, target):
            raise RobotsDenied(
                "robots.txt for {} disallows this path; MarketPulse will not fetch it".format(
                    parts.netloc
                ),
                provider="robots",
                url=_redact_url(target),
            )

    def _robots_for(self, origin: str) -> Optional[RobotFileParser]:
        cached = self._robots_cache.get(origin)
        now = time.time()
        if cached and cached[1] > now:
            return cached[0]

        robots_url = origin + "/robots.txt"
        try:
            response = self.get(
                "robots",
                robots_url,
                ttl=self.settings.cache_ttls.get("robots", 86400),
                accept="text/plain",
                crawl=False,
            )
        except FetchError as exc:
            if exc.status in (401, 403, 404, 410):
                # No rules published: treat as unrestricted.
                parser = RobotFileParser()
                parser.parse([])
                self._robots_cache[origin] = (parser, now + 3600)
                return parser
            # RFC 9309: if robots.txt is unreachable, assume disallowed.
            log.warning("robots.txt unreachable for %s (%s); skipping crawl", origin, exc)
            parser = RobotFileParser()
            parser.parse(["User-agent: *", "Disallow: /"])
            self._robots_cache[origin] = (parser, now + 600)
            return parser

        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        self._robots_cache[origin] = (parser, now + 3600)
        return parser

    # -- transport ----------------------------------------------------------
    def _request_with_retries(
        self, provider: str, url: str, headers: Dict[str, str]
    ) -> requests.Response:
        attempts = max(1, self.settings.max_retries + 1)
        last_error: Optional[Exception] = None
        for attempt in range(attempts):
            try:
                self.stats.requests += 1
                response = self.session.get(
                    url, headers=headers, timeout=self.settings.request_timeout
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_error = exc
                if attempt + 1 >= attempts:
                    raise ProviderUnavailable(
                        "network error talking to {}: {}".format(provider, type(exc).__name__),
                        provider=provider,
                        url=_redact_url(url),
                    ) from exc
                self._sleep_backoff(attempt)
                continue
            except requests.RequestException as exc:
                raise FetchError(
                    "request to {} failed: {}".format(provider, exc),
                    provider=provider,
                    url=_redact_url(url),
                ) from exc

            status = response.status_code
            self.rate_limits.record(provider, "GET", _redact_url(url), status)

            if status == 429:
                # Respect the provider's answer. Retrying a 429 immediately just
                # burns more of a quota that is already exhausted, and often gets
                # the client blocked for longer.
                raw_retry = response.headers.get("Retry-After")
                retry_after = int(raw_retry) if (raw_retry or "").isdigit() else None
                raise RateLimited(
                    "{} rate-limited this request (HTTP 429); backing off".format(provider),
                    provider=provider,
                    retry_after=retry_after,
                )

            if 500 <= status < 600:
                last_error = FetchError(
                    "{} returned HTTP {}".format(provider, status),
                    provider=provider,
                    url=_redact_url(url),
                    status=status,
                )
                if attempt + 1 >= attempts:
                    break
                self._sleep_backoff(attempt)
                continue

            return response

        raise FetchError(
            "{} failed after {} attempts: {}".format(provider, attempts, last_error),
            provider=provider,
            url=_redact_url(url),
        )

    def _user_agent_for(self, provider: str, url: str) -> str:
        """SEC asks that every caller identify itself with a contact address."""
        host = urlsplit(url).netloc.lower()
        if (provider == "sec" or host.endswith("sec.gov")) and self.settings.sec_user_agent:
            return self.settings.sec_user_agent
        return self.settings.user_agent

    def post_form_json(
        self,
        provider: str,
        url: str,
        form: Dict[str, Any],
        *,
        auth: Optional[Tuple[str, str]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Any:
        """POST a form and parse JSON (used for OAuth token exchange).

        Deliberately uncached: credentials and short-lived tokens must never be
        written to the HTTP cache.
        """
        if self.settings.offline:
            raise ProviderUnavailable("offline mode is enabled", provider=provider)
        self._enforce_rate_limit(provider)
        request_headers = {
            "User-Agent": self._user_agent_for(provider, url),
            "Accept": "application/json",
        }
        if headers:
            request_headers.update(headers)
        last_error: Optional[Exception] = None
        for attempt in range(2):
            try:
                self.stats.requests += 1
                response = self.session.post(
                    url,
                    data=form,
                    auth=auth,
                    headers=request_headers,
                    timeout=self.settings.request_timeout,
                )
            except requests.RequestException as exc:
                last_error = exc
                if attempt == 1:
                    raise ProviderUnavailable(
                        "network error during {} authentication: {}".format(
                            provider, type(exc).__name__
                        ),
                        provider=provider,
                    ) from exc
                self._sleep_backoff(attempt)
                continue
            self.rate_limits.record(provider, "POST", _redact_url(url), response.status_code)
            if response.status_code >= 400:
                last_error = FetchError(
                    "{} returned HTTP {}".format(provider, response.status_code),
                    provider=provider,
                    status=response.status_code,
                )
                if response.status_code == 429 and attempt == 0:
                    self._sleep_backoff(attempt)
                    continue
                break
            try:
                return response.json()
            except ValueError as exc:
                raise FetchError(
                    "{} returned non-JSON authentication response".format(provider),
                    provider=provider,
                    status=response.status_code,
                ) from exc
        raise FetchError(
            "{} authentication failed: {}".format(provider, last_error), provider=provider
        )

    @staticmethod
    def _sleep_backoff(attempt: int, override: Optional[float] = None) -> None:
        delay = override if override is not None else (0.6 * (2**attempt)) + random.uniform(0, 0.4)
        time.sleep(min(max(delay, 0.1), 10.0))

    @staticmethod
    def _build_url(url: str, params: Optional[Dict[str, Any]]) -> str:
        if not params:
            return url
        parts = urlsplit(url)
        query = parse_qsl(parts.query, keep_blank_values=True) + [
            (k, "" if v is None else str(v)) for k, v in params.items() if v is not None
        ]
        return urlunsplit(
            (parts.scheme, parts.netloc, parts.path, urlencode(sorted(query)), parts.fragment)
        )
