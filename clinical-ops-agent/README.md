# Clinical Operations Agent (Semantic-First)

A hackathon prototype for **Microsoft Healthcare & Life Sciences** that answers
clinical operations questions (bed census, staffing forecasts, discharge planning)
by querying a **Power BI semantic model** via DAX — not raw tables.

Powered by **Claude Sonnet via Azure AI Foundry**, exposed to **Copilot Studio**
via a custom connector built from the included OpenAPI spec.

---

## Architecture

```
Copilot Studio
     │  HTTP POST /chat  (X-API-Key)
     ▼
┌─────────────────────────────────────────────┐
│           FastAPI  (main.py)                │
│                                             │
│  POST /chat ──► orchestrator.run_chat()     │
│  GET  /health                               │
└───────────────────┬─────────────────────────┘
                    │ tool-calling loop
                    ▼
         ┌──────────────────────┐
         │  Claude Sonnet       │  ◄── Azure AI Foundry
         │  (via Anthropic SDK) │       DefaultAzureCredential
         └──────────┬───────────┘
          tool 1    │   tool 2
     ┌──────────────┼─────────────────┐
     ▼              ▼                 │
glossary_search  powerbi_execute_dax  │
     │              │                 │
semantic_glossary   Power BI          │
  .sample.json   ExecuteQueries API   │
  (JSON file)    (DAX, MSAL token)    │
                                      │
     ◄────────── structured JSON ─────┘
     (answer, kpis, measures_used, dax_executed, confidence)
```

### Core principle

Every numeric answer is backed by a named **Power BI measure** (e.g.
`[Census Forecast 24h]`). The agent:

1. Searches the **semantic glossary** for relevant measure definitions.
2. Generates a **DAX query** using `SUMMARIZECOLUMNS` + those measures.
3. Executes the query against the **Power BI semantic model** (ExecuteQueries API).
4. Returns a structured response: narrative, KPIs, measure definitions, DAX
   executed, confidence, and compliance warnings.

---

## Project Structure

```
clinical-ops-agent/
├── apps/
│   └── api/
│       ├── main.py                  # FastAPI app, routes, API key auth
│       ├── .env.example             # Environment variable template
│       ├── requirements.txt
│       └── agent/
│           ├── models.py            # Pydantic request/response schemas
│           ├── orchestrator.py      # Agentic tool-calling loop (Claude)
│           ├── prompts.py           # System prompt + tool schemas
│           ├── tools_glossary.py    # Semantic glossary search tool
│           └── tools_powerbi.py     # DAX execution tool + templates
│       └── tests/
│           ├── test_glossary.py
│           ├── test_models.py
│           └── test_powerbi.py
├── assets/
│   ├── semantic_glossary.sample.json  # 15 sample measures
│   └── demo_questions.md              # 3 demo prompts + curl examples
├── openapi/
│   └── clinical_ops_agent.openapi.yaml  # OpenAPI 3.0 spec for Copilot Studio
└── README.md
```

---

## Prerequisites

| Requirement | Notes |
|-------------|-------|
| Python 3.11+ | `python --version` |
| Azure AI Foundry resource | With a **Claude Sonnet** model deployed |
| Entra ID service principal | `Cognitive Services User` role on Foundry resource |
| Power BI workspace + dataset | SP needs `Dataset.ReadAll` or `Dataset.Execute` permission |
| Power BI semantic model | Dataset with measures matching the glossary names |

### Service principal permissions

1. **Foundry**: Add SP to the Foundry resource with **Cognitive Services User** role.
2. **Power BI**: Add SP as a **Member** of the workspace, or grant dataset-level execute permission via the Power BI REST API.

---

## Running Locally

### 1. Clone and navigate

```bash
cd clinical-ops-agent/apps/api
```

### 2. Create a virtual environment

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS/Linux
source .venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure environment

```bash
cp .env.example .env
# Edit .env with your Foundry URL, credentials, and Power BI IDs
```

**Minimum config for demo mode** (no real Power BI or Foundry needed):

```dotenv
ANTHROPIC_API_KEY=sk-ant-...   # direct Anthropic API; bypasses Foundry
REQUIRE_API_KEY=false
```

In demo mode the Power BI tool returns **synthetic data** automatically when
`PBI_WORKSPACE_ID` / `PBI_DATASET_ID` are not set.

### 5. Start the server

```bash
uvicorn main:app --reload --port 8000
```

Visit http://localhost:8000/docs for interactive Swagger UI.

---

## Testing with curl

### Health check
```bash
curl -s http://localhost:8000/health | jq .
```

