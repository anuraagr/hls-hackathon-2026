"""
Tests for Pydantic response model validation.
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from agent.models import (
    ChatContext,
    ChatRequest,
    ChatResponse,
    ConfidenceInfo,
    KPI,
    MeasureUsed,
)


# ── ChatRequest ────────────────────────────────────────────────────────────────

def test_chat_request_minimal() -> None:
    req = ChatRequest(user_id="u1", message="What is the ICU census?")
    assert req.user_id == "u1"
    assert req.context.horizon_hours == 24  # default


def test_chat_request_with_context() -> None:
    req = ChatRequest(
        user_id="u1",
        message="Forecast?",
        context={"facility": "Demo Hospital", "units": ["ICU"], "horizon_hours": 48},
    )
    assert req.context.facility == "Demo Hospital"
    assert "ICU" in req.context.units


def test_chat_request_message_too_long() -> None:
    with pytest.raises(ValidationError):
        ChatRequest(user_id="u1", message="x" * 2001)


def test_chat_request_empty_message() -> None:
    with pytest.raises(ValidationError):
        ChatRequest(user_id="u1", message="")


def test_chat_request_horizon_bounds() -> None:
    with pytest.raises(ValidationError):
        ChatRequest(
            user_id="u1",
            message="Q?",
            context={"horizon_hours": 200},  # > 168
        )


# ── ChatResponse ───────────────────────────────────────────────────────────────

def test_chat_response_defaults() -> None:
    r = ChatResponse(answer="Test narrative.")
    assert r.confidence.level == "low"
    assert len(r.warnings) >= 1
    assert "Not medical advice" in r.warnings[0]


def test_chat_response_full() -> None:
    r = ChatResponse(
        answer="ICU is projected at 32 beds.",
        kpis=[KPI(name="ICU Census (Tomorrow)", value=32, unit="beds")],
        measures_used=[
            MeasureUsed(
                measure="[Census Forecast 24h]",
                definition="Forecast census 24h out.",
                grain="Unit-Day",
            )
        ],
        dax_executed="EVALUATE SUMMARIZECOLUMNS(...)",
        data_timestamp_utc="2026-03-16T12:00:00Z",
        confidence=ConfidenceInfo(level="medium", reasons=["Forecast model"]),
        warnings=["Not medical advice. For operational planning and decision support only."],
    )
    assert r.kpis[0].value == 32
    assert r.measures_used[0].measure == "[Census Forecast 24h]"


def test_kpi_nullable_value() -> None:
    kpi = KPI(name="Metric", value=None, unit="beds")
    assert kpi.value is None


def test_confidence_levels() -> None:
    for level in ("high", "medium", "low"):
        c = ConfidenceInfo(level=level, reasons=["reason"])
        assert c.level == level
