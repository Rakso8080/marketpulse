"""Repositories: the only place that writes SQL.

Each repository owns one aggregate of the schema. Services call these methods;
nothing else opens a cursor. Reads return plain dicts with JSON columns already
decoded, which keeps the API layer free of storage details.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from marketpulse.db.database import Database
from marketpulse.db.journal_repository import JournalRepository
from marketpulse.db.research_repository import ResearchRepository
from marketpulse.db.trading_repository import TradingRepository
from marketpulse.domain import (
    AnalysisResult,
    AssetRecord,
    BarRecord,
    FilingRecord,
    NewsRecord,
    ProviderOutcome,
    QuoteRecord,
    Signal,
    to_iso,
    utcnow,
)
from marketpulse.logging_setup import get_logger

log = get_logger("marketpulse.db.repositories")


def _json_load(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _asset(row: sqlite3.Row) -> Dict[str, Any]:
    data = dict(row)
    data["metadata"] = _json_load(data.pop("metadata_json", "{}"), {})
    return data


@dataclass
class InsertSummary:
    inserted: int = 0
    duplicates: int = 0
    ids: Tuple[int, ...] = ()

    def to_dict(self) -> Dict[str, int]:
        return {"inserted": self.inserted, "duplicates": self.duplicates}


class AssetRepository:
    def __init__(self, db: Database):
        self.db = db

    def upsert(self, record: AssetRecord) -> int:
        record.validate()
        now = to_iso()
        metadata = json.dumps(record.metadata or {}, separators=(",", ":"), sort_keys=True)
        with self.db.transaction() as conn:
            row = None
            if record.provider and record.external_id:
                row = conn.execute(
                    "SELECT id FROM assets WHERE provider=? AND external_id=?",
                    (record.provider, record.external_id),
                ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT id FROM assets WHERE symbol=? AND kind=?",
                    (record.symbol, record.kind),
                ).fetchone()
            if row is not None:
                conn.execute(
                    """
                    UPDATE assets SET
                        symbol=?, name=?, provider=COALESCE(?, provider),
                        external_id=COALESCE(?, external_id), cik=COALESCE(?, cik),
                        currency=?, exchange=COALESCE(?, exchange),
                        sector=COALESCE(?, sector),
                        metadata_json=CASE WHEN ?='{}' THEN metadata_json ELSE ? END,
                        updated_at=?
                    WHERE id=?
                    """,
                    (
                        record.symbol,
                        record.name,
                        record.provider,
                        record.external_id,
                        record.cik,
                        record.currency,
                        record.exchange,
                        record.sector,
                        metadata,
                        metadata,
                        now,
                        row["id"],
                    ),
                )
                return int(row["id"])
            cur = conn.execute(
                """
                INSERT INTO assets(symbol, name, kind, provider, external_id, cik, currency,
                                   exchange, sector, metadata_json, created_at, updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    record.symbol,
                    record.name,
                    record.kind,
                    record.provider,
                    record.external_id,
                    record.cik,
                    record.currency,
                    record.exchange,
                    record.sector,
                    metadata,
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid)

    def ensure(self, symbol: str, kind: str, name: Optional[str] = None) -> int:
        """Return an asset id, creating a minimal record if needed.

        Used by the equity/EOD paths where a symbol is referenced before its
        metadata has ever been fetched.
        """
        existing = self.find_by_symbol(symbol, kind)
        if existing:
            return int(existing["id"])
        return self.upsert(AssetRecord(symbol=symbol, name=name or symbol, kind=kind))

    def find_by_symbol(self, symbol: str, kind: Optional[str] = None) -> Optional[Dict[str, Any]]:
        if kind:
            row = self.db.query_one(
                "SELECT * FROM assets WHERE UPPER(symbol)=UPPER(?) AND kind=?",
                (symbol, kind),
            )
        else:
            row = self.db.query_one(
                "SELECT * FROM assets WHERE UPPER(symbol)=UPPER(?) ORDER BY id LIMIT 1",
                (symbol,),
            )
        return _asset(row) if row else None

    def get(self, asset_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM assets WHERE id=?", (asset_id,))
        return _asset(row) if row else None

    def resolve(self, identifier: str) -> Optional[Dict[str, Any]]:
        """Resolve a symbol, CoinGecko id, or CIK to one asset."""
        if not identifier:
            return None
        text = identifier.strip()
        row = self.db.query_one(
            """
            SELECT * FROM assets
            WHERE UPPER(symbol)=UPPER(?) OR external_id=? OR cik=?
            ORDER BY CASE WHEN UPPER(symbol)=UPPER(?) THEN 0 ELSE 1 END, id
            LIMIT 1
            """,
            (text, text.lower(), text, text),
        )
        return _asset(row) if row else None

    def list(
        self,
        kind: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM assets WHERE 1=1"
        params: List[Any] = []
        if kind:
            sql += " AND kind=?"
            params.append(kind)
        if query:
            sql += " AND (UPPER(symbol) LIKE ? OR LOWER(name) LIKE ?)"
            like = "%{}%".format(query.strip().upper())
            params.extend([like, "%{}%".format(query.strip().lower())])
        sql += " ORDER BY kind, symbol LIMIT ?"
        params.append(int(limit))
        return [_asset(r) for r in self.db.query(sql, params)]

    def set_cik(self, asset_id: int, cik: str) -> None:
        self.db.execute(
            "UPDATE assets SET cik=?, updated_at=? WHERE id=?", (cik, to_iso(), asset_id)
        )

    def count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM assets") or 0)


class PriceRepository:
    def __init__(self, db: Database):
        self.db = db

    def upsert_quote(self, asset_id: int, quote: QuoteRecord) -> None:
        quote.validate()
        self.db.execute(
            """
            INSERT INTO quotes(asset_id, price, volume, change_pct, market_cap, source_ts,
                               fetched_at, source)
            VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(asset_id) DO UPDATE SET
                price=excluded.price, volume=excluded.volume,
                change_pct=excluded.change_pct, market_cap=excluded.market_cap,
                source_ts=excluded.source_ts, fetched_at=excluded.fetched_at,
                source=excluded.source
            """,
            (
                asset_id,
                float(quote.price),
                quote.volume,
                quote.change_pct,
                quote.market_cap,
                int(quote.source_ts),
                to_iso(),
                quote.source,
            ),
        )

    def quote(self, asset_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM quotes WHERE asset_id=?", (asset_id,))
        return dict(row) if row else None

    def quotes_for(self, asset_ids: Sequence[int]) -> Dict[int, Dict[str, Any]]:
        ids = [int(i) for i in asset_ids]
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        rows = self.db.query(
            "SELECT * FROM quotes WHERE asset_id IN ({})".format(placeholders), ids
        )
        return {int(row["asset_id"]): dict(row) for row in rows}

    def upsert_bars(self, asset_id: int, bars: Iterable[BarRecord], granularity: str = "1d") -> int:
        payload = []
        now = to_iso()
        for bar in bars:
            bar.validate()
            payload.append(
                (
                    asset_id,
                    granularity,
                    int(bar.ts),
                    bar.open,
                    bar.high,
                    bar.low,
                    float(bar.close),
                    bar.volume,
                    bar.source,
                    now,
                )
            )
        if not payload:
            return 0
        with self.db.transaction() as conn:
            conn.executemany(
                """
                INSERT INTO price_bars(asset_id, granularity, ts, open, high, low, close,
                                       volume, source, fetched_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(asset_id, granularity, ts) DO UPDATE SET
                    open=COALESCE(excluded.open, price_bars.open),
                    high=COALESCE(excluded.high, price_bars.high),
                    low=COALESCE(excluded.low, price_bars.low),
                    close=excluded.close,
                    volume=COALESCE(excluded.volume, price_bars.volume),
                    source=excluded.source,
                    fetched_at=excluded.fetched_at
                """,
                payload,
            )
        return len(payload)

    def bars(
        self,
        asset_id: int,
        limit: int = 400,
        since_ts: Optional[int] = None,
        granularity: str = "1d",
    ) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM (SELECT * FROM price_bars WHERE asset_id=? AND granularity=?"
        params: List[Any] = [asset_id, granularity]
        if since_ts:
            sql += " AND ts>=?"
            params.append(int(since_ts))
        sql += " ORDER BY ts DESC LIMIT ?) ORDER BY ts ASC"
        params.append(int(limit))
        return [dict(r) for r in self.db.query(sql, params)]

    def bar_count(self, asset_id: int, granularity: str = "1d") -> int:
        return int(
            self.db.scalar(
                "SELECT COUNT(*) FROM price_bars WHERE asset_id=? AND granularity=?",
                (asset_id, granularity),
            )
            or 0
        )

    def latest_bar(self, asset_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.query_one(
            "SELECT * FROM price_bars WHERE asset_id=? ORDER BY ts DESC LIMIT 1", (asset_id,)
        )
        return dict(row) if row else None

    def bar_at_or_before(
        self, asset_id: int, ts: int, granularity: str = "1d"
    ) -> Optional[Dict[str, Any]]:
        """The completed bar a signal computed at ``ts`` could actually see."""
        row = self.db.query_one(
            "SELECT * FROM price_bars WHERE asset_id=? AND granularity=? AND ts<=? "
            "ORDER BY ts DESC LIMIT 1",
            (int(asset_id), granularity, int(ts)),
        )
        return dict(row) if row else None

    def bars_after(
        self, asset_id: int, ts: int, limit: int = 60, granularity: str = "1d"
    ) -> List[Dict[str, Any]]:
        return [
            dict(r)
            for r in self.db.query(
                "SELECT * FROM price_bars WHERE asset_id=? AND granularity=? AND ts>? "
                "ORDER BY ts ASC LIMIT ?",
                (int(asset_id), granularity, int(ts), int(limit)),
            )
        ]

    def latest_ts(self, granularity: str = "1d") -> Optional[int]:
        value = self.db.scalar(
            "SELECT MAX(ts) FROM price_bars WHERE granularity=?", (granularity,)
        )
        return int(value) if value is not None else None


class NewsRepository:
    def __init__(self, db: Database):
        self.db = db

    def insert_many(self, records: Sequence[NewsRecord]) -> InsertSummary:
        """Insert with URL + normalised-title de-duplication.

        Duplicates are still returned by id so the caller can attach symbol links
        to the item that already exists instead of dropping the relationship.
        """
        inserted = 0
        duplicates = 0
        ids: List[int] = []
        now = to_iso()
        with self.db.transaction() as conn:
            for record in records:
                title_hash = record.title_key
                url_hash = record.url_key
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO news_items(
                        source, category, url, url_hash, title, title_hash, summary, author,
                        published_ts, fetched_at, sentiment, sentiment_label, sentiment_method,
                        tags_json, raw_json)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        record.source,
                        record.category,
                        record.url,
                        url_hash,
                        record.title,
                        title_hash,
                        record.summary,
                        record.author,
                        record.published_ts,
                        now,
                        record.sentiment,
                        record.sentiment_label,
                        record.sentiment_method,
                        json.dumps(list(record.tags), separators=(",", ":")),
                        json.dumps(record.raw, separators=(",", ":")) if record.raw else None,
                    ),
                )
                if cur.rowcount == 1:
                    inserted += 1
                    ids.append(int(cur.lastrowid))
                else:
                    duplicates += 1
                    row = conn.execute(
                        "SELECT id FROM news_items WHERE url_hash=? OR title_hash=? LIMIT 1",
                        (url_hash, title_hash),
                    ).fetchone()
                    if row:
                        ids.append(int(row["id"]))
                if record.symbols:
                    self._link_symbols_in_tx(conn, ids[-1], record.symbols)
        return InsertSummary(inserted=inserted, duplicates=duplicates, ids=tuple(ids))

    @staticmethod
    def _link_symbols_in_tx(conn: sqlite3.Connection, news_id: int, symbols: Sequence[str]) -> None:
        for symbol in {s.upper() for s in symbols if s}:
            asset = conn.execute(
                "SELECT id FROM assets WHERE UPPER(symbol)=? ORDER BY id LIMIT 1", (symbol,)
            ).fetchone()
            if asset:
                conn.execute(
                    "INSERT OR IGNORE INTO news_assets(news_id, asset_id, relevance, method) "
                    "VALUES(?,?,?,?)",
                    (news_id, int(asset["id"]), 0.6, "symbol_match"),
                )

    def link_assets(self, news_id: int, asset_ids: Iterable[int], method: str = "symbol_match") -> None:
        payload = [(int(news_id), int(aid), 0.6, method) for aid in asset_ids]
        if payload:
            self.db.execute_many(
                "INSERT OR IGNORE INTO news_assets(news_id, asset_id, relevance, method) "
                "VALUES(?,?,?,?)",
                payload,
            )

    def list(
        self,
        limit: int = 50,
        asset_id: Optional[int] = None,
        category: Optional[str] = None,
        since_ts: Optional[int] = None,
        source: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        sql = (
            "SELECT n.*, GROUP_CONCAT(a.symbol) AS symbols FROM news_items n "
            "LEFT JOIN news_assets na ON na.news_id=n.id "
            "LEFT JOIN assets a ON a.id=na.asset_id WHERE 1=1"
        )
        params: List[Any] = []
        if asset_id is not None:
            sql += " AND n.id IN (SELECT news_id FROM news_assets WHERE asset_id=?)"
            params.append(int(asset_id))
        if category:
            sql += " AND n.category=?"
            params.append(category)
        if source:
            sql += " AND n.source=?"
            params.append(source)
        if since_ts:
            sql += " AND COALESCE(n.published_ts, 0)>=?"
            params.append(int(since_ts))
        sql += " GROUP BY n.id ORDER BY COALESCE(n.published_ts, 0) DESC, n.id DESC LIMIT ?"
        params.append(int(limit))
        rows = self.db.query(sql, params)
        out = []
        for row in rows:
            item = dict(row)
            item["tags"] = _json_load(item.pop("tags_json", "[]"), [])
            item.pop("raw_json", None)
            item["symbols"] = [s for s in (item.get("symbols") or "").split(",") if s]
            out.append(item)
        return out

    def get(self, news_id: int) -> Optional[Dict[str, Any]]:
        rows = self.list(limit=1)
        for row in rows:
            if row["id"] == news_id:
                return row
        row = self.db.query_one("SELECT * FROM news_items WHERE id=?", (news_id,))
        if not row:
            return None
        item = dict(row)
        item["tags"] = _json_load(item.pop("tags_json", "[]"), [])
        item.pop("raw_json", None)
        item["symbols"] = []
        return item

    def sentiment_summary(
        self, asset_id: Optional[int] = None, since_ts: Optional[int] = None
    ) -> Dict[str, Any]:
        sql = (
            "SELECT COUNT(*) AS n, AVG(n.sentiment) AS avg_score, "
            "SUM(CASE WHEN n.sentiment > 0.15 THEN 1 ELSE 0 END) AS positive, "
            "SUM(CASE WHEN n.sentiment < -0.15 THEN 1 ELSE 0 END) AS negative, "
            "MAX(COALESCE(n.published_ts, 0)) AS latest_ts "
            "FROM news_items n WHERE n.sentiment IS NOT NULL"
        )
        params: List[Any] = []
        if asset_id is not None:
            sql += " AND n.id IN (SELECT news_id FROM news_assets WHERE asset_id=?)"
            params.append(int(asset_id))
        if since_ts:
            sql += " AND COALESCE(n.published_ts, 0)>=?"
            params.append(int(since_ts))
        row = self.db.query_one(sql, params)
        if not row or not row["n"]:
            return {
                "items": 0,
                "average": None,
                "positive": 0,
                "negative": 0,
                "neutral": 0,
                "latest_ts": None,
            }
        neutral = int(row["n"]) - int(row["positive"] or 0) - int(row["negative"] or 0)
        return {
            "items": int(row["n"]),
            "average": round(float(row["avg_score"]), 4),
            "positive": int(row["positive"] or 0),
            "negative": int(row["negative"] or 0),
            "neutral": max(neutral, 0),
            "latest_ts": row["latest_ts"],
        }

    def count_since(self, since_ts: int, asset_id: Optional[int] = None) -> int:
        if asset_id is None:
            return int(
                self.db.scalar(
                    "SELECT COUNT(*) FROM news_items WHERE COALESCE(published_ts,0)>=?",
                    (int(since_ts),),
                )
                or 0
            )
        return int(
            self.db.scalar(
                "SELECT COUNT(*) FROM news_items n JOIN news_assets na ON na.news_id=n.id "
                "WHERE na.asset_id=? AND COALESCE(n.published_ts,0)>=?",
                (int(asset_id), int(since_ts)),
            )
            or 0
        )

    def count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM news_items") or 0)


class FilingRepository:
    def __init__(self, db: Database):
        self.db = db

    def upsert_many(self, asset_id: Optional[int], records: Sequence[FilingRecord]) -> int:
        if not records:
            return 0
        now = to_iso()
        payload = [
            (
                asset_id,
                r.cik,
                r.accession,
                r.form_type,
                r.filed_ts,
                r.title,
                r.url,
                r.source,
                now,
            )
            for r in records
        ]
        self.db.execute_many(
            """
            INSERT OR IGNORE INTO filings(asset_id, cik, accession, form_type, filed_ts,
                                          title, url, source, fetched_at)
            VALUES(?,?,?,?,?,?,?,?,?)
            """,
            payload,
        )
        return len(payload)

    def for_asset(self, asset_id: int, limit: int = 20) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM filings WHERE asset_id=? ORDER BY COALESCE(filed_ts,0) DESC LIMIT ?",
            (asset_id, int(limit)),
        )
        return [dict(r) for r in rows]

    def count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM filings") or 0)


class AnalysisRepository:
    def __init__(self, db: Database):
        self.db = db

    def save(self, result: AnalysisResult) -> int:
        now = to_iso()
        analysis_id = self.db.insert(
            """
            INSERT INTO analyses(asset_id, kind, status, verdict, confidence, horizon,
                                 facts_json, interpretation_json, evidence_json, data_as_of,
                                 model, prompt_version, notes_json, error, duration_ms, generated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                int(result.asset_id),
                "composite",
                result.status,
                result.verdict,
                result.confidence,
                result.horizon,
                json.dumps([f.to_dict() for f in result.facts], separators=(",", ":")),
                json.dumps(result.interpretation.to_dict(), separators=(",", ":"))
                if result.interpretation
                else None,
                json.dumps([e.to_dict() for e in result.evidence], separators=(",", ":")),
                result.data_as_of,
                result.model,
                result.prompt_version,
                json.dumps(result.notes, separators=(",", ":")),
                result.error,
                result.duration_ms,
                now,
            ),
        )
        return int(analysis_id)

    def _shape(self, row: sqlite3.Row) -> Dict[str, Any]:
        item = dict(row)
        item["facts"] = _json_load(item.pop("facts_json", "[]"), [])
        item["evidence"] = _json_load(item.pop("evidence_json", "[]"), [])
        interpretation = item.pop("interpretation_json", None)
        item["interpretation"] = _json_load(interpretation, None) if interpretation else None
        item["notes"] = _json_load(item.pop("notes_json", "[]"), [])
        return item

    def latest_for_asset(self, asset_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.query_one(
            "SELECT an.*, a.symbol, a.name, a.kind FROM analyses an "
            "JOIN assets a ON a.id=an.asset_id WHERE an.asset_id=? "
            "ORDER BY an.generated_at DESC, an.id DESC LIMIT 1",
            (int(asset_id),),
        )
        return self._shape(row) if row else None

    def recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT an.*, a.symbol, a.name, a.kind FROM analyses an "
            "JOIN assets a ON a.id=an.asset_id ORDER BY an.generated_at DESC, an.id DESC LIMIT ?",
            (int(limit),),
        )
        return [self._shape(r) for r in rows]

    def count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM analyses") or 0)


class ScanRepository:
    def __init__(self, db: Database):
        self.db = db

    def start_run(self, config: Dict[str, Any]) -> int:
        return self.db.insert(
            "INSERT INTO scan_runs(started_at, status, config_json) VALUES(?,?,?)",
            (to_iso(), "running", json.dumps(config, separators=(",", ":"))),
        )

    def finish_run(
        self,
        run_id: int,
        status: str,
        assets_scanned: int,
        signals_found: int,
        error: Optional[str] = None,
    ) -> None:
        self.db.execute(
            "UPDATE scan_runs SET finished_at=?, status=?, assets_scanned=?, signals_found=?, "
            "error=? WHERE id=?",
            (to_iso(), status, int(assets_scanned), int(signals_found), error, int(run_id)),
        )

    def add_signals(self, run_id: int, signals: Sequence[Signal]) -> int:
        if not signals:
            return 0
        now = to_iso()
        payload = [
            (
                int(run_id),
                int(s.asset_id),
                s.signal_type,
                s.severity,
                round(float(s.score), 4),
                s.headline,
                json.dumps([f.to_dict() for f in s.facts], separators=(",", ":")),
                json.dumps(s.thresholds, separators=(",", ":")),
                now,
            )
            for s in signals
        ]
        self.db.execute_many(
            """
            INSERT OR IGNORE INTO opportunities(run_id, asset_id, signal_type, severity, score,
                                                headline, facts_json, threshold_json, created_at)
            VALUES(?,?,?,?,?,?,?,?,?)
            """,
            payload,
        )
        return len(payload)

    def opportunities(
        self,
        limit: int = 50,
        since_iso: Optional[str] = None,
        signal_type: Optional[str] = None,
        severity: Optional[str] = None,
        asset_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        sql = (
            "SELECT o.*, a.symbol, a.name, a.kind FROM opportunities o "
            "JOIN assets a ON a.id=o.asset_id WHERE 1=1"
        )
        params: List[Any] = []
        if since_iso:
            sql += " AND o.created_at>=?"
            params.append(since_iso)
        if signal_type:
            sql += " AND o.signal_type=?"
            params.append(signal_type)
        if severity:
            sql += " AND o.severity=?"
            params.append(severity)
        if asset_id:
            sql += " AND o.asset_id=?"
            params.append(int(asset_id))
        sql += " ORDER BY o.created_at DESC, o.score DESC LIMIT ?"
        params.append(int(limit))
        out = []
        for row in self.db.query(sql, params):
            item = dict(row)
            item["facts"] = _json_load(item.pop("facts_json", "[]"), [])
            item["thresholds"] = _json_load(item.pop("threshold_json", "{}"), {})
            out.append(item)
        return out

    def count_opportunities(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM opportunities") or 0)

    def latest_run(self) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM scan_runs ORDER BY id DESC LIMIT 1")
        if not row:
            return None
        item = dict(row)
        item["config"] = _json_load(item.pop("config_json", "{}"), {})
        return item

    def runs(self, limit: int = 10) -> List[Dict[str, Any]]:
        out = []
        for row in self.db.query("SELECT * FROM scan_runs ORDER BY id DESC LIMIT ?", (int(limit),)):
            item = dict(row)
            item["config"] = _json_load(item.pop("config_json", "{}"), {})
            out.append(item)
        return out


class WatchlistRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(self, asset_id: int, note: Optional[str] = None) -> bool:
        try:
            self.db.execute(
                "INSERT INTO watchlist(asset_id, note, created_at) VALUES(?,?,?)",
                (int(asset_id), note, to_iso()),
            )
            return True
        except sqlite3.IntegrityError:
            return False

    def remove(self, asset_id: int) -> bool:
        return self.db.execute("DELETE FROM watchlist WHERE asset_id=?", (int(asset_id),)) > 0

    def list(self) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT w.asset_id, w.note, w.created_at, a.symbol, a.name, a.kind, "
            "q.price, q.change_pct, q.source_ts, q.fetched_at "
            "FROM watchlist w JOIN assets a ON a.id=w.asset_id "
            "LEFT JOIN quotes q ON q.asset_id=w.asset_id ORDER BY w.created_at DESC"
        )
        return [dict(r) for r in rows]


class AlertRepository:
    def __init__(self, db: Database):
        self.db = db

    def upsert_rule(
        self, asset_id: Optional[int], signal_type: str, min_severity: str = "medium"
    ) -> int:
        existing = self.db.query_one(
            "SELECT id FROM alert_rules WHERE IFNULL(asset_id,0)=IFNULL(?,0) AND signal_type=?",
            (asset_id, signal_type),
        )
        if existing:
            self.db.execute(
                "UPDATE alert_rules SET min_severity=?, active=1 WHERE id=?",
                (min_severity, int(existing["id"])),
            )
            return int(existing["id"])
        return self.db.insert(
            "INSERT INTO alert_rules(asset_id, signal_type, min_severity, active, created_at) "
            "VALUES(?,?,?,1,?)",
            (asset_id, signal_type, min_severity, to_iso()),
        )

    def rules(self) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT r.*, a.symbol FROM alert_rules r LEFT JOIN assets a ON a.id=r.asset_id "
            "WHERE r.active=1 ORDER BY r.id DESC"
        )
        return [dict(r) for r in rows]

    def delete_rule(self, rule_id: int) -> bool:
        return self.db.execute("DELETE FROM alert_rules WHERE id=?", (int(rule_id),)) > 0

    def record_event(
        self,
        rule_id: int,
        opportunity_id: Optional[int],
        asset_id: Optional[int],
        message: str,
    ) -> None:
        self.db.execute(
            "INSERT INTO alert_events(rule_id, opportunity_id, asset_id, message, created_at) "
            "VALUES(?,?,?,?,?)",
            (rule_id, opportunity_id, asset_id, message, to_iso()),
        )

    def has_recent_event(self, rule_id: int, asset_id: Optional[int], since_iso: str) -> bool:
        row = self.db.query_one(
            "SELECT 1 FROM alert_events WHERE rule_id=? AND IFNULL(asset_id,0)=IFNULL(?,0) "
            "AND created_at>=? LIMIT 1",
            (int(rule_id), asset_id, since_iso),
        )
        return row is not None

    def events(self, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT e.*, a.symbol FROM alert_events e LEFT JOIN assets a ON a.id=e.asset_id "
            "ORDER BY e.id DESC LIMIT ?",
            (int(limit),),
        )
        return [dict(r) for r in rows]


class ProviderLogRepository:
    def __init__(self, db: Database):
        self.db = db

    def record(self, outcome: ProviderOutcome) -> None:
        from datetime import datetime, timezone

        self.db.execute(
            """
            INSERT INTO provider_runs(provider, operation, status, started_at, finished_at,
                                      duration_ms, items, requests, cache_hits, error, detail_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                outcome.provider,
                outcome.operation,
                outcome.status,
                to_iso(),
                to_iso(),
                int(outcome.detail.get("duration_ms", 0) or 0),
                int(outcome.items),
                int(outcome.requests),
                int(outcome.cache_hits),
                outcome.error,
                json.dumps(outcome.detail, separators=(",", ":"), default=str),
            ),
        )

    def recent(self, limit: int = 30) -> List[Dict[str, Any]]:
        rows = self.db.query("SELECT * FROM provider_runs ORDER BY id DESC LIMIT ?", (int(limit),))
        out = []
        for row in rows:
            item = dict(row)
            item["detail"] = _json_load(item.pop("detail_json", "{}"), {})
            out.append(item)
        return out

    def latest_by_provider(self) -> Dict[str, Dict[str, Any]]:
        latest: Dict[str, Dict[str, Any]] = {}
        for run in self.recent(limit=200):
            latest.setdefault(run["provider"], run)
        return latest


class HttpCacheStore:
    def __init__(self, db: Database):
        self.db = db

    def get(self, cache_key: str) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM http_cache WHERE cache_key=?", (cache_key,))
        return dict(row) if row else None

    def put(
        self,
        cache_key: str,
        provider: str,
        url: str,
        status: int,
        content_type: Optional[str],
        etag: Optional[str],
        body: bytes,
        expires_ts: int,
    ) -> None:
        self.db.execute(
            """
            INSERT INTO http_cache(cache_key, provider, url, status, content_type, etag, body,
                                   fetched_at, expires_ts, bytes)
            VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(cache_key) DO UPDATE SET
                status=excluded.status, content_type=excluded.content_type,
                etag=excluded.etag, body=excluded.body, fetched_at=excluded.fetched_at,
                expires_ts=excluded.expires_ts, bytes=excluded.bytes
            """,
            (
                cache_key,
                provider,
                url,
                int(status),
                content_type,
                etag,
                sqlite3.Binary(body),
                to_iso(),
                int(expires_ts),
                len(body),
            ),
        )

    def purge_expired(self) -> int:
        import time

        return self.db.execute("DELETE FROM http_cache WHERE expires_ts < ?", (int(time.time()),))

    def stats(self) -> Dict[str, Any]:
        row = self.db.query_one(
            "SELECT COUNT(*) AS entries, COALESCE(SUM(bytes),0) AS bytes FROM http_cache"
        )
        return dict(row) if row else {"entries": 0, "bytes": 0}


class RateLimitStore:
    """Sliding-window request accounting persisted alongside the data.

    Persisting rather than keeping counters in memory means a cron sync and a
    manual refresh cannot jointly exceed a provider's quota.
    """

    def __init__(self, db: Database):
        self.db = db

    def count_since(self, provider: str, since_ts: int) -> int:
        return int(
            self.db.scalar(
                "SELECT COUNT(*) FROM request_log WHERE provider=? AND ts>=?",
                (provider, int(since_ts)),
            )
            or 0
        )

    def last_ts(self, provider: str) -> Optional[int]:
        value = self.db.scalar("SELECT MAX(ts) FROM request_log WHERE provider=?", (provider,))
        return int(value) if value is not None else None

    def record(self, provider: str, method: str, url: str, status: int) -> None:
        import time

        self.db.execute(
            "INSERT INTO request_log(provider, ts, method, url, status) VALUES(?,?,?,?,?)",
            (provider, int(time.time()), method, url, int(status)),
        )


def _mission(row: sqlite3.Row) -> Dict[str, Any]:
    data = dict(row)
    data["symbols"] = _json_load(data.pop("symbols_json", "[]"), [])
    data["budget"] = _json_load(data.pop("budget_json", "{}"), {})
    data["plan"] = _json_load(data.pop("plan_json", "{}"), {})
    data["report"] = _json_load(data.pop("report_json", "{}"), {})
    return data


class MissionRepository:
    """Persistence for spider missions and their evidence trail."""

    def __init__(self, db: Database):
        self.db = db

    def create(
        self,
        goal: str,
        kind: str = "early_entry",
        symbols: Sequence[str] = (),
        mode: str = "headed",
        budget: Optional[Dict[str, Any]] = None,
        model: Optional[str] = None,
    ) -> int:
        return self.db.insert(
            """
            INSERT INTO missions(goal, kind, symbols_json, status, mode, budget_json,
                                 model, created_at)
            VALUES(?,?,?,'queued',?,?,?,?)
            """,
            (
                goal.strip(),
                kind,
                json.dumps([str(s) for s in symbols], separators=(",", ":")),
                mode,
                json.dumps(budget or {}, separators=(",", ":")),
                model,
                to_iso(),
            ),
        )

    def get(self, mission_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM missions WHERE id=?", (int(mission_id),))
        return _mission(row) if row else None

    def list(self, limit: int = 20, status: Optional[str] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM missions"
        params: List[Any] = []
        if status:
            sql += " WHERE status=?"
            params.append(status)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        return [_mission(row) for row in self.db.query(sql, params)]

    def latest(self, limit: int = 5) -> List[Dict[str, Any]]:
        return self.list(limit=limit)

    def set_status(
        self,
        mission_id: int,
        status: str,
        *,
        message: Optional[str] = None,
        progress: Optional[int] = None,
        error: Optional[str] = None,
    ) -> None:
        now = to_iso()
        fields = ["status=?"]
        params: List[Any] = [status]
        if message is not None:
            fields.append("message=?")
            params.append(message)
        if progress is not None:
            fields.append("progress=?")
            params.append(max(0, min(100, int(progress))))
        if error is not None:
            fields.append("error=?")
            params.append(error)
        if status == "running":
            fields.append("started_at=COALESCE(started_at, ?)")
            params.append(now)
        if status in {"completed", "failed", "cancelled", "interrupted"}:
            fields.append("finished_at=?")
            params.append(now)
        params.append(int(mission_id))
        self.db.execute("UPDATE missions SET {} WHERE id=?".format(", ".join(fields)), params)

    def set_plan(self, mission_id: int, plan: Dict[str, Any]) -> None:
        self.db.execute(
            "UPDATE missions SET plan_json=? WHERE id=?",
            (json.dumps(plan, separators=(",", ":"), default=str), int(mission_id)),
        )

    def set_report(self, mission_id: int, report: Dict[str, Any]) -> None:
        self.db.execute(
            "UPDATE missions SET report_json=? WHERE id=?",
            (json.dumps(report, separators=(",", ":"), default=str), int(mission_id)),
        )

    def add_event(self, mission_id: int, message: str, level: str = "info") -> int:
        return self.db.insert(
            "INSERT INTO mission_events(mission_id, level, message, created_at) VALUES(?,?,?,?)",
            (int(mission_id), level, message[:1000], to_iso()),
        )

    def events(self, mission_id: int, limit: int = 200) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM mission_events WHERE mission_id=? ORDER BY id ASC LIMIT ?",
            (int(mission_id), int(limit)),
        )
        return [dict(row) for row in rows]

    def start_step(
        self,
        mission_id: int,
        idx: int,
        action: str,
        target: Optional[str] = None,
        reason: Optional[str] = None,
    ) -> int:
        return self.db.insert(
            """
            INSERT INTO mission_steps(mission_id, idx, action, target, reason, status, started_at)
            VALUES(?,?,?,?,?,'running',?)
            """,
            (int(mission_id), int(idx), action, _clip(target, 800), _clip(reason, 800), to_iso()),
        )

    def mark_step_running(self, step_id: int) -> None:
        self.db.execute(
            "UPDATE mission_steps SET status='running', started_at=COALESCE(started_at, ?) WHERE id=?",
            (to_iso(), int(step_id)),
        )

    def finish_step(
        self,
        step_id: int,
        *,
        status: str = "ok",
        items: int = 0,
        error: Optional[str] = None,
        detail: Optional[Dict[str, Any]] = None,
        started_at: Optional[str] = None,
    ) -> None:
        now = to_iso()
        duration = None
        if started_at:
            from marketpulse.domain import parse_iso

            start = parse_iso(started_at)
            if start:
                duration = int((utcnow() - start).total_seconds() * 1000)
        self.db.execute(
            """
            UPDATE mission_steps SET status=?, finished_at=?, duration_ms=?, items=?,
                                     error=?, detail_json=?
            WHERE id=?
            """,
            (
                status,
                now,
                duration,
                int(items),
                _clip(error, 1000),
                json.dumps(detail or {}, separators=(",", ":"), default=str),
                int(step_id),
            ),
        )

    def steps(self, mission_id: int) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM mission_steps WHERE mission_id=? ORDER BY idx ASC, id ASC",
            (int(mission_id),),
        )
        out = []
        for row in rows:
            item = dict(row)
            item["detail"] = _json_load(item.pop("detail_json", "{}"), {})
            out.append(item)
        return out

    def add_page(
        self,
        mission_id: int,
        *,
        url: str,
        final_url: Optional[str] = None,
        title: Optional[str] = None,
        status: str = "ok",
        http_status: Optional[int] = None,
        published_at: Optional[str] = None,
        content_hash: Optional[str] = None,
        text: Optional[str] = None,
        screenshot_path: Optional[str] = None,
        step_id: Optional[int] = None,
        robots_allowed: bool = True,
        error: Optional[str] = None,
    ) -> int:
        from urllib.parse import urlsplit

        domain = (urlsplit(final_url or url).netloc or "").lower()
        return self.db.insert(
            """
            INSERT INTO mission_pages(mission_id, step_id, url, final_url, domain, title, status,
                                      fetched_at, published_at, content_hash, text,
                                      screenshot_path, bytes, robots_allowed, error)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                int(mission_id),
                step_id,
                url[:2000],
                (final_url or url)[:2000],
                domain[:200],
                _clip(title, 500),
                status,
                to_iso(),
                published_at,
                content_hash,
                text,
                screenshot_path,
                len(text or ""),
                1 if robots_allowed else 0,
                _clip(error, 1000),
            ),
        )

    def pages(self, mission_id: int, limit: int = 100, include_text: bool = False) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM mission_pages WHERE mission_id=? ORDER BY id ASC LIMIT ?",
            (int(mission_id), int(limit)),
        )
        out = []
        for row in rows:
            item = dict(row)
            if not include_text:
                text_value = item.pop("text", None) or ""
                item["excerpt"] = text_value[:600]
                item["chars"] = len(text_value)
            out.append(item)
        return out

    def page(self, page_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM mission_pages WHERE id=?", (int(page_id),))
        return dict(row) if row else None

    def add_finding(
        self,
        mission_id: int,
        *,
        claim: str,
        value: Optional[str] = None,
        unit: Optional[str] = None,
        quote: Optional[str] = None,
        symbol: Optional[str] = None,
        kind: str = "fact",
        source_url: Optional[str] = None,
        source_title: Optional[str] = None,
        source_domain: Optional[str] = None,
        published_at: Optional[str] = None,
        content_hash: Optional[str] = None,
        confidence: float = 0.5,
        corroboration: str = "single-source",
        evidence: Optional[Dict[str, Any]] = None,
    ) -> int:
        return self.db.insert(
            """
            INSERT INTO mission_findings(mission_id, symbol, kind, claim, value, unit, quote,
                                         source_url, source_title, source_domain, published_at,
                                         retrieved_at, content_hash, confidence, corroboration,
                                         evidence_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                int(mission_id),
                _clip(symbol, 40),
                kind,
                claim[:2000],
                _clip(value, 500),
                _clip(unit, 40),
                _clip(quote, 4000),
                _clip(source_url, 2000),
                _clip(source_title, 500),
                _clip(source_domain, 200),
                published_at,
                to_iso(),
                content_hash,
                float(max(0.0, min(1.0, confidence))),
                corroboration,
                json.dumps(evidence or {}, separators=(",", ":"), default=str),
            ),
        )

    def findings(self, mission_id: int) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM mission_findings WHERE mission_id=? ORDER BY id ASC",
            (int(mission_id),),
        )
        out = []
        for row in rows:
            item = dict(row)
            item["evidence"] = _json_load(item.pop("evidence_json", "{}"), {})
            out.append(item)
        return out

    def update_finding_verification(
        self, finding_id: int, corroboration: str, confidence: float
    ) -> None:
        self.db.execute(
            "UPDATE mission_findings SET corroboration=?, confidence=? WHERE id=?",
            (corroboration, float(max(0.0, min(1.0, confidence))), int(finding_id)),
        )

    def delete(self, mission_id: int) -> bool:
        row = self.db.query_one("SELECT id FROM missions WHERE id=?", (int(mission_id),))
        if not row:
            return False
        self.db.execute("DELETE FROM missions WHERE id=?", (int(mission_id),))
        return True

    def mark_interrupted(self) -> int:
        return self.db.execute(
            """
            UPDATE missions SET status='interrupted', finished_at=?,
                   error=COALESCE(error, 'server restarted while the mission was running')
            WHERE status IN ('queued','planning','running')
            """,
            (to_iso(),),
        )

    def count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM missions") or 0)


class AutomationRepository:
    """Persisted schedule, dated briefings and their run history."""

    _CONFIG_FIELDS = {
        "enabled",
        "interval_minutes",
        "next_run_at",
        "last_run_at",
        "last_result",
        "last_message",
    }
    _BRIEFING_FIELDS = {
        "status",
        "summary_json",
        "sources_json",
        "report_json",
        "sync_json",
        "mission_id",
        "generated_at",
        "error",
    }

    def __init__(self, db: Database):
        self.db = db

    def ensure(self) -> None:
        self.db.execute(
            "INSERT INTO automation_config(id, enabled, interval_minutes, updated_at) "
            "VALUES(1, 0, 1440, ?) ON CONFLICT(id) DO NOTHING",
            (to_iso(),),
        )

    def config(self) -> Dict[str, Any]:
        self.ensure()
        row = self.db.query_one("SELECT * FROM automation_config WHERE id=1")
        return dict(row) if row else {}

    def update(self, **fields: Any) -> Dict[str, Any]:
        allowed = {key: value for key, value in fields.items() if key in self._CONFIG_FIELDS}
        if allowed:
            allowed["updated_at"] = to_iso()
            assignments = ", ".join("{} = ?".format(key) for key in allowed)
            self.db.execute(
                "UPDATE automation_config SET {} WHERE id=1".format(assignments),
                list(allowed.values()),
            )
        return self.config()

    def claim_briefing(
        self,
        briefing_date: str,
        *,
        title: str,
        scope: str,
        symbols: Sequence[str],
        started_at: str,
    ) -> Tuple[int, bool]:
        """Reserve a date before doing work; the unique date is the lock."""
        try:
            briefing_id = self.db.insert(
                """
                INSERT INTO briefings(briefing_date, status, title, scope, symbols_json,
                                      started_at)
                VALUES(?, 'running', ?, ?, ?, ?)
                """,
                (
                    briefing_date,
                    title,
                    scope,
                    json.dumps(list(symbols), separators=(",", ":")),
                    started_at,
                ),
            )
            return briefing_id, True
        except sqlite3.IntegrityError:
            row = self.db.query_one(
                "SELECT id FROM briefings WHERE briefing_date=?", (briefing_date,)
            )
            return (int(row["id"]) if row else 0), False

    def update_briefing(self, briefing_id: int, **fields: Any) -> None:
        allowed = {key: value for key, value in fields.items() if key in self._BRIEFING_FIELDS}
        if not allowed:
            return
        assignments = ", ".join("{} = ?".format(key) for key in allowed)
        self.db.execute(
            "UPDATE briefings SET {} WHERE id=?".format(assignments),
            list(allowed.values()) + [int(briefing_id)],
        )

    def briefing(self, briefing_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM briefings WHERE id=?", (int(briefing_id),))
        return self._briefing(row) if row else None

    def briefing_by_date(self, briefing_date: str) -> Optional[Dict[str, Any]]:
        row = self.db.query_one(
            "SELECT * FROM briefings WHERE briefing_date=?", (briefing_date,)
        )
        return self._briefing(row) if row else None

    def latest(self) -> Optional[Dict[str, Any]]:
        rows = self.briefings(limit=1, include_report=True)
        return rows[0] if rows else None

    def count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM briefings") or 0)

    def briefings(self, limit: int = 10, include_report: bool = False) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM briefings ORDER BY briefing_date DESC, id DESC LIMIT ?",
            (int(limit),),
        )
        out = []
        for row in rows:
            item = self._briefing(row)
            if not include_report:
                item.pop("report", None)
            out.append(item)
        return out

    def mark_running_failed(self) -> int:
        return self.db.execute(
            """
            UPDATE briefings SET status='failed', generated_at=?, error=COALESCE(
                   error, 'server restarted while the briefing was running')
            WHERE status='running'
            """,
            (to_iso(),),
        )

    @staticmethod
    def _briefing(row: sqlite3.Row) -> Dict[str, Any]:
        item = dict(row)
        item["symbols"] = _json_load(item.pop("symbols_json", "[]"), [])
        item["summary"] = _json_load(item.pop("summary_json", "[]"), [])
        item["sources"] = _json_load(item.pop("sources_json", "[]"), [])
        item["report"] = _json_load(item.pop("report_json", "{}"), {})
        item["sync"] = _json_load(item.pop("sync_json", "{}"), {})
        return item


def _clip(value: Optional[str], limit: int) -> Optional[str]:
    if value is None:
        return None
    text = str(value)
    return text[:limit]


@dataclass
class Repositories:
    db: Database
    assets: AssetRepository
    prices: PriceRepository
    news: NewsRepository
    filings: FilingRepository
    analyses: AnalysisRepository
    scans: ScanRepository
    watchlist: WatchlistRepository
    alerts: AlertRepository
    providers: ProviderLogRepository
    http_cache: HttpCacheStore
    rate_limits: RateLimitStore
    missions: MissionRepository
    automation: AutomationRepository
    trading: TradingRepository
    research: ResearchRepository
    journal: JournalRepository


def build_repositories(db: Database) -> Repositories:
    return Repositories(
        db=db,
        assets=AssetRepository(db),
        prices=PriceRepository(db),
        news=NewsRepository(db),
        filings=FilingRepository(db),
        analyses=AnalysisRepository(db),
        scans=ScanRepository(db),
        watchlist=WatchlistRepository(db),
        alerts=AlertRepository(db),
        providers=ProviderLogRepository(db),
        http_cache=HttpCacheStore(db),
        rate_limits=RateLimitStore(db),
        missions=MissionRepository(db),
        automation=AutomationRepository(db),
        trading=TradingRepository(db),
        research=ResearchRepository(db),
        journal=JournalRepository(db),
    )
