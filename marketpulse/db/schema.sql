-- MarketPulse schema (SQLite).
--
-- Conventions
--   * Time-series / observation times are INTEGER epoch seconds in UTC.
--   * Audit and bookkeeping times are ISO-8601 UTC TEXT ("2026-11-05T16:36:00Z").
--   * Every table that stores derived data also stores the inputs' timestamps so
--     a reader can tell *when* a claim was true, not just when it was written.
--   * Only facts are stored without provenance; JSON blobs always carry source
--     and as-of fields.

CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- Universe
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS assets (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol         TEXT NOT NULL,
    name           TEXT NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('crypto','stock','etf','forex','commodity','index')),
    provider       TEXT,
    external_id    TEXT,
    cik            TEXT,
    currency       TEXT NOT NULL DEFAULT 'USD',
    exchange       TEXT,
    sector         TEXT,
    metadata_json  TEXT NOT NULL DEFAULT '{}',
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    UNIQUE (symbol, kind)
);
CREATE INDEX IF NOT EXISTS idx_assets_kind ON assets(kind);
CREATE UNIQUE INDEX IF NOT EXISTS idx_assets_provider_external
    ON assets(provider, external_id) WHERE external_id IS NOT NULL;

-- Latest observation per asset. Overwritten on refresh, so its row count is
-- bounded by the universe rather than by polling frequency.
CREATE TABLE IF NOT EXISTS quotes (
    asset_id      INTEGER PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    price         REAL NOT NULL,
    volume        REAL,
    change_pct    REAL,
    market_cap    REAL,
    source_ts     INTEGER NOT NULL,
    fetched_at    TEXT NOT NULL,
    source        TEXT NOT NULL
);

-- Daily OHLCV history. One row per asset per provider day.
CREATE TABLE IF NOT EXISTS price_bars (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id    INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    granularity TEXT NOT NULL DEFAULT '1d',
    ts          INTEGER NOT NULL,
    open        REAL,
    high        REAL,
    low         REAL,
    close       REAL NOT NULL,
    volume      REAL,
    source      TEXT NOT NULL,
    fetched_at  TEXT NOT NULL,
    UNIQUE (asset_id, granularity, ts)
);
CREATE INDEX IF NOT EXISTS idx_price_bars_asset_ts ON price_bars(asset_id, ts DESC);

-- ---------------------------------------------------------------------------
-- News, sentiment, filings
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS news_items (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    source             TEXT NOT NULL,
    category           TEXT,
    url                TEXT NOT NULL,
    url_hash           TEXT NOT NULL UNIQUE,
    title              TEXT NOT NULL,
    title_hash         TEXT NOT NULL UNIQUE,
    summary            TEXT,
    author             TEXT,
    published_ts       INTEGER,
    fetched_at         TEXT NOT NULL,
    sentiment          REAL,
    sentiment_label    TEXT,
    sentiment_method   TEXT,
    tags_json          TEXT NOT NULL DEFAULT '[]',
    raw_json           TEXT
);
CREATE INDEX IF NOT EXISTS idx_news_published ON news_items(published_ts DESC);
CREATE INDEX IF NOT EXISTS idx_news_source ON news_items(source);

CREATE TABLE IF NOT EXISTS news_assets (
    news_id   INTEGER NOT NULL REFERENCES news_items(id) ON DELETE CASCADE,
    asset_id  INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    relevance REAL NOT NULL DEFAULT 0.5,
    method    TEXT NOT NULL DEFAULT 'symbol_match',
    PRIMARY KEY (news_id, asset_id)
);

CREATE TABLE IF NOT EXISTS filings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id    INTEGER REFERENCES assets(id) ON DELETE SET NULL,
    cik         TEXT NOT NULL,
    accession   TEXT NOT NULL UNIQUE,
    form_type   TEXT NOT NULL,
    filed_ts    INTEGER,
    title       TEXT,
    url         TEXT,
    source      TEXT NOT NULL DEFAULT 'sec-edgar',
    fetched_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_filings_asset ON filings(asset_id, filed_ts DESC);

