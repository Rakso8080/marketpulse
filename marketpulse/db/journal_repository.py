"""Persistence for the signal journal.

The journal is a derived ledger: rows come from ``opportunities`` (the scanner)
and ``trade_signals`` (the Sniper desk), never the other way around. The unique
key includes the signal bar, so repeated scans of the same setup update one row
instead of creating a new observation.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from marketpulse.db.database import Database
from marketpulse.domain import to_iso

OUTCOME_COLUMNS = {
    5: "fwd_5d_pct",
    20: "fwd_20d_pct",
    60: "fwd_60d_pct",
}


class JournalRepository:
    def __init__(self, db: Database):
        self.db = db

    def upsert_many(self, entries: Sequence[Dict[str, Any]]) -> int:
        if not entries:
            return 0
        now = to_iso()
        payload = [
            (
                entry["source"],
                int(entry["source_id"]),
                int(entry["asset_id"]),
                entry["symbol"],
                entry["rule"],
                entry["direction"],
                entry.get("regime"),
                entry.get("regime_risk_off"),
                entry.get("regime_source"),
                int(entry["signal_bar_ts"]),
                entry["signal_at"],
                float(entry["entry_close"]),
                int(entry.get("occurrences") or 1),
                entry.get("created_at") or now,
                now,
            )
            for entry in entries
        ]
        with self.db.transaction() as conn:
            conn.executemany(
                """
                INSERT INTO signal_journal(source, source_id, asset_id, symbol, rule,
                       direction, regime, regime_risk_off, regime_source, signal_bar_ts,
                       signal_at, entry_close, occurrences, created_at, updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(source, asset_id, rule, signal_bar_ts) DO UPDATE SET
                    symbol=excluded.symbol,
                    occurrences=excluded.occurrences,
                    updated_at=excluded.updated_at
                """,
                payload,
            )
        return len(payload)

    def rows(self) -> List[Dict[str, Any]]:
        return [
            dict(row)
            for row in self.db.query(
                "SELECT * FROM signal_journal ORDER BY signal_bar_ts DESC, id DESC"
            )
        ]

    def set_outcome(self, entry_id: int, days: int, value: Optional[float]) -> None:
        column = OUTCOME_COLUMNS[int(days)]
        self.db.execute(
            "UPDATE signal_journal SET {}=?, updated_at=? WHERE id=?".format(column),
            (value, to_iso(), int(entry_id)),
        )

    def count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM signal_journal") or 0)
