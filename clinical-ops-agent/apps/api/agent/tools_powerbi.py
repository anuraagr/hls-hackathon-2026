"""
Power BI ExecuteQueries tool.

- Acquires a token using MSAL confidential client (service principal).
- POSTs DAX to the Power BI REST API.
- Returns parsed row dicts.
- Retries on HTTP 429 with exponential back-off.
- Enforces safety limits on result size.

Environment variables (all required for real execution):
  PBI_TENANT_ID, PBI_CLIENT_ID, PBI_CLIENT_SECRET
  PBI_WORKSPACE_ID, PBI_DATASET_ID
  PBI_AUTHORITY   (defaults to https://login.microsoftonline.com/{PBI_TENANT_ID})
  PBI_SCOPE       (defaults to https://analysis.windows.net/powerbi/api/.default)

DAX dimension defaults (configurable):
  PBI_DIM_UNIT_TABLE  = DimUnit
  PBI_DIM_UNIT_COLUMN = UnitName
  PBI_DIM_DATE_TABLE  = DimDate
  PBI_DIM_DATE_COLUMN = Date
"""
from __future__ import annotations

import logging
import os
import ssl
import time
from typing import Any

import httpx
import msal

logger = logging.getLogger(__name__)


def _make_http_client() -> httpx.Client:
    """httpx.Client using the OS native cert store (no cert file required)."""
    try:
        import truststore
        ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        return httpx.Client(verify=ctx)
    except Exception:
        return httpx.Client()

# ── safety limits ─────────────────────────────────────────────────────────────
MAX_ROWS = int(os.environ.get("PBI_MAX_ROWS", "500"))
MAX_COLS = int(os.environ.get("PBI_MAX_COLS", "20"))
REQUEST_TIMEOUT_SEC = int(os.environ.get("PBI_TIMEOUT_SEC", "30"))
MAX_RETRIES = 3

# ── DAX dimension defaults ────────────────────────────────────────────────────
DIM_UNIT_TABLE = os.environ.get("PBI_DIM_UNIT_TABLE", "DimUnit")
DIM_UNIT_COLUMN = os.environ.get("PBI_DIM_UNIT_COLUMN", "UnitName")
DIM_DATE_TABLE = os.environ.get("PBI_DIM_DATE_TABLE", "DimDate")
DIM_DATE_COLUMN = os.environ.get("PBI_DIM_DATE_COLUMN", "Date")

# ── Power BI API URL ──────────────────────────────────────────────────────────
_PBI_BASE = "https://api.powerbi.com/v1.0/myorg"


# ─────────────────────────────────────────────────────────────────────────────
# Token acquisition
# ─────────────────────────────────────────────────────────────────────────────

def _get_authority() -> str:
    tenant = os.environ.get("PBI_TENANT_ID") or os.environ.get("AZURE_TENANT_ID", "")
    return os.environ.get("PBI_AUTHORITY", f"https://login.microsoftonline.com/{tenant}")


def get_access_token() -> str:
    """
    Acquire a Power BI API bearer token.

    Priority:
      1. MSAL confidential client (service principal) — when PBI_CLIENT_ID + PBI_CLIENT_SECRET set.
      2. azure-identity DefaultAzureCredential — works with az login, managed identity, or SP env vars.
    """
    client_id = os.environ.get("PBI_CLIENT_ID") or os.environ.get("AZURE_CLIENT_ID", "")
    client_secret = os.environ.get("PBI_CLIENT_SECRET") or os.environ.get("AZURE_CLIENT_SECRET", "")
    scope = os.environ.get("PBI_SCOPE", "https://analysis.windows.net/powerbi/api/.default")

    if client_id and client_secret:
        # Service principal path (CI/CD, production)
        authority = _get_authority()
        app = msal.ConfidentialClientApplication(
            client_id=client_id,
            client_credential=client_secret,
            authority=authority,
        )
        result = app.acquire_token_for_client(scopes=[scope])
        if "access_token" not in result:
            error = result.get("error_description", result.get("error", "Unknown MSAL error"))
            raise RuntimeError(f"Failed to acquire Power BI token via MSAL: {error}")
        return result["access_token"]

    # Local dev path: AzureCliCredential uses 'az account get-access-token' as a
    # subprocess — no requests/certifi dependency, so it works on OneDrive venvs.
    logger.info("PBI_CLIENT_SECRET not set — using AzureCliCredential for Power BI token.")
    try:
        from azure.identity import AzureCliCredential
        token = AzureCliCredential().get_token(scope)
        return token.token
    except Exception as cli_exc:
        # Fallback: DefaultAzureCredential (works for managed identity on Azure)
        logger.warning("AzureCliCredential failed (%s), falling back to DefaultAzureCredential.", cli_exc)
        try:
            from azure.identity import DefaultAzureCredential
            token = DefaultAzureCredential().get_token(scope)
            return token.token
        except Exception as exc:
            raise RuntimeError(
                f"Failed to acquire Power BI token. "
                f"Run 'az login' and retry, or set PBI_CLIENT_ID/PBI_CLIENT_SECRET. "
                f"Last error: {exc}"
            ) from exc