-- ---------------------------------------------------------------------------
-- Analysis
-- ---------------------------------------------------------------------------
-- facts_json      : verified, computed, reproducible observations with evidence
-- interpretation_json : model-generated prose. Never merged into facts.
CREATE TABLE IF NOT EXISTS analyses (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id            INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    kind                TEXT NOT NULL DEFAULT 'composite',
    status              TEXT NOT NULL CHECK (status IN ('ok','degraded','failed')),
    verdict             TEXT,
    confidence          REAL,
    horizon             TEXT,
    facts_json          TEXT NOT NULL DEFAULT '[]',
    interpretation_json TEXT,
    evidence_json       TEXT NOT NULL DEFAULT '[]',
    data_as_of          TEXT,
    model               TEXT,
    prompt_version      TEXT,
    notes_json          TEXT NOT NULL DEFAULT '[]',
    error               TEXT,
    duration_ms         INTEGER,
    generated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_analyses_asset ON analyses(asset_id, generated_at DESC);
CREATE INDEX IF NOT EXISTS idx_analyses_generated ON analyses(generated_at DESC);

-- ---------------------------------------------------------------------------
-- Opportunity scanner
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS scan_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    status          TEXT NOT NULL DEFAULT 'running',
    config_json     TEXT NOT NULL DEFAULT '{}',
    assets_scanned  INTEGER NOT NULL DEFAULT 0,
    signals_found   INTEGER NOT NULL DEFAULT 0,
    error           TEXT
);
CREATE INDEX IF NOT EXISTS idx_scan_runs_started ON scan_runs(started_at DESC);

