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
import time
from typing import Any

import msal
import requests

logger = logging.getLogger(__name__)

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

    # DefaultAzureCredential path (az login for local demo, managed identity on Azure)
    logger.info("PBI_CLIENT_SECRET not set — using DefaultAzureCredential for Power BI token.")
    try:
        from azure.identity import DefaultAzureCredential
        credential = DefaultAzureCredential()
        token = credential.get_token(scope)
        return token.token
    except Exception as exc:
        raise RuntimeError(
            f"Failed to acquire Power BI token via DefaultAzureCredential: {exc}. "
            "Either set PBI_CLIENT_ID/PBI_CLIENT_SECRET or run 'az login'."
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
            resp = requests.post(url, json=payload, headers=headers, timeout=REQUEST_TIMEOUT_SEC)
        except requests.Timeout:
            raise TimeoutError(f"Power BI ExecuteQueries timed out after {REQUEST_TIMEOUT_SEC}s.")

        if resp.status_code == 429:
            wait = 2 ** attempt
            logger.warning("Power BI rate-limited (429). Retrying in %ss (attempt %d/%d).", wait, attempt, MAX_RETRIES)
            time.sleep(wait)
            continue

        if not resp.ok:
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
                    "encounter_id", "patient_id", "encounter_date", "encounter_date_key",
                    "encounter_code", "encounter_desc", "encounter_class", "encounter_type",
                    "encounter_year", "encounter_month", "encounter_quarter",
                    "organization_id", "provider_id", "payer_id",
                    "length_of_stay_hours", "los_days",
                    "base_encounter_cost", "total_claim_cost", "payer_coverage", "net_patient_cost",
                    "age_at_encounter", "age_group_at_encounter",
                    "care_setting_group", "is_emergency", "is_inpatient",
                    "is_readmission_30d", "reason_code", "reason_desc",
                ],
                "notes": (
                    "Primary fact table. encounter_class values: inpatient, emergency, ambulatory, "
                    "urgentcare, wellness, outpatient, virtual, snf, hospice. "
                    "encounter_year and care_setting_group are pre-computed for easy filtering. "
                    "net_patient_cost = total_claim_cost - payer_coverage."
                ),
                "encounter_class_values": [
                    "inpatient", "emergency", "ambulatory", "urgentcare",
                    "wellness", "outpatient", "virtual", "snf", "hospice",
                ],
                "care_setting_group_values": [
                    "Inpatient", "Emergency", "Outpatient", "Preventive",
                    "Post-Acute", "Virtual / Telehealth",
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
                    "Join to fact_encounter via fact_encounter[encounter_date_key] = dim_date[date_key]. "
                    "This creates an ACTIVE relationship in Power BI. "
                    "Covers 1990-2030."
                ),
            },
            "dim_diagnosis": {
                "columns": [
                    "condition_code", "condition_desc", "clinical_category", "is_chronic",
                ],
                "notes": (
                    "NEW — SNOMED CT code reference dimension. "
                    "is_chronic=TRUE for common chronic conditions (diabetes, hypertension, heart failure, COPD, etc.). "
                    "clinical_category: Cardiovascular, Endocrine & Metabolic, Behavioral Health, "
                    "Respiratory, Oncology, Renal & Urinary, Musculoskeletal, Infectious Disease, etc."
                ),
            },
            "fact_condition": {
                "columns": [
                    "patient_id", "encounter_id",
                    "condition_start", "condition_stop",
                    "condition_code", "condition_desc",
                    "is_active", "is_chronic", "duration_days", "condition_year",
                ],
                "notes": (
                    "NEW — one row per patient-condition occurrence. "
                    "is_active=TRUE when condition_stop is NULL (still ongoing). "
                    "Links to dim_diagnosis[condition_code] for clinical categorisation."
                ),
            },
            "fact_medication_order": {
                "columns": [
                    "patient_id", "payer_id", "encounter_id",
                    "med_start", "med_stop", "med_year",
                    "medication_code", "medication_desc", "medication_category",
                    "base_cost", "payer_coverage", "dispenses", "total_cost", "patient_cost",
                    "is_active", "reason_code", "reason_desc",
                ],
                "notes": (
                    "NEW — one row per medication prescription/order. "
                    "medication_category: Diabetes, Hypertension, Lipid-Lowering, Opioid, "
                    "Antidepressant, Antibiotic, Respiratory, Analgesic / NSAID, Other."
                ),
            },
            "fact_procedure": {
                "columns": [
                    "patient_id", "encounter_id",
                    "procedure_date", "procedure_year",
                    "procedure_code", "procedure_desc", "procedure_category",
                    "base_cost", "reason_code", "reason_desc",
                ],
                "notes": (
                    "NEW — one row per procedure performed. "
                    "procedure_category: Assessment & Screening, Surgery, Diagnostic Imaging, "
                    "Laboratory, Therapy & Rehabilitation, Immunization, Endoscopy, Dialysis, Other."
                ),
            },
            "fact_observation": {
                "columns": [
                    "patient_id", "encounter_id", "observation_date", "observation_year",
                    "observation_category", "observation_code",
                    "observation_desc", "value_str", "value_num", "units",
                    "value_type", "vital_group",
                ],
                "notes": "vital_group categorises observations: Blood Pressure, BMI, Weight, Heart Rate, Pain Score, Mental Health Score, Glucose / A1C, Lipids, Social History, SDOH.",
                "key_observations": {
                    "vitals": [
                        "Systolic Blood Pressure (mm[Hg])",
                        "Diastolic Blood Pressure (mm[Hg])",
                        "Body Weight (kg)",
                        "Body Height (cm)",
                        "Heart rate (/min)",
                        "Respiratory rate (/min)",
                        "Body mass index (BMI) [Ratio] (kg/m2)",
                    ],
                    "scores": [
                        "Pain severity - 0-10 verbal numeric rating [Score] - Reported ({score})",
                        "Generalized anxiety disorder 7 item (GAD-7) total score [Reported.PHQ] ({score})",
                    ],
                    "metabolic": [
                        "Glucose [Mass/volume] in Blood",
                        "Hemoglobin A1c/Hemoglobin.total in Blood",
                        "Total Cholesterol",
                        "Low Density Lipoprotein Cholesterol",
                        "High Density Lipoprotein Cholesterol",
                        "Triglycerides",
                    ],
                    "sdoh": [
                        "Tobacco smoking status",
                        "Housing status",
                        "Employment status - current",
                        "Stress level",
                        "Have you or any family members you live with been unable to get any of the following when it was really needed in past 1 year [PRAPARE]",
                    ],
                },
            },
        },
        "relationship_warnings": [
            "ACTIVE (new model): fact_encounter[encounter_date_key] → dim_date[date_key] — use integer YYYYMMDD key.",
            "ACTIVE (new model): fact_encounter[patient_id] → dim_patient[patient_id].",
            "ACTIVE (new model): fact_encounter[payer_id] → dim_payer[payer_id].",
            "ACTIVE (new model): fact_encounter[provider_id] → dim_provider[provider_id].",
            "ACTIVE (new model): fact_encounter[organization_id] → dim_organization[organization_id].",
            "ACTIVE (new model): fact_condition[condition_code] → dim_diagnosis[condition_code].",
            "LEGACY INACTIVE model: dim_date, dim_payer, dim_patient used INACTIVE relationships. "
            "If querying the legacy model, use GROUPBY+ADDCOLUMNS+LOOKUPVALUE instead of SUMMARIZECOLUMNS.",
        ],
        "data_stats": {
            "total_encounters": "varies by Synthea run (725+ with -p 100, 7095 observed)",
            "total_patients": "varies by Synthea run (115 observed, scale with -p flag)",
            "encounter_date_range": "1937-2025 (meaningful: 2010-2025)",
            "new_tables": ["fact_condition", "fact_medication_order", "fact_procedure", "dim_organization", "dim_diagnosis"],
            "specialty_fixed": True,
            "readmission_flag": True,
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
