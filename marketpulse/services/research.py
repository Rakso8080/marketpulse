"""Research orchestration: resolve an asset, optionally refresh, analyse, persist."""

from __future__ import annotations

from typing import Any, Dict, Optional

from marketpulse.analysis import DISCLAIMER, AnalysisEngine
from marketpulse.config import Settings
from marketpulse.db.repositories import Repositories
from marketpulse.logging_setup import get_logger
from marketpulse.services.ingest import IngestService

log = get_logger("marketpulse.research")


class AssetNotFound(Exception):
    pass


class ResearchService:
    def __init__(
        self,
        settings: Settings,
        repos: Repositories,
        ingest: IngestService,
        analyst: AnalysisEngine,
    ):
        self.settings = settings
        self.repos = repos
        self.ingest = ingest
        self.analyst = analyst

    def analyze(
        self,
        identifier: str,
        include_ai: bool = True,
        refresh: bool = False,
    ) -> Dict[str, Any]:
        asset = self.repos.assets.resolve(identifier)
        if not asset:
            raise AssetNotFound(identifier)

        refresh_note = None
        if refresh:
            refresh_note = self._refresh_asset(asset)

        result = self.analyst.analyze_asset(int(asset["id"]), include_ai=include_ai)
        analysis_id = self.repos.analyses.save(result)
        stored = self.repos.analyses.latest_for_asset(int(asset["id"]))
        return {
            "analysis_id": analysis_id,
            "asset": asset,
            "analysis": stored,
            "refresh": refresh_note,
            "disclaimer": DISCLAIMER,
        }

    def _refresh_asset(self, asset: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        kind = asset.get("kind")
        if kind == "crypto" and asset.get("external_id"):
            outcome = self.ingest.sync_crypto(ids=[asset["external_id"]])
            return outcome.__dict__
        if kind in ("stock", "etf"):
            outcome = self.ingest.sync_equities(symbols=[asset["symbol"]], include_filings=True)
            return outcome.__dict__
        return None
