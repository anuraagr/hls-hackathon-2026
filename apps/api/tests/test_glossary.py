"""
Tests for the semantic glossary tool.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest

from agent.tools_glossary import (
    _GLOSSARY,
    all_measure_names,
    get_measure_by_name,
    glossary_search,
    reload_glossary,
)

# ── fixtures ───────────────────────────────────────────────────────────────────

SAMPLE_GLOSSARY = [
    {
        "measure": "[Current Census]",
        "description": "Number of currently occupied beds.",
        "grain": "Unit-Hour",
        "owner": "Clinical Ops",
        "notes": "Excludes newborn bassinets.",
    },
    {
        "measure": "[Census Forecast 24h]",
        "description": "Predicted occupied bed count 24 hours from now.",
        "grain": "Unit-Day",
        "owner": "Analytics",
        "notes": "ML model; MAPE ~6%.",
    },
    {
        "measure": "[Staff Variance]",
        "description": "Scheduled staff minus required staff.",
        "grain": "Unit-Shift",
        "owner": "Nursing Administration",
        "notes": "Negative values indicate shortage.",
    },
]


@pytest.fixture()
def glossary_file(tmp_path: Path) -> Path:
    p = tmp_path / "test_glossary.json"
    p.write_text(json.dumps(SAMPLE_GLOSSARY), encoding="utf-8")
    return p


# ── tests ──────────────────────────────────────────────────────────────────────

def test_reload_glossary(glossary_file: Path) -> None:
    reload_glossary(glossary_file)
    from agent import tools_glossary as tg
    assert len(tg._GLOSSARY) == 3


def test_glossary_search_returns_relevant(glossary_file: Path) -> None:
    reload_glossary(glossary_file)
    results = glossary_search("census forecast", top_k=5)
    names = [r["measure"] for r in results]
    assert "[Census Forecast 24h]" in names or "[Current Census]" in names


def test_glossary_search_top_k(glossary_file: Path) -> None:
    reload_glossary(glossary_file)
    results = glossary_search("census staff beds", top_k=2)
    assert len(results) <= 2


def test_get_measure_by_name(glossary_file: Path) -> None:
    reload_glossary(glossary_file)
    entry = get_measure_by_name("[Current Census]")
    assert entry is not None
    assert entry["owner"] == "Clinical Ops"


def test_get_measure_by_name_bracket_insensitive(glossary_file: Path) -> None:
    reload_glossary(glossary_file)
    entry = get_measure_by_name("Current Census")
    assert entry is not None


def test_get_measure_by_name_missing(glossary_file: Path) -> None:
    reload_glossary(glossary_file)
    assert get_measure_by_name("[Does Not Exist]") is None


def test_all_measure_names(glossary_file: Path) -> None:
    reload_glossary(glossary_file)
    names = all_measure_names()
    assert "[Staff Variance]" in names


def test_glossary_malformed_path_raises() -> None:
    with pytest.raises(FileNotFoundError):
        reload_glossary("/non/existent/path.json")
