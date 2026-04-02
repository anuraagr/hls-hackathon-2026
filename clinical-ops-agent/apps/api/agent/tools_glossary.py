"""
Semantic glossary tool.

Loads a JSON file of measure definitions at startup and exposes a lightweight
keyword-search function that Claude can call via tool-use.

JSON schema for each entry:
{
  "measure": "[Measure Name]",   # must include brackets
  "description": "...",
  "grain": "Unit-Day | ...",
  "owner": "Clinical Ops | ...",
  "notes": "..."
}
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

# ── default path (override with SEMANTIC_GLOSSARY_PATH env var) ──────────────
_REPO_ROOT = Path(__file__).resolve().parents[3]   # …/clinical-ops-agent/
_DEFAULT_PATH = _REPO_ROOT / "assets" / "semantic_glossary.sample.json"


def _load_glossary(path: str | Path | None = None) -> list[dict[str, Any]]:
    resolved = Path(path or os.environ.get("SEMANTIC_GLOSSARY_PATH", str(_DEFAULT_PATH)))
    if not resolved.exists():
        raise FileNotFoundError(f"Semantic glossary not found at: {resolved}")
    with resolved.open(encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError("Glossary must be a JSON array of measure objects.")
    return data


# Module-level singleton – loaded once at import time.
try:
    _GLOSSARY: list[dict[str, Any]] = _load_glossary()
except FileNotFoundError:
    _GLOSSARY = []


def reload_glossary(path: str | Path | None = None) -> None:
    """Re-load the glossary from disk (useful in tests)."""
    global _GLOSSARY
    _GLOSSARY = _load_glossary(path)


# ── search ────────────────────────────────────────────────────────────────────

def _score(entry: dict[str, Any], terms: list[str]) -> int:
    """Simple bag-of-words relevance score (case-insensitive)."""
    text = " ".join(str(v) for v in entry.values()).lower()
    return sum(1 for t in terms if t in text)


def glossary_search(query: str, top_k: int = 5) -> list[dict[str, Any]]:
    """
    Search the semantic glossary for measures relevant to *query*.

    Returns up to *top_k* entries sorted by relevance.
    Each entry contains: measure, description, grain, owner, notes.
    """
    if not _GLOSSARY:
        return []

    # Tokenise query: strip brackets/punctuation, lowercase
    terms = [t.lower().strip("[]()") for t in re.split(r"[\s,]+", query) if len(t) > 2]

    if not terms:
        return _GLOSSARY[:top_k]

    scored = [(entry, _score(entry, terms)) for entry in _GLOSSARY]
    scored.sort(key=lambda x: x[1], reverse=True)

    # Return entries with at least one hit; fall back to top-k if nothing matches
    results = [e for e, s in scored if s > 0]
    if not results:
        results = _GLOSSARY  # return all when no match
    return results[:top_k]


def get_measure_by_name(name: str) -> dict[str, Any] | None:
    """Exact lookup by measure name (bracket-insensitive)."""
    normalised = name.strip("[] ").lower()
    for entry in _GLOSSARY:
        if entry.get("measure", "").strip("[] ").lower() == normalised:
            return entry
    return None


def all_measure_names() -> list[str]:
    return [e.get("measure", "") for e in _GLOSSARY]
