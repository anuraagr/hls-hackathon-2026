"""
Tests for Power BI tool – mock ExecuteQueries response parsing and DAX helpers.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from agent.tools_powerbi import (
    _mock_dax_response,
    _parse_execute_response,
    dax_census_by_unit,
    dax_forecast,
    dax_staffing_variance,
    execute_dax,
)


# ── _parse_execute_response ────────────────────────────────────────────────────

def _make_pbi_response(columns: list[str], rows: list[list]) -> dict:
    """Build a synthetic Power BI ExecuteQueries response payload."""
    return {
        "results": [
            {
                "tables": [
                    {
                        "columns": [{"name": c} for c in columns],
                        "rows": rows,
                    }
                ]
            }
        ]
    }


def test_parse_response_basic() -> None:
    raw = _make_pbi_response(
        ["UnitName", "CurrentCensus"],
        [["ICU", 30], ["ED", 82]],
    )
    rows = _parse_execute_response(raw)
    assert len(rows) == 2
    assert rows[0]["UnitName"] == "ICU"
    assert rows[1]["CurrentCensus"] == 82


def test_parse_response_empty_rows() -> None:
    raw = _make_pbi_response(["UnitName", "Value"], [])
    rows = _parse_execute_response(raw)
    assert rows == []


def test_parse_response_missing_key_returns_empty() -> None:
    rows = _parse_execute_response({"results": []})
    assert rows == []


# ── mock DAX response ──────────────────────────────────────────────────────────

def test_mock_dax_forecast() -> None:
    result = _mock_dax_response("EVALUATE SUMMARIZECOLUMNS ... forecast 24h")
    assert result["row_count"] > 0
    assert "_mock" in result
    assert "ForecastCensus" in result["rows"][0]


def test_mock_dax_staffing() -> None:
    result = _mock_dax_response("EVALUATE SUMMARIZECOLUMNS ... staff variance")
    assert "StaffVariance" in result["rows"][0]


def test_mock_dax_census() -> None:
    result = _mock_dax_response("EVALUATE SUMMARIZECOLUMNS DimUnit census")
    assert "CurrentCensus" in result["rows"][0]


# ── execute_dax demo mode (no credentials) ─────────────────────────────────────

def test_execute_dax_demo_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PBI_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("PBI_DATASET_ID", raising=False)
    result = execute_dax("EVALUATE SUMMARIZECOLUMNS 'DimUnit'[UnitName]")
    assert "rows" in result
    assert result["row_count"] >= 1


# ── execute_dax with mocked HTTP ───────────────────────────────────────────────

def test_execute_dax_real_call_mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PBI_WORKSPACE_ID", "ws-123")
    monkeypatch.setenv("PBI_DATASET_ID", "ds-456")
    monkeypatch.setenv("PBI_TENANT_ID", "tenant-id")
    monkeypatch.setenv("PBI_CLIENT_ID", "client-id")
    monkeypatch.setenv("PBI_CLIENT_SECRET", "secret")

    fake_pbi_payload = _make_pbi_response(
        ["UnitName", "CurrentCensus"],
        [["ICU", 30], ["ED", 82]],
    )

    mock_response = MagicMock()
    mock_response.is_success = True
    mock_response.status_code = 200
    mock_response.json.return_value = fake_pbi_payload

    mock_client = MagicMock()
    mock_client.__enter__ = MagicMock(return_value=mock_client)
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.post.return_value = mock_response

    with patch("agent.tools_powerbi.get_access_token", return_value="fake-token"), \
         patch("agent.tools_powerbi._make_http_client", return_value=mock_client):
        result = execute_dax("EVALUATE SUMMARIZECOLUMNS 'DimUnit'[UnitName]")

    assert result["row_count"] == 2
    assert result["rows"][0]["UnitName"] == "ICU"


# ── DAX template helpers ───────────────────────────────────────────────────────

def test_dax_census_by_unit_no_filter() -> None:
    dax = dax_census_by_unit()
    assert "EVALUATE" in dax
    assert "[Current Census]" in dax
    assert "TREATAS" not in dax


def test_dax_census_by_unit_with_filter() -> None:
    dax = dax_census_by_unit(["ICU", "ED"])
    assert "TREATAS" in dax
    assert '"ICU"' in dax


def test_dax_forecast_24h() -> None:
    dax = dax_forecast(horizon_hours=24)
    assert "[Census Forecast 24h]" in dax


def test_dax_forecast_48h() -> None:
    dax = dax_forecast(horizon_hours=48)
    assert "[Census Forecast 48h]" in dax


def test_dax_forecast_72h() -> None:
    dax = dax_forecast(horizon_hours=72)
    assert "[Census Forecast 72h]" in dax


def test_dax_staffing_variance() -> None:
    dax = dax_staffing_variance()
    assert "[Staff Variance]" in dax
    assert "[Required Staff]" in dax
    assert "[Scheduled Staff]" in dax