# ─────────────────────────────────────────────────────────────────────────────
# Execute DAX
# ─────────────────────────────────────────────────────────────────────────────

def _parse_execute_response(data: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Flatten the Power BI ExecuteQueries JSON response into row dicts.

    Handles two response formats:
      1. SUMMARIZECOLUMNS / TOPN: {columns: [{name:...}], rows: [[val, val, ...]]}
      2. ROW() / single-row aggregates: {rows: [{"[col]": val, ...}]}
    """
    try:
        table = data["results"][0]["tables"][0]
        rows_raw = table.get("rows", [])

        if not rows_raw:
            return []

        # Format 2: rows are dicts already (ROW() function output)
        if isinstance(rows_raw[0], dict):
            # Strip surrounding brackets from keys for cleaner output
            return [{k.strip("[]"): v for k, v in row.items()} for row in rows_raw]

        # Format 1: rows are arrays; need columns header
        columns: list[str] = [c["name"].strip("[]") for c in table.get("columns", [])]
        if not columns:
            logger.warning("No columns in response; returning raw rows.")
            return [{"col_" + str(i): v for i, v in enumerate(row)} for row in rows_raw]
        return [dict(zip(columns, row)) for row in rows_raw]

    except (KeyError, IndexError) as exc:
        logger.warning("Unexpected ExecuteQueries response shape: %s", exc)
        return []


def execute_dax(dax_query: str) -> dict[str, Any]:
    """
    Execute a DAX query against the configured Power BI dataset.

    Returns:
        {
            "rows": [ {col: val, ...}, ... ],
            "row_count": int,
            "truncated": bool,
            "dax": str   # echoed back for transparency
        }
    """
    workspace_id = os.environ.get("PBI_WORKSPACE_ID", "")
    dataset_id = os.environ.get("PBI_DATASET_ID", "")

    if not (workspace_id and dataset_id):
        # Demo / test mode – return synthetic data so the agent can still narrate
        logger.warning("PBI_WORKSPACE_ID / PBI_DATASET_ID not set; returning mock data.")
        return _mock_dax_response(dax_query)

    url = f"{_PBI_BASE}/groups/{workspace_id}/datasets/{dataset_id}/executeQueries"
    payload = {
        "queries": [{"query": dax_query}],
        "serializerSettings": {"includeNulls": True},
    }

    token = get_access_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with _make_http_client() as http:
                resp = http.post(url, json=payload, headers=headers, timeout=REQUEST_TIMEOUT_SEC)
        except httpx.TimeoutException:
            raise TimeoutError(f"Power BI ExecuteQueries timed out after {REQUEST_TIMEOUT_SEC}s.")

        if resp.status_code == 429:
            wait = 2 ** attempt
            logger.warning("Power BI rate-limited (429). Retrying in %ss (attempt %d/%d).", wait, attempt, MAX_RETRIES)
            time.sleep(wait)
            continue

        if not resp.is_success:
            raise RuntimeError(f"Power BI API error {resp.status_code}: {resp.text[:400]}")

        rows = _parse_execute_response(resp.json())
        break
    else:
        raise RuntimeError("Power BI ExecuteQueries failed after max retries (429 rate limit).")

    # Safety limits
    if rows and len(rows[0]) > MAX_COLS:
        logger.warning("Result has >%d columns; trimming.", MAX_COLS)
        rows = [{k: v for k, v in list(r.items())[:MAX_COLS]} for r in rows]

    truncated = len(rows) > MAX_ROWS
    if truncated:
        logger.warning("Result has >%d rows; truncating.", MAX_ROWS)
        rows = rows[:MAX_ROWS]

    return {"rows": rows, "row_count": len(rows), "truncated": truncated, "dax": dax_query}


# ─────────────────────────────────────────────────────────────────────────────
# Mock data (demo / offline mode)
# ─────────────────────────────────────────────────────────────────────────────

def _mock_dax_response(dax_query: str) -> dict[str, Any]:
    """Return plausible synthetic data when Power BI credentials are absent."""
    dax_lower = dax_query.lower()
    if "forecast" in dax_lower or "24h" in dax_lower or "48h" in dax_lower:
        rows = [
            {"UnitName": "ICU",   "ForecastCensus": 32, "RequiredStaff": 16, "ScheduledStaff": 14},
            {"UnitName": "ED",    "ForecastCensus": 87, "RequiredStaff": 22, "ScheduledStaff": 22},
            {"UnitName": "MedSurg","ForecastCensus": 45, "RequiredStaff": 12, "ScheduledStaff": 13},
        ]
    elif "staff" in dax_lower or "variance" in dax_lower:
        rows = [
            {"UnitName": "ICU",    "RequiredStaff": 16, "ScheduledStaff": 14, "StaffVariance": -2},
            {"UnitName": "ED",     "RequiredStaff": 22, "ScheduledStaff": 22, "StaffVariance":  0},
            {"UnitName": "MedSurg","RequiredStaff": 12, "ScheduledStaff": 13, "StaffVariance":  1},
        ]
    else:
        rows = [
            {"UnitName": "ICU",    "CurrentCensus": 30, "BedCapacity": 36},
            {"UnitName": "ED",     "CurrentCensus": 82, "BedCapacity": 90},
            {"UnitName": "MedSurg","CurrentCensus": 43, "BedCapacity": 50},
        ]
    return {"rows": rows, "row_count": len(rows), "truncated": False, "dax": dax_query, "_mock": True}


# ─────────────────────────────────────────────────────────────────────────────
# DAX template helpers
# ─────────────────────────────────────────────────────────────────────────────

def dax_census_by_unit(units: list[str] | None = None) -> str:
    """
    Template: current census and bed capacity by unit.

    EVALUATE
      SUMMARIZECOLUMNS(
        'DimUnit'[UnitName],
        "Current Census", [Current Census],
        "Bed Capacity",   [Bed Capacity]
      )
    """
    filter_clause = ""
    if units:
        unit_list = ", ".join(f'"{u}"' for u in units)
        filter_clause = (
            f',\n  TREATAS({{{unit_list}}}, \'{DIM_UNIT_TABLE}\'[{DIM_UNIT_COLUMN}])'
        )
    return (
        f"EVALUATE\n"
        f"  SUMMARIZECOLUMNS(\n"
        f"    '{DIM_UNIT_TABLE}'[{DIM_UNIT_COLUMN}]{filter_clause},\n"
        f'    "Current Census", [Current Census],\n'
        f'    "Bed Capacity", [Bed Capacity],\n'
        f'    "Occupancy Rate", [Occupancy Rate]\n'
        f"  )\n"
        f"ORDER BY '{DIM_UNIT_TABLE}'[{DIM_UNIT_COLUMN}]"
    )


def dax_forecast(horizon_hours: int = 24, units: list[str] | None = None) -> str:
    """
    Template: census forecast for the next N hours.

    Assumes measures named [Census Forecast 24h], [Census Forecast 48h], [Census Forecast 72h].
    Falls back to [Census Forecast 24h] for non-standard horizons.
    """
    h = horizon_hours
    if h <= 24:
        forecast_measure = "[Census Forecast 24h]"
    elif h <= 48:
        forecast_measure = "[Census Forecast 48h]"
    else:
        forecast_measure = "[Census Forecast 72h]"

    filter_clause = ""
    if units:
        unit_list = ", ".join(f'"{u}"' for u in units)
        filter_clause = (
            f',\n  TREATAS({{{unit_list}}}, \'{DIM_UNIT_TABLE}\'[{DIM_UNIT_COLUMN}])'
        )
    return (
        f"EVALUATE\n"
        f"  SUMMARIZECOLUMNS(\n"
        f"    '{DIM_UNIT_TABLE}'[{DIM_UNIT_COLUMN}]{filter_clause},\n"
        f'    "Forecast Census", {forecast_measure},\n'
        f'    "Required Staff", [Required Staff],\n'
        f'    "Scheduled Staff", [Scheduled Staff],\n'
        f'    "Staff Variance", [Staff Variance]\n'
        f"  )\n"
        f"ORDER BY '{DIM_UNIT_TABLE}'[{DIM_UNIT_COLUMN}]"
    )


# ─────────────────────────────────────────────────────────────────────────────
# Schema introspection tool
# ─────────────────────────────────────────────────────────────────────────────

def list_schema() -> dict[str, Any]:
    """
    Returns the known table/column schema for the Synthea HLS DirectLake dataset,
    along with relationship notes and available clinical observation types.
    Use this when unsure about column names before writing DAX.
    """
    return {
        "tables": {
            "fact_encounter": {
                "columns": [
                    "encounter_id", "patient_id", "encounter_date",
                    "encounter_code", "encounter_desc", "encounter_class", "encounter_type",
                    "organization_id", "provider_id", "payer_id",
                    "base_encounter_cost", "total_claim_cost", "payer_coverage",
                    "reason_code", "reason_desc",
                ],
                "notes": (
                    "Primary fact table (LIVE 6-table model). "
                    "encounter_class values: inpatient, emergency, ambulatory, urgentcare, "
                    "wellness, outpatient, virtual, snf, hospice. "
                    "Use YEAR(encounter_date) for year grouping — encounter_year is NOT in the live model. "
                    "Compute net patient cost as: total_claim_cost - payer_coverage. "
                    "Columns NOT in live model (requires Fabric gold layer notebook): "
                    "encounter_date_key, encounter_year, encounter_month, encounter_quarter, "
                    "los_days, length_of_stay_hours, net_patient_cost, age_at_encounter, "
                    "age_group_at_encounter, is_emergency, is_inpatient, is_readmission_30d."
                ),
                "encounter_class_values": [
                    "inpatient", "emergency", "ambulatory", "urgentcare",
                    "wellness", "outpatient", "virtual", "snf", "hospice",
                ],
            },
            "dim_patient": {
                "columns": [
                    "patient_id", "gender", "birthdate", "birth_year",
                    "race", "ethnicity", "marital_status",
                    "current_age", "age_group", "is_deceased", "death_year",
                    "city", "state", "county", "zipcode", "lat", "lon",
                    "income", "income_level", "healthcare_expenses", "healthcare_coverage",
                ],
                "notes": (
                    "gender: M/F. race: white,black,asian,native,hawaiian,other. "
                    "ethnicity: hispanic/nonhispanic. "
                    "age_group: 0-17, 18-34, 35-49, 50-64, 65+. "
                    "income_level bands: Low / Lower-Mid / Mid / Upper-Mid / High."
                ),
            },
            "dim_provider": {
                "columns": [
                    "provider_id", "provider_name", "specialty", "provider_gender",
                    "organization_id", "city", "state", "zipcode", "utilization",
                ],
                "notes": (
                    "specialty is NOW populated from Synthea providers.csv SPECIALITY column. "
                    "Common values: Primary Care, Cardiology, Behavioral Health, OB/GYN, "
                    "Surgery, Oncology, Emergency Medicine, Geriatrics, Orthopedics."
                ),
                "specialty_values": [
                    "Primary Care", "Cardiology", "Behavioral Health", "OB/GYN",
                    "Surgery", "Orthopedics", "Oncology", "Nephrology",
                    "Emergency Medicine", "Geriatrics", "Pulmonology", "Neurology",
                ],
            },
            "dim_payer": {
                "columns": [
                    "payer_id", "payer_name", "payer_type",
                    "city", "state", "zipcode",
                    "revenue", "member_months",
                    "covered_encounters", "uncovered_encounters", "total_encounters",
                    "coverage_rate_pct",
                    "amount_covered", "amount_uncovered",
                ],
                "payer_name_values": [
                    "Medicaid", "Medicare", "Cigna Health", "Aetna",
                    "Blue Cross Blue Shield", "UnitedHealthcare", "Humana",
                    "Anthem", "Dual Eligible", "NO_INSURANCE",
                ],
            },
            "dim_organization": {
                "columns": [
                    "organization_id", "org_name", "address", "city", "state",
                    "zipcode", "lat", "lon", "phone", "revenue", "utilization",
                ],
                "notes": "NEW — site-of-care dimension. Links to fact_encounter[organization_id].",
            },
            "dim_date": {
                "columns": [
                    "date_key", "full_date", "year", "quarter", "month", "month_name",
                    "week", "day_of_month", "day_of_week", "day_name",
                    "is_weekend", "fiscal_year", "fiscal_quarter",
                ],
                "notes": (
                    "date_key is an INT (YYYYMMDD). "
                    "⚠ INACTIVE in live model — encounter_date_key does NOT exist in fact_encounter yet. "
                    "Do NOT use dim_date for filtering — use YEAR()/MONTH() directly on fact_encounter[encounter_date]. "
                    "Covers 1990-2030."
                ),
            },
        },
        "relationship_warnings": [
            "⚠ LIVE 6-TABLE MODEL: dim_payer, dim_patient, dim_date have INACTIVE relationships.",
            "For payer breakdowns: use GROUPBY(fact_encounter, payer_id) + ADDCOLUMNS + LOOKUPVALUE(dim_payer[payer_name], dim_payer[payer_id], [payer_id]).",
            "For patient demographics: use GROUPBY(fact_encounter, patient_id) + ADDCOLUMNS + LOOKUPVALUE on dim_patient.",
            "For year/date grouping: use YEAR(fact_encounter[encounter_date]) — do NOT join dim_date, no encounter_date_key column.",
            "ACTIVE: fact_encounter[provider_id] → dim_provider[provider_id] — SUMMARIZECOLUMNS across provider/specialty works.",
            "ACTIVE: fact_encounter[organization_id] → dim_organization[organization_id] — SUMMARIZECOLUMNS across org works.",
            "⚠ Tables NOT in live model (run Fabric gold layer notebook to create): fact_condition, fact_medication_order, fact_procedure, fact_observation, dim_diagnosis.",
        ],
        "data_stats": {
            "model_version": "LIVE 6-table (old). Run Fabric notebook for 11-table model.",
            "total_encounters": "varies by Synthea run (7095 observed with -p 1000)",
            "total_patients": "varies by Synthea run (115 observed, scale with -p flag)",
            "encounter_date_range": "1937-2025 (meaningful: 2010-2025)",
            "live_tables": ["fact_encounter", "dim_patient", "dim_payer", "dim_provider", "dim_organization", "dim_date"],
            "not_in_live_model": ["fact_condition", "fact_medication_order", "fact_procedure", "fact_observation", "dim_diagnosis"],
        },
    }


def dax_staffing_variance(units: list[str] | None = None) -> str:
    """
    Template: staffing variance (required vs scheduled).

    EVALUATE
      SUMMARIZECOLUMNS(
        'DimUnit'[UnitName],
        "Required Staff",  [Required Staff],
        "Scheduled Staff", [Scheduled Staff],
        "Staff Variance",  [Staff Variance]
      )
    """
    filter_clause = ""
    if units:
        unit_list = ", ".join(f'"{u}"' for u in units)
        filter_clause = (
            f',\n  TREATAS({{{unit_list}}}, \'{DIM_UNIT_TABLE}\'[{DIM_UNIT_COLUMN}])'
        )
    return (
        f"EVALUATE\n"
        f"  SUMMARIZECOLUMNS(\n"
        f"    '{DIM_UNIT_TABLE}'[{DIM_UNIT_COLUMN}]{filter_clause},\n"
        f'    "Required Staff", [Required Staff],\n'
        f'    "Scheduled Staff", [Scheduled Staff],\n'
        f'    "Staff Variance", [Staff Variance]\n'
        f"  )\n"
        f"ORDER BY '{DIM_UNIT_TABLE}'[{DIM_UNIT_COLUMN}]"
    )
