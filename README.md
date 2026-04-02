# ClinicalOps AI

> **Microsoft HLS Hackathon 2026** — AI-powered clinical operations intelligence for healthcare

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-009688?style=flat&logo=fastapi&logoColor=white)
![Azure OpenAI](https://img.shields.io/badge/Azure_OpenAI-GPT--4o-0078D4?style=flat&logo=microsoftazure&logoColor=white)
![Power BI](https://img.shields.io/badge/Power_BI-Semantic_Model-F2C811?style=flat&logo=powerbi&logoColor=black)
![Microsoft Fabric](https://img.shields.io/badge/Microsoft_Fabric-OneLake-742774?style=flat&logo=microsoft&logoColor=white)
![Copilot Studio](https://img.shields.io/badge/Copilot_Studio-Connector-0F6CBD?style=flat&logo=microsoft&logoColor=white)

A conversational AI agent that turns plain-English clinical operations questions into **verified Power BI DAX queries**, grounded in a semantic glossary of 63 clinical measures. Built on the full Microsoft HLS stack.

---

## What It Does

A charge nurse, CNO, or operations leader asks:

> *"What's our ICU census forecast for the next 24 hours, and will we have enough nurses?"*

The agent:
1. Searches a **semantic glossary** of 63 named clinical measures for relevant context
2. Generates a **DAX query** against your Power BI semantic model (no raw SQL, no hallucinated numbers)
3. Returns a **structured response** — narrative answer, KPI cards, chart, confidence badge, and the exact DAX executed
4. Flags **anomalies** (Z-score based) and runs **what-if scenario simulations** without additional PBI calls

Every number is traceable to a named Power BI measure. The agent never invents data.

---

## Architecture

```
User (Chat UI / Copilot Studio)
         │
         │  POST /chat
         ▼
┌──────────────────────────────────────────┐
│           FastAPI  (main.py)             │
│  • Multi-turn session management         │
│  • API key auth (X-API-Key header)       │
│  • Static UI serving                     │
└────────────────┬─────────────────────────┘
                 │  tool-calling loop (≤6 rounds)
                 ▼
        ┌─────────────────────┐
        │  Azure OpenAI       │  ◄── DefaultAzureCredential
        │  GPT-4o / Claude    │       (az login for local dev)
        └──────────┬──────────┘
    ┌──────────────┼───────────────┬────────────────┐
    ▼              ▼               ▼                ▼
glossary_search  powerbi_       powerbi_        scenario_
                list_schema   execute_dax       simulate
    │              │               │                │
Semantic         Live 6-table   DAX → PBI        Local math
Glossary JSON    star schema    ExecuteQueries   (no PBI call)
(63 measures)    (Synthea)      REST API
                 │
                 ▼
        Microsoft Fabric
        OneLake / Delta
        (Synthea gold layer)
```

**Response shape** → `ChatResponse`: `answer`, `kpis[]`, `dax_executed`, `confidence`, `anomalies[]`, `scenario`, `clarification_needed`

---

## Quick Start

### Option A — Demo Mode (no Azure credentials needed)

Works out of the box with synthetic data. Takes ~2 minutes.

```bash
git clone https://github.com/anuraagr/hls-hackathon-2026.git
cd hls-hackathon-2026/clinical-ops-agent/apps/api

python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt

# Minimum .env for demo mode:
cat > .env << 'EOF'
ANTHROPIC_API_KEY=sk-ant-YOUR_KEY_HERE
REQUIRE_API_KEY=false
EOF

uvicorn main:app --reload --port 8000
```

Open **http://localhost:8000** — the chat UI loads directly.

> Demo mode returns synthetic ICU/ED/MedSurg census data when Power BI credentials are absent.

---

### Option B — Full Stack (Azure OpenAI + Live Power BI)

```bash
cp .env.example .env
# Fill in:
#   AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_DEPLOYMENT
#   PBI_WORKSPACE_ID, PBI_DATASET_ID
#   (use az login for DefaultAzureCredential — no key needed locally)
```

See [`.env.example`](clinical-ops-agent/apps/api/.env.example) for all variables.

---

## Run Tests

```bash
cd clinical-ops-agent/apps/api
pytest tests/ -v
```

31 tests covering glossary search, Pydantic validation, DAX response parsing, and mocked HTTP calls.

---

## Tech Stack

| Layer | Technology |
|---|---|
| **LLM** | Azure OpenAI (GPT-4o) via `DefaultAzureCredential` · Claude Sonnet fallback |
| **Agent framework** | Custom tool-calling loop in Python (no LangChain) |
| **API** | FastAPI · Pydantic v2 · uvicorn |
| **Data** | Microsoft Fabric + OneLake · Delta Lake (PySpark gold layer) |
| **BI / DAX** | Power BI semantic model · ExecuteQueries REST API |
| **Auth** | Azure Entra ID · DefaultAzureCredential · MSAL |
| **Copilot** | Microsoft Copilot Studio (custom connector via OpenAPI 3.0 spec) |
| **Deploy** | Docker · Azure Container Apps |
| **Synthea data** | 7,095 synthetic patient encounters (Massachusetts dataset) |

---

## Repository Structure

```
hls-hackathon-2026/
└── clinical-ops-agent/
    ├── apps/
    │   ├── api/
    │   │   ├── main.py                   # FastAPI app — 5 routes
    │   │   ├── requirements.txt
    │   │   ├── .env.example              # All env vars documented
    │   │   ├── Dockerfile
    │   │   ├── agent/
    │   │   │   ├── orchestrator.py       # Agentic tool-calling loop
    │   │   │   ├── models.py             # Pydantic request/response schemas
    │   │   │   ├── prompts.py            # System prompt + safe DAX patterns
    │   │   │   ├── tools_powerbi.py      # DAX execution + live schema
    │   │   │   └── tools_glossary.py     # Semantic glossary search
    │   │   └── tests/
    │   │       ├── test_glossary.py
    │   │       ├── test_models.py
    │   │       └── test_powerbi.py
    │   └── web/
    │       └── index.html                # Single-page chat UI (no build step)
    ├── assets/
    │   ├── semantic_glossary.sample.json # 63 clinical measure definitions
    │   └── demo_questions.md             # curl-ready demo prompts
    ├── notebooks/
    │   └── 01_synthea_gold_layer.ipynb   # Fabric PySpark — builds 11-table star schema
    ├── openapi/
    │   └── clinical_ops_agent.openapi.yaml  # Copilot Studio connector spec
    └── docker-compose.yml
```

---

## Power BI Data Model

The agent runs against a **6-table live star schema** built from Synthea synthetic patient data:

| Table | Type | Rows (approx) |
|---|---|---|
| `fact_encounter` | Fact | 7,095 |
| `dim_patient` | Dimension | 1,403 |
| `dim_provider` | Dimension | 99 |
| `dim_payer` | Dimension | 9 |
| `dim_organization` | Dimension | 10 |
| `dim_date` | Dimension | 14,976 |

Run [`notebooks/01_synthea_gold_layer.ipynb`](clinical-ops-agent/notebooks/01_synthea_gold_layer.ipynb) in **Microsoft Fabric** to build the full 11-table model with conditions, medications, procedures, and observations.

---

## Copilot Studio Integration

1. Deploy to **Azure Container Apps** (or any HTTPS endpoint)
2. Import [`openapi/clinical_ops_agent.openapi.yaml`](clinical-ops-agent/openapi/clinical_ops_agent.openapi.yaml) as a custom connector
3. Set `API_KEY` in your connector security settings
4. Add the `askClinicalQuestion` action to your copilot

Full walkthrough in [`clinical-ops-agent/README.md`](clinical-ops-agent/README.md).

---

## Compliance Notes

- Responses always include: *"Not medical advice. For operational planning and decision support only."*
- Agent refuses patient-specific medical questions (enforced in system prompt)
- No patient identifiers sent to LLM — only aggregate operational metrics from Power BI
- All DAX queries are logged in `dax_executed` for full auditability

---

## Hackathon Context

Built for the **Microsoft Healthcare & Life Sciences Hackathon 2026**, demonstrating the full Microsoft HLS AI stack:

- **Azure AI Foundry** + Azure OpenAI for the reasoning layer
- **Microsoft Fabric** + OneLake for data engineering
- **Power BI** semantic model as the trusted data layer
- **Copilot Studio** for enterprise deployment
- **Synthea** open-source synthetic patient data for HIPAA-safe development
