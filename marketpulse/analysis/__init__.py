"""Analysis package: deterministic facts, optional AI interpretation."""

from marketpulse.analysis.analyst import DISCLAIMER, PROMPT_VERSION, AnalysisEngine
from marketpulse.analysis.ollama import OllamaClient, OllamaStatus, OllamaUnavailable
from marketpulse.analysis.scanner import OpportunityScanner, ScanReport

__all__ = [
    "AnalysisEngine",
    "DISCLAIMER",
    "OllamaClient",
    "OllamaStatus",
    "OllamaUnavailable",
    "OpportunityScanner",
    "PROMPT_VERSION",
    "ScanReport",
]
