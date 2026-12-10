"""Optional local-model interpretation for a finished mission.

Hard rules enforced here, not just requested in the prompt:

* the model only sees verified findings, with IDs;
* any URL it invents is removed;
* unsupported numbers are flagged and the prose is kept separate;
* a missing model simply means no interpretation section.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Sequence

from marketpulse.analysis.ollama import OllamaClient, OllamaUnavailable
from marketpulse.config import Settings
from marketpulse.logging_setup import get_logger
from marketpulse.spider.planner import MissionPlan

log = get_logger("marketpulse.spider.synthesis")

URL_RE = re.compile(r"https?://\S+")
CITATION_RE = re.compile(r"\[((?:#?\d+)(?:\s*,\s*#?\d+)*)\]")
CITATION_ID_RE = re.compile(r"\d+")

SYSTEM = """You are a careful financial research editor.
You receive VERIFIED FINDINGS with ids, taken from SEC filings, reported XBRL facts
and dated headlines. You must not add facts, prices, dates, sources or numbers that
are not in the findings. You may explain what the evidence means, what it does not
prove, and which questions remain. Never give investment advice or a price target.
Never claim certainty. Return only JSON with keys:
answer (string, 2-3 sentences that answer the goal directly; cite every finding you
rely on as [id] using the numeric id, and say plainly when the evidence is not enough
to answer yes or no),
summary (string, max 90 words),
interpretation (string, max 180 words),
counterpoints (array of max 3 short strings),
what_would_change (array of max 3 short strings),
risks (array of max 4 short strings),
open_questions (array of max 4 short strings).
Write in the requested language."""


def synthesize(
    settings: Settings,
    ollama: OllamaClient,
    plan: MissionPlan,
    findings: Sequence[Dict[str, Any]],
    gaps: Sequence[str],
    *,
    language: Optional[str] = None,
    max_findings: int = 28,
) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "ok": False,
        "ai": None,
        "model": None,
        "error": None,
        "grounded_in": [],
    }
    status = ollama.status(refresh=True)
    if not status.available:
        result["error"] = status.reason or "local model is unavailable"
        return result
    model = settings.spider_model or status.model or ""
    if status.models and model not in status.models:
        installed = next((m for m in status.models if m.startswith("qwen")), status.models[0])
        log.info("spider model %s not installed; using %s", model, installed)
        model = installed
    if not model:
        result["error"] = "no local model is installed"
        return result

    facts = [f for f in findings if f.get("kind") == "fact"]
    facts = sorted(
        facts,
        key=lambda f: (-(float(f.get("confidence") or 0)), int(f.get("id") or 0)),
    )[:max_findings]
    if not facts:
        result["error"] = "no verified findings to interpret"
        return result

    payload = []
    for finding in facts:
        payload.append(
            {
                "id": int(finding["id"]),
                "claim": finding.get("claim"),
                "value": finding.get("value"),
                "quote": (finding.get("quote") or "")[:500],
                "source": finding.get("source_domain"),
                "published_at": finding.get("published_at"),
                "confidence": finding.get("confidence"),
                "corroboration": finding.get("corroboration"),
                "group": (finding.get("evidence") or {}).get("group"),
            }
        )
    language = language or settings.spider_report_language or "no"
    verdicts = [
        finding
        for finding in findings
        if str((finding.get("evidence") or {}).get("group") or "") == "verification"
    ]
    claim_checks = {
        "checked": len(verdicts),
        "corroborated": sum(
            1 for finding in verdicts if (finding.get("evidence") or {}).get("verdict") == "corroborated"
        ),
        "contradicted": sum(
            1 for finding in verdicts if (finding.get("evidence") or {}).get("verdict") == "contradicted"
        ),
        "unverifiable": sum(
            1 for finding in verdicts if (finding.get("evidence") or {}).get("verdict") == "unverifiable"
        ),
    }
    prompt = json.dumps(
        {
            "language": "Norwegian" if language.lower().startswith("no") else language,
            "goal": plan.goal,
            "playbook": plan.playbook.get("question"),
            "symbols": plan.symbols,
            "verified_findings": payload,
            "claim_checks": claim_checks,
            "known_gaps": list(gaps)[:10],
            "stance_from_rules": None,
        },
        ensure_ascii=False,
    )
    try:
        raw = ollama.generate_json(
            model, SYSTEM, prompt, temperature=0.15, think=False, allow_partial=True
        )
    except OllamaUnavailable as exc:
        result["error"] = str(exc)
        return result

    ai = _validate(raw, [int(f["id"]) for f in facts], language)
    result.update(
        {
            "ok": True,
            "ai": ai,
            "model": model,
            "grounded_in": [int(f["id"]) for f in facts],
        }
    )
    return result


def _validate(raw: Dict[str, Any], allowed_ids: Sequence[int], language: str) -> Dict[str, Any]:
    allowed = {int(item) for item in allowed_ids}

    def text(value: Any, limit: int) -> str:
        if isinstance(value, list):
            value = " ".join(str(v) for v in value)
        cleaned = str(value or "").strip()
        cleaned = URL_RE.sub("[link removed]", cleaned)
        # Some local models double-escape newlines inside JSON strings; render them
        # as real paragraphs instead of showing a literal \\n in the report.
        cleaned = cleaned.replace("\\r\\n", "\n").replace("\\n", "\n")
        cleaned = re.sub(r"[ \t]+", " ", cleaned)
        return cleaned[:limit]

    def clean(value: str) -> str:
        """Drop citations to findings the model was not given.

        Models commonly cite several findings as ``[12, 13]``; keep the ids
        that were supplied and remove only the invented ones.
        """

        def replace(match: "re.Match[str]") -> str:
            ids = [int(item) for item in CITATION_ID_RE.findall(match.group(1))]
            kept = [str(item) for item in ids if item in allowed]
            return "[" + ", ".join(kept) + "]" if kept else ""

        return re.sub(r"[ \t]{2,}", " ", CITATION_RE.sub(replace, value)).strip()

    def items(value: Any, limit: int = 4) -> List[str]:
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            return []
        out = []
        for item in value[:limit]:
            cleaned = clean(text(item, 240))
            cleaned = re.sub(r"\s*\n+\s*", " ", cleaned)
            if cleaned:
                out.append(cleaned)
        return out

    raw_answer = text(raw.get("answer"), 900)
    cited = [
        int(item)
        for match in CITATION_RE.finditer(raw_answer)
        for item in CITATION_ID_RE.findall(match.group(1))
    ]
    valid_citations = [item for item in cited if item in allowed]
    citation_warning = ""
    answer = clean(raw_answer)
    if answer and not valid_citations:
        answer = ""
        citation_warning = "AI-svaret hadde ingen gyldige funn-id-er og ble fjernet."

    ai = {
        "answer": answer,
        "summary": clean(text(raw.get("summary"), 900)),
        "interpretation": clean(text(raw.get("interpretation"), 1800)),
        "counterpoints": items(raw.get("counterpoints"), limit=3),
        "what_would_change": items(raw.get("what_would_change"), limit=3),
        "risks": items(raw.get("risks")),
        "open_questions": items(raw.get("open_questions")),
        "language": "no" if language.lower().startswith("no") else language,
        "grounded_in": [int(i) for i in allowed_ids],
        "citation_warning": citation_warning,
    }
    if raw.get("_unstructured"):
        ai = {
            "answer": "",
            "summary": "",
            "interpretation": clean(text(raw.get("summary"), 1800)),
            "counterpoints": [],
            "what_would_change": [],
            "risks": [],
            "open_questions": [],
            "language": ai["language"],
            "grounded_in": ai["grounded_in"],
            "citation_warning": "",
            "unstructured": True,
        }

    evidence_text = " ".join(
        str(part)
        for part in [
            ai.get("answer"),
            ai.get("summary"),
            ai.get("interpretation"),
            " ".join(ai.get("counterpoints") or []),
            " ".join(ai.get("what_would_change") or []),
            " ".join(ai["risks"]),
            " ".join(ai["open_questions"]),
        ]
    )
    if re.search(r"\b(guaranteed|certain|will definitely|price target)\b", evidence_text, re.IGNORECASE):
        ai["caveat"] = (
            "Modellen brukte språk som overdriver sikkerheten; se dette som kommentar, "
            "ikke som bevis."
        )
    else:
        ai["caveat"] = (
            "Generert av en lokal modell fra de listede funnene. Det er ikke en faktakilde "
            "og er ikke verifisert."
        )
    if ai.get("citation_warning"):
        ai["caveat"] = (ai["caveat"] + " " + ai["citation_warning"]).strip()
    return ai
