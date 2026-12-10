"""SQLite access.

One connection per unit of work, WAL mode, and a busy timeout so that a CLI sync
and a running API server can share the file without ``database is locked``
surprises. There is no ORM: the schema is explicit and queries stay readable.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, List, Optional, Sequence, Tuple

from marketpulse.domain import to_iso
from marketpulse.logging_setup import get_logger

log = get_logger("marketpulse.db")

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
SCHEMA_VERSION = 7


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)

    # -- connections --------------------------------------------------------
    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Explicit transaction; rolls back on any exception."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    # -- schema -------------------------------------------------------------
    def initialize(self) -> None:
        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        with self.connection() as conn:
            conn.executescript(schema)
            # A v5 database predates per-source research statuses. CREATE TABLE
            # IF NOT EXISTS cannot add a column, so migrate that one table here.
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(research_runs)")}
            if "sources_json" not in columns:
                conn.execute(
                    "ALTER TABLE research_runs ADD COLUMN sources_json TEXT NOT NULL DEFAULT '[]'"
                )
            conn.execute(
                "INSERT INTO schema_meta(key, value) VALUES('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(SCHEMA_VERSION),),
            )
            conn.execute(
                "INSERT INTO schema_meta(key, value) VALUES('initialized_at', ?) "
                "ON CONFLICT(key) DO NOTHING",
                (to_iso(),),
            )
        log.info("database ready at %s (schema v%s)", self.path, SCHEMA_VERSION)

    def schema_version(self) -> Optional[int]:
        try:
            with self.connection() as conn:
                row = conn.execute(
                    "SELECT value FROM schema_meta WHERE key='schema_version'"
                ).fetchone()
            return int(row["value"]) if row else None
        except sqlite3.Error:
            return None

    # -- helpers ------------------------------------------------------------
    def query(self, sql: str, params: Sequence[Any] = ()) -> List[sqlite3.Row]:
        with self.connection() as conn:
            return list(conn.execute(sql, params).fetchall())

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> Optional[sqlite3.Row]:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql: str, params: Sequence[Any] = ()) -> Any:
        row = self.query_one(sql, params)
        return row[0] if row is not None else None

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self.connection() as conn:
            cur = conn.execute(sql, params)
            return cur.rowcount

    def insert(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Execute an INSERT and return its rowid from the *same* connection."""
        with self.connection() as conn:
            cur = conn.execute(sql, params)
            return int(cur.lastrowid or 0)

    def execute_many(self, sql: str, rows: Iterable[Tuple[Any, ...]]) -> int:
        payload = list(rows)
        if not payload:
            return 0
        with self.connection() as conn:
            cur = conn.executemany(sql, payload)
            return cur.rowcount

    def table_counts(self) -> dict:
        names = (
            "assets",
            "quotes",
            "price_bars",
            "news_items",
            "filings",
            "analyses",
            "opportunities",
            "signal_journal",
            "watchlist",
            "provider_runs",
            "http_cache",
            "missions",
            "mission_findings",
            "briefings",
            "trade_signals",
            "orders",
            "positions",
            "backtest_runs",
            "trading_events",
            "trading_scans",
            "research_runs",
            "research_observations",
        )
        counts = {}
        for name in names:
            try:
                counts[name] = int(self.scalar("SELECT COUNT(*) FROM " + name) or 0)
            except sqlite3.Error:
                counts[name] = -1
        return counts