### ICU census forecast
```bash
curl -s -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: demo" \
  -d '{
    "user_id": "demo",
    "message": "What is the current ICU census and what will it be in 24 hours?",
    "context": { "facility": "Demo Hospital", "units": ["ICU"], "horizon_hours": 24 }
  }' | jq .
```

### Staffing coverage
```bash
curl -s -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: demo" \
  -d '{
    "user_id": "demo",
    "message": "Will we have enough nurses in ICU and ED for tomorrows morning shift?",
    "context": { "facility": "Demo Hospital", "units": ["ICU", "ED"], "horizon_hours": 24 }
  }' | jq .
```

### Discharge planning
```bash
curl -s -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: demo" \
  -d '{
    "user_id": "demo",
    "message": "How many patients are expected to discharge from MedSurg today?",
    "context": { "facility": "Demo Hospital", "units": ["MedSurg"], "horizon_hours": 12 }
  }' | jq .
```

---

## Running Tests

```bash
cd apps/api
pytest tests/ -v
```

Tests cover:
- Glossary search and exact measure lookup
- Pydantic request/response validation and edge cases
- Power BI response parsing, mock data, and DAX template helpers
- Mocked HTTP calls to ExecuteQueries

---

## Importing into Copilot Studio

### Step 1 – Deploy the API

Deploy `apps/api` to **Azure Container Apps** (or any HTTPS endpoint reachable from
Copilot Studio). Set all environment variables as Container Apps secrets/env vars.

### Step 2 – Create a custom connector

1. In **Copilot Studio** → **Settings** → **Custom connectors** → **New connector**.
2. Select **Import from OpenAPI file** and upload `openapi/clinical_ops_agent.openapi.yaml`.
3. Update the `servers.url` to your deployed HTTPS URL.
4. Under **Security**, set the API key value (matches `API_KEY` env var).
5. Click **Create connector**.

### Step 3 – Add a connector action to your copilot

1. In your copilot → **Actions** → **Add action** → **Custom connector**.
2. Select `askClinicalQuestion` (POST /chat).
3. Map the input fields: `message` from the user utterance, `context` as needed.
4. Map `answer` to the bot's reply message.
5. Optionally surface `kpis` and `warnings` as adaptive cards.

### Step 4 – Test in Copilot Studio

Use the built-in test pane with phrases like:
- "What is the ICU census today?"
- "Do we have enough nurses tomorrow in the ED?"
- "How many MedSurg discharges are expected today?"

---

## Demo Script (3 Prompts)

See [`assets/demo_questions.md`](assets/demo_questions.md) for full curl commands.

| # | Question | Key measures |
|---|----------|-------------|
| 1 | *"What is the current ICU census and what will it be in 24 hours?"* | `[Current Census]`, `[Census Forecast 24h]`, `[Occupancy Rate]` |
| 2 | *"Will we have enough nurses in ICU and ED for tomorrow's morning shift?"* | `[Required Staff]`, `[Scheduled Staff]`, `[Staff Variance]` |
| 3 | *"How many patients are expected to discharge from MedSurg today?"* | `[Expected Discharges Today]`, `[Pending Discharges]`, `[Bed Capacity]` |

---

## Power BI Semantic Model Requirements

The agent generates DAX using measure names defined in `assets/semantic_glossary.sample.json`.
Your Power BI dataset must contain measures with the **same names** (brackets are DAX syntax,
not part of the actual name):

| Measure | Category |
|---------|----------|
| `[Current Census]` | Census |
| `[Bed Capacity]` | Census |
| `[Occupancy Rate]` | Census |
| `[Census Forecast 24h/48h/72h]` | Forecast |
| `[Required Staff]` | Staffing |
| `[Scheduled Staff]` | Staffing |
| `[Staff Variance]` | Staffing |
| `[Expected Discharges Today]` | Discharge |
| `[Pending Discharges]` | Discharge |
| `[Average LOS]` | LOS |
| `[ED Boarding Hours]` | Throughput |

Dimension tables default to `DimUnit[UnitName]` and `DimDate[Date]`.
Override with `PBI_DIM_UNIT_TABLE`, `PBI_DIM_UNIT_COLUMN`, `PBI_DIM_DATE_TABLE`,
`PBI_DIM_DATE_COLUMN` env vars.

---

## Customising the Glossary

Edit or replace `assets/semantic_glossary.sample.json` and set
`SEMANTIC_GLOSSARY_PATH=/path/to/your/glossary.json` to point the agent at your
production glossary. The agent will automatically search it for every query.

---

## Compliance & Safety

- All responses include: *"Not medical advice. For operational planning and decision support only."*
- The agent refuses patient-specific medical questions (enforced in the system prompt).
- No patient identifiers are sent to the LLM — only aggregate operational metrics from Power BI.
- API key auth protects the endpoint; rotate regularly and use a strong secret in production.
