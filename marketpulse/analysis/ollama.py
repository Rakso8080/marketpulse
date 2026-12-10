"""Local LLM access via Ollama.

The model is optional by design: MarketPulse's facts are computed without it, and
an absent or idle Ollama degrades the analysis to "facts only" instead of failing
the request. The interpretation is always stored in its own column so a reader is
never left guessing which sentence came from a model.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import requests

from marketpulse.config import Settings
from marketpulse.logging_setup import get_logger

log = get_logger("marketpulse.ollama")

_CODE_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)
_PARTIAL_FIELD = re.compile(r'"(answer|summary)"\s*:\s*"((?:[^"\\]|\\.)*)"', re.S)


class OllamaUnavailable(Exception):
    """Ollama is not reachable, or has no models installed."""


@dataclass
class OllamaStatus:
    available: bool
    base_url: str
    models: List[str] = field(default_factory=list)
    model: Optional[str] = None
    reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "available": self.available,
            "base_url": self.base_url,
            "models": self.models,
            "model": self.model,
            "reason": self.reason,
        }


class OllamaClient:
    def __init__(self, settings: Settings, session: Optional[requests.Session] = None):
        self.settings = settings
        self.session = session or requests.Session()
        self._status_cache: Optional[OllamaStatus] = None

    def status(self, refresh: bool = False) -> OllamaStatus:
        if self._status_cache and not refresh:
            return self._status_cache
        base = self.settings.ollama_base_url.rstrip("/")
        if not self.settings.enable_ollama:
            status = OllamaStatus(False, base, reason="local AI is disabled (MARKETPULSE_ENABLE_OLLAMA=0)")
            self._status_cache = status
            return status
        try:
            response = self.session.get(base + "/api/tags", timeout=3.0)
            response.raise_for_status()
            payload = response.json()
            models = sorted(
                str(m.get("name"))
                for m in (payload.get("models") or [])
                if isinstance(m, dict) and m.get("name")
            )
            if not models:
                status = OllamaStatus(
                    False,
                    base,
                    models=[],
                    reason="Ollama is running but no models are installed (try: ollama pull llama3.2)",
                )
            else:
                chosen = self._choose_model(models)
                status = OllamaStatus(True, base, models=models, model=chosen)
        except (requests.RequestException, ValueError) as exc:
            status = OllamaStatus(
                False,
                base,
                reason="Ollama is not reachable at {} ({})".format(base, type(exc).__name__),
            )
        self._status_cache = status
        return status

    def _choose_model(self, models: List[str]) -> str:
        configured = (self.settings.ollama_model or "").strip()
        if configured:
            if configured in models:
                return configured
            log.warning("configured OLLAMA_MODEL=%s is not installed; using %s", configured, models[0])
        return models[0]

    def generate_json(
        self,
        model: str,
        system: str,
        prompt: str,
        temperature: float = 0.2,
        think: Optional[bool] = None,
        allow_partial: bool = False,
    ) -> Dict[str, Any]:
        base = self.settings.ollama_base_url.rstrip("/")
        body = {
            "model": model,
            "system": system,
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "options": {"temperature": temperature, "num_predict": 700},
        }
        # Qwen3-class models otherwise spend the whole token budget on hidden
        # reasoning and can return an empty completion to a JSON request.
        if think is not None:
            body["think"] = bool(think)
        try:
            response = self.session.post(
                base + "/api/generate", json=body, timeout=self.settings.ollama_timeout
            )
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            raise OllamaUnavailable("Ollama request failed: {}".format(exc)) from exc
        except ValueError as exc:
            raise OllamaUnavailable("Ollama returned a malformed response") from exc

        raw = str(payload.get("response") or "").strip()
        if not raw:
            raise OllamaUnavailable("Ollama returned an empty completion")
        return self._parse(raw, allow_partial=allow_partial)

    @staticmethod
    def _parse(raw: str, allow_partial: bool = False) -> Dict[str, Any]:
        candidate = raw
        fenced = _CODE_FENCE.search(raw)
        if fenced:
            candidate = fenced.group(1).strip()
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
        start, end = candidate.find("{"), candidate.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(candidate[start : end + 1])
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
        # Only mission synthesis opts in: a model can run out of tokens mid-object
        # there, and its complete answer/summary strings are still citation-checked.
        # Every other caller keeps the strict parse it had before.
        if allow_partial:
            partial: Dict[str, Any] = {}
            for match in _PARTIAL_FIELD.finditer(raw):
                key = match.group(1)
                if key in partial:
                    continue
                try:
                    partial[key] = json.loads('"' + match.group(2) + '"')
                except ValueError:
                    continue
            if partial:
                partial["_partial"] = True
                return partial
        # Unstructured output is still stored, but flagged so the UI can say so.
        return {"summary": raw, "_unstructured": True}
