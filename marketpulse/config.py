"""Runtime configuration for MarketPulse.

Everything is configurable through environment variables (optionally loaded from
a local ``.env`` file) so that API keys never have to live in source control.
No secret is ever written to a log, the HTTP cache, or an API response.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"


def _load_env_file(path: Path) -> Dict[str, str]:
    """Minimal ``.env`` parser (no external dependency).

    Supports ``KEY=value``, optional ``export`` prefix, single/double quotes and
    ``#`` comments on their own line. Existing process environment wins, which
    is what you want for ephemeral overrides such as ``ALPHA_VANTAGE_KEY=...``.
    """
    values: Dict[str, str] = {}
    if not path.exists():
        return values
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key:
            values[key] = value
    return values


@dataclass(frozen=True)
class RateLimit:
    """A spend budget for one provider.

    ``max_requests`` / ``window_seconds`` is a sliding window enforced against a
    persistent request log (so limits hold across processes and restarts).
    ``min_interval_seconds`` spaces out bursts, and ``daily_budget`` is an
    optional hard ceiling for providers such as Alpha Vantage whose free tier is
    counted per day rather than per minute.
    """

    max_requests: int
    window_seconds: int
    min_interval_seconds: float = 0.0
    daily_budget: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "max_requests": self.max_requests,
            "window_seconds": self.window_seconds,
            "min_interval_seconds": self.min_interval_seconds,
            "daily_budget": self.daily_budget,
        }


@dataclass(frozen=True)
class ScannerThresholds:
    """Tunable rules for the opportunity scanner.

    All thresholds are *comparisons against stored data*, never predictions. A
    rule that cannot be evaluated (not enough history) reports
    ``insufficient_data`` rather than guessing.
    """

    volume_zscore: float = 2.5
    volume_min_bars: int = 20
    price_move_pct: float = 7.0
    price_move_window: int = 5
    sentiment_extreme: float = 0.45
    sentiment_min_items: int = 3
    news_burst_count: int = 3
    news_burst_window_hours: int = 24
    trend_fast: int = 20
    trend_slow: int = 50
    trend_change_window: int = 5
    breakout_window: int = 20
    breakout_min_pct: float = 0.0
    min_history_bars: int = 30
    min_quote_volume_usd: float = 0.0
    kinds: Tuple[str, ...] = ("crypto", "stock", "etf")

    def to_dict(self) -> Dict[str, Any]:
        data = {
            "volume_zscore": self.volume_zscore,
            "volume_min_bars": self.volume_min_bars,
            "price_move_pct": self.price_move_pct,
            "price_move_window": self.price_move_window,
            "sentiment_extreme": self.sentiment_extreme,
            "sentiment_min_items": self.sentiment_min_items,
            "news_burst_count": self.news_burst_count,
            "news_burst_window_hours": self.news_burst_window_hours,
            "trend_fast": self.trend_fast,
            "trend_slow": self.trend_slow,
            "trend_change_window": self.trend_change_window,
            "breakout_window": self.breakout_window,
            "breakout_min_pct": self.breakout_min_pct,
            "min_history_bars": self.min_history_bars,
            "min_quote_volume_usd": self.min_quote_volume_usd,
            "kinds": list(self.kinds),
        }
        return data

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "ScannerThresholds":
        if not data:
            return cls()
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        cleaned: Dict[str, Any] = {}
        for key, value in data.items():
            if key not in known or value is None:
                continue
            if key == "kinds":
                cleaned[key] = tuple(str(k) for k in value)
            elif isinstance(getattr(cls(), key), int) and not isinstance(getattr(cls(), key), bool):
                cleaned[key] = int(value)
            else:
                cleaned[key] = float(value)
        return replace(cls(), **cleaned)


@dataclass(frozen=True)
class FeedSource:
    name: str
    url: str
    category: str

    def to_dict(self) -> Dict[str, str]:
        return {"name": self.name, "url": self.url, "category": self.category}


DEFAULT_FEEDS: Tuple[FeedSource, ...] = (
    FeedSource("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss", "crypto"),
    FeedSource("Cointelegraph", "https://cointelegraph.com/rss", "crypto"),
    FeedSource("CNBC Markets", "https://www.cnbc.com/id/100003114/device/rss/rss.html", "markets"),
    FeedSource("BBC Business", "https://feeds.bbci.co.uk/news/business/rss.xml", "macro"),
    FeedSource("SEC Press Releases", "https://www.sec.gov/news/pressreleases.rss", "regulatory"),
)

DEFAULT_CRYPTO_IDS: Tuple[str, ...] = (
    "bitcoin",
    "ethereum",
    "solana",
    "chainlink",
    "cardano",
    "ripple",
)

DEFAULT_EQUITY_SYMBOLS: Tuple[str, ...] = ("AAPL", "MSFT", "NVDA", "SPY")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    data_dir: Path = PROJECT_ROOT / "data"
    db_filename: str = "marketpulse.db"
    log_level: str = "INFO"

    host: str = "127.0.0.1"
    port: int = 8787
    cors_origins: Tuple[str, ...] = ("http://localhost:5173", "http://127.0.0.1:5173")

    user_agent: str = (
        "MarketPulse/0.1 (local research tool; contact: set SEC_USER_AGENT)"
    )
    sec_user_agent: str = ""
    request_timeout: float = 20.0
    max_retries: int = 2

    alpha_vantage_key: str = ""
    coingecko_demo_key: str = ""

    reddit_client_id: str = ""
    reddit_client_secret: str = ""

    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = ""
    ollama_timeout: float = 120.0
    enable_ollama: bool = True

    offline: bool = False

    # Spider: local browser-agent missions. Enabled by default but every
    # capability degrades independently, so a missing browser or model never
    # breaks the rest of the app.
    spider_enabled: bool = True
    spider_headless: bool = False
    spider_max_pages: int = 25
    spider_max_minutes: int = 10
    spider_max_per_domain: int = 4
    spider_open_web: bool = False
    spider_allowed_domains: Tuple[str, ...] = ()
    spider_model: str = "qwen3:8b"
    spider_report_language: str = "no"
    exa_api_key: str = ""

    # Sniper. Trading itself is always local; these keys only enable live
    # Jupiter quotes/execution and a reliable Solana RPC. Paper and backtests
    # work with no key at all.
    trading_enabled: bool = True
    jupiter_api_key: str = ""
    helius_api_key: str = ""
    solana_rpc_url: str = ""
    trading_scan_time_utc: str = "00:10"
    trading_guard_minutes: int = 15
    token_min_liquidity_usd: float = 250_000.0
    token_min_volume_24h_usd: float = 100_000.0

    crypto_ids: Tuple[str, ...] = DEFAULT_CRYPTO_IDS
    equity_symbols: Tuple[str, ...] = DEFAULT_EQUITY_SYMBOLS
    feeds: Tuple[FeedSource, ...] = DEFAULT_FEEDS

    crypto_market_limit: int = 60
    crypto_history_days: int = 180
    news_limit_per_feed: int = 40
    reddit_subreddits: Tuple[str, ...] = ("wallstreetbets", "CryptoCurrency")

    cache_ttls: Dict[str, int] = field(
        default_factory=lambda: {
            "coingecko": 120,
            "coingecko_history": 900,
            "alphavantage": 900,
            "sec": 3600,
            "news": 600,
            "reddit": 600,
            "binance": 3600,
            "jupiter": 5,
            "robots": 86400,
            "company_tickers": 604800,
        }
    )

    rate_limits: Dict[str, RateLimit] = field(
        default_factory=lambda: {
            # CoinGecko's free public API allows roughly 5-15 calls/minute. In
            # practice the floor is enforced at ~5/min, so pace at that rate and
            # treat a 429 as a stop signal rather than retrying into it.
            "coingecko": RateLimit(max_requests=5, window_seconds=60, min_interval_seconds=2.5),
            "alphavantage": RateLimit(
                max_requests=5, window_seconds=60, min_interval_seconds=1.0, daily_budget=25
            ),
            # SEC asks for <=10 requests/second and a descriptive User-Agent.
            "sec": RateLimit(max_requests=30, window_seconds=60, min_interval_seconds=0.15),
            "rss": RateLimit(max_requests=10, window_seconds=60, min_interval_seconds=1.0),
            # Spider page fallback (only used when Chrome is unavailable).
            "spider": RateLimit(max_requests=20, window_seconds=60, min_interval_seconds=1.0),
            "reddit": RateLimit(max_requests=10, window_seconds=60, min_interval_seconds=2.0),
            # Binance public market data: 1200 request weight/minute. We only
            # backfill once per symbol, so a conservative 30/min is plenty.
            "binance": RateLimit(max_requests=30, window_seconds=60, min_interval_seconds=1.0),
            # Jupiter free tier is 1 request/second. Quotes are never cached.
            "jupiter": RateLimit(max_requests=30, window_seconds=60, min_interval_seconds=1.0),
            "robots": RateLimit(max_requests=10, window_seconds=60, min_interval_seconds=0.2),
            # CoinMarketCap's public detail endpoint and Binance's public CMS
            # announcement endpoint. One research run is a single-digit call
            # count, paced so a manual refresh cannot burst either site.
            "research": RateLimit(max_requests=40, window_seconds=60, min_interval_seconds=0.3),
            # GeckoTerminal's public tier advertises ~10 calls/minute but
            # throttles bursts below that in practice. One research run needs
            # 13 calls (six holder snapshots, one multi-token pool lookup and
            # six large-trade queries), so pace at 15s and let the cache absorb
            # repeat runs.
            "geckoterminal": RateLimit(
                max_requests=20, window_seconds=60, min_interval_seconds=15.0
            ),
            # Mastodon's public hashtag timeline needs no key. One call per
            # watchlist asset, paced politely.
            "mastodon": RateLimit(max_requests=20, window_seconds=60, min_interval_seconds=1.0),
        }
    )

    scanner: ScannerThresholds = field(default_factory=ScannerThresholds)

    @property
    def db_path(self) -> Path:
        return self.data_dir / self.db_filename

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def missions_dir(self) -> Path:
        return self.data_dir / "missions"

    @property
    def browser_profile_dir(self) -> Path:
        return self.data_dir / "chrome-profile"

    @property
    def browser_driver_path(self) -> Path:
        return PROJECT_ROOT / "marketpulse" / "spider" / "browser_driver.mjs"

    @property
    def signer_path(self) -> Path:
        return PROJECT_ROOT / "marketpulse" / "trading" / "signer.mjs"

    @property
    def wallets_dir(self) -> Path:
        return self.data_dir / "wallets"

    @property
    def rpc_url(self) -> str:
        if self.solana_rpc_url:
            return self.solana_rpc_url
        if self.helius_api_key:
            return "https://mainnet.helius-rpc.com/?api-key={}".format(self.helius_api_key)
        return "https://api.mainnet-beta.solana.com"

    @property
    def live_ready(self) -> bool:
        return bool(self.jupiter_api_key)

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.missions_dir.mkdir(parents=True, exist_ok=True)
        self.browser_profile_dir.mkdir(parents=True, exist_ok=True)
        self.wallets_dir.mkdir(parents=True, exist_ok=True)

    def provider_key_present(self, provider: str) -> bool:
        if provider == "alphavantage":
            return bool(self.alpha_vantage_key)
        if provider == "reddit":
            return bool(self.reddit_client_id and self.reddit_client_secret)
        return True

    @classmethod
    def from_env(cls, env_file: Optional[Path] = DEFAULT_ENV_FILE) -> "Settings":
        file_values = _load_env_file(env_file) if env_file else {}
        for key, value in file_values.items():
            os.environ.setdefault(key, value)

        data_dir = Path(_env("MARKETPULSE_DATA_DIR", str(PROJECT_ROOT / "data"))).expanduser()

        feeds_raw = _env("MARKETPULSE_FEEDS_JSON")
        feeds = DEFAULT_FEEDS
        if feeds_raw:
            try:
                import json

                parsed = json.loads(feeds_raw)
                feeds = tuple(
                    FeedSource(str(i["name"]), str(i["url"]), str(i.get("category", "general")))
                    for i in parsed
                )
            except (ValueError, KeyError, TypeError):
                feeds = DEFAULT_FEEDS

        crypto_raw = _env("MARKETPULSE_CRYPTO_IDS")
        crypto_ids = (
            tuple(x.strip() for x in crypto_raw.split(",") if x.strip())
            if crypto_raw
            else DEFAULT_CRYPTO_IDS
        )
        equity_raw = _env("MARKETPULSE_EQUITY_SYMBOLS")
        equity_symbols = (
            tuple(x.strip().upper() for x in equity_raw.split(",") if x.strip())
            if equity_raw
            else DEFAULT_EQUITY_SYMBOLS
        )
        subreddit_raw = _env("MARKETPULSE_SUBREDDITS")
        subreddits = (
            tuple(x.strip() for x in subreddit_raw.split(",") if x.strip())
            if subreddit_raw
            else ("wallstreetbets", "CryptoCurrency")
        )

        return cls(
            data_dir=data_dir,
            db_filename=_env("MARKETPULSE_DB", "marketpulse.db"),
            log_level=_env("MARKETPULSE_LOG_LEVEL", "INFO").upper(),
            host=_env("MARKETPULSE_HOST", "127.0.0.1"),
            port=_env_int("MARKETPULSE_PORT", 8787),
            user_agent=_env(
                "MARKETPULSE_USER_AGENT",
                "MarketPulse/0.1 (local research tool; contact: set SEC_USER_AGENT)",
            ),
            sec_user_agent=_env("SEC_USER_AGENT"),
            request_timeout=_env_float("MARKETPULSE_TIMEOUT", 20.0),
            max_retries=_env_int("MARKETPULSE_MAX_RETRIES", 2),
            alpha_vantage_key=_env("ALPHA_VANTAGE_API_KEY") or _env("ALPHA_VANTAGE_KEY"),
            coingecko_demo_key=_env("COINGECKO_DEMO_API_KEY"),
            reddit_client_id=_env("REDDIT_CLIENT_ID"),
            reddit_client_secret=_env("REDDIT_CLIENT_SECRET"),
            ollama_base_url=_env("OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
            ollama_model=_env("OLLAMA_MODEL"),
            ollama_timeout=_env_float("OLLAMA_TIMEOUT", 120.0),
            enable_ollama=_env_bool("MARKETPULSE_ENABLE_OLLAMA", True),
            offline=_env_bool("MARKETPULSE_OFFLINE", False),
            spider_enabled=_env_bool("MARKETPULSE_SPIDER_ENABLED", True),
            spider_headless=_env_bool("MARKETPULSE_SPIDER_HEADLESS", False),
            spider_max_pages=_env_int("MARKETPULSE_SPIDER_MAX_PAGES", 25),
            spider_max_minutes=_env_int("MARKETPULSE_SPIDER_MAX_MINUTES", 10),
            spider_max_per_domain=_env_int("MARKETPULSE_SPIDER_MAX_PER_DOMAIN", 4),
            spider_open_web=_env_bool("MARKETPULSE_SPIDER_OPEN_WEB", False),
            spider_allowed_domains=tuple(
                d.strip().lower().lstrip(".")
                for d in _env("MARKETPULSE_SPIDER_ALLOWED_DOMAINS").split(",")
                if d.strip()
            ),
            spider_model=_env("MARKETPULSE_SPIDER_MODEL") or _env("OLLAMA_MODEL") or "qwen3:8b",
            spider_report_language=_env("MARKETPULSE_REPORT_LANG", "no"),
            exa_api_key=_env("EXA_API_KEY"),
            trading_enabled=_env_bool("MARKETPULSE_TRADING_ENABLED", True),
            jupiter_api_key=_env("JUPITER_API_KEY"),
            helius_api_key=_env("HELIUS_API_KEY"),
            solana_rpc_url=_env("SOLANA_RPC_URL"),
            trading_scan_time_utc=_env("MARKETPULSE_TRADING_SCAN_TIME", "00:10"),
            trading_guard_minutes=_env_int("MARKETPULSE_TRADING_GUARD_MINUTES", 15),
            token_min_liquidity_usd=_env_float("MARKETPULSE_MIN_TOKEN_LIQUIDITY_USD", 250_000.0),
            token_min_volume_24h_usd=_env_float("MARKETPULSE_MIN_TOKEN_VOLUME_24H_USD", 100_000.0),
            crypto_ids=crypto_ids,
            equity_symbols=equity_symbols,
            feeds=feeds,
            crypto_market_limit=_env_int("MARKETPULSE_CRYPTO_MARKET_LIMIT", 60),
            crypto_history_days=_env_int("MARKETPULSE_CRYPTO_HISTORY_DAYS", 180),
            news_limit_per_feed=_env_int("MARKETPULSE_NEWS_LIMIT", 40),
            reddit_subreddits=subreddits,
        )


def load_settings(env_file: Optional[Path] = DEFAULT_ENV_FILE) -> Settings:
    settings = Settings.from_env(env_file)
    settings.ensure_dirs()
    return settings
