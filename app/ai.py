"""
Local Ollama agent, called over raw HTTP — no SDK, same constraint as
posterforge (Windows Application Control blocks unsigned native DLLs, and
several ML-adjacent Python packages ship them). This is the "agent" layer:
it reads jobs the ingestion pipeline already collected and ranks them
against a role profile you type into the dashboard. It never touches the
network itself and never influences what gets scraped — a clean separation
so the scraping story stays defensible on its own.

Deliberately optional: if OLLAMA_BASE_URL is unreachable (e.g. the deployed
Render instance, which has no local LLM), matching just reports itself
unavailable instead of failing the request. Same graceful-degradation
pattern as the rest of this codebase.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any

import httpx

logger = logging.getLogger("ai")

OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.2:latest")
HEALTH_CACHE_SECONDS = 20
MIN_MATCH_SCORE = 40

_health_cache: dict[str, Any] = {"checked_at": 0.0, "available": False}

MATCH_SYSTEM_PROMPT = (
    "You are a job-matching assistant. You will be given a candidate's role "
    "profile and a numbered list of real job postings (id, title, company, "
    "location, tags). Return ONLY a JSON array, no prose, no markdown fences. "
    "Each element must be exactly: {\"id\": \"<job id from the list>\", "
    "\"score\": <integer 0-100>, \"reason\": \"<one short sentence, under 15 words>\"}. "
    "Only include jobs scoring 40 or higher. Never invent a job id that wasn't "
    "given to you. If nothing matches well, return []."
)


async def is_available() -> bool:
    now = time.monotonic()
    if now - _health_cache["checked_at"] < HEALTH_CACHE_SECONDS:
        return bool(_health_cache["available"])
    available = False
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(f"{OLLAMA_BASE_URL}/api/tags", timeout=2.0)
            available = resp.status_code == 200
    except Exception:  # noqa: BLE001 - unreachable Ollama is an expected, non-fatal state
        available = False
    _health_cache["checked_at"] = now
    _health_cache["available"] = available
    return available


_STOPWORDS = {"and", "the", "ok", "or", "with", "a", "an", "in", "for", "to", "of", "is"}
_WORD_RE = re.compile(r"[a-z0-9+#.]+")


def _prefilter(profile: str, jobs: list[dict], k: int) -> list[dict]:
    """Cheap keyword pre-filter so the LLM ranks a small relevant set instead
    of the full pool. A local 3B model on CPU can take minutes to evaluate an
    80-listing prompt; narrowing to ~k plausible candidates first keeps the
    demo responsive and, in practice, improves ranking quality too — RemoteOK
    tags are noisy (see remoteok.py), so cutting obviously unrelated listings
    before the LLM sees them reduces distraction as much as it reduces cost."""
    tokens = {t for t in _WORD_RE.findall(profile.lower()) if len(t) >= 3 and t not in _STOPWORDS}
    if not tokens:
        return jobs[:k]

    scored = []
    for j in jobs:
        blob = f"{j['title']} {j['company']} {' '.join(j.get('tags') or [])}".lower()
        score = sum(1 for t in tokens if t in blob)
        if score > 0:
            scored.append((score, j))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    top = [j for _, j in scored[:k]]
    return top if top else jobs[:k]


def _build_prompt(profile: str, jobs: list[dict]) -> str:
    lines = [f"Candidate profile: {profile}", "", "Jobs:"]
    for j in jobs:
        # RemoteOK's `tags` field is often 20-30 near-boilerplate categories
        # per listing rather than job-specific keywords. Sending all of them
        # buries the signal a small local model needs to discriminate, so
        # only the first few (usually the most specific ones) are kept.
        tags = ", ".join((j.get("tags") or [])[:6])
        lines.append(
            f"- id={j['id']} | title={j['title']} | company={j['company']} | "
            f"location={j.get('location') or 'n/a'} | tags={tags or 'n/a'}"
        )
    return "\n".join(lines)


async def match_jobs(profile: str, jobs: list[dict], limit: int = 25) -> dict[str, Any]:
    """Rank `jobs` (dicts with at least id/title/company) against a free-text
    profile. Returns {"available": bool, "matches": [...], "error": str|None}."""
    if not await is_available():
        return {"available": False, "matches": [], "error": "Ollama not reachable in this environment"}

    candidate_jobs = _prefilter(profile, jobs, limit)
    payload = {
        "model": OLLAMA_MODEL,
        "prompt": _build_prompt(profile, candidate_jobs),
        "system": MATCH_SYSTEM_PROMPT,
        "format": "json",
        "stream": False,
        "options": {"temperature": 0.1},
    }

    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(f"{OLLAMA_BASE_URL}/api/generate", json=payload, timeout=60.0)
            resp.raise_for_status()
            body = resp.json()
            raw_text = body.get("response", "[]")
    except Exception as exc:  # noqa: BLE001 - surfaced to the UI, not raised
        logger.warning("ollama match_jobs call failed: %s", exc)
        return {"available": True, "matches": [], "error": f"model call failed: {exc}"}

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        logger.warning("ollama returned unparseable output: %s", exc)
        return {"available": True, "matches": [], "error": "model returned malformed JSON"}

    # format="json" guarantees valid JSON, not our exact shape. With a single
    # match some models collapse the array to a bare object; a chatty model
    # might wrap the array under a key like "matches". Normalize both.
    if isinstance(parsed, dict):
        if "id" in parsed:
            parsed = [parsed]
        else:
            list_values = [v for v in parsed.values() if isinstance(v, list)]
            parsed = list_values[0] if list_values else []
    if not isinstance(parsed, list):
        return {"available": True, "matches": [], "error": "model returned malformed JSON"}

    by_id = {j["id"]: j for j in candidate_jobs}
    matches = []
    for entry in parsed:
        if not isinstance(entry, dict) or entry.get("id") not in by_id:
            continue
        score = entry.get("score", 0)
        if not isinstance(score, (int, float)) or score < MIN_MATCH_SCORE:
            # The prompt asks the model to only return >=40 scores, but LLM
            # instruction-following isn't reliable enough to skip enforcing
            # this in code too — otherwise a single weak, off-threshold
            # match slips through as if it were a real result.
            continue
        job = by_id[entry["id"]]
        matches.append({**job, "score": score, "reason": entry.get("reason", "")})
    matches.sort(key=lambda m: m.get("score", 0), reverse=True)
    return {"available": True, "matches": matches, "error": None}
