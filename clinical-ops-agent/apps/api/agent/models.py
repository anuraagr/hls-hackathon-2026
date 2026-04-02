"""
Pydantic schemas for request/response validation.
All public-facing contracts live here; keep in sync with the OpenAPI spec.
"""
from __future__ import annotations

from typing import Any
from pydantic import BaseModel, Field


# ─────────────────────────────────────────────
# REQUEST
# ─────────────────────────────────────────────

class ChatContext(BaseModel):
    """Optional caller-supplied context that gets injected into the agent prompt."""
    facility: str | None = Field(None, description="Facility or hospital name.")
    units: list[str] = Field(default_factory=list, description="Clinical units of interest, e.g. ['ICU', 'ED'].")
    horizon_hours: int = Field(24, ge=1, le=168, description="Forecast look-ahead window in hours.")
    extra: dict[str, Any] = Field(default_factory=dict)


class ChatRequest(BaseModel):
    user_id: str = Field(..., description="Caller identifier (non-PII label).")
    conversation_id: str | None = Field(None, description="Optional session/thread id for multi-turn.")
    message: str = Field(..., min_length=1, max_length=2000, description="Natural-language question.")
    context: ChatContext = Field(default_factory=ChatContext)


# ─────────────────────────────────────────────
# RESPONSE
# ─────────────────────────────────────────────

class KPI(BaseModel):
    name: str
    value: float | int | str | None
    unit: str | None = None
    change_pct: float | None = Field(None, description="Period-over-period change %.")


class MeasureUsed(BaseModel):
    measure: str = Field(..., description="DAX measure name including brackets, e.g. [Current Census].")
    definition: str
    grain: str | None = None
    owner: str | None = None
    notes: str | None = None


class ConfidenceInfo(BaseModel):
    level: str = Field(..., description="'high' | 'medium' | 'low'.")
    reasons: list[str] = Field(default_factory=list)


class ClarificationOption(BaseModel):
    """A single selectable option in a clarifying question."""
    label: str = Field(..., description="Short chip label shown to the user, e.g. 'Last 5 years'.")
    value: str = Field(..., description="Full sentence sent back to the agent when chosen.")


class ClarificationRequest(BaseModel):
    """Structured clarifying question the agent returns when it needs more context."""
    question: str = Field(..., description="The question to display to the user.")
    options: list[ClarificationOption] = Field(
        default_factory=list,
        description="Clickable suggestions. Always provide at least 2.",
    )


class AnomalyFlag(BaseModel):
    """A single detected anomaly in a forecast or current metric."""
    metric: str = Field(..., description="e.g. 'Census Forecast 24h'")
    unit: str = Field(..., description="e.g. 'ICU'")
    current_value: float
    baseline_avg: float
    z_score: float
    severity: str = Field(..., description="'NORMAL' | 'ELEVATED' | 'CRITICAL'")


class ScenarioResult(BaseModel):
    """Result of a what-if scenario simulation."""
    unit: str
    assumptions: str = ""
    before: dict = Field(default_factory=dict, description="Current-state KPIs")
    after: dict = Field(default_factory=dict, description="Adjusted KPIs after scenario")
    thresholds_crossed: list[str] = Field(
        default_factory=list,
        description="e.g. ['occupancy > 95%', 'staff_variance < 0']",
    )


class ChatResponse(BaseModel):
    answer: str = Field(..., description="Natural-language narrative for the clinician / ops leader.")
    kpis: list[KPI] = Field(default_factory=list)
    measures_used: list[MeasureUsed] = Field(default_factory=list)
    dax_executed: str | None = Field(None, description="DAX query sent to Power BI.")
    data_timestamp_utc: str | None = Field(None, description="ISO-8601 UTC timestamp of data retrieval.")
    confidence: ConfidenceInfo = Field(
        default_factory=lambda: ConfidenceInfo(level="low", reasons=["No data returned from Power BI."])
    )
    warnings: list[str] = Field(
        default_factory=lambda: ["Not medical advice. For operational planning and decision support only."]
    )
    clarification_needed: ClarificationRequest | None = Field(
        None,
        description="Set when the agent needs more context before querying. "
                    "When present, kpis and dax_executed will be empty.",
    )
    # ── Predictive fields ──────────────────────────────────────────────────────
    anomalies: list[AnomalyFlag] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)
    scenario: ScenarioResult | None = None
    forecast_horizon: str | None = Field(
        None,
        description="Forecast horizon used: '24h' | '48h' | '72h'",
    )


# ─────────────────────────────────────────────
# HEALTH
# ─────────────────────────────────────────────

class HealthResponse(BaseModel):
    status: str = "ok"
    services: dict[str, str] = Field(default_factory=dict)
