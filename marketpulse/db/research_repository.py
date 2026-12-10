"""Persistence for public-flow research observations.

This aggregate is deliberately separate from every trading table. Nothing in
the scan, risk engine, broker or promotion gate may read it.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional, Sequence

from marketpulse.db.database import Database
from marketpulse.domain import to_iso


def _load(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _dump(value: Any) -> str:
    return json.dumps(value or {}, separators=(",", ":"), sort_keys=True)


def _observation(row: sqlite3.Row) -> Dict[str, Any]:
    item = dict(row)
    item["metrics"] = _load(item.pop("metrics_json", "{}"), {})
    item["raw"] = _load(item.pop("raw_json", "{}"), {})
    return item


def _run(row: sqlite3.Row) -> Dict[str, Any]:
    item = dict(row)
    item["symbols"] = _load(item.pop("symbols_json", "[]"), [])
    item["counts"] = _load(item.pop("counts_json", "{}"), {})
    item["sources"] = _load(item.pop("sources_json", "[]"), [])
    item["errors"] = _load(item.pop("errors_json", "[]"), [])
    return item


class ResearchRepository:
    def __init__(self, db: Database):
        self.db = db

    def start_run(self, symbols: Sequence[str]) -> int:
        return self.db.insert(
            "INSERT INTO research_runs(started_at, symbols_json) VALUES(?,?)",
            (to_iso(), json.dumps(list(symbols))),
        )

    def finish_run(
        self,
        run_id: int,
        *,
        status: str = "completed",
        counts: Optional[Dict[str, int]] = None,
        sources: Optional[Sequence[Dict[str, Any]]] = None,
        errors: Optional[Sequence[str]] = None,
    ) -> None:
        self.db.execute(
            "UPDATE research_runs SET finished_at=?, status=?, counts_json=?, sources_json=?, "
            "errors_json=? WHERE id=?",
            (
                to_iso(),
                status,
                _dump(counts or {}),
                json.dumps(list(sources or []), separators=(",", ":"), sort_keys=True),
                json.dumps(list(errors or [])),
                int(run_id),
            ),
        )

    def add_observation(self, run_id: int, observation: Dict[str, Any]) -> bool:
        """Insert one observation; a duplicate source/time pair is not an error."""
        with self.db.connection() as conn:
            cursor = conn.execute(
                """INSERT OR IGNORE INTO research_observations(
                       run_id, observed_at, fetched_at, kind, symbol, source,
                       source_url, title, summary, metrics_json, raw_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    int(run_id),
                    observation["observed_at"],
                    to_iso(),
                    observation["kind"],
                    observation.get("symbol"),
                    observation["source"],
                    observation["source_url"],
                    observation.get("title"),
                    observation.get("summary"),
                    _dump(observation.get("metrics")),
                    _dump(observation.get("raw")),
                ),
            )
            return cursor.rowcount > 0

    def observations(
        self,
        *,
        limit: int = 100,
        symbol: Optional[str] = None,
        kind: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        where = []
        params: List[Any] = []
        if symbol:
            where.append("symbol=?")
            params.append(symbol)
        if kind:
            where.append("kind=?")
            params.append(kind)
        clause = " WHERE " + " AND ".join(where) if where else ""
        params.append(int(limit))
        rows = self.db.query(
            "SELECT * FROM research_observations" + clause + " ORDER BY observed_at DESC, id DESC LIMIT ?",
            tuple(params),
        )
        return [_observation(row) for row in rows]

    def latest_run(self) -> Optional[Dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM research_runs ORDER BY id DESC LIMIT 1")
        return _run(row) if row else None

    def previous_holder_snapshot(self, symbol: str) -> Optional[Dict[str, Any]]:
        row = self.db.query_one(
            "SELECT * FROM research_observations WHERE kind='holder_concentration' AND symbol=? "
            "ORDER BY observed_at DESC, id DESC LIMIT 1",
            (symbol,),
        )
        return _observation(row) if row else None
