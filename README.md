# MarketPulse

A local, evidence-first market research engine. It collects free market data, stores it in
SQLite, computes technical and sentiment facts deterministically, scans for unusual activity,
and optionally asks a local Ollama model to *explain* those facts — never to invent them.

Runs on a stock macOS Python 3.9 with no paid subscriptions, no cloud hosting and no mandatory
API keys.

**Public static demo:** [rakso8080.github.io/marketpulse](https://rakso8080.github.io/marketpulse/)
— the redesigned dashboard with fixed sample data. It is read-only and needs no Python server;
actions are disabled. The full app still runs locally.

> **Scope of this build.** A working local app: data collection, storage, analysis, opportunity
> scanning, a dependency-free dashboard, a browser research agent (“the spider”) that drives its
> own Chrome window and writes an evidence-first report, and a local scheduler that produces a
> dated daily briefing from the watchlist. The **Sniper** desk adds deterministic signals, hard
> risk caps, an event-driven backtester, paper fills and a guarded Solana live path. Live trading
> starts **disarmed** and cannot be armed until a passing backtest and a positive paper track
> record are both current. Missing
> against the full brief: a React/TypeScript UI (the equivalent dashboard is HTML/CSS/JS) and live
> order execution proven against a funded wallet — see [Not built yet](#not-built-yet).
> Everything described as working was exercised against the live APIs, a real browser or the
> test suite on this machine; the limits of that verification are stated in §13.

---

## 1. Environment findings

Inspected before any code was written:

| Item | Finding |
|---|---|
| Working directory | Empty at start |
| Python | **3.9.6** (`/usr/bin/python3`, macOS Command Line Tools) |
| Already installed | `requests 2.32.5`, `pandas 2.3.3`, `numpy 2.0.2`, `jinja2`, `tenacity` |
| **Not** installed | `fastapi`, `uvicorn`, `httpx`, `pydantic`, `starlette`, `sqlalchemy`, `aiosqlite`, `beautifulsoup4`, `apscheduler`, `feedparser`, `python-dotenv` |
| Node | v26.0.0, npm 11.12.1; `playwright-core` 1.64 installed for the spider (no bundled browser) |
| Chrome | Google Chrome installed at `/Applications/Google Chrome.app` |
| Ollama | Installed (0.15.2), **serving** on `127.0.0.1:11434`, model **`qwen3:8b`** pulled |
| API keys | `ALPHA_VANTAGE_API_KEY`, `SEC_USER_AGENT`, Reddit credentials: none set |
| Network | Live. CoinGecko, SEC, Reddit and RSS hosts all reachable |

The base service needs no install and changes no system settings; it uses the standard library
plus `requests`, which was already present. The spider adds one npm package (`playwright-core`)
that drives the Chrome already installed on the Mac, without downloading a second browser:

* **No SQLAlchemy** — a small explicit `sqlite3` layer instead.
* **No httpx** — one `requests`-based fetch layer.
* **No feedparser** — RSS/Atom parsed with `xml.etree`.
* **No FastAPI at runtime** — a framework-neutral router is served by a stdlib dev server, and
  mounts unchanged into FastAPI if/when it is installed.
* **No pandas in the hot path** — indicators are pure Python, so results are reproducible and
  auditable line by line.

---

## 2. Quick start

No install step is required on this machine. From the project root:

```bash
python3 -m marketpulse init      # create the SQLite database
python3 -m marketpulse sync      # collect crypto quotes/history + news
python3 -m marketpulse scan      # run the opportunity scanner
python3 -m marketpulse analyze bitcoin
python3 -m marketpulse automation --enable   # daily briefing, first run starts now
python3 -m marketpulse serve     # dashboard + API on http://127.0.0.1:8787

# browser research agent (opens its own Chrome window)
python3 -m marketpulse mission --check
python3 -m marketpulse mission --goal "Er det tidlig inngang i BTC?" --symbols BTC --plan-only
python3 -m marketpulse mission --goal "Er det tidlig inngang i BTC?" --symbols BTC
```

Open **http://127.0.0.1:8787** in a browser for the dashboard. The Sniper desk is at
**http://127.0.0.1:8787/sniper**. The same origin serves the JSON API; `curl` still receives JSON
because the HTML page is only returned when the client asks for `text/html`.

To try the desk without any key or real money:

1. Open `/sniper` → **Backtest lab** → **Backfill 2,000 days** (public Binance candles, no key).
2. **Run backtest** with the default universe, the **Rule search** strategy and the default costs.
   Read the walk-forward checks, the per-fold table (including which rule each fold selected on its
   in-sample window) and the trades; each OOS trade shows which fold it belongs to.
3. **Signals** → **Run scan** after the daily close. No qualified setup is a valid result; the
   page records why each symbol was skipped.
4. **Bot & wallet** keeps the mode in `paper` and shows the live blockers. Nothing is sent to a
   venue until all blockers are resolved and the operator types `ARM LIVE`.

`sync` is intentionally polite: CoinGecko is capped at 5 requests/minute, so a first cold run
may pause after a few assets and continue on the next run (responses are cached in SQLite, so
nothing is fetched twice within the TTL). This is expected, not a failure.

Optional, if you want the FastAPI/uvicorn surface (not installed here):

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-full.txt
uvicorn marketpulse.api.fastapi_app:create_app --factory --port 8787
```

Copy `.env.example` to `.env` for optional keys. A missing key is never fatal: the provider
reports itself unavailable and the rest of the system keeps working.

---

## 3. What exists

```
marketpulse/
├── config.py              env/.env parsing, rate-limit budgets, scanner defaults
├── domain.py              typed records (facts, evidence, quotes, news, signals)
├── logging_setup.py       redacting console + rotating file log
├── db/
│   ├── schema.sql         assets, quotes, bars, news, filings, analyses, scans, cache, Sniper v4
│   ├── database.py        WAL connections, transactions, schema init/migration
│   ├── repositories.py    the only writer of general research tables
│   ├── research_repository.py  public-flow observations (separate aggregate)
│   └── trading_repository.py  the only writer of trading tables
├── providers/
│   ├── http.py            ONE fetch layer: cache, rate limits, robots, retries, redaction
│   ├── coingecko.py       crypto quotes + daily history (no key)
│   ├── alphavantage.py    equities/ETFs (key required, 25/day enforced)
│   ├── sec_edgar.py       filings metadata + links (contact UA required)
│   ├── news.py            RSS/Atom collector with per-feed status
│   ├── reddit.py          OAuth-only social sentiment (no scraping)
│   └── base.py            provider contract + availability reporting
├── analysis/
│   ├── indicators.py      SMA/EMA/RSI/MACD/Bollinger/ATR/volatility/drawdown/crossover
│   ├── sentiment.py       deterministic finance lexicon (lexicon-v1)
│   ├── ollama.py          optional local LLM client, graceful absence
│   ├── analyst.py         facts -> verdict + confidence -> separate AI interpretation
│   └── scanner.py         six signal rules with configurable thresholds + alerts
├── services/
│   ├── ingest.py          provider output -> validated, de-duplicated rows + audit log
│   ├── research.py        resolve asset, optional refresh, analyse, persist
│   └── automation.py      persisted schedule, dated briefings, local tick loop
├── research/
│   └── crawler.py         public holder/whale/unlock/listing/social observations, never evidence
├── spider/
│   ├── policies.py        scheme/host/port/allowlist rules, robots gate, injection flags
│   ├── browser.py         readiness + Node driver lifecycle
│   ├── browser_driver.mjs playwright-core driver (navigate, extract, screenshot)
│   ├── extract.py         article text, title, publish date, tables, links, paywall detection
│   ├── discovery.py       SEC company/CIK, filings, XBRL facts, RSS matching, optional Exa
│   ├── claims.py          assertions from opened pages; source grounding + verdicts
│   ├── planner.py         six playbooks; model may not invent URLs
│   ├── fetch.py           one page: budget, robots/SSRF, Chrome/HTTP, redirects, screenshots
│   ├── seed.py            explicit-seed crawl: link ranking, one-hop filtering, seed findings
│   ├── steps.py           SEC/XBRL/RSS/technical/claim handlers that store findings
│   ├── runner.py          mission lifecycle: sequences steps, records events, closes browser
│   ├── verify.py          cross-check counters, quote/number conflicts, confidence
│   ├── report.py          report construction, Markdown/JSON export
│   └── synthesis.py       optional local-model interpretation, citation-validated
├── trading/
│   ├── models.py          allowlist, SignalCandidate, RiskConfig, Portfolio
│   ├── strategy.py        deterministic trend/breakout/reversion/catalyst rules
│   ├── risk.py            pure sizing and hard-cap checks with recorded reasons
│   ├── backtest.py        next-open fills, stop-first exits, costs, rolling walk-forward
│   ├── history.py         Binance/CoinGecko daily backfill into price_bars
│   ├── paper.py           conservative virtual fills
│   ├── jupiter.py         Jupiter Swap v2 order/execute client
│   ├── solana.py          read-only RPC balances and confirmation
│   ├── wallets.py         dedicated bot wallet + macOS Keychain + Node signer
│   ├── signer.mjs         AES-256-GCM decrypt and Solana transaction signing
│   ├── execution.py       live broker: quote, sign, execute, record, reconcile
│   ├── service.py         desk state machine, scan/guard/arm/kill, status
│   └── scheduler.py       daily scan + 15-minute guard loop
├── api/
│   ├── router.py          dependency-free routing, JSON errors, CORS
│   ├── routes.py          endpoint handlers (thin)
│   ├── trading_routes.py  Sniper HTTP surface
│   ├── asgi.py            pure ASGI adapter
│   ├── fastapi_app.py     optional FastAPI mount
│   └── devserver.py       stdlib threaded HTTP server
├── web/
│   ├── index.html         dashboard shell (no build step)
│   ├── styles.css         light finance UI, responsive
│   ├── app.js             routing, page shell, shell actions, spider hub
│   ├── api.js             the only JSON transport
│   ├── ui.js              formatting, toasts, shared presentational pieces
│   ├── mission-client.js  mission HTTP and the poll timer
│   ├── mission-view.js    mission page DOM, update cache, live-panel mount
│   ├── spider-playback.js live-spider queue, walk/read phases and timers
│   ├── spider-live.js     live-spider map, page cards, catch stream, DOM
│   ├── view-overview.js   overview tab: markets, movers, panels, sparklines
│   ├── view-asset.js      asset tab: quote, chart, facts, analysis, filings
│   ├── view-signals.js    opportunity scanner tab
│   ├── view-news.js       headlines tab
│   ├── view-providers.js  provider status tab
│   ├── view-briefing.js   dated briefing tab, schedule, archive and polling
│   ├── sniper.html        Sniper desk shell
│   ├── sniper.css         desk layout
│   ├── sniper.js          shell: status polling, tab routing, strip, kill switch
│   ├── sniper-ui.js       desk formatting, toasts, small presentational pieces
│   ├── desk-signals.js    signal board and last-scan decisions
│   ├── desk-positions.js  paper positions, guard and close actions
│   ├── desk-backtest.js   backtest lab, walk-forward folds, equity chart
│   ├── desk-research.js   public-flow research panel and crawl action
│   ├── desk-bot.js        bot mode, caps, evidence and wallet actions
│   └── desk-audit.js      stored audit trail
└── cli.py                 init / sync / scan / analyze / providers / news / mission / automation / serve / stats
tests/                     226 unittest cases, no network required
```

Each module owns one layer: `runner.py` owns mission state and timing, `fetch.py`
owns a single page and the budget, `seed.py` owns the explicit-URL crawl (link
ranking, one-hop filtering and seed finding construction), `steps.py` turns
every other planned step into stored findings and delegates the seed action,
`verify.py` computes verification counters from those rows, and `report.py`
renders them. The shared finding sink and table extractor stay in `steps.py` and
enter the seed module as callbacks, so the cross-step de-duplication gate has
one owner. Imports flow downward: runner imports steps, fetch, report and
verify; steps imports seed, fetch and the source modules; seed imports fetch,
extract, planner and policies; report imports verify; nothing imports runner.

The dashboard follows the same rule: `app.js` owns routing, the page shell and the
spider hub; `api.js` is the only JSON transport; `ui.js` holds formatting and shared
presentational pieces; each `view-*.js` owns one tab's data, DOM and that tab's own
buttons; `mission-client.js` is the only mission transport and poll timer;
`mission-view.js` owns the mission DOM and its update cache; `spider-live.js`
owns the live panel's model projection and DOM; and `spider-playback.js` owns only
the live panel's queue, walk/read phases, reduced-motion sequence and timers. No
tab or mission state lives in `app.js`. New static files are added to the
whitelist in `api/routes.py` and to `index.html` in dependency order.

The Sniper follows the same rule: `strategy.py` and `risk.py` are pure (no I/O),
`backtest.py` simulates with the same risk function, `service.py` is the only
place that sequences scan → risk → broker, and `trading_repository.py` is the
only writer of trading tables. Paper and live brokers share the same signal and
risk decision; only the broker differs. On the desk page, `sniper.js` owns the
desk status, poll, tab routing, strip and kill switch; each `desk-*.js` owns one
panel's data, DOM and buttons; `sniper-ui.js` holds desk formatting and toasts;
and `api.js` is the single JSON transport for both pages.

Data flow is one-directional:

```
provider HTTP -> CachedFetcher -> domain records -> repositories -> SQLite
                                                          |
                        deterministic indicators + sentiment
                                                          |
                                     facts + evidence + verdict/confidence
                                                          |
                            optional Ollama interpretation (separate column)
```

Providers never write to the database and the analysis layer never performs network I/O. That
seam is what makes the numbers reproducible and the AI text replaceable.

---

## 4. Data sources, limits and real-world status

| Provider | Auth | Free limits | How MarketPulse behaves | Verified here |
|---|---|---|---|---|
| **CoinGecko** | none (optional demo key) | ~5–15 calls/min, 10k/month | Caps at **5/min**, 2.5 s spacing, 120 s quote cache, 15 min history cache. A `429` stops the loop immediately. | **Yes** — live quotes + 180 daily bars per asset |
| **SEC EDGAR** | `SEC_USER_AGENT` **with a contact email** | ≤10 req/s; descriptive UA required | Refuses to run without a contact UA, caps at 30/min, caches submissions 1 h / ticker map 7 days. Filings metadata + links only. | Not called live (no contact configured); parser covered by tests |
| **Alpha Vantage** | `ALPHA_VANTAGE_API_KEY` | 25 requests/day, 5/min | Enforces both a per-minute window and a **persistent 25/day budget**; a missing key means zero requests. | Not exercised (no key); quota/error mapping covered by tests |
| **Public RSS** | none | per-host politeness | 5 feeds, robots.txt checked, 10 min cache, per-feed status, duplicate titles collapsed. | **Yes** — 150 headlines from 5 feeds |
| **Reddit** | `REDDIT_CLIENT_ID` + `SECRET` | 100 queries/min | **OAuth only.** Reddit's robots.txt disallows `/r/*/.rss` for generic agents, so scraping is not implemented. | Not exercised (no credentials) |
| **Ollama** | local | your hardware | Optional. Absence degrades an analysis to facts-only and says why. | **Yes** — `qwen3:8b` generated the mission interpretation |

### robots.txt and terms

* Every crawl-style fetch (`crawl=True`, used for RSS and Reddit) consults the host's
  `robots.txt`, cached for a day; disallowed paths raise `RobotsDenied` and are reported.
* Unreachable `robots.txt` (5xx/network) is treated as **disallow**, per RFC 9309.
* `403`/`404` on `robots.txt` is treated as "no published rules" (RFC 9309 §2.3.1.4). SEC and
  Dow Jones return 403 for `robots.txt`; the WSJ feed was dropped from the defaults to avoid
  relying on that ambiguity, while SEC is kept because SEC publishes an explicit API policy.
* Reddit RSS and the public Reddit JSON endpoint are **not** used. The 403 was observed and the
  provider was designed around it rather than bypassed.
* No paywalls, logins or anti-bot circumvention anywhere.

### One fetch layer, enforced

`marketpulse/providers/http.py` is the only place `requests` is used for data. It provides:

1. **SQLite HTTP cache** with TTL and ETag revalidation (`304` refreshes expiry).
2. **Persistent sliding-window rate limits** (`request_log` table), so a cron sync and a manual
   sync cannot jointly exceed a quota. Includes daily budgets and minimum spacing.
3. **robots.txt enforcement** before crawling.
4. **Retries** with exponential backoff for 5xx/network errors; **no retry on 429** — it raises
   immediately with `Retry-After`, because retrying an exhausted quota makes things worse.
5. **Secret redaction** — `apikey=`, `token=`, `client_secret=` are masked before a URL is logged
   or stored in the cache. A test asserts the key never lands in the database.

Error responses are never cached, so a 429/500 page cannot later be served as data.

---

## 5. Storage

SQLite in WAL mode at `data/marketpulse.db` (override with `MARKETPULSE_DATA_DIR`).

| Table | Purpose |
|---|---|
| `assets` | universe: symbol, kind, provider id, CIK, metadata |
| `quotes` | one latest observation per asset (bounded — overwritten on refresh) |
| `price_bars` | daily OHLCV, unique per asset/day |
| `news_items` | headlines, summaries, URLs, sentiment, **unique url hash + unique normalised-title hash** |
| `news_assets` | news ↔ asset links with method/relevance |
| `filings` | SEC filings metadata + links |
| `analyses` | facts JSON, interpretation JSON, evidence JSON, verdict, confidence, model, notes |
| `scan_runs`, `opportunities` | scanner runs and the exact facts/thresholds per signal |
| `signal_journal` | one row per unique scanner/Sniper signal with its regime and 5/20/60-bar outcome |
| `watchlist`, `alert_rules`, `alert_events` | user state; alerts are local records only |
| `provider_runs` | audit of every provider operation (status, items, requests, cache hits, error) |
| `missions` | spider goal, kind, budget, plan, status, report JSON |
| `mission_steps` | one row per planned action with status, timings and error |
| `mission_pages` | every page Chrome opened: text hash, title, date, screenshot, robots result |
| `mission_findings` | claims + quote + source URL + retrieved timestamp + confidence + corroboration |
| `mission_events` | append-only progress/error log for the mission view |
| `http_cache`, `request_log` | fetch cache + rate-limit accounting |

De-duplication is enforced by the schema, not by application memory: the same article with
tracking parameters collapses to one row, and the same headline from two outlets collapses too.
The second sync in testing inserted **0** new rows and skipped **150** duplicates.

---

## 6. Analysis: facts vs interpretation

Every analysis has two clearly separated halves, stored in different columns and returned under
different keys.

### Verified facts (`facts_json` / `facts`)

Computed only from stored data by `analysis/indicators.py`. Each fact carries a label, value,
unit, the formula used, and `evidence[]` with a source, an `as_of` timestamp and, where
available, a URL.

Indicators implemented: SMA 20/50/200, EMA 12/26, Wilder RSI 14, MACD (12/26/9) with histogram,
Bollinger bands (20, 2σ) and %B, ATR 14 (absolute and % of price), 30-day annualised volatility,
90-day max drawdown, 90-day range position, volume z-score (baseline excludes the current bar),
20-day price slope, and SMA20/SMA50 crossover within five bars.

When history is too short, indicators return `null` and the fact is still listed — never guessed.

### Verdict and confidence

The verdict is an additive, documented rule score:

```
trend (+1 / −1) + RSI extremes (±0.5) + MACD histogram sign (±0.5)
+ price vs SMA50 (±0.5) + sentiment (±0.5) + recent crossover (±0.5)
normalised by 3.5; >= 0.25 bullish, <= -0.25 bearish, else neutral
```

`confidence` is a **data-quality score** (history depth, news coverage, quote presence, filings,
and how one-sided the signals are), capped at 0.85. It is explicitly not a probability of
profit, and the UI/CLI presents it that way.

### Sentiment (`lexicon-v1`)

A hand-built finance lexicon with negation and intensifier handling. Scores are `tanh(raw/3)`
in `(-1, 1)`, and every score can be traced to the matched terms returned in
`SentimentResult.matches`. It is knowingly crude: sarcasm and context are not modelled. The
method name is stored on every row so downstream consumers know exactly what produced a number.

### AI interpretation (`interpretation_json` / `interpretation`)

Optional, local, and never mixed into facts.

* Uses Ollama at `OLLAMA_BASE_URL` with a JSON response format and `temperature=0.2`.
* The prompt receives only the computed facts and is told not to invent numbers, not to give
  price targets and to cite fact keys.
* Returned citations are validated; a citation to a fact that was never supplied is rendered as
  `(uncited)` instead of being trusted.
* Stored with `model`, `prompt_version`, `generated_at`, `caveats` and `ai_generated: true`.
* If Ollama is absent or has no models, the analysis is still saved, marked `degraded`, and the
  reason is recorded in `notes`.

---

## 7. Opportunity scanner

| Signal | Rule | Threshold(s) |
|---|---|---|
| `volume_spike` | volume z-score vs prior 20 bars | `volume_zscore` (default 2.5) |
| `price_move` | absolute % move over N sessions | `price_move_pct` (7), `price_move_window` (5) |
| `breakout` | close beyond the prior 20-bar high/low, optional minimum distance | `breakout_window` (20), `breakout_min_pct` (0) |
| `trend_change` | SMA20/SMA50 crossover within 5 bars | `trend_fast` / `trend_slow` |
| `sentiment_extreme` | mean news tone over 72 h | `sentiment_extreme` (0.45), `sentiment_min_items` (3) |
| `news_burst` | headline count in a window | `news_burst_count` (3), `news_burst_window_hours` (24) |

Signals store the facts and the thresholds that produced them, so "why did this appear?" is
answerable. Assets with too little history are counted as `insufficient_data`, not silently
passed. Filters: asset kind, minimum quote volume, watchlist-only, asset limit. Every run is
recorded in `scan_runs`.

Alert rules (`alert_rules`) fire at most once per asset/signal per 6 hours and write local
`alert_events`; nothing is emailed or pushed by this build.

### Signal journal: what happened next

`signal_journal` measures the signals instead of adding more of them. Every scanner signal and
Sniper setup is copied into one row, together with the market regime at its bar (the same
`RegimeSeries` the desk uses) and the raw close-to-close return at **5, 20 and 60 stored daily
bars**. An outcome stays `NULL` until those bars exist; nothing is filled in early.

The unique key is source + asset + rule + signal bar. Six scan runs on the same day therefore
produce one row per setup, not six: `occurrences` counts the repeats. A signal with no stated
direction (`volume_spike`, `news_burst`) is stored as an observation but kept out of the hit-rate
denominator. A short is a hit when the price falls. The direction is the one the rule states:
breakout above/below, bullish/bearish crossover, positive/negative news tone, or a price move in
the same direction (continuation). Costs are not included.

`GET /api/journal` materializes the derived rows and returns the pooled number; `python3 -m
marketpulse journal` prints the same report. With a fresh price copy (2026-12-10, BTC and SOL
only before CoinGecko's rate limit) five directional signals were measurable: **5 days: 100% hit,
+5.02% average; 20 days: 100% hit, +20.91% average;
60 days: still pending**. All five were shorts in a falling market, so this is one regime and a
tiny sample, not evidence of an edge. In the stored database the price bars ended 2026-11-09, so
the journal correctly reports every outcome as pending until the next sync.

---

## 8. Dashboard

`python3 -m marketpulse serve` then open **http://127.0.0.1:8787**. The page is served by the
Python process; there is no npm install, no CDN fetch and no build step.

| Path | Response |
|---|---|
| `GET /` with `Accept: text/html` | the dashboard |
| `GET /dashboard` | the dashboard, explicitly |
| `GET /` with any other `Accept` | JSON service index + endpoint list |
| `GET /static/{name}` | whitelisted assets only |

Views:

* **Overview** — tracked assets, movers, active signals, stored history, market cards with
  sparklines, latest headlines, scanner signals, provider and local-AI status.
* **Asset page** — quote and freshness, 30/90/180-day chart, technical facts grid, the stored
  analysis with every verified fact, its method string and evidence links, a clearly separated
  AI interpretation block, linked headlines, filings and a watchlist toggle.
* **Signals** — filterable table of the newest observation per asset and rule type, with
  severity, score and timestamp.
* **News** — source filters, per-headline sentiment and links to the original article.
* **Spider** — send a mission (goal, type, tickers, budget, headless/headed, optional open web),
  preview the deterministic plan, watch steps and events live, then read the evidence report with
  screenshots, gaps and the clearly separated AI block.
* **Providers** — availability, the exact reason a provider is off, quota usage, last run and
  the request-governance rules.

The buttons are real mutations, not mockups: **Sync data** calls `POST /api/sync`, **Run scan**
calls `POST /api/scan`, **Analyze with evidence** calls `POST /api/assets/{symbol}/analyze`, and
the watchlist button writes through the API.

Charts are hand-rolled SVG. When a source publishes only a daily close (CoinGecko), the chart
says so and draws a close line with area fill rather than showing misleading hairline candles;
true OHLC sources render candlesticks.

![Overview](screenshots/marketpulse-overview-top.png)

![Bitcoin asset page](screenshots/marketpulse-btc-wide.png)

![Verified facts and evidence](screenshots/marketpulse-facts.png)

This is a deliberate deviation from the requested React + TypeScript + TradingView stack:
installing npm packages was not authorised in this pass, so the interface is dependency-free
HTML/CSS/JS with equivalent views. Replacing it with React later does not require backend
changes.

---

## 9. Spider: browser research missions

The Spider is the part that actually *browses*. A mission opens a separate Chrome window (its own
profile at `data/chrome-profile`, not your everyday profile), navigates only pages that pass the
policy gate, extracts article text and publish dates, takes a screenshot, and stores every claim
with the page it came from. The dashboard is the hub; the Spider is the crawler that feeds it.

### What a mission does

```
plan -> resolve asset/CIK -> SEC filings + XBRL -> RSS headlines -> technical facts
     -> claim verification -> optional open-web search -> cross-check
     -> report (facts, claim verdicts, gaps, AI block)
```

The plan is built deterministically from the selected playbook. The local model may write the
interpretation at the end, but it never chooses URLs, never adds findings and never changes the
stance or confidence. The planner only emits known actions (`resolve`, `seed`, `sec_filings`,
`sec_facts`, `press_release`, `rss`, `technical`, `verify_claims`, `sec_fulltext`, `exa`,
`synthesize`).

Paste a URL into the mission goal to put that page on the plan as a `seed` step. The URL is
taken from your text, never invented by the model, and still passes the normal allowlist, SSRF,
robots, budget and redirect gates. A seed opens that page, follows at most three relevant
same-site links one hop only under the same gates, and records quote-backed text and table
findings from every page it opens; a blocked seed is reported as a gap. This is how a specific
filing, investor page or results release can be turned into quotations and table rows without
enabling open-web crawling.

| Mission type | Question it is built for |
|---|---|
| `early_entry` | Is there verifiable evidence before the story is widely known? |
| `catalyst_scan` | Which filings, press releases or headlines could change the narrative? |
| `technical_setup` | What do trend, RSI, volume and drawdown actually show? |
| `fundamental_check` | What do the latest reported XBRL numbers say? |
| `claim_check` | Is a specific claim supported, contradicted or unverifiable? |
| `custom` | Free-form research using the same evidence rules. |

### Financial tables

HTML tables are parsed deterministically alongside the prose. A table is kept only when it has
header names and at least two numeric data cells; `role="presentation"`, layout/navigation
classes and headerless tables are ignored. The extracted shape is:

```json
{"caption": "Revenue by segment ($ in millions)",
 "headers": ["Segment", "FY2025", "FY2024"],
 "rows": [{"Segment": "Cloud", "FY2025": "$12,400", "FY2024": "$10,100"}],
 "footnotes": ["1. Figures are unaudited and rounded."]}
```

Every numeric cell row (up to 12 findings per page) becomes a `financials` finding with the table
caption, row label, column, the page ID, the source URL and the exact row text as its quote. The
stored page grounds the row, but the row text does not have to appear as one contiguous sentence
in the page prose; it is structured evidence, not a prose quote. This gives an XBRL-less filing or
press release attributable figures even when the structured SEC API is unavailable; layout tables
never become facts.

### Evidence contract

Each finding stores `claim`, optional `value`/`unit`, the exact `quote`, `source_url`,
`source_title`, `source_domain`, `published_at`, `retrieved_at`, `confidence` and a
`corroboration` label (`single-source`, `corroborated`, `derived-from-stored-data`, `conflicting`,
`quote-not-found`, `quote-unverified`). Confidence is rule-based: a primary SEC document and a
directly computed indicator rank higher than a single rewording of a headline. Two sources with
different numbers produce a flagged conflict; they are never averaged into a fake consensus.
A prose quote attached to a stored page is normalised and checked against that page's stored text.
A quote that is not there is demoted to `quote-not-found` with a 0.30 ceiling; a claim whose source
was never stored as a page is `quote-unverified` with a 0.50 ceiling. Table rows and XBRL facts are
`structured`: their cells are the evidence, so they are counted in `not_applicable` rather than
failing a prose-quote check. Both failure states are recorded in `verification.quotes` and listed
in the report gaps instead of silently passing. Numbers are
compared across structured XBRL facts and prose at the same time, so a disagreement between an
SEC figure and a news sentence is caught even when only one side is structured. Freshness is
checked per evidence type —
headlines go stale after 30 days, filings after a year — and old commentary loses confidence
instead of being presented as current.

Findings are split into `fact` and `interpretation`. The AI block is stored separately under
`ai_interpretation`, is grounded only in the supplied fact IDs, and is labelled in the UI as
“generated, not verified”. Technical claims say they were computed from N stored bars, with the
formula and the bar range, so a number can be reproduced.

### Claim verification (always part of `early_entry`)

`early_entry` (and `claim_check`) always includes a `verify_claims` step; it cannot silently run
as technical indicators plus headlines. RSS headlines only *select* up to three candidate
stories. The assertion itself is extracted from the page actually opened for that story — its
title or the main clause of a body sentence — so an RSS snippet never becomes the claim, the
quote or the evidence. If that source page was not opened, the claim is `unverifiable` with the
source named; it is never quietly dropped.

Each assertion is then checked against independent domains:

* **With `SEC_USER_AGENT`:** it searches SEC full text for the claim, opens the top finding, and
  also uses filing pages already stored by the mission. A result needs a matching quote in the
  filing; no hit is recorded as `unverifiable`, never as confirmation.
* **Without a key:** it opens the claim’s own article plus unopened candidate articles in Chrome
  (allowlist, robots and SSRF checks still apply) and compares the opened text with the claim.
  The claim’s own page can ground the asserted sentence, but it cannot corroborate itself; a
  matching RSS snippet on a page that was never opened cannot either.

Each verdict is `corroborated`, `contradicted` or `unverifiable`, stored as an `interpretation`
finding with `group=verification`. The evidence payload keeps `claim_text`, `evidence_urls`,
per-source `checks` (support/contradict/source match/unavailable/no match) and an
`unchecked_reason`. The report exposes `claim_verification` with counts and a dedicated
**Påstandskontroll** section; the hub shows the verdict chip and every evidence URL. A claim whose
source was not opened is explicitly `unverifiable` with that source named. A conflicting figure or
a denial marker in an independent source is `contradicted`; merely sharing one figure is not enough
to confirm a multi-figure claim.

Quote grounding, numeric conflicts and redirect re-checks are still enforced for ordinary facts;
verification findings are excluded from those fact counters so they cannot inflate the evidence
score.

### Boundaries that are enforced

* **Allowlist by default.** SEC, the configured RSS hosts and BBC are allowed; company IR hosts
  can be added per mission. `--open-web` is opt-in and still enforces SSRF, scheme, port and
  robots rules. It uses Exa only when `EXA_API_KEY` is present.
* **No logins, forms, downloads, paywalls or trades.** Page text is treated as data. Strings that
  look like prompt injection are flagged and never executed.
* **robots.txt before every HTML page.** JSON APIs are called through the provider layer, which
  already respects their documented limits and caches responses.
* **Redirects are re-checked.** The final URL reported by Chrome (or by the HTTP fallback) must
  pass the same allowlist, SSRF, scheme, port and robots gate before its HTML is extracted. A
  blocked redirect stores a `blocked` page row with the reason, emits a warning event and adds a
  report gap; no text or screenshot from the unapproved target is kept.
* **Budgets.** Default 25 pages / 10 minutes / 4 pages per domain; the planner caps a request at
  60 pages and 30 minutes. Every step emits an event, so a stalled mission is visible.

### Setup (already done on this Mac)

```bash
node --version                                   # >= 18
npm install --no-save playwright-core            # uses the installed Google Chrome
python3 -m marketpulse mission --check           # Chrome, Node, model, profile
```

No browser download is needed: `playwright-core` launches
`/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`. If Chrome moves, set
`CHROME_PATH`. The model defaults to `qwen3:8b`; change it with `MARKETPULSE_SPIDER_MODEL`.

### Run it

```bash
# see the plan without browsing
python3 -m marketpulse mission --goal "Er det tidlig inngang i BTC?" --symbols BTC --plan-only

# run it; a Chrome window opens and crawls
python3 -m marketpulse mission --goal "Er det tidlig inngang i BTC?" --symbols BTC

python3 -m marketpulse mission --list
python3 -m marketpulse mission --show 5
python3 -m marketpulse mission --headless --no-ai --goal "..." --symbols NVDA
```

In the dashboard, open **Spider → New mission**, preview the plan, then send it out. The mission
page streams step status, findings by section, page screenshots, the AI block, gaps and a
Download report button.

Outputs: `data/missions/<id>/report.md` plus `page-01.png`, `page-02.png`, …; mission rows live in
the same SQLite database as the market data.

### Known limits

* SEC steps are skipped until `SEC_USER_AGENT` contains a real contact e-mail. The report says so
  in **Missing data** instead of pretending the filings were checked.
* RSS coverage is only the five configured feeds. Yahoo Finance, Google News and Stooq were
  tested and are robots-disallowed/JS-walled, so they are not crawled. Reddit needs OAuth and is
  not used by the Spider.
* Headline extraction depends on the page's HTML. Paywalled or JS-only pages are skipped and
  recorded, not bypassed.
* The local 8B model writes useful Norwegian summaries but can be generic; it is explicitly not
  evidence. With no model, the report still contains all facts and gaps.

---

## 10. Automation: the daily briefing

The hub's **Briefing** view (and `python3 -m marketpulse automation`) owns a small local scheduler.
There is no external service, no cron entry and no paid API.

What one tick does:

1. Runs the normal provider ingest (`crypto`, `news`, `equities`, `reddit` — each degrades to a
   stated reason when unconfigured).
2. Creates an `early_entry` research mission over the watchlist (first four symbols, or the first
   four tracked assets when the watchlist is empty). That is the same evidence pipeline as §9:
   deterministic technical facts, SEC/news/claim verification, separate AI interpretation.
3. Stores a **dated** briefing row in SQLite: status, summary, sources with URLs and timestamps,
   gaps, claim counts, provider outcomes and the mission id. The hub links to the full mission.

Schedule semantics:

* Cadence is stored as `interval_minutes` with a minimum of one day; the hub and CLI offer daily,
  every second day and weekly. A briefing is dated, so a sub-daily cadence would not be honest.
* Enabling schedules the first run immediately; after a run the next one is `finish + cadence`.
  `next_run_at`, `last_run_at`, `last_result` and the last message are persisted and shown in the
  hub and CLI.
* A tick first claims a `briefings` row whose `briefing_date` is `UNIQUE`, **before** any network
  work. A second tick the same day (forced or not) returns `skipped` and does no work. A restart
  marks an interrupted `running` row as `failed` instead of re-running it, so a crash cannot
  duplicate a day either.

```bash
python3 -m marketpulse automation                      # status, next run, latest briefing
python3 -m marketpulse automation --enable             # enable, first run starts now
python3 -m marketpulse automation --interval-minutes 2880
python3 -m marketpulse automation --disable
python3 -m marketpulse automation --run-now            # one tick immediately
python3 -m marketpulse automation --json
```

Limits, stated plainly: the tick loop lives inside the `serve` process, so it only runs while that
process is running (no launchd/daemon install); the briefing covers the first four watchlist
symbols; there is no email/push delivery — the hub shows it. The briefing adds no source of truth:
all numbers still come from the mission's stored evidence, and interpretation stays separated.

---

## 11. Sniper desk (paper / live)

The Sniper is a page inside the same local app (`/sniper`), not a second service. It uses the same
SQLite database, price bars, news and mission findings as the research hub. It is **long-only
spot** trading on a fixed Solana allowlist: `SOL`, `JUP`, `JTO`, `JitoSOL`, `PYTH`, `RAY`, with
`USDC` as the quote asset. The allowlist is generated from the single `ASSETS` table in
`models.py`, so `risk.py`, the scanner and the universe view cannot drift apart. No leverage, no
shorts, no withdrawals, no arbitrary token addresses.

### Strategy: rules, not an oracle

`strategy.py` evaluates four deterministic setups on completed daily bars:

| Setup | Entry rule | Invalidated by |
|---|---|---|
| `trend_pullback` | close > SMA200, SMA50 > SMA200, RSI 32–58, MACD turning up, close near SMA50 | 1.5 × ATR14 below close |
| `breakout` | close above the prior 20-day high with volume z-score ≥ 1.5, market regime not risk-off | 1.2 × ATR14 below close |
| `mean_reversion` | close > SMA200, RSI < 32 and close at/below the lower Bollinger band | 2.0 × ATR14 below close |
| `catalyst` | a **verified** mission finding for the asset plus trend/regime filters | 1.5 × ATR14 below close |

`rules.py` adds a catalog of complete, parameterised rules beside the composite control. Each is a
pure function of causal arrays (SMA20/50/200, Wilder ATR/RSI, MACD histogram, Bollinger, 20-day
high, volume z-score, 20-day change and slope) prepared once per symbol; the tests pin every array,
including `prior_high`, `volume_z` and `slope20`, to `analysis.indicators` at the newest bar, so the
fast path cannot quietly disagree with the hub. One regime function, `regime.RegimeSeries`, requires
60 daily bars and uses BTC when it has them at the evaluated bar, SOL as a labelled proxy otherwise;
if neither has 60 bars the regime is unavailable and breakout, mean-reversion and catalyst setups do
not fire in either the lab or the desk.

| Rule | Entry | Exit |
|---|---|---|
| `composite` (control) | the four setups above, unchanged | its own stop and target |
| `trend_flip` | close crosses above SMA200 | 3 ATR stop, 6 ATR target, or close below SMA50 |
| `trend_cross` | SMA50 crosses above SMA20 | 2.5 ATR stop, 5 ATR target, or close below SMA20 |
| `pullback` | close > SMA50 > SMA200, RSI 32–58, MACD rising, within 2 ATR of SMA50 | 1.5 ATR stop, 3 ATR target |
| `breakout` | close above the prior 20-day high, volume z ≥ 1.5, market regime not risk-off | 1.2 ATR stop, 3 ATR target |
| `momentum` | close > SMA50 > SMA200, 20-day change ≥ 5%, RSI 55–75 | 2 ATR stop, 4 ATR target, or close below SMA20 |
| `momentum_wide` | the same momentum entry, but blocked while the shared regime is risk-off | 3 ATR stop, 6 ATR target, or close below SMA20 |

A trend-break exit is part of the rule, not a backtest-only nicety: the paper and live guard also
closes a position whose signal rule has an `exit_sma` when the quote falls below that average on
the stored daily bars, and records `trend_exit`.

Every candidate carries the exact facts and thresholds that produced it, its stop, target and
reward/risk ratio. The local model may later *explain* a signal, but it cannot change its entry,
stop or size. A refused signal is stored with the failing risk checks; an empty scan is a valid
result.

### Backtest and the live promotion gate

`backtest.py` is event-driven and causal: a signal is computed from a completed bar, filled at the
**next** bar's open, with 10 bps fees and 50 bps slippage on both sides. If a bar contains both the
stop and target, the stop is assumed to hit first. Results include an equity curve, per-trade rows,
profit factor, expectancy, max drawdown and Sharpe.

Validation is a **rolling walk-forward**, not a single 70/30 holdout. The first 50% of the stored
dates is an expanding warm-up window; the remaining dates are split into five sequential
out-of-sample folds. Each fold starts with fresh cash, may only see bars up to its own last day,
and opens and closes positions inside its own window. The verdict is the aggregate of all five OOS
windows, compounded into one equity curve, so one lucky tail is insufficient and each trade
carries its fold number.

With the **Rule search** strategy, each fold first measures every candidate rule on its own
in-sample window (dates up to the day before the fold), picks the best rule with positive
expectancy over at least 5 trades, and only then trades that rule out of sample. The selection,
the in-sample trade count and expectancy, and the OOS metrics are stored per fold. A fold where
nothing qualifies falls back to the composite control and says `qualified: false` instead of
silently picking a losing rule. No threshold is fitted, and the gate below is unchanged.

The `momentum_wide` rule is a separate candidate, not a replacement for the control: it keeps the
same momentum entry but widens the stop and target to 3/6 ATR and refuses to open while the shared
regime is risk-off. The search still has to choose it on in-sample evidence before it can trade.

The walk-forward gate is deliberately hard. A backtest is eligible only when **all** of these pass:
≥ 5 folds, every fold has at least one trade, a majority of folds have positive per-trade
expectancy, ≥ 40 OOS trades, positive OOS expectancy after costs, OOS profit factor ≥ 1.2, max
drawdown ≤ 25%, and no single asset contributing > 60% of profits. The empty-fold and fold-majority
checks stop one lucky path from carrying an otherwise quiet walk-forward. Per-fold results are stored
with the run and rendered in the Backtest lab, so a failing fold is visible rather than averaged
away; the gate payload also records `rule_selection` and `selected_rules`, so a reader can see
that selection was in-sample only, plus the shared regime's source and value at each fold end. A short history returns an explicit `walk_forward_folds`
failure instead of a silent pass. The gate looks up the newest completed run for the desk's
**configured** strategy: a search run is evidence for the `search` strategy, not a free pass for a
different rule.

For a walk-forward run, the gate checks and the metrics table read the **same** aggregate
`_metrics` object: trade count, per-trade expectancy after costs, profit factor, drawdown and
concentration are computed once.
Expectancy is the average per-trade return; total return is the compounded out-of-sample equity
curve. Older holdout rows are labelled `Run` beside the gate's `OOS` checks, and the holdout
gate's expectancy is marked as an account percentage, so the two scopes are never presented as
one number. `published_run` reads the stored metrics table and rebuilds a legacy gate's checks
from it, adding concentration where an old row did not store it, without changing the verdict.

A passing backtest is necessary but not sufficient for live. The **promotion gate** also requires
at least **20 closed paper trades** with positive average expectancy after the paper broker's fees
and slippage. Backtest and paper evidence older than **30 days** is ignored. The gate is re-derived
from SQLite on every path that can reach live execution — arming, setting live mode, the scan's
live branch, manual execute and the stop/target guard — so a cached `gate_passed` flag can never
arm the desk. A refusal is written to `trading_events` with kind `gate`, the action, every failed
check and the evidence summary. A new backtest refreshes `gate_passed`/`gate_reason` for display,
but those fields are not the authority for an order.

### Hard risk caps

`risk.py` is a pure function called by both the backtester and the live/paper service. It records
every check, including failures, and sizes the order as the **minimum** of:

* risk budget: `equity × risk_percent` divided by the stop distance;
* cash available (98%);
* per-asset cap (`max_asset_percent`);
* remaining invested cap (`max_invested_percent`).

Paper (and the backtest, which simulates paper) stops there: the order is sized by the configured
risk with no order cap, and the `size` check names the limit that bound it. Live adds one more
limit — `max_order_usd` (default **$100**) — applied again at the execution boundary, so a signal
sized in paper can never be sent live above the cap.

It also rejects duplicate assets, more than `max_positions` (default 3), a daily loss beyond
`daily_loss_percent` (default 2%), stale quotes (5 min in live), and a live order when the gate is
not passed. The kill switch and panic-close are the same audited path; while it is engaged the live
gate fails, so arming, live mode, live scans and live orders are refused until an operator
explicitly clears it with `{"action": "clear_kill"}`. Clearing does not arm or enable live. Live is
disarmed on every restart; open live positions are guard-only until re-armed.

### Paper vs live

Paper fills use the same 10 bps fee and 50 bps slippage model as the backtest, and move cash and
position in one SQLite transaction. The paper portfolio starts at $10,000 and can be reset from
the page. Closed paper trades are **promotion evidence** for the gate, but they are not proof of
live profitability: the paper broker's fill model is an assumption, not a measured venue.

Live uses a **dedicated bot hot wallet**, not Phantom. Phantom is watch-only: the page asks Phantom
for a public address only, never a signature or seed phrase. The bot wallet's secret is generated
inside a short-lived Node process, encrypted with AES-256-GCM, and the encryption key is kept in
the macOS Keychain. Python stores only the encrypted blob path and the public address. There is no
export or withdrawal function. `signer.mjs` receives the encrypted blob on stdin, signs one
Jupiter transaction and exits. The live broker creates an idempotent order row, requests a Jupiter
Swap v2 order for the allowlisted mint, checks the output amount, signs, executes with the order's
`requestId`, records the fill and position, and refuses on any missing precondition.

### Token and quote verification before signing

The mint allowlist proves intent, not that the mint is still safe to trade. Every live buy and
sell (and the read-only preflight route) resolves the exact mint against two public sources before
an order can be quoted:

* **Solana RPC** (`getAccountInfo`, jsonParsed): the account exists, is owned by the SPL token or
  Token-2022 program, is an initialized mint, its decimals match the allowlist, and both the mint
  and freeze authorities are disabled.
* **Jupiter token API** (`lite-api.jup.ag/tokens/v2/search`): a record with the exact mint id,
  matching symbol and decimals, liquidity ≥ `MARKETPULSE_MIN_TOKEN_LIQUIDITY_USD` (default
  **$250,000**) and 24h buy+sell volume ≥ `MARKETPULSE_MIN_TOKEN_VOLUME_24H_USD` (default
  **$100,000**).

A failed check rejects the token; a source that cannot be reached, rate-limits, or returns an
unexpected shape is **unavailable**, which also blocks. Both outcomes are written to
`trading_events` with kind `verification`, the failing checks, the values that failed and the
source timestamps, and appear in the desk's audit table. Nothing is signed when verification has
not passed.

After the token passes, the order response is checked before signing: requested slippage must be
within `max_slippage_bps` (default 100), the quote's own `slippageBps` and minimum output
(`otherAmountThreshold`) must imply no more than that, and Jupiter's `priceImpact` — which is in
percentage points — must stay under `max_price_impact_bps` (default 50). A quote with no
`priceImpact`, no minimum output, or an unreadable value is refused rather than guessed at.

Measured against live public sources through the running server on 2026-11-05/06:

| Symbol | Result | Real evidence |
|---|---|---|
| SOL | **verified** (`200`) | liquidity $889.7M, 24h volume $2.88B, decimals 9, both authorities disabled |
| JTO | **verified** (`200`) | liquidity $411,314.98, 24h volume $356,474.77, decimals 9, both authorities disabled |
| PYTH, RAY | **verified** (`200`) | above both thresholds, authorities disabled |
| USDC | **rejected** (`400`) | active mint authority `BJE5…` and freeze authority `7dGb…` |
| JitoSOL | **rejected** (`400`) | active mint authority `6iQK…` (the stake-pool program) |
| SOL, with `SOLANA_RPC_URL` unreachable | **unavailable** (`400`) | fail-closed block, no quote attempted |

A rejection or unavailable verdict is written to `trading_events` with kind `verification` and
visible in the desk's audit table; an accepted verification is returned by the route and is not a
stored event. The JitoSOL result is a deliberate consequence of the authority rule: it is on the
symbol allowlist but cannot be traded live until that policy is changed, which is why it is listed
here rather than silently passing.

### Wallet and signer, measured

Created through `POST /api/trading/wallet` on 2026-11-05 (address
`B46vP3ezmBcVWsnSQ3zjTPPwS5WwSw2iBTKR2W5A24QB`):

* The database stores only the public address, the blob path and the Keychain service/account.
  `data/wallets/<address>.json` is mode `600` and contains a 64-byte AES-256-GCM ciphertext with
  version/iv/tag — no base58 secret, and decrypting it with a wrong 32-byte key fails GCM
  authentication (`Unsupported state or unable to authenticate data`).
* Signing goes through `WalletService.sign_transaction` → `signer.mjs` → the macOS Keychain item
  `com.marketpulse.bot-wallet`/`default`. A locally built unsigned `VersionedTransaction`
  (self-transfer of 1 lamport, dummy blockhash, never broadcast) came back with a 64-byte
  signature over its 120-byte message. Node's Ed25519 verification accepted it against the
  wallet's public key and rejected both a one-bit message change and a one-bit signature change.
* Repeating the create call returned `created: false` for the same address, left the blob hash
  unchanged, and re-signing produced the identical deterministic signature.
* `GET /api/trading/wallet?balances=true` reports 0 SOL, 0 USDC and no tokens. The desk stayed in
  `paper`, disarmed; the promotion gate now passes `bot_wallet` and still refuses arming for the
  missing Jupiter key and insufficient paper evidence. At the time of that wallet check the
  walk-forward gate was also failing; run #19 below is the later re-post under the tightened
  per-fold gate.

Live setup, only if you choose it:

```bash
# .env
export JUPITER_API_KEY=...        # required for quotes/execution
# optional: HELIUS_API_KEY=... or SOLANA_RPC_URL=https://...
```

Then: `/sniper` → **Bot & wallet** → create the bot wallet → fund it with a small amount of
USDC/SOL → **Backtest lab** until the walk-forward gate passes → run paper signals until there are at
least 20 closed paper trades with positive net expectancy → mode `live` → **Arm live** (type
`ARM LIVE`). The default `max_order_usd` is $100; keep it small until the paper and live behaviour
agree.

### Universe and history, measured

`history.py` pages backwards through Binance's 1,000-candle cap. On 2026-11-06 the running server
was asked for 2,000 days (`POST /api/trading/backfill`) and wrote **7,001 Binance bars** in 10.7s.
The same endpoint then backfilled JitoSOL, which has no Binance pair, through the CoinGecko fallback
(**365 bars**, listing-limited). The current stored universe is **7,366 daily bars**:

| Symbol | Stored daily bars | Note |
|---|---|---|
| SOL | 2,000 | full 2,000-day window |
| RAY | 1,915 | listing-limited |
| JTO | 1,066 | listing-limited |
| JUP | 1,011 | listing-limited |
| PYTH | 1,009 | listing-limited |
| JitoSOL | 365 | CoinGecko fallback (no Binance pair); the token verifier still refuses its mint for live trading |

The plan named cbBTC and wETH for breadth. Neither is in `ASSETS`, and there is no verification
event for either: `TokenVerifier` resolves symbols through `ASSETS` and refuses an unknown symbol
before it can produce evidence, so a one-off look at a public token record would not be a check by
this tree. They were therefore **not added**, no wrapped-asset proxy (BTCUSDT/ETHUSDT) is used, and
no underlying series is mislabelled. JTO is the one additional blue-chip whose mint and freeze
authorities are both disabled and whose liquidity and volume clear the configured thresholds, so it
is the breadth asset this pass could honestly add.

### What was measured on this machine

Run **#13** was executed through `POST /api/trading/backtests` on the running server with the
`search` strategy over SOL/JUP/PYTH/JTO/RAY, 7,001 stored bars, 10 bps fee and 50 bps slippage. It
took 31.8s and evaluated five sequential out-of-sample folds of 200 days (2024-02-11 →
2026-11-06):

| Metric | Result |
|---|---|
| Folds | 5, each selecting a rule on its own in-sample window |
| Rule selected | `momentum` in all five folds (in-sample expectancy 5.10%, 6.31%, 2.14%, 1.34%, 1.34%) |
| Trades | 71 out of sample |
| Total return | **−0.10%** after costs |
| Max drawdown | 2.53% |
| Profit factor / win rate | 0.98 / 35.2% |
| OOS expectancy | **−0.12% per trade** |
| OOS profit factor | 0.98 (gate requires 1.2) |
| Gate | **NOT PASSED** — live remains blocked |

Per-fold OOS per-trade expectancy: 16 trades / +7.39%, 23 / −4.03%, 8 / −4.34%, 0 / 0.00%, 24 /
+0.02%. The in-sample edge did not survive: the rule that looked best in every warm-up window was
flat-to-negative when it was actually traded out of sample. That is the honest outcome, and the
gate rejecting it is the system working. The search adds an explicit, recorded choice made only on
past data — not a profitable rule in run #13. For comparison, the composite control over the same
7,001 bars (run #14) returned −5.27% with a 0.56 profit factor; over the earlier 1,000-day four-asset
sample (run #7) it lost 2.94% with a 0.38 profit factor. A later candidate, `momentum_wide`, is
measured separately below.

### The shared regime, measured after the change

Run **#15** (same `search` request and 7,001 stored bars, 2026-11-06) measured 71 OOS trades,
−0.10% total return, a 0.98 profit factor and −0.12% per-trade expectancy; its gate expectancy
check and the `OOS avg trade return` metric both read **−0.12%**, and its profit-factor check andmetric both read **0.98**, so the verdict is **NOT PASSED** and the desk remains paper and disarmed. The per-fold end regimes were SOL mixed (proxy), SOL down (proxy), SOL mixed (proxy), SOL
mixed (proxy) and BTC down. The last fold's final bar and a live `POST /api/trading/scan` at the
newest bar both resolved `BTC down`, a 20-day change of **−7.759%**, at `as_of` 2026-11-05 (the
newest stored BTC bar); the scan reported `no qualified setup`. The same `RegimeSeries` is what
the lab writes into each fold and what the desk reads at scan time.

### Wider momentum, measured

After the original search failed, the catalog gained a separate `momentum_wide` candidate: the same
momentum entry, but a 3 ATR stop and 6 ATR target, and no new entry while the shared regime is
risk-off. The original `momentum` remains the control and no gate threshold changed.

Run **#19** re-posted the same request after the empty-fold and fold-majority checks were added:
`search` over SOL/JUP/JitoSOL/PYTH/JTO/RAY, **7,366 stored bars** (JitoSOL's 365 backfilled bars
are now included), 10 bps fee and 50 bps slippage. It took 13s; the search again selected
`momentum_wide` in all five folds from each fold's in-sample window only.

| Metric | Result |
|---|---|
| Folds | 5 |
| Trades | 60 |
| Total return | **+1.81%** after costs |
| Max drawdown | 1.76% |
| Profit factor / win rate | 1.53 / 38.3% |
| OOS expectancy | **+3.01% per trade** |
| Concentration | 50.9% |
| Gate | **NOT PASSED** — live remains blocked |

| Fold | OOS window | Trades | Per-trade expectancy | Total return | Max DD |
|---|---|---:|---:|---:|---:|
| 1 | 2024-02-11 → 2024-08-28 | 14 | +10.98% | +1.54% | 0.44% |
| 2 | 2024-08-29 → 2025-03-16 | 17 | −1.49% | −0.25% | 1.11% |
| 3 | 2025-03-17 → 2025-10-02 | 7 | −5.79% | −0.41% | 0.41% |
| 4 | 2025-10-03 → 2026-04-20 | **0** | 0.00% | 0.00% | 0.00% |
| 5 | 2026-04-21 → 2026-11-06 | 22 | +4.22% | +0.93% | 0.67% |

The aggregate looks positive (+3.01% per trade, 1.53 profit factor), but the gate still fails:
fold 4 never traded, and only 2 of 5 folds were positive, below the required 3. That is exactly the
case the new checks exist to catch — the headline was carried by folds 1 and 5. The live promotion
gate also reports `NOT PASSED` because paper evidence is 0/20 closed trades and `JUPITER_API_KEY`
is unset; the desk remains paper and disarmed.

These numbers are not a claim that the strategy is good. The original catalog loses slightly after
costs in the tested window, and the wider candidate was added during this research, so even a
future pass would not be independent proof. Finding a genuinely positive-expectancy setup is
research, not configuration; the desk reports a failing verdict as a failing verdict and shows
every failed check. The live gate remains closed.

### Public-flow research (not trading evidence)

`marketpulse/research/crawler.py` is a separate collector for public “inside” signals. It writes to
its own `research_runs` / `research_observations` tables; no scan, risk check, broker path or
promotion check reads those rows. The UI labels the panel **Not trading evidence** and every row
keeps its source URL and observation timestamp.

| Source | What it fetches | Key needed |
|---|---|---|
| GeckoTerminal token `info` | top-10 / 11–20 holder concentration, holder count, developer holding | no |
| GeckoTerminal pool `trades` | aggregate large-wallet flow (≥ $1,000), distinct wallets, largest trade | no |
| CoinMarketCap token detail | published unlock schedule, next release, allocations | no |
| Binance announcements | listings and project announcements matching a watchlist symbol | no |
| Mastodon public hashtag timelines | public social chatter for each asset's hashtag | no |

Reddit is **not** used by this crawler: its public JSON endpoint returns `403` without OAuth, and
the crawler does not scrape around that. A compliant Reddit OAuth client is still optional for the
older sentiment provider, but it is not required for any research source above.

GeckoTerminal's free tier throttles bursts well below its advertised limit. The crawler paces at
15 seconds per Gecko call and records a `partial` or `unavailable` status rather than inventing a
row. On 2026-11-06 the first live run was `partial` (five of six holder snapshots, no whale rows);
after the pacing fix, run **#9** completed with every source `ok`:

| Source | Status | Fetched | New rows |
|---|---|---:|---:|
| GeckoTerminal holder distribution | ok | 6 / 6 assets | 0 (unchanged snapshots) |
| CoinMarketCap token-unlock data | ok | 6 / 6 fetched; 3 published a schedule | 3 |
| GeckoTerminal large trades | ok | 6 / 6 pools; 6 had large trades | 1 |
| Binance announcements | ok | 1 query | 0 matching |
| Mastodon public hashtags | ok | 6 / 6 tags | 0 (unchanged) |

Rows are deduplicated by source URL and observation time, so a repeat run over unchanged data
stores 0 new rows but still reports each source `ok`; it is not recorded as a failed crawl. The
unlock timestamp now comes from CoinMarketCap's `updateTime`, not the crawl clock, so a repeat run
cannot invent a new unlock snapshot. The stored observations include SOL top-10 concentration 21.1%, a net +$62,672 of large SOL buys,
JTO's 2026-11-07 unlock of 11,310,429 tokens (1.15% of supply), PYTH's 2027-05-20 unlock, and 23
Mastodon posts across the five tags. These are leads, not trading evidence: the promotion gate
still reports `NOT PASSED` and the desk stays paper and disarmed.

What works without a key today: GeckoTerminal, CoinMarketCap's public detail endpoint, Binance's
public CMS announcements, Mastodon, Binance daily klines, CoinGecko, and RSS news. What still needs
one: Reddit (OAuth), Alpha Vantage (free key, 25/day), SEC EDGAR (a contact `SEC_USER_AGENT`), and
Jupiter live execution (`JUPITER_API_KEY`).

### Limits

* Daily bars only; no intraday execution, order-book depth, MEV protection or partial fills.
* The paper and backtest costs are assumptions (10 bps fee, 50 bps slippage), not measured fills.
* Jupiter is the only venue; Phantom stays read-only. The bot wallet now exists and has signed a
  locally built transaction whose signature was verified against its public key, but **no funded
  live order** was run: there is no `JUPITER_API_KEY` and the wallet holds 0 SOL. Jupiter's
  order/execute round-trip is therefore covered only by the fake-broker test. Token verification,
  slippage and price-impact checks did run against live public sources (table above).
* A sleeping Mac cannot enforce a stop. Keep `serve` running while live positions are open.
* The daily guard checks stored quotes; a gap can fill far beyond the stop. Backtest losses show
  this, which is why stop-first is conservative.
* No tax, accounting, position reconciliation across restarts beyond the stored ledger, or
  withdrawal feature.

---

## 12. HTTP API

Base: `http://127.0.0.1:8787` (loopback only by default). All responses are JSON unless the
client asks for HTML at `/`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | dashboard for browsers, service index for API clients |
| GET | `/dashboard` | the dashboard |
| GET | `/static/{name}` | dashboard CSS/JS/favicon (whitelisted) |
| GET | `/api/health` | storage counts, provider availability, Ollama status, freshness |
| GET | `/api/providers` | availability, quotas used, limits, last run, cache stats |
| GET | `/api/assets?kind=&q=&limit=` | list/search the universe |
| GET | `/api/assets/{symbol}` | asset, quote, indicators, latest analysis with facts, filings |
| GET | `/api/assets/{symbol}/prices?limit=` | daily OHLCV |
| GET | `/api/assets/{symbol}/news` | linked headlines with sentiment |
| GET | `/api/assets/{symbol}/analysis` | latest stored analysis |
| POST | `/api/assets/{symbol}/analyze` | manual research request (`include_ai`, `refresh`) |
| GET | `/api/analyses` | recent analyses |
| GET | `/api/news?symbol=&category=&limit=` | stored headlines |
| GET | `/api/opportunities?type=&severity=&since=` | scanner signals |
| GET | `/api/journal` | signal journal: unique signals, regime and 5/20/60-bar outcomes (derived) |
| POST | `/api/scan` | run scanner with threshold overrides |
| GET | `/api/scans` | recent runs |
| GET/POST | `/api/watchlist` | list / add (`{"symbol": "BTC"}`) |
| DELETE | `/api/watchlist/{symbol}` | remove |
| GET/POST | `/api/alerts` | rules + events / create rule |
| DELETE | `/api/alerts/{id}` | delete rule |
| POST | `/api/sync` | collect from all available providers |
| GET | `/api/sync/status` | recent provider runs |
| GET | `/api/automation` | schedule state, next/last run and recent dated briefings |
| POST | `/api/automation` | enable/disable and set the cadence (`{"enabled": true, "interval_minutes": 1440}`) |
| POST | `/api/automation/run` | run one briefing tick now (same-day repeats are skipped) |
| GET | `/api/briefings` | dated briefing history |
| GET | `/api/briefings/{id}` | one briefing with summary, sources, gaps and mission link |
| GET | `/api/spider/status` | Chrome driver, allowlist, model, budgets, safety policy |
| GET | `/api/spider/playbooks` | the six mission types and their evidence playbooks |
| POST | `/api/missions/plan` | preview a plan without saving or browsing |
| GET/POST | `/api/missions` | list / create and start a mission |
| GET | `/api/missions/{id}` | mission, steps, events, findings, report |
| POST | `/api/missions/{id}/cancel` | ask a running mission to stop |
| DELETE | `/api/missions/{id}` | delete a finished mission and its evidence |
| GET | `/api/missions/{id}/report.md` | downloadable Markdown report |
| GET | `/media/{mission_id}/{file}.png` | stored page screenshot |
| GET | `/sniper` | Sniper desk page |
| GET | `/api/trading/status` | mode, caps, gate, paper ledger, signals, orders, events |
| POST | `/api/trading/scan` | deterministic scan (`execute_paper` optional) |
| POST | `/api/trading/backfill` | up to 2,000 paged daily bars for the backtest universe |
| POST | `/api/trading/backtests` | run a backtest (`strategy`: `search` or a rule id); returns metrics, trades, per-fold gate |
| GET | `/api/trading/backtests` / `/{id}` | recent runs / one run with equity and trades |
| POST | `/api/trading/execute/{signal_id}` | paper fill, or live only when armed and gated |
| POST | `/api/trading/signals/{id}/explain` | verified facts plus optional local-model explanation |
| GET | `/api/trading/positions` | open positions (`mode=paper|live`) |
| POST | `/api/trading/positions/{id}/close` | close at the latest stored quote (live requires armed) |
| POST | `/api/trading/guard` | run the stop/target guard now |
| POST | `/api/trading/paper/reset` | reset the paper ledger to $10,000 |
| GET/POST | `/api/trading/wallet` | public addresses / create the bot wallet |
| POST | `/api/trading/wallet/phantom` | link a Phantom public address read-only |
| POST | `/api/trading/bot` | save caps/mode, `arm`, `disarm`, `kill`, `clear_kill` |
| GET | `/api/trading/quote?symbol=SOL&amount_usd=100` | stored quote plus optional Jupiter order |
| GET | `/api/trading/token?symbol=SOL` | preflight token verification (same checks the live broker runs) |
| GET | `/api/research/status` | latest research run with per-source status and observations |
| GET | `/api/research/observations` | stored observations (`symbol`, `kind`, `limit`) |
| POST | `/api/research/run` | fetch public-flow observations for the watchlist |

```bash
curl -s localhost:8787/api/assets/bitcoin | python3 -m json.tool
curl -s -X POST localhost:8787/api/assets/bitcoin/analyze \
     -H 'content-type: application/json' -d '{"include_ai": true}'
curl -s -X POST localhost:8787/api/scan \
     -H 'content-type: application/json' -d '{"thresholds":{"volume_zscore":1.5}}'
```

Notes: there is no authentication because the server binds to loopback; do not expose it to a
network without adding an auth layer. `POST /api/sync` blocks while it respects provider rate
limits — use the CLI or move it behind a job queue before scheduling it.

### FastAPI

`marketpulse/api/fastapi_app.py` mounts the identical ASGI app into FastAPI:

```bash
uvicorn marketpulse.api.fastapi_app:create_app --factory --port 8787
```

FastAPI is **not installed** on this machine, so this path is implemented but unverified. The
pure-ASGI app it mounts *is* covered by tests. Importing the factory without FastAPI raises an
actionable error rather than a stack trace.

---

## 13. Verification performed

Run on this machine, November 5 2026:

* `python3 -m marketpulse init` — schema created, then upgraded in place to **v6** with the
  automation tables and the public-flow `research_runs.sources_json` column; no destructive
  migration.
* `python3 -m marketpulse sync` — live CoinGecko quotes and histories (1,080 daily bars across 6
  crypto assets), live RSS collection (150 headlines). CoinGecko `429` encountered and handled by
  stopping politely; the next run completed the remaining histories from cache where possible.
* Second sync — **0 new headlines, 150 duplicates skipped, 5 cache hits, 3 requests**.
* `python3 -m marketpulse analyze bitcoin` — 180 bars, RSI 33.8, trend down, bearish verdict,
  confidence 0.84, all facts carrying evidence.
* `python3 -m marketpulse analyze bitcoin` with AI requested and no models installed — status
  `degraded`, interpretation `null`, reason recorded.
* `python3 -m marketpulse scan` — real signals (`news_burst`, `breakout` on BTC/SOL), with facts
  and thresholds; insufficient-data assets listed separately.
* API smoke test — health, providers, assets, prices, news, detail, 404, 405, bad JSON, CORS
  preflight, watchlist add/list/remove, alert create, scan with overrides, `201` on analysis.
* Offline mode with an isolated data dir — every provider skipped with an explicit reason, no
  outbound request.
* Dashboard — served at `/`, loads real stored data in a browser with **no console errors**;
  overview, Bitcoin asset page, facts/evidence and provider views inspected visually. `/` returns
  HTML only for `text/html` clients, JS/CSS are served with correct content types, and a decoded
  path-traversal attempt returns 404.
* **Spider, real end-to-end missions** (BTC, `early_entry`): the first headed run opened Chrome,
  read two CoinDesk articles and stored screenshots; plan preview showed the missing-SEC-key
  warning. Result was **16 findings from 11 sources**, stance `mixed`, confidence 0.70. A second
  headless run confirmed the freshness metadata (10 fresh news items, 6 derived technical facts)
  and the final UI labels. Both reports separated 6 computed price/volume facts and 10 headlines,
  kept the SEC gap visible, and put the `qwen3:8b` interpretation in its own labelled block. The
  same mission was also driven from the dashboard with live step polling. After quote grounding,
  a headless BTC mission stored two pages with **2 verified quotes, 8 explicitly unverified RSS
  quotes and 6 derived technical facts**; confidence fell to 0.62 and the unverified quotes appear
  in the report gaps.
* **Financial-table extraction, real mission**: mission #26 used the goal
  `Les https://stockanalysis.com/stocks/aapl/financials/ ...` on a server started with
  `MARKETPULSE_SPIDER_ALLOWED_DOMAINS=stockanalysis.com`. Chrome loaded that one page, stored it as
  page 78, and produced **12 `financials` findings** (Apple revenue and revenue growth across six
  columns) from the page's financial table. Every one of the 12 quotes verified against the stored
  page text (`verified: 12, not_found: 0`), each finding carries the source URL, page 78 and the
  exact row text; the JSON report, `report.md` and hub all render the `Rapporterte tall` section
  with `Page: #78`. The same mission also shows the honest gaps: no SEC key, no AAPL price history
  and no matching RSS headline.
* **Claim verification, real no-key mission** (BTC, `early_entry`, headless): mission #20 planned
  five steps including `verify_claims`, opened five allowlisted pages in Chrome, and extracted
  three assertions from those pages (not from RSS text). The report and hub show three explicit
  verdicts: one `corroborated` by a second publisher, one `unverifiable` because the independent
  page only partially overlapped, and one `unverifiable` because no independent page was found
  while SEC full text was unconfigured. All three source pages were opened and matched their own
  claims, so none used the source as independent evidence. The Markdown report has a
  `Påstandskontroll` section with evidence URLs for each verdict.
* Spider policy tests — private/loopback/file/javascript URLs, credential-bearing URLs,
  non-standard ports, allowlist escapes, redirect targets and prompt-injection text are all
  rejected or flagged. A regression test forces DNS to return a public address and still proves a
  literal `127.0.0.1` URL is refused.
* Verification tests — a quote absent from its stored page is demoted to `quote-not-found`, a
  matching quote is verified, two sources disagreeing on revenue produce a recorded conflict, and
  an off-allowlist redirect is stored as `blocked` with a warning event.
* Claim-verification tests — a matching independent sentence is `corroborated` and records both
  URLs; a denial and a conflicting figure are `contradicted`; an unavailable source is
  `unverifiable` with its reason; a matching SEC full-text hit is used when configured; one
  matching figure alone does not confirm a multi-figure claim; the source page must itself ground
  the extracted quote; an RSS-only page is not evidence; and extraction prefers the main article
  over sidebar article cards and trims a headline to its main clause.
* **Scheduled daily briefing, real run**: with the server running, the hub's Briefing view was
  enabled on the daily cadence. The scheduler claimed briefing #2, ran the provider ingest and
  mission #28 over the watchlist (BTC), and stored a **completed** briefing at `20:51:31Z`
  (started `20:50:42Z`) with **19 findings, 11 public source URLs**, 3 checked claims
  (1 corroborated, 2 unverified, 0 contradicted) and explicit gaps (no `SEC_USER_AGENT`, 9 quotes
  without a stored page, CoinDesk per-domain budget reached). The hub shows the summary, sources,
  gaps, claim counts, next run and a link to mission #28; the Overview panel shows the latest
  briefing and its next run.
* **Idempotency and restart, real**: a forced second tick the same day returned `skipped`
  ("Briefing for 2026-11-05 finnes allerede") and the briefing count stayed 1. After a full server
  restart the enabled schedule, `interval_minutes`, next run and briefing #2 survived with no new
  row and no new mission.
* Planner tests — every step is a known action, no step target is a model-invented URL, budgets
  are capped, symbols are normalised.
* **Sniper, real data and UI**: 1,000 daily bars per asset were backfilled from Binance's public
  mirror, then the default backtest was run through the HTTP API and inspected in the browser.
  Run #4 (single holdout, superseded): 94 trades, −4.44% after costs, 37 OOS trades, −0.05% OOS
  expectancy, 0.42 OOS profit factor.
* **Walk-forward, real HTTP**: runs #5 and #7 evaluated four assets over 1,000 daily bars as five
  100-day out-of-sample folds, failing the gate honestly (62 trades, −2.94%, 0.38 profit factor);
  run #11 repeated the same request after the engine split and matched them. The per-fold rows are
  stored with the run, survive a server restart, are returned by `GET /api/trading/backtests/11`
  and render in the Backtest lab along with each trade's fold number. An unknown-only universe
  returns an explicit `walk_forward_folds` failure instead of an empty pass, and two concurrent
  runs complete as independent rows. A later scan with fresh
  Binance 24h quotes qualified **PYTH** and **RAY** as trend pullbacks, both passing every risk
  check. Both were opened as paper positions (PYTH through the execute endpoint, RAY from its
  `/sniper` card at 1.693 with a 1.4539 stop and 2.1705 target) and closed again (PYTH by endpoint,
  RAY from the Positions table); the signal cards then read `closed`, and `Promotion evidence`
  counted **2 / 20** closed paper trades at −1.19% expectancy.
  Re-running the scan on the same bar added no duplicate signals. `/sniper` also rendered the
  equity curve, trade table, paper ledger, caps, wallet readiness and audit tab without console
  errors.
* **Token verification, real HTTP**: `GET /api/trading/token` was exercised on the running server
  against Solana mainnet RPC and Jupiter's public token API: SOL/PYTH/RAY verified, USDC and
  JitoSOL refused for their real active authorities, and a server pointed at an unreachable RPC
  refused with status `unavailable`. Every verdict was read back from `trading_events` through
  `/api/trading/status`, and a mixed-case `JitoSOL` scan request resolved to the canonical symbol
  instead of failing lookup.
* **Sniper unit/API tests**: deterministic strategy output, risk sizing/caps/duplicate/stale quote,
  daily-loss rejection, causal backtest holds costs and does not duplicate a final trade, paper
  fill/reset, status and Sniper page, a live Jupiter broker test with a fake quote/execute/signer
  proving order → signed transaction → confirmed fill → open position without network, the
  promotion gate refusing a bare backtest through HTTP with an audit-row reason, refusing stale,
  negative and missing paper evidence on scan/execute/guard, accepting a fully evidenced desk,
  and the public wallet endpoint never returning a secret.
* **Wallet and signer, real**: the first bot wallet was created through the HTTP API and its key
  material verified at rest (mode-600 AES-GCM blob, Keychain-held key, wrong-key decryption
  refused). A local unsigned `VersionedTransaction` was signed through the product's
  `WalletService` and checked with an independent Ed25519 verifier: valid signature, tampered
  message and tampered signature both rejected. Creation is idempotent, re-signing is
  deterministic, the wallet is unfunded, and the desk stayed paper/disarmed while the gate
  reported `bot_wallet: true` and refused to arm on the remaining evidence.
* **Rule search, real HTTP**: run #13 on the running server over 7,001 stored bars took 31.8s and
  selected `momentum` in all five folds from in-sample data, then failed the gate out of sample
  (71 trades, −0.12%/trade, 0.98 profit factor). The per-fold selected rule, in-sample candidate
  rows and OOS metrics came back from `GET /api/trading/backtests/13`. A scan while the desk was
  configured to `search` before any search existed refused with `no completed rule search` and
  recorded it, instead of quietly trading the control.
* **Tightened walk-forward gate, real HTTP**: run #19 re-posted the same six-asset `search`
  request after the empty-fold and fold-majority checks were added; the stored run covers **7,366
  bars** because JitoSOL's backfilled history is now included. It stored 60 OOS
  trades at +3.01%/trade and a 1.53 profit factor, but the gate **failed**: fold 4 had 0 trades and
  only 2 of 5 folds were positive. `GET /api/trading/backtests/19` returns the per-fold table and
  the failed checks; `/api/trading/status` now refuses arming with that reason instead of inheriting
  run #17's old pass.
* **Public-flow crawler, real HTTP and UI**: `POST /api/research/run` on 2026-11-06 stored holder,
  whale, unlock, listing and social rows with source URLs and timestamps; run #9 reported all five
  sources `ok` after 80s of live pacing, storing 3 unlock and 1 whale row while unchanged holder and
  social snapshots and a zero-match announcements query were reported as 0 new rows, not failures.
  The Research tab rendered the per-source status table and the observations, and the Signals tab
  rendered the persisted last scan (six assets, 365–2,000 bars each, all skipped under `momentum_wide`
  at a shared `BTC down` regime). The browser produced no console or network errors. The 15-second
  Gecko pacing and the explicit `partial`/`unavailable` statuses were exercised by an earlier run
  that recorded 429s rather than fabricating rows.
* **Kill switch and fallback history, real HTTP and UI**: the stale operator latch was cleared
  through `POST /api/trading/bot {"action":"clear_kill"}`; `/sniper` then showed `Kill switch` (not
  `Clear kill switch`), the safety banner disappeared, and the live gate still listed its three real
  blockers (`JUPITER_API_KEY`, 2/20 paper trades, −1.19% expectancy). The topbar control was then
  exercised both ways: clicking it latched the kill (`Clear kill switch`, banner, `paper · killed`),
  an arm attempt returned `400` naming the kill switch, and clicking again cleared it. A final arm
  attempt after clearing returned `400` for the remaining evidence, with the gate event stored; the
  desk ended `paper`, disarmed, no live orders. JitoSOL was backfilled through
  `POST /api/trading/backfill` and the Backtest lab universe read **365 bars** for it.
* **Rule catalog tests**: prepared SMA/ATR/RSI/MACD/Bollinger/change arrays match
  `analysis.indicators` at the newest bar; `trend_flip` fires on a real SMA200 cross with a facts
  row and a trend exit; a backtest closes a position with `trend_exit` when it falls below its exit
  average; per-fold selection records every candidate and its in-sample expectancy; a fold with no
  qualifying rule falls back explicitly; the allowlist includes JTO and excludes USDC through the
  `ASSETS` table; and Binance history pages backwards with `endTime` and writes all 1,200 requested
  bars from two pages.
* `python3 -m unittest discover -s tests` — **233 tests, all passing** (indicators, sentiment,
  de-duplication, cache/rate-limit/robots/redaction, scanner rules, analysis contract, SEC and
  Alpha Vantage parsing, router/ASGI/CORS, dashboard negotiation, spider policy and redirects,
  quote grounding, financial-table extraction and report rows, number conflicts, planner/synthesis,
  freshness windows and the open-web flag, scheduler cadence, dated-briefing idempotency, restart
  behaviour, the automation API, and the Sniper strategy/risk/backtest/paper/live-broker/API
  contracts), plus a Binance ticker refresh that keeps the `symbols` JSON compact, a scan that
  refuses to duplicate a setup already recorded for the same bar, and a paper execute → close
  cycle that closes the signal and increments the promotion paper count.

Not exercised, and therefore not claimed as working end to end: Alpha Vantage (no key), SEC
EDGAR live calls (no contact UA configured), Reddit OAuth (no credentials), FastAPI/uvicorn
(not installed), and a funded live Sniper order (no `JUPITER_API_KEY`; the bot wallet is
unfunded). Each path is either covered by an offline test or degrades with a stated reason.
Ollama generation **is** exercised (missions #5 and #6); the wallet/keychain/signing boundary is
exercised for real, while Jupiter's `/order` + `/execute` round-trip is covered only by the
fake-broker test.

---

## 14. Not built yet

Missing against the full product brief:

* React + TypeScript + TradingView Lightweight Charts. A working dashboard **is** included (§8)
  and now has a Spider view, but it is dependency-free HTML/CSS/JS with hand-rolled SVG charts.
  Replacing it with React does not require backend changes.
* Notification delivery (email/push) for the daily briefing; it is stored and shown in the hub
  but not sent anywhere.
* A strategy that actually passes the live promotion gate. The Sniper desk, backtester and paper
  ledger exist and run, but the measured rules have negative out-of-sample expectancy; live is
  therefore intentionally blocked (see §11).
* A funded, mainnet-verified live order. The code path exists and is unit-tested against fakes; a
  real bot wallet was created and a locally built transaction was signed and verified against its
  public key, but no mainnet order was submitted on this machine.
* Forex and commodities providers; earnings-report parsing beyond SEC filing metadata.
* Alert delivery beyond local database records.
* Auth, multi-user support, deployment hardening.

Known limitations of what *is* built:

* Crypto history is close-only (CoinGecko does not give true daily OHLC for free), so ATR and
  Bollinger on crypto are approximations over spot samples.
* The sentiment lexicon is deliberately simple and will misread sarcasm and context.
* Verdict rules are a transparent heuristic, not a validated strategy.
* `confidence` measures data quality and signal agreement only.
* SEC filings are metadata and links in the database; a primary document is downloaded and parsed only after the browser opens it, which still requires `SEC_USER_AGENT`.
* The stdlib dev server is single-process and not a production server.

---

## 15. Dependencies

Nothing had to be installed. For the optional stack:

```
requests>=2.28        # required; already present
fastapi>=0.110        # optional HTTP framework surface
uvicorn[standard]>=0.29
```

`requirements.txt` documents the base requirement; `requirements-full.txt` is the optional
server stack. The app runs without FastAPI, without pandas, without SQLAlchemy and without any
API key.

---

## 16. Safety

* **Paper by default; live is gated and disarmed by default.** There is no withdrawal function,
  no leverage, no shorting and no arbitrary token address: only the five allowlisted Solana mints
  can reach a broker. Live requires a current passing backtest, at least 20 closed paper trades
  with positive net expectancy, a dedicated wallet, a Jupiter key and the typed `ARM LIVE`
  confirmation; the gate is re-checked on scan, execute and guard, and live disarms on restart.
* **No fabricated data.** Missing values become `null`; unknown assets return 404; insufficient
  history is reported as such. Signals carry their facts, stop and invalidation point; the model
  cannot alter them.
* **No secrets in logs, cache or responses.** Credentials are redacted before persistence, and
  provider metadata never includes a key value.
* **No scraping of disallowed content.** robots.txt is enforced, Reddit RSS is not used, and no
  paywall or login is bypassed.
* **Clear uncertainty.** Every analysis repeats a disclaimer, separates AI text, records data
  timestamps, and uses "research output" language rather than predictions.