CREATE TABLE IF NOT EXISTS opportunities (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id         INTEGER NOT NULL REFERENCES scan_runs(id) ON DELETE CASCADE,
    asset_id       INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    signal_type    TEXT NOT NULL,
    severity       TEXT NOT NULL CHECK (severity IN ('low','medium','high')),
    score          REAL NOT NULL,
    headline       TEXT NOT NULL,
    facts_json     TEXT NOT NULL DEFAULT '[]',
    threshold_json TEXT NOT NULL DEFAULT '{}',
    created_at     TEXT NOT NULL,
    UNIQUE (run_id, asset_id, signal_type)
);
CREATE INDEX IF NOT EXISTS idx_opportunities_created ON opportunities(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_opportunities_type ON opportunities(signal_type);

-- Signal journal: one row per unique signal and its later result. Every row is
-- derived from opportunities or trade_signals; no source table is modified.
-- The key includes the bar, so a repeated scan of the same setup cannot inflate
-- the sample. Forward returns are raw close-to-close percentages at 5, 20 and
-- 60 stored daily bars and stay NULL until those bars exist.
CREATE TABLE IF NOT EXISTS signal_journal (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source          TEXT NOT NULL CHECK (source IN ('scanner','sniper')),
    source_id       INTEGER NOT NULL,
    asset_id        INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    symbol          TEXT NOT NULL,
    rule            TEXT NOT NULL,
    direction       TEXT NOT NULL CHECK (direction IN ('long','short','neutral')),
    regime          TEXT,
    regime_risk_off INTEGER,
    regime_source   TEXT,
    signal_bar_ts   INTEGER NOT NULL,
    signal_at       TEXT NOT NULL,
    entry_close     REAL NOT NULL,
    occurrences     INTEGER NOT NULL DEFAULT 1,
    fwd_5d_pct      REAL,
    fwd_20d_pct     REAL,
    fwd_60d_pct     REAL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (source, asset_id, rule, signal_bar_ts)
);
CREATE INDEX IF NOT EXISTS idx_signal_journal_bar ON signal_journal(signal_bar_ts DESC);
CREATE INDEX IF NOT EXISTS idx_signal_journal_direction ON signal_journal(direction, signal_bar_ts DESC);

-- ---------------------------------------------------------------------------
-- Watchlist and alerts (no order execution anywhere in this system)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS watchlist (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id   INTEGER NOT NULL UNIQUE REFERENCES assets(id) ON DELETE CASCADE,
    note       TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alert_rules (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id        INTEGER REFERENCES assets(id) ON DELETE CASCADE,
    signal_type     TEXT NOT NULL,
    min_severity    TEXT NOT NULL DEFAULT 'medium',
    active          INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    last_fired_ts   INTEGER
);

CREATE TABLE IF NOT EXISTS alert_events (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id        INTEGER REFERENCES alert_rules(id) ON DELETE CASCADE,
    opportunity_id INTEGER REFERENCES opportunities(id) ON DELETE SET NULL,
    asset_id       INTEGER REFERENCES assets(id) ON DELETE SET NULL,
    message        TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    acknowledged   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_alert_events_created ON alert_events(created_at DESC);

-- ---------------------------------------------------------------------------
-- Provider observability + HTTP cache + rate limiting
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS provider_runs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    provider     TEXT NOT NULL,
    operation    TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('ok','degraded','error','skipped')),
    started_at   TEXT NOT NULL,
    finished_at  TEXT NOT NULL,
    duration_ms  INTEGER,
    items        INTEGER NOT NULL DEFAULT 0,
    requests     INTEGER NOT NULL DEFAULT 0,
    cache_hits   INTEGER NOT NULL DEFAULT 0,
    error        TEXT,
    detail_json  TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_provider_runs_started ON provider_runs(started_at DESC);

CREATE TABLE IF NOT EXISTS http_cache (
    cache_key    TEXT PRIMARY KEY,
    provider     TEXT NOT NULL,
    url          TEXT NOT NULL,
    status       INTEGER NOT NULL,
    content_type TEXT,
    etag         TEXT,
    body         BLOB NOT NULL,
    fetched_at   TEXT NOT NULL,
    expires_ts   INTEGER NOT NULL,
    bytes        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_http_cache_expiry ON http_cache(expires_ts);

CREATE TABLE IF NOT EXISTS request_log (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    ts       INTEGER NOT NULL,
    method   TEXT NOT NULL DEFAULT 'GET',
    url      TEXT NOT NULL,
    status   INTEGER NOT NULL DEFAULT 0
);

-- ---------------------------------------------------------------------------
-- Spider missions
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS missions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    goal         TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'early_entry',
    symbols_json TEXT NOT NULL DEFAULT '[]',
    status       TEXT NOT NULL DEFAULT 'queued'
                 CHECK (status IN ('queued','planning','running','completed','failed','cancelled','interrupted')),
    mode         TEXT NOT NULL DEFAULT 'headed',
    budget_json  TEXT NOT NULL DEFAULT '{}',
    plan_json    TEXT NOT NULL DEFAULT '{}',
    report_json  TEXT NOT NULL DEFAULT '{}',
    model        TEXT,
    progress     INTEGER NOT NULL DEFAULT 0,
    message      TEXT,
    error        TEXT,
    created_at   TEXT NOT NULL,
    started_at   TEXT,
    finished_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_missions_created ON missions(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_missions_status ON missions(status);

CREATE TABLE IF NOT EXISTS mission_steps (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id  INTEGER NOT NULL REFERENCES missions(id) ON DELETE CASCADE,
    idx         INTEGER NOT NULL,
    action      TEXT NOT NULL,
    target      TEXT,
    reason      TEXT,
    status      TEXT NOT NULL DEFAULT 'pending',
    started_at  TEXT,
    finished_at TEXT,
    duration_ms INTEGER,
    items       INTEGER NOT NULL DEFAULT 0,
    error       TEXT,
    detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_mission_steps_mission ON mission_steps(mission_id, idx);

CREATE TABLE IF NOT EXISTS mission_pages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id      INTEGER NOT NULL REFERENCES missions(id) ON DELETE CASCADE,
    step_id         INTEGER REFERENCES mission_steps(id) ON DELETE SET NULL,
    url             TEXT NOT NULL,
    final_url       TEXT,
    domain          TEXT,
    title           TEXT,
    status          TEXT NOT NULL DEFAULT 'ok',
    http_status     INTEGER,
    fetched_at      TEXT NOT NULL,
    published_at    TEXT,
    content_hash    TEXT,
    text            TEXT,
    screenshot_path TEXT,
    bytes           INTEGER NOT NULL DEFAULT 0,
    robots_allowed  INTEGER NOT NULL DEFAULT 1,
    error           TEXT
);
CREATE INDEX IF NOT EXISTS idx_mission_pages_mission ON mission_pages(mission_id, id);
CREATE INDEX IF NOT EXISTS idx_mission_pages_hash ON mission_pages(content_hash);

CREATE TABLE IF NOT EXISTS mission_findings (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id      INTEGER NOT NULL REFERENCES missions(id) ON DELETE CASCADE,
    symbol          TEXT,
    kind            TEXT NOT NULL DEFAULT 'fact' CHECK (kind IN ('fact','interpretation')),
    claim           TEXT NOT NULL,
    value           TEXT,
    unit            TEXT,
    quote           TEXT,
    source_url      TEXT,
    source_title    TEXT,
    source_domain   TEXT,
    published_at    TEXT,
    retrieved_at    TEXT NOT NULL,
    content_hash    TEXT,
    confidence      REAL NOT NULL DEFAULT 0.5,
    corroboration   TEXT NOT NULL DEFAULT 'single-source',
    evidence_json   TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_mission_findings_mission ON mission_findings(mission_id, id);

CREATE TABLE IF NOT EXISTS mission_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id INTEGER NOT NULL REFERENCES missions(id) ON DELETE CASCADE,
    level      TEXT NOT NULL DEFAULT 'info',
    message    TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mission_events_mission ON mission_events(mission_id, id);
CREATE INDEX IF NOT EXISTS idx_request_log_provider_ts ON request_log(provider, ts DESC);

-- ---------------------------------------------------------------------------
-- Local automation
-- ---------------------------------------------------------------------------
-- One row owns the schedule. It lives in SQLite so a restart resumes the same
-- cadence instead of starting a second daily job from scratch.
CREATE TABLE IF NOT EXISTS automation_config (
    id               INTEGER PRIMARY KEY CHECK (id = 1),
    enabled          INTEGER NOT NULL DEFAULT 0,
    interval_minutes INTEGER NOT NULL DEFAULT 1440,
    next_run_at      TEXT,
    last_run_at      TEXT,
    last_result      TEXT,
    last_message     TEXT,
    updated_at       TEXT NOT NULL
);

-- One dated briefing per day. The UNIQUE date is the idempotency guard: a second
-- tick (or a restarted process) can only update the row, never create another.
CREATE TABLE IF NOT EXISTS briefings (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    briefing_date  TEXT NOT NULL UNIQUE,
    status         TEXT NOT NULL DEFAULT 'running'
                   CHECK (status IN ('running','completed','degraded','failed','skipped')),
    title          TEXT NOT NULL,
    scope          TEXT NOT NULL DEFAULT 'watchlist',
    symbols_json   TEXT NOT NULL DEFAULT '[]',
    summary_json   TEXT NOT NULL DEFAULT '[]',
    sources_json   TEXT NOT NULL DEFAULT '[]',
    report_json    TEXT NOT NULL DEFAULT '{}',
    sync_json      TEXT NOT NULL DEFAULT '{}',
    mission_id     INTEGER REFERENCES missions(id) ON DELETE SET NULL,
    started_at     TEXT NOT NULL,
    generated_at   TEXT,
    error          TEXT
);
CREATE INDEX IF NOT EXISTS idx_briefings_date ON briefings(briefing_date DESC);
CREATE INDEX IF NOT EXISTS idx_briefings_mission ON briefings(mission_id);

-- ---------------------------------------------------------------------------
-- Sniper: paper/live trading desk
-- ---------------------------------------------------------------------------
-- Wallet secrets never live in SQLite. ``encrypted_key_path`` points at a file
-- encrypted with a key held in the macOS Keychain; the API returns only the
-- public address. Phantom is watch-only and has no key material here.
CREATE TABLE IF NOT EXISTS wallets (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    kind               TEXT NOT NULL CHECK (kind IN ('bot','phantom_watch')),
    network            TEXT NOT NULL DEFAULT 'solana-mainnet',
    address            TEXT NOT NULL,
    label              TEXT,
    encrypted_key_path TEXT,
    keychain_service   TEXT,
    keychain_account   TEXT,
    created_at         TEXT NOT NULL,
    UNIQUE (kind, address)
);

-- One row owns the bot's mode, caps and schedule. Live always starts disarmed
-- after a restart; the service enforces that rather than trusting the row.
CREATE TABLE IF NOT EXISTS bot_state (
    id                   INTEGER PRIMARY KEY CHECK (id = 1),
    mode                 TEXT NOT NULL DEFAULT 'paper'
                         CHECK (mode IN ('research','paper','live')),
    armed                INTEGER NOT NULL DEFAULT 0,
    kill_reason          TEXT,
    strategy             TEXT NOT NULL DEFAULT 'composite',
    risk_percent         REAL NOT NULL DEFAULT 0.5,
    daily_loss_percent   REAL NOT NULL DEFAULT 2.0,
    max_positions        INTEGER NOT NULL DEFAULT 3,
    max_asset_percent    REAL NOT NULL DEFAULT 20.0,
    max_invested_percent REAL NOT NULL DEFAULT 60.0,
    max_order_usd        REAL NOT NULL DEFAULT 100.0,
    slippage_bps         INTEGER NOT NULL DEFAULT 50,
    scan_time_utc        TEXT NOT NULL DEFAULT '00:10',
    guard_minutes        INTEGER NOT NULL DEFAULT 15,
    paper_cash           REAL NOT NULL DEFAULT 10000.0,
    gate_passed          INTEGER NOT NULL DEFAULT 0,
    gate_reason          TEXT,
    last_scan_at         TEXT,
    next_scan_at         TEXT,
    last_guard_at        TEXT,
    last_bar_ts          INTEGER,
    updated_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trade_signals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TEXT NOT NULL,
    bar_ts        INTEGER,
    asset_id      INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    symbol        TEXT NOT NULL,
    strategy      TEXT NOT NULL,
    direction     TEXT NOT NULL CHECK (direction IN ('long','wait')),
    score         REAL NOT NULL DEFAULT 0,
    entry         REAL,
    stop          REAL,
    target        REAL,
    rr            REAL,
    size_usd      REAL,
    confidence    REAL,
    facts_json    TEXT NOT NULL DEFAULT '[]',
    evidence_json TEXT NOT NULL DEFAULT '[]',
    status        TEXT NOT NULL DEFAULT 'new'
                  CHECK (status IN ('new','paper_open','live_open','expired','rejected','closed')),
    expires_at    TEXT,
    reason        TEXT
);
CREATE INDEX IF NOT EXISTS idx_trade_signals_created ON trade_signals(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_trade_signals_status ON trade_signals(status, created_at DESC);

CREATE TABLE IF NOT EXISTS orders (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id       TEXT NOT NULL UNIQUE,
    signal_id       INTEGER REFERENCES trade_signals(id) ON DELETE SET NULL,
    mode            TEXT NOT NULL CHECK (mode IN ('paper','live')),
    venue           TEXT NOT NULL DEFAULT 'jupiter',
    side            TEXT NOT NULL CHECK (side IN ('buy','sell')),
    asset_id        INTEGER REFERENCES assets(id) ON DELETE SET NULL,
    symbol          TEXT,
    input_mint      TEXT,
    output_mint     TEXT,
    amount_in       REAL,
    expected_out    REAL,
    min_out         REAL,
    quote_json      TEXT NOT NULL DEFAULT '{}',
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','submitted','confirmed','failed','cancelled')),
    tx_signature    TEXT UNIQUE,
    error           TEXT,
    created_at      TEXT NOT NULL,
    submitted_at    TEXT,
    confirmed_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_created ON orders(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status, created_at DESC);

CREATE TABLE IF NOT EXISTS fills (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id     INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    price        REAL NOT NULL,
    quantity     REAL NOT NULL,
    fee_usd      REAL NOT NULL DEFAULT 0,
    slippage_bps REAL NOT NULL DEFAULT 0,
    tx_signature TEXT,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fills_order ON fills(order_id);

CREATE TABLE IF NOT EXISTS positions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    mode          TEXT NOT NULL CHECK (mode IN ('paper','live')),
    asset_id      INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    symbol        TEXT NOT NULL,
    mint          TEXT,
    quantity      REAL NOT NULL,
    avg_entry     REAL NOT NULL,
    stop          REAL,
    target        REAL,
    signal_id     INTEGER REFERENCES trade_signals(id) ON DELETE SET NULL,
    status        TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
    opened_at     TEXT NOT NULL,
    closed_at     TEXT,
    exit_price    REAL,
    realized_pnl  REAL NOT NULL DEFAULT 0,
    fees_usd      REAL NOT NULL DEFAULT 0,
    close_reason  TEXT
);
CREATE INDEX IF NOT EXISTS idx_positions_status ON positions(mode, status, opened_at DESC);

CREATE TABLE IF NOT EXISTS portfolio_snapshots (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    mode           TEXT NOT NULL CHECK (mode IN ('paper','live')),
    ts             TEXT NOT NULL,
    equity         REAL NOT NULL,
    cash           REAL NOT NULL,
    invested       REAL NOT NULL,
    realized_pnl   REAL NOT NULL DEFAULT 0,
    unrealized_pnl REAL NOT NULL DEFAULT 0,
    payload_json   TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_portfolio_snapshots ON portfolio_snapshots(mode, ts DESC);

CREATE TABLE IF NOT EXISTS backtest_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TEXT NOT NULL,
    finished_at   TEXT,
    strategy      TEXT NOT NULL,
    params_json   TEXT NOT NULL DEFAULT '{}',
    universe_json TEXT NOT NULL DEFAULT '[]',
    start_ts      INTEGER,
    end_ts        INTEGER,
    bar_count     INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'running'
                  CHECK (status IN ('running','completed','failed')),
    metrics_json  TEXT NOT NULL DEFAULT '{}',
    equity_json   TEXT NOT NULL DEFAULT '[]',
    trades_json   TEXT NOT NULL DEFAULT '[]',
    gate_json     TEXT NOT NULL DEFAULT '{}',
    error         TEXT
);
CREATE INDEX IF NOT EXISTS idx_backtest_runs_created ON backtest_runs(created_at DESC);

CREATE TABLE IF NOT EXISTS backtest_trades (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id    INTEGER NOT NULL REFERENCES backtest_runs(id) ON DELETE CASCADE,
    symbol    TEXT NOT NULL,
    entry_ts  INTEGER NOT NULL,
    exit_ts   INTEGER NOT NULL,
    entry     REAL NOT NULL,
    exit      REAL NOT NULL,
    quantity  REAL NOT NULL,
    pnl       REAL NOT NULL,
    pnl_pct   REAL NOT NULL,
    reason    TEXT,
    bars_held INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_backtest_trades_run ON backtest_trades(run_id);

-- Audit and risk trail. Every refused signal is as important as a filled one:
-- it is how a reader checks the bot obeyed its own caps.
CREATE TABLE IF NOT EXISTS trading_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    mode       TEXT,
    level      TEXT NOT NULL DEFAULT 'info',
    kind       TEXT NOT NULL,
    message    TEXT NOT NULL,
    context_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_trading_events_created ON trading_events(created_at DESC);

-- The latest scan's per-symbol decisions. A disciplined stand-down must be
-- distinguishable from a broken desk without reading logs.
CREATE TABLE IF NOT EXISTS trading_scans (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    scanned_at    TEXT NOT NULL,
    mode          TEXT NOT NULL,
    strategy      TEXT,
    rule          TEXT,
    regime_json   TEXT NOT NULL DEFAULT '{}',
    results_json  TEXT NOT NULL DEFAULT '[]',
    signal_count  INTEGER NOT NULL DEFAULT 0,
    message       TEXT
);
CREATE INDEX IF NOT EXISTS idx_trading_scans_at ON trading_scans(scanned_at DESC);

-- Public-flow research. These rows are deliberately separate from the trading
-- tables: no scan, risk check, broker path or promotion gate reads them.
CREATE TABLE IF NOT EXISTS research_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL DEFAULT 'running'
                CHECK (status IN ('running','completed','failed')),
    symbols_json TEXT NOT NULL DEFAULT '[]',
    counts_json TEXT NOT NULL DEFAULT '{}',
    sources_json TEXT NOT NULL DEFAULT '[]',
    errors_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_research_runs_at ON research_runs(started_at DESC);

CREATE TABLE IF NOT EXISTS research_observations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      INTEGER REFERENCES research_runs(id) ON DELETE SET NULL,
    observed_at TEXT NOT NULL,
    fetched_at  TEXT NOT NULL,
    kind        TEXT NOT NULL,
    symbol      TEXT,
    source      TEXT NOT NULL,
    source_url  TEXT NOT NULL,
    title       TEXT,
    summary     TEXT,
    metrics_json TEXT NOT NULL DEFAULT '{}',
    raw_json    TEXT NOT NULL DEFAULT '{}',
    UNIQUE (kind, source_url, observed_at)
);
CREATE INDEX IF NOT EXISTS idx_research_observations_kind
    ON research_observations(kind, observed_at DESC);
CREATE INDEX IF NOT EXISTS idx_research_observations_symbol
    ON research_observations(symbol, observed_at DESC);
